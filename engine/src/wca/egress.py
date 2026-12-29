"""Global outbound egress redaction filter.

Every piece of user content leaving this Mac for a public/remote destination
(remote LLM prompts, remote Bark notifications, etc.) should pass through
``redact_outbound``. Localhost / RFC1918 / local-domain targets are treated as
internal and skipped by default. If a destination cannot be classified, it is
treated as external (fail-closed).

Numeric/account redaction rules preserve dates, times, amounts, decimals and
ordinary short numbers; results are idempotent.
"""
from __future__ import annotations

import ipaddress
import os
import re
import unicodedata
from typing import Any, Mapping
from urllib.parse import urlsplit

PLACEHOLDER_PHONE = "[手机号]"
PLACEHOLDER_ID = "[证件号]"
PLACEHOLDER_CARD = "[卡号]"
PLACEHOLDER_EMAIL = "[邮箱]"
PLACEHOLDER_WECHAT = "[微信号]"

DEFAULT_PLACEHOLDERS: dict[str, str] = {
    "phone": PLACEHOLDER_PHONE,
    "id_card": PLACEHOLDER_ID,
    "bank_card": PLACEHOLDER_CARD,
    "email": PLACEHOLDER_EMAIL,
    "wechat": PLACEHOLDER_WECHAT,
}

_DEFAULT_RULES: dict[str, bool] = {
    "email": True,
    "wechat": True,
    "id_card": True,
    "bank_card": True,
    "phone": True,
}

_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
    r"(?![A-Za-z0-9._%+-])"
)
_WXID_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:wxid_[A-Za-z0-9_-]{3,}|gh_[A-Za-z0-9_-]{3,})(?![A-Za-z0-9_-])"
)
_ID_CARD_RE = re.compile(r"(?<![0-9A-Za-z])(?:\d{17}[\dXx])(?![0-9A-Za-z])")
_BANK_CARD_RE = re.compile(
    r"(?<![\d.])(?:\d{16,19}|(?:\d{4}[ -]){3}\d{4}(?:[ -]?\d{1,3})?)(?![\d.])"
)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")
_LONG_ACCOUNT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]{16,})(?=[A-Za-z0-9_-]*[A-Za-z])"
    r"(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{16,}(?![A-Za-z0-9_-])"
)

_INTERNAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"}
_INTERNAL_SUFFIXES = (".localhost", ".local", ".lan", ".internal", ".home.arpa")


def _truthy_env(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() not in ("0", "false", "no", "off", "n")


def egress_enabled() -> bool:
    """Global outbound redaction switch (default ON)."""
    if "TREEMOIR_EGRESS_REDACT" in os.environ:
        return _truthy_env("TREEMOIR_EGRESS_REDACT")
    return _truthy_env("WCA_EGRESS_REDACT", True)


def _resolve_rules(rules: Mapping[str, Any] | None) -> tuple[dict[str, bool], dict[str, str]]:
    active = dict(_DEFAULT_RULES)
    placeholders = dict(DEFAULT_PLACEHOLDERS)
    if isinstance(rules, Mapping):
        for key, val in rules.items():
            if key in active and isinstance(val, bool):
                active[key] = val
            elif key in placeholders and isinstance(val, str) and val:
                placeholders[key] = val
            elif key == "placeholders" and isinstance(val, Mapping):
                for pk, pv in val.items():
                    if pk in placeholders and isinstance(pv, str) and pv:
                        placeholders[pk] = pv
            elif key == "enabled" and isinstance(val, bool):
                if not val:
                    active = {k: False for k in active}
    return active, placeholders


def redact_outbound(text: Any, *, enabled: bool = True, rules: Mapping[str, Any] | None = None) -> str:
    """Redact phone / ID / bank card / email / wxid / long account identifiers.

    ``enabled=False`` returns text unchanged (internal/local destinations).
    ``rules`` may disable individual categories or override placeholders.
    """
    s = "" if text is None else str(text)
    if not s or not enabled:
        return s
    active, ph = _resolve_rules(rules)
    if active["email"]:
        s = _EMAIL_RE.sub(ph["email"], s)
    if active["wechat"]:
        s = _WXID_RE.sub(ph["wechat"], s)
    if active["id_card"]:
        s = _ID_CARD_RE.sub(ph["id_card"], s)
    if active["bank_card"]:
        s = _BANK_CARD_RE.sub(ph["bank_card"], s)
    if active["phone"]:
        s = _PHONE_RE.sub(ph["phone"], s)
    if active["wechat"]:
        s = _LONG_ACCOUNT_RE.sub(ph["wechat"], s)
    return s


def _host_from_target(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "http://" + raw.lstrip("/")
    try:
        host = (urlsplit(raw).hostname or "").strip().strip("[]").lower()
    except ValueError:
        host = ""
    return host


def internal_domains(extra: Any = None) -> list[str]:
    out: list[str] = []
    env = os.environ.get("TREEMOIR_INTERNAL_DOMAINS", "")
    for chunk in (env, extra if isinstance(extra, str) else ""):
        for part in str(chunk or "").replace(";", ",").split(","):
            d = part.strip().lower().lstrip(".")
            if d and d not in out:
                out.append(d)
    if isinstance(extra, (list, tuple, set)):
        for part in extra:
            d = str(part or "").strip().lower().lstrip(".")
            if d and d not in out:
                out.append(d)
    return out


def is_internal_host(value: Any, domains: Any = None) -> bool:
    """True only for loopback/private/local-domain targets; unknown -> False."""
    host = _host_from_target(value)
    if not host:
        return False
    if host in _INTERNAL_HOSTS or host.endswith(_INTERNAL_SUFFIXES):
        return True
    for d in internal_domains(domains):
        if host == d or host.endswith("." + d):
            return True
    try:
        ip = ipaddress.ip_address(host)
        return bool(ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified)
    except ValueError:
        return False


def should_redact_target(target_url: Any, *, enabled: bool | None = None,
                         domains: Any = None) -> bool:
    """Whether content sent to this URL must be redacted (fail-closed)."""
    if enabled is None:
        enabled = egress_enabled()
    if not enabled:
        return False
    return not is_internal_host(target_url, domains)


def redact_for_target(text: Any, target_url: Any, *, enabled: bool | None = None,
                      domains: Any = None, rules: Mapping[str, Any] | None = None) -> str:
    if not should_redact_target(target_url, enabled=enabled, domains=domains):
        return "" if text is None else str(text)
    return redact_outbound(text, enabled=True, rules=rules)
