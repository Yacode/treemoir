"""Read-only WeChat.app version detection and support policy.

This is a preflight gate that must run before any key-capture, key-import or
database-refresh step.  Detection only reads ``Contents/Info.plist`` from the
installed WeChat app bundle; it never touches WeChat's container, processes or
key material, and it never caches its result on disk.

Verified policy
---------------
* 4.1.11 - 4.1.15: verified for the local database format and key derivation.
* 4.2.0: verified with a read-only page-1 HMAC check of the existing Keychain
  master key + PBKDF2-HMAC-SHA512 derivation across local databases
  (contact, session, message_*).  This verifies key derivation / database format.
* Any other version is unverified (newer) or unsupported (older) and blocks
  automatic key capture / refresh.
"""
from __future__ import annotations

import os
import plistlib
import re
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_WECHAT_APP = Path("/Applications/WeChat.app")
APP_ENV_VARS = ("WECHAT_INDEX_WECHAT_APP", "WCA_WECHAT_APP")
INFO_PLIST_REL = Path("Contents/Info.plist")

VERIFIED_MIN = "4.1.11"
VERIFIED_MAX = "4.1.15"
VERIFIED_EXACT = {
    "4.2.0": "Read-only Keychain master key + PBKDF2 derivation check (contact/session/message_* page-1 HMAC)",
}
# Normalised (trailing-zero-trimmed) tuples for VERIFIED_EXACT; 4.2.0 -> (4, 2).
VERIFIED_EXACT_TUPLES = {(4, 2)}

_VERSION_RE = re.compile(r"^\d+(?:\.\d+){0,3}$")
_BUILD_RE = re.compile(r"^\d+(?:\.\d+)*$")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_version(value: Any) -> tuple[int, ...] | None:
    """Parse a dotted numeric version.  Returns None for missing/garbage input."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not _VERSION_RE.fullmatch(text):
        return None
    return tuple(int(part) for part in text.split("."))


def _trim(tup: tuple[int, ...]) -> tuple[int, ...]:
    out = list(tup)
    while len(out) > 1 and out[-1] == 0:
        out.pop()
    return tuple(out)


def compare_versions(a: str | tuple[int, ...], b: str | tuple[int, ...]) -> int | None:
    """Compare numeric versions (padding missing components with zeros)."""
    ta = parse_version(a) if isinstance(a, str) else a
    tb = parse_version(b) if isinstance(b, str) else b
    if ta is None or tb is None:
        return None
    width = max(len(ta), len(tb))
    pa = ta + (0,) * (width - len(ta))
    pb = tb + (0,) * (width - len(tb))
    return (pa > pb) - (pa < pb)


def _policy_info() -> dict[str, Any]:
    return {
        "verifiedRange": [VERIFIED_MIN, VERIFIED_MAX],
        "verifiedExact": sorted(VERIFIED_EXACT),
        "notes": dict(VERIFIED_EXACT),
    }


def evaluate_policy(version: str, build: str | None = None) -> dict[str, Any]:
    """Apply the explicit supported-version policy to an already-read version."""
    tup = parse_version(version)
    if tup is None:
        return {
            "status": "detect_failed",
            "supported": False,
            "code": "WECHAT_VERSION_INVALID",
            "message": f"微信版本号无效：{version!r}",
            "guidance": "无法验证微信版本，已暂停自动密钥捕获与数据库刷新。请重新安装微信，或手动导入密钥。",
        }
    build_text = f"（build {build}）" if build else ""
    norm = _trim(tup)
    label = str(version).strip()
    if norm in VERIFIED_EXACT_TUPLES:
        return {
            "status": "supported",
            "supported": True,
            "code": "WECHAT_VERSION_VERIFIED",
            "message": f"微信 {label}{build_text} 已验证支持",
            "guidance": "",
        }
    min_t = _trim(parse_version(VERIFIED_MIN) or (4, 1, 11))
    max_t = _trim(parse_version(VERIFIED_MAX) or (4, 1, 15))
    width = max(len(norm), len(min_t), len(max_t))
    p = norm + (0,) * (width - len(norm))
    lo = min_t + (0,) * (width - len(min_t))
    hi = max_t + (0,) * (width - len(max_t))
    if lo <= p <= hi:
        return {
            "status": "supported",
            "supported": True,
            "code": "WECHAT_VERSION_VERIFIED",
            "message": f"微信 {label}{build_text} 在已验证范围 {VERIFIED_MIN}–{VERIFIED_MAX} 内",
            "guidance": "",
        }
    exact_list = "、".join(sorted(VERIFIED_EXACT))
    if p < lo:
        return {
            "status": "unsupported",
            "supported": False,
            "code": "WECHAT_VERSION_UNSUPPORTED",
            "message": f"微信 {label}{build_text} 低于已验证范围 {VERIFIED_MIN}–{VERIFIED_MAX}",
            "guidance": (
                f"当前微信版本 {label} 不在已验证范围（{VERIFIED_MIN}–{VERIFIED_MAX}、{exact_list}），"
                "已暂停自动密钥捕获与数据库刷新。请升级微信，或更新“Treemoir”后再试。"
            ),
        }
    return {
        "status": "unverified",
        "supported": False,
        "code": "WECHAT_VERSION_UNVERIFIED",
        "message": f"微信 {label}{build_text} 尚未验证",
        "guidance": (
            f"检测到未验证的微信版本 {label}（build {build or '未知'}），已暂停自动密钥捕获与数据库刷新。"
            "请更新“Treemoir”到支持该版本的新版，或稍候适配；如需继续可手动导入密钥。"
        ),
    }


def resolve_app_path(
    app_path: str | os.PathLike[str] | None = None,
    configured_app_path: str | os.PathLike[str] | None = None,
) -> Path:
    """Resolve the WeChat app path: explicit > env > config > default."""
    if app_path:
        return Path(app_path).expanduser()
    for name in APP_ENV_VARS:
        raw = os.environ.get(name)
        if raw:
            return Path(raw).expanduser()
    if configured_app_path:
        return Path(configured_app_path).expanduser()
    return DEFAULT_WECHAT_APP


def _result(
    *,
    app_path: Path,
    plist_path: Path,
    app_exists: bool,
    detected: bool,
    version: str | None,
    build: str | None,
    policy: dict[str, Any],
) -> dict[str, Any]:
    return {
        "ok": bool(detected and policy.get("supported")),
        "detected": bool(detected),
        "appPath": str(app_path),
        "infoPlistPath": str(plist_path),
        "appExists": bool(app_exists),
        "version": version,
        "build": build,
        "status": policy.get("status", "detect_failed"),
        "supported": bool(policy.get("supported")),
        "code": policy.get("code", "WECHAT_VERSION_INVALID"),
        "message": policy.get("message", ""),
        "guidance": policy.get("guidance", ""),
        "policy": _policy_info(),
        "checkedAt": _now_iso(),
    }


def detect_wechat_version(
    app_path: str | os.PathLike[str] | None = None,
    configured_app_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Read WeChat's Info.plist and evaluate the support policy (no caching)."""
    app = resolve_app_path(app_path, configured_app_path)
    plist_path = app / INFO_PLIST_REL
    if not app.is_dir():
        return _result(
            app_path=app,
            plist_path=plist_path,
            app_exists=False,
            detected=False,
            version=None,
            build=None,
            policy={
                "status": "not_installed",
                "supported": False,
                "code": "WECHAT_NOT_FOUND",
                "message": f"未找到微信应用：{app}",
                "guidance": (
                    f"未找到微信应用（{app}），无法验证版本；已暂停自动密钥捕获与数据库刷新。"
                    "请确认已安装微信，或通过 WECHAT_INDEX_WECHAT_APP 指定应用路径。"
                ),
            },
        )
    if not plist_path.is_file():
        return _result(
            app_path=app,
            plist_path=plist_path,
            app_exists=True,
            detected=False,
            version=None,
            build=None,
            policy={
                "status": "detect_failed",
                "supported": False,
                "code": "WECHAT_PLIST_UNREADABLE",
                "message": f"无法读取微信版本信息：{plist_path}",
                "guidance": "无法读取微信 Info.plist，已暂停自动密钥捕获与数据库刷新。请重新安装微信，或手动导入密钥。",
            },
        )
    try:
        with plist_path.open("rb") as fh:
            info = plistlib.load(fh)
    except Exception as exc:  # noqa: BLE001 - corrupt/unsupported plist must never crash startup
        return _result(
            app_path=app,
            plist_path=plist_path,
            app_exists=True,
            detected=False,
            version=None,
            build=None,
            policy={
                "status": "detect_failed",
                "supported": False,
                "code": "WECHAT_PLIST_UNREADABLE",
                "message": f"无法读取微信版本信息（{type(exc).__name__}）：{plist_path}",
                "guidance": "无法读取微信 Info.plist，已暂停自动密钥捕获与数据库刷新。请重新安装微信，或手动导入密钥。",
            },
        )
    if not isinstance(info, dict):
        return _result(
            app_path=app,
            plist_path=plist_path,
            app_exists=True,
            detected=False,
            version=None,
            build=None,
            policy={
                "status": "detect_failed",
                "supported": False,
                "code": "WECHAT_PLIST_UNREADABLE",
                "message": f"微信 Info.plist 格式无效：{plist_path}",
                "guidance": "无法读取微信 Info.plist，已暂停自动密钥捕获与数据库刷新。请重新安装微信，或手动导入密钥。",
            },
        )

    raw_version = info.get("CFBundleShortVersionString")
    raw_build = info.get("CFBundleVersion")
    version = raw_version.strip() if isinstance(raw_version, str) else None
    if isinstance(raw_build, int) and not isinstance(raw_build, bool):
        raw_build_str = str(raw_build)
    elif isinstance(raw_build, str):
        raw_build_str = raw_build.strip()
    else:
        raw_build_str = None

    if parse_version(version) is None:
        return _result(
            app_path=app,
            plist_path=plist_path,
            app_exists=True,
            detected=False,
            version=None,
            build=raw_build_str,
            policy={
                "status": "detect_failed",
                "supported": False,
                "code": "WECHAT_VERSION_INVALID",
                "message": f"微信 CFBundleShortVersionString 无效：{raw_version!r}",
                "guidance": "无法验证微信版本（版本号非数字或缺失），已暂停自动密钥捕获与数据库刷新。请重新安装微信，或手动导入密钥。",
            },
        )
    if not raw_build_str or not _BUILD_RE.fullmatch(raw_build_str):
        return _result(
            app_path=app,
            plist_path=plist_path,
            app_exists=True,
            detected=True,
            version=version,
            build=raw_build_str,
            policy={
                "status": "detect_failed",
                "supported": False,
                "code": "WECHAT_BUILD_INVALID",
                "message": f"微信 CFBundleVersion 无效：{raw_build!r}",
                "guidance": "无法读取微信构建号，已暂停自动密钥捕获与数据库刷新。请重新安装微信，或手动导入密钥。",
            },
        )

    policy = evaluate_policy(version, raw_build_str)
    return _result(
        app_path=app,
        plist_path=plist_path,
        app_exists=True,
        detected=True,
        version=version,
        build=raw_build_str,
        policy=policy,
    )


def format_status(info: dict[str, Any]) -> str:
    """Human-readable status block for CLI output."""
    version = info.get("version")
    build = info.get("build")
    head = f"微信 {version}" + (f"（build {build}）" if build else "") if version else "未检测到微信"
    lines = [
        f"{head} · {info.get('status', 'unknown')}",
        f"应用：{info.get('appPath', '')}",
        f"说明：{info.get('message', '')}",
    ]
    guidance = info.get("guidance")
    if guidance:
        lines.append(f"提示：{guidance}")
    return "\n".join(lines)
