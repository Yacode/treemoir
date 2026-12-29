"""Conversation-window chunking: many messages -> one embeddable passage.

Why windows instead of one vector per message (captain m00403):
* 2.05M messages at ~1.7 vectors each is far too much text for a laptop CPU; a
  chat window of 5-10 minutes carries far more signal per vector (a question and
  its answer live in the same chunk).
* Retrieval quality improves: the passage is coherent, so bge's similarity means
  something; single messages like "好的" or "收到" retrieve nothing useful.
* Every window keeps its member messages, so a hit can quote the original rows.

Rules:
* split when the gap between consecutive messages is > WINDOW_GAP seconds,
  when the window would exceed WINDOW_MAX_CHARS, or after WINDOW_MAX_MSGS
* pure placeholders (image/voice/sticker/...), system traffic and recalled
  messages are skipped and never become members, but they do not split a window
  (a photo between two sentences should not cut the conversation)
* a single message longer than WINDOW_MAX_CHARS is split on its own into
  400-char pieces with overlap, each piece referencing the same message
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Iterator

WINDOW_GAP = 300          # seconds: 5 minutes of silence starts a new window
WINDOW_MAX_CHARS = 400    # soft cap on the passage body
WINDOW_MAX_MSGS = 10      # hard cap on messages per window
LONG_PIECE = 380          # split size for a single oversized message
LONG_OVERLAP = 60

_PLACEHOLDERS = {
    "[图片]", "[语音]", "[视频]", "[表情]", "[动画表情]", "[文件]", "[位置]", "[链接]",
    "[小程序]", "[红包]", "[微信红包]", "微信红包", "[转账]", "[聊天记录]", "[音乐]",
    "[视频号]", "[公众号]", "[接龙]", "[卡券]", "[发票]", "[直播]", "[群公告]", "[拍一拍]",
    "[收到]", "[合十]", "[强]", "[抱拳]", "[握手]", "[微笑]",
}
_NOISE_PREFIXES = ("当前版本不支持展示", "该消息类型", "你撤回了一条消息", "对方撤回了一条消息",
                   "你已添加了", "以上是打招呼的内容")
_SENT_RE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;\n]?", re.S)


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def is_noise(content: str | None, base_type: int | None, appmsg_type: int | None) -> bool:
    """True when a message carries no retrievable semantics."""
    if base_type in (10000, 10002):
        return True
    body = _clean(content)
    if not body:
        return True
    if body in _PLACEHOLDERS:
        return True
    if re.fullmatch(r"[\[\]（）()\s\W]+", body):
        return True
    for pre in _NOISE_PREFIXES:
        if body.startswith(pre):
            return True
    if len(body) <= 6 and re.fullmatch(r"(好的|收到|嗯+|哦+|哈+|在吗|谢谢|ok|OK|👌)+", body):
        return True
    return False


def _fmt_time(ts: int | None) -> str:
    import datetime
    if not ts:
        return ""
    return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")


def _who(row: dict[str, Any]) -> str:
    if row.get("is_sender"):
        return "我"
    return _clean(row.get("sender_name")) or _clean(row.get("sender_username")) or "?"


def piece_text(text: str) -> list[str]:
    """Split one oversized message into overlapping pieces on sentence boundaries."""
    text = _clean(text)
    if len(text) <= LONG_PIECE:
        return [text] if text else []
    out: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + LONG_PIECE)
        if end < len(text):
            cut = max(text.rfind(ch, start, end) for ch in "。！？!?；;\n")
            if cut > start + LONG_PIECE // 2:
                end = cut + 1
        out.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - LONG_OVERLAP, start + 1)
    return [p for p in out if p]


def window_owner_id(chat_id: str, db_shard: int, first_time: int | None,
                    first_local_id: int, seq: int = 0) -> str:
    """Stable id: chat + shard + first message time/local_id (+ piece index).

    db_shard belongs in the identity because local_id restarts in every
    message_<N>.db shard, matching the (chat_id, db_shard, local_id) rule.
    """
    return "%s:%s:%s:%s:%s" % (chat_id, int(db_shard or 0), int(first_time or 0),
                               int(first_local_id), int(seq))


def build_window_text(chat_name: str | None, msgs: list[dict[str, Any]]) -> str:
    """Header carries retrieval context; one line per message keeps attribution."""
    first = msgs[0].get("create_time") or 0
    last = msgs[-1].get("create_time") or first
    head = "会话：%s；时间：%s" % (_clean(chat_name) or msgs[0].get("chat_id") or "?", _fmt_time(first))
    if last and last != first:
        head += " ~ " + _fmt_time(last).split(" ")[-1]
    lines = [head]
    for m in msgs:
        body = _clean(m.get("content"))
        if not body:
            continue
        if m.get("appmsg_type") == 5:            # link card: title + description only
            title = _clean(m.get("link_title"))
            des = _clean(m.get("link_des"))
            if title or des:
                body = "链接《%s》%s" % (title or "无标题", ("：" + des) if des else "")
        lines.append("%s %s：%s" % (_fmt_time(m.get("create_time")).split(" ")[-1], _who(m), body))
    return "\n".join(lines)


def iter_windows(rows: Iterable[dict[str, Any]], chat_names: dict[str, str],
                 stats: dict[str, int] | None = None) -> Iterator[dict[str, Any]]:
    """Group rows (ordered by chat_id, create_time, local_id) into passages."""
    cur: list[dict[str, Any]] = []
    cur_chat: str | None = None
    cur_len = 0
    cur_last: int = 0

    def flush() -> Iterator[dict[str, Any]]:
        nonlocal cur, cur_len, cur_last
        if not cur:
            return
        body_text = build_window_text(chat_names.get(cur_chat or "", cur_chat), cur)
        yield {
            "chat_id": cur_chat,
            "owner_id": window_owner_id(cur_chat or "", cur[0]["db_shard"],
                                        cur[0].get("create_time"), cur[0]["local_id"]),
            "start_time": cur[0].get("create_time"),
            "end_time": cur[-1].get("create_time"),
            "text": body_text,
            "members": [{"chat_id": m["chat_id"], "db_shard": m["db_shard"],
                         "local_id": m["local_id"], "seq": i,
                         "create_time": m.get("create_time")} for i, m in enumerate(cur)],
        }
        cur, cur_len, cur_last = [], 0, 0

    for row in rows:
        if stats is not None:
            stats["scanned"] = stats.get("scanned", 0) + 1
        if is_noise(row.get("content"), row.get("base_type"), row.get("appmsg_type")):
            if stats is not None:
                stats["noise"] = stats.get("noise", 0) + 1
            continue
        chat_id = row["chat_id"]
        ts = int(row.get("create_time") or 0)
        body_len = len(_clean(row.get("content")))
        same_chat = chat_id == cur_chat
        too_far = cur and ts - cur_last > WINDOW_GAP
        too_big = cur and (cur_len + body_len > WINDOW_MAX_CHARS or len(cur) >= WINDOW_MAX_MSGS)
        if cur and (not same_chat or too_far or too_big):
            yield from flush()
        long_msg = body_len > WINDOW_MAX_CHARS and not cur
        if long_msg:
            pieces = piece_text(row.get("content") or "")
            for seq, piece in enumerate(pieces):
                single = dict(row)
                single["content"] = piece
                text = build_window_text(chat_names.get(chat_id, chat_id), [single])
                yield {
                    "chat_id": chat_id,
                    "owner_id": window_owner_id(chat_id, row["db_shard"], ts, row["local_id"], seq),
                    "start_time": ts, "end_time": ts, "text": text,
                    "members": [{"chat_id": chat_id, "db_shard": row["db_shard"],
                                 "local_id": row["local_id"], "seq": seq,
                                 "create_time": ts}],
                }
            cur_chat, cur_last = chat_id, ts
            continue
        if not cur:
            cur_chat = chat_id
        cur.append(row)
        cur_len += body_len
        cur_last = max(cur_last, ts)
    yield from flush()
