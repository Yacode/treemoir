"""t3 file/attachment indexer.

Scans the three attachment sinks of the WeChat 4.x account directory:
  * msg/file/<YYYY-MM>/<name>        -- chat files, mapped to appmsg type=6 messages
  * msg/attach/<hash>/<YYYY-MM>/Img  -- images (.dat), mapped to chat by md5(username)
  * msg/video/<YYYY-MM>/<hex>.mp4    -- videos, mapped approximately by month

Everything lands in assets.db (attachments / file_texts / file_texts_fts):
  * sha256 + md5 content hashes, size, mtime, mime-ish ext
  * mapping_kind (exact | approx | ghost) + mapping_confidence
  * decrypt_state for .dat images (plain / xor / v1 / v2_locked)
  * extracted full text for pdf/docx/xlsx/pptx/txt/... (resumable, per-file errors kept)
  * sha256 duplicate clusters via attachments.dup_of

Run with 'wca files sync' / inspect with 'wca files stats'.
"""
from __future__ import annotations

import bisect
import concurrent.futures as cf
import datetime
import hashlib
import html
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
import threading
import time
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .config import Config
from .db import SCHEMA_PATH, checkpoint, connect, init_db
from .wxmsg import md5_username, parse_appmsg

# Text files we know how to extract. doc/xls/ppt (legacy binary) and archives are
# recorded as skipped with a reason instead of silently ignored.
TEXT_EXTS = {
    "pdf", "docx", "xlsx", "pptx", "doc", "txt", "md", "csv", "json", "log", "xml",
    "html", "htm", "yaml", "yml", "ini", "cfg", "conf", "py", "js", "ts",
    "java", "sql", "sh", "bat", "rtf", "srt", "vtt",
}
TEXT_ORDER = ["docx", "xlsx", "pptx", "pdf", "doc", "txt", "md", "csv"]
MAGIC_JPEG = b"\xff\xd8\xff"
MAGIC_PNG = b"\x89PNG\r\n\x1a\n"
MAGIC_GIF = b"GIF8"
MAGIC_WXGF = b"wxgf"
MAGIC_V2 = b"\x07\x08V2"


def _now() -> int:
    return int(time.time())


def _month(ts: int | None) -> str:
    return time.strftime("%Y-%m", time.localtime(ts)) if ts else ""


def _month_start(month: str) -> int | None:
    """Epoch of the first day of a YYYY-MM month directory (local time)."""
    try:
        return int(time.mktime(time.strptime(month + "-01", "%Y-%m-%d")))
    except (TypeError, ValueError):
        return None


def _clean_name(name: str) -> str:
    return unicodedata.normalize("NFC", html.unescape(name or "")).strip()


def _hash_file(path: str | Path) -> tuple[str, str]:
    """(sha256, md5) of the file bytes, streamed."""
    h256 = hashlib.sha256()
    hmd5 = hashlib.md5()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h256.update(chunk)
            hmd5.update(chunk)
    return h256.hexdigest(), hmd5.hexdigest()


def _decode_text(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _read_magic(path: Path, n: int = 24) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read(n)
    except OSError:
        return b""


def sniff_dat(path: Path) -> tuple[str, str, dict[str, Any]]:
    """Classify a WeChat .dat image. Returns (decrypt_state, ext, meta)."""
    head = _read_magic(path)
    if not head:
        return "n/a", "dat", {"error": "unreadable"}
    if head.startswith(MAGIC_JPEG):
        return "plain", "jpg", {}
    if head.startswith(MAGIC_PNG):
        return "plain", "png", {}
    if head.startswith(MAGIC_GIF):
        return "plain", "gif", {}
    if head.startswith(MAGIC_WXGF):
        return "plain", "wxgf", {"format": "wxgf"}
    if head.startswith(MAGIC_V2):
        return "v2_locked", "dat", {"format": "v2"}
    # Legacy single-byte XOR: try every key on the first bytes.
    for key in range(1, 256):
        x = bytes(b ^ key for b in head[:8])
        if x.startswith(MAGIC_JPEG) or x.startswith(MAGIC_PNG) or x.startswith(MAGIC_GIF):
            ext = "jpg" if x.startswith(MAGIC_JPEG) else ("png" if x.startswith(MAGIC_PNG) else "gif")
            return "xor", ext, {"xor_key": key}
    return "n/a", "dat", {"format": "unknown", "head_hex": head[:8].hex()}


# ------------------------------------------------------------------ text extraction


_FITZ_LOCK = threading.Lock()


def _extract_pdf(path: Path, max_chars: int) -> dict[str, Any]:
    try:
        import fitz  # PyMuPDF
    except Exception as exc:  # pragma: no cover
        raise RuntimeError(f"pymupdf unavailable: {exc}") from exc
    # MuPDF is not thread-safe: opening two documents at once from the extraction
    # ThreadPoolExecutor segfaults the interpreter (observed in pytest with 2 threads).
    # Serialize the whole open/read/close window; PDF text extraction is not the hot path.
    with _FITZ_LOCK:
        return _extract_pdf_locked(fitz, path, max_chars)


def _extract_pdf_locked(fitz, path: Path, max_chars: int) -> dict[str, Any]:
    doc = fitz.open(path)
    try:
        if doc.needs_pass:
            raise RuntimeError("encrypted pdf (password required)")
        pages = doc.page_count
        parts: list[str] = []
        size = 0
        for i in range(pages):
            try:
                text = doc[i].get_text("text")
            except Exception:
                continue
            if not text:
                continue
            parts.append(text)
            size += len(text)
            if size >= max_chars:
                break
        text = "\n".join(parts)
        return {"extractor": "pymupdf", "text": text, "pages": pages,
                "truncated": int(len(text) > max_chars)}
    finally:
        doc.close()


def _extract_pypdf(path: Path, max_chars: int) -> dict[str, Any]:
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception as exc:
            raise RuntimeError("encrypted pdf (password required)") from exc
    parts: list[str] = []
    size = 0
    for page in reader.pages:
        try:
            t = page.extract_text() or ""
        except Exception:
            t = ""
        if t:
            parts.append(t)
            size += len(t)
        if size >= max_chars:
            break
    return {"extractor": "pypdf", "text": "\n".join(parts),
            "pages": len(reader.pages), "truncated": int(size > max_chars)}


def _extract_docx(path: Path, max_chars: int) -> dict[str, Any]:
    from docx import Document
    doc = Document(str(path))
    parts: list[str] = [p.text for p in doc.paragraphs if p.text]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text for c in row.cells if c.text]
            if cells:
                parts.append("\t".join(cells))
    text = "\n".join(parts)
    return {"extractor": "python-docx", "text": text, "pages": None,
            "truncated": int(len(text) > max_chars)}


def _extract_xlsx(path: Path, max_chars: int) -> dict[str, Any]:
    from openpyxl import load_workbook
    wb = load_workbook(str(path), read_only=True, data_only=True)
    parts: list[str] = []
    size = 0
    sheets = 0
    try:
        for ws in wb.worksheets:
            sheets += 1
            parts.append(f"## {ws.title}")
            for row in ws.iter_rows(values_only=True):
                cells = [str(c) for c in row if c is not None and str(c).strip()]
                if not cells:
                    continue
                line = "\t".join(cells)
                parts.append(line)
                size += len(line) + 1
                if size >= max_chars:
                    break
            if size >= max_chars:
                break
    finally:
        wb.close()
    text = "\n".join(parts)
    return {"extractor": "openpyxl", "text": text, "pages": sheets,
            "truncated": int(len(text) > max_chars)}


_PPTX_TEXT_RE = re.compile(r"<a:t>(.*?)</a:t>", re.S)


def _extract_pptx(path: Path, max_chars: int) -> dict[str, Any]:
    """python-pptx is not a dependency; slide XML is enough for full text."""
    parts: list[str] = []
    size = 0
    slide_count = 0
    with zipfile.ZipFile(path) as zf:
        names = sorted(
            (n for n in zf.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)),
            key=lambda n: int(re.search(r"(\d+)", n.split("/")[-1]).group(1)),
        )
        slide_count = len(names)
        for name in names:
            raw = zf.read(name).decode("utf-8", "replace")
            for frag in _PPTX_TEXT_RE.findall(raw):
                frag = html.unescape(re.sub(r"<[^>]+>", "", frag)).strip()
                if frag:
                    parts.append(frag)
                    size += len(frag)
                    if size >= max_chars:
                        break
            if size >= max_chars:
                break
    text = "\n".join(parts)
    return {"extractor": "pptx-xml", "text": text, "pages": slide_count,
            "truncated": int(len(text) > max_chars)}


def _extract_textutil(p: Path, max_chars: int) -> dict[str, Any]:
    """Legacy .doc via macOS textutil (no extra dependency)."""
    proc = subprocess.run(
        ["textutil", "-convert", "txt", "-stdout", str(p)],
        capture_output=True, timeout=120, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace")[:300])
    text = proc.stdout.decode("utf-8", "replace")
    return {"extractor": "textutil", "text": text[:max_chars], "pages": None,
            "truncated": int(len(text) > max_chars)}


def extract_file(path: str | Path, ext: str, max_chars: int) -> dict[str, Any]:
    """Extract text from one file. Raises on failure; caller records the error."""
    p = Path(path)
    ext = ext.lower()
    if ext == "pdf":
        try:
            return _extract_pdf(p, max_chars)
        except Exception:
            return _extract_pypdf(p, max_chars)
    if ext == "doc":
        # Legacy Word: macOS ships textutil, so no LibreOffice/antiword needed.
        return _extract_textutil(p, max_chars)
    if ext == "docx":
        return _extract_docx(p, max_chars)
    if ext == "xlsx":
        return _extract_xlsx(p, max_chars)
    if ext == "pptx":
        return _extract_pptx(p, max_chars)
    if ext in TEXT_EXTS:
        # Read at most ~4x the character budget to bound memory/time.
        budget = max(4096, max_chars * 4)
        raw = p.read_bytes()[:budget]
        text = _decode_text(raw).replace("\x00", "")
        return {"extractor": "plain", "text": text, "pages": None,
                "truncated": int(len(text) > max_chars)}
    raise RuntimeError(f"unsupported ext: {ext}")


@dataclass
class FilesOptions:
    full: bool = False
    sources: tuple[str, ...] = ("files", "images", "videos", "voice")
    db: str | None = None
    workers: int = 2
    limit: int | None = None
    extract_limit: int | None = None
    no_extract: bool = False
    thumbs: bool = False
    thumb_limit: int | None = None
    ocr: bool = False
    ocr_limit: int | None = 200
    ocr_since: int | None = None
    # V2 encrypted images: decode into work_dir/decoded (see wca.wxmedia)
    decode_v2: bool = False
    decode_limit: int | None = None
    decode_since: int | None = None
    decode_retry_failed: bool = False
    probe_video: bool = True
    rehash: bool = False
    quiet: bool = False
    progress_secs: float = 10.0
    # Only look at month directories >= this many days back (YYYY-MM granularity).
    # Used by the watch daemon so a cycle touches recent months instead of all 879 hash dirs.
    since_days: int | None = None
    # Skip the full-table aggregates (collect_stats/_dedupe) that cost ~20s even when
    # nothing changed; watch cycles only need the rows they just wrote.
    light: bool = False

class FilesSync:
    def __init__(self, cfg: Config, opts: FilesOptions | None = None,
                 echo=print, db_path: str | Path | None = None):
        self.cfg = cfg
        self.opts = opts or FilesOptions()
        self.paths = cfg.paths
        self.db_path = Path(db_path or self.opts.db or cfg.paths.assets_db)
        self.echo = (lambda *a, **k: None) if self.opts.quiet else echo
        self.conn: sqlite3.Connection | None = None
        self._t0 = time.time()
        self._last_progress = 0.0
        self.stats: dict[str, Any] = {
            "scanned": {}, "upserted": 0, "hash_bytes": 0, "errors": 0,
        }
        self._file_msgs: dict[tuple[str, str], list[dict[str, Any]]] = {}
        # Fallbacks for files whose month directory does not match the message month
        # (received files are stored under the *download* month): declared md5 is
        # exact evidence, a globally unique file name is only approximate.
        self._file_md5: dict[str, list[dict[str, Any]]] = {}
        self._file_titles: dict[str, list[dict[str, Any]]] = {}
        self._img_msgs: dict[tuple[str, str], list[tuple[int, int, int]]] = {}
        self._video_msgs: dict[str, list[tuple[int, str, int, int]]] = {}
        self._chat_by_md5: dict[str, str] = {}
        self._started = _now()

    # ---------------------------------------------------------- setup
    def run(self) -> dict[str, Any]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        init_db(self.db_path, SCHEMA_PATH)
        self.conn = connect(self.db_path)
        try:
            self._migrate()
            self._load_reference()
            if "files" in self.opts.sources:
                self._index_files()
            if "images" in self.opts.sources:
                self._index_images()
            if "videos" in self.opts.sources:
                self._index_videos()
            if "voice" in self.opts.sources:
                self._index_voice()
            if self.opts.decode_v2:
                self._decode_pending()
            if not self.opts.light:
                self._dedupe()
            if not self.opts.no_extract:
                self._extract_pending()
            if self.opts.thumbs and any(self.opts.sources):
                self._make_thumbs()
            if self.opts.ocr:
                self._ocr_pending()
            self.conn.commit()
            stats = self._light_stats() if self.opts.light else self.collect_stats()
            stats["seconds"] = round(time.time() - self._t0, 1)
            self._record_state(stats)
            return stats
        finally:
            if self.conn is not None:
                # Long indexes/extracts leave many frames in -wal; fold them back
                # so readers (web UI) and the next run see a small WAL.
                checkpoint(self.conn)
                self.conn.close()

    def _light_stats(self) -> dict[str, Any]:
        # collect_stats() runs several full-table GROUP BYs over 170k attachments
        # (~20s). A watch cycle only needs the counters it just produced.
        assert self.conn is not None
        stats: dict[str, Any] = {
            "sources": list(self.opts.sources),
            "scanned": dict(self.stats.get("scanned", {})),
            "upserted": int(self.stats.get("upserted", 0)),
            "unchanged": int(self.stats.get("unchanged", 0)),
            "errors": int(self.stats.get("errors", 0)),
            "extracted": dict(self.stats.get("extracted", {})),
            "light": True,
        }
        for key in ("extracted", "thumbs", "decode", "ocr"):
            if key in self.stats and isinstance(self.stats[key], dict):
                stats[key] = dict(self.stats[key])
        return stats

    def _migrate(self) -> None:
        assert self.conn is not None
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(attachments)")}
        additions = {
            "sha256": "TEXT",
            "mapping_kind": "TEXT",
            "mapping_confidence": "REAL",
            "meta_json": "TEXT",
            "thumb_path": "TEXT",
            "decoded_path": "TEXT",
            "extract_state": "TEXT NOT NULL DEFAULT 'pending'",
            "ocr_status": "TEXT NOT NULL DEFAULT 'none'",
        }
        for name, ddl in additions.items():
            if name not in cols:
                self.conn.execute(f"ALTER TABLE attachments ADD COLUMN {name} {ddl}")
        self.conn.execute("CREATE INDEX IF NOT EXISTS attachments_sha_idx ON attachments(sha256)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS attachments_name_idx ON attachments(file_name, size)")
        # Gallery first paint: ORDER BY msg_time DESC, attachment_id DESC LIMIT 60.
        # Without this index SQLite sorts all 169k attachments (≈4 s cold).
        self.conn.execute("CREATE INDEX IF NOT EXISTS attachments_time_idx"
                          " ON attachments(msg_time, attachment_id)")
        self.conn.commit()

    def _load_reference(self) -> None:
        assert self.conn is not None
        for row in self.conn.execute("SELECT chat_id, md5 FROM chats"):
            if row["md5"]:
                self._chat_by_md5[row["md5"]] = row["chat_id"]

        rows = self.conn.execute(
            "SELECT chat_id, db_shard, local_id, create_time, sender_name, "
            "raw_content, content FROM messages WHERE appmsg_type='6'"
        ).fetchall()
        for row in rows:
            raw = row["raw_content"] or ""
            app = parse_appmsg(raw) if raw else None
            title = _clean_name(app.title) if app else ""
            if not title:
                content = row["content"] or ""
                m = re.match(r"^\[文件\]\s*(.*?)(?:\s+\([0-9.]+ [KMG]B\))?$", content)
                title = _clean_name(m.group(1)) if m else ""
            if not title:
                continue
            entry = {
                "chat_id": row["chat_id"],
                "db_shard": row["db_shard"],
                "local_id": row["local_id"],
                "ts": row["create_time"],
                "sender_name": row["sender_name"],
                "declared_md5": (app.md5 or "").lower() if app else "",
                "declared_size": app.size if app else None,
                "title": title,
            }
            self._file_msgs.setdefault((_month(row["create_time"]), title), []).append(entry)
            self._file_titles.setdefault(title, []).append(entry)
            if entry["declared_md5"]:
                self._file_md5.setdefault(entry["declared_md5"], []).append(entry)

        for row in self.conn.execute(
            "SELECT chat_id, db_shard, local_id, create_time FROM messages WHERE base_type=3"
        ):
            key = (row["chat_id"], _month(row["create_time"]))
            self._img_msgs.setdefault(key, []).append(
                (row["create_time"], row["local_id"], row["db_shard"]))
        for lst in self._img_msgs.values():
            lst.sort()

    # ---------------------------------------------------------- helpers
    def _progress(self, stage: str, **kw: Any) -> None:
        now = time.time()
        if now - self._last_progress < self.opts.progress_secs:
            return
        self._last_progress = now
        bits = " ".join(f"{k}={v}" for k, v in kw.items())
        self.echo(f"[files:{stage}] {bits} elapsed={now - self._t0:.0f}s")

    def _existing(self, abs_path: str) -> dict[str, Any] | None:
        assert self.conn is not None
        row = self.conn.execute(
            "SELECT attachment_id, size, mtime, sha256, content_md5, text_status, "
            "extract_state, decrypt_state, kind, text_chars, ocr_status, meta_json, "
            "mapping_kind "
            "FROM attachments WHERE abs_path=?",
            (abs_path,),
        ).fetchone()
        return dict(row) if row else None

    def _upsert(self, data: dict[str, Any]) -> int:
        assert self.conn is not None
        if not data.get("mime"):
            guess = data.get("file_name") or data.get("abs_path") or ""
            data["mime"] = mimetypes.guess_type(str(guess))[0]
        cols = [
            "kind", "chat_id", "local_id", "msg_time", "rel_path", "abs_path",
            "file_name", "ext", "mime", "size", "mtime", "content_md5", "sha256",
            "declared_md5", "mapping", "mapping_kind", "mapping_confidence",
            "mapping_note", "decrypt_state", "text_status", "extract_state",
            "ocr_status", "text_chars", "meta_json",
        ]
        values = [data.get(c) for c in cols]
        placeholders = ",".join("?" for _ in cols)
        updates = ",".join(f"{c}=excluded.{c}" for c in cols
                           if c not in ("kind", "abs_path", "text_status",
                                        "extract_state", "text_chars", "ocr_status"))
        sql = (f"INSERT INTO attachments ({','.join(cols)}) VALUES ({placeholders}) "
               f"ON CONFLICT(abs_path) DO UPDATE SET {updates} "
               f"RETURNING attachment_id")
        row = self.conn.execute(sql, values).fetchone()
        return int(row[0])

    @staticmethod
    def _unchanged(existing: dict[str, Any] | None, st: os.stat_result,
                   sha: str) -> bool:
        """Skip the write when the row already reflects this exact file + mapping."""
        return bool(
            existing and sha and existing.get("sha256") == sha
            and existing.get("size") == st.st_size
            and existing.get("mtime") == int(st.st_mtime)
            and existing.get("mapping_kind")
            # Re-evaluate ghosts: a later mapping rule may resolve them.
            and existing.get("mapping_kind") != "ghost"
        )

    def _reuse_hash(self, existing: dict[str, Any] | None,
                    st: os.stat_result) -> tuple[str, str] | None:
        """Reuse a stored hash when size+mtime still match (incremental runs)."""
        if (not self.opts.rehash and existing and existing.get("sha256")
                and existing.get("size") == st.st_size
                and existing.get("mtime") == int(st.st_mtime)):
            return existing["sha256"], existing.get("content_md5") or ""
        return None

    def _hash_or_reuse(self, path: Path, st: os.stat_result,
                       existing: dict[str, Any] | None) -> tuple[str, str]:
        reused = self._reuse_hash(existing, st)
        if reused is not None:
            return reused
        sha, md5 = _hash_file(path)
        self.stats["hash_bytes"] = self.stats.get("hash_bytes", 0) + st.st_size
        return sha, md5

    # ---------------------------------------------------------- files
    def _cutoff_month(self) -> str | None:
        if not self.opts.since_days:
            return None
        day = datetime.datetime.now() - datetime.timedelta(days=int(self.opts.since_days))
        return day.strftime("%Y-%m")

    def _month_recent(self, name: str) -> bool:
        cut = self._cutoff_month()
        return cut is None or name >= cut

    def _index_files(self) -> None:
        root = self.paths.files_dir
        if not root.is_dir():
            self.echo(f"[files] missing {root}")
            return
        # Some received files live one level deeper (msg/file/<YYYY-MM>/<群名>/<file>),
        # so walk every month directory recursively instead of globbing two levels.
        paths: list[Path] = []
        with os.scandir(root) as months:
            for month in months:
                if not month.is_dir() or not self._month_recent(month.name):
                    continue
                for dirpath, _dirnames, filenames in os.walk(month.path):
                    paths.extend(Path(dirpath) / name for name in filenames)
        paths.sort()
        if self.opts.limit:
            paths = paths[: self.opts.limit]
        self.stats["scanned"]["files"] = len(paths)
        done = 0
        with cf.ThreadPoolExecutor(max_workers=max(1, self.opts.workers)) as pool:
            for chunk_start in range(0, len(paths), 128):
                chunk = paths[chunk_start:chunk_start + 128]
                items: list[tuple[Path, os.stat_result, dict[str, Any] | None]] = []
                for path in chunk:
                    try:
                        st = path.stat()
                    except OSError:
                        continue
                    items.append((path, st, self._existing(str(path))))
                need = [it for it in items if self._reuse_hash(it[2], it[1]) is None]
                fresh = dict(zip(
                    (str(it[0]) for it in need),
                    pool.map(lambda it: self._hash_path(it[0]), need),
                ))
                for path, st, existing in items:
                    reused = self._reuse_hash(existing, st)
                    sha, md5 = reused if reused else fresh.get(str(path), ("", ""))
                    done += 1
                    if self._unchanged(existing, st, sha):
                        self.stats["unchanged"] = self.stats.get("unchanged", 0) + 1
                        continue
                    self._upsert_file(path, st, sha, md5)
                    self.stats["upserted"] += 1
                if self.conn:
                    self.conn.commit()
                self._progress("files", scanned=done, total=len(paths))
        self.echo(f"[files] msg/file indexed: {done} files")

    def _hash_path(self, path: Path) -> tuple[str, str]:
        try:
            return _hash_file(path)
        except OSError:
            return "", ""

    def _upsert_file(self, path: Path, st: os.stat_result, sha: str, md5: str) -> None:
        rel = str(path.relative_to(self.paths.wechat_root))
        name = path.name
        parts = path.relative_to(self.paths.files_dir).parts
        month = parts[0] if parts else path.parent.name
        ext = path.suffix.lower().lstrip(".")
        candidates = self._file_msgs.get((month, _clean_name(name)), [])
        chosen = None
        mapping_kind = "ghost"
        confidence = 0.0
        note = ""
        if candidates:
            mapping_kind = "exact"
            by_md5 = [c for c in candidates if c["declared_md5"] and c["declared_md5"] == md5]
            if by_md5:
                chosen = by_md5[0]
                confidence = 1.0
                note = (f"{len(candidates)} messages reference this name; matched declared md5"
                        if len(candidates) > 1 else "matched declared md5")
            elif len(candidates) == 1:
                chosen = candidates[0]
                confidence = 0.9
                note = "matched by file name + month (XML message has no md5)"
            else:
                chosen = min(candidates, key=lambda c: abs((c["ts"] or 0) - st.st_mtime))
                confidence = 0.8
                note = f"{len(candidates)} messages reference this name; picked nearest mtime"
        elif md5 and (by_hash := self._file_md5.get(md5.lower())):
            # Same bytes as a message's declared <md5>, even though name/month differ:
            # msg/file/<YYYY-MM>/ is the download month, which can lag the send time.
            chosen = min(by_hash, key=lambda c: abs((c["ts"] or 0) - st.st_mtime))
            chats = {c["chat_id"] for c in by_hash}
            mapping_kind = "exact"
            confidence = 1.0 if len(chats) == 1 else 0.85
            note = ("matched declared md5" if len(chats) == 1 else
                    f"matched declared md5 ({len(chats)} chats share these bytes; nearest mtime)")
        elif (by_title := self._file_titles.get(_clean_name(name))) and len(
                {c["chat_id"] for c in by_title}) == 1:
            # Unique file name in the whole mirror and the same bytes are not known:
            # attribute to its only chat, but keep it approximate.
            chosen = min(by_title, key=lambda c: abs((c["ts"] or 0) - st.st_mtime))
            mapping_kind = "approx"
            confidence = 0.55
            note = ("only message with this file name in the mirror; month directory differs"
                    " (download month != send month)")
        else:
            note = "no appmsg type=6 message matched (file may predate the local mirror)"
        existing = self._existing(str(path))
        text_status = existing["text_status"] if existing else "pending"
        extract_state = existing["extract_state"] if existing else "pending"
        self._upsert({
            "kind": "file",
            "chat_id": chosen["chat_id"] if chosen else None,
            # approx means "same chat, no message-level link": leave local_id empty
            # so the UI cannot offer a "jump to message" action.
            "local_id": (chosen["local_id"] if chosen and mapping_kind == "exact" else None),
            "msg_time": chosen["ts"] if chosen else None,
            "rel_path": rel,
            "abs_path": str(path),
            "file_name": name,
            "ext": ext,
            "size": st.st_size,
            "mtime": int(st.st_mtime),
            "content_md5": md5 or None,
            "sha256": sha or None,
            "declared_md5": chosen["declared_md5"] if chosen else None,
            "mapping": "exact" if mapping_kind == "exact" else "unknown",
            "mapping_kind": mapping_kind,
            "mapping_confidence": confidence,
            "mapping_note": note,
            "decrypt_state": "n/a",
            "text_status": text_status,
            "extract_state": extract_state,
            "ocr_status": "none",
            "text_chars": existing["text_chars"] if existing else 0,
            "meta_json": None,
        })

    # ---------------------------------------------------------- images
    def _index_images(self) -> None:
        root = self.paths.attach_dir
        if not root.is_dir():
            self.echo(f"[files] missing {root}")
            return
        # os.scandir is ~5x faster than root.glob('*/*/Img/*.dat') across the 879
        # hash directories / 160k images; the glob cost dominated short runs.
        files: list[Path] = []
        with os.scandir(root) as hash_dirs:
            for hash_dir in hash_dirs:
                if not hash_dir.is_dir():
                    continue
                with os.scandir(hash_dir.path) as months:
                    for month in months:
                        if not month.is_dir() or not self._month_recent(month.name):
                            continue
                        img_dir = os.path.join(month.path, "Img")
                        if not os.path.isdir(img_dir):
                            continue
                        with os.scandir(img_dir) as entries:
                            files.extend(Path(e.path) for e in entries
                                         if e.name.endswith(".dat"))
        files.sort()
        if self.opts.limit:
            files = files[: self.opts.limit]
        self.stats["scanned"]["images"] = len(files)
        done = 0
        with cf.ThreadPoolExecutor(max_workers=max(1, self.opts.workers)) as pool:
            for chunk_start in range(0, len(files), 256):
                chunk = files[chunk_start:chunk_start + 256]
                items = []
                for path in chunk:
                    try:
                        st = path.stat()
                    except OSError:
                        continue
                    items.append((path, st, self._existing(str(path))))
                need = [it for it in items if self._reuse_hash(it[2], it[1]) is None]
                fresh = dict(zip(
                    (str(it[0]) for it in need),
                    pool.map(lambda it: self._hash_path(it[0]), need),
                ))
                for path, st, existing in items:
                    reused = self._reuse_hash(existing, st)
                    sha, md5 = reused if reused else fresh.get(str(path), ("", ""))
                    done += 1
                    if self._unchanged(existing, st, sha):
                        self.stats["unchanged"] = self.stats.get("unchanged", 0) + 1
                        continue
                    self._upsert_image(path, sha, md5)
                    self.stats["upserted"] += 1
                if self.conn:
                    self.conn.commit()
                self._progress("images", scanned=done, total=len(files))
        self.echo(f"[files] msg/attach images indexed: {done} files")

    def _upsert_image(self, path: Path, sha: str, md5: str) -> None:
        try:
            st = path.stat()
        except OSError:
            return
        rel = str(path.relative_to(self.paths.wechat_root))
        parts = path.parts
        hash_dir = ""
        month = ""
        try:
            idx = parts.index("attach")
            hash_dir = parts[idx + 1]
            month = parts[idx + 2]
        except (ValueError, IndexError):
            pass
        chat_id = self._chat_by_md5.get(hash_dir)
        decrypt_state, ext, meta = sniff_dat(path)
        sample = path.stem
        variant = "thumb" if sample.endswith("_t") else ("hd" if sample.endswith("_h") else "main")
        # No per-message link exists for images: the XML md5/aeskey never matches the
        # .dat name or bytes (see docs/FILES.md) and the file mtime is the cache-copy
        # time, not the message time. chat comes from md5(username) of the attach dir
        # and the month from the directory layout, so rows are month-anchored only.
        confidence = 0.0
        note = "attach dir hash not found in contacts (deleted chat?)"
        if chat_id:
            if self._img_msgs.get((chat_id, month)):
                confidence = 0.35
                note = ("chat from md5(username), month from the attach directory; "
                        "no per-message link (md5 never matches), msg_time = month start")
            else:
                confidence = 0.2
                note = ("chat from md5(username); no image message in that month, "
                        "month from the attach directory only")
        mapping_kind = "approx" if chat_id else "ghost"
        mime = mimetypes.guess_type("x." + ext)[0] or (
            "application/x-wechat-dat" if decrypt_state == "v2_locked" else None)
        anchor = _month_start(month)
        existing = self._existing(str(path))
        ocr_status = existing["ocr_status"] if existing else "none"
        self._upsert({
            "kind": "image",
            "chat_id": chat_id,
            "local_id": None,
            "msg_time": anchor,
            "rel_path": rel,
            "abs_path": str(path),
            "file_name": path.name,
            "ext": ext,
            "mime": mime,
            "size": st.st_size,
            "mtime": int(st.st_mtime),
            "content_md5": md5 or None,
            "sha256": sha or None,
            "declared_md5": None,
            "mapping": "approx" if chat_id else "unknown",
            "mapping_kind": mapping_kind,
            "mapping_confidence": confidence,
            "mapping_note": note,
            "decrypt_state": decrypt_state,
            "text_status": "n/a",
            "extract_state": "n/a",
            "ocr_status": ocr_status,
            "text_chars": existing["text_chars"] if existing else 0,
            "meta_json": json.dumps({"variant": variant, "month": month, **meta},
                                    ensure_ascii=False),
        })

    # ---------------------------------------------------------- videos
    def _index_videos(self) -> None:
        root = self.paths.video_dir
        if not root.is_dir():
            self.echo(f"[files] missing {root}")
            return
        files = sorted(p for p in root.glob("*/*.mp4") if self._month_recent(p.parent.name))
        if self.opts.limit:
            files = files[: self.opts.limit]
        self.stats["scanned"]["videos"] = len(files)
        done = 0
        for path in files:
            existing = self._existing(str(path))
            try:
                st = path.stat()
            except OSError:
                continue
            sha, md5 = self._hash_or_reuse(path, st, existing)
            done += 1
            if self._unchanged(existing, st, sha) and (not self.opts.probe_video
                                                       or existing.get("meta_json")):
                self.stats["unchanged"] = self.stats.get("unchanged", 0) + 1
                continue
            self._upsert_video(path, st, sha, md5)
            self.stats["upserted"] += 1
            if done % 50 == 0:
                assert self.conn is not None
                self.conn.commit()
                self._progress("videos", scanned=done, total=len(files))
        assert self.conn is not None
        self.conn.commit()
        self.echo(f"[files] msg/video indexed: {done} files")

    def _upsert_video(self, path: Path, st: os.stat_result, sha: str, md5: str) -> None:
        rel = str(path.relative_to(self.paths.wechat_root))
        month = path.parent.name
        # msg/video/<YYYY-MM>/<hex>.mp4 carries neither a chat hash (unlike
        # msg/attach) nor a message link: XML md5/newmd5 never match the name or the
        # bytes and mtime is the cache-copy time. Only the month is known, so the row
        # stays chat-less (mapping_kind='ghost'); the month is kept in meta_json.
        confidence = 0.0
        note = ("month-only: msg/video has no chat hash and no message link "
                "(md5/newmd5 never match); chat stays unknown")
        anchor = _month_start(month)
        existing = self._existing(str(path))
        meta: dict[str, Any] = {}
        if existing and existing.get("meta_json"):
            try:
                meta = json.loads(existing["meta_json"] or "{}")
            except json.JSONDecodeError:
                meta = {}
        if self.opts.probe_video and "duration" not in meta:
            probed = self._probe_video(path)
            if probed:
                meta.update(probed)
        self._upsert({
            "kind": "video",
            "chat_id": None,
            "local_id": None,
            "msg_time": anchor,
            "rel_path": rel,
            "abs_path": str(path),
            "file_name": path.name,
            "ext": "mp4",
            "size": st.st_size,
            "mtime": int(st.st_mtime),
            "content_md5": md5 or None,
            "sha256": sha or None,
            "declared_md5": None,
            "mapping": "unknown",
            "mapping_kind": "ghost",
            "mapping_confidence": confidence,
            "mapping_note": note,
            "decrypt_state": "n/a",
            "text_status": "n/a",
            "extract_state": "n/a",
            "ocr_status": "none",
            "text_chars": existing["text_chars"] if existing else 0,
            "meta_json": json.dumps({"month": month, **meta}, ensure_ascii=False),
        })

    def _probe_video(self, path: Path) -> dict[str, Any]:
        env = dict(os.environ, OMP_NUM_THREADS="1")
        try:
            proc = subprocess.run(
                ["ffprobe", "-v", "error", "-threads", "1", "-print_format", "json",
                 "-show_format", "-show_streams", str(path)],
                capture_output=True, timeout=30, env=env, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return {}
        if proc.returncode != 0:
            return {"probe_error": proc.stderr.decode("utf-8", "replace")[:200]}
        try:
            data = json.loads(proc.stdout.decode("utf-8", "replace"))
        except json.JSONDecodeError:
            return {}
        out: dict[str, Any] = {}
        fmt = data.get("format") or {}
        if fmt.get("duration"):
            out["duration"] = round(float(fmt["duration"]), 3)
        if fmt.get("bit_rate"):
            out["bit_rate"] = int(fmt["bit_rate"])
        for stream in data.get("streams") or []:
            if stream.get("codec_type") == "video":
                out["width"] = stream.get("width")
                out["height"] = stream.get("height")
                out["codec"] = stream.get("codec_name")
                break
        return {k: v for k, v in out.items() if v is not None}

    # ---------------------------------------------------------- voice
    def _index_voice(self) -> None:
        assert self.conn is not None
        rows = self.conn.execute(
            "SELECT chat_id, db_shard, local_id, create_time, content FROM messages "
            "WHERE base_type=34 AND content LIKE '[语音] %'"
        ).fetchall()
        n = 0
        for row in rows:
            transcript = (row["content"] or "")[len("[语音] "):].strip()
            if not transcript:
                continue
            abs_path = (f"wechat://voice/{row['chat_id']}/"
                        f"{row['db_shard']}/{row['local_id']}")
            att_id = self._upsert({
                "kind": "voice",
                "chat_id": row["chat_id"],
                "local_id": row["local_id"],
                "msg_time": row["create_time"],
                "rel_path": None,
                "abs_path": abs_path,
                "file_name": f"voice_{row['local_id']}.txt",
                "ext": "txt",
                "size": len(transcript.encode("utf-8")),
                "mtime": None,
                "content_md5": None,
                "sha256": None,
                "declared_md5": None,
                "mapping": "exact",
                "mapping_kind": "exact",
                "mapping_confidence": 1.0,
                "mapping_note": "synthetic row: voice transcript decoded from packed_info_data f5",
                "decrypt_state": "n/a",
                "text_status": "done",
                "extract_state": "done",
                "ocr_status": "none",
                "text_chars": len(transcript),
                "meta_json": None,
            })
            self._write_text(att_id, "wechat_voice", transcript, len(transcript), None, 0, None)
            n += 1
        self.conn.commit()
        self.stats["scanned"]["voice"] = n
        self.echo(f"[files] voice transcripts indexed: {n}")

    # ---------------------------------------------------------- dedupe
    def _dedupe(self) -> None:
        assert self.conn is not None
        self.conn.execute("UPDATE attachments SET dup_of=NULL")
        rows = self.conn.execute(
            "SELECT attachment_id, sha256, size FROM attachments "
            "WHERE sha256 IS NOT NULL AND sha256<>'' ORDER BY attachment_id"
        ).fetchall()
        canonical: dict[str, int] = {}
        dups = 0
        saved = 0
        for row in rows:
            first = canonical.setdefault(row["sha256"], row["attachment_id"])
            if first != row["attachment_id"]:
                self.conn.execute(
                    "UPDATE attachments SET dup_of=? WHERE attachment_id=?",
                    (first, row["attachment_id"]))
                dups += 1
                saved += int(row["size"] or 0)
        self.conn.commit()
        self.stats["dedupe"] = {
            "sha_clusters": len(canonical),
            "duplicate_files": dups,
            "saved_bytes": saved,
        }

    # ---------------------------------------------------------- text
    def _candidates_sql(self) -> str:
        placeholders = ",".join("?" for _ in TEXT_EXTS)
        return (
            "SELECT attachment_id, abs_path, ext, file_name, size FROM attachments "
            f"WHERE kind='file' AND lower(ext) IN ({placeholders}) "
            "AND (text_status='pending' OR text_status='failed' OR ?) "
            "ORDER BY CASE lower(ext) "
            "WHEN 'docx' THEN 0 WHEN 'xlsx' THEN 1 WHEN 'pptx' THEN 2 WHEN 'pdf' THEN 3 "
            "WHEN 'txt' THEN 4 WHEN 'md' THEN 5 WHEN 'csv' THEN 6 ELSE 9 END, size DESC"
        )

    def _mark_unsupported(self) -> None:
        """Files we have no extractor for must not sit in 'pending' forever.

        Otherwise stats/UI show a growing permanent backlog (zip/doc/xls/psd/...).
        """
        assert self.conn is not None
        placeholders = ",".join("?" for _ in TEXT_EXTS)
        cur = self.conn.execute(
            "UPDATE attachments SET extract_state='skipped', text_status='skipped', "
            "meta_json=coalesce(meta_json, json_object('extract_error', "
            "'unsupported file type: .' || lower(ext))) "
            f"WHERE kind='file' AND extract_state='pending' "
            f"AND lower(coalesce(ext,'')) NOT IN ({placeholders})",
            sorted(TEXT_EXTS),
        )
        self.conn.commit()
        if cur.rowcount:
            self.stats["extract_unsupported"] = cur.rowcount
            self.echo(f"[files] marked unsupported ext: {cur.rowcount}")

    def _extract_pending(self) -> None:
        assert self.conn is not None
        self._mark_unsupported()
        sql = self._candidates_sql()
        params: list[Any] = sorted(TEXT_EXTS) + [1 if self.opts.full else 0]
        if self.opts.extract_limit:
            sql += " LIMIT ?"
            params.append(self.opts.extract_limit)
        rows = self.conn.execute(sql, params).fetchall()
        self.stats["extract_candidates"] = len(rows)
        max_chars = int(getattr(self.cfg.text, "max_chars", 200000))
        done = failed = skipped = 0
        started = time.time()
        with cf.ThreadPoolExecutor(max_workers=max(1, self.opts.workers)) as pool:
            futures = {
                pool.submit(self._extract_one, row["abs_path"], row["ext"] or "", max_chars): row
                for row in rows
            }
            for i, fut in enumerate(cf.as_completed(futures), 1):
                row = futures[fut]
                try:
                    result = fut.result()
                except Exception as exc:
                    result = {"status": "failed", "extractor": "error",
                              "error": f"{type(exc).__name__}: {exc}", "text": "",
                              "chars": 0, "pages": None, "truncated": 0}
                status = result.get("status")
                if status == "done":
                    done += 1
                elif status == "failed":
                    failed += 1
                else:
                    skipped += 1
                self._finish_one(row, result)
                if i % 25 == 0:
                    self.conn.commit()
                    self._progress("extract", done=done, failed=failed,
                                   skipped=skipped, total=len(rows))
        self.conn.commit()
        self.stats["extract"] = {"done": done, "failed": failed, "skipped": skipped,
                                  "seconds": round(time.time() - started, 1)}
        self.echo(f"[files] text extraction: done={done} failed={failed} skipped={skipped}")

    def _extract_one(self, abs_path: str, ext: str, max_chars: int) -> dict[str, Any]:
        try:
            result = extract_file(abs_path, ext, max_chars)
        except Exception as exc:
            return {"status": "failed", "extractor": "error",
                    "error": f"{type(exc).__name__}: {exc}"[:500], "text": "",
                    "chars": 0, "pages": None, "truncated": 0}
        text = unicodedata.normalize("NFC", (result.get("text") or "").replace("\x00", ""))
        if len(text) > max_chars:
            text = text[:max_chars]
            result["truncated"] = 1
        if not text.strip():
            return {"status": "skipped", "extractor": result.get("extractor") or ext,
                    "error": "no text extracted (empty or scanned/embedded-only)",
                    "text": "", "chars": 0, "pages": result.get("pages"),
                    "truncated": result.get("truncated") or 0}
        return {"status": "done", "extractor": result.get("extractor") or ext,
                "text": text, "chars": len(text), "pages": result.get("pages"),
                "truncated": result.get("truncated") or 0, "error": None}

    def _finish_one(self, row: sqlite3.Row, result: dict[str, Any]) -> None:
        assert self.conn is not None
        status = result.get("status") or "failed"
        att_id = row["attachment_id"]
        text = result.get("text") or ""
        self._write_text(att_id, result.get("extractor") or "unknown", text,
                         int(result.get("chars") or 0), result.get("pages"),
                         int(result.get("truncated") or 0), result.get("error"))
        self.conn.execute(
            "UPDATE attachments SET text_status=?, extract_state=?, text_chars=?, "
            "meta_json=coalesce(meta_json, ?) WHERE attachment_id=?",
            (status, status, int(result.get("chars") or 0),
             json.dumps({"extract_error": result.get("error")}, ensure_ascii=False)
             if result.get("error") else None, att_id))

    def _write_text(self, att_id: int, extractor: str, text: str, chars: int,
                    pages: int | None, truncated: int, error: str | None) -> None:
        assert self.conn is not None
        self.conn.execute(
            "INSERT INTO file_texts(attachment_id, extractor, text, chars, pages, "
            "truncated, error, extracted_at) VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(attachment_id) DO UPDATE SET extractor=excluded.extractor, "
            "text=excluded.text, chars=excluded.chars, pages=excluded.pages, "
            "truncated=excluded.truncated, error=excluded.error, "
            "extracted_at=excluded.extracted_at",
            (att_id, extractor, text, chars, pages, truncated, error, _now()))
        self.conn.execute("DELETE FROM file_texts_fts WHERE rowid=?", (att_id,))
        if text:
            self.conn.execute(
                "INSERT INTO file_texts_fts(rowid, text_tok, attachment_id) VALUES(?,?,?)",
                (att_id, self._tokenize(text), att_id))

    @staticmethod
    def _tokenize(text: str) -> str:
        try:
            import jieba
            return " ".join(jieba.cut(text))
        except Exception:
            return text

    # ---------------------------------------------------------- v2 media decode
    def _decode_pending(self) -> None:
        """Decrypt pending WeChat V2 images into <work_dir>/decoded (resumable)."""
        assert self.conn is not None
        from .wxmedia import MediaDecoder

        conn = self.conn
        if self.opts.decode_retry_failed:
            conn.execute(
                "UPDATE attachments SET meta_json=json_remove(coalesce(meta_json,'{}'),'$.decode_error') "
                "WHERE kind='image' AND decrypt_state='v2_locked' AND decoded_path IS NULL")
            conn.commit()
        sql = ("SELECT attachment_id, abs_path, sha256 FROM attachments "
               "WHERE kind='image' AND decrypt_state='v2_locked' AND decoded_path IS NULL "
               "AND sha256 IS NOT NULL "
               "AND json_extract(coalesce(meta_json,'{}'),'$.decode_error') IS NULL")
        params: list[Any] = []
        if self.opts.decode_since:
            sql += " AND msg_time>=?"
            params.append(self.opts.decode_since)
        sql += " ORDER BY msg_time DESC, attachment_id DESC"
        if self.opts.decode_limit:
            sql += " LIMIT ?"
            params.append(self.opts.decode_limit)
        rows = conn.execute(sql, params).fetchall()
        total = len(rows)
        if not total:
            self.stats["decode"] = {"pending": 0, "done": 0, "failed": 0, "seconds": 0.0}
            return
        started = time.time()
        decoder = MediaDecoder(self.cfg, self.db_path)
        try:
            decoder.ensure_key()
        except Exception as exc:  # noqa: BLE001
            self.stats["decode"] = {"pending": total, "done": 0, "failed": 0,
                                    "error": str(exc)[:300], "seconds": round(time.time() - started, 1)}
            self.echo(f"[files] v2 decode skipped: {exc}")
            return

        work_dir = Path(self.paths.work_dir)
        make_thumbs = bool(self.opts.thumbs)

        def work(row: sqlite3.Row) -> tuple[sqlite3.Row, dict[str, Any] | None, str | None, str | None]:
            try:
                info = decoder.decode_file(row["abs_path"], row["sha256"])
            except Exception as exc:  # noqa: BLE001 - per-file failure is data
                return row, None, None, f"{type(exc).__name__}: {exc}"[:300]
            thumb_rel = None
            if make_thumbs:
                try:
                    sha = row["sha256"]
                    out = work_dir / "thumbs" / sha[:2] / f"{sha}.webp"
                    out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    if not (out.is_file() and out.stat().st_size > 0):
                        from PIL import Image
                        with Image.open(work_dir / info["rel_path"]) as im:
                            if im.mode in ("P", "RGBA", "LA"):
                                im = im.convert("RGBA")
                            else:
                                im = im.convert("RGB")
                            im.thumbnail((320, 320))
                            im.save(out, "WEBP", quality=80, method=2)
                    thumb_rel = str(out.relative_to(work_dir))
                except Exception:  # noqa: BLE001 - thumbnail is optional
                    thumb_rel = None
            return row, info, thumb_rel, None

        done = failed = thumbs_made = 0
        with cf.ThreadPoolExecutor(max_workers=max(1, self.opts.workers)) as pool:
            for i, (row, info, thumb_rel, err) in enumerate(pool.map(work, rows), 1):
                if info:
                    if thumb_rel:
                        conn.execute(
                            "UPDATE attachments SET decoded_path=?, mime=?, thumb_path=?, meta_json=json_set("
                            "json_remove(coalesce(meta_json,'{}'),'$.thumb_reason','$.decode_error','$.thumb_error'),"
                            "'$.decoded_format',?,'$.decoded_ext',?,"
                            "'$.decoded_bytes',?,'$.decoder_version',?,'$.decoded_at',?) "
                            "WHERE attachment_id=?",
                            (info["rel_path"], mimetypes.guess_type("x." + info["ext"])[0] or "image/jpeg",
                             thumb_rel, info.get("format"), info.get("ext"), info.get("bytes"),
                             info.get("decoder_version"), _now(), row["attachment_id"]))
                        thumbs_made += 1
                    else:
                        conn.execute(
                            "UPDATE attachments SET decoded_path=?, mime=?, meta_json=json_set("
                            "json_remove(coalesce(meta_json,'{}'),'$.decode_error'),"
                            "'$.decoded_format',?,'$.decoded_ext',?,"
                            "'$.decoded_bytes',?,'$.decoder_version',?,'$.decoded_at',?) "
                            "WHERE attachment_id=?",
                            (info["rel_path"], mimetypes.guess_type("x." + info["ext"])[0] or "image/jpeg",
                             info.get("format"), info.get("ext"), info.get("bytes"),
                             info.get("decoder_version"), _now(), row["attachment_id"]))
                    done += 1
                else:
                    conn.execute(
                        "UPDATE attachments SET meta_json=json_set(coalesce(meta_json,'{}'),"
                        "'$.decode_error',?) WHERE attachment_id=?",
                        (err, row["attachment_id"]))
                    failed += 1
                if i % 20 == 0:
                    conn.commit()
                    self._progress("decode", done=done, failed=failed, total=total)
        conn.commit()
        self.stats["decode"] = {"pending": total, "done": done, "failed": failed,
                                "thumbs": thumbs_made,
                                "seconds": round(time.time() - started, 1)}
        self.echo(f"[files] v2 decode: done={done} failed={failed} thumbs={thumbs_made} "
                  f"pending={total} ({self.stats['decode']['seconds']}s)")

    # ---------------------------------------------------------- thumbs / ocr
    def _make_thumbs(self) -> None:
        # 'files sync --thumbs' shares one engine with 'wca files thumbs':
        # 320px webp, resumable, plain images only (V2 thumbs are written by
        # _decode_pending).
        assert self.conn is not None
        self.conn.commit()
        opts = ThumbOptions(kind="image", limit=self.opts.thumb_limit,
                            workers=max(1, self.opts.workers), quiet=self.opts.quiet,
                            progress_secs=self.opts.progress_secs)
        stats = ThumbGen(self.cfg, opts, echo=self.echo, db_path=self.db_path).run()
        self.stats["thumbs"] = stats.get("images", {})

    def _ocr_pending(self) -> None:
        assert self.conn is not None
        from .wxmedia import ocr_command

        engine, exe, extra_args = ocr_command(self.cfg)
        if not exe or not engine:
            self.stats["ocr"] = {"done": 0, "failed": 0, "error": "ocr engine not found"}
            self.echo("[files] ocr skipped: ocr engine not found")
            return
        sql = ("SELECT attachment_id, abs_path, decrypt_state, decoded_path FROM attachments "
               "WHERE kind='image' AND ocr_status='none' AND thumb_path IS NOT NULL "
               "AND (decrypt_state='plain' OR (decrypt_state='v2_locked' "
               "AND decoded_path IS NOT NULL))")
        params: list[Any] = []
        if self.opts.ocr_since:
            sql += " AND msg_time>=?"
            params.append(self.opts.ocr_since)
        sql += " ORDER BY attachment_id DESC"
        if self.opts.ocr_limit:
            sql += " LIMIT ?"
            params.append(self.opts.ocr_limit)
        rows = self.conn.execute(sql, params).fetchall()
        if not rows:
            self.stats["ocr"] = {"done": 0, "failed": 0}
            return
        langs = getattr(self.cfg.text, "ocr_langs", "chi_sim+eng")
        work_dir = Path(self.cfg.paths.work_dir)

        def image_path(row: sqlite3.Row) -> str | None:
            if row["decrypt_state"] == "v2_locked":
                rel = row["decoded_path"]
                p = (work_dir / rel).resolve() if rel else None
                try:
                    if p is None or work_dir.resolve() not in p.parents or not p.is_file():
                        return None
                except OSError:
                    return None
                return str(p)
            return row["abs_path"]

        env = dict(os.environ)
        env.setdefault("OMP_THREAD_LIMIT", "1")

        def work(row: sqlite3.Row) -> tuple[sqlite3.Row, str | None, str | None]:
            path = image_path(row)
            if not path:
                return row, None, "decoded image cache missing"
            try:
                if engine == "vision":
                    cmd = [exe, path, langs]
                else:
                    cmd = [exe, *extra_args, path, "stdout", "-l", langs, "--psm", "3"]
                proc = subprocess.run(
                    cmd, capture_output=True, timeout=180, check=False, env=env)
                text = proc.stdout.decode("utf-8", "replace").strip()
                if proc.returncode != 0:
                    raise RuntimeError(proc.stderr.decode("utf-8", "replace")[:200])
                return row, text, None
            except Exception as exc:  # noqa: BLE001 - per-image failure is data
                return row, None, f"{type(exc).__name__}: {exc}"[:300]

        done = failed = 0
        started = time.time()
        with cf.ThreadPoolExecutor(max_workers=max(1, self.opts.workers)) as pool:
            for i, (row, text, err) in enumerate(pool.map(work, rows), 1):
                if err is None and text is not None:
                    self._write_text(row["attachment_id"], engine, text, len(text), None, 0, None)
                    self.conn.execute(
                        "UPDATE attachments SET ocr_status='done', text_status='done', "
                        "extract_state='done', text_chars=? WHERE attachment_id=?",
                        (len(text), row["attachment_id"]))
                    done += 1
                else:
                    self.conn.execute(
                        "UPDATE attachments SET ocr_status='failed', "
                        "meta_json=json_set(coalesce(meta_json,'{}'),'$.ocr_error',?) "
                        "WHERE attachment_id=?", (err or "unknown", row["attachment_id"]))
                    failed += 1
                if i % 10 == 0:
                    self.conn.commit()
                    self._progress("ocr", done=done, failed=failed, total=len(rows))
        self.conn.commit()
        self.stats["ocr"] = {"done": done, "failed": failed,
                             "seconds": round(time.time() - started, 1)}
        self.echo(f"[files] ocr: done={done} failed={failed} ({self.stats['ocr']['seconds']}s)")

    # ---------------------------------------------------------- stats
    def collect_stats(self) -> dict[str, Any]:
        assert self.conn is not None
        conn = self.conn

        def scalar(sql: str, params: Iterable[Any] = ()) -> Any:
            row = conn.execute(sql, tuple(params)).fetchone()
            return row[0] if row else None

        by_kind = {r[0]: r[1] for r in conn.execute(
            "SELECT kind, count(*) FROM attachments GROUP BY kind ORDER BY 2 DESC")}
        by_mapping = {r[0]: r[1] for r in conn.execute(
            "SELECT coalesce(mapping_kind,'unknown'), count(*) FROM attachments "
            "GROUP BY 1 ORDER BY 2 DESC")}
        by_decrypt = {r[0]: r[1] for r in conn.execute(
            "SELECT decrypt_state, count(*) FROM attachments GROUP BY 1 ORDER BY 2 DESC")}
        by_status = {r[0]: r[1] for r in conn.execute(
            "SELECT text_status, count(*) FROM attachments WHERE kind='file' GROUP BY 1")}
        by_ext = {r[0]: r[1] for r in conn.execute(
            "SELECT lower(ext), count(*) FROM attachments WHERE kind='file' "
            "GROUP BY 1 ORDER BY 2 DESC LIMIT 20")}
        file_indexed = scalar("SELECT count(*) FROM attachments WHERE kind='file'") or 0
        dup_rows = scalar("SELECT count(*) FROM attachments WHERE dup_of IS NOT NULL") or 0
        saved = scalar("SELECT coalesce(sum(size),0) FROM attachments "
                       "WHERE dup_of IS NOT NULL") or 0
        clusters = scalar(
            "SELECT count(*) FROM (SELECT sha256 FROM attachments "
            "WHERE sha256 IS NOT NULL GROUP BY sha256 HAVING count(*)>1)") or 0
        name_size_groups = scalar(
            "SELECT count(*) FROM (SELECT lower(file_name) n, size FROM attachments "
            "WHERE kind='file' AND file_name IS NOT NULL GROUP BY n, size "
            "HAVING count(*)>1)") or 0
        text_done = scalar("SELECT count(*) FROM attachments WHERE text_status='done'") or 0
        text_failed = scalar("SELECT count(*) FROM attachments WHERE text_status='failed'") or 0
        text_skipped = scalar("SELECT count(*) FROM attachments WHERE text_status='skipped'") or 0
        text_pending = scalar("SELECT count(*) FROM attachments WHERE text_status='pending'") or 0
        chars = scalar("SELECT coalesce(sum(chars),0) FROM file_texts") or 0
        ft_rows = scalar("SELECT count(*) FROM file_texts") or 0
        fts_rows = scalar("SELECT count(*) FROM file_texts_fts") or 0
        thumb_rows = scalar("SELECT count(*) FROM attachments WHERE thumb_path IS NOT NULL") or 0
        decoded_rows = scalar("SELECT count(*) FROM attachments WHERE decoded_path IS NOT NULL") or 0
        ocr_done = scalar("SELECT count(*) FROM attachments WHERE ocr_status='done'") or 0
        total_bytes = scalar("SELECT coalesce(sum(size),0) FROM attachments") or 0
        file_bytes = scalar("SELECT coalesce(sum(size),0) FROM attachments "
                            "WHERE kind='file'") or 0
        attempted = text_done + text_failed + text_skipped
        return {
            "attachments_total": scalar("SELECT count(*) FROM attachments"),
            "by_kind": by_kind,
            "by_mapping_kind": by_mapping,
            "by_decrypt_state": by_decrypt,
            "by_ext_top20": by_ext,
            "bytes_total": total_bytes,
            "bytes_file": file_bytes,
            "file_coverage": {
                "indexed": file_indexed,
                "scanned_hint": self.stats.get("scanned", {}).get("files"),
            },
            "dedupe": {
                "sha_clusters_multi": clusters,
                "duplicate_files": dup_rows,
                "saved_bytes": saved,
                "name_size_groups": name_size_groups,
            },
            "text": {
                "file_rows_by_status": by_status,
                "file_texts_rows": ft_rows,
                "fts_rows": fts_rows,
                "chars_total": chars,
                "success_rate": round(text_done / attempted, 4) if attempted else None,
                "pending": text_pending,
            },
            "thumbs": thumb_rows,
            "decoded": decoded_rows,
            "ocr_done": ocr_done,
            "scan": self.stats.get("scanned", {}),
            "upserted": self.stats.get("upserted", 0),
            "unchanged": self.stats.get("unchanged", 0),
            "hash_gib": round(self.stats.get("hash_bytes", 0) / (1 << 30), 2),
            "errors": self.stats.get("errors", 0),
        }

    def _record_state(self, stats: dict[str, Any]) -> None:
        assert self.conn is not None
        note = json.dumps({k: stats[k] for k in ("by_kind", "text") if k in stats},
                          ensure_ascii=False)[:1000]
        self.conn.execute(
            "INSERT INTO sync_state(source, cursor_ts, rows_seen, rows_written, status, note, updated_at) "
            "VALUES('files', ?, ?, ?, 'ok', ?, ?) "
            "ON CONFLICT(source) DO UPDATE SET cursor_ts=excluded.cursor_ts, "
            "rows_seen=excluded.rows_seen, rows_written=excluded.rows_written, "
            "status=excluded.status, note=excluded.note, updated_at=excluded.updated_at",
            (_now(), self.stats.get("upserted", 0), self.stats.get("upserted", 0), note, _now()))
        self.conn.commit()


def files_stats(db_path: str | Path) -> dict[str, Any]:
    """Read-only statistics for 'wca files stats'."""
    conn = connect(db_path)
    try:
        conn.row_factory = sqlite3.Row
        sync = FilesSync.__new__(FilesSync)
        sync.conn = conn
        sync.stats = {"scanned": {}}
        return sync.collect_stats()
    finally:
        conn.close()

@dataclass
class ThumbOptions:
    kind: str = "image"            # image | video | all
    db: str | None = None
    limit: int | None = None
    since: str | None = None       # YYYY-MM-DD (local)
    force: bool = False
    size: int = 320
    quality: int = 80
    workers: int = 2
    quiet: bool = False
    progress_secs: float = 10.0


class ThumbGen:
    """Resumable thumbnail generation for plain images and video first frames.

    * images: long edge <= opts.size, webp q=opts.quality, data/thumbs/<sha2>/<sha>.webp
    * videos: first frame at 1s (0s fallback), jpeg, data/thumbs/video/<sha2>/<sha>.jpg
    * v2_locked images are never decoded; their meta_json gets thumb_reason=v2_locked
    """

    def __init__(self, cfg: Config, opts: ThumbOptions | None = None,
                 echo=print, db_path: str | Path | None = None):
        self.cfg = cfg
        self.opts = opts or ThumbOptions()
        self.paths = cfg.paths
        self.db_path = Path(db_path or self.opts.db or cfg.paths.assets_db)
        self.echo = (lambda *a, **k: None) if self.opts.quiet else echo
        self.conn: sqlite3.Connection | None = None
        self.stats: dict[str, Any] = {
            "images": {"made": 0, "failed": 0, "skipped": 0},
            "videos": {"made": 0, "failed": 0, "skipped": 0},
        }
        self._last_progress = 0.0

    # ------------------------------------------------------------ entry
    def run(self) -> dict[str, Any]:
        t0 = time.time()
        init_db(self.db_path, SCHEMA_PATH)
        self.conn = connect(self.db_path)
        try:
            if self.opts.kind in ("image", "all"):
                self._mark_v2_locked()
                self._images()
            if self.opts.kind in ("video", "all"):
                self._videos()
            self.stats["seconds"] = round(time.time() - t0, 1)
            return self.stats
        finally:
            if self.conn is not None:
                self.conn.commit()
                checkpoint(self.conn)
                self.conn.close()
                self.conn = None

    # ------------------------------------------------------------ helpers
    def _since_ts(self) -> int:
        if not self.opts.since:
            return 0
        try:
            return int(time.mktime(time.strptime(self.opts.since, "%Y-%m-%d")))
        except ValueError as exc:
            raise SystemExit(f"--since must be YYYY-MM-DD: {exc}") from exc

    def _thumb_root(self, kind: str) -> Path:
        root = self.paths.work_dir / "thumbs"
        if kind == "video":
            root = root / "video"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _progress(self, kind: str, done: int, failed: int, total: int,
                  started: float) -> None:
        now = time.time()
        if now - self._last_progress < self.opts.progress_secs and done + failed < total:
            return
        self._last_progress = now
        self.echo(f"[thumbs:{kind}] done={done} failed={failed} total={total} "
                  f"elapsed={int(now - started)}s")

    def _mark_v2_locked(self) -> None:
        assert self.conn is not None
        cur = self.conn.execute(
            "UPDATE attachments SET meta_json=json_set(coalesce(meta_json,'{}'), "
            "'$.thumb_reason','v2_locked') "
            "WHERE kind='image' AND decrypt_state='v2_locked' AND decoded_path IS NULL "
            "AND json_extract(coalesce(meta_json,'{}'),'$.decode_error') IS NOT NULL "
            "AND json_extract(coalesce(meta_json,'{}'),'$.thumb_reason') IS NULL")
        self.conn.commit()
        if cur.rowcount:
            self.echo(f"[thumbs:image] marked v2_locked (decode failed): {cur.rowcount}")

    # ------------------------------------------------------------ images
    def _images(self) -> None:
        assert self.conn is not None
        # Plain .dat bodies plus already-decoded V2 rows that still lack a thumb
        # (V2 thumbnails are normally written by FilesSync._decode_pending).
        sql = ("SELECT attachment_id, abs_path, sha256, decrypt_state, decoded_path FROM attachments "
               "WHERE kind='image' AND sha256 IS NOT NULL AND msg_time>=? "
               "AND (decrypt_state='plain' OR (decrypt_state='v2_locked' AND decoded_path IS NOT NULL))")
        if not self.opts.force:
            sql += " AND thumb_path IS NULL"
        sql += " ORDER BY attachment_id"
        params: list[Any] = [self._since_ts()]
        if self.opts.limit:
            sql += " LIMIT ?"
            params.append(self.opts.limit)
        rows = self.conn.execute(sql, params).fetchall()
        total = len(rows)
        if not total:
            self.echo("[thumbs:image] nothing to do")
            return
        root = self._thumb_root("image")
        started = time.time()
        made = failed = 0

        def work(row: sqlite3.Row) -> tuple[sqlite3.Row, str | None, str | None]:
            sha = row["sha256"]
            out = root / sha[:2] / f"{sha}.webp"
            out.parent.mkdir(parents=True, exist_ok=True)
            if out.exists() and out.stat().st_size > 0 and not self.opts.force:
                return row, str(out), None
            try:
                from PIL import Image
                src = row["abs_path"]
                if row["decrypt_state"] == "v2_locked":
                    src = str(Path(self.paths.work_dir) / row["decoded_path"])
                with Image.open(src) as im:
                    if im.mode in ("P", "RGBA", "LA"):
                        im = im.convert("RGBA")
                    else:
                        im = im.convert("RGB")
                    im.thumbnail((self.opts.size, self.opts.size))
                    im.save(out, "WEBP", quality=self.opts.quality, method=2)
                return row, str(out), None
            except Exception as exc:  # noqa: BLE001 - per-file failure is data
                return row, None, f"{type(exc).__name__}: {exc}"[:300]

        with cf.ThreadPoolExecutor(max_workers=max(1, self.opts.workers)) as pool:
            for i, (row, out, err) in enumerate(pool.map(work, rows), 1):
                if out:
                    rel = str(Path(out).relative_to(self.paths.work_dir))
                    self.conn.execute(
                        "UPDATE attachments SET thumb_path=? WHERE attachment_id=?",
                        (rel, row["attachment_id"]))
                    made += 1
                else:
                    self.conn.execute(
                        "UPDATE attachments SET meta_json=json_set(coalesce(meta_json,'{}'), "
                        "'$.thumb_error',?) WHERE attachment_id=?", (err, row["attachment_id"]))
                    failed += 1
                if i % 200 == 0:
                    self.conn.commit()
                self._progress("image", made, failed, total, started)
        self.conn.commit()
        self.stats["images"] = {"made": made, "failed": failed, "skipped": 0,
                                "seconds": round(time.time() - started, 1)}
        self.echo(f"[thumbs:image] made={made} failed={failed} total={total}")

    # ------------------------------------------------------------ videos
    def _videos(self) -> None:
        assert self.conn is not None
        sql = ("SELECT attachment_id, abs_path, sha256 FROM attachments "
               "WHERE kind='video' AND sha256 IS NOT NULL AND msg_time>=?")
        if not self.opts.force:
            sql += " AND thumb_path IS NULL"
        sql += " ORDER BY attachment_id"
        params: list[Any] = [self._since_ts()]
        if self.opts.limit:
            sql += " LIMIT ?"
            params.append(self.opts.limit)
        rows = self.conn.execute(sql, params).fetchall()
        total = len(rows)
        if not total:
            self.echo("[thumbs:video] nothing to do")
            return
        root = self._thumb_root("video")
        started = time.time()
        made = failed = 0
        for i, row in enumerate(rows, 1):
            sha = row["sha256"]
            out = root / sha[:2] / f"{sha}.jpg"
            out.parent.mkdir(parents=True, exist_ok=True)
            ok = out.exists() and out.stat().st_size > 0 and not self.opts.force
            err = None
            if not ok:
                err = self._first_frame(row["abs_path"], out)
                ok = err is None
            if ok:
                rel = str(out.relative_to(self.paths.work_dir))
                self.conn.execute("UPDATE attachments SET thumb_path=? WHERE attachment_id=?",
                                  (rel, row["attachment_id"]))
                made += 1
            else:
                self.conn.execute(
                    "UPDATE attachments SET meta_json=json_set(coalesce(meta_json,'{}'), "
                    "'$.thumb_error',?) WHERE attachment_id=?", (err, row["attachment_id"]))
                failed += 1
            if i % 50 == 0:
                self.conn.commit()
            self._progress("video", made, failed, total, started)
        self.conn.commit()
        self.stats["videos"] = {"made": made, "failed": failed, "skipped": 0,
                                "seconds": round(time.time() - started, 1)}
        self.echo(f"[thumbs:video] made={made} failed={failed} total={total}")

    def _first_frame(self, abs_path: str, out: Path) -> str | None:
        # One ffmpeg per file, single thread, low priority: the machine is shared.
        for ss in ("1", "0"):
            cmd = ["nice", "-n", "10", "ffmpeg", "-nostdin", "-loglevel", "error",
                   "-ss", ss, "-i", abs_path, "-frames:v", "1",
                   "-vf", f"scale='min({self.opts.size},iw)':-2",
                   "-threads", "1", "-q:v", "3", "-y", str(out)]
            try:
                proc = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                return f"{type(exc).__name__}: {exc}"[:300]
            if proc.returncode == 0 and out.exists() and out.stat().st_size > 0:
                return None
        return (proc.stderr.decode("utf-8", "replace")[-300:] if proc.stderr else "ffmpeg failed")


