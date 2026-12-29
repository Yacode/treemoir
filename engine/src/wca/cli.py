"""wca command line entry point.

Command -> owning task (keeps parallel work disjoint):
  init-db, doctor, config, paths   t1 (this skeleton)
  sync                             t2 message extraction
  embed, search                    t3 vector + keyword hybrid retrieval
  extract                          t4 attachment / file-text extraction
  attachments, export              t4/t5 attachment listing & export
  serve                            t5 local web UI
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sqlite3
import sys
from pathlib import Path

from . import __version__
from .config import load_config
from .db import SCHEMA_PATH, init_db
from .sync import Sync, SyncOptions
from .wechat_version import detect_wechat_version, format_status

NOT_READY = "not implemented yet (planned: {owner})"

_DATE_FORMATS = ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d", "%Y/%m/%d")


def _parse_ts(value: str | None) -> int | None:
    """Accept unix seconds or a local date/datetime (YYYY-MM-DD[ HH:MM])."""
    if value in (None, ""):
        return None
    text = str(value).strip()
    if text.lstrip("-").isdigit():
        return int(text)
    for fmt in _DATE_FORMATS:
        try:
            return int(datetime.datetime.strptime(text, fmt).timestamp())
        except ValueError:
            continue
    raise SystemExit("bad date: %s (use YYYY-MM-DD, 'YYYY-MM-DD HH:MM' or unix seconds)"
                     % text)


def _cfg(args: argparse.Namespace):
    return load_config(args.config)


def cmd_config(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    payload = {
        "paths": {
            "wechat_root": str(cfg.paths.wechat_root),
            "plain_db": str(cfg.paths.plain_db),
            "message_db_dir": str(cfg.paths.message_db_dir),
            "contact_db": str(cfg.paths.contact_db),
            "files_dir": str(cfg.paths.files_dir),
            "attach_dir": str(cfg.paths.attach_dir),
            "video_dir": str(cfg.paths.video_dir),
            "work_dir": str(cfg.paths.work_dir),
            "assets_db": str(cfg.paths.assets_db),
        },
        "model": vars(cfg.model),
        "search": vars(cfg.search),
        "text": vars(cfg.text),
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def cmd_paths(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    for key, val in (
        ("wechat_root", cfg.paths.wechat_root),
        ("plain_db", cfg.paths.plain_db),
        ("message_db_dir", cfg.paths.message_db_dir),
        ("assets_db", cfg.paths.assets_db),
    ):
        print(f"{key}\t{val}")
    return 0


def cmd_init_db(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    target = Path(args.db).expanduser() if args.db else cfg.paths.assets_db
    init_db(target, SCHEMA_PATH)
    conn = sqlite3.connect(str(target))
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view') ORDER BY name")]
    finally:
        conn.close()
    print(f"initialised {target}")
    print(f"objects: {', '.join(tables)}")
    return 0


def _wechat_app_config(cfg) -> str | None:
    section = cfg.raw.get("wechat") if isinstance(cfg.raw, dict) else None
    if isinstance(section, dict):
        value = section.get("app_path")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def cmd_wechat_version(args: argparse.Namespace) -> int:
    """Read-only WeChat version preflight (first step before key setup)."""
    cfg = _cfg(args)
    info = detect_wechat_version(
        app_path=getattr(args, "app", None),
        configured_app_path=_wechat_app_config(cfg),
    )
    if getattr(args, "json", False):
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(format_status(info))
    return 0 if info.get("supported") else 3


def cmd_key_setup(args: argparse.Namespace) -> int:
    """Gated entry point for key setup; capture itself is a follow-up task."""
    cfg = _cfg(args)
    info = detect_wechat_version(
        app_path=getattr(args, "app", None),
        configured_app_path=_wechat_app_config(cfg),
    )
    if not info.get("supported"):
        payload = {
            "ok": False,
            "gate": "wechat-version",
            "allowed": False,
            "wechatVersion": info,
            "error": info.get("guidance") or info.get("message"),
        }
        if getattr(args, "json", False):
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(format_status(info), file=sys.stderr)
            print("已阻止自动密钥捕获：微信版本未通过预检。", file=sys.stderr)
        return 3
    payload = {
        "ok": False,
        "gate": "wechat-version",
        "allowed": True,
        "wechatVersion": info,
        "code": "KEY_CAPTURE_NOT_IMPLEMENTED",
        "message": "版本预检通过；自动密钥捕获尚未接入，当前请使用 scripts/import_key.py 手动导入密钥。",
    }
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_status(info))
        print(payload["message"])
    return 4


def normalize_master_key(raw: str) -> str | None:
    """Accept 64 hex chars (optional 0x) or base64 of 32 bytes; return lowercase hex."""
    import base64
    import re as _re
    value = str(raw or "").strip().removeprefix("0x").removeprefix("0X")
    if _re.fullmatch(r"[0-9a-fA-F]{64}", value):
        return value.lower()
    if _re.fullmatch(r"[A-Za-z0-9+/=_-]{43,44}", value):
        try:
            buf = base64.b64decode(value + "=" * (-len(value) % 4), altchars=None)
            if len(buf) == 32:
                return buf.hex()
        except Exception:  # noqa: BLE001
            return None
    return None


def keychain_write_key(service: str, account: str, payload: str, *, runner=None) -> tuple[bool, str]:
    """Write the account key JSON to the generic password item and verify readback."""
    import subprocess
    run = runner or subprocess.run
    item = f"wechat-account:{account}"
    try:
        r = run(
            ["/usr/bin/security", "add-generic-password", "-U", "-s", service,
             "-a", item, "-w", payload],
            capture_output=True, text=True,
        )
    except OSError as exc:
        return False, f"cannot run security: {exc}"
    if getattr(r, "returncode", 1) != 0:
        return False, (getattr(r, "stderr", "") or "security add failed").strip()
    try:
        check = run(
            ["/usr/bin/security", "find-generic-password", "-s", service, "-a", item, "-w"],
            capture_output=True, text=True,
        )
    except OSError as exc:
        return False, f"cannot verify keychain item: {exc}"
    if getattr(check, "returncode", 1) != 0:
        return False, "read-back from Keychain failed"
    try:
        got = json.loads(getattr(check, "stdout", "").strip())
        want = json.loads(payload)
        if normalize_master_key(got.get("master", "")) != want.get("master"):
            return False, "Keychain read-back verification failed"
    except (ValueError, AttributeError):
        return False, "Keychain read-back verification failed"
    return True, item


def import_key_payload(account: str, master_hex: str, source: str = "manual-import") -> str:
    return json.dumps(
        {"master": master_hex, "source": source,
         "updatedAt": datetime.datetime.now().astimezone().isoformat(timespec="seconds")},
        ensure_ascii=False,
    )


def cmd_key_import(args: argparse.Namespace) -> int:
    """Protected local CLI to store/rotate the WeChat master key in Keychain.

    The key is read with getpass (never from argv), normalized to 64 hex chars,
    and written to the same Keychain item the refresh helper reads.  The
    WeChat version preflight result is reported; manual import is allowed even
    for unverified versions because the key comes from the user, not capture.
    """
    import getpass
    cfg = _cfg(args)
    info = detect_wechat_version(
        app_path=getattr(args, "app", None),
        configured_app_path=_wechat_app_config(cfg),
    )
    account = (getattr(args, "account", None) or "").strip()
    if not account:
        # Fall back to the account recorded by the app in paths.json.
        try:
            _home_raw = (getattr(args, "home", None)
                         or os.environ.get("TREEMOIR_HOME")
                         or os.environ.get("WECHAT_INDEX_HOME") or "").strip()
            if _home_raw:
                paths_file = Path(_home_raw).expanduser() / "paths.json"
            else:
                _support = Path.home() / "Library/Application Support"
                _new = _support / "Treemoir"
                _legacy = _support / "WeChatIndex"
                paths_file = ((_new if _new.exists() or not _legacy.exists() else _legacy) / "paths.json")
            recorded = json.loads(paths_file.read_text(encoding="utf-8")).get("accountId")
            if isinstance(recorded, str) and recorded.strip():
                account = recorded.strip()
        except (OSError, ValueError):
            pass
    if not account or not all(c.isalnum() or c in "_-." for c in account):
        print("缺少有效的账号目录 ID，请用 --account wxid_xxx 指定", file=sys.stderr)
        return 2
    service = getattr(args, "service", None) or os.environ.get("TREEMOIR_KEYCHAIN_SERVICE") or "com.treemoir.keys"
    from_stdin = bool(getattr(args, "stdin", False))
    if from_stdin:
        raw = sys.stdin.readline().strip()
    else:
        try:
            raw = getpass.getpass("微信主密钥（64 位十六进制或 base64，输入不回显）: ")
            again = getpass.getpass("再次输入确认: ")
        except (EOFError, KeyboardInterrupt):
            print("\n已取消", file=sys.stderr)
            return 1
        if raw != again:
            print("两次输入不一致", file=sys.stderr)
            return 2
    master = normalize_master_key(raw)
    if not master:
        print("密钥格式无效：需要 64 位十六进制或 32 字节 base64", file=sys.stderr)
        return 2
    payload = import_key_payload(account, master, "manual-import")
    ok, detail = keychain_write_key(service, account, payload, runner=getattr(args, "runner", None))
    if not ok:
        print(f"写入 Keychain 失败：{detail}", file=sys.stderr)
        return 3
    result = {
        "ok": True,
        "account": account,
        "service": service,
        "item": detail,
        "wechatVersion": {"version": info.get("version"), "status": info.get("status"),
                          "supported": bool(info.get("supported"))},
        "message": "密钥已写入系统钥匙串并验证（不回显密钥）。请重启 Treemoir 应用以恢复刷新/同步。",
    }
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result["message"])
        print(f"Keychain: service={service} account=wechat-account:{account}")
        if not info.get("supported"):
            print(f"提示：当前微信版本状态为 {info.get('status')}，自动刷新可能仍需等待适配。")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    ok = True

    def check(label: str, cond: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and cond
        mark = "OK  " if cond else "FAIL"
        print(f"[{mark}] {label}{(' — ' + detail) if detail else ''}")

    wechat_v = detect_wechat_version(configured_app_path=_wechat_app_config(cfg))
    version_detail = (
        f"{wechat_v.get('version')} ({wechat_v.get('build')}) · {wechat_v.get('status')}"
        if wechat_v.get("detected")
        else f"{wechat_v.get('status')} — {wechat_v.get('message')}"
    )
    check("WeChat version", bool(wechat_v.get("supported")), version_detail)

    p = cfg.paths
    check("wechat_root exists", p.wechat_root.is_dir(), str(p.wechat_root))
    check("msg/file dir", p.files_dir.is_dir(), str(p.files_dir))
    check("msg/attach dir", p.attach_dir.is_dir(), str(p.attach_dir))
    check("msg/video dir", p.video_dir.is_dir(), str(p.video_dir))
    dbs = p.message_dbs()
    check("message shards", len(dbs) > 0, f"{len(dbs)} db files")
    check("contact.db", p.contact_db.is_file(), str(p.contact_db))
    check("schema.sql", SCHEMA_PATH.is_file(), str(SCHEMA_PATH))
    if p.assets_db.is_file():
        conn = sqlite3.connect(str(p.assets_db))
        try:
            n = conn.execute("SELECT count(*) FROM messages").fetchone()[0] if _has_table(conn, "messages") else -1
        finally:
            conn.close()
        check("assets.db", True, f"{p.assets_db} ({n} messages)")
    else:
        print(f"[INFO] assets.db not created yet — run: wca init-db")

    for mod in ("zstandard", "numpy", "faiss", "jieba", "PIL", "fitz", "pypdf", "docx", "openpyxl", "fastembed"):
        try:
            __import__(mod)
            check(f"import {mod}", True)
        except Exception as exc:  # noqa: BLE001
            check(f"import {mod}", False, type(exc).__name__)
    return 0 if ok else 1


def cmd_sync(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    shards = None
    if args.shards:
        try:
            shards = [int(part) for part in args.shards.replace(",", " ").split()]
        except ValueError:
            print(f"invalid --shards: {args.shards!r} (expected e.g. 0,1,9)", file=sys.stderr)
            return 2
    target = Path(args.db).expanduser() if args.db else None
    opts = SyncOptions(
        full=args.full,
        shards=shards,
        fts=cfg.sync.fts and not args.no_fts,
        batch_size=args.batch_size or cfg.sync.batch_size,
        limit=args.limit,
        quiet=args.quiet,
        progress_secs=args.progress_secs or cfg.sync.progress_secs,
        fts_only=args.fts_only,
        fts_repair=getattr(args, "fts_repair", False),
    )
    sync = Sync(cfg, opts, db_path=target)
    stats = sync.run()
    print(json.dumps(stats, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_embed(args: argparse.Namespace) -> int:
    """t4: chunk + embed messages / file texts into the local FAISS index."""
    from .embed import Embedder, EmbedOptions

    cfg = _cfg(args)
    opts = EmbedOptions(
        rebuild=args.rebuild,
        backfill=args.backfill,
        status=args.status,
        months=args.months,
        batch_size=args.batch_size,
        limit=args.limit,
        max_seconds=args.max_seconds,
        since=args.since,
        model=args.model,
        threads=args.threads,
        compact=bool(getattr(args, "compact", False)),
        shard=int(str(args.shard).split("/")[0]) if args.shard else 0,
        shards=int(str(args.shard).split("/")[1]) if args.shard else 1,
        quiet=args.quiet,
        progress_secs=args.progress_secs or cfg.sync.progress_secs,
    )
    target = Path(args.db).expanduser() if args.db else None
    emb = Embedder(cfg, opts, db_path=target)
    if args.compact:
        print(json.dumps(emb.compact(), ensure_ascii=False, indent=2))
        return 0
    if args.status:
        print(json.dumps(emb.status(), ensure_ascii=False, indent=2))
        return 0
    stats = emb.run()
    print(json.dumps(stats, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    """Retrieval: FTS5 keyword always, semantic layer as it grows, RRF fusion."""
    from .search import SearchOptions, Searcher, main_text, to_json

    cfg = _cfg(args)
    types: list[str] = []
    for chunk in (args.type or []):
        types += [part.strip() for part in str(chunk).split(",") if part.strip()]
    exts: list[str] = []
    for chunk in (getattr(args, "ext", None) or []):
        exts += [part.strip().lstrip(".") for part in str(chunk).split(",") if part.strip()]
    opts = SearchOptions(
        query=args.query,
        mode=args.mode,
        limit=args.limit,
        offset=args.offset,
        page=args.page,
        chat=args.chat,
        after=_parse_ts(args.since) if args.since else args.after,
        before=_parse_ts(args.until) if args.until else args.before,
        types=types or None,
        sender=args.sender,
        context=args.context,
        highlight=not args.no_highlight,
        json=args.json,
        semantic_k=args.semantic_k,
        has_attachments=bool(getattr(args, "has_attachments", False)),
        group_only=bool(getattr(args, "group", False)),
        exts=exts or None,
        min_size=getattr(args, "min_size", None),
        max_size=getattr(args, "max_size", None),
        w_fts=float(getattr(args, "w_fts", 1.0)),
        w_vec=float(getattr(args, "w_vec", 1.0)),
        db=args.db,
    )
    searcher = Searcher(cfg, opts, db_path=Path(args.db).expanduser() if args.db else None)
    if args.stats:
        print(json.dumps(searcher.db.stats(), ensure_ascii=False, indent=2))
        return 0
    result = searcher.run()
    if args.json:
        print(to_json(result))
        return 0
    tty = sys.stdout.isatty()
    print(main_text(result, highlight=bool(args.no_highlight is False and tty),
                    context=args.context, messenger=searcher.db))
    return 0 if result["hits"] else 1


def cmd_files(args: argparse.Namespace) -> int:
    """t3: index attachments and extract text into assets.db."""
    from .files import FilesOptions, FilesSync, ThumbGen, ThumbOptions, files_stats

    cfg = _cfg(args)
    target = Path(args.db).expanduser() if args.db else None
    if args.files_command == "stats":
        payload = files_stats(target or cfg.paths.assets_db)
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0
    if args.files_command == "find":
        from .search import Messenger, render_files

        messenger = Messenger(cfg, target)
        exts: list[str] = []
        for chunk in (args.ext or []):
            exts += [part.strip().lstrip(".") for part in str(chunk).split(",") if part.strip()]
        result = messenger.files(
            args.query or "", ext=exts or None, kind=args.kind,
            min_size=args.min_size, max_size=args.max_size, chat=args.chat,
            since=_parse_ts(args.since) if args.since else None,
            until=_parse_ts(args.until) if args.until else None,
            limit=args.limit or 20, offset=args.offset or 0,
            include_dups=bool(getattr(args, "all_dups", False)))
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        else:
            print(render_files(result))
        return 0 if result.get("items") else 1
    if args.files_command == "thumbs":
        opts = ThumbOptions(
            kind=args.kind,
            db=args.db,
            limit=args.limit,
            since=args.since,
            force=args.force,
            size=args.size,
            quality=args.quality,
            workers=max(1, args.workers),
            quiet=args.quiet,
            progress_secs=args.progress_secs or cfg.sync.progress_secs,
        )
        stats = ThumbGen(cfg, opts, db_path=target).run()
        print(json.dumps(stats, ensure_ascii=False, indent=2, default=str))
        return 0
    if args.files_command == "decode":
        since = _parse_ts(args.since) if getattr(args, "since", None) else None
        opts = FilesOptions(
            sources=(),
            no_extract=True,
            decode_v2=True,
            decode_limit=args.limit,
            decode_since=since,
            decode_retry_failed=args.retry_failed,
            thumbs=not args.no_thumbs,
            ocr=args.ocr,
            ocr_limit=args.ocr_limit,
            workers=max(1, args.workers),
            quiet=args.quiet,
            progress_secs=args.progress_secs or cfg.sync.progress_secs,
            light=True,
        )
        stats = FilesSync(cfg, opts, db_path=target).run()
        print(json.dumps(stats, ensure_ascii=False, indent=2, default=str))
        return 0
    sources = tuple(s.strip() for s in args.sources.split(",") if s.strip()) if args.sources \
        else ("files", "images", "videos", "voice")
    bad = [s for s in sources if s not in ("files", "images", "videos", "voice")]
    if bad:
        print(f"invalid --sources: {','.join(bad)}", file=sys.stderr)
        return 2
    opts = FilesOptions(
        full=args.full,
        sources=sources,
        db=args.db,
        workers=max(1, args.workers),
        limit=args.limit,
        extract_limit=args.extract_limit,
        no_extract=args.no_extract,
        thumbs=args.thumbs,
        thumb_limit=args.thumb_limit,
        ocr=args.ocr,
        ocr_limit=args.ocr_limit,
        probe_video=not args.no_probe,
        rehash=args.rehash,
        quiet=args.quiet,
        progress_secs=args.progress_secs or cfg.sync.progress_secs,
        since_days=getattr(args, "since_days", None),
        light=getattr(args, "light", False),
    )
    stats = FilesSync(cfg, opts, db_path=target).run()
    print(json.dumps(stats, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    """[t8] realtime daemon; --status prints state, otherwise runs the loop."""
    from .watch import Watch, WatchOptions, format_status, watch_status

    cfg = load_config(args.config)
    target = getattr(args, "db", None)
    if getattr(args, "status", False):
        payload = watch_status(cfg, target)
        if getattr(args, "json", False):
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        else:
            print(format_status(payload))
        return 0 if payload.get("running") else 1
    wechat_v = detect_wechat_version(configured_app_path=_wechat_app_config(cfg))
    if not wechat_v.get("supported"):
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "wechatVersion": wechat_v, "error": "WECHAT_VERSION_BLOCKED"},
                             ensure_ascii=False, indent=2))
        else:
            print(format_status(wechat_v), file=sys.stderr)
            print("已阻止自动刷新/监听：微信版本未通过预检。", file=sys.stderr)
        return 3
    sources = tuple(s.strip() for s in args.sources.split(",") if s.strip()) if args.sources \
        else ("files", "images", "videos", "voice")
    bad = [s for s in sources if s not in ("files", "images", "videos", "voice")]
    if bad:
        print("invalid --sources: " + ",".join(bad), file=sys.stderr)
        return 2
    opts = WatchOptions(
        db=target,
        interval=max(0.2, args.interval),
        debounce=max(0.0, args.debounce),
        files_every=max(5.0, args.files_every),
        since_days=args.since_days,
        sources=sources,
        extract=not args.no_extract,
        extract_limit=args.extract_limit,
        thumbs=args.thumbs,
        refresh=not args.no_refresh,
        refresh_cmd=args.refresh_cmd,
        refresh_days=args.refresh_days,
        once=args.once,
        max_cycles=args.max_cycles,
        max_seconds=args.max_seconds,
        quiet=args.quiet,
    )
    result = Watch(cfg, opts).run()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result.get("ok") else 1


def cmd_show(args: argparse.Namespace) -> int:
    """[t5] one message by message_id, with context and attachments."""
    from .search import Messenger, render_show

    cfg = _cfg(args)
    messenger = Messenger(cfg, Path(args.db).expanduser() if args.db else None)
    try:
        data = messenger.show(args.message_id, context=args.context)
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return 0
    print(render_show(data))
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    """[t5] corpus overview: chat ranking, monthly trend, file types, coverage."""
    from .search import Messenger, fmt_time, human_size

    cfg = _cfg(args)
    payload = Messenger(cfg, Path(args.db).expanduser() if args.db else None).stats(top=args.top)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0

    def num(value) -> str:
        return "{:,}".format(int(value)) if isinstance(value, int) else str(value)

    print("db          %s" % payload["db"])
    print("messages    %s   chats %s   fts rows %s" % (
        num(payload["messages"]), num(payload["chats"]), num(payload["fts_rows"])))
    print("attachments %s   texts %s (%s chars, fts %s)" % (
        num(payload["attachments"]), num(payload["texts"]["rows"]),
        num(payload["texts"]["chars"]), num(payload["texts"]["fts_rows"])))
    vec = payload.get("vector") or {}
    if vec.get("vector_ready"):
        print("vectors     %s chunks   covered %s / %s messages (%.2f%%)   model %s" % (
            num(vec.get("chunks")), num(vec.get("covered_messages")),
            num(vec.get("messages_total")), float(vec.get("coverage_pct") or 0),
            vec.get("model")))
    print("\n会话排行 top %d" % len(payload["top_chats"]))
    for i, chat in enumerate(payload["top_chats"], start=1):
        print("  %2d. %-30s %9s   最后 %s" % (
            i, (chat.get("chat_name") or chat["chat_id"])[:30], num(chat["messages"]),
            fmt_time(chat.get("last_time"))))
    print("\n消息趋势（近 12 个月）")
    for row in payload["monthly"][:12]:
        print("  %s  %s" % (row["month"], num(row["messages"])))
    print("\n消息类型")
    from .search import _type_label
    for row in payload["types"]:
        print("  %-10s %s" % (_type_label(row["base_type"], row["appmsg_type"]), num(row["n"])))
    print("\n文件类型（去重后）")
    for row in payload["file_exts"]:
        print("  %-8s %7s  %10s" % (row["ext"], num(row["n"]), human_size(row["bytes"])))
    dedup = payload["dedup"]
    print("\n去重：%s 簇 / %s 个重复文件，省 %s" % (
        num(dedup["clusters"]), num(dedup["duplicates"]), human_size(dedup["bytes_saved"])))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    """t9: local single-page search UI, bound to 127.0.0.1 only."""
    from .webui import make_backend, run_server

    kind = "fixture" if args.fixture is not None else "db"
    cfg = None if kind == "fixture" else _cfg(args)
    if kind == "db" and cfg is not None:
        try:
            from pathlib import Path as _P
            from .db import init_db
            target_db = _P(args.db).expanduser() if args.db else cfg.paths.assets_db
            if not _P(target_db).is_file():
                init_db(target_db, SCHEMA_PATH)
                print(f"init-db    : created empty index at {target_db}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"init-db    : failed: {exc}", flush=True)
    if kind == "db" and cfg is not None:
        try:
            from . import people as _people
            _people.ensure_people_prewarm(cfg)
        except Exception:  # noqa: BLE001 - prewarm must never block serving
            pass
    backend = make_backend(kind, cfg=cfg, db=args.db, fixture=args.fixture,
                           vectors=not args.no_vectors)
    if args.no_warmup:
        backend.start_warmup = lambda: None       # debugging / benchmarks
    elif kind == "db":
        # Preload the three things that made a cold first query cost 11 s: the ONNX
        # model (~3.1 s), the faiss index (~0.7 s) and jieba (~3.6 s).  Doing this
        # before the socket accepts means every client sees a warm server; the async
        # warmup thread still handles the cheap meta/index caches afterwards.
        try:
            from .search import warm
            info = warm(cfg, args.db)
            print("warm       : model %sms vectors %sms jieba %sms" % (
                info.get("model_ms"), info.get("vectors_ms"), info.get("jieba_ms")), flush=True)
            # The async warmup thread would redo exactly this work, and it competes
            # with the first real query for the GIL and the SQLite page cache (the
            # first request measured 3.5 s with it running, 8 ms once it settled).
            backend.start_warmup = lambda: None
        except Exception as exc:                      # serving must still start
            print("warm       : failed: %s" % exc, flush=True)
    return run_server(backend, args.host, args.port, args.open)


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _stub(owner: str):
    def run(args: argparse.Namespace) -> int:
        print(NOT_READY.format(owner=owner), file=sys.stderr)
        return 2

    return run


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="wca",
        description="WeChat chat-asset toolkit — local-only indexing, hybrid search, attachment export.",
    )
    ap.add_argument("--version", action="version", version=f"wca {__version__}")
    ap.add_argument("--config", metavar="PATH", help="path to config.toml")
    sub = ap.add_subparsers(dest="command", metavar="<command>")

    p_conf = sub.add_parser("config", help="print the resolved configuration as JSON")
    p_conf.set_defaults(func=cmd_config)

    p_paths = sub.add_parser("paths", help="print key data paths")
    p_paths.set_defaults(func=cmd_paths)

    p_init = sub.add_parser("init-db", help="create assets.db from schema.sql")
    p_init.add_argument("--db", metavar="PATH", help="override assets.db path")
    p_init.set_defaults(func=cmd_init_db)

    p_search = sub.add_parser("search", help="[t4/t5] keyword + semantic search over messages")
    p_search.add_argument("query", nargs="?", default="", help="search text")
    p_search.add_argument("--mode", default="auto", choices=["auto", "fts", "hybrid", "semantic"],
                          help="auto = FTS first, add vectors when available (default)")
    p_search.add_argument("--limit", type=int, default=20, help="hits per page")
    p_search.add_argument("--offset", type=int, default=0, help="skip N fused hits")
    p_search.add_argument("--page", type=int, default=None, help="1-based page (overrides --offset)")
    p_search.add_argument("--chat", metavar="CHAT", help="chat_id, or display-name substring")
    p_search.add_argument("--after", type=int, metavar="TS", help="only messages at/after this unix ts")
    p_search.add_argument("--before", type=int, metavar="TS", help="only messages at/before this unix ts")
    p_search.add_argument("--type", action="append", metavar="T",
                          help="base type(s): text, image, file, app, video, voice ... "
                               "(repeatable or comma-separated)")
    p_search.add_argument("--since", metavar="DATE", help="from date (YYYY-MM-DD, 'YYYY-MM-DD HH:MM' or unix ts)")
    p_search.add_argument("--until", metavar="DATE", help="to date (inclusive)")
    p_search.add_argument("--ext", action="append", metavar="EXT",
                          help="only hits whose message carries this file extension "
                               "(pdf, docx, xlsx ... repeatable)")
    p_search.add_argument("--min-size", type=int, default=None, metavar="BYTES",
                          help="only hits with an attachment of at least this size")
    p_search.add_argument("--max-size", type=int, default=None, metavar="BYTES")
    p_search.add_argument("--has-attachments", action="store_true",
                          help="only hits that carry at least one attachment")
    p_search.add_argument("--group", action="store_true", help="only group chats")
    p_search.add_argument("--w-fts", type=float, default=1.0, metavar="W", help="BM25 weight in RRF (default 1.0)")
    p_search.add_argument("--w-vec", type=float, default=1.0, metavar="W", help="vector weight in RRF (default 1.0)")
    p_search.add_argument("--sender", metavar="NAME", help="sender wxid or name substring")
    p_search.add_argument("--context", type=int, default=0, metavar="N",
                          help="also show N neighbouring messages per hit")
    p_search.add_argument("--semantic-k", type=int, default=0, help="vector candidates to pull before fusion")
    p_search.add_argument("--no-highlight", action="store_true", help="plain snippets")
    p_search.add_argument("--json", action="store_true", help="machine-readable JSON")
    p_search.add_argument("--stats", action="store_true", help="print corpus stats and exit")
    p_search.add_argument("--db", metavar="PATH", help="override assets.db path")
    p_search.set_defaults(func=cmd_search)

    p_doc = sub.add_parser("doctor", help="check data sources, deps and assets.db");
    p_doc.set_defaults(func=cmd_doctor)

    p_sync = sub.add_parser("sync", help="[t2] incrementally ingest message DBs into assets.db")
    p_sync.add_argument("--full", action="store_true",
                        help="rebuild messages + messages_fts from scratch")
    p_sync.add_argument("--db", metavar="PATH", help="override assets.db path")
    p_sync.add_argument("--shards", metavar="LIST", help="only these shard numbers, e.g. 0,9")
    p_sync.add_argument("--no-fts", action="store_true", help="skip FTS re-index")
    p_sync.add_argument("--fts-only", action="store_true",
                        help="rebuild messages_fts from the messages table only")
    p_sync.add_argument("--fts-repair", action="store_true",
                        help="index only the messages missing from messages_fts")
    p_sync.add_argument("--batch-size", type=int, default=None, help="rows per commit")
    p_sync.add_argument("--limit", type=int, default=None, help="stop after N messages")
    p_sync.add_argument("--quiet", action="store_true", help="no progress output")
    p_sync.add_argument("--progress-secs", type=float, default=None,
                        help="seconds between progress lines")
    p_sync.set_defaults(func=cmd_sync)

    p_embed = sub.add_parser("embed", help="[t4] chunk + embed messages/files into the local vector index")
    p_embed.add_argument("--db", metavar="PATH", help="override assets.db path")
    p_embed.add_argument("--rebuild", action="store_true",
                         help="drop all chunks + vectors and start over")
    p_embed.add_argument("--backfill", action="store_true",
                         help="embed history older than the L1 window, month by month (newest first)")
    p_embed.add_argument("--compact", action="store_true",
                         help="drop orphan vectors (chunk row never committed) and rebuild the index")
    p_embed.add_argument("--status", action="store_true",
                         help="print coverage / throughput / ETA and exit")
    p_embed.add_argument("--months", type=int, default=12,
                         help="L1 window in months (0 = all history, default 12)")
    p_embed.add_argument("--limit", type=int, default=None,
                         help="stop after N newly embedded rows (smoke tests)")
    p_embed.add_argument("--batch-size", type=int, default=None, help="texts per inference batch")
    p_embed.add_argument("--max-seconds", type=float, default=None,
                         help="time-box this run; it stays resumable")
    p_embed.add_argument("--since", type=int, default=None,
                         help="epoch seconds: also embed messages newer than this")
    p_embed.add_argument("--shard", default=None, metavar="I/N",
                         help="run only shard I of N chats (two processes, one per shard, "
                              "each with its own vector store; links/files run single-process)")
    p_embed.add_argument("--threads", type=int, default=0,
                         help="onnxruntime intra-op threads (0 = config/auto)")
    p_embed.add_argument("--model", default=None, help="override the embedding model name")
    p_embed.add_argument("--quiet", action="store_true")
    p_embed.add_argument("--progress-secs", type=float, default=None)
    p_embed.set_defaults(func=cmd_embed)

    p_files = sub.add_parser("files", help="[t3] index attachments (files/images/videos) + extract text")
    fsub = p_files.add_subparsers(dest="files_command", metavar="<sync|stats>")
    p_fsync = fsub.add_parser("sync", help="scan attachment sinks, upsert rows, dedupe, extract text")
    p_fsync.add_argument("--db", metavar="PATH", help="override assets.db path")
    p_fsync.add_argument("--sources", metavar="LIST",
                         help="subset of files,images,videos,voice (default: all)")
    p_fsync.add_argument("--full", action="store_true",
                         help="re-extract rows already marked done/failed")
    p_fsync.add_argument("--workers", type=int, default=2,
                         help="parallel hashing/extraction workers (default 2)")
    p_fsync.add_argument("--limit", type=int, default=None, help="cap files scanned per sink")
    p_fsync.add_argument("--extract-limit", type=int, default=None, help="cap texts extracted")
    p_fsync.add_argument("--no-extract", action="store_true", help="index only, skip text extraction")
    p_fsync.add_argument("--thumbs", action="store_true", help="make 512px thumbnails for plain images")
    p_fsync.add_argument("--thumb-limit", type=int, default=None)
    p_fsync.add_argument("--ocr", action="store_true", help="run tesseract OCR on plain images")
    p_fsync.add_argument("--ocr-limit", type=int, default=200)
    p_fsync.add_argument("--no-probe", action="store_true", help="skip ffprobe on videos")
    p_fsync.add_argument("--rehash", action="store_true", help="recompute hashes even if size+mtime match")
    p_fsync.add_argument("--quiet", action="store_true")
    p_fsync.add_argument("--progress-secs", type=float, default=None)
    p_fsync.add_argument("--since-days", type=int, default=None, metavar="N",
                         help="only scan month dirs from the last N days (YYYY-MM granularity)")
    p_fsync.add_argument("--light", action="store_true",
                         help="skip full-table dedupe/aggregates (watch cycles)")
    p_fsync.set_defaults(func=cmd_files)
    p_fstats = fsub.add_parser("stats", help="print attachment / extraction statistics")
    p_fstats.add_argument("--db", metavar="PATH", help="override assets.db path")
    p_fstats.set_defaults(func=cmd_files)
    p_fthumb = fsub.add_parser("thumbs", help="generate image thumbnails / video first frames")
    p_fthumb.add_argument("--db", metavar="PATH", help="override assets.db path")
    p_fthumb.add_argument("--kind", choices=("image", "video", "all"), default="image",
                          help="what to render (default image)")
    p_fthumb.add_argument("--limit", type=int, default=None, help="cap rows per kind")
    p_fthumb.add_argument("--since", metavar="YYYY-MM-DD", default=None,
                          help="only rows with msg_time on/after this date")
    p_fthumb.add_argument("--force", action="store_true", help="rebuild existing thumbs")
    p_fthumb.add_argument("--size", type=int, default=320, help="long edge in px (default 320)")
    p_fthumb.add_argument("--quality", type=int, default=80, help="webp quality (default 80)")
    p_fthumb.add_argument("--workers", type=int, default=2, help="parallel image workers")
    p_fthumb.add_argument("--quiet", action="store_true")
    p_fthumb.add_argument("--progress-secs", type=float, default=None)
    p_fthumb.set_defaults(func=cmd_files)
    p_fdecode = fsub.add_parser(
        "decode", help="decrypt WeChat V2 images into cache (+thumbs/OCR), resumable")
    p_fdecode.add_argument("--db", metavar="PATH", help="override assets.db path")
    p_fdecode.add_argument("--limit", type=int, default=None,
                           help="cap V2 rows decoded in this run (default: all pending)")
    p_fdecode.add_argument("--since", metavar="YYYY-MM-DD", default=None,
                           help="only rows with msg_time on/after this date")
    p_fdecode.add_argument("--workers", type=int, default=2, help="parallel decode/OCR workers")
    p_fdecode.add_argument("--no-thumbs", action="store_true",
                           help="skip webp thumbnail generation after decoding")
    p_fdecode.add_argument("--ocr", action="store_true",
                           help="also run tesseract OCR on decoded/plain images")
    p_fdecode.add_argument("--ocr-limit", type=int, default=None,
                           help="cap OCR rows (default: all pending)")
    p_fdecode.add_argument("--retry-failed", action="store_true",
                           help="clear previous decode errors and retry them")
    p_fdecode.add_argument("--quiet", action="store_true")
    p_fdecode.add_argument("--progress-secs", type=float, default=None)
    p_fdecode.set_defaults(func=cmd_files)
    p_ffind = fsub.add_parser("find", help="find attachments by file name or extracted text")
    p_ffind.add_argument("query", nargs="?", default="", help="keyword over extracted text / file name")
    p_ffind.add_argument("--db", metavar="PATH", help="override assets.db path")
    p_ffind.add_argument("--ext", action="append", metavar="EXT",
                         help="pdf, docx, xlsx ... (repeatable or comma-separated)")
    p_ffind.add_argument("--kind", default=None, help="file | image | video | voice")
    p_ffind.add_argument("--min-size", type=int, default=None, metavar="BYTES")
    p_ffind.add_argument("--max-size", type=int, default=None, metavar="BYTES")
    p_ffind.add_argument("--chat", metavar="CHAT", help="chat_id or display-name substring")
    p_ffind.add_argument("--since", metavar="DATE", help="from date (YYYY-MM-DD or unix ts)")
    p_ffind.add_argument("--until", metavar="DATE", help="to date (inclusive)")
    p_ffind.add_argument("--limit", type=int, default=20)
    p_ffind.add_argument("--offset", type=int, default=0)
    p_ffind.add_argument("--dups", action="store_true", dest="all_dups",
                         help="include duplicate copies (default: canonical only)")
    p_ffind.add_argument("--json", action="store_true", help="machine-readable JSON")
    p_ffind.set_defaults(func=cmd_files, files_command="find")
    p_files.set_defaults(func=cmd_files, files_command="sync")

    p_serve = sub.add_parser("serve", help="[t9] start the local web UI (127.0.0.1 only)")
    p_serve.add_argument("--fixture", nargs="?", const="", default=None, metavar="PATH",
                         help="serve the demo JSON sample instead of assets.db")
    p_serve.add_argument("--db", metavar="PATH", help="override assets.db path")
    p_serve.add_argument("--host", default="127.0.0.1",
                         help="bind address; only loopback addresses are accepted")
    p_serve.add_argument("--port", type=int, default=0,
                         help="port (default 0 = bind a free port and print the URL)")
    p_serve.add_argument("--no-vectors", action="store_true",
                         help="force the keyword-only (degraded) path")
    p_serve.add_argument("--no-warmup", action="store_true",
                         help="skip the background model/index warmup")
    p_serve.add_argument("--open", action="store_true", help="open the browser once")
    p_serve.set_defaults(func=cmd_serve)

    p_show = sub.add_parser("show", help="[t5] one message with context and attachments")
    p_show.add_argument("message_id", help="chat_id:db_shard:local_id")
    p_show.add_argument("--db", metavar="PATH", help="override assets.db path")
    p_show.add_argument("--context", type=int, default=2, metavar="N",
                        help="neighbouring messages before/after (default 2)")
    p_show.add_argument("--json", action="store_true", help="machine-readable JSON")
    p_show.set_defaults(func=cmd_show)

    p_stats = sub.add_parser("stats", help="[t5] corpus stats: chat ranking, trend, file types")
    p_stats.add_argument("--db", metavar="PATH", help="override assets.db path")
    p_stats.add_argument("--top", type=int, default=15, metavar="N", help="chats in the ranking")
    p_stats.add_argument("--json", action="store_true", help="machine-readable JSON")
    p_stats.set_defaults(func=cmd_stats)

    p_wv = sub.add_parser("wechat-version", help="read-only WeChat version preflight (key setup gate)")
    p_wv.add_argument("--app", metavar="PATH", help="override WeChat.app path (default /Applications/WeChat.app)")
    p_wv.add_argument("--json", action="store_true", help="machine-readable JSON")
    p_wv.set_defaults(func=cmd_wechat_version)

    p_ks = sub.add_parser("key-setup", help="gated key-setup entry point (version preflight; capture pending)")
    p_ks.add_argument("--app", metavar="PATH", help="override WeChat.app path")
    p_ks.add_argument("--json", action="store_true", help="machine-readable JSON")
    p_ks.set_defaults(func=cmd_key_setup)

    p_ki = sub.add_parser("key-import", help="protected CLI: import/rotate the WeChat master key into Keychain")
    p_ki.add_argument("--account", help="WeChat account directory id (default: paths.json accountId)")
    p_ki.add_argument("--service", default="com.treemoir.keys", help="Keychain service name")
    p_ki.add_argument("--app", metavar="PATH", help="override WeChat.app path for version preflight")
    p_ki.add_argument("--stdin", action="store_true", help="read the key from stdin instead of getpass")
    p_ki.add_argument("--json", action="store_true", help="machine-readable JSON")
    p_ki.set_defaults(func=cmd_key_import)

    p_watch = sub.add_parser("watch", help="[t8] realtime daemon: mirror refresh + incremental sync")
    p_watch.add_argument("--db", metavar="PATH", help="override assets.db path")
    p_watch.add_argument("--status", action="store_true", help="print watcher status and exit")
    p_watch.add_argument("--once", action="store_true", help="run one cycle, then exit")
    p_watch.add_argument("--interval", type=float, default=2.0,
                         help="poll interval for live DB stats in seconds (default 2)")
    p_watch.add_argument("--debounce", type=float, default=3.0,
                         help="quiet period after the last write before syncing (default 3)")
    p_watch.add_argument("--files-every", type=float, default=90.0,
                         help="attachment pass period in seconds (default 90)")
    p_watch.add_argument("--since-days", type=int, default=45,
                         help="attachment month window in days (default 45)")
    p_watch.add_argument("--sources", metavar="LIST",
                         help="subset of files,images,videos,voice (default: all)")
    p_watch.add_argument("--no-extract", action="store_true", help="index attachments without text extraction")
    p_watch.add_argument("--extract-limit", type=int, default=100)
    p_watch.add_argument("--thumbs", action="store_true", help="also render thumbnails for new media")
    p_watch.add_argument("--no-refresh", action="store_true", help="do not refresh the wechat-mcp mirror")
    p_watch.add_argument("--refresh-cmd", metavar="CMD",
                         help="mirror refresh command (default scripts/wechat_refresh.sh)")
    p_watch.add_argument("--refresh-days", type=int, default=90)
    p_watch.add_argument("--max-cycles", type=int, default=None, help="stop after N sync cycles")
    p_watch.add_argument("--max-seconds", type=float, default=None,
                         help="stop after N seconds (soak tests)")
    p_watch.add_argument("--quiet", action="store_true")
    p_watch.add_argument("--json", action="store_true", help="machine-readable result")
    p_watch.set_defaults(func=cmd_watch)

    stubs = {
        "attachments": ("t4", "list / locate attachments"),
        "export": ("t5", "export chats or attachment bundles"),
    }
    for name, (owner, help_text) in stubs.items():
        sp = sub.add_parser(name, help=f"[{owner}] {help_text}")
        sp.set_defaults(func=_stub(owner))
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        ap.print_help()
        return 0
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
