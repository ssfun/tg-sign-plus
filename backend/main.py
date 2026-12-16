from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

import backend.models  # noqa: F401
from backend.api import router as api_router
from backend.core.config import get_settings
from backend.core.csrf import enforce_csrf
from backend.core.database import get_engine, get_session_local, init_engine
from backend.core.rate_limit import limiter
from backend.core.schema_migrator import upgrade_schema
from backend.scheduler import (
    ScheduleError,
    _job_maintenance,
    init_scheduler,
    shutdown_scheduler,
    sync_jobs,
)
from backend.services.sign_tasks import get_sign_task_service
from backend.services.users import ensure_admin
from backend.utils.paths import ensure_data_dirs


# Silence /health check logs
class HealthCheckFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return (
            "/health" not in msg
            and "/healthz" not in msg
            and "/readyz" not in msg
        )


logging.getLogger("uvicorn.access").addFilter(HealthCheckFilter())

settings = get_settings()


def _initialize_database():
    if not os.getenv("APP_SECRET_KEY") and (settings.resolve_base_dir() / ".secret_key").exists():
        logging.getLogger("backend.startup").warning("使用持久化 JWT 密钥，生产环境建议设置 APP_SECRET_KEY")
    ensure_data_dirs(settings)
    init_engine()
    upgrade_schema(get_engine())
    with get_session_local()() as db:
        ensure_admin(db)
    get_sign_task_service().recover_interrupted_runs()


async def _sync_on_startup(app: FastAPI):
    delay = 1
    retry_failed = False
    maintained = False
    while True:
        try:
            if not maintained:
                await _job_maintenance()
                maintained = True
            await sync_jobs(schedule_range_catchup=True, retry_failed=retry_failed)
            app.state.startup_error = None
            app.state.ready = True
            return
        except Exception as exc:
            retry_failed = isinstance(exc, ScheduleError)
            app.state.startup_error = str(exc)
            logging.getLogger("backend.startup").exception(
                "启动同步失败，将在 %s 秒后重试", delay
            )
            await asyncio.sleep(delay)
            delay = min(60, delay * 2)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from backend.services.telegram import get_telegram_service

    app.state.ready = False
    app.state.startup_error = None
    await asyncio.to_thread(_initialize_database)
    live = await init_scheduler(sync_on_startup=False)
    startup = asyncio.create_task(_sync_on_startup(app))
    try:
        yield
    finally:
        app.state.ready = False
        live.pause()
        startup.cancel()
        await asyncio.gather(startup, return_exceptions=True)
        try:
            await get_sign_task_service().shutdown_workers()
            await get_telegram_service().close_pending_logins()
        finally:
            shutdown_scheduler()


app = FastAPI(title=settings.app_name, version="0.1.0", debug=False, lifespan=lifespan)
app.state.ready = False
app.state.startup_error = None

# 注册速率限制
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


@app.exception_handler(ScheduleError)
async def schedule_unavailable(request: Request, exc: ScheduleError):
    logging.getLogger("backend.scheduler").error("调度更新失败", exc_info=exc)
    return JSONResponse(status_code=503, content={"detail": str(exc)})


# 全局异常处理器
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """捕获所有未处理的异常，记录详细日志但返回通用错误"""
    logger = logging.getLogger("backend.exceptions")
    logger.error(f"未处理的异常: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"detail": "服务器内部错误，请稍后重试"},
    )


@app.middleware("http")
async def csrf_middleware(request: Request, call_next):
    try:
        enforce_csrf(request)
    except HTTPException as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    return await call_next(request)


app.add_middleware(GZipMiddleware, minimum_size=1000)



app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=settings.cors_allow_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# API 路由必须在静态文件挂载之前注册，并使用 /api 前缀
app.include_router(api_router, prefix="/api")


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/healthz")
def health_checkz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def ready_check(response: Response) -> dict[str, str]:
    history_pending = app.state.ready and get_sign_task_service().pending_history_count()
    if app.state.ready and not history_pending:
        return {"status": "ready"}
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    if app.state.startup_error or history_pending:
        return {"status": "error"}
    return {"status": "starting"}


# 静态前端托管（Mode A: 单容器，FastAPI 提供静态文件）
# 挂载 Next.js 静态资源
next_static_dir = Path("/web/_next")
if next_static_dir.exists():
    app.mount(
        "/_next",
        StaticFiles(directory=str(next_static_dir)),
        name="nextjs_static",
    )


# Catch-all 路由：处理所有前端路由，返回 index.html
WEB_DIR = Path("/web").resolve()


def safe_web_file(relative_path: str) -> Path | None:
    candidate = (WEB_DIR / relative_path).resolve()
    try:
        candidate.relative_to(WEB_DIR)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return candidate if candidate.exists() and candidate.is_file() else None


@app.get("/{full_path:path}")
async def serve_spa(full_path: str):
    """
    SPA fallback: 对于所有非 API 路由，返回 index.html
    这样刷新页面时不会 404
    """
    file_path = safe_web_file(full_path)
    if file_path:
        return FileResponse(file_path)

    html_path = safe_web_file(f"{full_path}.html")
    if html_path:
        return FileResponse(html_path)

    index_path = WEB_DIR / "index.html"
    if index_path.exists():
        return FileResponse(index_path)

    return {"detail": "Frontend not built"}
