"""Web API adapter for push configuration. Called from wca.webui behind its auth gate."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from . import engine
from .store import PushStore, now_ts
from ..people_privacy import is_local_host


def _enrich_task(store: PushStore, task: dict[str, Any], now: int | None = None) -> dict[str, Any]:
    t = dict(task)
    try:
        nxt = store.next_schedule_slot(t, now)
    except Exception:
        nxt = None
    t["next_run_at"] = nxt
    t["next_run_text"] = engine.fmt_ts(nxt) if nxt else ""
    return t


def _state(store: PushStore, now: int | None = None) -> dict[str, Any]:
    now = int(now or now_ts())
    tasks = [_enrich_task(store, t, now) for t in store.list_tasks()]
    runs = store.list_runs(limit=30)
    return {
        "ok": True,
        "server_now": now,
        "llm_profiles": store.list_llm_profiles(),
        "bark_profiles": store.list_bark_profiles(),
        "tasks": tasks,
        "runs": runs,
        "worker": store.read_status(),
    }


def _chats(store: PushStore, params: dict[str, Any]) -> dict[str, Any]:
    q = str(params.get("q") or "").strip()
    limit = max(1, min(50, int(params.get("limit") or 20)))
    include_all = str(params.get("all") or "") in ("1", "true", "yes")
    db = engine.assets_db_path()
    if not db.is_file():
        raise FileNotFoundError(f"Treemoir不存在：{db}")
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        where = ["msg_count > 0"]
        args: list[Any] = []
        if not include_all:
            where.append("COALESCE(kind, 'other') NOT IN ('official', 'service', 'system')")
        if q:
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(display_name LIKE ? ESCAPE '\\' OR chat_id LIKE ? ESCAPE '\\')")
            args += [like, like]
        rows = conn.execute(
            "SELECT chat_id, display_name, kind, msg_count, last_ts FROM chats WHERE "
            + " AND ".join(where)
            + " ORDER BY last_ts DESC, msg_count DESC LIMIT ?",
            args + [limit],
        ).fetchall()
    finally:
        conn.close()
    items = [
        {
            "chat_id": r["chat_id"],
            "name": r["display_name"] or r["chat_id"],
            "kind": r["kind"],
            "is_group": str(r["chat_id"]).endswith("@chatroom"),
            "message_count": r["msg_count"],
            "last_ts": r["last_ts"],
            "last_time_text": engine.fmt_ts(r["last_ts"]),
        }
        for r in rows
    ]
    return {"ok": True, "items": items}


def handle(
    method: str,
    path: str,
    params: dict[str, Any] | None,
    body: dict[str, Any] | None,
    *,
    home: str | Path | None = None,
    store: PushStore | None = None,
) -> tuple[int, dict[str, Any]]:
    """Returns (http_status, payload). Never leaks secrets in responses or errors."""
    params = params or {}
    body = body if isinstance(body, dict) else {}
    try:
        st = store or PushStore(home)
        m = (method or "GET").upper()

        if path == "/api/push/state" and m == "GET":
            return 200, _state(st)
        if path == "/api/push/chats" and m == "GET":
            return 200, _chats(st, params)
        if path == "/api/push/runs" and m == "GET":
            if params.get("id"):
                run = st.get_run(int(params["id"]))
                if not run:
                    return 404, {"error": "not_found", "message": "推送记录不存在"}
                return 200, {"ok": True, "run": run}
            task_id = int(params["task_id"]) if str(params.get("task_id") or "").isdigit() else None
            limit = int(params.get("limit") or 30)
            return 200, {"ok": True, "runs": st.list_runs(task_id, limit)}

        if m != "POST":
            return 405, {"error": "method_not_allowed", "message": "不支持的请求方法"}

        # ---------------- LLM profiles
        if path == "/api/push/llm":
            pid = int(body["id"]) if body.get("id") not in (None, "", 0, "0") else None
            prof = st.save_llm_profile(body, pid)
            return 200, {"ok": True, "profile": prof}
        if path == "/api/push/llm/models":
            pid = int(body["profile_id"]) if str(body.get("profile_id") or "").isdigit() else None
            rid = int(body["route_id"]) if str(body.get("route_id") or "").isdigit() else None
            base_url = str(body.get("base_url") or "").strip()
            api_key = str(body.get("api_key") or "").strip()
            prof = st.get_llm_profile(pid) if pid else None
            route = None
            if prof and rid:
                route = next((r for r in (prof.get("routes") or []) if int(r.get("id") or 0) == rid), None)
            if not base_url:
                if route:
                    base_url = str(route.get("base_url") or "")
                elif prof:
                    base_url = str(prof.get("base_url") or "")
            if not api_key and not is_local_host(base_url):
                if rid and route:
                    api_key = str(route.get("api_key") or "")
                elif prof:
                    api_key = str(prof.get("api_key") or "")
            try:
                models = engine.fetch_models(base_url, api_key)
                return 200, {"ok": True, "models": models, "count": len(models), "base_url": base_url}
            except (ValueError, RuntimeError) as exc:
                return 200, {"ok": False, "error": str(exc)}
        mm = re.fullmatch(r"/api/push/llm/(\d+)/test", path)
        if mm:
            rid = int(body["route_id"]) if str(body.get("route_id") or "").isdigit() else None
            res = engine.test_llm_profile(st, int(mm.group(1)), rid)
            return 200, res
        mm = re.fullmatch(r"/api/push/llm/(\d+)/test-all", path)
        if mm:
            res = engine.test_all_llm_routes(st, int(mm.group(1)))
            return 200, res
        mm = re.fullmatch(r"/api/push/llm/(\d+)/delete", path)
        if mm:
            st.delete_llm_profile(int(mm.group(1)))
            return 200, {"ok": True}

        # ---------------- Bark profiles
        if path == "/api/push/bark/parse":
            try:
                parsed = engine.parse_bark_link(str(body.get("text") or ""))
            except ValueError as exc:
                return 200, {"ok": False, "error": str(exc)}
            return 200, {
                "ok": True,
                "server_url": parsed["server_url"],
                "masked_key": engine.mask_key(parsed["device_key"]),
                "is_custom_server": parsed["server_url"].rstrip("/") != "https://api.day.app",
            }
        if path == "/api/push/bark/import":
            try:
                parsed = engine.parse_bark_link(str(body.get("text") or ""))
            except ValueError as exc:
                return 200, {"ok": False, "error": str(exc)}
            host = parsed["server_url"].split("://", 1)[-1].split("/", 1)[0]
            name = str(body.get("name") or "").strip() or (
                "Bark（官方服务）" if not body.get("name") and parsed["server_url"].rstrip("/") == "https://api.day.app" else f"Bark（{host}）"
            )
            prof = st.save_bark_profile({
                "name": name, "server_url": parsed["server_url"],
                "device_key": parsed["device_key"],
                "group_name": str(body.get("group_name") or "Treemoir"),
            })
            result: dict[str, Any] = {"ok": True, "profile": prof, "parsed": {
                "server_url": parsed["server_url"],
                "masked_key": engine.mask_key(parsed["device_key"]),
            }}
            if body.get("test", True):
                test = engine.test_bark_profile(st, int(prof["id"]))
                result["test"] = test
                if not test.get("ok"):
                    result["ok"] = False
                    result["message"] = f"配置已保存，但测试推送失败：{test.get('error') or '未知错误'}"
            return 200, result
        if path == "/api/push/bark":
            pid = int(body["id"]) if body.get("id") not in (None, "", 0, "0") else None
            prof = st.save_bark_profile(body, pid)
            return 200, {"ok": True, "profile": prof}
        mm = re.fullmatch(r"/api/push/bark/(\d+)/test", path)
        if mm:
            res = engine.test_bark_profile(st, int(mm.group(1)))
            return 200, res
        mm = re.fullmatch(r"/api/push/bark/(\d+)/delete", path)
        if mm:
            st.delete_bark_profile(int(mm.group(1)))
            return 200, {"ok": True}

        # ---------------- Tasks
        if path == "/api/push/tasks":
            tid = int(body["id"]) if body.get("id") not in (None, "", 0, "0") else None
            task = st.save_task(body, tid)
            return 200, {"ok": True, "task": _enrich_task(st, task)}
        mm = re.fullmatch(r"/api/push/tasks/(\d+)/delete", path)
        if mm:
            st.delete_task(int(mm.group(1)))
            return 200, {"ok": True}
        mm = re.fullmatch(r"/api/push/tasks/(\d+)/run", path)
        if mm:
            rid = st.enqueue_run(int(mm.group(1)), "manual")
            return 200, {"ok": True, "request_id": rid, "message": "已加入执行队列"}
        mm = re.fullmatch(r"/api/push/tasks/(\d+)/preview", path)
        if mm:
            from_ts = int(body["from"]) if body.get("from") not in (None, "") else None
            to_ts = int(body["to"]) if body.get("to") not in (None, "") else None
            try:
                report = engine.preview_task(st, int(mm.group(1)), from_ts, to_ts)
            except (ValueError, FileNotFoundError) as exc:
                return 400, {"ok": False, "error": "preview_failed", "message": str(exc)}
            task = st.get_task(int(mm.group(1)))
            bark = st.get_bark_profile(task.get("bark_profile_id")) if task else None
            card = engine.render_bark_card(report, bark)
            return 200, {
                "ok": True, "report": report, "report_text": engine.render_report_text(report),
                "bark_card": card,
                "bark_parts": [p.get("markdown") or p.get("body") or "" for p in card["parts"]],
            }
        mm = re.fullmatch(r"/api/push/runs/(\d+)/resend", path)
        if mm:
            try:
                run = engine.resend_run(st, int(mm.group(1)))
            except (ValueError, RuntimeError) as exc:
                return 400, {"ok": False, "error": "resend_failed", "message": str(exc)}
            return 200, {"ok": True, "run": run}

        return 404, {"error": "not_found", "message": f"未知接口 {path}"}
    except ValueError as exc:
        return 400, {"ok": False, "error": "bad_request", "message": str(exc)}
    except FileNotFoundError as exc:
        return 400, {"ok": False, "error": "index_missing", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return 500, {"ok": False, "error": "internal", "message": f"{type(exc).__name__}: {exc}"}
