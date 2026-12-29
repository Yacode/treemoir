"""Shared configuration helpers for the Treemoir app support scripts.

Layout assumptions (identical in the repo and inside Treemoir.app/Contents/Resources):
  <RES_ROOT>/engine/appsupport/*.py   this module
  <RES_ROOT>/engine/src/wca           bundled engine source
  <RES_ROOT>/runtime/python           standalone CPython runtime
  <RES_ROOT>/runtime/site-packages    pinned third-party packages
  <RES_ROOT>/runtime/node/bin/node    standalone Node runtime (refresh helper)
  <RES_ROOT>/engine/refresh           SQLCipher refresh helper
  <RES_ROOT>/engine/models            bundled int8 embedding model

App data (never inside the app bundle):
  TREEMOIR_HOME / WECHAT_INDEX_HOME or ~/Library/Application Support/Treemoir
  (existing legacy ~/Library/Application Support/WeChatIndex is read-compatible
  until the user migrates; nothing is deleted or rewritten automatically).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

DEFAULT_WECHAT_DATA_ROOT = (
    Path.home()
    / "Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files"
)
# Treemoir final identifiers. Legacy service names are never hard-coded here:
# users upgrading from 2.x can expose them at runtime through
# TREEMOIR_LEGACY_KEYCHAIN_SERVICES (comma separated) or paths.json keychainService.
KEYCHAIN_SERVICE = "com.treemoir.keys"
PUSH_KEYCHAIN_SERVICE = "com.treemoir.push"
DEFAULT_HOME_NAME = "Treemoir"
LEGACY_HOME_NAME = "WeChatIndex"
MODEL_NAME = "BAAI/bge-small-zh-v1.5"
MODEL_SLUG = "BAAI__bge-small-zh-v1.5"
INT8_DIRNAME = "bge-small-zh-v1.5-int8"

# Make sibling resources importable without relying on the caller's environment.
RES_ROOT = Path(__file__).resolve().parents[2]
for extra in (RES_ROOT / "engine/src", RES_ROOT / "runtime/site-packages"):
    if extra.is_dir():
        cur = os.environ.get("PYTHONPATH", "")
        parts = [p for p in cur.split(os.pathsep) if p]
        if str(extra) not in parts:
            parts.insert(0, str(extra))
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)
        if str(extra) not in sys.path:
            sys.path.insert(0, str(extra))


def _has_app_state(path: Path) -> bool:
    return any((path / name).exists() for name in ("runtime.json", "config.toml", "paths.json")) or (
        path / "data" / "assets.db"
    ).is_file()


def resolve_app_home() -> tuple[Path, bool]:
    """Resolve the app data home; return (path, legacy_read_compat).

    Priority: TREEMOIR_HOME -> WECHAT_INDEX_HOME -> existing Treemoir home ->
    existing legacy WeChatIndex home (read-compatible, nothing moved) -> new
    Treemoir home. Existing legacy data keeps working until a user explicitly
    migrates; a fresh install starts in the Treemoir directory.
    """
    raw = (os.environ.get("TREEMOIR_HOME") or os.environ.get("WECHAT_INDEX_HOME") or "").strip()
    if raw:
        return Path(raw).expanduser(), False
    support = Path.home() / "Library/Application Support"
    new_home = support / DEFAULT_HOME_NAME
    legacy_home = support / LEGACY_HOME_NAME
    if _has_app_state(new_home):
        return new_home, False
    if _has_app_state(legacy_home):
        return legacy_home, True
    return new_home, False


def app_home() -> Path:
    home, _legacy = resolve_app_home()
    home.mkdir(parents=True, exist_ok=True)
    try:
        home.chmod(0o700)
    except OSError:
        pass
    return home


def keychain_service() -> str:
    return (os.environ.get("TREEMOIR_KEYCHAIN_SERVICE") or KEYCHAIN_SERVICE).strip() or KEYCHAIN_SERVICE


def legacy_keychain_services(configured: str | None = None) -> list[str]:
    """Old service names for read-compatible upgrades (runtime config, not source)."""
    out: list[str] = []
    for env_key in ("TREEMOIR_LEGACY_KEYCHAIN_SERVICES", "TREEMOIR_LEGACY_KEYCHAIN_SERVICE"):
        for part in (os.environ.get(env_key) or "").split(","):
            part = part.strip()
            if part:
                out.append(part)
    if configured and str(configured).strip():
        out.append(str(configured).strip())
    target = keychain_service()
    seen: list[str] = []
    for name in out:
        if name and name != target and name not in seen:
            seen.append(name)
    return seen


def keychain_read_payload(service: str, account: str, runner: Callable[..., Any] | None = None) -> str | None:
    run = runner or subprocess.run
    try:
        r = run(
            ["/usr/bin/security", "find-generic-password", "-s", service, "-a", account, "-w"],
            capture_output=True, text=True, timeout=2.5,
        )
    except Exception:  # noqa: BLE001
        return None
    if getattr(r, "returncode", 1) != 0:
        return None
    payload = (getattr(r, "stdout", "") or "").strip()
    return payload or None


def keychain_copy_payload(service: str, account: str, payload: str,
                          runner: Callable[..., Any] | None = None) -> bool:
    """Best-effort copy of a legacy Keychain item into the new service; old item stays."""
    run = runner or subprocess.run
    try:
        r = run(
            ["/usr/bin/security", "add-generic-password", "-U", "-s", service, "-a", account, "-w", payload],
            capture_output=True, text=True, timeout=2.5,
        )
    except Exception:  # noqa: BLE001
        return False
    return getattr(r, "returncode", 1) == 0


def lookup_keychain_payload(account: str, *, configured: str | None = None,
                            runner: Callable[..., Any] | None = None,
                            migrate: bool = True) -> dict[str, Any]:
    """Find a Keychain payload: new service first, then configured legacy services.

    A legacy hit is copied (not moved) into the new service when possible; the
    legacy item is always kept. Never logs or returns key material except to the
    caller through ``payload``.
    """
    target = keychain_service()
    candidates = [target, *legacy_keychain_services(configured)]
    for service in candidates:
        payload = keychain_read_payload(service, account, runner=runner)
        if payload:
            migrated = False
            if service != target and migrate:
                migrated = keychain_copy_payload(target, account, payload, runner=runner)
            return {"found": True, "service": service, "payload": payload,
                    "migrated": migrated, "target_service": target}
    return {"found": False, "service": target, "payload": None,
            "migrated": False, "target_service": target}


def wechat_data_root() -> Path:
    raw = os.environ.get("WECHAT_INDEX_WECHAT_DATA_ROOT")
    return Path(raw).expanduser() if raw else DEFAULT_WECHAT_DATA_ROOT


def _write_atomic(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def toml_str(value: Any) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _account_candidates(data_root: Path, timeout: float = 3.0) -> list[str]:
    # A stalled/unresponsive WeChat container directory must not hang app start:
    # scan in a short-lived daemon thread and fall back to the existing config.
    import threading

    result: dict[str, Any] = {"entries": None, "error": None}

    def _scan() -> None:
        try:
            result["entries"] = list(data_root.iterdir())
        except Exception as exc:  # noqa: BLE001
            result["error"] = exc

    worker = threading.Thread(target=_scan, name="wca-scan-accounts", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise TimeoutError("扫描微信数据目录超时")
    if isinstance(result["error"], PermissionError):
        raise result["error"]
    if result["error"] is not None:
        raise result["error"]
    entries = result["entries"] or []
    out = []
    for entry in entries:
        try:
            if not entry.is_dir() or not entry.name.startswith("wxid_"):
                continue
            if not (entry / "db_storage").is_dir():
                continue
        except OSError:
            continue
        out.append(entry.name)
    return sorted(out)


def _account_score(account_dir: Path) -> float:
    msg_dir = account_dir / "db_storage/message"
    latest = 0.0
    try:
        for p in msg_dir.glob("message_*.db*"):
            try:
                latest = max(latest, p.stat().st_mtime)
            except OSError:
                continue
    except OSError:
        pass
    return latest


def ensure_model(home: Path) -> str | None:
    """Make sure the int8 embedding model exists in the app data dir.

    Copy from the app bundle when missing (fresh install / migrated machine).
    Returns an error string on failure, or None on success.
    """
    target_dir = home / "data/models" / INT8_DIRNAME
    marker = target_dir / "model_optimized.onnx"
    if marker.is_file():
        return None
    bundled = RES_ROOT / "engine/models" / INT8_DIRNAME
    if not (bundled / "model_optimized.onnx").is_file():
        return "内置向量模型缺失"
    try:
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        if target_dir.exists():
            shutil.rmtree(target_dir)
        shutil.copytree(bundled, target_dir)
        return None
    except OSError as exc:
        return f"复制向量模型失败：{exc}"


def render_config(home: Path, data_root: Path, account_id: str) -> str:
    account_root = data_root / account_id
    plain_db = home / "plain" / account_id / "db_storage"
    work_dir = home / "data"
    return "\n".join(
        [
            "# Generated by Treemoir app. Runtime paths point at the app's own data directory.",
            "[paths]",
            f"wechat_root = {toml_str(account_root)}",
            f"plain_db = {toml_str(plain_db)}",
            f"work_dir = {toml_str(work_dir)}",
            "",
            "[model]",
            f"embed_model = {toml_str(MODEL_NAME)}",
            "embed_dim = 512",
            "batch_size = 32",
            'hf_endpoint = "https://hf-mirror.com"',
            'device = "cpu"',
            "threads = 4",
            "use_int8 = true",
            'providers = ""',
            "",
            "[search]",
            "keyword_weight = 0.5",
            "semantic_weight = 0.5",
            "top_k = 20",
            "rrf_k = 60",
            "",
            "[sync]",
            "batch_size = 2000",
            "fts = true",
            "progress_secs = 5.0",
            "",
            "[text]",
            "max_chars = 200000",
            "ocr_enabled = true",
            'ocr_langs = "chi_sim+eng"',
            'tesseract = "tesseract"',
            f"tessdata_dir = {toml_str(str(RES_ROOT / 'engine/tessdata'))}",
            "",
        ]
    )


def paths_json_path(home: Path | None = None) -> Path:
    return (home or app_home()) / "paths.json"


def config_toml_path(home: Path | None = None) -> Path:
    return (home or app_home()) / "config.toml"


def read_paths(home: Path | None = None) -> dict[str, Any]:
    p = paths_json_path(home)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return raw
    except (OSError, ValueError):
        pass
    return {}


def ensure_config(home: Path | None = None) -> dict[str, Any]:
    """Discover the WeChat account and materialise config.toml / paths.json.

    Returns {"configPath", "home", "accountId", "dataRoot", "error"}.
    If WeChat's container cannot be read yet (e.g. TCC not granted), an existing
    generated config is kept so the Web UI can still read the last synced index.
    """
    home = home or app_home()
    previous = read_paths(home)
    configured_wechat_app = previous.get("wechatApp") if isinstance(previous.get("wechatApp"), str) else None
    from wca.wechat_version import detect_wechat_version

    # Step 0: verify the installed WeChat version before any key capture,
    # import or refresh step.  Info.plist is re-read every time (never cached)
    # so a WeChat upgrade while the app is closed surfaces on next start.
    wechat_version = detect_wechat_version(configured_app_path=configured_wechat_app)

    home.mkdir(parents=True, exist_ok=True)
    for sub in ("logs", "tmp", "plain", "data"):
        p = home / sub
        p.mkdir(parents=True, exist_ok=True)
        try:
            p.chmod(0o700)
        except OSError:
            pass
    model_err = ensure_model(home)

    config_path = config_toml_path(home)
    data_root = wechat_data_root()
    error: str | None = None
    account_id: str | None = None
    accounts: list[str] = []
    data_root_ok = False
    tcc_denied = False
    try:
        if data_root.exists():
            data_root_ok = True
            accounts = _account_candidates(data_root)
    except PermissionError:
        tcc_denied = True
        error = "DATA_ACCESS_DENIED"
    except OSError as exc:
        error = f"读取微信数据目录失败：{exc}"

    if data_root_ok and accounts:
        prev_account = previous.get("accountId")
        if prev_account in accounts:
            account_id = prev_account
        else:
            account_id = max(accounts, key=lambda name: _account_score(data_root / name))
        paths = {
            "home": str(home),
            "dataRoot": str(data_root),
            "plainRoot": str(home / "plain"),
            "accountId": account_id,
            "keychainService": KEYCHAIN_SERVICE,
            "accounts": accounts,
            "wechatApp": wechat_version.get("appPath", ""),
            "wechatVersion": {
                "version": wechat_version.get("version"),
                "build": wechat_version.get("build"),
                "status": wechat_version.get("status"),
                "supported": bool(wechat_version.get("supported")),
                "code": wechat_version.get("code"),
                "checkedAt": wechat_version.get("checkedAt"),
            },
            "updatedAt": __import__("datetime").datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        _write_atomic(paths_json_path(home), json.dumps(paths, ensure_ascii=False, indent=2) + "\n", 0o600)
        config_text = render_config(home, data_root, account_id)
        try:
            old = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        except OSError:
            old = ""
        if old != config_text:
            _write_atomic(config_path, config_text, 0o600)
        if model_err and error is None:
            error = model_err
    elif data_root_ok and not accounts and error is None:
        error = "NO_ACCOUNTS"
    elif not data_root_ok and error is None:
        error = "NO_DATA_ROOT"

    if error and not config_path.exists() and previous.get("accountId") and previous.get("dataRoot"):
        # Keep a usable config so web/mcp still serve the last synced data.
        _write_atomic(
            config_path,
            render_config(home, Path(previous["dataRoot"]), str(previous["accountId"])),
            0o600,
        )
    if not config_path.exists():
        # V4: on a clean Mac with no configured account yet, still materialise a
        # local config pointing at this home so the wizard / empty index can start.
        # It is only a path template; no WeChat data is read or written.
        fallback_root = Path(str(previous.get("dataRoot") or data_root))
        fallback_account = str(previous.get("accountId") or "_no_account")
        try:
            _write_atomic(config_path, render_config(home, fallback_root, fallback_account), 0o600)
        except OSError:
            pass
    return {
        "home": str(home),
        "configPath": str(config_path),
        "pathsPath": str(paths_json_path(home)),
        "accountId": account_id or previous.get("accountId") or "",
        "accounts": accounts or previous.get("accounts") or [],
        "dataRoot": str(data_root),
        "dataRootExists": data_root_ok,
        "tccDenied": tcc_denied,
        "error": error,
        "configExists": config_path.exists(),
        "assetsExists": (home / "data/assets.db").exists(),
        "wechatApp": wechat_version.get("appPath", ""),
        "wechatVersion": wechat_version,
        "versionBlocked": not bool(wechat_version.get("supported")),
    }


def child_env(home: Path, config_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["WECHAT_INDEX_HOME"] = str(home)
    env["WCA_CONFIG"] = str(config_path)
    env["WECHAT_INDEX_PATHS"] = str(paths_json_path(home))
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONWARNINGS"] = "ignore::SyntaxWarning"
    env["HF_HUB_OFFLINE"] = "1"
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    for extra in (RES_ROOT / "engine/src", RES_ROOT / "runtime/site-packages"):
        if extra.is_dir() and str(extra) not in parts:
            parts.insert(0, str(extra))
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env
