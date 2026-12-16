"""Authenticated panel acceptance on disposable SQLite. See README for baseline mode.

Failures covered: loading unused event bodies, queries per task, unrelated scheduler
writes, lost or reordered export lines, cross-account changes, disabled state lost
on backup, invalid schedules, stale timers, malformed cached rows and partial clears.
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import os
import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from threading import Event
from unittest.mock import patch

parser = argparse.ArgumentParser()
parser.add_argument("--output", type=Path, required=True)
parser.add_argument("--baseline-root", type=Path)
parser.add_argument("--samples", type=int, default=3)
args = parser.parse_args()
root = args.baseline_root or Path(__file__).resolve().parents[2]
if args.samples < 1:
    parser.error("--samples must be positive")
if not (root / "backend/main.py").is_file():
    parser.error("source root must contain backend/main.py")
sys.path.insert(0, str(root.resolve()))
data = tempfile.TemporaryDirectory(prefix="panel-scale-")
atexit.register(data.cleanup)
os.environ.update(
    APP_DATA_DIR=data.name,
    APP_DATABASE_URL=f"sqlite:///{data.name}/test.db",
    APP_SECRET_KEY="isolated-scale-verification",
    APP_TIMEZONE="UTC",
    ADMIN_PASSWORD="ScaleAcceptance123!",
    TG_API_ID="1234",
    TG_API_HASH="synthetic",
)

from fastapi.testclient import TestClient
from sqlalchemy import event, insert, update

import backend.scheduler as jobs
from backend.core.database import get_engine
from backend.main import app
from backend.models.account_session import AccountSession
from backend.models.sign_task_config import SignTaskConfig as Config
from backend.models.sign_task_run import SignTaskRun as Run

engine = get_engine()
tasks, depth, events, other = 20, 100, 200, 500
result = {
    "tasks": tasks,
    "runs_per_task": depth,
    "events_per_run": events,
    "other_tasks": other,
    "python": sys.version.split()[0],
}
config = {"chats": [{"chat_id": 123, "actions": [{"action": 1, "text": "/sign"}]}]}
items = json.dumps(
    [
        {
            "event": "log",
            "text": f"message {i}",
            "level": "info",
            "stage": "message",
            "meta": {},
            "text_visible": True,
        }
        for i in range(events)
    ]
)
summary = json.dumps({"run_summary": {"status": "success"}, "flow_event_counts": {"log": events}})
stamp = datetime.now(timezone.utc).replace(
    tzinfo=None, hour=0, minute=0, second=0, microsecond=0
) - timedelta(days=1)
sql = []


def seed():
    with engine.begin() as db:
        for account, count in (("alpha", tasks), ("beta", other)):
            db.execute(
                insert(AccountSession), {"account_name": account, "session_string": "synthetic"}
            )
            db.execute(
                insert(Config),
                [
                    dict(
                        account_name=account,
                        task_name=f"t@{i}",
                        enabled=False,
                        sign_at="09:00",
                        config_json=json.dumps(config),
                    )
                    for i in range(count)
                ],
            )
        for i in range(tasks):
            db.execute(
                insert(Run),
                [
                    dict(
                        account_name="alpha",
                        task_name=f"t@{i}",
                        created_at=stamp,
                        success=True,
                        message=f"完成 {i}/{n}",
                        flow_items=items,
                        flow_logs='["text: done"]',
                        flow_line_count=1,
                        summary_json=summary,
                    )
                    for n in range(depth)
                ],
            )
        db.execute(
            insert(Run),
            dict(account_name="beta", task_name="t@0", success=False, message="other account"),
        )


@event.listens_for(engine, "before_cursor_execute")
def record(conn, cursor, statement, parameters, context, many):
    sql.append(statement.lower())


def measure(name, request):
    samples = []
    for i in range(args.samples + 1):
        sql.clear()
        start = time.perf_counter()
        response = request()
        elapsed = (time.perf_counter() - start) * 1000
        assert response.status_code == 200, response.text[:500]
        if i:
            samples.append(round(elapsed, 3))
    result[name] = dict(
        ms=samples, median_ms=statistics.median(samples), sql=len(sql), bytes=len(response.content)
    )
    print(name, result[name], flush=True)
    return response


def benchmark(http):
    export = measure("export", lambda: http.get("/api/accounts/alpha/logs/export"))
    expected = (
        "Account Logs for: alpha\n"
        + "=" * 40
        + "\n\n"
        + "".join(
            f"[{stamp:%Y-%m-%d %H:%M:%S}] Task: t@{i} | Status: SUCCESS\nMessage: 完成 {i}/{n}\n"
            + "-" * 20
            + "\n"
            for i in reversed(range(tasks))
            for n in reversed(range(depth))
        )
    )
    assert export.content == expected.encode()
    result["export"]["sha256"] = hashlib.sha256(export.content).hexdigest()
    if not args.baseline_root:
        assert not any("flow_items" in s or "flow_logs" in s or "summary_json" in s for s in sql)
    logs = measure("account_logs", lambda: http.get("/api/accounts/alpha/logs?limit=100"))
    assert len(logs.json()) == 100
    assert all(
        row["flow_event_counts"] == {"log": events} and row["bot_message"] == "done"
        for row in logs.json()
    )
    result["account_logs"]["sha256"] = hashlib.sha256(logs.content).hexdigest()
    if not args.baseline_root:
        assert not any("flow_items" in statement for statement in sql)
    report = measure(
        "diagnostics",
        lambda: http.get("/api/sign-tasks/event-engine/report?account_name=alpha&history_limit=1"),
    ).json()
    assert report["task_count"] == tasks
    for target in report["targets"]:
        task = target["tasks"][0]
        assert [r["message"] for r in task["runs"]] == [f"完成 {task['task_name'][2:]}/{depth - 1}"]
    if not args.baseline_root:
        assert len(sql) <= 5
    backup = measure("backup", lambda: http.get("/api/config/export/all")).json()
    assert len(backup["signs"]) == tasks + other
    if not args.baseline_root:
        assert len(sql) <= 6 and not backup["signs"]["t@0@alpha"]["enabled"]
    # The old dashboard fetched account profiles and all tasks in parallel.
    with ThreadPoolExecutor(max_workers=1) as pool:

        def dashboard():
            if args.baseline_root:
                profiles = pool.submit(http.get, "/api/accounts")
                task_list = http.get("/api/sign-tasks")
                assert profiles.result().status_code == 200
                return task_list
            return http.get("/api/accounts")

        rows = measure("dashboard", dashboard).json()
    if args.baseline_root:
        assert len(rows) == tasks + other
    else:
        assert {a["name"]: a["task_count"] for a in rows["accounts"]} == {
            "alpha": tasks,
            "beta": other,
        }
        assert not any("config_json" in s or "sign_task_runs" in s for s in sql)
    revision = "/api/sign-tasks/t@1/history/state?account_name=beta"
    before = http.get(revision).json()
    edits = iter(2 - i % 2 for i in reversed(range(args.samples + 1)))
    edit = measure(
        "edit",
        lambda: http.put(
            "/api/sign-tasks/t@0?account_name=alpha", json={"retry_count": next(edits)}
        ),
    )
    assert edit.json()["retry_count"] == 2 and not edit.json()["enabled"]
    if not args.baseline_root:
        assert len(sql) <= 7 and http.get(revision).json() == before
    return backup


def history_failures(http):
    from backend.services.sign_tasks import get_sign_task_service

    with engine.begin() as db:
        db.execute(
            update(Run)
            .where(Run.id.in_(range(depth, depth * tasks + 1, depth)))
            .values(summary_json="{")
        )
    sql.clear()
    listing = http.get("/api/sign-tasks?account_name=alpha").json()
    assert len(listing) == tasks and all(
        t["last_run"]["flow_event_counts"] == {"log": events} for t in listing
    )
    assert len(sql) <= 5, len(sql)
    result["damaged_summary_queries"] = len(sql)

    service = get_sign_task_service()
    with engine.begin() as db:
        db.exec_driver_sql("""CREATE TRIGGER reject_summary BEFORE UPDATE OF config_json
            ON sign_task_configs WHEN NEW.account_name='beta'
            BEGIN SELECT RAISE(ABORT, 'synthetic cache failure'); END""")
    try:
        service._save_run_info("t@2", True, "survived", "beta")
    finally:
        with engine.begin() as db:
            db.exec_driver_sql("DROP TRIGGER reject_summary")
    assert (
        http.get("/api/sign-tasks/t@2?account_name=beta").json()["last_run"]["message"]
        == "survived"
    )
    result["cache_failure"] = "passed"


def concurrent_clear(http):
    from backend.services.sign_tasks import get_sign_task_service

    get_sign_task_service()._save_run_info("t@1", True, "old", "alpha")
    clearing, editing = Event(), Event()

    def after_delete(conn, cursor, statement, *args):
        if statement.lower().startswith("delete from sign_task_runs"):
            clearing.set()
            assert editing.wait(5)

    def before_write(conn, cursor, statement, *args):
        if statement.lower().startswith(("begin immediate", "update sign_task_configs")):
            editing.set()

    event.listen(engine, "after_cursor_execute", after_delete)
    event.listen(engine, "before_cursor_execute", before_write)
    path = "/api/sign-tasks/t@1?account_name=alpha"
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            clear = pool.submit(http.post, "/api/accounts/alpha/logs/clear")
            assert clearing.wait(5)
            assert http.put(path, json={"retry_count": 4}).status_code == 200
            assert clear.result().json()["cleared"] == 1
    finally:
        event.remove(engine, "after_cursor_execute", after_delete)
        event.remove(engine, "before_cursor_execute", before_write)
    saved = http.get(path).json()
    assert saved["retry_count"] == 4 and saved["last_run"] is None
    result["concurrent_clear"] = "passed"


def boundaries(http, backup):
    path = "/api/sign-tasks/t@0"
    scoped = path + "?account_name=alpha"
    assert http.get(path).status_code == 409
    assert http.put(path, json={"retry_count": 3}).status_code == 409
    assert http.delete("/api/config/sign/t@0").status_code == 409
    assert http.get("/api/config/export/sign/t@0").status_code == 409
    assert http.put(scoped, json={"sign_at": "25:90"}).status_code == 400
    assert http.get(scoped).json()["sign_at"] == "09:00"
    for field in (
        {"event_timeout": "inf"},
        {"chat_id": 1.2},
        {"actions": [{"action": 1.5, "text": "/bad"}]},
    ):
        assert (
            http.put(scoped, json={"chats": [{**config["chats"][0], **field}]}).status_code == 422
        )
    assert http.post("/api/config/settings", json={"log_retention_days": 10**20}).status_code == 400
    assert (
        http.post(
            "/api/sign-tasks",
            json={**config, "name": "t@0", "sign_at": "12:00", "account_name": "alpha"},
        ).status_code
        == 409
    )
    assert http.get(scoped).json()["retry_count"] == 2
    for value in (
        [],
        {"config": None},
        {"config": {**config, "account_name": "../bad", "sign_at": "09:00"}},
    ):
        assert (
            http.post(
                "/api/config/import/sign", json={"config_json": json.dumps(value)}
            ).status_code
            == 400
        )
    single = {"signs": {"t@0@alpha": backup["signs"]["t@0@alpha"]}}
    skipped = http.post("/api/config/import/all", json={"config_json": json.dumps(single)}).json()
    assert skipped["signs_skipped"] == 1 and not skipped["errors"]
    assert http.get(scoped).json()["retry_count"] == 2
    legacy = {**config, "chats": [{**config["chats"][0], "event_timeout": "inf"}]}
    invalid = {
        "task_name": "t@0",
        "config": {**legacy, "account_name": "alpha", "sign_at": "12:00"},
    }
    assert (
        http.post("/api/config/import/sign", json={"config_json": json.dumps(invalid)}).status_code
        == 400
    )
    with engine.begin() as db:
        db.execute(
            update(Config)
            .filter_by(account_name="alpha", task_name="t@0")
            .values(config_json=json.dumps(legacy))
        )
    sql.clear()
    assert http.get(scoped).json()["chats"][0].get("event_timeout") is None
    assert not any(s.startswith("update") for s in sql)
    imported = http.post(
        "/api/config/import/all", json={"overwrite": True, "config_json": json.dumps(single)}
    )
    assert imported.json()["signs_imported"] == 1
    assert not http.get(scoped).json()["enabled"] and http.get(scoped).json()["retry_count"] == 0
    with engine.begin() as db:
        db.execute(update(Run).where(Run.id == depth).values(summary_json="{"))
        db.execute(update(Run).where(Run.id == depth - 1).values(flow_items="null", flow_logs="{}"))
    assert http.get(scoped).json()["last_run"]["flow_event_counts"] == {"log": events}
    history = http.get(path + "/history?account_name=alpha&limit=2").json()
    assert len(history) == 2 and history[1]["flow_items"] == []
    assert history[0]["time"] == history[1]["time"]
    assert [entry["id"] for entry in history] == [depth, depth - 1]
    history_failures(http)
    logs = http.get("/api/accounts/alpha/logs?limit=1").json()
    assert logs[0]["bot_message"] == "done"

    # Paused scheduler, synthetic future one-shot. No Telegram calls.
    class AfterMidnight(datetime):
        @classmethod
        def now(cls, tz=None):
            return (
                (stamp + timedelta(days=1, minutes=15)).replace(tzinfo=timezone.utc).astimezone(tz)
            )

    window = {"execution_mode": "range", "range_start": "23:00", "range_end": "01:00"}
    assert http.put(scoped, json=window).status_code == 200
    with patch.object(jobs, "datetime", AfterMidnight):
        assert (
            http.patch(
                path + "/enabled", json={"account_name": "alpha", "enabled": True}
            ).status_code
            == 200
        )

    def status():
        rows = http.get("/api/sign-tasks/scheduler/status?account_name=alpha").json()["sign_tasks"]
        return next(row for row in rows if row["task_name"] == "t@0")

    scheduled = status()["next_scheduled_at"]
    assert scheduled
    planned = datetime.fromisoformat(scheduled)
    assert (
        AfterMidnight.now(timezone.utc)
        <= planned
        <= AfterMidnight.now(timezone.utc).replace(hour=1, minute=0)
    )
    with patch.object(jobs, "datetime", AfterMidnight):
        assert http.put(scoped, json={"retry_count": 1}).status_code == 200
        assert status()["next_scheduled_at"] == scheduled
        saved = json.loads(http.get("/api/config/export/sign/t@0?account_name=alpha").text)

        def restore():
            return http.post(
                "/api/config/import/sign",
                json={"account_name": "alpha", "config_json": json.dumps(saved)},
            )

        assert restore().status_code == 200
        assert status()["next_scheduled_at"] == scheduled
        saved["config"]["range_end"] = "00:30"
        with patch.object(jobs.random, "uniform", return_value=60):
            assert restore().status_code == 200
        new_plan = status()["next_scheduled_at"]
        assert datetime.fromisoformat(new_plan) == AfterMidnight.now(timezone.utc) + timedelta(
            minutes=1
        )
        bulk = {"signs": {"t@0@alpha": saved["config"]}}
        assert (
            http.post(
                "/api/config/import/all", json={"overwrite": True, "config_json": json.dumps(bulk)}
            ).json()["signs_imported"]
            == 1
        )
        assert status()["next_scheduled_at"] == new_plan

        def rebuild_schedule():
            http.portal.call(jobs.remove_sign_task_job, "alpha", "t@0")
            empty = status()
            assert not empty["job_exists"] and not empty["execution_job_exists"]
            http.portal.call(partial(jobs.sync_jobs, schedule_range_catchup=True))
            return status()

        restored = rebuild_schedule()
        assert restored["job_exists"] and restored["execution_job_exists"]
        assert restored["next_scheduled_at"] == new_plan
        previous = status()
        with patch.object(
            jobs.scheduler, "add_job", side_effect=RuntimeError("synthetic scheduler failure")
        ):
            assert (
                http.post(
                    "/api/sign-tasks",
                    json={
                        **config,
                        "name": "rollback",
                        "account_name": "alpha",
                        "sign_at": "08:00",
                    },
                ).status_code
                == 503
            )
            assert http.get("/api/sign-tasks/rollback?account_name=alpha").status_code == 404
            assert (
                http.put(scoped, json={"execution_mode": "fixed", "sign_at": "12:00"}).status_code
                == 503
            )
            saved["config"]["retry_count"] = 9
            assert restore().status_code == 503
            assert (
                http.patch(
                    "/api/sign-tasks/t@1/enabled", json={"account_name": "alpha", "enabled": True}
                ).status_code
                == 503
            )
        assert not http.get("/api/sign-tasks/t@1?account_name=alpha").json()["enabled"]
        assert status() == previous and http.get(scoped).json()["retry_count"] == 1

        def fail_commit(conn):
            raise RuntimeError("synthetic commit failure")

        event.listen(engine, "commit", fail_commit)
        try:
            assert (
                http.put(scoped, json={"execution_mode": "fixed", "sign_at": "12:00"}).status_code
                >= 500
            )
        finally:
            event.remove(engine, "commit", fail_commit)
        assert status() == previous and http.get(scoped).json()["execution_mode"] == "range"
        # Simulate a completed run whose cached summary was never updated.
        with engine.begin() as db:
            db.execute(
                update(Run)
                .where(Run.id == depth)
                .values(created_at=stamp + timedelta(days=1, minutes=14))
            )
        restored = rebuild_schedule()
        assert restored["job_exists"] and not restored["execution_job_exists"]
        assert http.get(scoped).json()["next_scheduled_at"] is None
    result["startup_restore"] = "passed"
    result["schedule_rollback"] = "passed"
    result["import_window"] = "passed"
    assert http.put(scoped, json={"execution_mode": "fixed", "sign_at": "07:30"}).status_code == 200
    assert status()["job_exists"] and not status()["execution_job_exists"]
    # A timer already handed to the event loop must not execute after an edit.
    from backend.services.sign_tasks import get_sign_task_service

    with patch.object(get_sign_task_service(), "run_task_with_logs") as run:
        http.portal.call(partial(jobs._execute_sign_task, "alpha", "t@0", expected_at=planned))
        run.assert_not_called()
    assert (
        http.patch(path + "/enabled", json={"account_name": "alpha", "enabled": False}).status_code
        == 200
    )
    assert not status()["job_exists"]
    assert http.delete("/api/config/sign/t@0?account_name=alpha").status_code == 200
    assert http.get(scoped).status_code == 404
    assert http.get(path).json()["account_name"] == "beta"
    assert (
        http.get("/api/sign-tasks/canary/report?account_name=alpha&history_limit=2").json()[
            "task_count"
        ]
        == tasks - 1
    )
    cleared = http.post("/api/accounts/alpha/logs/clear")
    assert cleared.json()["cleared"] == tasks * depth
    assert http.get("/api/accounts/alpha/logs").json() == []
    assert [r["message"] for r in http.get("/api/accounts/beta/logs").json()] == [
        "survived",
        "other account",
    ]
    concurrent_clear(http)
    result["boundaries"] = "passed"


with TestClient(app, raise_server_exceptions=False) as client:
    for _ in range(200):
        if client.get("/readyz").status_code == 200:
            break
        time.sleep(0.05)
    assert client.get("/readyz").status_code == 200
    client.portal.call(jobs.scheduler.pause)
    seed()
    login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "ScaleAcceptance123!"}
    )
    assert login.status_code == 200, login.text
    client.headers.update(
        {
            "Authorization": "Bearer " + login.json()["access_token"],
            "X-CSRF-Token": client.cookies["tg-signer-csrf"],
        }
    )
    saved = benchmark(client)
    if not args.baseline_root:
        boundaries(client, saved)
engine.dispose()
args.output.mkdir(parents=True, exist_ok=True)
filename = "baseline.json" if args.baseline_root else "panel-scale.json"
(args.output / filename).write_text(json.dumps(result, indent=2) + "\n")
