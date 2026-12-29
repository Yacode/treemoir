"""Background LLM enrichment for person profiles (relationship / address terms / story).

Reuses the LLM profiles configured in the push module (Keychain-backed API keys),
reads local chat excerpts read-only from assets.db, and stores only structured results
in people.sqlite. One background batch job at a time.
"""
from __future__ import annotations

import difflib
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
from typing import Any, Iterable, Mapping

from .llm_json import extract_json_object
from .push.engine import LLMRouter
from .push.store import PushStore

PROMPT_VERSION = "person-ai-v4"
SUGGESTED_TAG_VOCAB = ("家人", "老同学", "同事", "客户", "服务", "运动", "摄影", "育儿", "旅行", "美食", "宠物", "读书", "音乐", "游戏", "健康")
MAX_CHAT_CHARS = 9000
MAX_EVIDENCE_REFS = 8
LOGGER = logging.getLogger(__name__)
AI_RESULT_FIELDS = ("relationship_type", "relationship_label", "closeness", "summary",
                    "how_they_call_me", "how_i_call_them", "story", "story_chapters",
                    "story_scope", "evidence", "recent_focus", "notes", "suggested_tags",
                    "evidence_refs")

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
CREATE TABLE IF NOT EXISTS person_ai_state (
  person_id TEXT PRIMARY KEY,
  confirmed INTEGER NOT NULL DEFAULT 0,
  cleared INTEGER NOT NULL DEFAULT 0,
  override_json TEXT NOT NULL DEFAULT '{}',
  ignored_tags_json TEXT NOT NULL DEFAULT '[]',
  updated_at INTEGER NOT NULL DEFAULT 0
);
"""

_BATCH_LOCK = threading.Lock()
_BATCH_THREAD: threading.Thread | None = None

SYSTEM_PROMPT = """你是一个严谨的关系记忆助手。只根据给出的全部历史微信聊天摘录和人物元数据作答，绝不编造未出现的事实。
请只输出一个合法 JSON 对象，不要 markdown 代码块。字段：
{
  "relationship_type": "partner|family|friend|colleague|client|service|acquaintance|other",
  "relationship_label": "不超过12字的中文关系定位，例如 老同学/前同事/老友/客户",
  "closeness": 0到100的整数，仅作内部参考，不会被展示，
  "summary": "一句话概括这段关系（不超过45字）",
  "how_they_call_me": ["对方对我的称呼或昵称，最多3个，只写聊天里确实出现的"],
  "how_i_call_them": ["我对对方的称呼或昵称，最多3个，只写聊天里确实出现的"],
  "recent_focus": ["近况，1到3条短句；只写聊天明确提到的近况、关心的事、工作/孩子/宠物等"],
  "notes": ["相处备忘，0到3条：偏好/忌口/生日/重要日期/雷区/需要记住的事；没有就空数组，不要编造"],
  "story_chapters": [
    {"period": "2018", "title": "初识", "text": "这一段的人物故事正文，保留自然段落，可含\n换行"},
    {"period": "2019–2020", "title": "一起做项目", "text": "……"},
    {"period": "近况", "title": "最近", "text": "……"}
  ],
  "story": "把各章节合并成的完整人物故事；每个章节以「period · title」开头，章节/段落之间用\n\n分隔",
  "story_scope": "full_history",
  "evidence": ["最多8条简短原文依据"],
  "evidence_refs": [{"quote": "聊天原文短句", "date": "YYYY-MM-DD", "sender": "我或TA", "period": "2018"}],
  "suggested_tags": ["最多3个标签，只能从以下词表选择：家人、老同学、同事、客户、服务、运动、摄影、育儿、旅行、美食、宠物、读书、音乐、游戏、健康"]
}
人物故事必须基于【全部聊天历史】，不是只写最近：
1) 最重要是「开始 / 怎么认识」和「近况」，以及每年/每个阶段的经历与关系变化；
2) story_chapters 先写开始/初识（用最早消息年份），再按年份或连续阶段写有聊天的时期；某年没聊天可跳过，或在相邻章节里说明那几年联系不多；
3) 最后写近况阶段；recent_focus 仍独立列出，不代替人物故事；
4) 每个章节 40到180 字，具体、有温度；总故事约 300到1000 字，但不要凑字数；不能确定的事省略，不要编造；
5) 每章节尽量给 1 到 2 条 evidence_refs（总依据不超过 8 条），只引用摘录里出现的原句，并带上 period；
6) 如果聊天内容主要是业务/服务/营销群发，要如实判为 client/service/colleague 等，不要因为礼貌词抬高亲密度。
称呼、近况、相处备忘与依据都必须是聊天里明确出现或可直接核对的内容；聊天不够时不要猜测。"""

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


_HISTORY_EVENT_WORDS = ("生日", "结婚", "婚礼", "搬家", "毕业", "考试", "旅行", "旅游", "工作", "项目",
                        "面试", "入职", "离职", "生病", "医院", "孩子", "宝宝", "过年", "春节", "买房", "装修")
_STOP_TERMS = {"我们", "你们", "他们", "这个", "那个", "什么", "怎么", "可以", "没有", "不是", "一个", "一下",
               "今天", "明天", "昨天", "最近", "时候", "知道", "觉得", "还是", "就是", "然后", "所以", "因为",
               "如果", "但是", "已经", "现在", "真的", "谢谢", "你好", "好的", "收到", "哈哈", "哈哈哈", "自己",
               "这里", "那里", "一起", "有点", "比较", "非常", "还有", "或者", "不过", "其实", "应该", "可能"}


def _history_line(m: dict[str, Any], limit: int = 140) -> str:
    date = time.strftime("%Y-%m-%d", time.localtime(m["ts"]))
    txt = m["text"]
    if len(txt) > limit:
        txt = txt[:limit] + "…"
    return f"{date} {'我' if m['me'] else 'TA'}: {txt}"


def _history_msg(row: sqlite3.Row) -> dict[str, Any] | None:
    ts = int(row["create_time"] or 0)
    txt = _text_content(row["content"])
    if not ts or not txt:
        return None
    return {"ts": ts, "me": bool(row["is_sender"]), "text": txt,
            "shard": int(row["shard"] or 0), "local_id": int(row["local_id"] or 0)}


def _top_history_terms(messages: list[dict[str, Any]], limit: int = 10) -> list[str]:
    text = " ".join(m.get("text") or "" for m in messages[:240])
    if not text.strip():
        return []
    terms: list[str] = []
    try:
        import jieba  # type: ignore
        terms = [w.strip() for w in jieba.lcut(text)]
    except Exception:
        terms = re.findall(r"[\u4e00-\u9fff]{2,6}|[A-Za-z]{3,}", text)
    counts = Counter(w for w in terms
                     if 2 <= len(w) <= 8 and w not in _STOP_TERMS and re.search(r"[\u4e00-\u9fffA-Za-z]", w))
    out: list[str] = []
    for w, n in counts.most_common(limit * 2):
        if n < 2 and out:
            break
        if w not in out:
            out.append(w)
        if len(out) >= limit:
            break
    return out


def sample_chat_history(assets_db: str | Path, chat_id: str,
                        limit_chars: int = MAX_CHAT_CHARS) -> tuple[list[dict[str, Any]], int, dict[str, Any]]:
    """Deterministic full-history stratified sampler.

    Keeps the earliest messages (how it started), recent messages (for 近况), and
    proportional per-year samples (first/last/middle + event-keyword hits) so even
    a 160k-message chat covers every active year within the character budget.
    """
    if not chat_id:
        return [], 0, {"scope": "full_history", "years": []}
    conn = _connect_assets(assets_db)
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(messages)")}
        if "content" not in cols or "create_time" not in cols:
            return [], 0, {"scope": "full_history", "years": []}
        shard_expr = "db_shard" if "db_shard" in cols else "0"
        lid_expr = "local_id" if "local_id" in cols else "0"
        sel = (f"SELECT is_sender, create_time, content, {shard_expr} AS shard, "
               f"{lid_expr} AS local_id FROM messages ")
        base_where = "chat_id=? AND base_type=1 AND content IS NOT NULL AND create_time IS NOT NULL"
        try:
            total = int(conn.execute("SELECT count(*) FROM messages WHERE chat_id=? AND base_type=1 AND content IS NOT NULL",
                                     (chat_id,)).fetchone()[0])
            year_rows = conn.execute(
                "SELECT strftime('%Y', create_time, 'unixepoch', 'localtime') AS y, "
                "COUNT(*) AS n, MIN(create_time) AS first_ts, MAX(create_time) AS last_ts "
                "FROM messages WHERE " + base_where + " GROUP BY y ORDER BY y", (chat_id,)
            ).fetchall()
        except sqlite3.Error:
            return [], 0, {"scope": "full_history", "years": []}
        if total <= 0:
            return [], 0, {"scope": "full_history", "years": [], "total_text_messages": 0}

        def fetch(extra: str, args: tuple[Any, ...], order: str, limit: int = 20, offset: int = 0) -> list[dict[str, Any]]:
            try:
                rows = conn.execute(
                    sel + "WHERE " + base_where + extra + " ORDER BY " + order + " LIMIT ? OFFSET ?",
                    (chat_id,) + args + (limit, offset)
                ).fetchall()
            except sqlite3.Error:
                return []
            out = []
            for r in rows:
                m = _history_msg(r)
                if m is not None:
                    out.append(m)
            return out

        # Earliest tail (how it started) and latest head (近况).
        earliest = fetch("", (), "create_time ASC, local_id ASC", 6)
        latest_desc = fetch("", (), "create_time DESC, local_id DESC", 18)
        latest = list(reversed(latest_desc))
        per_year: dict[str, list[dict[str, Any]]] = {}
        year_counts: dict[str, int] = {}
        for yr in year_rows:
            y = str(yr["y"] or "")
            if not y:
                continue
            n = int(yr["n"] or 0)
            first_ts = int(yr["first_ts"] or 0); last_ts = int(yr["last_ts"] or 0)
            year_counts[y] = n
            rng = (first_ts, last_ts)
            firsts = fetch(" AND create_time BETWEEN ? AND ?", rng, "create_time ASC, local_id ASC", 2)
            lasts = fetch(" AND create_time BETWEEN ? AND ?", rng, "create_time DESC, local_id DESC", 2)
            mids = fetch(" AND create_time BETWEEN ? AND ?", rng, "create_time ASC, local_id ASC", 1, max(0, n // 2))
            event_like = " AND (" + " OR ".join("content LIKE ?" for _ in _HISTORY_EVENT_WORDS) + ")"
            events = fetch(" AND create_time BETWEEN ? AND ?" + event_like,
                           rng + tuple(f"%{w}%" for w in _HISTORY_EVENT_WORDS),
                           "create_time ASC, local_id ASC", 2)
            per_year[y] = list(firsts) + list(events) + list(reversed(lasts)) + list(mids)

        # Deduplicate candidate messages while preserving deterministic order.
        def mkey(m: dict[str, Any]) -> tuple:
            return (int(m.get("shard") or 0), int(m.get("local_id") or 0), int(m.get("ts") or 0), (m.get("text") or "")[:30])

        chosen: list[dict[str, Any]] = []
        chosen_keys: set[tuple] = set()
        used = 0
        line_cache: dict[tuple, str] = {}
        meta_line_cache: dict[tuple, str] = {}

        def line_for(m: dict[str, Any]) -> str:
            k = mkey(m)
            if k not in line_cache:
                line_cache[k] = _history_line(m)
            return line_cache[k]

        def try_add(m: dict[str, Any], remaining_cap: int | None = None) -> bool:
            nonlocal used
            k = mkey(m)
            if k in chosen_keys:
                return False
            line = line_for(m)
            if used + len(line) + 1 > limit_chars:
                return False
            if remaining_cap is not None and used + len(line) + 1 > remaining_cap:
                return False
            chosen.append(m); chosen_keys.add(k); used += len(line) + 1
            return True

        # 1) Always try the first few messages (start) and last few (近况).
        for m in earliest:
            try_add(m)
        for m in latest:
            try_add(m)
        # 2) Per-year allocation: every active year gets representative coverage.
        years = sorted(per_year.keys())
        for idx, y in enumerate(years):
            remaining_years = len(years) - idx
            remaining_budget = max(0, limit_chars - used)
            target = max(140, remaining_budget // max(1, remaining_years))
            year_used = 0
            for m in per_year[y]:
                k = mkey(m)
                if k in chosen_keys:
                    continue
                line = line_for(m)
                if used + len(line) + 1 > limit_chars:
                    continue
                if year_used > 0 and year_used + len(line) > target:
                    continue
                if try_add(m):
                    year_used += len(line) + 1
        # 3) Fill leftover budget from remaining candidates, prioritizing years with fewer picks.
        leftovers: list[dict[str, Any]] = []
        for y in years:
            leftovers.extend(per_year[y])
        leftovers.extend(latest)
        leftovers.extend(earliest)
        for m in leftovers:
            if used + len(line_for(m)) + 1 > limit_chars:
                continue
            try_add(m)
        chosen.sort(key=lambda m: (int(m.get("ts") or 0), int(m.get("shard") or 0), int(m.get("local_id") or 0)))
        tagged: list[dict[str, Any]] = []
        for m in chosen:
            tagged.append({
                "line": line_for(m), "ts": m["ts"], "me": m["me"], "text": m["text"],
                "message_id": f"{chat_id}:{m.get('shard', 0)}:{m.get('local_id', 0)}",
                "year": time.strftime("%Y", time.localtime(m["ts"])),
            })
        all_ts = [m["ts"] for m in chosen] or [int(r["first_ts"] or 0) for r in year_rows if r["first_ts"]]
        meta = {
            "scope": "full_history", "total_text_messages": total,
            "sampled_messages": len(tagged), "years": years, "year_counts": year_counts,
            "history_start": time.strftime("%Y-%m-%d", time.localtime(min(all_ts))) if all_ts else "",
            "history_end": time.strftime("%Y-%m-%d", time.localtime(max(all_ts))) if all_ts else "",
            "first_message": (tagged[0]["line"] if tagged else ""),
            "high_frequency_topics": _top_history_terms(chosen),
            "input_chars": sum(len(x["line"]) + 1 for x in tagged),
        }
        return tagged, total, meta
    finally:
        conn.close()


def sample_chat(assets_db: str | Path, chat_id: str, limit_chars: int = MAX_CHAT_CHARS) -> tuple[list[dict[str, Any]], int]:
    """Backward-compatible wrapper around the full-history sampler."""
    lines, total, _meta = sample_chat_history(assets_db, chat_id, limit_chars)
    return lines, total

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


def _as_story(v: Any, limit: int = 1400) -> str:
    """Preserve paragraph/line breaks, unescape literal \\n, strip simple markdown headings."""
    if not isinstance(v, str):
        return ""
    s = v.replace("\r\n", "\n").replace("\r", "\n")
    # Some models double-escape newlines inside JSON strings; turn literal \n into real breaks.
    if "\\n" in s or "\\r" in s:
        s = s.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\r", "\n")
    lines_out: list[str] = []
    for raw_line in s.split("\n"):
        line = raw_line.strip()
        line = re.sub(r"^\s{0,3}#{1,6}\s*", "", line)          # markdown heading -> plain
        line = re.sub(r"^\s*[-*]\s+", "· ", line)               # list marker -> readable bullet
        line = re.sub(r"\*\*(.+?)\*\*", r"\1", line)           # strip bold markers
        line = re.sub(r"`([^`]+)`", r"\1", line)                 # strip inline code ticks
        lines_out.append(line)
    out = "\n".join(lines_out)
    out = re.sub(r"\n[ \t]+\n", "\n\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out[:limit]


def _clean_terms_list(v: Any, max_n: int = 8) -> list[str]:
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, (list, tuple)):
        return []
    out: list[str] = []
    for item in v:
        if isinstance(item, Mapping):
            quote = _as_text(item.get("quote") or item.get("text") or item.get("snippet"), 120)
            if quote:
                out.append(quote)
        else:
            quote = _as_text(item, 120)
            if quote:
                out.append(quote)
        if len(out) >= max_n:
            break
    return out


def _normalize_story_chapters(obj: Mapping[str, Any]) -> list[dict[str, str]]:
    raw = obj.get("story_chapters")
    if not isinstance(raw, list):
        raw = obj.get("story_stage")
    chapters: list[dict[str, str]] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, Mapping):
                continue
            period = _as_text(item.get("period") or item.get("years") or item.get("year"), 28)
            title = _as_text(item.get("title") or item.get("name") or item.get("label"), 36)
            text = _as_story(item.get("text") or item.get("content") or item.get("story"), 700)
            if not text and not title:
                continue
            if not title:
                title = period or "片段"
            if not period:
                period = ""
            chapters.append({"period": period, "title": title, "text": text})
            if len(chapters) >= 12:
                break
    return chapters

def _clean_sentences(v: Any, max_n: int, limit: int = 80) -> list[str]:
    if isinstance(v, str):
        v = [x.strip() for x in re.split(r"[\n；;]+", v) if x.strip()]
    elif isinstance(v, (tuple, set)):
        v = list(v)
    if not isinstance(v, list):
        return []
    out: list[str] = []
    for x in v:
        if isinstance(x, (dict, list)):
            continue
        s = _as_text(x, limit)
        if s and s not in out:
            out.append(s)
        if len(out) >= max_n:
            break
    return out


def _normalize_evidence_refs(obj: dict[str, Any]) -> list[dict[str, str]]:
    raw = obj.get("evidence_refs")
    refs: list[dict[str, str]] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                quote = _as_text(item, 120)
                if quote:
                    refs.append({"quote": quote, "date": "", "sender": "", "message_id": "", "period": ""})
            elif isinstance(item, Mapping):
                quote = _as_text(item.get("quote") or item.get("text") or item.get("snippet"), 120)
                if not quote:
                    continue
                refs.append({
                    "quote": quote,
                    "date": _as_text(item.get("date"), 20),
                    "sender": _as_text(item.get("sender"), 20),
                    "message_id": _as_text(item.get("message_id"), 120),
                    "period": _as_text(item.get("period") or item.get("chapter") or item.get("stage"), 28),
                })
            if len(refs) >= MAX_EVIDENCE_REFS:
                break
    if not refs:
        for ev in _clean_list(obj.get("evidence"), MAX_EVIDENCE_REFS):
            refs.append({"quote": ev[:120], "date": "", "sender": "", "message_id": "", "period": ""})
    return refs[:MAX_EVIDENCE_REFS]

def normalize_ai_result(obj: Any) -> dict[str, Any]:
    """Schema-tolerant normalization: defaults for missing fields, extras ignored,
    strings/lists/numbers corrected without inventing content. Backward compatible
    with v1/v3 cached results (missing chapters/scope become empty defaults; old story stays)."""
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
    suggested = []
    for tag in _clean_list(obj.get("suggested_tags"), 6):
        if tag in SUGGESTED_TAG_VOCAB and tag not in suggested:
            suggested.append(tag)
        if len(suggested) >= 3:
            break
    evidence = _clean_list(obj.get("evidence"), MAX_EVIDENCE_REFS)
    refs = _normalize_evidence_refs(obj)
    chapters = _normalize_story_chapters(obj)
    story = _as_story(obj.get("story"), 2400)
    if not story and chapters:
        story = _as_story("\n\n".join(
            (f"{c['period']} · {c['title']}\n{c['text']}" if c["period"] else f"{c['title']}\n{c['text']}")
            for c in chapters), 2400)
    if not evidence:
        evidence = [r["quote"] for r in refs][:MAX_EVIDENCE_REFS]
    scope = _as_text(obj.get("story_scope"), 30)
    if chapters and not scope:
        scope = "full_history"
    return {
        "relationship_type": rt,
        "relationship_label": _as_text(obj.get("relationship_label"), 24),
        "closeness": closeness,
        "summary": _as_text(obj.get("summary"), 160),
        "how_they_call_me": _clean_list(obj.get("how_they_call_me"), 3),
        "how_i_call_them": _clean_list(obj.get("how_i_call_them"), 3),
        "recent_focus": _clean_sentences(obj.get("recent_focus"), 3),
        "notes": _clean_sentences(obj.get("notes"), 3),
        "story": story,
        "story_chapters": chapters,
        "story_scope": scope,
        "evidence": evidence,
        "evidence_refs": refs,
        "suggested_tags": suggested,
    }

def _has_ai_content(result: dict[str, Any]) -> bool:
    if int(result.get("closeness") or 0) > 0:
        return True
    for k in ("relationship_label", "summary", "story"):
        if _as_text(result.get(k)):
            return True
    for k in ("how_they_call_me", "how_i_call_them", "evidence", "evidence_refs",
              "recent_focus", "notes", "suggested_tags", "story_chapters"):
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


EDITABLE_AI_FIELDS = ("relationship_type", "relationship_label", "how_they_call_me",
                       "how_i_call_them", "recent_focus", "notes", "story")


def _norm_ws(s: Any) -> str:
    return re.sub(r"[\s，。！？、,.!?~～…;；:：\"'“”‘’()（）]" , "", str(s or "")).lower()


def _map_evidence_refs(result: dict[str, Any], messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Best-effort mapping of evidence quotes to real sampled messages (full history).
    Unmatched references remain quote-only so the UI can still show them without a fake id."""
    refs = result.get("evidence_refs") or []
    mapped: list[dict[str, str]] = []
    for ref in refs[:MAX_EVIDENCE_REFS]:
        if not isinstance(ref, dict):
            continue
        quote = _as_text(ref.get("quote"), 120)
        if not quote:
            continue
        item = {
            "quote": quote,
            "date": _as_text(ref.get("date"), 20),
            "sender": _as_text(ref.get("sender"), 20),
            "message_id": _as_text(ref.get("message_id"), 120),
            "period": _as_text(ref.get("period"), 28),
        }
        qn = _norm_ws(quote)
        best = None
        best_score = 0.0
        for m in messages or []:
            mid = _as_text(m.get("message_id"), 120)
            if item["message_id"] and mid and item["message_id"] == mid:
                best = m; best_score = 1.0; break
            txt = _norm_ws(m.get("text"))
            if not qn or not txt:
                continue
            if qn in txt or txt in qn:
                score = 1.0
            else:
                score = difflib.SequenceMatcher(None, qn, txt).ratio()
            if score > best_score:
                best = m; best_score = score
        if best is not None and best_score >= 0.55:
            ts = int(best.get("ts") or 0)
            if ts and not item["date"]:
                item["date"] = time.strftime("%Y-%m-%d", time.localtime(ts))
            if not item["sender"]:
                item["sender"] = "我" if best.get("me") else "TA"
            if not item["message_id"]:
                item["message_id"] = _as_text(best.get("message_id"), 120)
            if not item["period"] and best.get("year"):
                item["period"] = _as_text(best.get("year"), 28)
        mapped.append(item)
    result["evidence_refs"] = mapped
    if mapped and not result.get("evidence"):
        result["evidence"] = [x["quote"] for x in mapped][:MAX_EVIDENCE_REFS]
    return result

def _state_row(conn: sqlite3.Connection, pid: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM person_ai_state WHERE person_id=?", (pid,)).fetchone()
    if not row:
        return {"confirmed": 0, "cleared": 0, "override": {}, "ignored_tags": []}
    try:
        override = json.loads(row["override_json"] or "{}")
    except Exception:
        override = {}
    try:
        ignored = json.loads(row["ignored_tags_json"] or "[]")
    except Exception:
        ignored = []
    return {"confirmed": int(row["confirmed"] or 0), "cleared": int(row["cleared"] or 0),
            "override": override if isinstance(override, dict) else {},
            "ignored_tags": [str(x) for x in ignored] if isinstance(ignored, list) else []}


def _upsert_state(conn: sqlite3.Connection, pid: str, *, confirmed: int | None = None,
                  cleared: int | None = None, override: dict[str, Any] | None = None,
                  ignored_tags: list[str] | None = None) -> None:
    state = _state_row(conn, pid)
    conn.execute(
        "INSERT INTO person_ai_state(person_id,confirmed,cleared,override_json,ignored_tags_json,updated_at) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(person_id) DO UPDATE SET confirmed=excluded.confirmed,"
        "cleared=excluded.cleared,override_json=excluded.override_json,ignored_tags_json=excluded.ignored_tags_json,updated_at=excluded.updated_at",
        (pid,
         1 if (state["confirmed"] if confirmed is None else confirmed) else 0,
         1 if (state["cleared"] if cleared is None else cleared) else 0,
         json.dumps(state["override"] if override is None else override, ensure_ascii=False),
         json.dumps(state["ignored_tags"] if ignored_tags is None else ignored_tags, ensure_ascii=False),
         int(time.time())),
    )


def _normalize_override_patch(fields: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "relationship_type" in fields:
        rt = _as_text(fields.get("relationship_type")).lower()
        if rt not in ("partner", "family", "friend", "colleague", "client", "service", "acquaintance", "other"):
            rt = "other"
        out["relationship_type"] = rt
    if "relationship_label" in fields:
        out["relationship_label"] = _as_text(fields.get("relationship_label"), 24)
    if "how_they_call_me" in fields:
        out["how_they_call_me"] = _clean_list(fields.get("how_they_call_me"), 3)
    if "how_i_call_them" in fields:
        out["how_i_call_them"] = _clean_list(fields.get("how_i_call_them"), 3)
    if "recent_focus" in fields:
        out["recent_focus"] = _clean_sentences(fields.get("recent_focus"), 3)
    if "notes" in fields:
        out["notes"] = _clean_sentences(fields.get("notes"), 3)
    if "story" in fields:
        out["story"] = _as_story(fields.get("story"), 2400)
    return out


def _build_ai_payload(conn: sqlite3.Connection, pid: str, row: sqlite3.Row) -> dict[str, Any]:
    try:
        raw = json.loads(row["result_json"] or "{}")
    except Exception:
        raw = {}
    result = normalize_ai_result(raw)
    state = _state_row(conn, pid)
    override = state["override"]
    for k, v in override.items():
        if k in EDITABLE_AI_FIELDS:
            result[k] = v
    if "story" in override:
        # Manual story override is the source of truth; do not render stale AI chapters.
        result["story_chapters"] = []
        result["story_scope"] = "manual"
    formal_tags: list[str] = []
    try:
        prow = conn.execute("SELECT tags_json FROM persons WHERE id=?", (pid,)).fetchone()
        if prow:
            formal_tags = [str(x) for x in (_json_load_list(prow["tags_json"])) if str(x)]
    except Exception:
        formal_tags = []
    ignored = state["ignored_tags"]
    result["suggested_tags"] = [x for x in (result.get("suggested_tags") or [])
                                if x not in ignored and x not in formal_tags][:3]
    return {
        "result": result, "model": row["model"], "status": row["status"], "error": row["error"] or "",
        "updated_at": row["updated_at"], "profile_id": row["profile_id"],
        "confirmed": bool(state["confirmed"]), "edited": bool(override),
        "edited_fields": sorted(k for k in override if k in EDITABLE_AI_FIELDS),
        "ignored_tags": ignored, "cleared": bool(state["cleared"]),
    }


def _json_load_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    try:
        val = json.loads(raw or "[]")
        return val if isinstance(val, list) else []
    except Exception:
        return []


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
        lines, text_total, history_meta = sample_chat_history(assets_db, chat_id, MAX_CHAT_CHARS)
        fp = _fingerprint(row, text_total, model_name)
        old = conn.execute("SELECT * FROM person_ai WHERE person_id=?", (pid,)).fetchone()
        if old and not force and old["status"] == "ok" and old["fingerprint"] == fp and old["result_json"]:
            try:
                payload = _build_ai_payload(conn, pid, old)
                return {"ok": True, "cached": True, "person_id": pid, "ai": payload["result"],
                        "model": old["model"], "updated_at": old["updated_at"],
                        "person_ai": payload}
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
            "history_start": history_meta.get("history_start") or "",
            "history_end": history_meta.get("history_end") or "",
            "history_years": history_meta.get("years") or [],
            "history_year_counts": history_meta.get("year_counts") or {},
            "high_frequency_topics": history_meta.get("high_frequency_topics") or [],
            "full_history_scope": "full_history",
            "chat_excerpt_lines": len(lines),
        }
        year_blocks: list[str] = []
        by_year: dict[str, list[dict[str, Any]]] = {}
        for item in lines:
            by_year.setdefault(str(item.get("year") or ""), []).append(item)
        for y in sorted(by_year.keys()):
            year_blocks.append(f"【{y or '未知年份'}（共 {history_meta.get('year_counts', {}).get(y, len(by_year[y]))} 条文字消息，抽样 {len(by_year[y])} 条）】\n" +
                               "\n".join(x["line"] for x in by_year[y]))
        start_lines = lines[:4]
        recent_lines = lines[-10:] if len(lines) > 10 else lines
        user_prompt = (
            "【人物元数据（全历史范围）】\n" + json.dumps(meta, ensure_ascii=False) +
            "\n\n【开始 / 最早聊天摘录（怎么认识）】\n" + "\n".join(x["line"] for x in start_lines) +
            "\n\n【按年份分层摘录（覆盖全部聊天历史；每一年有聊天就写章节）】\n" + "\n\n".join(year_blocks) +
            "\n\n【最近聊天摘录（仅用于近况 recent_focus 与最后章节）】\n" + "\n".join(x["line"] for x in recent_lines) +
            "\n\n请基于全部历史输出 JSON：开始/怎么认识 + 每年或阶段章节 + 近况；不要只写最近。"
        )
        router = LLMRouter(prof)
        result = None
        last_reason = ""
        raw = router.complete(SYSTEM_PROMPT, user_prompt, max_tokens=1800, temperature=0.2)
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
                                  max_tokens=1800, temperature=0.0)
            result, last_reason = parse_and_normalize_ai_result(raw)
            if result is None:
                _log_parse_failure(attempt, raw, last_reason)
        if result is None:
            raise RuntimeError("AI 返回的内容格式不对，已重试 2 次仍未成功；本次没有保存任何结果，请稍后再试。")
        result = _map_evidence_refs(result, lines)
        now = int(time.time())
        conn.execute(
            "INSERT INTO person_ai(person_id,profile_id,model,status,error,fingerprint,result_json,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(person_id) DO UPDATE SET "
            "profile_id=excluded.profile_id, model=excluded.model, status=excluded.status, error=excluded.error, "
            "fingerprint=excluded.fingerprint, result_json=excluded.result_json, updated_at=excluded.updated_at",
            (pid, int(prof.get("id") or 0), model_name, "ok", "", fp, json.dumps(result, ensure_ascii=False), now),
        )
        # Regeneration preserves manual edits (override) and ignored tags, but
        # clears an old confirmation because the underlying AI content changed.
        _upsert_state(conn, pid, confirmed=0, cleared=0)
        conn.commit()
        row2 = conn.execute("SELECT * FROM person_ai WHERE person_id=?", (pid,)).fetchone()
        payload = _build_ai_payload(conn, pid, row2) if row2 else None
        return {"ok": True, "cached": False, "person_id": pid, "ai": result,
                "model": model_name, "updated_at": now, "evidence_lines": len(lines),
                "history_years": history_meta.get("years") or [],
                "sampled_messages": len(lines), "input_chars": history_meta.get("input_chars", 0),
                "person_ai": payload}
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
        return _build_ai_payload(conn, pid, row)
    finally:
        conn.close()


def save_person_ai_override(people_db: str | Path, pid: str, fields: Mapping[str, Any]) -> dict[str, Any] | None:
    conn = connect_people(people_db)
    try:
        row = conn.execute("SELECT 1 FROM person_ai WHERE person_id=?", (pid,)).fetchone()
        if not row:
            raise ValueError("人物印象不存在")
        state = _state_row(conn, pid)
        patch = _normalize_override_patch(fields or {})
        merged = dict(state["override"])
        merged.update(patch)
        _upsert_state(conn, pid, override=merged, cleared=0)
        conn.commit()
        arow = conn.execute("SELECT * FROM person_ai WHERE person_id=?", (pid,)).fetchone()
        return _build_ai_payload(conn, pid, arow) if arow else None
    finally:
        conn.close()


def confirm_person_ai(people_db: str | Path, pid: str, confirmed: bool = True) -> dict[str, Any] | None:
    conn = connect_people(people_db)
    try:
        row = conn.execute("SELECT * FROM person_ai WHERE person_id=?", (pid,)).fetchone()
        if not row:
            raise ValueError("人物印象不存在")
        _upsert_state(conn, pid, confirmed=1 if confirmed else 0, cleared=0)
        conn.commit()
        return _build_ai_payload(conn, pid, row)
    finally:
        conn.close()


def clear_person_ai(people_db: str | Path, pid: str) -> None:
    conn = connect_people(people_db)
    try:
        conn.execute("DELETE FROM person_ai WHERE person_id=?", (pid,))
        conn.execute("DELETE FROM person_ai_state WHERE person_id=?", (pid,))
        conn.commit()
    finally:
        conn.close()


def save_person_tags(people_db: str | Path, pid: str, tags: Iterable[Any]) -> list[str]:
    conn = connect_people(people_db)
    try:
        row = conn.execute("SELECT 1 FROM persons WHERE id=?", (pid,)).fetchone()
        if not row:
            raise ValueError("人物不存在")
        out: list[str] = []
        for raw in tags or []:
            s = _as_text(raw, 20)
            if s and s not in out:
                out.append(s)
            if len(out) >= 12:
                break
        conn.execute("UPDATE persons SET tags_json=?, updated_at=? WHERE id=?",
                     (json.dumps(out, ensure_ascii=False), int(time.time()), pid))
        conn.commit()
        return out
    finally:
        conn.close()


def act_on_suggested_tag(people_db: str | Path, pid: str, tag: str, action: str) -> dict[str, Any]:
    tag = _as_text(tag, 20)
    action = (action or "").strip().lower()
    if action not in ("accept", "ignore"):
        raise ValueError("未知标签操作")
    if not tag:
        raise ValueError("缺少标签")
    if tag not in SUGGESTED_TAG_VOCAB:
        raise ValueError("标签不在建议词表中")
    conn = connect_people(people_db)
    try:
        prow = conn.execute("SELECT tags_json FROM persons WHERE id=?", (pid,)).fetchone()
        if not prow:
            raise ValueError("人物不存在")
        state = _state_row(conn, pid)
        tags = [str(x) for x in _json_load_list(prow["tags_json"]) if str(x)]
        ignored = list(state["ignored_tags"])
        if action == "accept":
            if tag not in tags:
                tags.append(tag)
            tags = tags[:12]
            ignored = [x for x in ignored if x != tag]
            conn.execute("UPDATE persons SET tags_json=?, updated_at=? WHERE id=?",
                         (json.dumps(tags, ensure_ascii=False), int(time.time()), pid))
        else:
            if tag not in ignored:
                ignored.append(tag)
        _upsert_state(conn, pid, ignored_tags=ignored)
        conn.commit()
        arow = conn.execute("SELECT * FROM person_ai WHERE person_id=?", (pid,)).fetchone()
        return {"tags": tags, "ai": _build_ai_payload(conn, pid, arow) if arow else None}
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
