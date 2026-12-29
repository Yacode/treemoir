#!/usr/bin/env python3
"""One-time migration: copy existing WCA production data into the app's own store.

- Copies production-only artifacts (assets.db, vectors, models, thumbs).
- Preserves all vectors/chunks/cursors as-is (no re-chunk, no re-embed).
- Only rewrites the vector-store absolute path in embed_state/coverage.json.
- Writes app-owned config.toml + paths.json without touching legacy tool files.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine/appsupport"))
from common import INT8_DIRNAME, KEYCHAIN_SERVICE, MODEL_SLUG, render_config, toml_str  # noqa: E402


def copy_tree_clone(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        shutil.rmtree(dst)
    # APFS clone: near-instant, copies on write; fall back to a normal copy.
    r = subprocess.run(["cp", "-cR", str(src), str(dst)], capture_output=True, text=True)
    if r.returncode != 0:
        shutil.copytree(src, dst)


def sqlite_backup(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    for side in ("-wal", "-shm"):
        sp = Path(str(dst) + side)
        if sp.exists():
            sp.unlink()
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=60)
    d = sqlite3.connect(str(dst))
    try:
        with d:
            s.backup(d, pages=0, sleep=0.05)
        d.execute("PRAGMA journal_mode=WAL")
        d.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        d.close()
        s.close()
    os.chmod(dst, 0o600)


def sql_scalar(conn: sqlite3.Connection, sql: str, default=0):
    try:
        row = conn.execute(sql).fetchone()
        return row[0] if row and row[0] is not None else default
    except sqlite3.Error:
        return default


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default=os.environ.get("WCA_LEGACY_SOURCE", ""), help="optional legacy data dir")
    ap.add_argument("--home", default=os.environ.get("WECHAT_INDEX_HOME") or str(Path.home() / "Library/Application Support/Treemoir"))
    ap.add_argument("--force", action="store_true", help="overwrite an existing migrated assets.db/vectors")
    args = ap.parse_args()

    source = Path(args.source).expanduser().resolve()
    home = Path(args.home).expanduser().resolve()
    src_data = source / "data"
    src_db = src_data / "assets.db"
    if not src_db.is_file():
        print(f"source assets.db not found: {src_db}", file=sys.stderr)
        return 1
    old_cfg_path = source / "config.toml"
    old_cfg = tomllib.loads(old_cfg_path.read_text(encoding="utf-8"))
    old_paths = old_cfg.get("paths", {})
    old_wechat_root = Path(old_paths.get("wechat_root", ""))
    account_id = old_wechat_root.name
    data_root = old_wechat_root.parent
    if not account_id or not data_root:
        print("could not determine wxid account from source config.toml", file=sys.stderr)
        return 1

    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    data_dir = home / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    for sub in ("logs", "tmp", "plain", "data"):
        (home / sub).mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(home / sub, 0o700)
        except OSError:
            pass
    dest_db = data_dir / "assets.db"
    if dest_db.exists() and not args.force:
        print(f"destination already has assets.db: {dest_db} (use --force to replace)", file=sys.stderr)
        return 2

    print(f"[1/5] snapshot assets.db -> {dest_db}")
    sqlite_backup(src_db, dest_db)

    print("[2/5] copy vectors (APFS clone, byte-for-byte, no re-embedding)")
    copy_tree_clone(src_data / "vectors", data_dir / "vectors")
    # Old 4.1G data/accept is an acceptance copy, never part of production.
    (data_dir / "accept").exists() and shutil.rmtree(data_dir / "accept", ignore_errors=True)

    print("[3/5] copy model cache and thumbnails")
    copy_tree_clone(src_data / "models", data_dir / "models")
    # Ensure the exact int8 model directory resolves inside work_dir/models.
    int8_dest = data_dir / "models" / INT8_DIRNAME
    if not (int8_dest / "model_optimized.onnx").is_file():
        copy_tree_clone(ROOT / "engine/models" / INT8_DIRNAME, int8_dest)
    copy_tree_clone(src_data / "thumbs", data_dir / "thumbs")

    print("[4/5] rewrite app-owned paths in migrated metadata")
    vector_store = data_dir / "vectors" / MODEL_SLUG
    vectors_meta = json.loads((vector_store / "meta.json").read_text(encoding="utf-8"))
    coverage_path = vector_store / "coverage.json"
    coverage = {}
    if coverage_path.is_file():
        coverage = json.loads(coverage_path.read_text(encoding="utf-8"))
        if coverage.get("store"):
            coverage["store"] = str(vector_store)
            cov_tmp = coverage_path.with_suffix(".json.tmp")
            cov_tmp.write_text(json.dumps(coverage, ensure_ascii=False), encoding="utf-8")
            cov_tmp.replace(coverage_path)

    conn = sqlite3.connect(str(dest_db))
    try:
        old_store = conn.execute("SELECT value FROM embed_state WHERE key='store'").fetchone()
        old_store = old_store[0] if old_store else None
        conn.execute("INSERT OR REPLACE INTO embed_state(key,value) VALUES('store',?)", (str(vector_store),))
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        rows = {
            "messages": sql_scalar(conn, "SELECT count(*) FROM messages"),
            "messages_fts": sql_scalar(conn, "SELECT count(*) FROM messages_fts"),
            "chats": sql_scalar(conn, "SELECT count(*) FROM chats WHERE msg_count > 0"),
            "chunks": sql_scalar(conn, "SELECT count(*) FROM chunks"),
            "chunk_members": sql_scalar(conn, "SELECT count(*) FROM chunk_members"),
            "embed_pending": sql_scalar(conn, "SELECT count(*) FROM embed_pending"),
            "max_chunk_id": sql_scalar(conn, "SELECT max(chunk_id) FROM chunks"),
            "embed_updated_at": sql_scalar(conn, "SELECT value FROM embed_state WHERE key='updated_at'", ""),
        }
        if old_store:
            rows["old_store"] = old_store
    finally:
        conn.close()

    vec_bytes = (vector_store / "vectors.f32").stat().st_size
    ids_bytes = (vector_store / "ids.i64").stat().st_size
    dim = int(vectors_meta.get("dim", 512))
    vec_count = vec_bytes // (dim * 4)
    ids_count = ids_bytes // 8
    faiss_ok = (vector_store / "index.faiss").is_file()
    verification = {
        "vector_meta_count": vectors_meta.get("count"),
        "vector_f32_rows": vec_count,
        "ids_rows": ids_count,
        "faiss_index_exists": faiss_ok,
        "coverage_pct": coverage.get("coverage_pct"),
        "chunks": rows["chunks"],
        "messages": rows["messages"],
    }
    ok = (
        vec_bytes % (dim * 4) == 0
        and ids_bytes % 8 == 0
        and vec_count == ids_count
        and faiss_ok
        and rows["messages"] > 0
        and rows["chunks"] > 0
    )
    print("verification:", json.dumps(verification, ensure_ascii=False))
    if not ok:
        print("migration verification failed; old data was not modified", file=sys.stderr)
        return 3

    print("[5/5] write app config.toml + paths.json")
    config_text = render_config(home, data_root, account_id)
    cfg_dest = home / "config.toml"
    if cfg_dest.exists():
        # Keep a copy of any prior config for debugging.
        shutil.copy2(cfg_dest, cfg_dest.with_suffix(".toml.bak"))
    cfg_dest.write_text(config_text, encoding="utf-8")
    os.chmod(cfg_dest, 0o600)
    paths = {
        "home": str(home),
        "dataRoot": str(data_root),
        "plainRoot": str(home / "plain"),
        "accountId": account_id,
        "keychainService": KEYCHAIN_SERVICE,
        "accounts": [account_id],
        "migratedFrom": str(src_data),
        "updatedAt": __import__("datetime").datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    pp = home / "paths.json"
    if pp.exists():
        shutil.copy2(pp, pp.with_suffix(".json.bak"))
    pp.write_text(json.dumps(paths, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(pp, 0o600)
    report = {
        "ok": True,
        "home": str(home),
        "config": str(cfg_dest),
        "accountId": account_id,
        "dataRoot": str(data_root),
        "vectorStore": str(vector_store),
        "verification": verification,
        "pending": rows["embed_pending"],
        "embedUpdatedAt": rows["embed_updated_at"],
    }
    (home / "migration-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(home / "migration-report.json", 0o600)
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
