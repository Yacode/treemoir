"""WeChat 4.x message decoding / normalisation.

Pure functions only — no filesystem or DB access — so they are cheap to unit
test against the fixtures in tests/fixtures/.

Contract (see docs/SPEC.md §1-§3):
  * `message_content` is either TEXT or a zstd frame (WCDB_CT_message_content=4);
    zstd frames may also appear with a NULL CT column, so we sniff the magic.
  * group messages carry a "<username>:\\n" prefix inside message_content.
  * base_type = local_type & 0xFFFFFFFF, sub_type = local_type >> 32.
  * appmsg (base_type 49) embeds its payload as XML in message_content.
  * packed_info_data is a small protobuf; field 5 carries voice-to-text,
    field 7 the file name, field 3/4 image/video internal ids.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"

# ---------------------------------------------------------------- base types

TYPE_TEXT = 1
TYPE_IMAGE = 3
TYPE_VOICE = 34
TYPE_CARD = 42          # personal / openim contact card
TYPE_VIDEO = 43
TYPE_STICKER = 47
TYPE_LOCATION = 48
TYPE_APPMSG = 49
TYPE_VOIP = 50
TYPE_SYSTEM = 10000

BASE_TYPE_NAMES = {
    1: "text",
    3: "image",
    34: "voice",
    42: "card",
    43: "video",
    47: "sticker",
    48: "location",
    49: "appmsg",
    50: "call",
    66: "card",
    10000: "system",
}

# appmsg <type> -> normalised kind + display prefix
APPMSG_KINDS: dict[int, tuple[str, str]] = {
    1: ("text", ""),
    2: ("image", "[图片]"),
    3: ("music", "[音乐]"),
    4: ("video", "[视频]"),
    5: ("link", "[链接]"),
    6: ("file", "[文件]"),
    8: ("sticker", "[表情]"),
    17: ("location", "[位置]"),
    19: ("record", "[聊天记录]"),
    24: ("note", "[笔记]"),
    33: ("miniprogram", "[小程序]"),
    36: ("miniprogram", "[小程序]"),
    40: ("channels", "[视频号]"),
    43: ("channels", "[视频号]"),
    51: ("link", "[链接]"),
    57: ("quote", "[引用]"),
    62: ("pat", "[拍一拍]"),
    63: ("channels", "[视频号]"),
    87: ("app", "[应用消息]"),
    2000: ("transfer", "[转账]"),
    2001: ("redpacket", "[红包]"),
    2003: ("group_invite", "[群邀请]"),
    2004: ("app", "[应用消息]"),
    2005: ("app", "[应用消息]"),
}

# message kinds used by the UI / search layer (chats are separate)
MESSAGE_KINDS = (
    "text", "link", "image", "video", "voice", "file", "system", "sticker",
    "call", "location", "card", "quote", "record", "miniprogram", "channels",
    "music", "note", "pat", "transfer", "redpacket", "app", "other",
)

_SENDER_PREFIX_RE = re.compile(r"^([A-Za-z0-9_@.\-]{2,80}):\n")
_USERNAMEISH = re.compile(r"(?:^wxid_|^gh_|@chatroom$|@openim$|^[0-9]{5,}$|^[A-Za-z][A-Za-z0-9_\-]{4,}$)")

_TAG_RE = lambda name: re.compile(rf"<{name}(?:\\s[^>]*)?>(.*?)</{name}>", re.S)  # noqa: E731
_TYPE_RE = re.compile(r"<type>(\d+)</type>")
_TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S)
_URL_RE = re.compile(r"<url>(.*?)</url>", re.S)
_DES_RE = re.compile(r"<des>(.*?)</des>", re.S)
_MD5_RE = re.compile(r"<md5>(.*?)</md5>", re.S)
_FILEEXT_RE = re.compile(r"<fileext>(.*?)</fileext>", re.S)
_TOTALLEN_RE = re.compile(r"<totallen>(\d+)</totallen>")
_LOCATION_RE = re.compile(r"<location\s([^>]+)/>")
_ATTR_RE = re.compile(r'(\w+)\s*=\s*"([^"]*)"')
_CARD_RE = re.compile(r'<msg\s([^>]+)>')


def md5_username(username: str) -> str:
    """Msg_<md5> table suffix == md5(username) == msg/attach/<md5> dir."""
    return hashlib.md5(username.encode("utf-8")).hexdigest()


def base_type(local_type: int) -> int:
    return int(local_type) & 0xFFFFFFFF


def sub_type(local_type: int) -> int:
    return int(local_type) >> 32


def decode_content(value: Any, ct: int | None) -> tuple[str, str]:
    """Return (text, encoding) where encoding is 'zstd' | 'plain' | 'missing'."""
    if value is None:
        return "", "missing"
    if isinstance(value, str):
        return value, "plain"
    data = bytes(value)
    if ct == 4 or data[:4] == _ZSTD_MAGIC:
        try:
            import zstandard

            out = zstandard.ZstdDecompressor().decompress(
                data, max_output_size=64 << 20
            )
            return out.decode("utf-8", "replace"), "zstd"
        except Exception:  # noqa: BLE001 - fall back to raw bytes
            pass
    if not data:
        return "", "missing"
    return data.decode("utf-8", "replace"), "plain"


def split_sender_prefix(text: str, known_senders: set[str] | None = None) -> tuple[str | None, str]:
    """Strip the '<username>:\\n' prefix that WeChat stores for group messages."""
    if not text:
        return None, ""
    m = _SENDER_PREFIX_RE.match(text)
    if not m:
        return None, text
    token = m.group(1)
    if known_senders is not None:
        if token not in known_senders:
            return None, text
    elif not _USERNAMEISH.search(token):
        return None, text
    return token, text[m.end():]


def _clean(fragment: str | None) -> str:
    if not fragment:
        return ""
    import html

    s = html.unescape(fragment)
    s = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", s, flags=re.S)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"[ \t\r\f\v]+", " ", s).strip()


@dataclass
class AppMsg:
    appmsg_type: int | None = None
    title: str = ""
    url: str = ""
    des: str = ""
    md5: str = ""
    ext: str = ""
    size: int | None = None
    display: str = ""


def parse_appmsg(raw: str) -> AppMsg:
    """Parse the appmsg XML embedded in message_content (best effort, regex based)."""
    out = AppMsg()
    m = _TYPE_RE.search(raw)
    if m:
        try:
            out.appmsg_type = int(m.group(1))
        except ValueError:
            out.appmsg_type = None
    out.title = _clean(_TITLE_RE.search(raw).group(1)) if _TITLE_RE.search(raw) else ""
    out.url = _clean(_URL_RE.search(raw).group(1)) if _URL_RE.search(raw) else ""
    out.des = _clean(_DES_RE.search(raw).group(1)) if _DES_RE.search(raw) else ""
    out.md5 = (_MD5_RE.search(raw).group(1).strip() if _MD5_RE.search(raw) else "")
    out.ext = (_FILEEXT_RE.search(raw).group(1).strip().lstrip(".") if _FILEEXT_RE.search(raw) else "")
    m = _TOTALLEN_RE.search(raw)
    if m:
        try:
            out.size = int(m.group(1))
        except ValueError:
            out.size = None

    kind, prefix = APPMSG_KINDS.get(out.appmsg_type or -1, ("app", "[应用消息]"))
    title = out.title or out.des
    if kind == "file" and out.title:
        display = f"[文件] {out.title}"
        if out.size:
            display += f" ({_human_size(out.size)})"
    elif kind == "link":
        display = f"[链接] {title}" if title else "[链接]"
        if out.url:
            display += f" {out.url}"
    elif kind in ("text", "quote", "pat", "app", "note", "record"):
        display = title
    elif prefix:
        display = f"{prefix} {title}".strip() if title else prefix
    else:
        display = title or "[应用消息]"
    out.display = display.strip()
    return out


def _human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


# ---------------------------------------------------------------- packed_info

def parse_packed_info(blob: bytes | None) -> dict[int, list[Any]]:
    """Decode the small protobuf in packed_info_data into {field_no: [values]}."""
    if not blob:
        return {}
    data = bytes(blob)
    out: dict[int, list[Any]] = {}
    i, n = 0, len(data)

    def varint(pos: int) -> tuple[int, int]:
        shift = value = 0
        while pos < n:
            b = data[pos]
            pos += 1
            value |= (b & 0x7F) << shift
            if not b & 0x80:
                return value, pos
            shift += 7
            if shift > 63:
                raise ValueError("varint too long")
        raise ValueError("truncated varint")

    try:
        while i < n:
            key, i = varint(i)
            field_no, wire = key >> 3, key & 0x7
            if wire == 0:
                val, i = varint(i)
            elif wire == 2:
                ln, i = varint(i)
                val = data[i:i + ln]
                i += ln
            elif wire == 1:
                val = data[i:i + 8]
                i += 8
            elif wire == 5:
                val = data[i:i + 4]
                i += 4
            else:  # unsupported wire type -> stop
                break
            out.setdefault(field_no, []).append(val)
    except Exception:  # noqa: BLE001 - partial parse is still useful
        pass
    return out


def packed_text(fields: dict[int, list[Any]], no: int) -> str:
    for val in fields.get(no, []):
        if isinstance(val, (bytes, bytearray)):
            try:
                s = bytes(val).decode("utf-8")
                if s.strip():
                    return s.strip()
            except UnicodeDecodeError:
                continue
    return ""


def packed_voice_text(fields: dict[int, list[Any]]) -> str:
    """Field 5 is itself a protobuf: {1: 2, 2: '<transcript>'} (verified on 2,000+ rows).

    Older builds decoded the raw bytes and leaked the wrapper (e.g. "[语音] \x02-你回家了");
    here we unwrap field 2, and only fall back to raw text if the inner parse yields nothing.
    """
    for val in fields.get(5, []):
        if not isinstance(val, (bytes, bytearray)):
            continue
        raw = bytes(val)
        txt = packed_text(parse_packed_info(raw), 2)
        if txt:
            return txt
        s = raw.decode("utf-8", "replace")
        s = "".join(ch for ch in s if ch.isprintable() or ch in "\n\t")
        if s.strip():
            return s.strip()
    return ""


def packed_nested_text(fields: dict[int, list[Any]], no: int, inner: int = 2) -> str:
    """e.g. field 7 is {1: 0, 2: b'<file name>'}."""
    for val in fields.get(no, []):
        if isinstance(val, (bytes, bytearray)):
            sub = parse_packed_info(bytes(val))
            txt = packed_text(sub, inner)
            if txt:
                return txt
    return ""


# ---------------------------------------------------------------- display text

@dataclass
class ParsedMessage:
    content: str = ""
    raw_content: str = ""
    encoding: str = "plain"
    appmsg_type: int | None = None
    pre_sender: str | None = None
    kind: str = "other"
    voice_text: str = ""
    file_name: str = ""
    declared_md5: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def parse_message(
    value: Any,
    ct: int | None,
    local_type: int,
    known_senders: set[str] | None = None,
    packed_info: bytes | None = None,
) -> ParsedMessage:
    raw, encoding = decode_content(value, ct)
    bt = base_type(local_type)
    packed = parse_packed_info(packed_info)
    voice_text = packed_voice_text(packed)
    file_name = packed_nested_text(packed, 7)
    sender, body = split_sender_prefix(raw, known_senders)

    pm = ParsedMessage(raw_content=raw, encoding=encoding, pre_sender=sender,
                       voice_text=voice_text, file_name=file_name)
    body = body.strip("\x00").strip()

    if bt == TYPE_TEXT:
        pm.kind = "text"
        pm.content = body
    elif bt == TYPE_IMAGE:
        pm.kind = "image"
        pm.content = "[图片]"
    elif bt == TYPE_VOICE:
        pm.kind = "voice"
        pm.content = f"[语音] {voice_text}".strip() if voice_text else "[语音]"
    elif bt == TYPE_VIDEO:
        pm.kind = "video"
        pm.content = "[视频]"
    elif bt == TYPE_STICKER:
        pm.kind = "sticker"
        pm.content = "[表情]"
    elif bt == TYPE_LOCATION:
        pm.kind = "location"
        attrs = dict(_ATTR_RE.findall(_LOCATION_RE.search(body).group(1))) if _LOCATION_RE.search(body) else {}
        label = attrs.get("poiname") or attrs.get("label") or ""
        pm.content = f"[位置] {label}".strip()
        pm.extra["lat"] = attrs.get("x")
        pm.extra["lon"] = attrs.get("y")
    elif bt in (TYPE_CARD, 66):
        pm.kind = "card"
        attrs = dict(_ATTR_RE.findall(_CARD_RE.search(body).group(1))) if _CARD_RE.search(body) else {}
        nick = attrs.get("nickname") or attrs.get("username") or ""
        pm.content = f"[名片] {nick}".strip()
        pm.extra["card_username"] = attrs.get("username")
        pm.extra["card_nickname"] = nick
    elif bt == TYPE_APPMSG:
        app = parse_appmsg(body or raw)
        pm.appmsg_type = app.appmsg_type
        pm.content = app.display
        pm.kind = APPMSG_KINDS.get(app.appmsg_type or -1, ("app", ""))[0]
        pm.declared_md5 = app.md5
        if app.ext:
            pm.extra["file_ext"] = app.ext
        if app.size:
            pm.extra["file_size"] = app.size
        if file_name:
            pm.extra.setdefault("file_name", file_name)
        if not pm.content:
            pm.content = "[应用消息]"
    elif bt == TYPE_VOIP:
        pm.kind = "call"
        pm.content = "[通话]"
    elif bt == TYPE_SYSTEM:
        pm.kind = "system"
        pm.content = body or "[系统消息]"
    else:
        pm.kind = "other"
        text = _clean(body)
        pm.content = text[:200] if text else "[未知消息]"
    pm.content = unicodedata.normalize("NFC", pm.content)
    if not pm.content:
        pm.content = "[空消息]"
    return pm


# ---------------------------------------------------------------- misc helpers

def normalize_display_name(
    remark: str | None, nick_name: str | None, alias: str | None, username: str
) -> str:
    for cand in (remark, nick_name, alias):
        if cand and cand.strip():
            return cand.strip()
    return username


def chat_kind(username: str, local_type: int | None = None) -> str:
    if username.endswith("@chatroom"):
        return "group"
    if username.startswith("gh_"):
        return "official"
    if username in ("weixin", "fmessage", "medianote", "floatbottle", "newsapp", "qqmail"):
        return "system"
    if username.endswith("@openim") or (local_type == 5):
        return "service"
    if local_type == 2:
        return "group"
    return "contact"
