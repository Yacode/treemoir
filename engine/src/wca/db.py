"""assets.db helpers. The DDL contract lives in the repo-root schema.sql."""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schema.sql"


def connect(db_path: str | Path, busy_timeout_ms: int = 30000) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    # Long FTS rebuilds + a reader on another connection can make SQLite return
    # SQLITE_BUSY on a checkpoint; wait instead of aborting the whole sync.
    # The realtime loop passes a short timeout so a busy embed run fails fast
    # into its retry path instead of stalling the whole cycle.
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def checkpoint(conn: sqlite3.Connection, mode: str = "TRUNCATE") -> tuple[int, int, int] | None:
    """Best-effort WAL checkpoint so long runs do not leave a huge -wal behind.

    Returns SQLite's (busy, log_frames, checkpointed_frames) row, or None when
    another writer holds the lock (the caller should not fail because of it).
    """
    try:
        row = conn.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
    except sqlite3.OperationalError:
        return None
    return tuple(row) if row is not None else None


def fts_create_sql(schema_path: str | Path | None = None) -> str:
    """The `CREATE VIRTUAL TABLE messages_fts` statement, taken from schema.sql."""
    sql = Path(schema_path or SCHEMA_PATH).read_text(encoding="utf-8")
    lines = sql.splitlines()
    start = None
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.upper().startswith("CREATE VIRTUAL TABLE") and "messages_fts" in line:
            start = i
            break
    if start is None:
        raise LookupError("messages_fts DDL not found in schema.sql")
    out: list[str] = []
    for line in lines[start:]:
        out.append(line)
        if line.rstrip().endswith(";"):
            break
    return "\n".join(out)


def recreate_fts(conn: sqlite3.Connection, schema_path: str | Path | None = None) -> None:
    """Drop and recreate messages_fts (FTS5 payload changes need a rebuild)."""
    conn.execute("DROP TABLE IF EXISTS messages_fts")
    conn.executescript(fts_create_sql(schema_path))
    conn.commit()


# Columns added after the first schema.sql revision. schema.sql already declares
# them (fresh databases get them in CREATE TABLE); existing databases need an
# ALTER before schema.sql's indexes on those columns can run.
COLUMN_MIGRATIONS: dict[str, dict[str, str]] = {
    "messages": {
        "ingest_seq": "INTEGER",
    },
    "attachments": {
        "sha256": "TEXT",
        "mime": "TEXT",
        "mapping_kind": "TEXT",
        "mapping_confidence": "REAL",
        "meta_json": "TEXT",
        "thumb_path": "TEXT",
        "decoded_path": "TEXT",
        "extract_state": "TEXT NOT NULL DEFAULT 'pending'",
        "ocr_status": "TEXT NOT NULL DEFAULT 'none'",
    },
}


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def apply_migrations(conn: sqlite3.Connection) -> list[str]:
    """Add columns declared in COLUMN_MIGRATIONS to pre-existing tables."""
    added: list[str] = []
    for table, columns in COLUMN_MIGRATIONS.items():
        if not _table_exists(conn, table):
            continue
        present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns.items():
            if name not in present:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
                added.append(f"{table}.{name}")
    return added


def init_db(db_path: str | Path, schema_path: str | Path | None = None) -> Path:
    """Create the database from schema.sql (idempotent: all DDL uses IF NOT EXISTS)."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    schema_sql = Path(schema_path or SCHEMA_PATH).read_text(encoding="utf-8")
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        apply_migrations(conn)
        conn.executescript(schema_sql)
        conn.commit()
    finally:
        conn.close()
    return db_path


def ensure_people_activity_index(db_path: str | Path) -> bool:
    """Best-effort creation of the covering index used by People recent_me/recent_other.

    Runs on the app's own writable mirror DB in a short-lived connection; never
    touches WeChat data. Returns True when the index exists afterwards.
    """
    path = Path(db_path)
    if not path.is_file():
        return False
    conn = None
    try:
        conn = sqlite3.connect(str(path), timeout=10)
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("CREATE INDEX IF NOT EXISTS messages_activity_idx ON messages(chat_id, is_sender, create_time)")
        conn.commit()
        row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='messages_activity_idx'").fetchone()
        return row is not None
    except sqlite3.Error:
        return False
    finally:
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass
