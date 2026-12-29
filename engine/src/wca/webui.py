"""Local Web UI: a single-page search front-end for the chat archive.

Design constraints (see docs/UI.md):
  * binds 127.0.0.1 only and refuses anything else, so data never leaves the box
  * stdlib http.server -- no FastAPI/Flask dependency, no network at runtime
  * local JSON API only; V6 native app ships no HTML/CSS/JS Web UI
  * two interchangeable backends:
      FixtureBackend  scripts/fixtures/search_sample.json  (demo with no index at all)
      DbBackend       assets.db via wca.search.query()      (real data)
    The page only speaks HTTP, so switching backends changes no UI code.

API contract: docs/API.md (v1).
"""
from __future__ import annotations

import gzip
import hashlib
import hmac
import html
import json
import os
import logging
import mimetypes
import re
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import __version__

API_VERSION = "1"
MAX_LIMIT = 100
MAX_CONTENT = 2000
# Warmup runs in a daemon thread at startup (model + faiss + one FTS query) so the
# first user search is not the one paying for it. These bounds keep a stuck load
# from leaving the UI in "warming" forever.
WARMUP_TIMEOUT = 90.0
TYPES_TIMEOUT = 3.0          # first aggregation on 2M rows; the captain added an index (0.16s)
TYPES_TTL = 600.0
TYPES_RETRY = 20.0
COVERAGE_TTL = 15.0          # metadata snapshot; search responses are fresher and override it
ATTACH_STATS_TTL = 120.0     # gallery counts are stable; the page itself is not cached
APP_DIR = Path(__file__).resolve().parent
REPO_ROOT = APP_DIR.parents[2]
DEFAULT_SAMPLE = REPO_ROOT / "scripts" / "fixtures" / "search_sample.json"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", ""}

AUTH_TOKEN = (os.environ.get("WCA_AUTH_TOKEN") or "").strip()
AUTH_COOKIE = "wca_session"
GZIP_MIN_BYTES = 512
# path -> (mtime_ns, size, raw, gzip_body, etag)
_STATIC_CACHE: dict[str, tuple[int, int, bytes, bytes | None, str]] = {}
_STATIC_CACHE_LOCK = threading.Lock()
_COMPRESSIBLE_TYPES = ("text/", "application/javascript", "application/json", "image/svg+xml")


def _auth_cookie_value() -> str:
    return hmac.new(AUTH_TOKEN.encode("utf-8"), b"wca-auth-cookie-v1", hashlib.sha256).hexdigest()


def _auth_login_page() -> bytes:
    """Branded 401 guidance page (Nianlun v1: warm paper, one clear next step)."""
    logo = ('<svg viewBox="0 0 100 100" width="44" height="44" aria-hidden="true">'
            '<circle cx="50" cy="50" r="10.5" fill="#C0563A"/>'
            '<circle cx="50" cy="50" r="29" fill="none" stroke="#E4A853" stroke-width="8.2"/>'
            '<path d="M67.69 89.74A43.5 43.5 0 1 1 89.1 69.07" fill="none" stroke="#C0563A" '
            'stroke-width="7.6" stroke-linecap="round"/></svg>')
    body = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark">
<title>Treemoir</title>
<style>
:root{--bg:#F6EFE2;--surface:#FFFBF4;--border:#E8DCCB;--ink:#33241E;--ink2:#6E5B52;--ink3:#7A675C;--accent:#A8492F;--accent-ink:#9C4A30;--focus:0 0 0 3px rgba(192,86,58,.35)}
@media (prefers-color-scheme:dark){:root{--bg:#1F1714;--surface:#2A201C;--border:#3F3028;--ink:#F4EADF;--ink2:#C9B7AA;--ink3:#A08A7D;--accent:#E0785A;--accent-ink:#F0A48E}}
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;background:var(--bg);color:var(--ink);
font:14px/1.7 -apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Hiragino Sans GB",sans-serif}
.card{width:min(500px,100%);padding:30px 30px 26px;background:var(--surface);border:1px solid var(--border);border-radius:18px;box-shadow:0 8px 24px rgba(51,36,30,.10)}
.brand{display:flex;align-items:center;gap:12px;margin-bottom:18px}.brand strong{display:block;font-size:16px;font-weight:600;letter-spacing:.02em}
.brand small{display:block;color:var(--ink3);font-size:11.5px;margin-top:2px}
h1{font-size:22px;line-height:1.35;font-weight:600;margin:0 0 10px;letter-spacing:-.01em}
p{margin:8px 0;color:var(--ink2)}strong{color:var(--ink);font-weight:600}
.steps{display:flex;flex-direction:column;gap:6px;margin:14px 0 4px;padding:12px 14px;border:1px solid var(--border);border-radius:12px;background:var(--bg);color:var(--ink)}
.steps b{display:inline-grid;place-items:center;width:22px;height:22px;margin-right:8px;border-radius:50%;background:var(--surface);border:1px solid var(--border);font-size:11px}
.steps span{display:flex;align-items:center}
.privacy{margin-top:16px;padding-top:14px;border-top:1px solid var(--border);font-size:12px;color:var(--ink3)}
details{margin-top:12px;font-size:12px;color:var(--ink3)}details summary{cursor:pointer}
.btn{display:inline-flex;align-items:center;justify-content:center;height:36px;margin-top:16px;padding:0 16px;border:0;border-radius:10px;
background:var(--accent);color:#FFFBF4;font:600 13px/1 inherit;cursor:pointer}.btn:hover{filter:brightness(.96)}.btn:focus-visible{outline:0;box-shadow:var(--focus)}
@media (prefers-color-scheme:dark){.btn{color:#1F1714}}
</style></head><body><main class="card">
<div class="brand">LOGO<div><strong>Treemoir</strong><small>本地微信记忆库</small></div></div>
<h1>请使用 Treemoir 原生应用</h1>
<p>Treemoir 只提供本机原生应用接口；聊天数据只保存在这台 Mac 上。</p>
<div class="steps"><span><b>1</b>确认 Treemoir 正在运行</span><span><b>2</b>从应用窗口或菜单栏年轮图标进入</span></div>
<button class="btn" type="button" onclick="location.reload()">我已打开，重试</button>
<p>如果你是通过书签或历史记录打开的，看到这一页很正常。关掉这页，从菜单栏重新进入就好。</p>
<p class="privacy">搜索只在本机完成 · 你的聊天记录不会上传</p>
<details><summary>技术详情</summary>错误代码 401 · 需要从菜单栏获取本次访问入口</details>
</main></body></html>""".replace("LOGO", logo)
    return body.encode("utf-8")

TYPE_LABELS = {1: "文本", 3: "图片", 34: "语音", 43: "视频", 47: "表情",
               48: "位置", 49: "文件/链接", 50: "通话", 10000: "系统", 10002: "系统"}
MAPPING_LABELS = {"exact": "这个会话的附件", "approx": "可能属于这个会话",
                  "dir": "这个会话的附件", "unknown": "不确定属于哪条消息"}
DECRYPT_LABELS = {"n/a": "无需解密", "plain": "明文", "xor": "XOR 混淆",
                  "v1": "V1 加密（不支持）", "v2_locked": "V2 加密（本机可解密）",
                  "truncated": "文件被截断"}
TYPE_KEYS = [
    ("text", "文本"), ("image", "图片"), ("voice", "语音"), ("video", "视频"),
    ("file", "文件"), ("link", "链接"), ("sticker", "表情"), ("system", "系统"),
    ("other", "其他"),
]
MIME_BY_EXT = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif",
    "webp": "image/webp", "bmp": "image/bmp", "heic": "image/heic",
    "mp4": "video/mp4", "mov": "video/quicktime", "m4v": "video/mp4", "avi": "video/x-msvideo",
    "mp3": "audio/mpeg", "amr": "audio/amr", "silk": "audio/silk", "wav": "audio/wav", "m4a": "audio/mp4",
    "pdf": "application/pdf", "txt": "text/plain", "md": "text/markdown", "csv": "text/csv",
    "json": "application/json", "xml": "application/xml", "html": "text/html",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xls": "application/vnd.ms-excel",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ppt": "application/vnd.ms-powerpoint",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "zip": "application/zip", "rar": "application/vnd.rar", "7z": "application/x-7z-compressed",
}


# --------------------------------------------------------------------------- helpers
def thumb_mime(path: str | Path) -> str:
    """Thumbnails are webp today; never label them image/jpeg (nosniff would break them)."""
    ext = Path(str(path)).suffix.lower().lstrip(".")
    return MIME_BY_EXT.get(ext, "application/octet-stream")


def resolve_within(root: str | Path, rel: str | Path) -> Path | None:
    """Resolve a stored path (often relative to the data dir) and refuse ../ escapes."""
    p = Path(str(rel)).expanduser()
    if not p.is_absolute():
        p = Path(root) / p
    try:
        p = p.resolve()
        base = Path(root).resolve()
    except OSError:
        return None
    if p != base and base not in p.parents:
        return None
    return p if p.is_file() else None


def type_key(base_type: Any, appmsg_type: Any = None) -> str:
    b = int(base_type or 0)
    if b == 1:
        return "text"
    if b == 3:
        return "image"
    if b == 34:
        return "voice"
    if b == 43:
        return "video"
    if b == 47:
        return "sticker"
    if b == 49:
        a = int(appmsg_type or 0)
        return "file" if a == 6 else ("link" if a == 5 else "other")
    if b in (10000, 10002):
        return "system"
    return "other"


def type_label(base_type: Any, appmsg_type: Any = None) -> str:
    b = int(base_type or 0)
    if b == 49:
        return {5: "链接", 6: "文件"}.get(int(appmsg_type or 0), "文件/链接")
    return TYPE_LABELS.get(b, "其他")


def mime_for(ext: Any, kind: Any = None, decrypt_state: Any = None) -> str:
    e = (ext or "").lower().lstrip(".")
    if e in MIME_BY_EXT:
        return MIME_BY_EXT[e]
    st = (decrypt_state or "").lower()
    if st == "plain":
        k = (kind or "").lower()
        if k in ("image", "thumb"):
            return "image/jpeg"          # plain .dat bodies are JPEG
        if k == "video":
            return "video/mp4"
        if k == "voice":
            return "audio/amr"
    k = (kind or "").lower()
    if k == "image":
        return "image/jpeg"
    if k == "video":
        return "video/mp4"
    return mimetypes.guess_type("x." + e)[0] if e else "application/octet-stream"


def mapping_label(mapping: Any) -> str:
    return MAPPING_LABELS.get(str(mapping or "").lower(), "不确定属于哪条消息")


def decrypt_label(state: Any) -> str:
    return DECRYPT_LABELS.get(str(state or "n/a").lower(), "未知")


def attachment_json(row: Mapping[str, Any] | Any) -> dict:
    if not isinstance(row, Mapping):
        row = dict(row)  # sqlite3.Row and friends
    aid = int(row.get("attachment_id") or 0)
    kind = str(row.get("kind") or "other")
    mapping = str(row.get("mapping") or "unknown")
    state = str(row.get("decrypt_state") or "n/a")
    file_name = row.get("file_name")
    decoded_path = str(row.get("decoded_path") or "")
    decoded = bool(decoded_path)
    if state == "v2_locked" and decoded:
        label = "V2 已解密（本机缓存）"
        mime = MIME_BY_EXT.get(decoded_path.rsplit(".", 1)[-1].lower() if "." in decoded_path else "",
                               "image/jpeg")
    else:
        label = decrypt_label(state)
        mime = mime_for(row.get("ext"), kind, state)
    thumb_ready = True if (decoded and kind in ("image", "thumb")) else bool(row.get("thumb_path"))
    return {
        "attachment_id": aid,
        "kind": kind,
        "file_name": file_name,
        "ext": row.get("ext"),
        "mime": mime,
        "size": row.get("size"),
        "msg_time": row.get("msg_time"),
        "mapping": mapping,
        "mapping_label": mapping_label(mapping),
        "mapping_note": row.get("mapping_note"),
        "decrypt_state": state,
        "decrypt_label": label,
        "decoded": decoded,
        "preview_ready": bool(state in ("plain", "xor", "v1") or decoded),
        "text_status": row.get("text_status") or "n/a",
        "text_chars": int(row.get("text_chars") or 0),
        "text_available": bool(row.get("text_chars")) and str(row.get("text_status") or "") == "done",
        "dup_of": row.get("dup_of"),
        "preview_url": "/api/attachment?id=%d" % aid,
        "download_url": "/api/attachment?id=%d&as=download" % aid,
        # t3 may add generated thumbnails later; until then the original is the thumb
        "thumb_url": ("/api/attachment?id=%d&as=thumb" % aid) if kind in ("image", "video", "thumb") else None,
        "thumb_ready": thumb_ready,
    }


ATTACH_KINDS = ("file", "image", "video", "voice", "thumb", "emoji", "other")
_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")


def month_of(ts: Any) -> str | None:
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m") if ts else None
    except (TypeError, ValueError, OSError):
        return None


def month_bounds(month: str) -> tuple[int, int] | None:
    m = _MONTH_RE.match(str(month or ""))
    if not m:
        return None
    year, mon = int(m.group(1)), int(m.group(2))
    if not 1 <= mon <= 12:
        return None
    start = datetime(year, mon, 1)
    end = datetime(year + (1 if mon == 12 else 0), 1 if mon == 12 else mon + 1, 1)
    return int(start.timestamp()), int(end.timestamp())


def attachment_item(att: Mapping[str, Any], chat_name: str | None = None) -> dict:
    if not isinstance(att, Mapping):                      # sqlite3.Row from the DB backend
        att = dict(att)
    d = attachment_json(att)
    if att.get("chat_id"):
        d["chat_id"] = att.get("chat_id")
    d["chat_name"] = chat_name or att.get("chat_name") or "归属未知"
    d["month"] = month_of(att.get("msg_time"))
    d["time"] = att.get("msg_time")
    if att.get("mapping_confidence") is not None:
        try:
            d["mapping_confidence"] = float(att.get("mapping_confidence"))
        except (TypeError, ValueError):
            pass
    return d


def attachment_counts(items: Sequence[Mapping[str, Any]]) -> dict:
    counts = {"all": len(items), "locked": 0}
    for k in ATTACH_KINDS:
        counts[k] = 0
    for it in items:
        kind = str(it.get("kind") or "other")
        counts[kind] = counts.get(kind, 0) + 1
        if str(it.get("decrypt_state") or "") == "v2_locked":
            counts["locked"] += 1
    return counts


def attachment_months(items: Sequence[Mapping[str, Any]]) -> list[dict]:
    """Image months for the session gallery (newest first)."""
    buckets: dict[str, dict] = {}
    for it in items:
        if str(it.get("kind") or "") != "image":
            continue
        month = month_of(it.get("msg_time"))
        if not month:
            continue
        b = buckets.setdefault(month, {"month": month, "count": 0, "locked": 0})
        b["count"] += 1
        if str(it.get("decrypt_state") or "") == "v2_locked":
            b["locked"] += 1
    return [buckets[m] for m in sorted(buckets, reverse=True)]


def search_filters(params: Mapping[str, str]) -> dict:
    """Optional search filters shared by both backends (see docs/API.md)."""
    raw_ext = str(params.get("ext") or params.get("exts") or "")
    exts = [e.lower().lstrip(".") for e in re.split(r"[,;\s]+", raw_ext) if e.strip()]
    return {
        "sender": str(params.get("sender") or "").strip() or None,
        "has_attachments": str(params.get("has_attachments") or params.get("has_att")
                               or "").lower() in ("1", "true", "yes", "on"),
        "group_only": str(params.get("group") or "").lower() in ("1", "true", "yes", "on"),
        "exts": exts,
        "min_size": _int_param(params, "min_size", 0, 0) or None,
        "max_size": _int_param(params, "max_size", 0, 0) or None,
    }


def _page_params(params: Mapping[str, str], default_limit: int = 60) -> tuple[int, int, str, str]:
    page = _int_param(params, "page", 1, 1) or 1
    limit = _int_param(params, "limit", default_limit, 1, 200) or default_limit
    kind = str(params.get("kind") or "all").strip().lower()
    if kind in ("document", "doc", "documents"):
        kind = "file"
    if kind not in ("all",) + ATTACH_KINDS:
        raise ValueError("kind 只能是 all / file / image / video / voice / thumb / emoji / other")
    return page, limit, kind, str(params.get("month") or "").strip()


_SENDER_PREFIX = re.compile(r"^[A-Za-z0-9_@.\-]{2,64}:\s*\n")

# Display-layer cleaning for WeChat <sysmsg> payloads.  Raw messages stay untouched in
# assets.db; only API output is summarised.  Never leak wxid / openim / chatroom ids.
_ID_PATTERNS = (
    re.compile(r"<username>.*?</username>", re.S | re.I),
)
_WXID_RE = re.compile(r"wxid_[A-Za-z0-9_\-]{2,}", re.I)
_OPENIM_RE = re.compile(r"\b\d{4,}@openim\b", re.I)
_CHATROOM_RE = re.compile(r"\b\d{4,}@chatroom\b", re.I)
_GH_RE = re.compile(r"\bgh_[A-Za-z0-9_\-]{2,}\b", re.I)


def _sanitize_sysmsg_text(text: str) -> str:
    s = str(text or "")
    for pat in _ID_PATTERNS:
        s = pat.sub("***", s)
    s = _WXID_RE.sub("wxid_***", s)
    s = _OPENIM_RE.sub("***@openim", s)
    s = _CHATROOM_RE.sub("***@chatroom", s)
    s = _GH_RE.sub("gh_***", s)
    return s


def _xml_text(fragment: str | None) -> str:
    if not fragment:
        return ""
    s = re.sub(r"<!\[CDATA\[(.*?)\]\]>", lambda m: m.group(1), str(fragment), flags=re.S)
    s = html.unescape(s)
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _sysmsg_link_values(raw: str) -> dict[str, str]:
    """Resolve $username$ / $names$ variables from <link_list> to nicknames only."""
    out: dict[str, str] = {}
    for lm in re.finditer(r"<link\b[^>]*\bname=[\"']([^\"']+)[\"'][^>]*>(.*?)(?=<link\b|</link_list>|$)", raw, re.S):
        name = lm.group(1).strip()
        body = lm.group(2)
        names = [_xml_text(x) for x in re.findall(r"<nickname>(.*?)</nickname>", body, re.S)]
        names = [n for n in names if n]
        if not names:
            # some templates put the plain value directly in the link text
            plain = _xml_text(body)
            if plain and not _WXID_RE.search(plain) and "@" not in plain:
                names = [plain[:40]]
        sep_m = re.search(r"<separator>(.*?)</separator>", body, re.S)
        sep = _xml_text(sep_m.group(1)) if sep_m else "、"
        sep = sep or "、"
        if names:
            if len(names) > 4:
                out[name] = _sanitize_sysmsg_text(sep.join(names[:3]) + " 等 %d 人" % len(names))
            else:
                out[name] = _sanitize_sysmsg_text(sep.join(names))
    return out


def _render_sysmsg_template(raw: str, template: str) -> str:
    values = _sysmsg_link_values(raw)
    def repl(m: re.Match) -> str:
        key = m.group(1)
        if key in values and values[key]:
            return values[key]
        # names-like variables fall back to "有人" rather than an id / empty quotes
        if key in ("username", "names", "identity", "patted", "patter", "revokemsg", "from", "to"):
            return "有人"
        return ""
    rendered = re.sub(r"\$([A-Za-z0-9_]+)\$", repl, template)
    rendered = _sanitize_sysmsg_text(rendered).strip()
    rendered = re.sub(r"\s+", " ", rendered)
    return rendered


def parse_sysmsg(raw: str) -> tuple[str, str]:
    """Return (readable_summary, sanitized_detail) for a raw <sysmsg> message.

    summary is empty when the payload cannot be parsed; detail is only populated
    for the fallback path and is always stripped of tags / ids.
    """
    text = str(raw or "").strip()
    if not text or ("<sysmsg" not in text and not text.startswith("<?xml")):
        return "", ""
    type_m = re.search(r"<sysmsg\b[^>]*\btype=[\"']?([A-Za-z0-9_]+)", text)
    root_type = type_m.group(1) if type_m else ""
    # 1) revokemsg has a direct <content>…</content>
    if root_type == "revokemsg" or "<revokemsg>" in text:
        cm = re.search(r"<content>(.*?)</content>", text, re.S)
        body = _xml_text(cm.group(1)) if cm else ""
        if body:
            return "系统提示：" + _sanitize_sysmsg_text(body)[:220], ""
    # 2) sysmsgtemplate / pat: <content_template> with <template> and <link_list>
    block = text
    cm = re.search(r"<content_template\b[^>]*>(.*?)(?:</content_template>|$)", text, re.S)
    if cm:
        block = cm.group(1)
    tm = re.search(r"<template>(.*?)</template>", block, re.S)
    pm = re.search(r"<plain>(.*?)</plain>", block, re.S)
    template = _xml_text(tm.group(1)) if tm else ""
    plain = _xml_text(pm.group(1)) if pm else ""
    rendered = ""
    if template:
        rendered = _render_sysmsg_template(text, template)
    if not rendered and plain:
        rendered = _sanitize_sysmsg_text(plain)
    # 3) some <pat> payloads only carry plain <template> outside content_template
    if not rendered:
        tm2 = re.search(r"<template>(.*?)</template>", text, re.S)
        if tm2:
            rendered = _render_sysmsg_template(text, _xml_text(tm2.group(1)))
    if rendered:
        rendered = rendered.strip(" ：:")
        if not rendered:
            pass
        else:
            if not rendered.startswith(("系统提示", "系统消息")):
                rendered = "系统提示：" + rendered
            return rendered[:260], ""
    # 4) fallback: never expose raw XML or ids; keep only a one-line sanitized technical hint
    detail_bits = ["类型：" + (root_type or "未知")]
    snippet = _xml_text(text[:500])
    if snippet:
        snippet = _sanitize_sysmsg_text(snippet)
        # drop anything that still looks like a raw id/tag
        snippet = re.sub(r"<[^>]*>", "", snippet)
        detail_bits.append("内容：" + snippet[:180])
    return "", " · ".join(detail_bits)


def display_text(content: Any, base_type: Any, appmsg_type: Any = None,
                 attachments: Sequence[Mapping[str, Any]] | None = None) -> str:
    """Readable card text: strips group sender prefixes, renders raw XML/system messages."""
    text = str(content or "").strip()
    m = _SENDER_PREFIX.match(text)
    if m:
        text = text[m.end():].strip()
    if "<sysmsg" in text or text.startswith("<?xml"):
        summary, _detail = parse_sysmsg(text)
        if summary:
            return summary
        return "系统消息"
    label = type_label(base_type, appmsg_type)
    if not text or text.startswith("<"):
        if int(base_type or 0) in (10000, 10002):
            return "系统消息"
        name = ""
        for a in attachments or []:
            fn = str(a.get("file_name") or "")
            # internal md5 names of pictures/videos are noise; only real documents help
            if fn and str(a.get("kind") or "") in ("file", "other"):
                name = fn
                break
        return ("[%s] %s" % (label, name)) if name else ("[%s]" % label)
    return text


def html_snippet(text: str, tokens: Sequence[str], width: int = 180) -> str:
    """Escaped window around the first hit, matching tokens wrapped in <mark>."""
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    low = text.lower()
    pos = -1
    for tok in tokens:
        if not tok:
            continue
        p = low.find(tok.lower())
        if p >= 0 and (pos < 0 or p < pos):
            pos = p
    if pos < 0:
        pos = 0
    start = max(0, pos - 48)
    end = min(len(text), start + width)
    chunk = text[start:end]
    escaped = html.escape(chunk, quote=False)
    for tok in sorted({t for t in tokens if t}, key=len, reverse=True):
        if not tok.strip():
            continue
        escaped = re.sub("(" + re.escape(html.escape(tok, quote=False)) + ")",
                         r"<mark>\1</mark>", escaped, flags=re.IGNORECASE)
    return ("…" if start > 0 else "") + escaped + ("…" if end < len(text) else "")


def snippet_for(display: str, tokens: Sequence[str]) -> str:
    if not display:
        return ""
    if display.startswith("[") and "]" in display:
        return html.escape(" ".join(display.split()), quote=False)
    return html_snippet(display, tokens)


def fts_tokens(text: str) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    try:
        from .search import fts_tokens as _tok
        return list(_tok(text))
    except Exception:                                       # pragma: no cover
        out: list[str] = []
        for t in re.split(r"[\s\W_]+", text):
            if t and t not in out:
                out.append(t)
        return out


def _int_param(params: Mapping[str, str], key: str, default: int | None = None,
               lo: int | None = None, hi: int | None = None) -> int | None:
    raw = str(params.get(key) or "").strip()
    if not raw:
        return default
    try:
        val = int(float(raw))
    except ValueError as exc:
        raise ValueError("参数 %s 必须是整数" % key) from exc
    if lo is not None and val < lo:
        val = lo
    if hi is not None and val > hi:
        val = hi
    return val


def _epoch_param(params: Mapping[str, str], key: str) -> int | None:
    raw = str(params.get(key) or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)
    try:
        return int(datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp())
    except ValueError as exc:
        raise ValueError("参数 %s 必须是 epoch 秒或 ISO 日期" % key) from exc


def parse_types(params: Mapping[str, str]) -> list[str]:
    raw = str(params.get("type") or "").strip()
    if not raw:
        return []
    out = []
    for part in re.split(r"[,，\s]+", raw):
        part = part.strip().lower()
        if part and part not in out:
            out.append(part)
    return out


def _clamp_content(text: str) -> str:
    text = text or ""
    return text if len(text) <= MAX_CONTENT else text[:MAX_CONTENT] + "…"


# --------------------------------------------------------------------------- fixture backend
class FixtureBackend:
    """Serves a hand-picked JSON sample; works with zero index and zero DB."""

    kind = "fixture"

    def __init__(self, sample: str | Path | None = None, vectors: bool = True):
        self.path = Path(sample or DEFAULT_SAMPLE).expanduser()
        if not self.path.is_file():
            raise FileNotFoundError("fixture sample not found: %s (run: python scripts/make_search_sample.py)" % self.path)
        self.data = json.loads(self.path.read_text(encoding="utf-8"))
        self.vectors = bool(vectors)
        self._messages: list[dict] = list(self.data.get("messages") or [])
        self._chats: list[dict] = list(self.data.get("chats") or [])
        self._atts: dict[int, dict] = {}
        for msg in self._messages:
            for att in msg.get("attachments") or []:
                self._atts[int(att["attachment_id"])] = att
        self._examples = list(self.data.get("demo_queries") or [])

    # -- meta -------------------------------------------------------------
    def coverage(self) -> dict:
        total = int((self.data.get("coverage") or {}).get("messages_total")
                    or len(self._messages))
        if not self.vectors:
            return {"messages_total": total, "covered_messages": 0,
                    "messages_embedded": 0, "coverage_pct": 0.0, "chunks": 0,
                    "window_members_distinct": 0, "message_chunks_distinct": 0,
                    "model": "fixture-simulated", "coverage_source": "fixture",
                    "vector_ready": False, "simulated": True, "as_of": int(time.time())}
        cov = dict(self.data.get("coverage") or {})
        cov.setdefault("messages_total", total)
        cov.setdefault("covered_messages", len(self._messages))
        cov.setdefault("messages_embedded", cov["covered_messages"])
        cov.setdefault("chunks", cov["covered_messages"])
        cov.setdefault("window_members_distinct", cov["covered_messages"])
        cov.setdefault("message_chunks_distinct", cov["covered_messages"])
        cov.setdefault("coverage_pct", 100.0)
        cov.setdefault("model", "fixture-simulated")
        cov.setdefault("coverage_source", "fixture")
        cov["vector_ready"] = True
        cov["simulated"] = True
        cov["as_of"] = int(time.time())
        return cov

    def meta(self) -> dict:
        counts: dict[str, int] = {}
        for msg in self._messages:
            key = type_key(msg.get("type"), msg.get("appmsg_type"))
            counts[key] = counts.get(key, 0) + 1
        chats = [{"chat_id": c.get("chat_id"), "chat_name": c.get("display_name") or c.get("chat_id"),
                  "kind": c.get("kind") or "other", "msg_count": int(c.get("msg_count") or 0),
                  "last_ts": c.get("last_ts"), "is_hidden": int(c.get("is_hidden") or 0)}
                 for c in self._chats]
        chats.sort(key=lambda c: c.get("last_ts") or 0, reverse=True)
        return {
            "api_version": API_VERSION,
            "backend": self.kind,
            "app_version": __version__,
            "generated_at": int(time.time()),
            "coverage": self.coverage(),
            "degraded": not self.vectors,
            "degraded_reason": None if self.vectors else "vectors_disabled",
            "chats": chats[:500],
            "types": [{"key": k, "label": lbl, "count": counts[k]}
                      for k, lbl in TYPE_KEYS if counts.get(k)],
            "types_ready": True,
            "types_status": "ready",
            "warming": False,
            "warmup_state": "idle",
            "warmup_ms": None,
            "modes": ["auto", "hybrid", "fts"],
            "limits": {"default_limit": 20, "max_limit": MAX_LIMIT},
            "search_config": {"keyword_weight": 0.5, "semantic_weight": 0.5, "rrf_k": 60},
            "examples": self._examples,
            "notes": [self.data.get("note") or "fixture 演示数据，共 %d 条消息" % len(self._messages),
                      "附件通过 /api/attachment 本地读取，不联网"],
        }

    def health(self) -> dict:
        return {"ok": True, "api_version": API_VERSION, "backend": self.kind,
                "assets_db": str(self.path), "messages": len(self._messages),
                "warming": False, "warmup_state": "idle", "warmup_ms": None,
                "warmup_error": None}

    # -- search -----------------------------------------------------------
    def search(self, params: Mapping[str, str]) -> dict:
        t0 = time.time()
        q = str(params.get("q") or "").strip()
        mode = str(params.get("mode") or "auto").lower()
        if mode not in ("auto", "hybrid", "fts", "semantic"):
            mode = "auto"
        chat = str(params.get("chat") or "").strip()
        since = _epoch_param(params, "from")
        until = _epoch_param(params, "to")
        types = parse_types(params)
        filters = search_filters(params)
        page = _int_param(params, "page", 1, 1) or 1
        limit = _int_param(params, "limit", 20, 1, MAX_LIMIT) or 20
        tokens = fts_tokens(q)
        vector_on = self.vectors and mode != "fts"

        rows = []
        for msg in self._messages:
            if chat and chat not in str(msg.get("chat_id") or "") and chat not in str(msg.get("chat_name") or ""):
                continue
            ts = int(msg.get("time") or 0)
            if since is not None and ts < since:
                continue
            if until is not None and ts > until:
                continue
            if types and type_key(msg.get("type"), msg.get("appmsg_type")) not in types:
                continue
            sender = str(msg.get("sender") or "")
            if filters["sender"] == "我":
                if not msg.get("is_sender"):
                    continue
            elif filters["sender"] and filters["sender"].lower() not in sender.lower():
                continue
            if filters["group_only"] and not str(msg.get("chat_id") or "").endswith("@chatroom"):
                continue
            atts = list(msg.get("attachments") or [])
            if filters["has_attachments"] and not atts:
                continue
            if filters["exts"] and not any(
                    str(a.get("ext") or "").lower().lstrip(".") in filters["exts"] for a in atts):
                continue
            if filters["min_size"] and not any(
                    int(a.get("size") or 0) >= filters["min_size"] for a in atts):
                continue
            if filters["max_size"] and not any(
                    0 < int(a.get("size") or 0) <= filters["max_size"] for a in atts):
                continue
            rows.append(msg)

        if not q:
            rows.sort(key=lambda m: (m.get("time") or 0), reverse=True)
            total = len(rows)
            offset = (page - 1) * limit
            items = [self._item(m, "recent", None, tokens) for m in rows[offset:offset + limit]]
            return self._result(q, mode, "browse", items, total, page, limit, t0)

        scored = []
        kw_total = 0
        for msg in rows:
            content = str(msg.get("content") or "")
            tags = [str(t) for t in (msg.get("tags") or [])]
            low = content.lower()
            qlow = q.lower()
            fts_hit = bool(qlow and (qlow in low or any(str(t).lower() in low for t in tokens)))
            if fts_hit:
                kw_total += 1
            vec_hit = False
            if vector_on and tags:
                joined = " ".join(tags).lower()
                for tok in tokens:
                    t = str(tok).lower()
                    if len(t) < 2:
                        continue
                    if t in joined or any(tag and (tag in qlow or qlow in tag) for tag in
                                          [str(x).lower() for x in tags]):
                        vec_hit = True
                        break
            if not fts_hit and not vec_hit:
                continue
            hits = sum(1 for tok in tokens if str(tok).lower() in low or
                       any(str(tok).lower() in str(tag).lower() for tag in tags))
            kind = "both" if (fts_hit and vec_hit) else ("vector" if vec_hit else "fts")
            base = {"fts": 0.620, "vector": 0.735, "both": 0.800}[kind]
            score = round(min(0.99, base + 0.18 * hits / max(1, len(tokens))), 3)
            scored.append((score, msg, kind))
        scored.sort(key=lambda x: (x[0], x[1].get("time") or 0), reverse=True)
        total = len(scored)
        offset = (page - 1) * limit
        items = [self._item(m, kind, score, tokens) for score, m, kind in scored[offset:offset + limit]]
        mode_used = "hybrid" if vector_on else "fts"
        kw = total if (mode == "fts" or not vector_on) else kw_total
        return self._result(q, mode, mode_used, items, total, page, limit, t0, keyword_total=kw)

    def _item(self, msg: Mapping[str, Any], kind: str, score: float | None,
              tokens: Sequence[str]) -> dict:
        atts = [attachment_json(a) for a in msg.get("attachments") or []]
        base_type = msg.get("type")
        appmsg_type = msg.get("appmsg_type")
        display = display_text(msg.get("content"), base_type, appmsg_type, atts)
        return {
            "message_id": msg.get("message_id"),
            "chat_id": msg.get("chat_id"),
            "chat_name": msg.get("chat_name") or msg.get("chat_id"),
            "chat_kind": msg.get("chat_kind") or "other",
            "sender": msg.get("sender") or "",
            "is_sender": bool(msg.get("is_sender")),
            "time": msg.get("time"),
            "type": base_type,
            "appmsg_type": appmsg_type,
            "type_label": type_label(base_type, appmsg_type),
            "content": _clamp_content(display),
            "snippet": snippet_for(display, tokens),
            "is_system": display.startswith(("系统提示：", "系统消息")),
            "score": score,
            "match_kind": kind,
            "attachments": atts,
        }

    def _result(self, q: str, mode: str, mode_used: str, items: list[dict], total: int,
                page: int, limit: int, t0: float, keyword_total: int | None = None) -> dict:
        pages = max(1, (total + limit - 1) // limit) if total else 1
        kw = keyword_total if keyword_total is not None else (total if q else None)
        return {
            "api_version": API_VERSION, "query": q, "mode_requested": mode,
            "mode_used": mode_used,
            "degraded": not self.vectors,
            "degraded_reason": None if self.vectors else "vectors_disabled",
            "took_ms": int((time.time() - t0) * 1000),
            "total": total, "page": page, "limit": limit, "pages": pages,
            "keyword_total": kw,
            "semantic_only_total": (max(0, total - kw) if (kw is not None and q and mode != "fts") else (0 if q else None)),
            "total_capped": False, "total_floor": False,
            "coverage": self.coverage(),
            "items": items,
            "note": None if self.vectors else "服务器以 --no-vectors 启动：演示纯关键词降级",
        }

    # -- attachment -------------------------------------------------------
    def _resolve(self, att: Mapping[str, Any]) -> Path | None:
        cand = Path(str(att.get("abs_path") or ""))
        if cand.is_file():
            return cand
        md5 = str(att.get("content_md5") or "")
        name = str(att.get("file_name") or "")
        base = REPO_ROOT / "tests" / "fixtures" / "files"
        if md5 and name:
            for p in base.glob("*/" + md5 + "/**/" + name):
                return p
        if name:
            for p in base.glob("**/" + name):
                return p
        return None

    def attachments(self, params: Mapping[str, str]) -> dict:
        t0 = time.time()
        page, limit, kind, month = _page_params(params)
        chat = str(params.get("chat") or "").strip()
        names = {c.get("chat_id"): c.get("display_name") for c in self._chats}
        rows: list[dict] = []
        for msg in self._messages:
            if chat and chat != "__unassigned__" and msg.get("chat_id") != chat:
                continue
            for att in msg.get("attachments") or []:
                row = dict(att)
                row.setdefault("chat_id", msg.get("chat_id"))
                if row.get("msg_time") is None:
                    row["msg_time"] = msg.get("time")
                row["chat_name"] = names.get(row.get("chat_id")) or msg.get("chat_name")
                rows.append(row)
        if chat == "__unassigned__":
            rows = [r for r in rows if not r.get("chat_id")]
        stats_included = str(params.get("stats") or "1").strip().lower() not in ("0", "false", "no")
        counts = attachment_counts(rows) if stats_included else {k: 0 for k in ("all", "locked", *ATTACH_KINDS)}
        months = attachment_months(rows) if stats_included else []
        if kind != "all":
            rows = [r for r in rows if str(r.get("kind") or "") == kind]
        bounds = month_bounds(month) if month else None
        if bounds:
            rows = [r for r in rows if r.get("msg_time") and bounds[0] <= int(r["msg_time"]) < bounds[1]]
        rows.sort(key=lambda r: (int(r.get("msg_time") or 0), int(r.get("attachment_id") or 0)),
                  reverse=True)
        total = len(rows)
        pages = max(1, (total + limit - 1) // limit) if total else 1
        chunk = rows[(page - 1) * limit: page * limit]
        return {
            "api_version": API_VERSION, "chat_id": chat or None,
            "chat_name": ("未归属附件" if chat == "__unassigned__"
                          else names.get(chat) or (chat or "全部附件")),
            "kind": kind, "month": month or None, "page": page, "limit": limit,
            "total": total, "pages": pages, "counts": counts, "months": months,
            "items": [attachment_item(r, r.get("chat_name")) for r in chunk],
            "stats_included": stats_included,
            "took_ms": int((time.time() - t0) * 1000),
        }

    def attachment(self, aid: int, as_mode: str = "inline", meta: bool = False) -> dict:
        att = self._atts.get(int(aid))
        if att is None:
            return {"status": 404, "json": {"error": "not_found", "message": "示例数据里没有这个附件"}}
        if meta:
            return {"status": 200, "json": attachment_json(att)}
        if as_mode == "thumb":
            # thumb_path is stored relative to the data dir (e.g. thumbs/73/abc.webp)
            tp = att.get("thumb_path")
            thumb = resolve_within(REPO_ROOT / "data", tp) if tp else None
            if thumb is not None:
                return {"status": 200, "path": thumb,
                        "content_type": thumb_mime(thumb), "filename": thumb.name}
            if str(att.get("kind") or "") not in ("image", "thumb"):
                return {"status": 404, "json": {"error": "thumb_unavailable",
                                                "message": "该附件还没有生成缩略图"}}
            # a plain image can stand in for its own thumbnail
        locked = str(att.get("decrypt_state") or "") == "v2_locked"
        if locked and as_mode != "download":
            return {"status": 409, "json": {"error": "v2_locked",
                                            "message": "该文件是微信 V2 加密，无法离线解密"}}
        if as_mode == "text":
            return {"status": 404, "json": {"error": "text_unavailable",
                                            "message": "示例模式不包含正文抽取结果"}}
        path = self._resolve(att)
        if path is None:
            return {"status": 404, "json": {"error": "file_missing", "message": "磁盘上找不到该附件文件"}}
        return {"status": 200, "path": path,
                "content_type": ("application/octet-stream" if locked
                                 else mime_for(att.get("ext"), att.get("kind"), att.get("decrypt_state"))),
                "filename": att.get("file_name") or path.name}


# --------------------------------------------------------------------------- db backend

# -- coverage memo -----------------------------------------------------------
# embed.coverage_stats() scans chunk_members twice (3–4 s on the real 2M-row
# library). wca.search calls it once per candidate set and again for the
# response, so a single hybrid query paid it twice. Memoise it per database for
# a few seconds: coverage moves slowly and the UI shows how old the number is.
_ATTSTATS_LOCK = threading.Lock()
_ATTSTATS_CACHE: dict[str, tuple[float, dict]] = {}

_COVSTATS_LOCK = threading.Lock()
_COVSTATS_CACHE: dict[str, tuple[float, dict]] = {}


def _db_of(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        return str(row[2] or "") if row else ""
    except sqlite3.Error:
        return ""


def _install_coverage_cache() -> None:
    from . import embed
    if getattr(embed, "_wca_web_cache_installed", False):
        return
    orig = embed.coverage_stats

    def cached(conn: sqlite3.Connection, model: str) -> dict:
        key = _db_of(conn) + "|" + str(model or "")
        now = time.time()
        with _COVSTATS_LOCK:
            hit = _COVSTATS_CACHE.get(key)
            if hit is not None and now - hit[0] < COVERAGE_TTL:
                return dict(hit[1])
        val = orig(conn, model)
        with _COVSTATS_LOCK:
            _COVSTATS_CACHE[key] = (now, dict(val))
        return dict(val)

    embed.coverage_stats = cached
    embed._wca_web_cache_installed = True


class DbBackend:
    """Real data: wca.search.query() when available, browsing via read-only SQLite."""

    kind = "db"

    def __init__(self, cfg: Any, db_path: str | Path | None = None, vectors: bool = True):
        self.cfg = cfg
        self.db_path = Path(db_path or cfg.paths.assets_db).expanduser()
        if not self.db_path.is_file():
            raise FileNotFoundError("assets.db not found: %s (run: wca init-db && wca sync)" % self.db_path)
        self.vectors = bool(vectors)
        self._local = threading.local()
        self._meta_lock = threading.Lock()
        self._meta_cache: tuple[float, dict] | None = None
        self._cov_lock = threading.Lock()
        self._cov_cache: tuple[float, dict] | None = None
        self._types_lock = threading.Lock()
        self._types_cache: dict | None = None
        self._types_bg = False
        self._warm_lock = threading.Lock()
        self._warm: dict[str, Any] = {"state": "idle", "step": None, "started_at": None,
                                      "finished_at": None, "ms": None, "error": None}
        self._warm_thread: threading.Thread | None = None
        _install_coverage_cache()
        try:
            # Shared-service client: proxies search to the single resident vector
            # engine and falls back to in-process wca.search.query on failure.
            from .search_client import query as _query
            self._query = _query
        except Exception:                                    # pragma: no cover
            self._query = None

    # -- plumbing ---------------------------------------------------------
    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            uri = "file:%s?mode=ro" % quote(str(self.db_path), safe="/")
            conn = sqlite3.connect(uri, uri=True, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=1")
            self._local.conn = conn
        return conn

    def _one(self, sql: str, *args: Any, default: Any = 0) -> Any:
        try:
            row = self._conn().execute(sql, args).fetchone()
            return row[0] if row is not None else default
        except sqlite3.Error:
            return default

    def _has(self, table: str) -> bool:
        return self._one("SELECT 1 FROM sqlite_master WHERE name=?", table, default=None) is not None

    def _vector_ready(self) -> bool:
        if not self.vectors:
            return False
        try:
            root = Path(self.cfg.paths.work_dir) / "vectors"
            return root.is_dir() and any(root.glob("*/index.faiss"))
        except Exception:
            return False

    def _coverage_model(self) -> str:
        """The model that populated the vector tables (config first, cheap probe)."""
        if getattr(self, "_cov_model_done", False):
            return self._cov_model or ""
        self._cov_model_done = True
        self._cov_model = str(getattr(self.cfg.model, "embed_model", "") or "")
        if not self._cov_model and self._has("chunks"):
            row = self._one("SELECT model FROM chunks WHERE model IS NOT NULL LIMIT 1",
                            default=None)
            if row:
                self._cov_model = str(row)
        return self._cov_model or ""

    def coverage(self) -> dict:
        """Message-level coverage, matching wca.search and wca embed --status.

        Uses the persisted coverage snapshot (O(1)) instead of counting 2M
        messages on the first /api/meta request; falls back to a live count only
        when no snapshot exists.
        """
        now = time.time()
        with self._cov_lock:
            if self._cov_cache is not None and now - self._cov_cache[0] < COVERAGE_TTL:
                return dict(self._cov_cache[1])
        model = self._coverage_model()
        stats: dict[str, Any] | None = None
        if self._has("chunks") and model:
            from . import embed
            try:
                stats = embed.coverage_from_snapshot(self._conn(), self.cfg, model)
            except (sqlite3.Error, OSError, ValueError):
                stats = None
            if stats is None:
                try:
                    stats = embed.coverage_stats(self._conn(), model)
                except sqlite3.Error:
                    stats = None
        stats = stats or {}
        total = int(stats.get("messages_total") or 0)
        if not total:
            total = int(self._one("SELECT count(*) FROM messages") or 0)
        embedded = int(stats.get("covered_messages")
                       or stats.get("messages_embedded") or 0)
        chunks = int(stats.get("chunks") or 0)
        ready = self._vector_ready() and chunks > 0
        pct = round(100.0 * embedded / total, 2) if total else 0.0
        cov = {
            "messages_total": total,
            "covered_messages": embedded,
            "messages_embedded": embedded,          # legacy alias, same value
            "coverage_pct": pct,
            "chunks": chunks,
            "window_members_distinct": int(stats.get("window_members_distinct") or 0),
            "message_chunks_distinct": int(stats.get("message_chunks_distinct") or 0),
            "model": model,
            "coverage_source": stats.get("coverage_source") or "live",
            "vector_ready": ready,
            "as_of": int(stats.get("coverage_as_of") or now),
        }
        with self._cov_lock:
            self._cov_cache = (now, dict(cov))
        return cov

    def note_search_coverage(self, cov: Mapping[str, Any]) -> None:
        """Adopt coverage reported by /api/search, keeping the chunk counters.

        A search response is fresher than the periodic snapshot but only carries
        counters it computed; merge it into the last full snapshot instead of
        replacing it with a payload that would empty the chunk column.
        """
        if not cov:
            return
        with self._cov_lock:
            prev = dict(self._cov_cache[1]) if self._cov_cache is not None else {}
        for k in ("messages_total", "covered_messages", "messages_embedded", "coverage_pct",
                  "chunks", "window_members_distinct", "message_chunks_distinct",
                  "model", "coverage_source", "vector_ready"):
            if k in cov and cov.get(k) is not None:
                prev[k] = cov[k]
        if "messages_total" not in prev:
            return
        embedded = int(prev.get("covered_messages") or prev.get("messages_embedded") or 0)
        prev["covered_messages"] = embedded
        prev["messages_embedded"] = embedded
        prev.setdefault("chunks", 0)
        prev.setdefault("coverage_pct", 0.0)
        if "vector_ready" not in cov:
            prev["vector_ready"] = self._vector_ready() and int(prev["chunks"] or 0) > 0
        prev["as_of"] = int(time.time())
        with self._cov_lock:
            self._cov_cache = (time.time(), prev)
        with self._meta_lock:
            # meta embeds coverage; drop its cached payload so both endpoints agree
            self._meta_cache = None

    # -- type histogram (cached, bounded) ---------------------------------
    def _type_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for r in self._conn().execute("SELECT base_type, appmsg_type, count(*) n FROM messages"
                                      " GROUP BY base_type, appmsg_type"):
            key = type_key(r["base_type"], r["appmsg_type"])
            counts[key] = counts.get(key, 0) + int(r["n"])
        return counts

    def types_snapshot(self, force: bool = False) -> dict:
        """Aggregate the type histogram with a hard timeout.

        A full scan must never hold /api/meta hostage: on timeout the UI simply
        hides the type filter (types_status="timeout") instead of blocking.
        Results are cached for TYPES_TTL; timeouts retry after TYPES_RETRY.
        """
        now = time.time()
        with self._types_lock:
            cached = self._types_cache
        if cached is not None and not force:
            ttl = TYPES_TTL if cached["status"] == "ready" else TYPES_RETRY
            if now - cached["ts"] < ttl:
                return cached
        # A fresh process used to answer "types_status=timeout" because the 2M-row
        # GROUP BY takes 5–6 s cold and /api/meta gives it only 3 s. Persist the
        # aggregate next to the DB and serve it from disk until it is a day old;
        # the warmup thread refreshes the file in the background.
        cache_file = self.db_path.parent / ".ui_types_cache.json"
        if not force and cache_file.is_file():
            try:
                blob = json.loads(cache_file.read_text(encoding="utf-8"))
                rows = blob.get("rows") or []
                ts = float(blob.get("ts") or 0)
                if rows and now - ts < 86400:
                    snap = {"status": "ready", "rows": rows, "ts": ts,
                            "elapsed_ms": 0, "error": None, "source": "disk"}
                    with self._types_lock:
                        self._types_cache = snap
                    return snap
            except (OSError, ValueError, TypeError):
                pass
        with self._types_lock:
            bg_running = self._types_bg
        if not force and (self.warm_state()["state"] == "warming" or bg_running):
            # the warmup/bg thread is already computing this; do not double the scan
            return {"status": "warming", "rows": [], "ts": now, "elapsed_ms": 0, "error": None}
        if not force:
            with self._types_lock:
                if not self._types_bg:
                    self._types_bg = True
                    threading.Thread(target=self._types_snapshot_bg,
                                     name="wca-types-bg", daemon=True).start()
            return {"status": "warming", "rows": [], "ts": now, "elapsed_ms": 0, "error": None}
        box: dict[str, Any] = {}
        t0 = time.time()

        def work() -> None:
            try:
                box["counts"] = self._type_counts()
            except Exception as exc:                       # pragma: no cover - defensive
                box["error"] = str(exc)

        th = threading.Thread(target=work, name="wca-types", daemon=True)
        th.start()
        th.join(TYPES_TIMEOUT)
        elapsed = int((time.time() - t0) * 1000)
        if th.is_alive():
            snap = {"status": "timeout", "rows": [], "ts": now, "elapsed_ms": elapsed,
                    "error": "type aggregation exceeded %.1fs" % TYPES_TIMEOUT}
        elif "error" in box:
            snap = {"status": "error", "rows": [], "ts": now, "elapsed_ms": elapsed,
                    "error": str(box["error"])[:200]}
        else:
            counts: dict[str, int] = box["counts"]
            snap = {"status": "ready",
                    "rows": [{"key": k, "label": lbl, "count": counts[k]}
                             for k, lbl in TYPE_KEYS if counts.get(k)],
                    "ts": now, "elapsed_ms": elapsed, "error": None}
        with self._types_lock:
            self._types_cache = snap
            self._types_bg = False
        if snap["status"] == "ready":
            try:
                tmp = cache_file.with_suffix(".tmp")
                tmp.write_text(json.dumps({"ts": now, "rows": snap["rows"]},
                                          ensure_ascii=False), encoding="utf-8")
                tmp.replace(cache_file)
            except OSError:
                pass
        return snap

    def _types_snapshot_bg(self) -> None:
        try:
            self.types_snapshot(force=True)
        except Exception:
            with self._types_lock:
                self._types_bg = False

    # -- warmup -----------------------------------------------------------
    def warm_state(self) -> dict:
        with self._warm_lock:
            return dict(self._warm)

    def start_warmup(self) -> None:
        """Load model + faiss and run one query in the background.

        EmbeddingModel and VectorStore.open_index both cache process-wide, so the
        work done here is reused by the first real search instead of repeated.
        """
        with self._warm_lock:
            if self._warm["state"] in ("warming", "ready"):
                return
            self._warm.update({"state": "warming", "step": "types", "started_at": time.time(),
                               "finished_at": None, "ms": None, "error": None})
        self._warm_thread = threading.Thread(target=self._warmup_run, name="wca-warmup", daemon=True)
        self._warm_thread.start()
        threading.Thread(target=self._warmup_watchdog, name="wca-warmup-wd", daemon=True).start()

    def _warmup_step(self, step: str) -> None:
        with self._warm_lock:
            self._warm["step"] = step

    def _warmup_run(self) -> None:
        t0 = time.time()
        try:
            self._warmup_step("types")
            self.types_snapshot(force=True)
            if self.vectors and self._query is not None:
                # One hybrid query loads the embedding model, loads/caches faiss and
                # pays the cold coverage scan, so the first real search is warm.
                self._warmup_step("query")
                try:
                    self._query(q="家长会", mode="hybrid", limit=1, cfg=self.cfg, db=self.db_path)
                except Exception:
                    pass
            elif self.vectors:
                self._warmup_step("model")
                from .embed import SemanticIndex
                idx = SemanticIndex(self.cfg)
                idx.model()
                self._warmup_step("vectors")
                idx.search("预热", k=1)
            state, error = "ready", None
        except Exception as exc:                                # pragma: no cover - heavy path
            state, error = "error", str(exc)[:300]
        with self._warm_lock:
            self._warm.update({"state": state, "step": None, "finished_at": time.time(),
                               "ms": int((time.time() - t0) * 1000), "error": error})
        with self._meta_lock:
            self._meta_cache = None
        if state == "ready" and self.vectors:
            # Keep the model, faiss pages and jieba resident: an idle serve would
            # otherwise pay ~10 s on the next query (page faults + cold model).
            try:
                from .search import start_keepalive
                info = start_keepalive(self.cfg, self.db_path)
                print("keepalive : %s" % info, flush=True)
            except Exception as exc:                            # pragma: no cover - best effort
                print("keepalive : failed: %s" % exc, flush=True)

    def _warmup_watchdog(self) -> None:
        time.sleep(WARMUP_TIMEOUT)
        with self._warm_lock:
            if self._warm["state"] == "warming":
                self._warm.update({"state": "timeout", "step": None, "finished_at": time.time(),
                                   "error": "warmup exceeded %.0fs" % WARMUP_TIMEOUT})
        with self._meta_lock:
            self._meta_cache = None

    def meta(self) -> dict:
        with self._meta_lock:
            if self._meta_cache and time.time() - self._meta_cache[0] < 30:
                return self._meta_cache[1]
        conn = self._conn()
        chats = [{"chat_id": r["chat_id"], "chat_name": r["display_name"] or r["chat_id"],
                  "kind": r["kind"] or "other", "msg_count": int(r["msg_count"] or 0),
                  "last_ts": r["last_ts"], "is_hidden": int(r["is_hidden"] or 0)}
                 for r in conn.execute(
                     # 1,963 chats is 18 ms; the old LIMIT 500 made the sidebar
                     # say "500 个会话" while the corpus has 1,963.
                     "SELECT chat_id, display_name, kind, msg_count, last_ts, is_hidden"
                     " FROM chats ORDER BY COALESCE(last_ts, 0) DESC")]
        snap = self.types_snapshot()
        cov = self.coverage()
        warm = self.warm_state()
        cfg = self.cfg
        payload = {
            "api_version": API_VERSION,
            "backend": self.kind,
            "app_version": __version__,
            "generated_at": int(time.time()),
            "coverage": cov,
            "degraded": not cov["vector_ready"],
            "degraded_reason": None if cov["vector_ready"] else "vector_coverage_missing",
            "chats": chats,
            "types": snap["rows"],
            "types_ready": snap["status"] == "ready",
            "types_status": snap["status"],
            "warming": warm["state"] == "warming",
            "warmup_state": warm["state"],
            "warmup_ms": warm["ms"],
            "modes": ["auto", "hybrid", "fts"],
            "limits": {"default_limit": 20, "max_limit": MAX_LIMIT},
            "search_config": {"keyword_weight": getattr(cfg.search, "keyword_weight", 0.5),
                              "semantic_weight": getattr(cfg.search, "semantic_weight", 0.5),
                              "rrf_k": getattr(cfg.search, "rrf_k", 60)},
            "examples": [],
            "notes": ["本地只读：assets.db 以 mode=ro 打开，任何写操作都不经过这个服务",
                      "图片/视频与消息没有哈希关联，approx 附件只按「同一会话 + 相邻时间」近似匹配"],
        }
        with self._meta_lock:
            # never cache a "warming" answer: the first paint after ready must be fresh
            self._meta_cache = (None if (payload["warming"] or snap["status"] == "warming")
                                else (time.time(), payload))
        return payload

    def bootstrap(self) -> dict:
        """Lightweight first-paint payload (~few KB): no 1,974-chat list.

        `/api/meta` stays unchanged for V2; new frontends can call `/api/bootstrap`
        (or `/api/meta?light=1`) for version/coverage/counts/recent chats/types and
        fetch `/api/chats` lazily when the scope picker opens.
        """
        cov = self.coverage()
        snap = self.types_snapshot()
        warm = self.warm_state()
        cfg = self.cfg
        try:
            recent = [{"chat_id": r["chat_id"], "chat_name": r["display_name"] or r["chat_id"],
                       "kind": r["kind"] or "other", "msg_count": int(r["msg_count"] or 0),
                       "last_ts": r["last_ts"], "is_hidden": int(r["is_hidden"] or 0)}
                      for r in self._conn().execute(
                          "SELECT chat_id, display_name, kind, msg_count, last_ts, is_hidden"
                          " FROM chats ORDER BY COALESCE(last_ts, 0) DESC LIMIT 20")]
        except sqlite3.Error:
            recent = []
        chat_count = int(self._one("SELECT count(*) FROM chats WHERE msg_count > 0") or 0)
        return {
            "api_version": API_VERSION, "backend": self.kind,
            "app_version": __version__, "generated_at": int(time.time()),
            "light": True,
            "coverage": cov, "degraded": not cov["vector_ready"],
            "degraded_reason": None if cov["vector_ready"] else "vector_coverage_missing",
            "messages_total": cov.get("messages_total"),
            "chat_count": chat_count,
            "recent_chats": recent,
            "types": snap["rows"], "types_ready": snap["status"] == "ready",
            "types_status": snap["status"],
            "warming": warm["state"] == "warming", "warmup_state": warm["state"],
            "warmup_ms": warm["ms"],
            "modes": ["auto", "hybrid", "fts"],
            "limits": {"default_limit": 20, "max_limit": MAX_LIMIT},
            "search_config": {"keyword_weight": getattr(cfg.search, "keyword_weight", 0.5),
                              "semantic_weight": getattr(cfg.search, "semantic_weight", 0.5),
                              "rrf_k": getattr(cfg.search, "rrf_k", 60)},
            "examples": [],
            "notes": ["本地只读：assets.db 以 mode=ro 打开，任何写操作都不经过这个服务",
                      "图片/视频与消息没有哈希关联，approx 附件只按「同一会话 + 相邻时间」近似匹配"],
        }

    def health(self) -> dict:
        warm = self.warm_state()
        try:
            cov = self.coverage()
            messages = int(cov.get("messages_total") or 0)
        except Exception:                                   # pragma: no cover - defensive
            messages = 0
        return {"ok": True, "api_version": API_VERSION, "backend": self.kind,
                "assets_db": str(self.db_path), "messages": messages,
                "warming": warm["state"] == "warming", "warmup_state": warm["state"],
                "warmup_ms": warm["ms"], "warmup_error": warm["error"]}

    # -- search -----------------------------------------------------------
    def search(self, params: Mapping[str, str]) -> dict:
        t0 = time.time()
        q = str(params.get("q") or "").strip()
        mode = str(params.get("mode") or "auto").lower()
        if mode not in ("auto", "hybrid", "fts", "semantic"):
            mode = "auto"
        if mode == "semantic":
            mode = "auto"
        chat = str(params.get("chat") or "").strip() or None
        since = _epoch_param(params, "from")
        until = _epoch_param(params, "to")
        types = parse_types(params)
        filters = search_filters(params)
        page = _int_param(params, "page", 1, 1) or 1
        limit = _int_param(params, "limit", 20, 1, MAX_LIMIT) or 20
        if not q:
            return self._browse(mode, chat, since, until, types, page, limit, t0, filters)
        if self._query is None:                              # pragma: no cover
            raise ValueError("wca.search 不可用，无法检索")
        use_mode = "fts" if not self.vectors else mode
        raw = self._query(q=q, mode=use_mode, chat=chat, since=since, until=until,
                          types=types or None, page=page, limit=limit,
                          sender=filters["sender"],
                          has_attachments=filters["has_attachments"],
                          group_only=filters["group_only"],
                          exts=filters["exts"] or None,
                          min_size=filters["min_size"], max_size=filters["max_size"],
                          cfg=self.cfg, db=self.db_path)
        tokens = fts_tokens(q)
        items = list(raw.get("items") or [])
        # Query payload already carries appmsg_type; only older payloads need
        # the per-hit SQLite lookup (which is 20-40 ms of random reads cold).
        need_map = any("appmsg_type" not in it for it in items)
        appmsg = self._appmsg_map(items) if need_map else {}
        out_items = [self._normalize_item(it, tokens, appmsg) for it in items]
        cov = dict(raw.get("coverage") or self.coverage())
        cov.setdefault("as_of", int(time.time()))
        # this number is newer than the periodic meta snapshot - let meta reuse it
        self.note_search_coverage(cov)
        vector_ok = bool(cov.get("vector_ready")) and self.vectors
        degraded, reason, mode_used = self._degrade_flags(mode, vector_ok)
        total = int(raw.get("total") or 0)
        # Q-03: report pure keyword hits separately so the UI can honestly say
        # "no literal hits, here are semantic matches". FTS is cheap (ms) and
        # uses the exact same filters; failure degrades to None (unknown).
        keyword_total: int | None
        if mode == "fts" or not self.vectors:
            keyword_total = total
        else:
            try:
                kw_raw = self._query(q=q, mode="fts", chat=chat, since=since, until=until,
                                     types=types or None, page=1, limit=1,
                                     sender=filters["sender"],
                                     has_attachments=filters["has_attachments"],
                                     group_only=filters["group_only"],
                                     exts=filters["exts"] or None,
                                     min_size=filters["min_size"], max_size=filters["max_size"],
                                     cfg=self.cfg, db=self.db_path)
                keyword_total = int(kw_raw.get("total") or 0)
            except Exception:  # noqa: BLE001 - keyword count is advisory, never fail search
                keyword_total = None
        # The hybrid backend can omit its total when only vector hits exist; never
        # report a total smaller than the rows we are actually returning.
        if mode != "fts" and keyword_total == 0:
            total = max(total, (page - 1) * limit + len(out_items))
        semantic_only = (max(0, total - keyword_total)
                         if (keyword_total is not None and mode != "fts") else 0)
        return {
            "api_version": API_VERSION, "query": q, "mode_requested": mode,
            "mode_used": mode_used, "degraded": degraded, "degraded_reason": reason,
            "took_ms": int((time.time() - t0) * 1000),
            "total": total, "page": page, "limit": limit,
            "pages": int(raw.get("pages") or 1), "coverage": cov, "items": out_items,
            "total_capped": bool(raw.get("total_capped")),
            "total_floor": bool(raw.get("total_floor")),
            "keyword_total": keyword_total, "semantic_only_total": semantic_only,
            "note": None if not degraded else "向量索引未覆盖，本次只用关键词检索",
        }

    def _degrade_flags(self, mode: str, vector_ok: bool) -> tuple[bool, str | None, str]:
        if not self.vectors:
            return True, "vectors_disabled", "fts"
        if mode == "fts":
            return False, None, "fts"
        if vector_ok:
            return False, None, "hybrid"
        return True, "vector_coverage_missing", "fts"

    def _appmsg_map(self, items: Sequence[Mapping[str, Any]]) -> dict[tuple[str, int, int], Any]:
        keys: list[tuple[str, int, int]] = []
        for it in items:
            parts = str(it.get("message_id") or "").rsplit(":", 2)
            if len(parts) != 3:
                continue
            try:
                keys.append((parts[0], int(parts[1]), int(parts[2])))
            except ValueError:
                continue
        if not keys:
            return {}
        vals = ",".join(["(?,?,?)"] * len(keys))
        args: list[Any] = [x for key in keys for x in key]
        try:
            rows = self._conn().execute(
                "SELECT chat_id, db_shard, local_id, appmsg_type FROM messages"
                " WHERE (chat_id, db_shard, local_id) IN (VALUES " + vals + ")", args).fetchall()
        except sqlite3.Error:
            return {}
        return {(r["chat_id"], int(r["db_shard"]), int(r["local_id"])): r["appmsg_type"] for r in rows}

    def _normalize_item(self, item: Mapping[str, Any], tokens: Sequence[str],
                        appmsg_map: Mapping[tuple[str, int, int], Any]) -> dict:
        base_type = item.get("type")
        if "appmsg_type" in item:
            appmsg_type = item.get("appmsg_type")
        else:
            appmsg_type = None
            parts = str(item.get("message_id") or "").rsplit(":", 2)
            if len(parts) == 3:
                try:
                    appmsg_type = appmsg_map.get((parts[0], int(parts[1]), int(parts[2])))
                except ValueError:
                    appmsg_type = None
        atts = [attachment_json(a) for a in item.get("attachments") or []]
        display = display_text(item.get("content"), base_type, appmsg_type, atts)
        score = item.get("score")
        return {
            "message_id": item.get("message_id"),
            "chat_id": item.get("chat_id"),
            "chat_name": item.get("chat_name") or item.get("chat_id"),
            "chat_kind": item.get("chat_kind") or "other",
            "sender": item.get("sender") or "",
            "is_sender": bool(item.get("is_sender")),
            "time": item.get("time"),
            "type": base_type,
            "appmsg_type": appmsg_type,
            "type_label": type_label(base_type, appmsg_type),
            "content": _clamp_content(display),
            "snippet": snippet_for(display, tokens),
            "score": round(float(score), 4) if isinstance(score, (int, float)) else None,
            "match_kind": item.get("match_kind") or "fts",
            "attachments": atts,
        }

    def _browse(self, mode: str, chat: str | None, since: int | None, until: int | None,
                types: Sequence[str], page: int, limit: int, t0: float,
                filters: Mapping[str, Any] | None = None) -> dict:
        filters = filters or {}
        where, args = ["1 = 1"], []
        if chat:
            if ("@" in chat or chat.startswith("wxid_")) and len(chat) > 6:
                where.append("m.chat_id = ?")
                args.append(chat)
            else:
                where.append("(c.display_name LIKE ? OR m.chat_id LIKE ?)")
                args += ["%" + chat + "%", "%" + chat + "%"]
        if since is not None:
            where.append("m.create_time >= ?")
            args.append(since)
        if until is not None:
            where.append("m.create_time <= ?")
            args.append(until)
        if types:
            clauses, targs = [], []
            for t in types:
                clause, cp = _type_clause(t)
                if clause and clause not in clauses:
                    clauses.append(clause)
                    targs += cp
            if clauses:
                where.append("(" + " OR ".join(clauses) + ")")
                args += targs
        if filters.get("sender"):
            where.append("(m.sender_username = ? OR m.sender_name LIKE ?)")
            args += [filters["sender"], "%" + filters["sender"] + "%"]
        if filters.get("group_only"):
            where.append("m.chat_id LIKE '%@chatroom'")
        sub = ["a.chat_id = m.chat_id AND a.local_id = m.local_id"]
        extra: list[Any] = []
        if filters.get("exts"):
            exts = list(filters["exts"])
            sub.append("lower(a.ext) IN (" + ",".join(["?"] * len(exts)) + ")")
            extra += exts
        if filters.get("min_size"):
            sub.append("a.size >= ?")
            extra.append(int(filters["min_size"]))
        if filters.get("max_size"):
            sub.append("a.size <= ?")
            extra.append(int(filters["max_size"]))
        if filters.get("has_attachments") or filters.get("exts") or filters.get("min_size") \
                or filters.get("max_size"):
            where.append("EXISTS (SELECT 1 FROM attachments a WHERE " + " AND ".join(sub) + ")")
            args += extra
        sql_where = " AND ".join(where)
        conn = self._conn()
        # count(*) on messages costs 7–11 s on the 2M-row real library (covering-index
        # scan + WAL), and the LEFT JOIN made it 11 s. chats.msg_count is maintained by
        # sync and sums to exactly count(*) messages, so an unfiltered browse reads it
        # instead of scanning. Filtered views still need a real count, but they are
        # never the first paint.
        plain = not (since is not None or until is not None or types
                     or filters.get("sender") or filters.get("group_only")
                     or filters.get("has_attachments") or filters.get("exts")
                     or filters.get("min_size") or filters.get("max_size"))
        try:
            total = None
            if plain:
                if not chat:
                    total = int(self._one("SELECT COALESCE(sum(msg_count), 0) FROM chats") or 0)
                elif ("@" in chat or chat.startswith("wxid_")) and len(chat) > 6:
                    total = int(self._one(
                        "SELECT COALESCE(sum(msg_count), 0) FROM chats WHERE chat_id = ?",
                        chat) or 0)
                else:
                    total = int(self._one(
                        "SELECT COALESCE(sum(msg_count), 0) FROM chats"
                        " WHERE display_name LIKE ? OR chat_id LIKE ?",
                        "%" + chat + "%", "%" + chat + "%") or 0)
            if total is None:
                total = int(conn.execute(
                    "SELECT count(*) FROM messages m LEFT JOIN chats c ON c.chat_id = m.chat_id"
                    " WHERE " + sql_where, args).fetchone()[0])
            rows = conn.execute(
                "SELECT m.chat_id, m.db_shard, m.local_id, m.create_time, m.base_type,"
                " m.appmsg_type, m.sender_name, m.sender_username, m.is_sender, m.content,"
                " c.display_name AS chat_name, c.kind AS chat_kind"
                " FROM messages m LEFT JOIN chats c ON c.chat_id = m.chat_id"
                " WHERE " + sql_where + " ORDER BY m.create_time DESC, m.local_id DESC LIMIT ? OFFSET ?",
                args + [limit, (page - 1) * limit]).fetchall()
        except sqlite3.Error as exc:
            raise ValueError("查询失败：%s" % exc) from exc
        items = []
        for r in rows:
            sender = "我" if r["is_sender"] else (r["sender_name"] or r["sender_username"] or "")
            mid = "%s:%s:%s" % (r["chat_id"], r["db_shard"], r["local_id"])
            base_type = r["base_type"]
            atts = self._attachments_for([(r["chat_id"], int(r["local_id"]))]).get(
                (r["chat_id"], int(r["local_id"])), [])
            display = display_text(r["content"], base_type, r["appmsg_type"], atts)
            items.append({
                "message_id": mid, "chat_id": r["chat_id"],
                "chat_name": r["chat_name"] or r["chat_id"], "chat_kind": r["chat_kind"] or "other",
                "sender": sender, "is_sender": bool(r["is_sender"]), "time": r["create_time"],
                "type": base_type, "appmsg_type": r["appmsg_type"],
                "type_label": type_label(base_type, r["appmsg_type"]),
                "content": _clamp_content(display), "snippet": snippet_for(display, []),
                "score": None, "match_kind": "recent", "attachments": atts,
            })
        cov = self.coverage()
        pages = max(1, (total + limit - 1) // limit) if total else 1
        return {"api_version": API_VERSION, "query": "", "mode_requested": mode,
                "mode_used": "browse", "degraded": False, "degraded_reason": None,
                "took_ms": int((time.time() - t0) * 1000), "total": total,
                "page": page, "limit": limit, "pages": pages, "coverage": cov,
                "items": items, "note": None}

    def _attachments_for(self, keys: Sequence[tuple[str, int]]) -> dict[tuple[str, int], list[dict]]:
        out: dict[tuple[str, int], list[dict]] = {}
        if not keys or not self._has("attachments"):
            return out
        vals = ",".join(["(?,?)"] * len(keys))
        args: list[Any] = [x for key in keys for x in key]
        try:
            rows = self._conn().execute(
                "SELECT attachment_id, kind, chat_id, local_id, file_name, ext, size, msg_time,"
                " mapping, mapping_note, decrypt_state, text_status, text_chars, dup_of"
                + (", decoded_path" if "decoded_path" in self._attachment_columns() else "")
                + " FROM attachments WHERE (chat_id, local_id) IN (VALUES " + vals + ")", args).fetchall()
        except sqlite3.Error:
            return out
        for r in rows:
            out.setdefault((r["chat_id"], int(r["local_id"])), []).append(attachment_json(r))
        return out

    def _attachment_columns(self) -> set[str]:
        if not hasattr(self, "_att_cols"):
            try:
                self._att_cols = {r["name"] for r in self._conn().execute("PRAGMA table_info(attachments)")}
            except sqlite3.Error:
                self._att_cols = set()
        return self._att_cols

    def _attachment_stats(self, conn: sqlite3.Connection, base: str, args: Sequence[Any],
                          chat: str) -> dict:
        """Counts and image months, split from the page query so the cards render first.

        The gallery calls this endpoint twice: stats=0 for the page (fast) and
        stats=1&limit=1 right after for the chips.  The aggregate is cached for
        two minutes because it scans every attachment of the session.
        """
        key = "%s|%s|%s" % (self.db_path, chat, base)
        now = time.time()
        with _ATTSTATS_LOCK:
            hit = _ATTSTATS_CACHE.get(key)
            if hit and now - hit[0] < ATTACH_STATS_TTL:
                return {"counts": dict(hit[1]["counts"]),
                        "months": [dict(m) for m in hit[1]["months"]]}
        # Disk snapshot survives restarts (first global stats used to cost ~5 s).
        disk_key = chat + "|" + base
        disk_path = self.db_path.parent / ".ui_attachments_stats.json"
        disk = None
        try:
            if disk_path.is_file():
                blob = json.loads(disk_path.read_text(encoding="utf-8"))
                ent = (blob or {}).get(disk_key) if isinstance(blob, dict) else None
                if isinstance(ent, dict) and now - float(ent.get("ts") or 0) < 600.0:
                    disk = {"counts": ent.get("counts") or {}, "months": ent.get("months") or []}
        except (OSError, ValueError, TypeError):
            disk = None
        if disk is not None and isinstance(disk.get("counts"), dict) and disk["counts"].get("all") is not None:
            result = disk
            with _ATTSTATS_LOCK:
                _ATTSTATS_CACHE[key] = (float(now), result)
            return {"counts": dict(result["counts"]),
                    "months": [dict(m) for m in result.get("months") or []]}
        counts = {k: 0 for k in ("all", "locked", *ATTACH_KINDS)}
        months: list[dict] = []
        locked_expr = ("(a.decrypt_state = 'v2_locked' AND a.decoded_path IS NULL)"
                       if "decoded_path" in self._attachment_columns()
                       else "a.decrypt_state = 'v2_locked'")
        try:
            # One pass over attachments for kind counts + locked + image months
            # (was 3 separate scans, the global stats query took ~5 s cold).
            sql = (
                "SELECT COALESCE(a.kind, 'other') AS k, count(*) AS n,"
                " sum(CASE WHEN " + locked_expr + " THEN 1 ELSE 0 END) AS locked,"
                " CASE WHEN a.kind = 'image' AND a.msg_time IS NOT NULL AND a.msg_time > 0"
                "      THEN strftime('%Y-%m', a.msg_time, 'unixepoch', 'localtime') END AS m"
                " FROM attachments a WHERE " + base + " GROUP BY k, m")
            month_buckets: dict[str, dict[str, int]] = {}
            for row in conn.execute(sql, args):
                kind = str(row[0] or "other")
                if kind not in counts:
                    kind = "other"
                n = int(row[1] or 0)
                counts[kind] += n
                counts["locked"] += int(row[2] or 0)
                m = row[3]
                if m:
                    b = month_buckets.setdefault(str(m), {"count": 0, "locked": 0})
                    b["count"] += n
                    b["locked"] += int(row[2] or 0)
            counts["all"] = sum(counts[k] for k in ATTACH_KINDS)
            months = [{"month": m, "count": month_buckets[m]["count"],
                       "locked": month_buckets[m]["locked"]}
                      for m in sorted(month_buckets, reverse=True)]
        except sqlite3.Error as exc:
            raise ValueError("附件统计失败：%s" % exc) from exc
        result = {"counts": counts, "months": months}
        with _ATTSTATS_LOCK:
            if len(_ATTSTATS_CACHE) >= 64:
                _ATTSTATS_CACHE.clear()
            _ATTSTATS_CACHE[key] = (now, result)
        try:
            blob = {}
            if disk_path.is_file():
                try:
                    blob = json.loads(disk_path.read_text(encoding="utf-8")) or {}
                except (OSError, ValueError):
                    blob = {}
            if not isinstance(blob, dict):
                blob = {}
            blob[disk_key] = {"ts": now, "counts": counts, "months": months}
            if len(blob) > 32:
                blob = dict(list(blob.items())[-32:])
            tmp = disk_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(blob, ensure_ascii=False), encoding="utf-8")
            tmp.replace(disk_path)
        except OSError:
            pass
        return {"counts": dict(counts), "months": [dict(m) for m in months]}

    def attachments(self, params: Mapping[str, str]) -> dict:
        """Session attachment gallery: file/image/video/voice, images grouped by month."""
        t0 = time.time()
        page, limit, kind, month = _page_params(params)
        chat = str(params.get("chat") or "").strip()
        cols = self._attachment_columns()
        want = ["attachment_id", "kind", "chat_id", "local_id", "msg_time", "file_name", "ext",
                "size", "mapping", "mapping_note", "decrypt_state", "text_status", "text_chars",
                "dup_of"]
        for extra in ("thumb_path", "mapping_confidence", "decoded_path"):
            if extra in cols:
                want.append(extra)
        sel = ", ".join("a." + c for c in want)
        where, args = ["1 = 1"], []
        if chat == "__unassigned__":
            where.append("(a.chat_id IS NULL OR a.chat_id = '')")
        elif chat:
            where.append("a.chat_id = ?")
            args.append(chat)
        base = " AND ".join(where)
        conn = self._conn()
        include_stats = str(params.get("stats") or "1").strip().lower() not in ("0", "false", "no")
        counts = {k: 0 for k in ("all", "locked", *ATTACH_KINDS)}
        months: list[dict] = []
        if include_stats:
            stats = self._attachment_stats(conn, base, args, chat)
            counts = stats["counts"]
            months = stats["months"]
        lwhere, largs = list(where), list(args)
        if kind != "all":
            lwhere.append("a.kind = ?")
            largs.append(kind)
        bounds = month_bounds(month) if month else None
        if bounds:
            lwhere.append("a.msg_time >= ? AND a.msg_time < ?")
            largs += list(bounds)
        sql_where = " AND ".join(lwhere)
        try:
            total = int(conn.execute("SELECT count(*) FROM attachments a WHERE " + sql_where,
                                     largs).fetchone()[0])
            rows = conn.execute(
                "SELECT " + sel + ", c.display_name AS chat_name FROM attachments a"
                " LEFT JOIN chats c ON c.chat_id = a.chat_id WHERE " + sql_where +
                # No COALESCE(): it defeats attachments_time_idx and turns the first
                # gallery page into a 169k-row temp B-tree sort (4 s cold). NULL
                # msg_time still sorts last in DESC, same as COALESCE(...,0).
                " ORDER BY a.msg_time DESC, a.attachment_id DESC LIMIT ? OFFSET ?",
                largs + [limit, (page - 1) * limit]).fetchall()
        except sqlite3.Error as exc:
            raise ValueError("附件查询失败：%s" % exc) from exc
        items = []
        for r in rows:
            d = attachment_item(r, r["chat_name"])
            items.append(d)
        chat_name = "未归属附件" if chat == "__unassigned__" else (
            self._one("SELECT display_name FROM chats WHERE chat_id = ?", chat, default=None)
            if chat else "全部附件")
        pages = max(1, (total + limit - 1) // limit) if total else 1
        return {
            "api_version": API_VERSION, "chat_id": chat or None,
            "chat_name": chat_name or chat, "kind": kind, "month": month or None,
            "page": page, "limit": limit, "total": total, "pages": pages,
            "counts": counts, "months": months, "items": items,
            "stats_included": include_stats,
            "took_ms": int((time.time() - t0) * 1000),
        }

    # -- attachment -------------------------------------------------------
    def attachment(self, aid: int, as_mode: str = "inline", meta: bool = False) -> dict:
        row = self._conn().execute("SELECT * FROM attachments WHERE attachment_id = ?", (int(aid),)).fetchone()
        if row is None:
            return {"status": 404, "json": {"error": "not_found", "message": "没有这个附件"}}
        data = dict(row)
        if meta:
            data["chat_name"] = self._one("SELECT display_name FROM chats WHERE chat_id = ?",
                                          data.get("chat_id"), default=None)
            return {"status": 200, "json": attachment_json(data)}
        if as_mode == "thumb":
            # thumb_path is relative to the data dir that holds assets.db
            tp = data.get("thumb_path")
            thumb = resolve_within(self.db_path.parent, tp) if tp else None
            if thumb is not None:
                return {"status": 200, "path": thumb,
                        "content_type": thumb_mime(thumb), "filename": thumb.name}
            if str(data.get("kind") or "") not in ("image", "thumb"):
                return {"status": 404, "json": {"error": "thumb_unavailable",
                                                "message": "该附件还没有生成缩略图"}}
            # a plain image can stand in for its own thumbnail
        state = str(data.get("decrypt_state") or "n/a")
        if state == "v2_locked" and as_mode != "download":
            decoded_file = None
            rel = data.get("decoded_path")
            if rel:
                decoded_file = resolve_within(self.db_path.parent, rel)
            if decoded_file is None and data.get("sha256") and data.get("abs_path"):
                # On-demand decode (cached under data/decoded, metadata updated best-effort)
                try:
                    from .wxmedia import MediaDecoder, update_decoded_row
                    info = MediaDecoder(self.cfg, self.db_path).decode_file(
                        data["abs_path"], data["sha256"])
                    update_decoded_row(self.db_path, aid, info)
                    decoded_rel = info["rel_path"]
                except Exception as exc:  # noqa: BLE001
                    return {"status": 409, "json": {
                        "error": "v2_locked",
                        "message": "该图片暂未解密：%s；as=download 可取回加密源文件" % str(exc)[:160]}}
                decoded_file = resolve_within(self.db_path.parent, decoded_rel)
            elif decoded_file is None and rel:
                return {"status": 404, "json": {"error": "decoded_missing",
                                                "message": "解码缓存缺失，会在后续同步中重建"}}
            if decoded_file is not None:
                ctype = mimetypes.guess_type(decoded_file.name)[0] or "image/jpeg"
                return {"status": 200, "path": decoded_file, "content_type": ctype,
                        "filename": data.get("file_name") or decoded_file.name}
            return {"status": 409, "json": {"error": "v2_locked",
                                            "message": "该文件是微信 V2 加密，无法离线解密；as=download 可取回加密源文件"}}
        if state == "truncated":
            return {"status": 416, "json": {"error": "truncated",
                                            "message": "该文件在导出时被截断，无法完整预览"}}
        if as_mode == "text":
            if not self._has("file_texts"):
                return {"status": 404, "json": {"error": "text_unavailable", "message": "还没有抽取正文"}}
            ft = self._conn().execute(
                "SELECT text, chars, pages, truncated, extractor FROM file_texts WHERE attachment_id = ?",
                (int(aid),)).fetchone()
            if ft is None or not str(ft["text"] or "").strip():
                return {"status": 404, "json": {"error": "text_unavailable",
                                                "message": "该附件还没有可用的正文（可能需要 wca extract）"}}
            body = str(ft["text"])
            if len(body) > 4_000_000:
                body = body[:4_000_000] + "\n…（已截断）"
            return {"status": 200, "text": body,
                    "headers": {"X-Extractor": str(ft["extractor"] or ""),
                                "X-Chars": str(ft["chars"] or 0)}}
        path = Path(str(data.get("abs_path") or ""))
        if not path.is_file():
            return {"status": 404, "json": {"error": "file_missing", "message": "磁盘上找不到该附件文件"}}
        return {"status": 200, "path": path,
                "content_type": ("application/octet-stream" if state == "v2_locked"
                                 else mime_for(data.get("ext"), data.get("kind"), state)),
                "filename": data.get("file_name") or path.name}


def _type_clause(label: str) -> tuple[str, list[Any]]:
    raw = str(label or "").strip().lower()
    if raw.isdigit():
        return "m.base_type = ?", [int(raw)]
    return {
        "text": ("m.base_type = 1", []),
        "image": ("m.base_type = 3", []),
        "voice": ("m.base_type = 34", []),
        "video": ("m.base_type = 43", []),
        "sticker": ("m.base_type = 47", []),
        "emoji": ("m.base_type = 47", []),
        "file": ("m.base_type = 49 AND m.appmsg_type = 6", []),
        "link": ("m.base_type = 49 AND m.appmsg_type = 5", []),
        "app": ("m.base_type = 49", []),
        "system": ("m.base_type = 10000", []),
        "other": ("m.base_type NOT IN (1, 3, 34, 43, 47, 49, 10000)", []),
    }.get(raw, ("1 = 1", []))


def _settings_home() -> Path:
    raw = (os.environ.get("TREEMOIR_HOME") or os.environ.get("WECHAT_INDEX_HOME") or "").strip()
    if raw:
        return Path(raw).expanduser()
    support = Path.home() / "Library" / "Application Support"
    for name in ("Treemoir", "WeChatIndex"):
        cand = support / name
        if any((cand / n).exists() for n in ("runtime.json", "config.toml", "paths.json")):
            return cand
    return support / "Treemoir"


def _mcp_command_path() -> str:
    env_cmd = (os.environ.get("TREEMOIR_MCP_COMMAND") or os.environ.get("WCA_MCP_COMMAND") or "").strip()
    try:
        broot = _bundle_root()
    except Exception:  # noqa: BLE001
        broot = REPO_ROOT
    cands = [
        env_cmd,
        str(broot / "bin" / "wechat-index-mcp"),
        str(broot / "engine" / "bin" / "wechat-index-mcp"),
        str(broot / "engine" / "launchers" / "wechat-index-mcp"),
        "/Applications/Treemoir.app/Contents/Resources/bin/wechat-index-mcp",
        str(broot / "dist" / "Treemoir.app" / "Contents" / "Resources" / "bin" / "wechat-index-mcp"),
    ]
    for c in cands:
        if c and Path(c).is_file():
            return c
    return cands[4]


def _settings_status() -> dict[str, Any]:
    """Safe snapshot for /settings: never includes the runtime auth token."""
    home = _settings_home()
    rt: dict[str, Any] = {}
    try:
        rt = json.loads((home / "runtime.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        rt = {}
    if not isinstance(rt, dict):
        rt = {}

    def svc(name: str) -> dict[str, Any]:
        d = rt.get(name) if isinstance(rt.get(name), dict) else {}
        return {"status": d.get("status") or "unknown", "pid": d.get("pid"), "error": d.get("error")}

    setup = rt.get("setup") if isinstance(rt.get("setup"), dict) else {}
    version_info = rt.get("wechatVersion") if isinstance(rt.get("wechatVersion"), dict) else (setup.get("wechatVersion") if isinstance(setup.get("wechatVersion"), dict) else {})
    index = rt.get("index") if isinstance(rt.get("index"), dict) else {}
    push_info = ((rt.get("push") or {}).get("info") if isinstance(rt.get("push"), dict) else None) or {}
    if not isinstance(push_info, dict):
        push_info = {}
    media_rt = rt.get("media") if isinstance(rt.get("media"), dict) else {}
    progress = media_rt.get("progress") if isinstance(media_rt.get("progress"), dict) else None
    if not isinstance(progress, dict):
        try:
            rawp = json.loads((home / "media_progress.json").read_text(encoding="utf-8"))
            progress = rawp if isinstance(rawp, dict) else {}
        except Exception:  # noqa: BLE001
            progress = {}
    data_dir = home / "data"
    logs_dir = home / "logs"
    mcp_cmd = _mcp_command_path()
    mcp_config = {"mcpServers": {"treemoir": {"command": mcp_cmd}}}
    cov = {}
    try:
        cov = json.loads((home / "coverage.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        cov = {}
    if not isinstance(cov, dict):
        cov = {}
    return {
        "ok": True,
        "version": __version__,
        "home": str(home),
        "data_dir": str(data_dir if data_dir.is_dir() else home),
        "logs_dir": str(logs_dir if logs_dir.is_dir() else home),
        "config_path": str(Path(setup.get("configPath") or (home / "config.toml"))),
        "ready": bool(rt.get("ready")),
        "started_at": rt.get("startedAt") or "",
        "updated_at": rt.get("updatedAt") or "",
        "port": rt.get("port"),
        "services": {k: svc(k) for k in ("web", "watch", "search", "push", "media", "embed")},
        "setup": {
            "error": setup.get("error"),
            "tcc_denied": bool(setup.get("tccDenied")),
            "assets_exists": bool(setup.get("assetsExists")),
            "wechat": {
                "detected": bool(version_info.get("detected")),
                "version": version_info.get("version") or "",
                "build": version_info.get("build") or "",
                "supported": bool(version_info.get("supported")),
                "status": version_info.get("status") or "",
                "message": version_info.get("message") or "",
            },
        },
        "index": {
            "messages_total": int(index.get("messagesTotal") or 0),
            "coverage_pct": index.get("coveragePct"),
            "chunks": index.get("chunks") or 0,
            "pending": index.get("pending"),
            "updated_at": index.get("updatedAt") or "",
            "last_cycle_at": index.get("lastCycleAt"),
            "last_error": index.get("lastError"),
            "watch_errors": index.get("watchErrors") or 0,
        },
        "push": {
            "status": ((rt.get("push") or {}).get("status") if isinstance(rt.get("push"), dict) else "") or "unknown",
            "next_run_text": push_info.get("nextRunText") or "",
            "enabled_tasks": push_info.get("enabledTasks"),
            "current_task_id": push_info.get("currentTaskId"),
            "current_task_name": push_info.get("currentTaskName") or "",
            "last_error": push_info.get("lastError"),
        },
        "media": {
            "status": media_rt.get("status") or "idle",
            "phase": progress.get("phase") or "done",
            "v2_decoded": progress.get("v2_decoded"),
            "v2_total": progress.get("v2_total"),
            "ocr_done": progress.get("ocr_done"),
            "ocr_total": progress.get("ocr_total"),
            "updated_at": progress.get("updatedAt") or "",
        },
        "mcp": {"command": mcp_cmd, "config": mcp_config, "config_json": json.dumps(mcp_config, ensure_ascii=False, indent=2)},
    }


def _open_settings_folder(target: str) -> None:
    home = _settings_home()
    if target == "logs":
        p = home / "logs"
    elif target == "data":
        p = home / "data" if (home / "data").is_dir() else home
    elif target == "home":
        p = home
    else:
        raise ValueError("未知的目录类型")
    if not p.exists():
        raise ValueError("目录不存在：%s" % p)
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        webbrowser.open(p.as_uri())


# --------------------------------------------------------------------------- V4 welcome / onboarding
def _onboarding_path(home: Path | None = None) -> Path:
    return (home or _settings_home()) / "onboarding.json"


def _read_onboarding(home: Path | None = None) -> dict[str, Any]:
    try:
        raw = json.loads(_onboarding_path(home).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {
                "done": bool(raw.get("done")),
                "skipped": bool(raw.get("skipped")),
                "via": str(raw.get("via") or ""),
                "completedAt": str(raw.get("completedAt") or ""),
                "version": str(raw.get("version") or ""),
            }
    except Exception:  # noqa: BLE001
        pass
    return {"done": False, "skipped": False, "via": "", "completedAt": "", "version": ""}


def _write_onboarding(payload: dict[str, Any], home: Path | None = None) -> dict[str, Any]:
    base = home or _settings_home()
    state = {
        "done": True,
        "skipped": bool(payload.get("skipped")),
        "via": str(payload.get("via") or "wizard")[:40],
        "completedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "version": __version__,
    }
    path = _onboarding_path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = __import__("tempfile").mkstemp(prefix=".onboarding.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
    return state


def _bundle_root() -> Path:
    for p in [APP_DIR, *APP_DIR.parents]:
        try:
            if (p / "engine" / "appsupport").is_dir() and (p / "runtime").exists():
                return p
            if (p / "bin" / "wxidx-ocr").is_file() and (p / "engine" / "src").is_dir():
                return p
        except OSError:
            continue
    for p in [APP_DIR, *APP_DIR.parents]:
        if (p / "engine" / "appsupport").is_dir():
            return p
    return APP_DIR


def _find_component(root: Path, *rels: str) -> str | None:
    for rel in rels:
        p = root / rel
        if p.exists():
            return str(p)
    return None


def _keychain_key_status(home: Path, service: str, account: str) -> dict[str, Any]:
    """Check whether the account's master key exists in Keychain. Never returns key material.

    Read order: new Treemoir service first, then runtime-configured legacy services
    (paths.json keychainService / TREEMOIR_LEGACY_KEYCHAIN_SERVICE[S]). A legacy hit
    is copied into the new service when possible; the old item is always kept.
    """
    base: dict[str, Any] = {"service": service, "account": account, "has_key": False}
    if not account or sys.platform != "darwin":
        return base
    configured: str | None = None
    try:
        cfg = json.loads((Path(home) / "paths.json").read_text(encoding="utf-8"))
        if isinstance(cfg, dict) and cfg.get("keychainService"):
            configured = str(cfg.get("keychainService")).strip()
    except Exception:  # noqa: BLE001
        configured = None
    candidates = [service]
    legacy: list[str] = []
    for env_key in ("TREEMOIR_LEGACY_KEYCHAIN_SERVICES", "TREEMOIR_LEGACY_KEYCHAIN_SERVICE"):
        for part in (os.environ.get(env_key) or "").split(","):
            part = part.strip()
            if part:
                legacy.append(part)
    if configured:
        legacy.append(configured)
    for name in legacy:
        if name and name != service and name not in candidates:
            candidates.append(name)
    for cand in candidates:
        try:
            r = subprocess.run(
                ["/usr/bin/security", "find-generic-password", "-s", cand,
                 "-a", "wechat-account:%s" % account, "-w"],
                capture_output=True, text=True, timeout=2.5,
            )
        except Exception:  # noqa: BLE001
            continue
        if r.returncode != 0:
            continue
        raw = (r.stdout or "").strip()
        try:
            obj = json.loads(raw)
            master = str(obj.get("master") or "").strip().lower().removeprefix("0x")
            if len(master) != 64 or not all(c in "0123456789abcdef" for c in master):
                continue
        except Exception:  # noqa: BLE001
            continue
        base["has_key"] = True
        base["service"] = cand
        if cand != service:
            try:
                wr = subprocess.run(
                    ["/usr/bin/security", "add-generic-password", "-U", "-s", service,
                     "-a", "wechat-account:%s" % account, "-w", raw],
                    capture_output=True, text=True, timeout=2.5,
                )
                if wr.returncode == 0:
                    base["migrated_to"] = service
            except Exception:  # noqa: BLE001
                pass
        return base
    return base


def _db_file_counts(home: Path) -> tuple[int | None, int | None]:
    chats: int | None = None
    people: int | None = None
    try:
        db = home / "data" / "assets.db"
        if db.is_file():
            conn = sqlite3.connect("file:" + str(db) + "?mode=ro", uri=True, timeout=1.0)
            try:
                chats = int(conn.execute("SELECT count(*) FROM chats WHERE msg_count > 0").fetchone()[0])
            finally:
                conn.close()
    except Exception:  # noqa: BLE001
        chats = None
    try:
        pdb = home / "people" / "people.sqlite"
        if pdb.is_file():
            conn = sqlite3.connect("file:" + str(pdb) + "?mode=ro", uri=True, timeout=1.0)
            try:
                people = int(conn.execute("SELECT count(*) FROM persons").fetchone()[0])
            finally:
                conn.close()
    except Exception:  # noqa: BLE001
        people = None
    return chats, people


def _welcome_status() -> dict[str, Any]:
    """Single source of truth for the first-run wizard and the settings health summary.

    Everything here is derived from real runtime/setup/filesystem state; no demo or
    fabricated progress. Read-only (only Keychain lookups use `security find-...`).
    """
    home = _settings_home()
    rt: dict[str, Any] = {}
    try:
        raw = json.loads((home / "runtime.json").read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            rt = raw
    except Exception:  # noqa: BLE001
        pass
    setup = rt.get("setup") if isinstance(rt.get("setup"), dict) else {}
    wechat_raw = rt.get("wechatVersion") if isinstance(rt.get("wechatVersion"), dict) else (
        setup.get("wechatVersion") if isinstance(setup.get("wechatVersion"), dict) else {})
    index = rt.get("index") if isinstance(rt.get("index"), dict) else {}
    media = rt.get("media") if isinstance(rt.get("media"), dict) else {}
    progress = media.get("progress") if isinstance(media.get("progress"), dict) else {}
    svcs = rt.get("services") if isinstance(rt.get("services"), dict) else {}
    svc_status = {
        "web": ((rt.get("web") or {}).get("status") if isinstance(rt.get("web"), dict) else None) or "unknown",
        "watch": ((rt.get("watch") or {}).get("status") if isinstance(rt.get("watch"), dict) else None) or "unknown",
        "search": ((rt.get("search") or {}).get("status") if isinstance(rt.get("search"), dict) else None) or "unknown",
        "searchvec": ((rt.get("vectorSearch") or {}).get("status") if isinstance(rt.get("vectorSearch"), dict) else None) or "unknown",
        "push": ((rt.get("push") or {}).get("status") if isinstance(rt.get("push"), dict) else None) or "unknown",
    }
    paths_cfg: dict[str, Any] = {}
    try:
        cfg_paths = json.loads((home / "paths.json").read_text(encoding="utf-8"))
        if isinstance(cfg_paths, dict):
            paths_cfg = cfg_paths
    except Exception:  # noqa: BLE001
        pass
    accounts = setup.get("accounts") if isinstance(setup.get("accounts"), list) else (
        paths_cfg.get("accounts") if isinstance(paths_cfg.get("accounts"), list) else [])
    account_id = str(setup.get("accountId") or paths_cfg.get("accountId") or "")
    service = (os.environ.get("TREEMOIR_KEYCHAIN_SERVICE") or "com.treemoir.keys").strip() or "com.treemoir.keys"
    assets_exists = bool(setup.get("assetsExists")) or (home / "data" / "assets.db").is_file()
    messages_total = int(index.get("messagesTotal") or 0)
    coverage_pct = index.get("coveragePct")
    pending = index.get("pending")
    chunks = int(index.get("chunks") or 0)
    chats_count, people_count = _db_file_counts(home)
    has_data = messages_total > 0 or bool(chats_count)

    # --- checks (shared by wizard step 2 and settings health summary)
    wechat_detected = bool(wechat_raw.get("detected"))
    wechat_supported = bool(wechat_raw.get("supported"))
    wv = str(wechat_raw.get("version") or "")
    wv_display = wv[3:].strip() if wv.startswith("微信 ") else wv
    wv_status = str(wechat_raw.get("status") or "")
    if wechat_detected and wechat_supported:
        wechat_check = {
            "id": "wechat", "title": "微信", "status": "ok",
            "label": "%s · 已验证" % (wv_display or "已安装"),
            "detail": "已安装且版本已验证，可以只读读取聊天记录。",
        }
    elif wechat_detected:
        msg = str(wechat_raw.get("message") or ("微信 %s 尚未验证" % (wv_display or "")))
        wechat_check = {
            "id": "wechat", "title": "微信", "status": "action",
            "label": "微信 %s · 尚未验证" % (wv_display or "未知版本"),
            "detail": msg + " 当前版本未验证，自动同步会暂停；已有记录仍可按原文搜索。可以更新Treemoir或手动导入密钥。",
            "action": "none",
        }
    else:
        wechat_check = {
            "id": "wechat", "title": "微信", "status": "action",
            "label": "未检测到微信" if wv_status in ("not_installed", "") else "微信检测失败",
            "detail": ("请先在这台 Mac 上安装并登录微信，装好后点“重新检查”。"
                       if wv_status in ("not_installed", "") else "微信检测失败，请确认微信已正常安装，然后点“重新检查”。"),
            "action": "none",
        }

    tcc_denied = bool(setup.get("tccDenied"))
    data_root_exists = bool(setup.get("dataRootExists"))
    setup_error = str(setup.get("error") or "")
    if tcc_denied or setup_error == "DATA_ACCESS_DENIED":
        permission_check = {
            "id": "permission", "title": "微信数据访问权限", "status": "action",
            "label": "需要开启“完全磁盘访问权限”",
            "detail": "macOS 需要打开这项权限，Treemoir才读得到微信的数据文件。在 系统设置 → 隐私与安全性 → 完全磁盘访问权限 里打开“Treemoir”，再点“重新检查”。已有数据不会受影响。",
            "action": "open_permission",
        }
    elif not wechat_detected and not has_data:
        permission_check = {
            "id": "permission", "title": "微信数据访问权限", "status": "skip",
            "label": "装好微信并登录后再检查",
            "detail": "装好微信并登录后，再回来点“重新检查”；已有本地记录不受影响。",
            "action": "none",
        }
    elif not data_root_exists:
        permission_check = {
            "id": "permission", "title": "微信数据访问权限", "status": "action" if not has_data else "skip",
            "label": "没有找到微信数据目录" if not has_data else "微信现在没在线（已有记录可搜索）",
            "detail": "确认这台 Mac 安装并登录过微信；如果已经装好，请检查 系统设置 → 隐私与安全性 → 完全磁盘访问权限。已有索引仍可使用。",
            "action": "open_permission",
        }
    elif setup_error == "NO_ACCOUNTS" and not accounts and not has_data:
        permission_check = {
            "id": "permission", "title": "微信数据访问权限", "status": "action",
            "label": "还没找到微信账号",
            "detail": "请在电脑上登录微信，登录后点“重新检查”。",
            "action": "none",
        }
    elif setup_error == "NO_ACCOUNTS" and has_data:
        permission_check = {
            "id": "permission", "title": "微信数据访问权限", "status": "ok",
            "label": "已有本地聊天记录",
            "detail": "微信现在没在线，已有记录可以正常搜索；登录微信后会自动继续同步。",
        }
    elif setup_error and has_data:
        permission_check = {
            "id": "permission", "title": "微信数据访问权限", "status": "ok",
            "label": "已有本地聊天记录（可正常搜索）",
            "detail": "已有本地聊天记录，可以直接搜索；微信在线后会自动继续同步新消息。",
        }
    elif setup_error:
        permission_check = {
            "id": "permission", "title": "微信数据访问权限", "status": "action",
            "label": "读取微信数据目录失败",
            "detail": "请确认已安装并登录微信，并检查 系统设置 → 隐私与安全性 → 完全磁盘访问权限 后点“重新检查”。",
            "action": "open_permission",
        }
    else:
        permission_check = {
            "id": "permission", "title": "微信数据访问权限", "status": "ok",
            "label": "已能读取微信数据（只读）",
            "detail": "可以只读访问微信数据目录；不会改动微信里的聊天。",
        }

    key_info = _keychain_key_status(home, service, account_id)
    if not account_id:
        key_check = {
            "id": "key", "title": "主密钥", "status": "skip",
            "label": "还没有可检查的微信账号",
            "detail": "登录微信并检测到账号后，可以导入主密钥；也可以先用已有索引或空状态体验。",
            "action": "none",
        }
    elif key_info.get("has_key"):
        key_check = {
            "id": "key", "title": "主密钥", "status": "ok",
            "label": "已在系统钥匙串",
            "detail": "读取新消息所需的主密钥已保存在本机钥匙串，不会写入日志或显示。",
        }
    else:
        key_check = {
            "id": "key", "title": "主密钥", "status": "action",
            "label": "缺少主密钥",
            "detail": "读取新消息需要主密钥。可以在终端运行Treemoir自带的导入命令，或从旧 Mac 迁移；没有密钥也可以先用已有索引。",
            "action": "import_key",
        }

    broot = _bundle_root()
    comp_search = _find_component(broot, "bin/wxidx-search", "engine/bin/wxidx-search")
    comp_ocr = _find_component(broot, "bin/wxidx-ocr", "engine/bin/wxidx-ocr")
    comp_model = _find_component(
        broot,
        "engine/models/bge-small-zh-v1.5-int8/model_optimized.onnx",
        "data/models/bge-small-zh-v1.5-int8/model_optimized.onnx",
    )
    comp_refresh = _find_component(broot, "engine/refresh/wechat-refresh")
    missing = [name for name, p in (("搜索组件", comp_search), ("图片文字识别组件", comp_ocr),
                                    ("本机模型", comp_model), ("同步组件", comp_refresh)) if not p]
    if missing:
        comp_check = {
            "id": "components", "title": "运行组件", "status": "action",
            "label": "运行组件不完整",
            "detail": "缺少：" + "、".join(missing) + "。请重新安装完整的“Treemoir”应用。",
            "action": "none",
        }
    else:
        comp_check = {
            "id": "components", "title": "运行组件", "status": "ok",
            "label": "搜索、图片文字识别、本机模型与同步组件都已就绪",
            "detail": "都随应用一起装好，不需要另外安装其他软件。",
        }

    if messages_total > 0:
        pct_txt = ("，智能搜索覆盖 %d%%" % round(float(coverage_pct))) if isinstance(coverage_pct, (int, float)) else ""
        index_check = {
            "id": "index", "title": "聊天记录", "status": "ok",
            "label": "已收好 %s 条聊天记录" % format(messages_total, ","),
            "detail": "新消息会自动跟进%s。" % pct_txt,
        }
    else:
        index_check = {
            "id": "index", "title": "聊天记录", "status": "action" if (
                not tcc_denied and not setup_error and accounts and wechat_supported) else "skip",
            "label": "还没有可以搜索的聊天记录",
            "detail": "第一次整理需要从微信只读解密并建立索引；完成后就能按原文和意思搜索。",
            "action": "none",
        }
    checks = [wechat_check, permission_check, key_check, comp_check, index_check]

    # --- stage for step 3 (organize)
    watching = svc_status.get("watch") == "running"
    if messages_total > 0:
        if (pending and int(pending) > 0) or progress.get("phase") in ("decode", "ocr"):
            stage = {
                "code": "organizing",
                "label": "聊天记录已经在了，正在继续整理新内容",
                "detail": "可以先去忙别的，不用守着这个窗口；已有记录现在就能搜索。",
            }
        else:
            stage = {
                "code": "ready",
                "label": "聊天记录已经整理好了",
                "detail": "以后有新消息会自动跟进，不用再做设置。",
            }
    elif tcc_denied or setup_error == "DATA_ACCESS_DENIED":
        stage = {
            "code": "blocked",
            "label": "还没有读到微信的聊天文件",
            "detail": "需要打开“完全磁盘访问权限”，Treemoir才读得到它们。已有数据不会受影响。",
            "action": "open_permission",
        }
    elif not wechat_detected or not wechat_supported:
        stage = {
            "code": "blocked",
            "label": "还没检测到可用的微信",
            "detail": "请确认已安装并登录微信；当前版本未验证时，自动同步会暂停。装好后点“重新检查”。",
            "action": "recheck",
        }
    elif (not accounts and not has_data) or (setup_error == "NO_DATA_ROOT"):
        stage = {
            "code": "waiting_wechat",
            "label": "还没找到微信账号",
            "detail": "在电脑上登录微信后点“重新检查”，检测到账号后会自动继续。",
            "action": "recheck",
        }
    else:
        stage = {
            "code": "organizing",
            "label": "正在整理你的聊天记录",
            "detail": "第一次会久一点，通常几分钟。可以先去忙别的，不用守着这个窗口；整理会在后台继续。",
        }

    onboarding = _read_onboarding(home)
    try:
        status_snapshot = _settings_status()
        mcp = status_snapshot.get("mcp") or {}
    except Exception:  # noqa: BLE001
        mcp = {}
    return {
        "ok": True,
        "version": __version__,
        "home": str(home),
        "onboarding": onboarding,
        "checks": checks,
        "stage": stage,
        "index": {
            "messages_total": messages_total,
            "coverage_pct": coverage_pct,
            "chunks": chunks,
            "pending": pending,
            "chat_count": chats_count,
            "people_count": people_count,
            "services": svc_status,
            "media_phase": str(progress.get("phase") or ""),
            "media_ocr_done": progress.get("ocr_done"),
            "media_ocr_total": progress.get("ocr_total"),
        },
        "setup": {
            "error": setup_error or None,
            "tcc_denied": tcc_denied,
            "data_root_exists": data_root_exists,
            "assets_exists": assets_exists,
            "account_id": account_id,
            "accounts": accounts,
        },
        "permission": {
            "status": "action" if permission_check.get("status") == "action" else "ok",
            "tcc_denied": tcc_denied,
            "data_root_exists": data_root_exists,
        },
        "key": {
            "status": "ready" if key_info.get("has_key") else ("missing" if account_id else "skip"),
            "has_key": bool(key_info.get("has_key")),
            "account": account_id,
            "service": service,
            "import_cmd": (
                str(_bundle_root() / "bin" / "wechat-index-key-import")
                if sys.platform == "darwin" and (_bundle_root() / "bin" / "wechat-index-key-import").is_file()
                else ("/Applications/Treemoir.app/Contents/Resources/bin/wechat-index-key-import"
                      if sys.platform == "darwin" else "wechat-index-key-import")),
        },
        "wechat": {
            "detected": wechat_detected,
            "version": wv,
            "build": str(wechat_raw.get("build") or ""),
            "status": wv_status,
            "supported": wechat_supported,
            "message": str(wechat_raw.get("message") or ""),
            "guidance": str(wechat_raw.get("guidance") or ""),
        },
        "mcp": mcp,
        "links": {"settings": "/settings", "search": "/"},
    }


def _trigger_supervisor_flag(home: Path, name: str, wait_s: float = 2.5) -> bool:
    """Ask the running supervisor to handle a small control flag; wait until consumed."""
    flag = home / name
    try:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(datetime.now().astimezone().isoformat(timespec="seconds"), encoding="utf-8")
        try:
            os.chmod(flag, 0o600)
        except OSError:
            pass
    except OSError:
        return False
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if not flag.exists():
            return True
        time.sleep(0.12)
    return False


def _open_permission_settings() -> bool:
    if sys.platform != "darwin":
        return False
    candidates = [
        "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_AllFiles",
        "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles",
    ]
    for raw in candidates:
        try:
            r = subprocess.run(["open", raw], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
            if r.returncode == 0:
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


# --------------------------------------------------------------------------- HTTP layer
# V6 is a native-only app: no legacy HTML/CSS/JS/cytoscape assets are shipped or routed.
STATIC_ROUTES: dict[str, tuple[str, str]] = {}



def _accepts_gzip(header: str | None) -> bool:
    if not header:
        return False
    for part in header.split(","):
        bits = [b.strip() for b in part.split(";")]
        name = bits[0].lower()
        if name not in ("gzip", "*"):
            continue
        q = 1.0
        for b in bits[1:]:
            if b.lower().startswith("q="):
                try:
                    q = float(b[2:])
                except ValueError:
                    q = 0.0
        if q > 0:
            return True
    return False


def _load_static_asset(file_path: Path) -> tuple[bytes, bytes | None, str] | None:
    """Read + gzip + ETag a static file once per (mtime, size)."""
    try:
        st = file_path.stat()
    except OSError:
        return None
    key = str(file_path)
    with _STATIC_CACHE_LOCK:
        hit = _STATIC_CACHE.get(key)
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            return hit[2], hit[3], hit[4]
    try:
        raw = file_path.read_bytes()
    except OSError:
        return None
    etag = '"' + hashlib.sha1(raw).hexdigest()[:16] + '"'
    suffix = file_path.suffix.lower()
    gz = None
    if len(raw) >= GZIP_MIN_BYTES and suffix in (".html", ".css", ".js", ".svg", ".json", ".txt"):
        try:
            gz = gzip.compress(raw, compresslevel=6)
        except Exception:
            gz = None
        if gz is not None and len(gz) >= len(raw):
            gz = None
    with _STATIC_CACHE_LOCK:
        if len(_STATIC_CACHE) > 256:
            _STATIC_CACHE.clear()
        _STATIC_CACHE[key] = (st.st_mtime_ns, st.st_size, raw, gz, etag)
    return raw, gz, etag


class WebHandler(BaseHTTPRequestHandler):
    server_version = "wca-web/" + __version__
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def log_request(self, code: Any = "-", size: Any = "-") -> None:
        self._status = code

    @property
    def backend(self) -> Any:
        return self.server.backend                     # type: ignore[attr-defined]

    def do_GET(self) -> None:                          # noqa: N802
        self._dispatch("GET")

    def do_HEAD(self) -> None:                         # noqa: N802
        self._dispatch("HEAD")

    def do_POST(self) -> None:                         # noqa: N802
        self._dispatch("POST")

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > 512 * 1024:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length)
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ValueError("请求体不是合法 JSON")
        if not isinstance(obj, dict):
            raise ValueError("请求体需要是 JSON 对象")
        return obj

    def _host_allowed(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        port = int(self.server.server_address[1])
        return host in {
            "127.0.0.1:%d" % port,
            "localhost:%d" % port,
            "[::1]:%d" % port,
        }

    def _cookie_ok(self) -> bool:
        cookies: dict[str, str] = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            if "=" in part:
                key, value = part.split("=", 1)
                cookies[key.strip()] = value.strip()
        supplied = cookies.get(AUTH_COOKIE, "")
        return bool(supplied) and hmac.compare_digest(supplied, _auth_cookie_value())

    def _native_token_ok(self) -> bool:
        """Header auth for the native Treemoir client (v6+).

        Accepts `Authorization: Bearer <token>` or `X-WCA-Token: <token>`.
        Only honoured for /api/* requests; static web pages/JS still require the
        HttpOnly cookie so the raw runtime token is never handed to web content.
        Web cookie/token flows are unchanged and coexist with this path.
        """
        if not AUTH_TOKEN:
            return False
        supplied = (self.headers.get("X-WCA-Token") or "").strip()
        if not supplied:
            auth = (self.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                supplied = auth[7:].strip()
        return bool(supplied) and hmac.compare_digest(supplied, AUTH_TOKEN)

    def _dispatch(self, method: str) -> None:
        started = time.time()
        self._status = 200
        try:
            parts = urlsplit(self.path)
            path = unquote(parts.path)
            params = {k: v[-1] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
            native_api = path.startswith("/api/") and self._native_token_ok()
            if AUTH_TOKEN:
                if not self._host_allowed():
                    return self._json(403, {"error": "forbidden_host",
                                            "message": "请求 Host 未被允许"})
                if not native_api:
                    supplied_token = params.get("token")
                    if supplied_token is not None and hmac.compare_digest(supplied_token, AUTH_TOKEN):
                        cookie = "%s=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000" % (
                            AUTH_COOKIE, _auth_cookie_value())
                        body = b""
                        next_path = params.get("next") or ("/push" if path in ("/push", "/push.html") else ("/settings" if path in ("/settings", "/settings.html") else ("/welcome" if path in ("/welcome", "/welcome.html") else "/")))
                        if next_path in ("/welcome", "/welcome.html") and path in ("/welcome", "/welcome.html"):
                            step = str(params.get("step") or "").strip().lower()
                            next_path = "/welcome" + (("?step=" + step) if step in ("welcome", "check", "organize", "done") else "")
                        elif next_path not in ("/", "/push", "/push.html", "/people", "/people.html", "/settings", "/settings.html"):
                            next_path = "/"
                        self._status = 302
                        self.send_response(302)
                        self.send_header("Location", next_path)
                        self.send_header("Set-Cookie", cookie)
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Content-Length", "0")
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.send_header("X-Frame-Options", "DENY")
                        self.send_header("Referrer-Policy", "no-referrer")
                        self.end_headers()
                        return
                    if not self._cookie_ok():
                        if path.startswith("/api/"):
                            return self._json(401, {"error": "unauthenticated",
                                                    "message": "请从 Treemoir 原生应用重新打开查询界面"})
                        return self._bytes(401, _auth_login_page(), "text/html; charset=utf-8",
                                           {"Cache-Control": "no-store"}, method=method)
            body: dict[str, Any] | None = None
            if method == "POST":
                if AUTH_TOKEN and not native_api:
                    if (self.headers.get("X-WCA-Request") or "").strip() != "1":
                        return self._json(403, {"error": "csrf_rejected", "message": "缺少请求标记"})
                    origin = (self.headers.get("Origin") or "").strip()
                    if origin:
                        port = int(self.server.server_address[1])
                        if origin not in {"http://127.0.0.1:%d" % port, "http://localhost:%d" % port}:
                            return self._json(403, {"error": "forbidden_origin", "message": "请求来源未被允许"})
                try:
                    body = self._read_json()
                except ValueError as exc:
                    return self._json(400, {"error": "bad_request", "message": str(exc)})
            if path.startswith("/api/"):
                self._api(path, params, method, body)
            else:
                self._static(path, method)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:                       # pragma: no cover - defensive
            traceback.print_exc()
            try:
                self._json(500, {"error": "internal", "message": "服务端异常：%s" % exc})
            except Exception:
                pass
        finally:
            print("[web] %s %-46s %s %5dms" % (time.strftime("%H:%M:%S"), self.path[:46],
                                               self._status, int((time.time() - started) * 1000)),
                  flush=True)

    # -- routes -----------------------------------------------------------
    def _api(self, path: str, params: Mapping[str, str], method: str, body: Mapping[str, Any] | None = None) -> None:
        if path == "/api/health":
            return self._json(200, self.backend.health())
        if path == "/api/settings/status":
            return self._json(200, _settings_status())
        if path == "/api/settings/open":
            if method != "POST":
                return self._json(405, {"error": "method_not_allowed", "message": "请使用 POST"})
            target = str((body or {}).get("target") or "").strip()
            try:
                _open_settings_folder(target)
            except ValueError as exc:
                return self._json(400, {"error": "bad_request", "message": str(exc)})
            return self._json(200, {"ok": True, "target": target})
        if path == "/api/welcome":
            return self._json(200, _welcome_status())
        if path == "/api/welcome/recheck":
            if method != "POST":
                return self._json(405, {"error": "method_not_allowed", "message": "请使用 POST"})
            _trigger_supervisor_flag(_settings_home(), ".recheck", wait_s=2.5)
            return self._json(200, _welcome_status())
        if path == "/api/welcome/complete":
            if method != "POST":
                return self._json(405, {"error": "method_not_allowed", "message": "请使用 POST"})
            state = _write_onboarding(dict(body or {}))
            payload = _welcome_status()
            payload["saved"] = state
            return self._json(200, payload)
        if path == "/api/welcome/start-sync":
            if method != "POST":
                return self._json(405, {"error": "method_not_allowed", "message": "请使用 POST"})
            ok = _trigger_supervisor_flag(_settings_home(), ".sync-now", wait_s=1.5)
            payload = _welcome_status()
            payload["signalled"] = ok
            return self._json(200, payload)
        if path == "/api/welcome/open-permission":
            if method != "POST":
                return self._json(405, {"error": "method_not_allowed", "message": "请使用 POST"})
            opened = _open_permission_settings()
            return self._json(200, {"ok": opened, "opened": opened,
                                    "message": "已打开系统设置里的“完全磁盘访问权限”" if opened
                                    else "没能自动打开系统设置，请手动到 系统设置 → 隐私与安全性 → 完全磁盘访问权限 里开启"})
        if path == "/api/media-progress":
            data: dict[str, Any] = {"disabled": True}
            try:
                cfg = getattr(self.backend, "cfg", None)
                if cfg is not None:
                    p = Path(cfg.paths.work_dir) / "media_progress.json"
                    raw = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        data = raw
            except Exception:  # noqa: BLE001
                pass
            return self._json(200, data)
        if path == "/api/meta":
            if str(params.get("light") or "").strip().lower() in ("1", "true", "yes") \
                    and hasattr(self.backend, "bootstrap"):
                return self._json(200, self.backend.bootstrap())
            return self._json(200, self.backend.meta())
        if path == "/api/bootstrap":
            fn = getattr(self.backend, "bootstrap", None)
            payload = fn() if callable(fn) else self.backend.meta()
            return self._json(200, payload)
        if path == "/api/search":
            try:
                return self._json(200, self.backend.search(params))
            except ValueError as exc:
                return self._json(400, {"error": "bad_request", "message": str(exc)})
            except FileNotFoundError as exc:
                return self._json(500, {"error": "backend_unavailable", "message": str(exc)})
        if path == "/api/attachments":
            try:
                return self._json(200, self.backend.attachments(params))
            except ValueError as exc:
                return self._json(400, {"error": "bad_request", "message": str(exc)})
        if path == "/api/attachment":
            return self._attachment(params, method)
        alias = re.match(r"^/api/asset/(\d+)/(preview|download|text)$", path)
        if alias:
            # compatibility with the convention documented by wca.search.query()
            return self._attachment({"id": alias.group(1),
                                     "as": {"preview": "inline", "download": "download",
                                            "text": "text"}[alias.group(2)]}, method)
        if path == "/api/chats":
            try:
                return self._json(200, {"items": self._chats_search(params)})
            except Exception as exc:
                return self._json(400, {"error": "bad_request", "message": str(exc)})
        if path in ("/api/message", "/api/message/context"):
            try:
                mid = str(params.get("message_id") or "").strip()
                if not mid:
                    return self._json(400, {"error": "bad_request", "message": "缺少 message_id"})
                ctx = int(params.get("context") or 3)
                def _opt_int(name: str) -> int | None:
                    raw = params.get(name)
                    if raw is None or str(raw).strip() == "":
                        return None
                    return int(str(raw).strip())
                before_limit = _opt_int("before_limit")
                after_limit = _opt_int("after_limit")
                older_cursor = str(params.get("older_cursor") or params.get("before_cursor") or "").strip() or None
                newer_cursor = str(params.get("newer_cursor") or params.get("after_cursor") or "").strip() or None
                return self._json(200, self._message_context(
                    mid, max(0, min(10, ctx)), before_limit=before_limit, after_limit=after_limit,
                    older_cursor=older_cursor, newer_cursor=newer_cursor))
            except SystemExit as exc:
                return self._json(404, {"error": "not_found", "message": str(exc)})
            except (ValueError, TypeError) as exc:
                return self._json(400, {"error": "bad_request", "message": str(exc)})
            except Exception as exc:
                return self._json(500, {"error": "internal", "message": "%s: %s" % (type(exc).__name__, exc)})
        if path.startswith("/api/push/"):
            from .push import api as push_api
            status, payload = push_api.handle(
                method, path, dict(params), dict(body or {}),
                home=os.environ.get("WECHAT_INDEX_HOME"),
            )
            return self._json(status, payload)
        if path.startswith("/api/people/"):
            cfg = getattr(self.backend, "cfg", None)
            if cfg is None:
                try:
                    from .config import load_config
                    cfg = load_config()
                except Exception as exc:  # noqa: BLE001
                    return self._json(500, {"ok": False, "error": "config_error", "message": str(exc)})
            from . import people as people_api
            status, payload = people_api.handle_api(method, path, dict(params), dict(body or {}), cfg)
            return self._json(status, payload)
        return self._json(404, {"error": "not_found", "message": "未知接口 %s" % path})

    def _chats_search(self, params: Mapping[str, str]) -> list[dict[str, Any]]:
        q = str(params.get("q") or "").strip()
        try:
            limit = max(1, min(60, int(params.get("limit") or 30)))
        except ValueError:
            limit = 30
        backend = self.backend
        if not hasattr(backend, "cfg"):
            # Fixture/demo backend only exposes the sample chats from /api/meta.
            chats = self.backend.meta().get("chats") or []
            qlow = q.casefold()
            out = []
            for c in chats:
                name = str(c.get("chat_name") or c.get("chat_id") or "")
                if qlow and qlow not in name.casefold() and qlow not in str(c.get("chat_id", "")).casefold():
                    continue
                out.append(c)
            return out[:limit]
        db = Path(getattr(backend, "db_path"))
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        conn = sqlite3.connect("file:" + str(db) + "?mode=ro", uri=True, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            if q:
                rows = conn.execute(
                    "SELECT chat_id, display_name, kind, msg_count, last_ts FROM chats"
                    " WHERE msg_count > 0 AND (display_name LIKE ? ESCAPE '\\' OR chat_id LIKE ? ESCAPE '\\')"
                    " ORDER BY last_ts DESC, msg_count DESC LIMIT ?",
                    (like, like, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT chat_id, display_name, kind, msg_count, last_ts FROM chats"
                    " WHERE msg_count > 0 ORDER BY last_ts DESC, msg_count DESC LIMIT ?", (limit,)
                ).fetchall()
        finally:
            conn.close()
        return [
            {
                "chat_id": r["chat_id"], "chat_name": r["display_name"] or r["chat_id"],
                "kind": r["kind"] or "other", "msg_count": r["msg_count"] or 0, "last_ts": r["last_ts"] or 0,
            }
            for r in rows
        ]

    def _message_context(self, message_id: str, context: int, *,
                         before_limit: int | None = None, after_limit: int | None = None,
                         older_cursor: str | None = None, newer_cursor: str | None = None) -> dict[str, Any]:
        backend = self.backend
        if not hasattr(backend, "cfg"):
            raise ValueError("演示模式不支持上下文查看")
        from .search import Messenger

        ms = Messenger(backend.cfg, getattr(backend, "db_path", None))
        try:
            res = ms.show(message_id, context, before_limit=before_limit, after_limit=after_limit,
                          older_cursor=older_cursor, newer_cursor=newer_cursor)
        finally:
            ms.close()

        def clean(row: Mapping[str, Any], full: bool = False) -> dict[str, Any]:
            raw_content = str(row.get("content") or "")
            sys_summary, sys_detail = parse_sysmsg(raw_content) if ("<sysmsg" in raw_content or raw_content.lstrip().startswith("<?xml")) else ("", "")
            base_type = row.get("base_type")
            display = display_text(raw_content, base_type, row.get("appmsg_type"))
            if sys_summary:
                display = sys_summary
            is_system = bool(sys_summary or sys_detail or "<sysmsg" in raw_content or int(base_type or 0) in (10000, 10002))
            if is_system and not display:
                display = "系统消息"
            if not full and len(display) > 400:
                display = display[:400] + "…"
            sender = row.get("who") or row.get("sender_name") or row.get("sender_username") or "?"
            if is_system:
                sender = "系统消息"
            return {
                "message_id": "%s:%s:%s" % (row.get("chat_id"), row.get("db_shard"), row.get("local_id")),
                "chat_id": row.get("chat_id"), "db_shard": row.get("db_shard"), "local_id": row.get("local_id"),
                "chat_name": row.get("chat_name") or row.get("chat_id"),
                "sender": sender,
                "is_sender": bool(row.get("is_sender")), "time": row.get("create_time"),
                "base_type": base_type, "appmsg_type": row.get("appmsg_type"),
                "content": display, "is_system": is_system, "sysmsg_detail": sys_detail,
            }

        atts = []
        for a in res.get("attachments") or []:
            if not isinstance(a, Mapping):
                continue
            item = {k: a.get(k) for k in (
                "attachment_id", "kind", "file_name", "ext", "mime", "size", "msg_time", "mapping",
                "mapping_label", "mapping_kind", "mapping_confidence", "decrypt_state", "decrypt_label",
                "text_status", "text_chars", "text_available", "preview_url", "download_url", "thumb_url", "thumb_ready",
            ) if k in a}
            if a.get("text_excerpt"):
                item["text_excerpt"] = str(a.get("text_excerpt"))[:600]
            atts.append(item)
        ctx = res.get("context") or {}
        return {
            "message": clean(res.get("message") or {}, full=True),
            "context": {
                "before": [clean(x) for x in (ctx.get("before") or [])],
                "after": [clean(x) for x in (ctx.get("after") or [])],
                "has_more_before": bool(ctx.get("has_more_before")),
                "has_more_after": bool(ctx.get("has_more_after")),
                "older_cursor": ctx.get("older_cursor"),
                "newer_cursor": ctx.get("newer_cursor"),
            },
            "attachments": atts,
        }

    def _attachment(self, params: Mapping[str, str], method: str) -> None:
        try:
            aid = int(str(params.get("id") or ""))
        except ValueError:
            return self._json(400, {"error": "bad_request", "message": "缺少或非法的 id 参数"})
        as_mode = str(params.get("as") or "inline").lower()
        if as_mode not in ("inline", "download", "text", "thumb"):
            return self._json(400, {"error": "bad_request",
                                    "message": "as 只能是 inline / download / text / thumb"})
        meta = str(params.get("meta") or "") in ("1", "true", "yes")
        res = self.backend.attachment(aid, as_mode=as_mode, meta=meta)
        status = int(res.get("status") or 200)
        if "json" in res:
            return self._json(status, res["json"])
        if "text" in res:
            body = str(res["text"]).encode("utf-8")
            return self._bytes(status, body, "text/plain; charset=utf-8",
                               {"Cache-Control": "no-store", **res.get("headers", {})})
        if "path" in res:
            return self._file(Path(res["path"]), res.get("content_type"),
                              res.get("filename"), as_mode != "download", method)
        return self._json(500, {"error": "internal", "message": "附件读取失败"})

    def _static(self, path: str, method: str) -> None:
        if path == "/favicon.ico":
            return self._bytes(204, b"", "image/x-icon")
        return self._json(404, {"error": "not_found", "message": "没有这个页面"})

    # -- writers ----------------------------------------------------------
    def _json(self, status: int, payload: Mapping[str, Any],
              headers: Mapping[str, str] | None = None, method: str = "GET") -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        extra = {"Cache-Control": "no-store"}
        if headers:
            extra.update(headers)
        if len(body) >= GZIP_MIN_BYTES and _accepts_gzip(self.headers.get("Accept-Encoding")):
            try:
                body = gzip.compress(body, compresslevel=5)
                extra["Content-Encoding"] = "gzip"
                extra["Vary"] = "Accept-Encoding"
            except Exception:
                pass
        self._bytes(status, body, "application/json; charset=utf-8", extra, method=method)

    def _bytes(self, status: int, body: bytes, content_type: str,
               headers: Mapping[str, str] | None = None, method: str = "GET") -> None:
        self._status = status
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, val in (headers or {}).items():
            self.send_header(key, str(val))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(body)

    def _file(self, path: Path, content_type: str | None, filename: str | None,
              inline: bool, method: str) -> None:
        try:
            size = path.stat().st_size
        except OSError:
            return self._json(404, {"error": "file_missing", "message": "读取文件失败"})
        start, end, status = 0, max(size - 1, 0), 200
        range_header = self.headers.get("Range") or ""
        if range_header.startswith("bytes=") and size > 0:
            spec = range_header[6:].split(",")[0].strip()
            a, _, b = spec.partition("-")
            try:
                if a:
                    start = max(0, int(a))
                    end = min(size - 1, int(b)) if b else size - 1
                else:
                    length = int(b or 0)
                    start = max(0, size - length)
                if 0 <= start <= end < size:
                    status = 206
                else:
                    start, end = 0, size - 1
            except ValueError:
                start, end = 0, size - 1
        length = end - start + 1 if size else 0
        self._status = status
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type or "application/octet-stream")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("X-Content-Type-Options", "nosniff")
            if status == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            name = filename or path.name
            disp = "inline" if inline else "attachment"
            ascii_name = re.sub(r"[^A-Za-z0-9._-]", "_", name) or "file"
            self.send_header("Content-Disposition",
                             "%s; filename=\"%s\"; filename*=UTF-8''%s" % (disp, ascii_name, quote(name)))
            self.send_header("Cache-Control", "private, max-age=60")
            self.end_headers()
            if method == "HEAD":
                return
            with path.open("rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return


def make_backend(kind: str = "db", *, cfg: Any = None, db: str | Path | None = None,
                 fixture: str | Path | None = None, vectors: bool = True) -> Any:
    logging.getLogger("jieba").setLevel(logging.WARNING)
    if kind == "fixture":
        return FixtureBackend(fixture or DEFAULT_SAMPLE, vectors=vectors)
    if cfg is None:
        from .config import load_config
        cfg = load_config()
    return DbBackend(cfg, db, vectors=vectors)


def run_server(backend: Any, host: str = "127.0.0.1", port: int = 0,
               open_browser: bool = False) -> int:
    if host not in LOCAL_HOSTS:
        print("refusing to bind %s: this server only listens on 127.0.0.1 (data stays local)" % host,
              file=sys.stderr)
        return 2
    logging.getLogger("jieba").setLevel(logging.WARNING)
    try:
        httpd = ThreadingHTTPServer((host or "127.0.0.1", port), WebHandler)
    except OSError as exc:
        print("cannot listen on %s:%s — %s" % (host, port, exc), file=sys.stderr)
        return 2
    httpd.daemon_threads = True
    httpd.backend = backend                        # type: ignore[attr-defined]
    addr = httpd.server_address
    url = "http://127.0.0.1:%d/" % int(addr[1])
    info = backend.health()
    cov = backend.coverage() if hasattr(backend, "coverage") else {}
    print("wca serve — %s" % url)
    print("backend   : %s (%s)" % (backend.kind, info.get("assets_db")))
    print("messages  : %s   vector coverage: %s%%%s" % (
        info.get("messages"), cov.get("coverage_pct", 0),
        "" if cov.get("vector_ready") else "  → 仅关键词检索（降级）"))
    print("bind      : %s:%s   停止: Ctrl+C" % (addr[0], addr[1]), flush=True)
    starter = getattr(backend, "start_warmup", None)
    if callable(starter):
        # warm the model + faiss before the first user search; /api/health exposes
        # warming=true until this finishes, and the page shows a small hint.
        starter()
        print("warmup    : 后台预热中（模型 + 向量索引），完成后首次检索即为热路径", flush=True)
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        httpd.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\nstopped", flush=True)
    finally:
        httpd.server_close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="wca.webui", description="local search UI (127.0.0.1 only)")
    ap.add_argument("--fixture", nargs="?", const=str(DEFAULT_SAMPLE), default=None,
                    help="serve the demo sample JSON instead of assets.db")
    ap.add_argument("--db", help="assets.db path")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=0, help="0 = bind a free port (default)")
    ap.add_argument("--no-vectors", action="store_true", help="force the keyword-only (degraded) path")
    ap.add_argument("--no-warmup", action="store_true", help="skip the startup warmup thread")
    ap.add_argument("--open", action="store_true", help="open the browser")
    args = ap.parse_args(list(argv) if argv is not None else None)
    kind = "fixture" if args.fixture is not None else "db"
    backend = make_backend(kind, db=args.db, fixture=args.fixture, vectors=not args.no_vectors)
    if args.no_warmup:
        backend.start_warmup = lambda: None           # type: ignore[attr-defined]
    return run_server(backend, args.host, args.port, args.open)


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
