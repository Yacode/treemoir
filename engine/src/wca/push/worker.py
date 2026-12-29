"""Background push worker: schedule due tasks, process manual requests and keyword alerts."""
from __future__ import annotations

import signal
import sys
import time
import traceback
from datetime import datetime
from typing import Any

from . import engine
from .store import PushStore, now_ts

SCHEDULE_GRACE_SECONDS = 6 * 3600
ALERT_INTERVAL_SECONDS = 8


def _iso(ts: int | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else now_ts()).astimezone().isoformat(timespec="seconds")


def _next_run(store: PushStore, now: int) -> int | None:
    nxt: int | None = None
    for task in store.list_tasks():
        if not task.get("enabled"):
            continue
        slot = store.next_schedule_slot(task, now)
        if slot and (nxt is None or slot < nxt):
            nxt = slot
    return nxt


def _claim_due_scheduled(store: PushStore, now: int) -> list[tuple[dict[str, Any], int]]:
    """Return at most one latest due slot per enabled task, claiming all slots in the grace window."""
    due: list[tuple[dict[str, Any], int]] = []
    grace_start = now - SCHEDULE_GRACE_SECONDS
    conn = store.connect()
    try:
        for task in store.list_tasks():
            if not task.get("enabled"):
                continue
            slots = store.scheduled_slots(task, grace_start, now)
            if not slots:
                continue
            fired = {
                int(r[0]) for r in conn.execute(
                    "SELECT scheduled_for FROM task_schedule_fires WHERE task_id=?", (int(task["id"]),)
                ).fetchall()
            }
            unfired = [s for s in slots if s not in fired]
            if not unfired:
                continue
            latest = max(unfired)
            # Claim all missed slots so older ones aren't fired in a later loop.
            conn.executemany(
                "INSERT OR IGNORE INTO task_schedule_fires(task_id, scheduled_for, fired_at) VALUES(?,?,?)",
                [(int(task["id"]), int(s), now) for s in unfired],
            )
            conn.commit()
            due.append((task, latest))
    finally:
        conn.close()
    return due


def _claim_manual_requests(store: PushStore, limit: int = 5) -> list[dict[str, Any]]:
    now = now_ts()
    conn = store.connect()
    try:
        rows = conn.execute(
            "SELECT * FROM run_requests WHERE status='pending' ORDER BY id ASC LIMIT ?", (limit,)
        ).fetchall()
        claimed: list[dict[str, Any]] = []
        for r in rows:
            cur = conn.execute(
                "UPDATE run_requests SET status='running', claimed_at=? WHERE id=? AND status='pending'",
                (now, int(r["id"])),
            )
            if cur.rowcount == 1:
                d = dict(r)
                d["status"] = "running"
                claimed.append(d)
        conn.commit()
        return claimed
    finally:
        conn.close()


def _finish_request(store: PushStore, request_id: int, *, ok: bool, run_id: int | None, error: str) -> None:
    conn = store.connect()
    try:
        conn.execute(
            "UPDATE run_requests SET status=?, finished_at=?, run_id=?, error=? WHERE id=?",
            ("done" if ok else "failed", now_ts(), run_id, error[:1000], int(request_id)),
        )
        conn.commit()
    finally:
        conn.close()


def _run_compact(run: dict[str, Any] | None) -> dict[str, Any] | None:
    if not run:
        return None
    report = run.get("report") or {}
    return {
        "id": run.get("id"),
        "task_id": run.get("task_id"),
        "task_name": run.get("task_name"),
        "trigger": run.get("trigger"),
        "status": run.get("status"),
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
        "message_count": run.get("message_count"),
        "keyword_hit_count": run.get("keyword_hit_count"),
        "cross_hit_count": run.get("cross_hit_count"),
        "bark_status": run.get("bark_status"),
        "error": run.get("error"),
        "overview": (report.get("overview") or "")[:240] if isinstance(report, dict) else "",
    }


def main() -> int:
    stop = False

    def on_signal(signum: int, _frame: Any) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    store = PushStore()
    pid = __import__("os").getpid()
    state: dict[str, Any] = {
        "pid": pid,
        "updatedAt": _iso(),
        "running": True,
        "currentTaskId": None,
        "currentTaskName": "",
        "currentAction": "",
        "lastRun": None,
        "lastAlert": None,
        "lastError": None,
        "nextRunAt": None,
        "nextRunText": None,
    }

    def flush_status() -> None:
        now = now_ts()
        try:
            state["updatedAt"] = _iso(now)
            nxt = _next_run(store, now)
            state["nextRunAt"] = nxt
            state["nextRunText"] = engine.fmt_ts(nxt) if nxt else None
            state["enabledTasks"] = sum(1 for t in store.list_tasks() if t.get("enabled"))
            store.write_status(state)
        except Exception as exc:  # pragma: no cover
            print(f"[push] status write error: {exc}", file=sys.stderr, flush=True)

    print(f"[push] worker started pid={pid} home={store.home}", flush=True)
    flush_status()
    last_alert_scan = 0.0
    last_status = 0.0
    while not stop:
        try:
            now = now_ts()
            # 1) manual requests from the Web UI
            for req in _claim_manual_requests(store):
                task = store.get_task(int(req["task_id"]))
                name = task["name"] if task else f"#{req['task_id']}"
                state.update(currentTaskId=int(req["task_id"]), currentTaskName=name, currentAction="manual")
                flush_status()
                try:
                    # Manual trigger is an explicit user action: rebuild from the current
                    # configured window even if those messages were delivered before.
                    run = engine.execute_task(store, int(req["task_id"]), trigger=str(req.get("trigger") or "manual"), ignore_seen=True)
                    ok = str(run.get("status")) in ("sent", "skipped")
                    _finish_request(store, int(req["id"]), ok=ok, run_id=int(run.get("id") or 0), error=str(run.get("error") or ""))
                    state["lastRun"] = _run_compact(run)
                    if run.get("error"):
                        state["lastError"] = str(run.get("error"))[:500]
                except Exception as exc:  # noqa: BLE001
                    _finish_request(store, int(req["id"]), ok=False, run_id=None, error=str(exc))
                    state["lastRun"] = {"task_id": req["task_id"], "task_name": name, "status": "error", "error": str(exc)[:500]}
                    state["lastError"] = str(exc)[:500]
                finally:
                    state.update(currentTaskId=None, currentTaskName="", currentAction="")
                    flush_status()

            # 2) scheduled tasks (catch up once within the grace window)
            for task, slot in _claim_due_scheduled(store, now_ts()):
                state.update(currentTaskId=int(task["id"]), currentTaskName=task["name"], currentAction="schedule")
                flush_status()
                try:
                    run = engine.execute_task(store, int(task["id"]), trigger="schedule", scheduled_for=slot)
                    state["lastRun"] = _run_compact(run)
                    if run.get("error"):
                        state["lastError"] = str(run.get("error"))[:500]
                except Exception as exc:  # noqa: BLE001
                    state["lastRun"] = {"task_id": task["id"], "task_name": task["name"], "status": "error", "error": str(exc)[:500]}
                    state["lastError"] = str(exc)[:500]
                finally:
                    state.update(currentTaskId=None, currentTaskName="", currentAction="")
                    flush_status()

            # 3) keyword instant alerts
            if time.time() - last_alert_scan >= ALERT_INTERVAL_SECONDS:
                last_alert_scan = time.time()
                tasks = store.list_tasks()
                for task in tasks:
                    if not task.get("enabled"):
                        continue
                    if not any(
                        w.get("enabled", 1) and str(w.get("action") or "report") in ("alert", "both")
                        for w in (task.get("watch_keywords") or [])
                    ):
                        continue
                    if task.get("quiet_start") and engine.in_quiet_hours(task.get("quiet_start"), task.get("quiet_end"), now_ts()):
                        store.set_alert_cursor(int(task["id"]), now_ts())
                        continue
                    try:
                        res = engine.run_keyword_alerts(store, task)
                        if res.get("sent"):
                            state["lastAlert"] = {"task_id": task["id"], "task_name": task["name"], "sent": res.get("sent"), "at": now_ts()}
                            flush_status()
                        if res.get("error") or res.get("errors"):
                            state["lastError"] = str(res.get("error") or (res.get("errors") or [""])[0])[:500]
                    except Exception as exc:  # noqa: BLE001
                        state["lastError"] = f"关键词提醒失败：{str(exc)[:400]}"
                        print(f"[push] alert error task={task['id']}: {exc}", flush=True)

            now = time.time()
            if now - last_status >= 10:
                last_status = now
                flush_status()
        except Exception as exc:  # pragma: no cover - keep worker alive
            state["lastError"] = f"{type(exc).__name__}: {exc}"[:500]
            traceback.print_exc()
            try:
                flush_status()
            except Exception:
                pass
        # Sleep ~1s but wake promptly on signals.
        for _ in range(10):
            if stop:
                break
            time.sleep(0.1)
    state["running"] = False
    state["currentTaskId"] = None
    state["currentAction"] = ""
    state["stoppedAt"] = _iso()
    try:
        flush_status()
    except Exception:
        pass
    print(f"[push] worker stopped pid={pid}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
