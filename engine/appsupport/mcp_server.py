#!/usr/bin/env python3
"""Read-only MCP stdio server for the Treemoir macOS app.

Uses the bundled WCA engine (SQLite FTS5 + local bge-small vectors via FAISS)
and never writes to assets.db, triggers sync or opens network sockets (local Unix sockets only for the search daemon).
Protocol: newline-delimited JSON-RPC 2.0 over stdin/stdout.
"""
from __future__ import annotations

import html as html_lib
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import app_home, config_toml_path  # noqa: E402

SERVER_INFO = {"name": "treemoir", "version": "3.1.0"}
SUPPORTED_PROTOCOLS = ["2025-06-18", "2025-03-26", "2024-11-05"]
MAX_TEXT_OUT = int(os.environ.get("WECHAT_MCP_MAX_CHARS", "60000"))


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _prepare_home() -> Path:
    home = app_home()
    cfg_path = config_toml_path(home)
    if cfg_path.is_file():
        os.environ.setdefault("WCA_CONFIG", str(cfg_path))
    os.environ.setdefault("WECHAT_INDEX_HOME", str(home))
    return home


def _load_cfg():
    from wca.config import load_config

    cfg_path = os.environ.get("WCA_CONFIG")
    if cfg_path and not Path(cfg_path).is_file():
        raise ToolError("INDEX_NOT_CONFIGURED", "索引尚未初始化，请先启动菜单栏应用“Treemoir”。")
    try:
        cfg = load_config(cfg_path)
    except Exception as exc:
        raise ToolError("CONFIG_ERROR", f"读取应用配置失败：{exc}")
    if not Path(cfg.paths.assets_db).is_file():
        raise ToolError("INDEX_MISSING", "索引尚未建立。请打开菜单栏应用“Treemoir”并完成首次同步。")
    return cfg


def _connect_ro(cfg) -> sqlite3.Connection:
    path = Path(cfg.paths.assets_db)
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=1")
        return conn
    except sqlite3.Error as exc:
        raise ToolError("INDEX_UNAVAILABLE", f"无法读取索引（可能正在重建）：{exc}")


def _fmt_time(ts: Any) -> str:
    try:
        n = int(ts)
        if n <= 0:
            return "—"
        return datetime.fromtimestamp(n).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError, OverflowError):
        return "—"


def _parse_time(value: Any, end_of_day: bool = False) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        n = int(value)
        return n // 1000 if n > 10**12 else n
    text = str(value).strip()
    if re.fullmatch(r"\d{9,13}", text):
        n = int(text)
        return n // 1000 if n > 10**12 else n
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            y, m, d = [int(x) for x in text.split("-")]
            base = datetime(y, m, d, 23 if end_of_day else 0, 59 if end_of_day else 0, 59 if end_of_day else 0)
            return int(base.timestamp())
        except ValueError:
            raise ToolError("BAD_TIME", f"时间格式错误：{text}")
    try:
        return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except ValueError:
        raise ToolError("BAD_TIME", f"时间格式错误：{text}（可用 unix 秒或 YYYY-MM-DD）")


def _short(text: Any, limit: int) -> str:
    s = str(text or "")
    return s if len(s) <= limit else s[:limit] + "…"


def _strip_html_snippet(value: Any) -> str:
    raw = str(value or "")
    raw = re.sub(r"</?mark>", "", raw)
    raw = re.sub(r"<[^>]+>", "", raw)
    return html_lib.unescape(raw)


def _int_arg(args: dict[str, Any], name: str, default: int, lo: int, hi: int) -> int:
    value = args.get(name, default)
    if value is None or value == "":
        return default
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ToolError("BAD_ARGUMENT", f"{name} 需要是整数")
    return max(lo, min(hi, n))


def _clean_attachments(items: Any) -> list[dict[str, Any]]:
    out = []
    for att in items or []:
        if not isinstance(att, dict):
            continue
        row = {
            k: att.get(k)
            for k in (
                "attachment_id", "kind", "file_name", "ext", "mime", "size", "msg_time",
                "mapping", "mapping_label", "decrypt_state", "decrypt_label", "decoded",
                "preview_ready", "text_status", "text_chars", "text_available", "thumb_ready",
            )
            if k in att
        }
        if "msg_time" in row and row["msg_time"]:
            row["msg_time_text"] = _fmt_time(row["msg_time"])
        if att.get("text_excerpt"):
            row["text_excerpt"] = _short(att.get("text_excerpt"), 800)
        out.append(row)
    return out


def _clean_attachment_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    state = d.get("decrypt_state")
    decoded = bool(d.get("decoded_path"))
    label = d.get("decrypt_label")
    if not label and state:
        label = {"n/a": "无需解密", "plain": "明文", "xor": "XOR 混淆", "v1": "V1 加密（不支持）",
                 "v2_locked": "V2 已解密" if decoded else "V2 加密（本机可解密）",
                 "truncated": "文件被截断"}.get(str(state), str(state))
    return {
        "decoded": decoded,
        "preview_ready": bool(state in ("plain", "xor", "v1") or decoded),
        "decrypt_label": label,
        "attachment_id": d.get("attachment_id"),
        "kind": d.get("kind"),
        "file_name": d.get("file_name"),
        "ext": d.get("ext"),
        "mime": d.get("mime"),
        "size": d.get("size"),
        "msg_time": d.get("msg_time"),
        "msg_time_text": _fmt_time(d.get("msg_time")),
        "chat_id": d.get("chat_id"),
        "mapping": d.get("mapping"),
        "mapping_kind": d.get("mapping_kind"),
        "mapping_confidence": d.get("mapping_confidence"),
        "decrypt_state": d.get("decrypt_state"),
        "text_status": d.get("text_status"),
        "text_chars": d.get("text_chars"),
        "text_available": bool(d.get("text_available")),
    }


# ------------------------------------------------------------------ tools
def tool_search(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("QUERY_REQUIRED", "query 不能为空")
    if len(query) > 240:
        raise ToolError("QUERY_TOO_LONG", "query 太长（最多 240 字符）")
    cfg = _load_cfg()
    mode = str(args.get("mode") or "auto").lower()
    if mode not in ("auto", "fts", "hybrid", "semantic"):
        raise ToolError("BAD_ARGUMENT", "mode 只能是 auto / fts / hybrid / semantic")
    days = args.get("days")
    since = _parse_time(args.get("after"))
    if since is None and days not in (None, ""):
        try:
            d = float(days)
            if d > 0:
                since = int(time.time() - d * 86400)
        except (TypeError, ValueError):
            raise ToolError("BAD_ARGUMENT", "days 需要是正数")
    until = _parse_time(args.get("before"), end_of_day=True)
    types = args.get("types")
    if isinstance(types, str):
        types = [t.strip() for t in types.split(",") if t.strip()]
    exts = args.get("exts")
    if isinstance(exts, str):
        exts = [t.strip() for t in exts.split(",") if t.strip()]
    page = _int_arg(args, "page", 1, 1, 1000)
    limit = _int_arg(args, "limit", 15, 1, 50)
    context = _int_arg(args, "context", 0, 0, 10)
    try:
        # Thin client: proxies to the shared local search service (spawned on
        # demand if the menu-bar app is not running) and falls back to the
        # in-process query only if that service is unavailable.
        from wca.search_client import query as wca_query

        payload = wca_query(
            query,
            mode=mode,
            chat=(str(args.get("chat")).strip() or None) if args.get("chat") is not None else None,
            since=since,
            until=until,
            types=types or None,
            page=page,
            limit=limit,
            sender=(str(args.get("sender")).strip() or None) if args.get("sender") is not None else None,
            context=context,
            has_attachments=bool(args.get("has_attachments", False)),
            group_only=bool(args.get("group_only", False)),
            exts=exts or None,
            cfg=cfg,
        )
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError("SEARCH_FAILED", f"搜索失败：{type(exc).__name__}: {exc}")

    items = []
    for it in payload.get("items") or []:
        item = {
            "message_id": it.get("message_id"),
            "chat_id": it.get("chat_id"),
            "chat_name": it.get("chat_name"),
            "sender": it.get("sender"),
            "is_sender": it.get("is_sender"),
            "time": it.get("time"),
            "time_text": _fmt_time(it.get("time")),
            "type": it.get("type"),
            "type_label": it.get("type_label"),
            "snippet": _strip_html_snippet(it.get("snippet")),
            "content": _short(it.get("content"), 1200),
            "match_kind": it.get("match_kind"),
            "score": it.get("score"),
            "attachments": _clean_attachments(it.get("attachments")),
        }
        items.append(item)
    data = {
        "query": payload.get("query", query),
        "mode_requested": payload.get("mode_requested"),
        "mode_used": payload.get("mode_used"),
        "degraded": payload.get("degraded"),
        "degraded_reason": payload.get("degraded_reason"),
        "total": payload.get("total"),
        "total_capped": payload.get("total_capped"),
        "page": payload.get("page"),
        "limit": payload.get("limit"),
        "pages": payload.get("pages"),
        "took_ms": payload.get("took_ms"),
        "coverage": payload.get("coverage"),
        "items": items,
    }
    lines = [
        f"# 微信搜索「{query}」",
        f"模式：{data['mode_requested']} → {data['mode_used']}"
        + ("（向量层不可用，已降级为全文检索）" if data.get("degraded") else ""),
        f"命中约 {data.get('total')} 条，第 {data.get('page')} / {data.get('pages')} 页（本页 {len(items)} 条）",
        "",
    ]
    if not items:
        lines.append("没有找到匹配的消息。可以换更短的关键词，或用排除词/筛选条件放宽范围。")
    for i, it in enumerate(items, 1):
        lines.append(f"{i}. {it['time_text']} · {it['chat_name']} · {it['sender']}")
        lines.append(f"   {it['snippet'] or it['content'] or '[无文本内容]'}")
        lines.append(f"   message_id: {it['message_id']} · {it['type_label']} · 命中：{it['match_kind']}")
        if it["attachments"]:
            names = ", ".join(
                f"{a.get('kind')}:{a.get('file_name') or a.get('file_ext') or a.get('attachment_id')}"
                for a in it["attachments"][:3]
            )
            lines.append(f"   附件：{names}")
    return data, "\n".join(lines)


def tool_chats(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    cfg = _load_cfg()
    conn = _connect_ro(cfg)
    try:
        query = str(args.get("query") or "").strip()
        group = str(args.get("group") or "all")
        sort = str(args.get("sort") or "recent")
        limit = _int_arg(args, "limit", 20, 1, 100)
        offset = _int_arg(args, "offset", 0, 0, 1_000_000)
        where = ["msg_count > 0"]
        params: list[Any] = []
        if query:
            like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(display_name LIKE ? ESCAPE '\\' OR chat_id LIKE ? ESCAPE '\\' OR last_msg_summary LIKE ? ESCAPE '\\')")
            params += [like, like, like]
        if group == "group":
            where.append("chat_id LIKE '%@chatroom'")
        elif group == "direct":
            where.append("chat_id NOT LIKE '%@chatroom'")
        elif group != "all":
            raise ToolError("BAD_ARGUMENT", "group 只能是 all / group / direct")
        order = {
            "recent": "last_ts DESC, msg_count DESC",
            "messages": "msg_count DESC, last_ts DESC",
            "name": "display_name COLLATE NOCASE ASC",
        }.get(sort)
        if not order:
            raise ToolError("BAD_ARGUMENT", "sort 只能是 recent / messages / name")
        where_sql = " AND ".join(where)
        total = conn.execute(f"SELECT count(*) FROM chats WHERE {where_sql}", params).fetchone()[0]
        rows = conn.execute(
            "SELECT chat_id, display_name, kind, msg_count, first_ts, last_ts, last_msg_ts,"
            " last_msg_summary, attach_count FROM chats WHERE " + where_sql + " ORDER BY " + order + " LIMIT ? OFFSET ?",
            params + [limit, offset],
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
            "first_time": r["first_ts"],
            "first_time_text": _fmt_time(r["first_ts"]),
            "last_time": r["last_ts"],
            "last_time_text": _fmt_time(r["last_ts"]),
            "last_summary": _short(r["last_msg_summary"], 140),
            "attachment_count": r["attach_count"],
        }
        for r in rows
    ]
    data = {"total": int(total), "offset": offset, "limit": limit, "items": items}
    lines = [f"# 会话列表（共 {total} 个，本次显示 {len(items)} 个）", ""]
    if not items:
        lines.append("没有匹配的会话。")
    for i, it in enumerate(items, 1):
        tag = " [群]" if it["is_group"] else ""
        lines.append(f"{i}. {it['name']}{tag} · {it['message_count']} 条 · 最后 {it['last_time_text']}")
        lines.append(f"   最近：{it['last_summary'] or '—'}")
        lines.append(f"   chat_id: {it['chat_id']}")
    return data, "\n".join(lines)


def tool_message(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    message_id = str(args.get("message_id") or "").strip()
    if not message_id:
        raise ToolError("ARGUMENT_REQUIRED", "需要 message_id（格式：<chat_id>:<db_shard>:<local_id>）")
    context = _int_arg(args, "context", 3, 0, 10)
    cfg = _load_cfg()
    from wca.search import Messenger

    ms = Messenger(cfg)
    try:
        try:
            res = ms.show(message_id, context)
        except SystemExit as exc:
            raise ToolError("MESSAGE_NOT_FOUND", str(exc))
        except Exception as exc:
            raise ToolError("MESSAGE_LOOKUP_FAILED", f"读取消息失败：{exc}")

        def clean_msg(row: dict[str, Any], full: bool = False) -> dict[str, Any]:
            return {
                "message_id": f"{row.get('chat_id')}:{row.get('db_shard')}:{row.get('local_id')}",
                "chat_id": row.get("chat_id"),
                "chat_name": row.get("chat_name"),
                "sender": row.get("who") or row.get("sender_name") or row.get("sender_username") or "?",
                "is_sender": bool(row.get("is_sender")),
                "time": row.get("create_time"),
                "time_text": _fmt_time(row.get("create_time")),
                "type": row.get("base_type"),
                "appmsg_type": row.get("appmsg_type"),
                "content": _short(row.get("content"), 8000 if full else 500),
            }

        main = clean_msg(res["message"], full=True)
        before = [clean_msg(r) for r in (res.get("context") or {}).get("before") or []]
        after = [clean_msg(r) for r in (res.get("context") or {}).get("after") or []]
        attachments = _clean_attachments(res.get("attachments"))
        data = {
            "message": main,
            "context": {"before": before, "after": after},
            "attachments": attachments,
        }
        lines = [
            f"# {main['chat_name']} · {main['time_text']} · {main['sender']}",
            f"message_id: {main['message_id']}",
            "",
        ]
        for m in before:
            lines.append(f"前 {m['time_text']} {m['sender']}: {m['content'] or '[非文本消息]'}")
        lines.append(f"【命中】{main['time_text']} {main['sender']}: {main['content'] or '[非文本消息]'}")
        for m in after:
            lines.append(f"后 {m['time_text']} {m['sender']}: {m['content'] or '[非文本消息]'}")
        if attachments:
            lines.append("")
            lines.append("## 关联附件")
            for a in attachments:
                lines.append(
                    f"- #{a.get('attachment_id')} {a.get('file_name') or '(无文件名)'} "
                    f"[{a.get('kind')}/{a.get('decrypt_state')}] {a.get('text_status') or ''}"
                )
                if a.get("text_excerpt"):
                    lines.append(f"  正文节选：{_short(a.get('text_excerpt'), 400)}")
        return data, "\n".join(lines)
    finally:
        ms.close()


def tool_attachments(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    cfg = _load_cfg()
    conn = _connect_ro(cfg)
    try:
        query = str(args.get("query") or "").strip()
        kind = str(args.get("kind") or "").strip()
        ext = str(args.get("ext") or "").strip().lower().lstrip(".")
        chat = str(args.get("chat") or "").strip()
        limit = _int_arg(args, "limit", 15, 1, 100)
        offset = _int_arg(args, "offset", 0, 0, 1_000_000)
        include_text = bool(args.get("include_text", False))
        since = _parse_time(args.get("after"))
        until = _parse_time(args.get("before"), end_of_day=True)
        where = ["a.dup_of IS NULL"]
        params: list[Any] = []
        if query:
            like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(a.file_name LIKE ? ESCAPE '\\' OR ft.text LIKE ? ESCAPE '\\')")
            params += [like, like]
        if kind and kind != "all":
            where.append("a.kind = ?")
            params.append(kind)
        if ext:
            where.append("lower(coalesce(a.ext,'')) = ?")
            params.append(ext)
        if chat:
            if chat.startswith("__unassigned__"):
                where.append("(a.chat_id IS NULL OR a.chat_id = '')")
            elif "@" in chat or chat.startswith("wxid_"):
                where.append("a.chat_id = ?")
                params.append(chat)
            else:
                where.append("(a.chat_id = ? OR a.chat_id IN (SELECT chat_id FROM chats WHERE display_name LIKE ? ESCAPE '\\'))")
                params += [chat, "%" + chat.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"]
        if since is not None:
            where.append("coalesce(a.msg_time, 0) >= ?")
            params.append(since)
        if until is not None:
            where.append("coalesce(a.msg_time, 0) <= ?")
            params.append(until)
        where_sql = " AND ".join(where)
        from_sql = " FROM attachments a LEFT JOIN file_texts ft ON ft.attachment_id = a.attachment_id "
        total = conn.execute(f"SELECT count(*) {from_sql} WHERE {where_sql}", params).fetchone()[0]
        rows = conn.execute(
            "SELECT a.attachment_id, a.kind, a.file_name, a.ext, a.mime, a.size, a.msg_time, a.chat_id,"
            " a.mapping, a.mapping_kind, a.mapping_confidence, a.decrypt_state, a.decoded_path, a.text_status, a.text_chars,"
            " (ft.text IS NOT NULL AND length(ft.text) > 20) AS text_available,"
            " CASE WHEN ? THEN substr(coalesce(ft.text,''), 1, 1200) ELSE NULL END AS text_excerpt "
            + from_sql
            + " WHERE "
            + where_sql
            + " ORDER BY coalesce(a.msg_time, 0) DESC, a.attachment_id DESC LIMIT ? OFFSET ?",
            [1 if include_text else 0] + params + [limit, offset],
        ).fetchall()
    finally:
        conn.close()
    items = []
    for r in rows:
        item = _clean_attachment_row(r)
        if include_text and r["text_excerpt"]:
            item["text_excerpt"] = r["text_excerpt"]
        items.append(item)
    data = {"total": int(total), "offset": offset, "limit": limit, "items": items}
    lines = [f"# 附件（共 {total} 个，本次显示 {len(items)} 个）", ""]
    if not items:
        lines.append("没有匹配的附件。")
    for i, it in enumerate(items, 1):
        lines.append(
            f"{i}. #{it['attachment_id']} {it['file_name'] or '(无文件名)'} · {it['kind']} · "
            f"{it['ext'] or '?'} · {it['size']} bytes · {it['msg_time_text']}"
        )
        lines.append(
            f"   chat_id: {it['chat_id'] or '未归属'} · 映射: {it['mapping'] or '?'} · "
            f"解密: {it.get('decrypt_label') or it['decrypt_state']} · 正文: {it['text_status']}"
        )
        if it.get("text_excerpt"):
            lines.append(f"   节选：{_short(it['text_excerpt'], 300)}")
    return data, "\n".join(lines)


def tool_status(args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    cfg = _load_cfg()
    home = app_home()
    db_path = Path(cfg.paths.assets_db)
    conn = _connect_ro(cfg)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        msgs = conn.execute("SELECT count(*) FROM messages").fetchone()[0]
        chats = conn.execute("SELECT count(*) FROM chats WHERE msg_count > 0").fetchone()[0]
        latest = conn.execute("SELECT max(create_time) FROM messages").fetchone()[0]
        max_local = conn.execute("SELECT max(updated_at) FROM chats").fetchone()[0]
        chunks = 0
        embed_updated = None
        pending = None
        live_covered = None
        if "chunks" in tables:
            try:
                chunks = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
            except sqlite3.Error:
                chunks = 0
            try:
                if "chunk_members" in tables:
                    live_covered = int(conn.execute(
                        "SELECT count(*) FROM ("
                        "  SELECT chat_id || ':' || db_shard || ':' || local_id AS k FROM chunk_members"
                        "  UNION"
                        "  SELECT owner_id FROM chunks WHERE model=? AND owner_kind='message')",
                        (cfg.model.embed_model,)).fetchone()[0])
                else:
                    live_covered = int(conn.execute(
                        "SELECT count(DISTINCT owner_id) FROM chunks WHERE model=? AND owner_kind='message'",
                        (cfg.model.embed_model,)).fetchone()[0])
            except sqlite3.Error:
                live_covered = None
        if "embed_state" in tables:
            try:
                row = conn.execute("SELECT value FROM embed_state WHERE key='updated_at'").fetchone()
                embed_updated = row[0] if row else None
            except sqlite3.Error:
                embed_updated = None
        if "embed_pending" in tables:
            try:
                pending = conn.execute("SELECT count(*) FROM embed_pending").fetchone()[0]
            except sqlite3.Error:
                pending = None
        fts_rows = None
        try:
            fts_rows = conn.execute("SELECT count(*) FROM messages_fts").fetchone()[0]
        except sqlite3.Error:
            pass
    finally:
        conn.close()

    coverage = None
    cov_path = Path(cfg.paths.work_dir) / "vectors" / "BAAI__bge-small-zh-v1.5" / "coverage.json"
    try:
        coverage = json.loads(cov_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    watch_state: dict[str, Any] = {}
    try:
        ws = json.loads((home / "data/watch_state.json").read_text(encoding="utf-8"))
        watch_state = {
            "pid": ws.get("pid"),
            "cycles": ws.get("cycles"),
            "last_cycle_at": ws.get("last_cycle_at"),
            "last_change_at": ws.get("last_change_at"),
            "latest_message_at": ws.get("latest_message_at"),
            "index_lag_seconds": ws.get("index_lag_seconds"),
            "consecutive_errors": ws.get("consecutive_errors"),
            "last_error": ws.get("last_error"),
        }
    except (OSError, ValueError):
        pass
    try:
        db_stat = db_path.stat()
        index_updated_at = int(db_stat.st_mtime)
    except OSError:
        index_updated_at = None
    snapshot_at = None
    if coverage:
        snapshot_at = coverage.get("coverage_as_of") or coverage.get("updated_at")
    live_pct = None
    if live_covered is not None and msgs:
        live_pct = round(100.0 * int(live_covered) / int(msgs), 2)
    data = {
        "index_exists": True,
        "messages": int(msgs),
        "chats": int(chats),
        "latest_message_time": latest,
        "latest_message_time_text": _fmt_time(latest),
        "fts_rows": fts_rows,
        "chunks": int(chunks),
        "vectors": {
            "model": cfg.model.embed_model,
            "dim": cfg.model.embed_dim,
            "chunks": int(chunks),
            "covered_messages": coverage.get("covered_messages") if coverage else None,
            "coverage_pct": coverage.get("coverage_pct") if coverage else None,
            "updated_at": coverage.get("updated_at") if coverage else embed_updated,
            "pending": pending,
            "snapshot_at": snapshot_at,
            "snapshot_messages_total": coverage.get("messages_total") if coverage else None,
            "snapshot_covered_messages": coverage.get("covered_messages") if coverage else None,
            "live": {
                "messages": int(msgs),
                "chunks": int(chunks),
                "pending": pending,
                "covered_messages": live_covered,
                "coverage_pct": live_pct,
            },
        },
        "index_file_mtime": index_updated_at,
        "index_file_mtime_text": _fmt_time(index_updated_at),
        "watch_state": watch_state or None,
        "read_only": True,
        "note": "MCP 只读：查询的是最近一次同步的索引，不会触发同步或重新计算向量。新消息请在菜单栏应用“Treemoir”中同步。",
    }
    lines = [
        "# Treemoir状态",
        f"- 消息：{msgs:,} 条；会话：{chats:,} 个；全文索引行：{fts_rows if fts_rows is not None else '—'}",
        f"- 最新消息时间：{_fmt_time(latest)}",
        f"- 向量：{data['vectors']['model']} · {chunks:,} chunks · 快照覆盖 {data['vectors']['coverage_pct']}%"
        f"（{data['vectors']['covered_messages']}）· 实时覆盖 {live_pct if live_pct is not None else '—'}%"
        f"（{live_covered if live_covered is not None else '—'}）· 实时待嵌入 {pending if pending is not None else '—'}",
        f"- 索引文件更新：{_fmt_time(index_updated_at)}；向量快照时间：{_fmt_time(snapshot_at)}"
        f"（快照消息总数 {data['vectors']['snapshot_messages_total'] if data['vectors']['snapshot_messages_total'] is not None else '—'}）",
    ]
    if watch_state:
        lines.append(
            f"- 同步进程：最近周期 {watch_state.get('last_cycle_at') or '—'} · "
            f"连续错误 {watch_state.get('consecutive_errors') or 0}"
        )
        if watch_state.get("last_error"):
            lines.append(f"- 最近错误：{_short(watch_state['last_error'], 300)}")
    lines.append("")
    lines.append(data["note"])
    return data, "\n".join(lines)


TOOLS = [
    {
        "name": "wechat_search",
        "description": "在本地微信聊天记录里搜索消息。默认 auto（FTS 全文 + bge 本地向量 + RRF 混合），支持会话、发送者、时间、消息类型、附件类型等过滤与分页。返回 message_id，可再用 wechat_message 看完整上下文。只读，不触发同步。",
        "annotations": {"title": "搜索微信消息", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "query": {"type": "string", "description": "关键词或自然语言查询（必填）"},
                "mode": {"type": "string", "enum": ["auto", "fts", "hybrid", "semantic"], "description": "检索模式，默认 auto"},
                "chat": {"type": "string", "description": "限定会话：chat_id 或名称子串"},
                "sender": {"type": "string", "description": "限定发送者昵称或 wxid；自己用 我"},
                "days": {"type": "number", "description": "只搜最近 N 天（与 after 二选一）"},
                "after": {"type": ["string", "number"], "description": "起始时间：unix 秒 / YYYY-MM-DD / ISO"},
                "before": {"type": ["string", "number"], "description": "结束时间（YYYY-MM-DD 按当天结束）"},
                "types": {"type": "array", "items": {"type": "string"}, "description": "消息类型：text, image, voice, video, sticker, file, link, system 等"},
                "exts": {"type": "array", "items": {"type": "string"}, "description": "附件扩展名过滤，如 pdf, docx, xlsx"},
                "has_attachments": {"type": "boolean", "description": "只要带附件的消息"},
                "group_only": {"type": "boolean", "description": "只要群聊"},
                "page": {"type": "integer", "minimum": 1, "description": "页码，默认 1"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "每页条数，默认 15"},
                "context": {"type": "integer", "minimum": 0, "maximum": 10, "description": "每条命中带前后文条数，默认 0"},
            },
            "required": ["query"],
        },
        "fn": tool_search,
    },
    {
        "name": "wechat_chats",
        "description": "列出本地微信聊天记录中的会话，可按名称/摘要筛选、按类型和排序查看并分页。返回 chat_id、名称、消息数和最近消息时间。",
        "annotations": {"title": "浏览微信会话", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "query": {"type": "string", "description": "按名称、chat_id 或最近摘要子串筛选"},
                "group": {"type": "string", "enum": ["all", "group", "direct"], "description": "全部 / 群聊 / 非群聊，默认 all"},
                "sort": {"type": "string", "enum": ["recent", "messages", "name"], "description": "排序，默认 recent"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "默认 20"},
                "offset": {"type": "integer", "minimum": 0, "description": "偏移量"},
            },
        },
        "fn": tool_chats,
    },
    {
        "name": "wechat_message",
        "description": "用 message_id（<chat_id>:<db_shard>:<local_id>）读取一条消息的完整内容、前后文以及关联附件元数据。只读。",
        "annotations": {"title": "读取消息上下文", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "message_id": {"type": "string", "description": "形如 12345@chatroom:0:67890 的消息 id"},
                "context": {"type": "integer", "minimum": 0, "maximum": 10, "description": "前后文各取几条，默认 3"},
            },
            "required": ["message_id"],
        },
        "fn": tool_message,
    },
    {
        "name": "wechat_attachments",
        "description": "查询本地微信附件（文件/图片/视频/语音）的元数据，可按文件名或已抽取正文搜索，按类型、扩展名、会话、时间过滤。只读，不返回原始文件字节。",
        "annotations": {"title": "查找微信附件", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "query": {"type": "string", "description": "按文件名或附件已抽取正文进行模糊搜索"},
                "kind": {"type": "string", "description": "file / image / video / voice / all"},
                "ext": {"type": "string", "description": "扩展名，如 pdf"},
                "chat": {"type": "string", "description": "chat_id 或会话名称片段；__unassigned__ 表示无归属"},
                "after": {"type": ["string", "number"], "description": "起始时间"},
                "before": {"type": ["string", "number"], "description": "结束时间"},
                "include_text": {"type": "boolean", "description": "是否附带已抽取正文节选，默认 false"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "默认 15"},
                "offset": {"type": "integer", "minimum": 0, "description": "偏移量"},
            },
        },
        "fn": tool_attachments,
    },
    {
        "name": "wechat_index_status",
        "description": "查看本地Treemoir的状态：消息数、会话数、最新消息时间、向量模型与覆盖率、待嵌入数量、最近同步周期与错误。MCP 只读，不触发同步。",
        "annotations": {"title": "Treemoir状态", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
        "fn": tool_status,
    },
]


def _definitions() -> list[dict[str, Any]]:
    return [{k: v for k, v in t.items() if k != "fn"} for t in TOOLS]


def _call(name: str, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    tool = next((t for t in TOOLS if t["name"] == name), None)
    if tool is None:
        raise ToolError("UNKNOWN_TOOL", f"未知工具：{name}")
    if not isinstance(args, dict):
        raise ToolError("BAD_ARGUMENTS", "arguments 需要是对象")
    return tool["fn"](args)


def send(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, default=str) + "\n")
    sys.stdout.flush()


def handle(message: dict[str, Any]) -> None:
    msg_id = message.get("id")
    method = message.get("method")
    params = message.get("params") or {}
    is_notification = msg_id is None
    if method == "initialize":
        req = params.get("protocolVersion")
        proto = req if req in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        send(
            {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": SERVER_INFO,
                    "instructions": (
                        "只读查询本机微信聊天记录（SQLite 全文索引 + 本地向量）。"
                        "先用 wechat_search 或 wechat_chats，再用 wechat_message 读上下文。"
                        "本服务不会触发同步、修改索引或发送网络请求。"
                    ),
                },
            }
        )
        return
    if method in ("notifications/initialized", "notifications/cancelled", "notifications/roots/list_changed"):
        return
    if method == "ping":
        send({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        return
    if method == "tools/list":
        send({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": _definitions()}})
        return
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            data, text = _call(str(name or ""), args)
            out = str(text)
            if len(out) > MAX_TEXT_OUT:
                out = out[:MAX_TEXT_OUT] + f"\n…（已截断，共 {len(out)} 字符）"
            send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": out}],
                        "structuredContent": data,
                        "isError": False,
                    },
                }
            )
        except ToolError as exc:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": f"错误：{exc.message}"}],
                        "structuredContent": {"error": exc.code, "message": exc.message},
                        "isError": True,
                    },
                }
            )
        except Exception as exc:  # keep the MCP connection alive
            send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": f"错误：{type(exc).__name__}: {exc}"}],
                        "structuredContent": {"error": "INTERNAL_ERROR", "message": str(exc)},
                        "isError": True,
                    },
                }
            )
        return
    if not is_notification:
        send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"unsupported method: {method}"}})


def _prewarm_search() -> None:
    """Nudge the shared search service to warm up in the background.

    The MCP stdio client itself never imports the ONNX model or FAISS: it stays
    a thin JSON-RPC proxy (~30 MB RSS) and lets the single shared service hold
    the vector stack.  If the service is unavailable the first tool call falls
    back to the in-process path.
    """
    try:
        import threading

        def run() -> None:
            try:
                cfg = _load_cfg()
                from wca.search_client import proxy_warm
                proxy_warm(cfg, cfg.paths.assets_db)
            except Exception:
                pass

        threading.Thread(target=run, name="mcp-prewarm", daemon=True).start()
    except Exception:
        pass


def main() -> int:
    _prepare_home()
    _prewarm_search()
    print("[wechat-index-mcp] ready (read-only stdio)", file=sys.stderr, flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        if isinstance(message, dict):
            try:
                handle(message)
            except Exception as exc:
                if message.get("id") is not None:
                    send(
                        {
                            "jsonrpc": "2.0",
                            "id": message.get("id"),
                            "error": {"code": -32603, "message": str(exc)},
                        }
                    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
