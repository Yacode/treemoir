"""Privacy helpers for AI person stories: host classification, redaction, limits.

Pure, deterministic, local-only helpers used before any AI prompt is built or sent.
They never perform network requests and never log prompt/response content.
"""
from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import urlsplit

DEFAULT_REMOTE_EXCERPT_LIMIT = 6000
DEFAULT_LOCAL_EXCERPT_LIMIT = 9000
MAX_EXCERPT_LIMIT = 9000
MIN_EXCERPT_LIMIT = 500

from .egress import (
    PLACEHOLDER_CARD as _PLACEHOLDER_CARD,
    PLACEHOLDER_EMAIL as _PLACEHOLDER_EMAIL,
    PLACEHOLDER_ID as _PLACEHOLDER_ID,
    PLACEHOLDER_PHONE as _PLACEHOLDER_PHONE,
    PLACEHOLDER_WECHAT as _PLACEHOLDER_ACCOUNT,
    redact_outbound as _egress_redact,
)

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"}


def redact_sensitive_text(text: Any) -> str:
    """Replace sensitive numeric/account strings with placeholders, keeping semantics.

    Delegates to the global egress filter rules; dates, prices, decimals and
    ordinary short numbers are preserved. Names/addresses/chat semantics are
    not auto-redacted.
    """
    if text is None:
        return ""
    return _egress_redact(str(text), enabled=True)


def redact_lines(lines: list[str]) -> list[str]:
    return [redact_sensitive_text(x) for x in lines]


def as_bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    raw = str(value).strip().lower()
    if raw in ("1", "true", "yes", "on", "y"):
        return True
    if raw in ("0", "false", "no", "off", "n"):
        return False
    return default


def host_from_url(base_url: Any) -> str:
    raw = str(base_url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "http://" + raw.lstrip("/")
    try:
        host = (urlsplit(raw).hostname or "").strip().strip("[]").lower()
    except ValueError:
        host = ""
    return host


def is_local_host(base_url: Any) -> bool:
    host = host_from_url(base_url)
    return bool(host) and (host in _LOCAL_HOSTS or host.endswith(".localhost"))


def resolve_excerpt_limit(is_local: bool, max_chars: Any = None, remote_limit: Any = None) -> int:
    """Remote defaults to 6000 chars; local to 9000; explicit max_chars wins (clamped)."""
    def _parse(v: Any) -> int | None:
        if v in (None, "", 0, "0"):
            return None
        try:
            n = int(float(v))
        except (TypeError, ValueError):
            return None
        return n if n > 0 else None

    explicit = _parse(max_chars)
    if explicit is not None:
        return max(MIN_EXCERPT_LIMIT, min(MAX_EXCERPT_LIMIT, explicit))
    if is_local:
        return DEFAULT_LOCAL_EXCERPT_LIMIT
    remote = _parse(remote_limit)
    if remote is not None:
        return max(MIN_EXCERPT_LIMIT, min(MAX_EXCERPT_LIMIT, remote))
    return DEFAULT_REMOTE_EXCERPT_LIMIT


def profile_privacy(profile: Mapping[str, Any] | None) -> dict[str, Any]:
    """Describe which model/host will receive data and whether it is local."""
    prof = profile if isinstance(profile, Mapping) else {}
    routes = prof.get("routes") if isinstance(prof.get("routes"), list) else []
    primary: Mapping[str, Any] = {}
    for r in routes:
        if isinstance(r, Mapping) and r.get("is_primary"):
            primary = r
            break
    if not primary and routes and isinstance(routes[0], Mapping):
        primary = routes[0]
    base_url = str(primary.get("base_url") or prof.get("base_url") or "").strip()
    model = str(primary.get("model") or prof.get("model") or "").strip()
    name = str(prof.get("name") or "AI 模型").strip() or "AI 模型"
    host = host_from_url(base_url) or "—"
    local = is_local_host(base_url)
    mode = "local" if local else "remote"
    mode_label = "本机" if local else "远程"
    if local:
        display = f"本机模型 · {model or name} · {host} · 数据不出本机"
        notice = "将通过本机模型分析，数据不出本机（只发送按开场/高密度节点/最近挑出的关键摘录，不是全文）。"
    else:
        display = f"{name} · {model or name} · {host} · 远程"
        notice = ("这会离开本机：只发送按开场、高密度节点与最近片段挑出的关键摘录（不是全文）、少量统计，"
                  "并默认脱敏；如不想上传，之后可在 消息推送 → AI 模型 配置本机模型（Ollama/LM Studio 等 OpenAI 兼容地址）。")
    return {
        "name": name, "model": model, "host": host, "base_url": base_url,
        "is_local": local, "mode": mode, "mode_label": mode_label,
        "display": display, "notice": notice,
    }
