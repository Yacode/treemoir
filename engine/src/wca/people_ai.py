"""Background LLM enrichment for person profiles (relationship / address terms / story).

Reuses the LLM profiles configured in the push module (Keychain-backed API keys),
reads local chat excerpts read-only from assets.db, and stores only structured results
in people.sqlite. One background batch job at a time.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Iterable

from .llm_json import extract_json_object
from .push.engine import LLMRouter
from .push.store import PushStore

PROMPT_VERSION = "person-ai-v1"
MAX_CHAT_CHARS = 4200
LOGGER = logging.getLogger(__name__)
AI_RESULT_FIELDS = ("relationship_type", "relationship_label", "closeness", "summary",
                    "how_they_call_me", "how_i_call_them", "story", "evidence")

AI_SCHEMA = """
CREATE TABLE IF NOT EXISTS person_ai (
  person_id TEXT PRIMARY KEY,
  profile_id INTEGER,
  model TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'ok',
  error TEXT NOT NULL DEFAULT '',
  fingerprint TEXT NOT NULL DEFAULT '',
  result_json TEXT NOT NULL DEFAULT '{}',
  updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ai_job (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  status TEXT NOT NULL DEFAULT 'idle',
  scope TEXT NOT NULL DEFAULT '',
  profile_id INTEGER,
  total INTEGER NOT NULL DEFAULT 0,
  done INTEGER NOT NULL DEFAULT 0,
  failed INTEGER NOT NULL DEFAULT 0,
  current TEXT NOT NULL DEFAULT '',
  last_error TEXT NOT NULL DEFAULT '',
  started_at INTEGER NOT NULL DEFAULT 0,
  finished_at INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL DEFAULT 0
);
"""

_BATCH_LOCK = threading.Lock()
_BATCH_THREAD: threading.Thread | None = None

SYSTEM_PROMPT = """你是一个严谨的关系分析助手。只根据给出的微信聊天摘录和人物元数据作答，绝不编造未出现的事实。
请只输出一个合法 JSON 对象，不要 markdown 代码块。字段：
{
  "relationship_type": "partner|family|friend|colleague|client|service|acquaintance|other",
  "relationship_label": "不超过12字的中文关系定位，例如 妈妈/老友/同事/业务联系人",
  "closeness": 0到100的整数，只按真实关系亲密度判断，不按消息条数，
  "summary": "一句话概括这段关系（不超过45字）",
  "how_they_call_me": ["对方对我的称呼或昵称，最多6个，只写聊天里确实出现的"],
  "how_i_call_them": ["我对对方的称呼或昵称，最多6个，只写聊天里确实出现的"],
  "story": "2到4句人物故事/关系脉络，基于聊天内容，不能确定就说不确定",
  "evidence": ["最多3条简短依据"]
}
如果聊天内容主要是业务/服务/营销群发，要如实判为 client/service/colleague 等，不要因为礼貌词抬高亲密度。"""

RETRY_CONSTRAINT = "\n\n重要：只输出一个 JSON 对象，不要 markdown 代码块，不要任何解释或多余文字；所有键值必须是合法 JSON。"


def connect_people(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    conn.executescript(AI_SCHEMA)
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(AI_SCHEMA)


def _connect_assets(assets_db: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{Path(assets_db)}?mode=ro", uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def _text_content(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        try:
            txt = raw.decode("utf-8")
        except UnicodeDecodeError:
            txt = raw.decode("utf-8", "replace")
    else:
        txt = str(raw)
    txt = re.sub(r"<[^>]{1,120}>", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def sample_chat(assets_db: str | Path, chat_id: str, limit_chars: int = MAX_CHAT_CHARS) -> tuple[list[dict[str, Any]], int]:
    """Return evenly-ish sampled text messages (earliest tail + latest head) and total text count."""
    if not chat_id:
        return [], 0
    conn = _connect_assets(assets_db)
    try:
        try:
            total = int(conn.execute(
                "SELECT count(*) FROM messages WHERE chat_id=? AND base_type=1 AND content IS NOT NULL",
                (chat_id,),
            ).fetchone()[0])
        except sqlite3.Error:
            total = 0
        if total <= 0:
            return [], 0
        rows: list[sqlite3.Row] = []
        try:
            newest = conn.execute(
                "SELECT is_sender,create_time,content FROM messages WHERE chat_id=? AND base_type=1 AND content IS NOT NULL "
                "ORDER BY create_time DESC, local_id DESC LIMIT 140", (chat_id,)
            ).fetchall()
            rows.extend(newest)
            if total > 140:
                old = conn.execute(
                    "SELECT is_sender,create_time,content FROM messages WHERE chat_id=? AND base_type=1 AND content IS NOT NULL "
                    "ORDER BY create_time ASC, local_id ASC LIMIT 60", (chat_id,)
                ).fetchall()
                rows.extend(old)
        except sqlite3.Error:
            return [], 0
        seen: set[tuple[int, int, str]] = set()
        msgs: list[dict[str, Any]] = []
        for r in rows:
            ts = int(r["create_time"] or 0)
            txt = _text_content(r["content"])
            if not txt:
                continue
            key = (ts, int(r["is_sender"] or 0), txt[:40])
            if key in seen:
                continue
            seen.add(key)
            msgs.append({"ts": ts, "me": bool(r["is_sender"]), "text": txt})
        msgs.sort(key=lambda m: m["ts"])
        if len(msgs) > 120:
            step = len(msgs) / 120.0
            msgs = [msgs[min(len(msgs) - 1, int(i * step))] for i in range(120)]
        tagged = []
        for idx, m in enumerate(msgs):
            line = f"{time.strftime('%Y-%m-%d', time.localtime(m['ts']))} {'我' if m['me'] else 'TA'}: {m['text'][:140]}"
            tagged.append((idx, m["ts"], line))
        if not tagged:
            return [], total
        if sum(len(x[2]) + 1 for x in tagged) <= limit_chars:
            return [{"line": x[2]} for x in tagged], total
        # Keep recent context (65% budget, newest first) + older context (35%).
        new_budget = int(limit_chars * 0.65)
        old_budget = limit_chars - new_budget
        chosen: dict[int, str] = {}
        used = 0
        for idx, ts, line in reversed(tagged):
            if used + len(line) + 1 > new_budget and chosen:
                break
            chosen[idx] = line; used += len(line) + 1
        used2 = 0
        for idx, ts, line in tagged:
            if idx in chosen:
                continue
            if used2 + len(line) + 1 > old_budget:
                break
            chosen[idx] = line; used2 += len(line) + 1
        return [{"line": chosen[i]} for i in sorted(chosen)], total
    finally:
        conn.close()


def _fingerprint(row: dict[str, Any], text_total: int, model: str) -> str:
    raw = json.dumps({
        "v": PROMPT_VERSION, "model": model,
        "stats": row.get("stats") or {}, "label": row.get("relation_label") or "",
        "total": text_total, "last": row.get("last_ts") or 0,
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _parse_json_text(text: str) -> dict[str, Any]:
    """Extract the first non-empty JSON object from loose LLM text ({} if none)."""
    obj = extract_json_object(text)
    return obj if isinstance(obj, dict) else {}


def _as_text(v: Any, limit: int = 0) -> str:
    if isinstance(v, str):
        s = re.sub(r"\s+", " ", v).strip()
    elif isinstance(v, (int, float)) and not isinstance(v, bool):
        s = str(v)
    else:
        s = ""
    return s[:limit] if limit > 0 else s


def _clean_list(v: Any, max_n: int = 8) -> list[str]:
    if isinstance(v, str):
        v = [x.strip() for x in re.split(r"[,，、/;；\n]+", v) if x.strip()]
    elif isinstance(v, (tuple, set)):
        v = list(v)
    if not isinstance(v, list):
        return []
    out: list[str] = []
    for x in v:
        if isinstance(x, (dict, list)):
            continue
        s = _as_text(x, 40)
        if s and s not in out:
            out.append(s)
        if len(out) >= max_n:
            break
    return out


def normalize_ai_result(obj: Any) -> dict[str, Any]:
    """Schema-tolerant normalization: defaults for missing fields, extras ignored,
    strings/lists/numbers corrected without inventing content."""
    if not isinstance(obj, dict):
        obj = {}
    rt = _as_text(obj.get("relationship_type")).lower()
    if rt not in ("partner", "family", "friend", "colleague", "client", "service", "acquaintance", "other"):
        rt = "other"
    closeness_raw = obj.get("closeness", 0)
    try:
        closeness = int(round(float(str(closeness_raw).strip().rstrip("%"))))
    except Exception:
        closeness = 0
    closeness = max(0, min(100, closeness))
    return {
        "relationship_type": rt,
        "relationship_label": _as_text(obj.get("relationship_label"), 24),
        "closeness": closeness,
        "summary": _as_text(obj.get("summary"), 160),
        "how_they_call_me": _clean_list(obj.get("how_they_call_me"), 6),
        "how_i_call_them": _clean_list(obj.get("how_i_call_them"), 6),
        "story": _as_text(obj.get("story"), 520),
        "evidence": _clean_list(obj.get("evidence"), 4),
    }


def _has_ai_content(result: dict[str, Any]) -> bool:
    if int(result.get("closeness") or 0) > 0:
        return True
    for k in ("relationship_label", "summary", "story"):
        if _as_text(result.get(k)):
            return True
    for k in ("how_they_call_me", "how_i_call_them", "evidence"):
        if result.get(k):
            return True
    return False


def parse_and_normalize_ai_result(text: str) -> tuple[dict[str, Any] | None, str]:
    obj = extract_json_object(text)
    if not isinstance(obj, dict) or not obj:
        return None, "not_json_object"
    if not any(k in obj for k in AI_RESULT_FIELDS):
        return None, "missing_expected_fields"
    result = normalize_ai_result(obj)
    if not _has_ai_content(result):
        return None, "empty_result"
    return result, "ok"


def _safe_snippet(raw: Any, limit: int = 120) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    s = re.sub(r"(?i)sk-[A-Za-z0-9_-]{8,}", "sk-<redacted>", s)
    s = re.sub(r"[\u4e00-\u9fff]{2,}", "<zh>", s)
    s = re.sub(r"\s+", " ", s)
    return s[:limit]


def _log_parse_failure(attempt: int, raw: Any, reason: str) -> None:
    LOGGER.warning("people-ai JSON parse failed: attempt=%d len=%d reason=%s snippet=%s",
                   attempt, len(str(raw or "")), reason, _safe_snippet(raw))


def _has_structured_result(obj: Any) -> bool:
    return parse_and_normalize_ai_result(json.dumps(obj, ensure_ascii=False))[0] is not None


def _humanize_ai_error(exc: BaseException) -> str:
    msg = str(exc or "")
    low = msg.lower()
    if "无法解析" in msg or "格式不对" in msg or "json" in low:
        return "AI 返回的格式不对（已重试 2 次），这次没有保存结果"
    if "未配置" in msg or ("llm" in low and "配置" in msg):
        return "还没有可用的 AI 模型配置，请到“消息推送 → AI 模型”里添加。"
    if "没有可用的文本" in msg:
        return "这位人物没有可用于生成的文字聊天记录"
    if "超时" in msg or "timed out" in low or "timeout" in low:
        return "模型响应超时，请稍后再试"
    if "连接" in msg or "网络" in msg or "connection" in low or "fetch" in low:
        return "连不上 AI 服务，请检查模型配置或网络"
    if "人物不存在" in msg:
        return "这位人物不存在"
    return "生成失败，请稍后再试"


def _get_profile(home: str | Path, profile_id: int | None = None) -> dict[str, Any] | None:
    store = PushStore(home)
    profiles = store.list_llm_profiles()
    if not profiles:
        return None
    pid = int(profile_id) if profile_id else int(profiles[0]["id"])
    prof = store.get_llm_profile(pid)
    return prof


def _load_person_row(conn: sqlite3.Connection, pid: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM persons WHERE id=?", (pid,)).fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["stats"] = json.loads(d.get("stats_json") or "{}")
    except Exception:
        d["stats"] = {}
    try:
        d["fields"] = json.loads(d.get("fields_json") or "{}")
    except Exception:
        d["fields"] = {}
    return d


def generate_one(*, people_db: str | Path, assets_db: str | Path, home: str | Path,
                 pid: str, profile_id: int | None = None, force: bool = False,
                 profile: dict[str, Any] | None = None) -> dict[str, Any]:
    conn = connect_people(people_db)
    try:
        row = _load_person_row(conn, pid)
        if not row:
            raise ValueError("人物不存在")
        prof = profile or _get_profile(home, profile_id)
        if not prof:
            raise RuntimeError("还没有可用的 AI 模型配置，请到“消息推送 → AI 模型”里添加。")
        model_name = str(prof.get("model") or "")
        chat_id = str(row.get("chat_id") or "")
        lines, text_total = sample_chat(assets_db, chat_id, MAX_CHAT_CHARS)
        fp = _fingerprint(row, text_total, model_name)
        old = conn.execute("SELECT * FROM person_ai WHERE person_id=?", (pid,)).fetchone()
        if old and not force and old["status"] == "ok" and old["fingerprint"] == fp and old["result_json"]:
            try:
                return {"ok": True, "cached": True, "person_id": pid, "ai": json.loads(old["result_json"]), "model": old["model"], "updated_at": old["updated_at"]}
            except Exception:
                pass
        if not lines:
            raise RuntimeError("该人物没有可用的文本聊天记录")
        groups = [dict(r) for r in conn.execute(
            "SELECT group_name,msg_count FROM person_groups WHERE person_id=? ORDER BY msg_count DESC LIMIT 5", (pid,)
        )]
        meta = {
            "name": row.get("display_name") or row.get("name") or "",
            "relation_type": row.get("relation_type") or "",
            "relation_label": row.get("relation_label") or "",
            "confidence": row.get("confidence") or "",
            "summary": row.get("summary") or "",
            "tags": json.loads(row.get("tags_json") or "[]") if row.get("tags_json") else [],
            "aliases": [r["alias"] for r in conn.execute("SELECT alias FROM aliases WHERE person_id=? LIMIT 20", (pid,))],
            "stats": row.get("stats") or {},
            "top_groups": [{"name": g.get("group_name") or "", "messages": g.get("msg_count") or 0} for g in groups],
            "private_text_messages": text_total,
            "chat_excerpt_lines": min(len(lines), 120),
        }
        user_prompt = (
            "【人物元数据】\n" + json.dumps(meta, ensure_ascii=False) +
            "\n\n【聊天摘录（按时间排序，我=用户本人，TA=对方）】\n" + "\n".join(x["line"] for x in lines) +
            "\n\n请输出 JSON。"
        )
        router = LLMRouter(prof)
        result = None
        last_reason = ""
        raw = router.complete(SYSTEM_PROMPT, user_prompt, max_tokens=850, temperature=0.2)
        attempt = 1
        result, last_reason = parse_and_normalize_ai_result(raw)
        if result is None:
            _log_parse_failure(attempt, raw, last_reason)
        retries = 0
        while result is None and retries < 2:
            retries += 1
            attempt += 1
            retry_prompt = user_prompt + RETRY_CONSTRAINT
            raw = router.complete(SYSTEM_PROMPT + RETRY_CONSTRAINT, retry_prompt,
                                  max_tokens=850, temperature=0.0)
            result, last_reason = parse_and_normalize_ai_result(raw)
            if result is None:
                _log_parse_failure(attempt, raw, last_reason)
        if result is None:
            raise RuntimeError("AI 返回的内容格式不对，已重试 2 次仍未成功；本次没有保存任何结果，请稍后再试。")
        now = int(time.time())
        conn.execute(
            "INSERT INTO person_ai(person_id,profile_id,model,status,error,fingerprint,result_json,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(person_id) DO UPDATE SET "
            "profile_id=excluded.profile_id, model=excluded.model, status=excluded.status, error=excluded.error, "
            "fingerprint=excluded.fingerprint, result_json=excluded.result_json, updated_at=excluded.updated_at",
            (pid, int(prof.get("id") or 0), model_name, "ok", "", fp, json.dumps(result, ensure_ascii=False), now),
        )
        conn.commit()
        return {"ok": True, "cached": False, "person_id": pid, "ai": result, "model": model_name, "updated_at": now, "evidence_lines": len(lines)}
    finally:
        conn.close()


def _update_job(people_db: str | Path, **fields: Any) -> None:
    if not fields:
        return
    conn = connect_people(people_db)
    try:
        exists = conn.execute("SELECT 1 FROM ai_job WHERE id=1").fetchone()
        if not exists:
            conn.execute("INSERT INTO ai_job(id,status,updated_at) VALUES(1,'idle',?)", (int(time.time()),))
        fields["updated_at"] = int(time.time())
        cols = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE ai_job SET {cols} WHERE id=1", list(fields.values()))
        conn.commit()
    finally:
        conn.close()


def get_job(people_db: str | Path) -> dict[str, Any]:
    conn = connect_people(people_db)
    try:
        row = conn.execute("SELECT * FROM ai_job WHERE id=1").fetchone()
        if not row:
            return {"status": "idle", "total": 0, "done": 0, "failed": 0}
        d = dict(row)
        if d.get("status") == "running":
            # stale job after process restart: mark interrupted if no live thread
            if _BATCH_THREAD is None or not _BATCH_THREAD.is_alive():
                d["status"] = "interrupted"
        return d
    finally:
        conn.close()


def get_person_ai(people_db: str | Path, pid: str) -> dict[str, Any] | None:
    conn = connect_people(people_db)
    try:
        row = conn.execute("SELECT * FROM person_ai WHERE person_id=?", (pid,)).fetchone()
        if not row:
            return None
        try:
            res = json.loads(row["result_json"] or "{}")
        except Exception:
            res = {}
        return {
            "result": res, "model": row["model"], "status": row["status"], "error": row["error"] or "",
            "updated_at": row["updated_at"], "profile_id": row["profile_id"],
        }
    finally:
        conn.close()


def _clean_text(x: Any) -> str:
    return re.sub(r"\s+", " ", str(x or "")).strip()


def select_targets(people_db: str | Path, scope: str = "curated", limit: int | None = 50,
                   ids: Iterable[str] | None = None) -> list[str]:
    conn = connect_people(people_db)
    try:
        if ids:
            out = [str(x) for x in ids if str(x)]
            return out[:limit] if limit and limit > 0 else out
        if scope == "contacts":
            rows = conn.execute(
                "SELECT p.id, COALESCE(SUM(m.total),0) t FROM persons p JOIN private_monthly m ON m.person_id=p.id "
                "WHERE p.is_self=0 GROUP BY p.id ORDER BY t DESC, p.id"
            ).fetchall()
            out = [str(r["id"]) for r in rows]
        elif scope == "curated":
            rows = conn.execute(
                "SELECT p.id, COALESCE(SUM(m.total),0) t FROM persons p LEFT JOIN private_monthly m ON m.person_id=p.id "
                "WHERE p.is_self=0 AND (p.source != 'auto' OR p.relation_type != 'other') GROUP BY p.id "
                "ORDER BY t DESC, p.id"
            ).fetchall()
            out = [str(r["id"]) for r in rows]
        elif scope == "top":
            rows = conn.execute(
                "SELECT p.id, COALESCE(SUM(m.total),0) t FROM persons p LEFT JOIN private_monthly m ON m.person_id=p.id "
                "WHERE p.is_self=0 AND (p.source != 'auto' OR p.relation_type != 'other') GROUP BY p.id "
                "ORDER BY t DESC, p.id"
            ).fetchall()
            out = [str(r["id"]) for r in rows]
        else:
            rows = conn.execute("SELECT id FROM persons WHERE is_self=0 ORDER BY id").fetchall()
            out = [str(r["id"]) for r in rows]
        return out[:limit] if limit and limit > 0 else out
    finally:
        conn.close()


def start_batch(*, people_db: str | Path, assets_db: str | Path, home: str | Path,
                scope: str = "curated", limit: int | None = 50, force: bool = False,
                profile_id: int | None = None, ids: Iterable[str] | None = None) -> dict[str, Any]:
    global _BATCH_THREAD
    with _BATCH_LOCK:
        cur = get_job(people_db)
        if cur.get("status") == "running" and _BATCH_THREAD is not None and _BATCH_THREAD.is_alive():
            return {"ok": False, "error": "已有 AI 后台任务在运行", "job": cur}
        prof = _get_profile(home, profile_id)
        if not prof:
            raise RuntimeError("还没有可用的 AI 模型配置，请到“消息推送 → AI 模型”里添加。")
        targets = select_targets(people_db, scope, limit, ids)
        if not targets:
            return {"ok": False, "error": "没有可跑的人物"}
        # reset status
        conn = connect_people(people_db)
        try:
            conn.execute(
                "INSERT INTO ai_job(id,status,scope,profile_id,total,done,failed,current,last_error,started_at,finished_at,updated_at) "
                "VALUES(1,'running',?,?,?,0,0,'',?,?,0,?) ON CONFLICT(id) DO UPDATE SET "
                "status='running', scope=excluded.scope, profile_id=excluded.profile_id, total=excluded.total, done=0, failed=0, "
                "current='', last_error='', started_at=excluded.started_at, finished_at=0, updated_at=excluded.updated_at",
                (scope, int(prof.get("id") or 0), len(targets), "", int(time.time()), int(time.time())),
            )
            conn.commit()
        finally:
            conn.close()

        def runner() -> None:
            global _BATCH_THREAD
            done = failed = 0
            last_err = ""
            try:
                # small concurrency; each worker opens its own DB connections
                fail_reasons: Counter[str] = Counter()

                def work_one(pid: str) -> tuple[str, bool, str]:
                    try:
                        generate_one(people_db=people_db, assets_db=assets_db, home=home,
                                     pid=pid, profile_id=int(prof.get("id") or 0), force=force, profile=prof)
                        return pid, True, ""
                    except Exception as exc:  # noqa: BLE001
                        return pid, False, _humanize_ai_error(exc)

                def summary_error() -> str:
                    if not fail_reasons:
                        return ""
                    total_failed = sum(fail_reasons.values())
                    parts = [f"{reason}（{n} 位）" for reason, n in fail_reasons.most_common(3)]
                    return f"{total_failed} 位人物没生成：{'；'.join(parts)}"

                with ThreadPoolExecutor(max_workers=2) as pool:
                    futs = [pool.submit(work_one, pid) for pid in targets]
                    for fut in as_completed(futs):
                        pid, ok, err = fut.result()
                        if ok:
                            done += 1
                        else:
                            failed += 1
                            if err:
                                fail_reasons[err] += 1
                            last_err = summary_error()
                        _update_job(people_db, done=done, failed=failed, current=str(pid), last_error=last_err)
                _update_job(people_db, status="done", done=done, failed=failed, finished_at=int(time.time()), current="", last_error=summary_error())
            except Exception as exc:  # noqa: BLE001
                _update_job(people_db, status="error", last_error=str(exc)[:300], finished_at=int(time.time()))
            finally:
                _BATCH_THREAD = None

        t = threading.Thread(target=runner, name="people-ai-batch", daemon=True)
        _BATCH_THREAD = t
        t.start()
        return {"ok": True, "job": get_job(people_db), "total": len(targets), "profile": {"id": prof.get("id"), "name": prof.get("name"), "model": prof.get("model")}}
