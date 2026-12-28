"""End-to-end acceptance for the failure scenarios in runtime_upgrade.md."""

import argparse
import atexit
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import bcrypt
import pyotp
import pyrogram
from fastapi.testclient import TestClient
from sqlalchemy import select

from migration_recovery import verify_migration_recovery

parser = argparse.ArgumentParser()
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
data = tempfile.TemporaryDirectory(prefix="runtime-e2e-")
atexit.register(data.cleanup)
url = f"sqlite:///{data.name}/test.sqlite"
os.environ.update(
    APP_DATABASE_URL=url,
    APP_DATA_DIR=data.name,
    APP_SECRET_KEY="isolated-runtime-upgrade-secret-key",
)
connect, invoke, handle = (
    sqlite3.connect,
    pyrogram.Client.invoke,
    pyrogram.Client.handle_updates,
)
from backend import main, scheduler
from backend.core.config import Settings
from backend.core.database import get_engine, get_session_local
from backend.core.schema_migrator import upgrade_schema
from backend.models import SignTaskConfig, SignTaskRun, User
from backend.services.sign_task_executor import get_backend_user_signer_class
from backend.services.sign_tasks import get_sign_task_service
from backend.utils.account_locks import get_account_lock
from tg_signer.core import Client, SignConfigV3, UserSigner
from tg_signer.event_runner import EventRunStatus, SignEventRunner

assert (connect, invoke, handle) == (
    sqlite3.connect,
    pyrogram.Client.invoke,
    pyrogram.Client.handle_updates,
)
assert Settings().database_url == url
with patch.dict(os.environ, {"DATABASE_URL": url}):
    del os.environ["APP_DATABASE_URL"]
    assert Settings().database_url == url
legacy = {"chats": [{"chat_id": 123, "sign_text": "/sign"}], "sign_at": "09:00"}
converted, changed = SignConfigV3.load(legacy)
assert changed and converted.chats[0].actions[0].text == "/sign"
assert (
    SignConfigV3.load(json.loads(json.dumps(converted.to_jsonable())))[0] == converted
)


def make_signer(cls, account, **kwargs):
    return cls(
        account=account, session_dir=data.name, workdir=data.name,
        api_id=123, api_hash="test", in_memory=True, **kwargs,
    )


async def check_session(signer, expected_loop=None):
    if expected_loop is not None:
        assert asyncio.get_running_loop() is expected_loop
    assert isinstance(signer.app, pyrogram.Client)
    await signer.app.storage.open()
    try:
        assert signer.app.storage.in_memory
    finally:
        await signer.app.storage.close()


async def storage_check():
    for disabled in (True, False):
        signer = make_signer(get_backend_user_signer_class(), f"backend-{disabled}", no_updates=disabled)
        assert signer.app.no_updates is disabled
        await check_session(signer, asyncio.get_running_loop())
    client = Client("local", workdir=Path(data.name), api_id=123, api_hash="test")
    await client.storage.open()
    try:
        assert client.storage.conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
    finally:
        await client.storage.close()


sync_signer = make_signer(UserSigner, "sync")
sync_signer.app_run(check_session(sync_signer))
with asyncio.Runner() as runner:
    loop = runner.get_loop()
    external = make_signer(UserSigner, "external", loop=loop)
    external.app_run(check_session(external, loop))
    assert not loop.is_closed()

engine = get_engine()
assert upgrade_schema(engine) == 6
recovery = verify_migration_recovery(engine)
password = "Migration123!"
stored = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
totp = pyotp.TOTP(pyotp.random_base32())
insert_started = time.time()
with engine.begin() as db:
    db.exec_driver_sql("ALTER TABLE sign_task_runs DROP COLUMN flow_truncated")
    db.exec_driver_sql("UPDATE schema_version SET version=2")
    db.exec_driver_sql("DROP TABLE sign_task_executions")
    db.execute(
        User.__table__.insert(),
        dict(username="admin", password_hash=stored, totp_secret=totp.secret),
    )
    db.execute(
        SignTaskConfig.__table__.insert(),
        dict(
            account_name="alpha",
            task_name="sign",
            enabled=True,
            sign_at="09:00",
            config_json=json.dumps(legacy),
        ),
    )
with get_session_local()() as db:
    created_at = db.scalar(select(User.created_at))
    assert created_at.tzinfo is None
    assert insert_started <= created_at.replace(tzinfo=UTC).timestamp() <= time.time()
assert upgrade_schema(engine) == 6
with engine.begin() as db:
    db.exec_driver_sql("""INSERT INTO sign_task_executions
        (account_name, task_name, run_id, started_at) VALUES ('alpha','sign','aborted',CURRENT_TIMESTAMP)""")


def wait_until(predicate):
    deadline = time.monotonic() + 10
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def user_hash():
    with get_session_local()() as db:
        return db.scalar(select(User.password_hash))


def history():
    with get_session_local()() as db:
        return db.scalars(select(SignTaskRun.message).order_by(SignTaskRun.id)).all()


def pending():
    with engine.connect() as db:
        return db.exec_driver_sql("SELECT count(*) FROM sign_task_executions").scalar()


async def verify_actions(chat):
    events, sends, times = [], [], []

    async def send(chat_id, text, delete_after):
        assert chat_id == 123
        sends.append(text)
        times.append(time.monotonic())
        return SimpleNamespace(id=len(sends), date=None)

    runner = SignEventRunner(
        chat=chat,
        app=None,
        log=lambda *args, **kw: events.append(kw.get("event")),
        send_message=send,
        send_dice=send,
        request_callback_answer=None,
        get_ai_tools=None,
    )
    result = await asyncio.wait_for(runner.run(), 4)
    assert result.status == EventRunStatus.SUCCESS
    assert sends == ["/sign", "done"] and times[1] - times[0] >= 0.95
    assert events.count("event_engine_wait_completed") == 1
    return dict(sent=sends, wait_completed=True)


attempts = 0
original = scheduler.apply_task_job
blocked = True


def register(*a, **kw):
    global attempts
    attempts += 1
    if blocked:
        raise RuntimeError("synthetic registration failure")
    return original(*a, **kw)


with patch.object(scheduler, "apply_task_job", register), TestClient(main.app) as http:
    wait_until(lambda: attempts > 0)
    assert http.get("/readyz").status_code == 503
    assert http.get("/healthz").status_code == 200
    blocked = False
    wait_until(lambda: http.get("/readyz").status_code == 200)
    assert (
        attempts >= 2
        and len(history()) == 1
        and "中断" in history()[0]
        and pending() == 0
    )
    http.portal.call(scheduler.scheduler.pause)
    http.portal.call(storage_check)
    credentials = dict(username="admin", password=password)
    assert http.post("/api/auth/login", json=credentials).status_code == 401
    assert user_hash() == stored
    login = http.post("/api/auth/login", json=dict(credentials, totp_code=totp.now()))
    assert login.status_code == 200, login.text
    assert user_hash().startswith("$argon2id$")
    http.headers.update(
        {
            "Authorization": "Bearer " + login.json()["access_token"],
            "X-CSRF-Token": http.cookies["tg-signer-csrf"],
        }
    )
    assert http.get("/api/auth/me").status_code == 200
    actions = [
        {"action": 1, "text": "/sign"},
        {"action": 10, "seconds": 1},
        {"action": 1, "text": "done"},
    ]
    chat = dict(chat_id=123, name="group", actions=actions, event_history_limit=0)
    task = dict(name="sequence", account_name="alpha", sign_at="09:00", chats=[chat])
    created = http.post("/api/sign-tasks", json=task)
    assert created.status_code == 201, created.text
    sequence = "/api/sign-tasks/sequence?account_name=alpha"
    assert http.put(sequence, json={"retry_count": 1}).status_code == 200
    for invalid in (
        {"action": 10, "seconds": True},
        {"action": 10, "seconds": 301},
        {"action": 99},
    ):
        assert (
            http.put(
                sequence, json={"chats": [dict(chat, actions=[invalid])]}
            ).status_code
            == 422
        )
    saved = http.get(sequence).json()
    assert saved["retry_count"] == 1 and saved["chats"][0]["actions"] == actions
    config = SignConfigV3.model_validate(saved)
    executed = http.portal.call(verify_actions, config.chats[0])
    assert http.delete(sequence).status_code == 200
    path = "/api/sign-tasks/sign"
    assert (
        http.put(path + "?account_name=alpha", json={"retry_count": True}).status_code
        == 422
    )
    lock = get_account_lock("alpha")
    http.portal.call(lock.acquire)
    run = path + "/run?account_name=alpha"
    assert http.post(run).json()["started"]
    wait_until(lambda: pending() == 1)
    assert http.post(run).json()["code"] == "TASK_ALREADY_RUNNING"
    assert http.get("/readyz").status_code == 200

lock.release()
assert not get_sign_task_service().is_task_running("sign", "alpha")
assert scheduler.scheduler is None and pending() == 0 and len(history()) == 2
with TestClient(main.app) as http:
    wait_until(lambda: http.get("/readyz").status_code == 200)
    assert len(history()) == 2
    assert (
        http.post(
            "/api/auth/login", json=dict(credentials, totp_code=totp.now())
        ).status_code
        == 200
    )
with get_session_local()() as db:
    assert db.scalar(select(User.totp_secret)) == totp.secret


def verify_recovery():
    from backend.core.security import hash_password
    from backend.services.users import ensure_admin

    boundary = "Aa3" + "x" * 125
    old = boundary + "z"
    with get_session_local()() as db, patch.dict(os.environ, {"ADMIN_PASSWORD": old}):
        db.query(User).delete()
        try:
            ensure_admin(db)
        except RuntimeError as exc:
            assert "128" in str(exc)
        else:
            raise AssertionError("oversized initial password accepted")
        db.rollback()
    with engine.begin() as db:
        db.execute(User.__table__.insert(), dict(username="long", password_hash=hash_password(old)))
        for account, raw in (("alpha", "{"), ("beta", "[]")):
            db.execute(SignTaskConfig.__table__.insert(), dict(
                account_name=account, task_name="broken", enabled=True,
                sign_at="09:00", config_json=raw,
            ))

    with TestClient(main.app) as client:
        def login_as(password):
            return client.post("/api/auth/login", json={"username": "long", "password": password})

        response = login_as(old)
        assert response.status_code == 200
        client.headers.update({
            "Authorization": "Bearer " + response.json()["access_token"],
            "X-CSRF-Token": client.cookies["tg-signer-csrf"],
        })
        change = "/api/user/password"
        assert client.put(change, json={"old_password": old, "new_password": old + "a"}).status_code in (400, 422)
        assert client.put(change, json={"old_password": old, "new_password": boundary}).status_code == 200

        status = "/api/sign-tasks/scheduler/status"
        alpha = "?account_name=alpha"
        wait_until(lambda: main.app.state.startup_error)
        assert client.get("/readyz").status_code == 503
        assert client.get(status).json()["sync_failures"] == 2
        scoped = client.get(status + alpha).json()
        assert scoped["sync_failures"] == 1
        good = scoped["sign_tasks"][0]
        assert good["job_exists"] and good["task_name"] == "sign"
        job = scheduler.scheduler.get_job(good["job_id"])
        assert [t["name"] for t in client.get("/api/sign-tasks" + alpha).json()] == ["sign"]
        with engine.begin() as db:
            db.execute(SignTaskConfig.__table__.update().where(
                SignTaskConfig.task_name == "broken"
            ).values(config_json=json.dumps(legacy)))
        wait_until(lambda: client.get("/readyz").status_code == 200)
        assert scheduler.scheduler.get_job(good["job_id"]) is job
        assert client.get(status).json()["sync_failures"] == 0
        assert len(client.get(status).json()["sign_tasks"]) == 3
        client.portal.call(scheduler.scheduler.pause)

        with engine.begin() as db:
            db.exec_driver_sql("""CREATE TRIGGER block_history BEFORE INSERT ON sign_task_runs
                BEGIN SELECT RAISE(ABORT, 'synthetic history outage'); END""")
            db.exec_driver_sql("CREATE TABLE claims (run_id TEXT)")
            db.exec_driver_sql("""CREATE TRIGGER count_claims AFTER INSERT ON sign_task_executions
                BEGIN INSERT INTO claims VALUES (NEW.run_id); END""")
        before = len(history())
        assert client.post(run).json()["started"]
        wait_until(lambda: client.get(path + "/status" + alpha).json().get("history_pending"))
        assert pending() == 1 and len(history()) == before
        assert client.get("/readyz").status_code == 503
        assert client.post(run).json()["code"] == "TASK_HISTORY_PENDING"
        assert client.get(status + alpha).json()["pending_history"] == 1
        with engine.begin() as db:
            restored = time.time()
            db.exec_driver_sql("DROP TRIGGER block_history")
        wait_until(lambda: client.get("/readyz").status_code == 200)
        assert pending() == 0 and len(history()) == before + 1
        assert client.get(status + alpha).json()["pending_history"] == 0
        with engine.connect() as db:
            assert db.exec_driver_sql("SELECT count(*) FROM claims").scalar() == 1
            stamp = db.scalar(select(SignTaskRun.created_at).order_by(SignTaskRun.id.desc()))
            assert stamp.replace(tzinfo=UTC).timestamp() <= restored
        assert login_as(boundary).status_code == 200
    return {"isolated_configs": 2, "history_claims": 1, "password_boundary": len(boundary)}


recovery_checks = verify_recovery()
engine.dispose()
args.output.mkdir(parents=True, exist_ok=True)
result = dict(
    passed=True,
    python=sys.version.split()[0],
    schema=6,
    migration=recovery,
    recovery_checks=recovery_checks,
    actions=executed,
    login_upgrade=True,
    totp_preserved=True,
    db_naive_utc=True,
    retry_attempts=attempts,
    recovered_once=True,
    shutdown_drained=True,
    sqlite_timeout_ms=30000,
    signer_startup=["sync", "external_loop", "backend_updates", "backend_no_updates"],
)
(args.output / "runtime-upgrade.json").write_text(json.dumps(result, indent=2) + "\n")
print(json.dumps(result))
