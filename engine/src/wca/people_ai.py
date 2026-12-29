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
import unicodedata
from collections import Counter
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Iterable, Mapping

from .llm_json import extract_json_object
from . import llm_json as _llm_json
from .egress import should_redact_target
from .people_privacy import (
    as_bool,
    profile_privacy,
    redact_sensitive_text,
    resolve_excerpt_limit,
)
from .push.engine import LLMRouter
from .push.store import PushStore

PROMPT_VERSION = "person-ai-v4"
STORY_MAX_TOKENS = 4096
STORY_MAX_TOKENS_RETRY = 8192
STORY_MAX_ATTEMPTS = 3
SUGGESTED_TAG_VOCAB = ("家人", "老同学", "同事", "客户", "服务", "运动", "摄影", "育儿", "旅行", "美食", "宠物", "读书", "音乐", "游戏", "健康")
MAX_CHAT_CHARS = 9000
MAX_EVIDENCE_REFS = 8
SYSTEM_PROMPT_SUMMARY = ("系统提示（摘要）：只根据按开场/高密度节点/最近片段挑出的关键摘录（不是全文）与人物元数据输出 JSON"
                         "（关系定位、称呼、近况、相处备忘、按年份/阶段的人物故事与依据等）；不包含密钥，不上传完整数据库或附件。")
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
  "story_scope": "full_history",
  "evidence": ["最多8条简短原文依据"],
  "evidence_refs": [{"quote": "聊天原文短句", "date": "YYYY-MM-DD", "sender": "我或TA", "period": "2018"}],
  "suggested_tags": ["最多3个标签，只能从以下词表选择：家人、老同学、同事、客户、服务、运动、摄影、育儿、旅行、美食、宠物、读书、音乐、游戏、健康"]
}
人物故事必须基于提供的【关键摘录（不是全文）】：摘录按开场、高密度节点（聊得最密的日子）与最近高密度片段挑选，不是完整聊天记录，也不是只写最近：
0) 不需要输出合并版 story（可省略或留空；后端会按 story_chapters 自动合并成完整故事，若你仍输出 story 也会兼容读取），请把篇幅留给 story_chapters，避免重复导致输出被截断；
1) 最重要是「开始 / 怎么认识」和「近况」，以及高密度节点所体现的阶段经历与关系变化；
2) story_chapters 先写开始/初识（用最早消息年份），再按年份或连续阶段写摘录覆盖的时期；未覆盖的年份可写「联系不多/没有摘录」，不得编造没看到的内容；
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


_URL_ONLY_RE = re.compile(r"(?i)^(?:https?://\S+|www\.\S+)$")
_SYSTEM_ONLY_RE = re.compile(
    r"^\[(?:" + "\u56fe\u7247|\u8868\u60c5|\u52a8\u753b\u8868\u60c5|\u8bed\u97f3|\u89c6\u9891|\u6587\u4ef6|\u94fe\u63a5|\u4f4d\u7f6e|\u540d\u7247|\u8f6c\u8d26|\u7ea2\u5305|\u804a\u5929\u8bb0\u5f55|\u7cfb\u7edf\u6d88\u606f|\u64a4\u56de|\u62cd\u4e00\u62cd" + r")\]$"
)
_LOW_SIGNAL_RE = re.compile(
    r"^(?:好的?|好滴|收到|谢谢|多谢|感谢|在吗|在不在|早|早安|晚安|哈哈+|呵呵+|嘿嘿+|嗯+|哦+|啊+|额+|喔+|呀+|吧|呢|ok+|okay|hi|hello|👍+|🙏+)$",
    re.I,
)


def _is_noise_text(text: Any) -> bool:
    t = str(text or "").strip()
    if not t:
        return True
    if _URL_ONLY_RE.fullmatch(t):
        return True
    if _SYSTEM_ONLY_RE.fullmatch(t):
        return True
    if re.match(r"^(?:\u3010?(?:\u7cfb\u7edf\u6d88\u606f|\u5fae\u4fe1\u56e2\u961f)|\u4f60\u5df2\u6dfb\u52a0\u4e86|\u5bf9\u65b9\u5df2\u901a\u8fc7|\u4ee5\u4e0a\u662f\u6253\u62db\u547c|\u62cd\u4e86\u62cd)", t):
        return True
    if len(t) <= 80 and re.search(r"\u9000\u8ba2|\u56deT\u9000\u8ba2|\u56de\u590dTD|\u4f18\u60e0\u5238|\u9650\u65f6\u79d2\u6740|\u70b9\u51fb\u94fe\u63a5|\u52a0\u5fae\u4fe1", t):
        return True
    core = re.sub(r"(?i)https?://\S+|www\.\S+", " ", t)
    # Pure punctuation/emoji/symbol messages carry no textual information.
    if not any(unicodedata.category(ch)[0] in ("L", "N") for ch in core):
        return True
    if _LOW_SIGNAL_RE.fullmatch(re.sub(r"\s+", "", core)):
        return True
    return False


def _sample_day_ord(ts: int) -> int:
    return datetime.fromtimestamp(int(ts)).date().toordinal()


def _sample_windows(msgs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """3-calendar-day rolling density windows: message count + text chars."""
    by_day: dict[int, list[dict[str, Any]]] = {}
    for m in msgs:
        by_day.setdefault(_sample_day_ord(m["ts"]), []).append(m)
    windows: list[dict[str, Any]] = []
    for d in sorted(by_day):
        win: list[dict[str, Any]] = []
        for dd in (d - 1, d, d + 1):
            win.extend(by_day.get(dd, []))
        if not win:
            continue
        win.sort(key=lambda m: (int(m.get("ts") or 0), int(m.get("shard") or 0), int(m.get("local_id") or 0)))
        chars = sum(len(str(m.get("text") or "")) for m in win)
        score = len(win) * 20 + sum(min(len(str(m.get("text") or "")), 300) for m in win)
        windows.append({
            "center": d, "msgs": win, "score": score,
            "count": len(win), "chars": chars,
        })
    return windows


def _sample_representative(msgs: list[dict[str, Any]], max_n: int = 5) -> list[dict[str, Any]]:
    """First/last + highest-information (longest) messages from a dense window."""
    ordered = sorted(msgs, key=lambda m: (int(m.get("ts") or 0), int(m.get("shard") or 0), int(m.get("local_id") or 0)))
    n = len(ordered)
    if n <= max_n:
        return ordered
    picked: list[int] = []
    for idx in (0, n - 1, 1, n - 2):
        if 0 <= idx < n and idx not in picked:
            picked.append(idx)
        if len(picked) >= max_n:
            break
    for idx in sorted(range(n), key=lambda i: (-len(str(ordered[i].get("text") or "")), i)):
        if idx not in picked:
            picked.append(idx)
        if len(picked) >= max_n:
            break
    for idx in range(n):
        if idx not in picked:
            picked.append(idx)
        if len(picked) >= max_n:
            break
    return [ordered[i] for i in sorted(picked[:max_n])]


def _sample_full_history(assets_db: str | Path, chat_id: str,
                         limit_chars: int = MAX_CHAT_CHARS) -> tuple[list[dict[str, Any]], int, dict[str, Any]]:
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
            total = int(conn.execute(
                "SELECT count(*) FROM messages WHERE chat_id=? AND base_type=1 AND content IS NOT NULL",
                (chat_id,)).fetchone()[0])
            rows = conn.execute(
                sel + "WHERE " + base_where + " ORDER BY create_time ASC, local_id ASC",
                (chat_id,)).fetchall()
        except sqlite3.Error:
            return [], 0, {"scope": "full_history", "years": []}
        if total <= 0:
            return [], 0, {"scope": "full_history", "years": [], "total_text_messages": 0}

        messages: list[dict[str, Any]] = []
        skipped_noise = 0
        last_spam: dict[tuple[bool, str], int] = {}
        for r in rows:
            m = _history_msg(r)
            if m is None:
                continue
            if _is_noise_text(m.get("text")):
                skipped_noise += 1
                continue
            spam_key = (bool(m.get("me")), re.sub(r"\s+", "", str(m.get("text") or "")).lower())
            prev = last_spam.get(spam_key)
            if prev is not None and int(m["ts"]) - prev < 6 * 3600:
                skipped_noise += 1
                continue
            last_spam[spam_key] = int(m["ts"])
            messages.append(m)

        if not messages:
            return [], total, {
                "scope": "full_history", "years": [], "total_text_messages": total,
                "valid_text_messages": 0, "skipped_noise_messages": skipped_noise,
            }

        messages.sort(key=lambda m: (int(m.get("ts") or 0), int(m.get("shard") or 0), int(m.get("local_id") or 0)))
        year_counts: dict[str, int] = {}
        for m in messages:
            y = time.strftime("%Y", time.localtime(int(m["ts"])))
            year_counts[y] = year_counts.get(y, 0) + 1
        years = sorted(year_counts.keys())

        def mkey(m: dict[str, Any]) -> tuple:
            return (int(m.get("shard") or 0), int(m.get("local_id") or 0), int(m.get("ts") or 0), (m.get("text") or "")[:30])

        line_cache: dict[tuple, str] = {}

        def line_for(m: dict[str, Any]) -> str:
            k = mkey(m)
            if k not in line_cache:
                line_cache[k] = _history_line(m, 200)
            return line_cache[k]

        # Budget split: opening ~15%, dense nodes ~55%, recent high-density + last ~30%.
        open_budget = int(limit_chars * 0.15)
        dense_budget = int(limit_chars * 0.55)
        recent_budget = max(0, limit_chars - open_budget - dense_budget)
        # Never send all messages, even for small chats: keep at most ~80% (at least 1).
        max_selected = max(1, min(len(messages), len(messages) - max(1, len(messages) // 5)))

        records: dict[tuple, dict[str, Any]] = {}
        total_used = 0
        section_counts: dict[str, int] = {"opening": 0, "dense": 0, "recent": 0}

        def try_add(m: dict[str, Any], section: str, node_label: str,
                    sec_used: int, sec_budget: int) -> tuple[bool, int]:
            nonlocal total_used
            k = mkey(m)
            if k in records or len(records) >= max_selected:
                return False, sec_used
            line = line_for(m)
            cost = len(line) + 1
            if total_used + cost > limit_chars:
                return False, sec_used
            if sec_used + cost > sec_budget:
                return False, sec_used
            records[k] = {
                "_m": m, "_line": line, "section": section, "node_label": node_label,
            }
            total_used += cost
            section_counts[section] = section_counts.get(section, 0) + 1
            return True, sec_used + cost

        # 1) Opening: earliest valid text messages (how they met), up to 8.
        open_used = 0
        for m in messages[:8]:
            ok, open_used = try_add(m, "opening", "开场", open_used, open_budget)
            if not ok and open_used >= open_budget:
                break

        # 2) Dense nodes: top 3-5 3-day windows, >=14 days apart, prefer year coverage.
        all_windows = _sample_windows(messages)
        best_by_year: dict[int, dict[str, Any]] = {}
        for w in sorted(all_windows, key=lambda x: (-x["score"], x["center"])):
            y = datetime.fromordinal(w["center"]).year
            if y not in best_by_year:
                best_by_year[y] = w
        nodes: list[dict[str, Any]] = []
        for _y, w in sorted(best_by_year.items(), key=lambda kv: (-kv[1]["score"], kv[1]["center"])):
            if len(nodes) >= 5:
                break
            if all(abs(w["center"] - n["center"]) >= 14 for n in nodes):
                nodes.append(w)
        for w in sorted(all_windows, key=lambda x: (-x["score"], x["center"])):
            if len(nodes) >= 5:
                break
            if all(w is not n for n in nodes) and all(abs(w["center"] - n["center"]) >= 14 for n in nodes):
                nodes.append(w)
        nodes.sort(key=lambda x: x["center"])
        dense_used = 0
        for node in nodes:
            start_s = datetime.fromordinal(node["center"] - 1).strftime("%Y-%m-%d")
            end_s = datetime.fromordinal(node["center"] + 1).strftime("%Y-%m-%d")
            label = f"{start_s} ~ {end_s}"
            for m in _sample_representative(node["msgs"], 5):
                ok, dense_used = try_add(m, "dense", label, dense_used, dense_budget)
                if dense_used >= dense_budget:
                    break

        # 3) Recent high-density window (last 30 days, fallback 90 days) + last 8 messages.
        last_ts = int(messages[-1]["ts"])
        recent_days = 30
        recent_pool = [m for m in messages if int(m["ts"]) >= last_ts - 30 * 86400]
        if len(recent_pool) < 4:
            recent_days = 90
            recent_pool = [m for m in messages if int(m["ts"]) >= last_ts - 90 * 86400]
        recent_windows = _sample_windows(recent_pool)
        recent_node = None
        if recent_windows:
            recent_node = sorted(recent_windows, key=lambda x: (-x["score"], -x["center"]))[0]
        recent_used = 0
        if recent_node:
            for m in _sample_representative(recent_node["msgs"], 4):
                ok, recent_used = try_add(m, "recent", "最近高密度", recent_used, recent_budget)
        for m in messages[-8:]:
            ok, recent_used = try_add(m, "recent", "最后几条", recent_used, recent_budget)

        chosen_messages = [rec["_m"] for rec in records.values()]
        chosen_messages.sort(key=lambda m: (int(m.get("ts") or 0), int(m.get("shard") or 0), int(m.get("local_id") or 0)))
        tagged: list[dict[str, Any]] = []
        for m in chosen_messages:
            k = mkey(m)
            rec = records[k]
            tagged.append({
                "line": line_for(m), "ts": m["ts"], "me": m["me"], "text": m["text"],
                "message_id": f"{chat_id}:{m.get('shard', 0)}:{m.get('local_id', 0)}",
                "year": time.strftime("%Y", time.localtime(m["ts"])),
                "section": rec["section"], "node_label": rec["node_label"],
            })
        sampled_ts = [int(x["ts"]) for x in tagged] or [int(m["ts"]) for m in messages]
        meta = {
            "scope": "full_history",
            "sampling_rule": "opening+dense_nodes+recent",
            "total_text_messages": total,
            "valid_text_messages": len(messages),
            "skipped_noise_messages": skipped_noise,
            "sampled_messages": len(tagged), "years": years, "year_counts": year_counts,
            "history_start": time.strftime("%Y-%m-%d", time.localtime(min(sampled_ts))),
            "history_end": time.strftime("%Y-%m-%d", time.localtime(max(sampled_ts))),
            "first_message": (tagged[0]["line"] if tagged else ""),
            "high_frequency_topics": _top_history_terms(chosen_messages),
            "input_chars": sum(len(x["line"]) + 1 for x in tagged),
            "sampled_sections": section_counts,
            "dense_nodes": [
                {"date": datetime.fromordinal(n["center"]).strftime("%Y-%m-%d"),
                 "count": n["count"], "chars": n["chars"]} for n in nodes
            ],
            "recent_window_days": recent_days,
        }
        return tagged, total, meta
    finally:
        conn.close()


def sample_chat_history(assets_db: str | Path, chat_id: str,
                        limit_chars: int = MAX_CHAT_CHARS) -> tuple[list[dict[str, Any]], int, dict[str, Any]]:
    """Deterministic key-excerpt sampler (never sends full chat text).

    Selects:
      1) opening: earliest valid messages (how they met);
      2) dense nodes: top 3-5 rolling 3-day windows by messages + text chars,
         spaced >=14 days, preferring distinct years;
      3) recent high-density: densest recent (30d, fallback 90d) window + last 8.
    Noise (pure emoji/links/system/marketing/repeated spam/low-signal) is filtered.
    Budget: remote 6000 by default / local 9000, ~15% / 55% / 30%.
    """
    return _sample_full_history(assets_db, chat_id, limit_chars)


def sample_chat(assets_db: str | Path, chat_id: str, limit_chars: int = MAX_CHAT_CHARS) -> tuple[list[dict[str, Any]], int]:
    """Backward-compatible wrapper around the full-history sampler."""
    lines, total, _meta = sample_chat_history(assets_db, chat_id, limit_chars)
    return lines, total

def _fingerprint(row: dict[str, Any], text_total: int, model: str, extra: str = "") -> str:
    raw = json.dumps({
        "v": PROMPT_VERSION, "model": model,
        "stats": row.get("stats") or {}, "label": row.get("relation_label") or "",
        "total": text_total, "last": row.get("last_ts") or 0, "extra": extra,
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


def _incomplete_json_reason(tail: str) -> str:
    """Classify a failed top-level JSON object decode as truncated vs invalid_json.

    Only structural state is inspected (strings/escapes and bracket stack); no
    content is logged or returned. An unclosed string or unclosed container means
    the model output was cut off -> truncated. Balanced but malformed input is
    invalid_json.
    """
    in_str = False
    esc = False
    stack: list[str] = []
    for ch in tail:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if not stack:
                return "invalid_json"
            opener = stack.pop()
            if (opener == "{" and ch != "}") or (opener == "[" and ch != "]"):
                return "invalid_json"
    if in_str or stack:
        return "truncated"
    return "invalid_json"


def _scan_result_object(text: str) -> tuple[dict[str, Any] | None, str]:
    """Find the first top-level JSON result object without falling into a nested one.

    The previous extractor scanned forward after a failed top-level decode and
    could return a nested chapter object from a truncated response, producing a
    misleading ``missing_expected_fields`` reason. Here a malformed top-level
    object is classified as ``truncated``/``invalid_json`` and scanning stops.
    """
    base = _llm_json._strip_wrappers(str(text or ""))
    if not base:
        return None, "not_json_object"
    variants = [base]
    no_comma = _llm_json._strip_trailing_commas(base)
    if no_comma != base:
        variants.append(no_comma)
    repaired = _llm_json._repair_fullwidth(base)
    if repaired != base:
        variants.append(repaired)
        repaired_nc = _llm_json._strip_trailing_commas(repaired)
        if repaired_nc != repaired:
            variants.append(repaired_nc)
    dec = json.JSONDecoder()
    saw_json_like = False
    saw_nonempty = False
    failure: str | None = None
    for cand in variants:
        pos = 0
        while True:
            idx = cand.find("{", pos)
            if idx < 0:
                break
            tail = cand[idx:]
            # Ignore stray braces in explanatory text; a JSON object starts with
            # optional whitespace then a quote (key) or closing brace (empty).
            if not re.match(r'\{\s*["}]', tail):
                pos = idx + 1
                continue
            saw_json_like = True
            try:
                obj, end = dec.raw_decode(cand, idx)
            except Exception:
                reason = _incomplete_json_reason(tail)
                if failure != "truncated":
                    failure = reason
                break  # never scan nested objects inside a malformed top-level one
            if isinstance(obj, dict) and obj:
                saw_nonempty = True
                if any(k in obj for k in AI_RESULT_FIELDS):
                    return obj, "ok"
                return None, "missing_expected_fields"
            pos = max(end, idx + 1)
    if failure:
        return None, failure
    return None, "not_json_object"


def parse_and_normalize_ai_result(text: str) -> tuple[dict[str, Any] | None, str]:
    obj, reason = _scan_result_object(text)
    if not isinstance(obj, dict) or not obj:
        return None, reason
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


def _log_parse_failure(attempt: int, raw: Any, reason: str, finish_reason: str = "") -> None:
    # Never log prompt/response text: only length and machine-readable reason.
    extra = f" finish_reason={finish_reason}" if finish_reason else ""
    LOGGER.warning("people-ai JSON parse failed: attempt=%d response_len=%d reason=%s%s",
                   attempt, len(str(raw or "")), reason, extra)


def _has_structured_result(obj: Any) -> bool:
    return parse_and_normalize_ai_result(json.dumps(obj, ensure_ascii=False))[0] is not None


def _humanize_ai_error(exc: BaseException) -> str:
    msg = str(exc or "")
    low = msg.lower()
    if "截断" in msg or "太长" in msg or "finish_reason=length" in low:
        return "AI 这次写得太长了被截断了，已自动重试仍未完成，请稍后再试"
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
            for raw_txt in (m.get("text"), m.get("redacted_text")):
                txt = _norm_ws(raw_txt)
                if not qn or not txt:
                    continue
                if qn in txt or txt in qn:
                    score = 1.0
                else:
                    score = difflib.SequenceMatcher(None, qn, txt).ratio()
                if score > best_score:
                    best = m; best_score = score
                if best_score >= 1.0:
                    break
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


def _build_story_prompt(conn: sqlite3.Connection, row: dict[str, Any], assets_db: str | Path,
                        pid: str, *, profile: Mapping[str, Any] | None,
                        redact_sensitive: bool = True, max_chars: int | None = None,
                        remote_limit: int | None = None,
                        egress_redact: bool = True) -> dict[str, Any]:
    """Build the exact prompt that would be sent to the configured model.

    Local-only: reads key excerpts, applies redaction and returns preview text.
    No network request is made here.
    """
    prof_info = profile_privacy(profile)
    limit = resolve_excerpt_limit(prof_info["is_local"], max_chars=max_chars, remote_limit=remote_limit)
    chat_id = str(row.get("chat_id") or "")
    raw_lines, text_total, history_meta = sample_chat_history(assets_db, chat_id, limit)
    egress_needed = should_redact_target(prof_info.get("base_url"), enabled=bool(egress_redact))
    apply_redaction = bool(redact_sensitive) or egress_needed
    prompt_lines: list[dict[str, Any]] = []
    for m in raw_lines:
        raw_text = m.get("text") or ""
        red_text = redact_sensitive_text(raw_text) if apply_redaction else str(raw_text)
        if len(red_text) > 200:
            red_text = red_text[:200] + "…"
        date = time.strftime("%Y-%m-%d", time.localtime(int(m["ts"])))
        line = f"{date} {'我' if m.get('me') else 'TA'}: {red_text}"
        item = dict(m)
        item["redacted_text"] = red_text
        item["line"] = line
        prompt_lines.append(item)
    if not prompt_lines:
        return {
            "lines": [], "text_total": text_total, "history_meta": history_meta,
            "profile": prof_info, "system_prompt": SYSTEM_PROMPT, "user_prompt": "",
            "sample_chars": 0, "prompt_chars": 0, "max_excerpt_chars": limit,
            "redaction_enabled": bool(apply_redaction),
        }
    stats_raw = row.get("stats") if isinstance(row.get("stats"), Mapping) else {}
    stats_min: dict[str, Any] = {}
    for k in ("total", "me", "other", "active_days"):
        if k in stats_raw:
            stats_min[k] = stats_raw.get(k)
    meta = {
        "name": row.get("display_name") or row.get("name") or "",
        "relation_type": row.get("relation_type") or "",
        "relation_label": row.get("relation_label") or "",
        "confidence": row.get("confidence") or "",
        "summary": row.get("summary") or "",
        "stats": stats_min,
        "private_text_messages": text_total,
        "history_start": history_meta.get("history_start") or "",
        "history_end": history_meta.get("history_end") or "",
        "history_years": history_meta.get("years") or [],
        "history_year_counts": history_meta.get("year_counts") or {},
        "high_frequency_topics": history_meta.get("high_frequency_topics") or [],
        "sampling_rule": "开场 + 高密度节点 + 最近高密度（关键摘录，不是全文）",
        "chat_excerpt_lines": len(prompt_lines),
        "redaction_enabled": bool(apply_redaction),
    }
    meta_json = json.dumps(meta, ensure_ascii=False)
    if apply_redaction:
        meta_json = redact_sensitive_text(meta_json)

    opening = [x for x in prompt_lines if x.get("section") == "opening"]
    dense_groups: list[tuple[str, list[dict[str, Any]]]] = []
    dense_index: dict[str, int] = {}
    for x in prompt_lines:
        if x.get("section") != "dense":
            continue
        label = str(x.get("node_label") or "高密度片段")
        if label not in dense_index:
            dense_index[label] = len(dense_groups)
            dense_groups.append((label, []))
        dense_groups[dense_index[label]][1].append(x)
    recent_high = [x for x in prompt_lines if x.get("section") == "recent"
                   and str(x.get("node_label") or "") == "最近高密度"]
    recent_last = [x for x in prompt_lines if x.get("section") == "recent"
                   and str(x.get("node_label") or "") != "最近高密度"]
    # Fallbacks for legacy/custom callers without section tags.
    if not opening and not dense_groups and not recent_high and not recent_last:
        opening = prompt_lines[:4]
        recent_last = prompt_lines[-10:] if len(prompt_lines) > 10 else prompt_lines

    parts: list[str] = [
        "以下是从你们全部聊天历史中按规则挑出的关键摘录（不是全文）：开场（怎么认识）、高密度节点（聊得最密的日子）与最近片段（近况）。",
        "【人物元数据（最小必要）】\n" + meta_json,
    ]
    if opening:
        parts.append("【开场 / 最早关键摘录（怎么认识）】\n" + "\n".join(x["line"] for x in opening))
    for idx, (label, items) in enumerate(dense_groups, 1):
        parts.append(f"【高密度节点 {idx} · {label}（那阵子聊得最密）】\n" + "\n".join(x["line"] for x in items))
    if recent_high:
        parts.append("【最近高密度片段（近况）】\n" + "\n".join(x["line"] for x in recent_high))
    if recent_last:
        parts.append("【最后几条（近况）】\n" + "\n".join(x["line"] for x in recent_last))
    parts.append("请只基于以上关键摘录输出 JSON：开始/怎么认识 + 高密度节点对应的年份或阶段章节 + 近况；未覆盖的年份可写「联系不多/没有摘录」，不得编造，也不要声称看过全文。")
    user_prompt = "\n\n".join(parts)
    sample_chars = sum(len(x["line"]) for x in prompt_lines) + max(0, len(prompt_lines) - 1)
    prompt_chars = len(SYSTEM_PROMPT) + len(user_prompt)
    return {
        "lines": prompt_lines, "text_total": text_total, "history_meta": history_meta,
        "profile": prof_info, "system_prompt": SYSTEM_PROMPT, "user_prompt": user_prompt,
        "sample_chars": sample_chars, "prompt_chars": prompt_chars,
        "max_excerpt_chars": limit, "redaction_enabled": bool(apply_redaction),
    }


def preview_story(*, people_db: str | Path, assets_db: str | Path, home: str | Path,
                  pid: str | None = None, scope: str | None = None, limit: int | None = None,
                  profile_id: int | None = None, redact_sensitive: bool = True,
                  max_chars: int | None = None, remote_limit: int | None = None,
                  egress_redact: bool = True) -> dict[str, Any]:
    """Return local, network-free preview metadata + exact prompt text for confirmation."""
    prof = _get_profile(home, profile_id)
    if not prof:
        return {"ok": False, "message": "还没有可用的 AI 模型配置，请到“消息推送 → AI 模型”里添加。"}
    target = str(pid or "").strip()
    conn = connect_people(people_db)
    try:
        if not target and scope:
            ids = select_targets(people_db, scope, limit)
            target = ids[0] if ids else ""
        if not target:
            return {"ok": False, "message": "没有可预览的人物"}
        row = _load_person_row(conn, target)
        if not row:
            return {"ok": False, "message": "人物不存在"}
        built = _build_story_prompt(
            conn, row, assets_db, target, profile=prof,
            redact_sensitive=redact_sensitive, max_chars=max_chars, remote_limit=remote_limit,
            egress_redact=egress_redact,
        )
        if not built["lines"]:
            return {"ok": False, "message": "这位人物没有可用于生成的文字聊天记录"}
        info = built["profile"]
        return {
            "ok": True,
            "person_id": target,
            "title": row.get("display_name") or row.get("name") or target,
            "profile": info,
            "profile_name": info["name"],
            "model": info["model"],
            "host": info["host"],
            "is_local": info["is_local"],
            "mode": info["mode"],
            "mode_label": info["mode_label"],
            "profile_display": info["display"],
            "notice": info["notice"],
            "sample_chars": built["sample_chars"],
            "prompt_chars": built["prompt_chars"],
            "max_excerpt_chars": built["max_excerpt_chars"],
            "redaction_enabled": built["redaction_enabled"],
            "sampled_messages": len(built["lines"]),
            "total_text_messages": built["history_meta"].get("total_text_messages", built["text_total"]),
            "history_years": built["history_meta"].get("years") or [],
            "system_summary": SYSTEM_PROMPT_SUMMARY,
            "prompt": built["user_prompt"],
        }
    finally:
        conn.close()


def generate_one(*, people_db: str | Path, assets_db: str | Path, home: str | Path,
                 pid: str, profile_id: int | None = None, force: bool = False,
                 profile: dict[str, Any] | None = None,
                 redact_sensitive: bool = True, max_chars: int | None = None,
                 remote_limit: int | None = None, egress_redact: bool = True) -> dict[str, Any]:
    conn = connect_people(people_db)
    try:
        row = _load_person_row(conn, pid)
        if not row:
            raise ValueError("人物不存在")
        prof = profile or _get_profile(home, profile_id)
        if not prof:
            raise RuntimeError("还没有可用的 AI 模型配置，请到“消息推送 → AI 模型”里添加。")
        model_name = str(prof.get("model") or "")
        built = _build_story_prompt(
            conn, row, assets_db, pid, profile=prof,
            redact_sensitive=redact_sensitive, max_chars=max_chars, remote_limit=remote_limit,
            egress_redact=egress_redact,
        )
        lines = built["lines"]
        text_total = built["text_total"]
        history_meta = built["history_meta"]
        fp = _fingerprint(row, text_total, model_name,
                          extra=f"redact={bool(redact_sensitive)};egress={bool(egress_redact)};limit={built['max_excerpt_chars']}")
        old = conn.execute("SELECT * FROM person_ai WHERE person_id=?", (pid,)).fetchone()
        if old and not force and old["status"] == "ok" and old["fingerprint"] == fp and old["result_json"]:
            try:
                payload = _build_ai_payload(conn, pid, old)
                return {"ok": True, "cached": True, "person_id": pid, "ai": payload["result"],
                        "model": old["model"], "updated_at": old["updated_at"],
                        "person_ai": payload,
                        "redaction_enabled": built["redaction_enabled"],
                        "sample_chars": built["sample_chars"], "prompt_chars": built["prompt_chars"],
                        "max_excerpt_chars": built["max_excerpt_chars"]}
            except Exception:
                pass
        if not lines:
            raise RuntimeError("该人物没有可用的文本聊天记录")
        user_prompt = built["user_prompt"]
        system_prompt = built["system_prompt"]
        router_prof = dict(prof) if isinstance(prof, dict) else {"base_url": prof.get("base_url"), "model": prof.get("model"), "routes": prof.get("routes")}
        router_prof["egress_redact"] = bool(egress_redact)
        router = LLMRouter(router_prof)
        result = None
        last_reason = ""
        last_finish = ""
        max_tokens = STORY_MAX_TOKENS
        seen_truncation = False
        for attempt in range(1, STORY_MAX_ATTEMPTS + 1):
            if attempt == 1:
                call_system = system_prompt
                call_user = user_prompt
                temperature = 0.2
            else:
                call_system = system_prompt + RETRY_CONSTRAINT
                call_user = user_prompt + RETRY_CONSTRAINT
                temperature = 0.0
                if seen_truncation or last_finish == "length":
                    max_tokens = STORY_MAX_TOKENS_RETRY
                else:
                    max_tokens = STORY_MAX_TOKENS
            raw = router.complete(call_system, call_user, max_tokens=max_tokens, temperature=temperature)
            last_finish = str(getattr(router, "last_finish_reason", "") or "")
            result, last_reason = parse_and_normalize_ai_result(raw)
            if last_finish == "length":
                seen_truncation = True
                if result is None:
                    last_reason = "truncated"
                elif attempt < STORY_MAX_ATTEMPTS:
                    # A length-limited response may have lost trailing fields; retry once
                    # with a larger budget before accepting it.
                    result = None
                    last_reason = "truncated"
            if last_reason == "truncated":
                seen_truncation = True
            if result is None:
                _log_parse_failure(attempt, raw, last_reason, last_finish)
            else:
                break
        if result is None:
            if last_reason == "truncated" or last_finish == "length":
                raise RuntimeError("AI 这次写得太长了被截断了，已重试 2 次仍未完成；本次没有保存任何结果，请稍后再试。")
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
                "redaction_enabled": built["redaction_enabled"],
                "sample_chars": built["sample_chars"], "prompt_chars": built["prompt_chars"],
                "max_excerpt_chars": built["max_excerpt_chars"],
                "profile": built["profile"],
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
                profile_id: int | None = None, ids: Iterable[str] | None = None,
                redact_sensitive: bool = True, max_chars: int | None = None,
                remote_limit: int | None = None, egress_redact: bool = True) -> dict[str, Any]:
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
                        gen_kwargs: dict[str, Any] = {}
                        # Preserve the legacy keyword surface for callers that only pass defaults.
                        if (redact_sensitive is not True or max_chars is not None or remote_limit is not None
                                or egress_redact is not True):
                            gen_kwargs = {"redact_sensitive": redact_sensitive,
                                          "max_chars": max_chars, "remote_limit": remote_limit,
                                          "egress_redact": egress_redact}
                        generate_one(people_db=people_db, assets_db=assets_db, home=home,
                                     pid=pid, profile_id=int(prof.get("id") or 0), force=force, profile=prof,
                                     **gen_kwargs)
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
        info = profile_privacy(prof)
        return {"ok": True, "job": get_job(people_db), "total": len(targets),
                "profile": {"id": prof.get("id"), "name": prof.get("name"), "model": prof.get("model"),
                            "host": info["host"], "is_local": info["is_local"],
                            "mode_label": info["mode_label"], "display": info["display"]}}
