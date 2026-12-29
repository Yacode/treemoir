"""SQLite storage + Keychain helpers for the Treemoir push feature."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

KEYCHAIN_SERVICE = "com.treemoir.push"
DEFAULT_BARK_SERVER = "https://api.day.app"
WINDOW_MODES = ("since_last", "hours", "days")
WATCH_ACTIONS = ("report", "alert", "both")
WEEKDAY_LABELS = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_profiles (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  base_url TEXT NOT NULL,
  model TEXT NOT NULL,
  temperature REAL NOT NULL DEFAULT 0.3,
  max_tokens INTEGER NOT NULL DEFAULT 1200,
  timeout_sec INTEGER NOT NULL DEFAULT 90,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_routes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id INTEGER NOT NULL,
  sort INTEGER NOT NULL DEFAULT 0,
  label TEXT NOT NULL DEFAULT '',
  base_url TEXT NOT NULL,
  model TEXT NOT NULL,
  use_primary_key INTEGER NOT NULL DEFAULT 1,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS llm_routes_profile_idx ON llm_routes(profile_id, sort);
CREATE TABLE IF NOT EXISTS bark_profiles (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  server_url TEXT NOT NULL DEFAULT 'https://api.day.app',
  group_name TEXT NOT NULL DEFAULT 'Treemoir',
  sound TEXT NOT NULL DEFAULT '',
  level TEXT NOT NULL DEFAULT 'active',
  icon TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL DEFAULT '',
  is_archive INTEGER NOT NULL DEFAULT 1,
  render_format TEXT NOT NULL DEFAULT 'markdown',
  detail_level TEXT NOT NULL DEFAULT 'compact',
  allow_split INTEGER NOT NULL DEFAULT 0,
  use_emoji INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'session',
  enabled INTEGER NOT NULL DEFAULT 0,
  times_json TEXT NOT NULL DEFAULT '["18:00"]',
  weekdays_json TEXT NOT NULL DEFAULT '[]',
  window_mode TEXT NOT NULL DEFAULT 'since_last',
  window_value REAL NOT NULL DEFAULT 24,
  window_unit TEXT NOT NULL DEFAULT 'hours',
  llm_profile_id INTEGER,
  bark_profile_id INTEGER,
  prompt TEXT NOT NULL DEFAULT '',
  send_empty INTEGER NOT NULL DEFAULT 0,
  max_messages_per_chat INTEGER NOT NULL DEFAULT 300,
  max_chars_per_chat INTEGER NOT NULL DEFAULT 16000,
  include_official INTEGER NOT NULL DEFAULT 0,
  include_self INTEGER NOT NULL DEFAULT 1,
  quiet_start TEXT NOT NULL DEFAULT '',
  quiet_end TEXT NOT NULL DEFAULT '',
  last_run_at INTEGER,
  last_success_at INTEGER,
  last_status TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS task_chats (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL,
  chat_id TEXT NOT NULL,
  chat_name TEXT NOT NULL DEFAULT '',
  keywords_json TEXT NOT NULL DEFAULT '[]',
  window_mode TEXT NOT NULL DEFAULT 'inherit',
  window_value REAL NOT NULL DEFAULT 24,
  window_unit TEXT NOT NULL DEFAULT 'hours',
  sort INTEGER NOT NULL DEFAULT 0,
  UNIQUE(task_id, chat_id)
);
CREATE TABLE IF NOT EXISTS task_watch_keywords (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL,
  keyword TEXT NOT NULL,
  action TEXT NOT NULL DEFAULT 'report',
  enabled INTEGER NOT NULL DEFAULT 1,
  cooldown_min INTEGER NOT NULL DEFAULT 30,
  daily_limit INTEGER NOT NULL DEFAULT 20,
  sort INTEGER NOT NULL DEFAULT 0,
  UNIQUE(task_id, keyword)
);
CREATE TABLE IF NOT EXISTS task_seen_messages (
  task_id INTEGER NOT NULL,
  chat_id TEXT NOT NULL,
  db_shard INTEGER NOT NULL,
  local_id INTEGER NOT NULL,
  seen_at INTEGER NOT NULL,
  PRIMARY KEY(task_id, chat_id, db_shard, local_id)
);
CREATE TABLE IF NOT EXISTS task_seen_keyword_hits (
  task_id INTEGER NOT NULL,
  keyword TEXT NOT NULL,
  chat_id TEXT NOT NULL,
  db_shard INTEGER NOT NULL,
  local_id INTEGER NOT NULL,
  seen_at INTEGER NOT NULL,
  PRIMARY KEY(task_id, keyword, chat_id, db_shard, local_id)
);
CREATE TABLE IF NOT EXISTS task_seen_alerts (
  task_id INTEGER NOT NULL,
  keyword TEXT NOT NULL,
  chat_id TEXT NOT NULL,
  db_shard INTEGER NOT NULL,
  local_id INTEGER NOT NULL,
  sent_at INTEGER NOT NULL,
  PRIMARY KEY(task_id, keyword, chat_id, db_shard, local_id)
);
CREATE TABLE IF NOT EXISTS task_alert_state (
  task_id INTEGER NOT NULL,
  keyword TEXT NOT NULL,
  chat_id TEXT NOT NULL,
  last_alert_at INTEGER NOT NULL DEFAULT 0,
  day_key TEXT NOT NULL DEFAULT '',
  day_count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(task_id, keyword, chat_id)
);
CREATE TABLE IF NOT EXISTS task_runtime (
  task_id INTEGER PRIMARY KEY,
  alert_cursor_ts INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS task_schedule_fires (
  task_id INTEGER NOT NULL,
  scheduled_for INTEGER NOT NULL,
  fired_at INTEGER NOT NULL,
  PRIMARY KEY(task_id, scheduled_for)
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL,
  task_name TEXT NOT NULL DEFAULT '',
  trigger TEXT NOT NULL DEFAULT 'schedule',
  scheduled_for INTEGER,
  started_at INTEGER NOT NULL,
  finished_at INTEGER,
  status TEXT NOT NULL DEFAULT 'running',
  window_start INTEGER,
  window_end INTEGER,
  message_count INTEGER NOT NULL DEFAULT 0,
  keyword_hit_count INTEGER NOT NULL DEFAULT 0,
  cross_hit_count INTEGER NOT NULL DEFAULT 0,
  report_json TEXT NOT NULL DEFAULT '',
  report_text TEXT NOT NULL DEFAULT '',
  bark_status TEXT NOT NULL DEFAULT '',
  bark_response TEXT NOT NULL DEFAULT '',
  llm_status TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_task_idx ON runs(task_id, started_at DESC);
CREATE TABLE IF NOT EXISTS run_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER NOT NULL,
  action TEXT NOT NULL DEFAULT 'run',
  trigger TEXT NOT NULL DEFAULT 'manual',
  requested_at INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  claimed_at INTEGER,
  finished_at INTEGER,
  run_id INTEGER,
  error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS run_requests_status_idx ON run_requests(status, requested_at);
"""


def now_ts() -> int:
    return int(time.time())


def normalize_time_str(value: Any) -> str:
    s = str(value or "").strip()
    m = re.fullmatch(r"(\d{1,2})[:：](\d{2})", s)
    if not m:
        return ""
    h, mi = int(m.group(1)), int(m.group(2))
    if 0 <= h <= 23 and 0 <= mi <= 59:
        return f"{h:02d}:{mi:02d}"
    return ""


def split_keywords(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        raw_items = [str(x) for x in value]
    else:
        raw_items = re.split(r"[\n,，、;；]+", str(value or ""))
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        item = item.strip()
        if not item:
            continue
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def parse_times(value: Any) -> list[str]:
    if isinstance(value, str):
        items = re.split(r"[\s,，;；]+", value.strip())
    elif isinstance(value, (list, tuple)):
        items = [str(v) for v in value]
    else:
        items = []
    out: list[str] = []
    for item in items:
        t = normalize_time_str(item)
        if not t:
            raise ValueError(f"时间格式应为 HH:MM：{item}")
        if t not in out:
            out.append(t)
    if not out:
        raise ValueError("至少需要一个推送时间点（HH:MM）")
    return sorted(out)


def parse_weekdays(value: Any) -> list[int]:
    if value in (None, "", []):
        return []
    if isinstance(value, str):
        items = re.split(r"[\s,，]+", value.strip())
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        items = []
    out: set[int] = set()
    for item in items:
        if item in ("", None):
            continue
        try:
            n = int(item)
        except (TypeError, ValueError):
            raise ValueError("weekdays 只能是 1–7（周一至周日）")
        if not 1 <= n <= 7:
            raise ValueError("weekdays 只能是 1–7（周一至周日）")
        out.add(n)
    return sorted(out)


def parse_quiet_time(value: Any) -> str:
    if value in (None, ""):
        return ""
    t = normalize_time_str(value)
    if not t:
        raise ValueError("免打扰时间格式应为 HH:MM 或留空")
    return t


def validate_window(mode: str, value: Any, unit: str = "hours") -> tuple[str, float, str]:
    mode = str(mode or "since_last")
    if mode not in WINDOW_MODES:
        raise ValueError("窗口模式只能是 since_last / hours / days")
    unit = "days" if unit == "days" else "hours"
    if mode == "since_last":
        return mode, 24.0, "hours"
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError("窗口数值必须是数字")
    if not (v > 0 and v <= 24 * 366):
        raise ValueError("窗口数值超出范围")
    # UI uses explicit value + unit; mode for relative windows is kept as 'hours'/'days'
    return mode, v, unit


def _secret_account(kind: str, profile_id: int) -> str:
    return f"{kind}:{int(profile_id)}"


def _kc_service() -> str:
    raw = (os.environ.get("TREEMOIR_PUSH_KEYCHAIN_SERVICE")
           or os.environ.get("WECHAT_INDEX_PUSH_KEYCHAIN_SERVICE") or "").strip()
    return raw or KEYCHAIN_SERVICE


def _kc_legacy_services() -> list[str]:
    out: list[str] = []
    for env_key in ("TREEMOIR_LEGACY_PUSH_KEYCHAIN_SERVICES", "TREEMOIR_LEGACY_PUSH_KEYCHAIN_SERVICE"):
        for part in (os.environ.get(env_key) or "").split(","):
            part = part.strip()
            if part and part != _kc_service() and part not in out:
                out.append(part)
    return out


def set_secret(kind: str, profile_id: int, value: str) -> None:
    if not value:
        return
    acct = _secret_account(kind, profile_id)
    r = subprocess.run(
        ["/usr/bin/security", "add-generic-password", "-U", "-s", _kc_service(), "-a", acct, "-w", value],
        capture_output=True, text=True, timeout=10,
    )
    if r.returncode != 0:
        raise RuntimeError("写入钥匙串失败：" + (r.stderr or "").strip()[:200])


def get_secret(kind: str, profile_id: int) -> str:
    acct = _secret_account(kind, profile_id)
    for service in [_kc_service(), *_kc_legacy_services()]:
        r = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", service, "-a", acct, "-w"],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode != 0:
            continue
        value = r.stdout.rstrip("\n")
        if value and service != _kc_service():
            # Copy legacy credentials into the new service; keep the old item.
            try:
                subprocess.run(
                    ["/usr/bin/security", "add-generic-password", "-U", "-s", _kc_service(),
                     "-a", acct, "-w", value],
                    capture_output=True, text=True, timeout=10,
                )
            except Exception:  # noqa: BLE001
                pass
        return value
    return ""


def delete_secret(kind: str, profile_id: int) -> None:
    acct = _secret_account(kind, profile_id)
    subprocess.run(
        ["/usr/bin/security", "delete-generic-password", "-s", _kc_service(), "-a", acct],
        capture_output=True, text=True, timeout=10,
    )


def default_home() -> Path:
    raw = (os.environ.get("TREEMOIR_HOME") or os.environ.get("WECHAT_INDEX_HOME") or "").strip()
    if raw:
        return Path(raw).expanduser()
    support = Path.home() / "Library/Application Support"
    new = support / "Treemoir"
    legacy = support / "WeChatIndex"
    if any((new / n).exists() for n in ("runtime.json", "config.toml", "paths.json")):
        return new
    if any((legacy / n).exists() for n in ("runtime.json", "config.toml", "paths.json")):
        return legacy
    return new


class PushStore:
    def __init__(self, home: str | Path | None = None):
        self.home = Path(home).expanduser() if home else default_home()
        self.dir = self.home / "push"
        self.dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.home, 0o700)
            os.chmod(self.dir, 0o700)
        except OSError:
            pass
        self.db_path = self.dir / "push.sqlite"
        self.status_path = self.dir / "status.json"
        self._init_db()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=8000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_db(self) -> None:
        conn = self.connect()
        try:
            conn.executescript(SCHEMA)
            bark_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(bark_profiles)").fetchall()}
            for col, ddl in (
                ("render_format", "ALTER TABLE bark_profiles ADD COLUMN render_format TEXT NOT NULL DEFAULT 'markdown'"),
                ("detail_level", "ALTER TABLE bark_profiles ADD COLUMN detail_level TEXT NOT NULL DEFAULT 'compact'"),
                ("allow_split", "ALTER TABLE bark_profiles ADD COLUMN allow_split INTEGER NOT NULL DEFAULT 0"),
                ("use_emoji", "ALTER TABLE bark_profiles ADD COLUMN use_emoji INTEGER NOT NULL DEFAULT 0"),
            ):
                if col not in bark_cols:
                    conn.execute(ddl)
            task_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
            if "kind" not in task_cols:
                conn.execute("ALTER TABLE tasks ADD COLUMN kind TEXT NOT NULL DEFAULT 'session'")
                conn.execute(
                    "UPDATE tasks SET kind='keyword' WHERE NOT EXISTS"
                    " (SELECT 1 FROM task_chats c WHERE c.task_id=tasks.id)"
                    " AND EXISTS (SELECT 1 FROM task_watch_keywords w WHERE w.task_id=tasks.id)"
                )
            # Migrate pre-routes profiles into a single primary route.
            for row in conn.execute("SELECT id, base_url, model FROM llm_profiles").fetchall():
                cnt = conn.execute("SELECT count(*) FROM llm_routes WHERE profile_id=?", (int(row["id"]),)).fetchone()[0]
                if not cnt and row["base_url"] and row["model"]:
                    now = now_ts()
                    conn.execute(
                        "INSERT INTO llm_routes(profile_id, sort, label, base_url, model, use_primary_key, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                        (int(row["id"]), 0, "主线", row["base_url"], row["model"], 1, now, now),
                    )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------ LLM profiles
    def _llm_routes_rows(self, conn: sqlite3.Connection, profile_id: int) -> list[sqlite3.Row]:
        rows = conn.execute(
            "SELECT * FROM llm_routes WHERE profile_id=? ORDER BY sort ASC, id ASC", (int(profile_id),)
        ).fetchall()
        if rows:
            return rows
        prof = conn.execute("SELECT id, base_url, model FROM llm_profiles WHERE id=?", (int(profile_id),)).fetchone()
        if not prof or not prof["base_url"] or not prof["model"]:
            return []
        now = now_ts()
        conn.execute(
            "INSERT INTO llm_routes(profile_id, sort, label, base_url, model, use_primary_key, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (int(profile_id), 0, "主线", prof["base_url"], prof["model"], 1, now, now),
        )
        conn.commit()
        return conn.execute(
            "SELECT * FROM llm_routes WHERE profile_id=? ORDER BY sort ASC, id ASC", (int(profile_id),)
        ).fetchall()

    def _resolved_routes(self, conn: sqlite3.Connection, profile_id: int, *, include_secret: bool) -> list[dict[str, Any]]:
        rows = self._llm_routes_rows(conn, profile_id)
        primary_key = get_secret("llm", int(profile_id))
        out: list[dict[str, Any]] = []
        for idx, row in enumerate(rows):
            d = dict(row)
            is_primary = idx == 0
            use_primary = True if is_primary else bool(d.get("use_primary_key"))
            key = primary_key if use_primary else get_secret("llmroute", int(d["id"]))
            d["is_primary"] = is_primary
            d["use_primary_key"] = use_primary
            d["has_api_key"] = bool(key)
            if include_secret:
                d["api_key"] = key
            out.append(d)
        return out

    @staticmethod
    def _public_llm(prof: dict[str, Any], routes: list[dict[str, Any]]) -> dict[str, Any]:
        out = {k: v for k, v in prof.items() if k not in ("api_key", "routes")}
        # The primary key lives in Keychain and is exposed as has_api_key on the
        # first route; list_* callers only have that route flag, not the secret.
        primary_has = bool(routes and routes[0].get("has_api_key"))
        out["has_api_key"] = bool(prof.get("api_key") or prof.get("has_api_key") or primary_has)
        out["routes"] = [{k: v for k, v in r.items() if k != "api_key"} for r in routes]
        return out

    def list_llm_profiles(self) -> list[dict[str, Any]]:
        conn = self.connect()
        try:
            rows = conn.execute("SELECT * FROM llm_profiles ORDER BY id ASC").fetchall()
            out = []
            for row in rows:
                prof = dict(row)
                routes = self._resolved_routes(conn, int(prof["id"]), include_secret=False)
                out.append(self._public_llm(prof, routes))
            return out
        finally:
            conn.close()

    def get_llm_profile(self, profile_id: int | None) -> dict[str, Any] | None:
        if not profile_id:
            return None
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM llm_profiles WHERE id=?", (int(profile_id),)).fetchone()
            if not row:
                return None
            prof = dict(row)
            routes = self._resolved_routes(conn, int(prof["id"]), include_secret=True)
            prof["api_key"] = get_secret("llm", int(prof["id"]))
            prof["has_api_key"] = bool(prof["api_key"])
            prof["routes"] = routes
            return prof
        finally:
            conn.close()

    def save_llm_profile(self, data: dict[str, Any], profile_id: int | None = None) -> dict[str, Any]:
        name = str(data.get("name") or "").strip()
        if not name:
            raise ValueError("LLM 配置名称不能为空")
        try:
            temperature = float(data.get("temperature", 0.3))
            max_tokens = int(data.get("max_tokens", 1200))
            timeout_sec = int(data.get("timeout_sec", 90))
        except (TypeError, ValueError):
            raise ValueError("温度/最大输出/超时参数格式不正确")
        if not (0 <= temperature <= 2) or not (64 <= max_tokens <= 32000) or not (10 <= timeout_sec <= 600):
            raise ValueError("LLM 参数超出合理范围")

        raw_routes = data.get("routes")
        if not isinstance(raw_routes, list) or not raw_routes:
            raw_routes = [{
                "label": "主线", "base_url": data.get("base_url"),
                "model": data.get("model"), "use_primary_key": True,
            }]
        prepared: list[dict[str, Any]] = []
        for idx, item in enumerate(raw_routes):
            if not isinstance(item, dict):
                raise ValueError("线路配置格式不正确")
            is_primary = idx == 0
            use_primary = True if is_primary else bool(item.get("use_primary_key", True))
            base_url = str(item.get("base_url") or "").strip().rstrip("/")
            model = str(item.get("model") or "").strip()
            label = str(item.get("label") or ("主线" if is_primary else f"备用 {idx}")).strip() or ("主线" if is_primary else f"备用 {idx}")
            raw_id = item.get("id")
            rid: int | None = None
            if raw_id not in (None, "", 0, "0") and not is_primary:
                try:
                    rid = int(raw_id)
                except (TypeError, ValueError):
                    rid = None
            prepared.append({
                "id": rid, "label": label[:40], "base_url": base_url, "model": model,
                "use_primary_key": use_primary,
                "api_key": str(item.get("api_key") or "").strip(),
                "clear_key": bool(item.get("clear_key")),
            })
        primary_base = prepared[0]["base_url"] or str(data.get("base_url") or "").strip().rstrip("/")
        primary_model = prepared[0]["model"] or str(data.get("model") or "").strip()
        prepared[0]["base_url"] = primary_base
        prepared[0]["model"] = primary_model
        prepared[0]["use_primary_key"] = True
        prepared[0]["id"] = None
        if not primary_base or not re.match(r"^https?://", primary_base):
            raise ValueError("主线接口地址需以 http:// 或 https:// 开头")
        if not primary_model:
            raise ValueError("主线模型名不能为空")
        for idx in range(1, len(prepared)):
            r = prepared[idx]
            if r["use_primary_key"] and not r["base_url"]:
                r["base_url"] = primary_base
            if not r["base_url"] or not re.match(r"^https?://", r["base_url"]):
                raise ValueError(f"备用线 {idx} 的接口地址需以 http:// 或 https:// 开头")
            if not r["model"]:
                raise ValueError(f"备用线 {idx} 的模型名不能为空")
            if r["use_primary_key"]:
                r["base_url"] = primary_base

        now = now_ts()
        conn = self.connect()
        try:
            old_by_id: dict[int, dict[str, Any]] = {}
            if profile_id:
                exists = conn.execute("SELECT id FROM llm_profiles WHERE id=?", (int(profile_id),)).fetchone()
                if not exists:
                    raise ValueError("LLM 配置不存在")
                pid = int(profile_id)
                old_rows = conn.execute("SELECT * FROM llm_routes WHERE profile_id=?", (pid,)).fetchall()
                old_by_id = {int(r["id"]): dict(r) for r in old_rows}
                conn.execute(
                    "UPDATE llm_profiles SET name=?, base_url=?, model=?, temperature=?, max_tokens=?, timeout_sec=?, updated_at=? WHERE id=?",
                    (name, primary_base, primary_model, temperature, max_tokens, timeout_sec, now, pid),
                )
            else:
                cur = conn.execute(
                    "INSERT INTO llm_profiles(name, base_url, model, temperature, max_tokens, timeout_sec, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                    (name, primary_base, primary_model, temperature, max_tokens, timeout_sec, now, now),
                )
                pid = int(cur.lastrowid)
            keep_ids: set[int] = set()
            route_ops: list[dict[str, Any]] = []
            for idx, r in enumerate(prepared):
                existing = old_by_id.get(int(r["id"])) if r.get("id") else None
                upk = 1 if r["use_primary_key"] else 0
                if existing:
                    rid = int(r["id"])
                    keep_ids.add(rid)
                    conn.execute(
                        "UPDATE llm_routes SET sort=?, label=?, base_url=?, model=?, use_primary_key=?, updated_at=? WHERE id=? AND profile_id=?",
                        (idx, r["label"], r["base_url"], r["model"], upk, now, rid, pid),
                    )
                else:
                    cur = conn.execute(
                        "INSERT INTO llm_routes(profile_id, sort, label, base_url, model, use_primary_key, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                        (pid, idx, r["label"], r["base_url"], r["model"], upk, now, now),
                    )
                    rid = int(cur.lastrowid)
                route_ops.append({
                    "rid": rid, "is_primary": idx == 0, "use_primary_key": r["use_primary_key"],
                    "api_key": r["api_key"], "clear_key": r["clear_key"],
                    "was_independent": bool(existing and not bool(existing["use_primary_key"])) if existing else False,
                })
            delete_ids = [rid for rid in old_by_id if rid not in keep_ids]
            for did in delete_ids:
                conn.execute("DELETE FROM llm_routes WHERE id=?", (did,))
            conn.commit()
        finally:
            conn.close()

        # Secrets are written only after the DB transaction commits successfully.
        for did in delete_ids:
            delete_secret("llmroute", did)
        primary_secret = str(data.get("api_key") or "").strip() or prepared[0]["api_key"]
        if data.get("clear_key"):
            delete_secret("llm", pid)
        elif primary_secret:
            set_secret("llm", pid, primary_secret)
        for op in route_ops:
            if op["is_primary"]:
                continue
            rid = op["rid"]
            if not op["use_primary_key"]:
                if op["clear_key"]:
                    delete_secret("llmroute", rid)
                elif op["api_key"]:
                    set_secret("llmroute", rid, op["api_key"])
            else:
                # Back to shared primary key: drop a stale independent key if any.
                delete_secret("llmroute", rid)

        prof = self.get_llm_profile(pid)
        assert prof is not None
        routes = self._resolved_routes_from_profile(prof)
        return self._public_llm(prof, routes)

    @staticmethod
    def _resolved_routes_from_profile(prof: dict[str, Any]) -> list[dict[str, Any]]:
        return list(prof.get("routes") or [])

    def delete_llm_profile(self, profile_id: int) -> None:
        conn = self.connect()
        try:
            used = conn.execute("SELECT count(*) FROM tasks WHERE llm_profile_id=?", (int(profile_id),)).fetchone()[0]
            if used:
                raise ValueError("该 LLM 配置正被任务使用，无法删除")
            route_ids = [int(r[0]) for r in conn.execute("SELECT id FROM llm_routes WHERE profile_id=?", (int(profile_id),)).fetchall()]
            conn.execute("DELETE FROM llm_routes WHERE profile_id=?", (int(profile_id),))
            conn.execute("DELETE FROM llm_profiles WHERE id=?", (int(profile_id),))
            conn.commit()
        finally:
            conn.close()
        for rid in route_ids:
            delete_secret("llmroute", rid)
        delete_secret("llm", int(profile_id))

    @staticmethod
    def _public_profile(d: dict[str, Any], secret_key: str) -> dict[str, Any]:
        out = {k: v for k, v in d.items() if k != secret_key}
        out["has_api_key" if secret_key == "api_key" else "has_device_key"] = bool(d.get(secret_key))
        return out

    def list_bark_profiles(self) -> list[dict[str, Any]]:
        conn = self.connect()
        try:
            rows = conn.execute("SELECT * FROM bark_profiles ORDER BY id ASC").fetchall()
        finally:
            conn.close()
        out = []
        for row in rows:
            d = dict(row)
            d["has_device_key"] = bool(get_secret("bark", int(d["id"])))
            out.append(d)
        return out

    def get_bark_profile(self, profile_id: int | None) -> dict[str, Any] | None:
        if not profile_id:
            return None
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM bark_profiles WHERE id=?", (int(profile_id),)).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        d = dict(row)
        d["device_key"] = get_secret("bark", int(profile_id))
        return d

    def save_bark_profile(self, data: dict[str, Any], profile_id: int | None = None) -> dict[str, Any]:
        name = str(data.get("name") or "").strip()
        server_url = str(data.get("server_url") or DEFAULT_BARK_SERVER).strip().rstrip("/")
        if not name:
            raise ValueError("Bark 配置名称不能为空")
        if not re.match(r"^https?://", server_url):
            raise ValueError("Bark 服务器地址需以 http:// 或 https:// 开头")
        group_name = str(data.get("group_name") or "Treemoir").strip() or "Treemoir"
        sound = str(data.get("sound") or "").strip()
        level = str(data.get("level") or "active").strip()
        if level not in ("active", "timeSensitive", "passive"):
            raise ValueError("Bark level 只能是 active / timeSensitive / passive")
        icon = str(data.get("icon") or "").strip()
        url = str(data.get("url") or "").strip()
        is_archive = 1 if data.get("is_archive", True) else 0
        now = now_ts()
        conn = self.connect()
        try:
            existing = None
            if profile_id:
                row = conn.execute("SELECT * FROM bark_profiles WHERE id=?", (int(profile_id),)).fetchone()
                if not row:
                    raise ValueError("Bark 配置不存在")
                existing = dict(row)
            render_format = data.get("render_format", existing.get("render_format") if existing else "markdown")
            render_format = str(render_format or "markdown").strip().lower()
            if render_format not in ("markdown", "plain"):
                raise ValueError("Bark 排版只能是 markdown 或 plain")
            detail_level = data.get("detail_level", existing.get("detail_level") if existing else "compact")
            detail_level = str(detail_level or "compact").strip().lower()
            if detail_level not in ("compact", "standard", "detailed"):
                raise ValueError("Bark 内容长度只能是 compact / standard / detailed")
            allow_split = 1 if data.get("allow_split", bool(existing.get("allow_split")) if existing else False) else 0
            use_emoji = 1 if data.get("use_emoji", bool(existing.get("use_emoji")) if existing else False) else 0
            if profile_id:
                pid = int(profile_id)
                conn.execute(
                    "UPDATE bark_profiles SET name=?, server_url=?, group_name=?, sound=?, level=?, icon=?, url=?, is_archive=?,"
                    " render_format=?, detail_level=?, allow_split=?, use_emoji=?, updated_at=? WHERE id=?",
                    (name, server_url, group_name, sound, level, icon, url, is_archive,
                     render_format, detail_level, allow_split, use_emoji, now, pid),
                )
            else:
                cur = conn.execute(
                    "INSERT INTO bark_profiles(name, server_url, group_name, sound, level, icon, url, is_archive,"
                    " render_format, detail_level, allow_split, use_emoji, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (name, server_url, group_name, sound, level, icon, url, is_archive,
                     render_format, detail_level, allow_split, use_emoji, now, now),
                )
                pid = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()
        device_key = data.get("device_key")
        if data.get("clear_key"):
            delete_secret("bark", pid)
        elif isinstance(device_key, str) and device_key.strip():
            set_secret("bark", pid, device_key.strip())
        prof = self.get_bark_profile(pid)
        assert prof is not None
        return self._public_profile(prof, "device_key")

    def delete_bark_profile(self, profile_id: int) -> None:
        conn = self.connect()
        try:
            used = conn.execute("SELECT count(*) FROM tasks WHERE bark_profile_id=?", (int(profile_id),)).fetchone()[0]
            if used:
                raise ValueError("该 Bark 配置正被任务使用，无法删除")
            conn.execute("DELETE FROM bark_profiles WHERE id=?", (int(profile_id),))
            conn.commit()
        finally:
            conn.close()
        delete_secret("bark", int(profile_id))

    # --------------------------------------------------------------- tasks
    def _task_row(self, conn: sqlite3.Connection, task_id: int) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (int(task_id),)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["kind"] = d.get("kind") if d.get("kind") in ("session", "keyword") else "session"
        d["times"] = json.loads(d.pop("times_json") or "[]")
        d["weekdays"] = json.loads(d.pop("weekdays_json") or "[]")
        chats = []
        for cr in conn.execute("SELECT * FROM task_chats WHERE task_id=? ORDER BY sort, id", (int(task_id),)).fetchall():
            cd = dict(cr)
            cd["keywords"] = json.loads(cd.pop("keywords_json") or "[]")
            chats.append(cd)
        watch = []
        for wr in conn.execute("SELECT * FROM task_watch_keywords WHERE task_id=? ORDER BY sort, id", (int(task_id),)).fetchall():
            watch.append(dict(wr))
        d["chats"] = chats
        d["watch_keywords"] = watch
        d["enabled"] = bool(d.get("enabled"))
        d["send_empty"] = bool(d.get("send_empty"))
        d["include_official"] = bool(d.get("include_official"))
        d["include_self"] = bool(d.get("include_self"))
        return d

    def list_tasks(self) -> list[dict[str, Any]]:
        conn = self.connect()
        try:
            ids = [int(r["id"]) for r in conn.execute("SELECT id FROM tasks ORDER BY id ASC").fetchall()]
            return [t for t in (self._task_row(conn, i) for i in ids) if t]
        finally:
            conn.close()

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        conn = self.connect()
        try:
            return self._task_row(conn, int(task_id))
        finally:
            conn.close()

    def save_task(self, data: dict[str, Any], task_id: int | None = None) -> dict[str, Any]:
        name = str(data.get("name") or "").strip()
        if not name:
            raise ValueError("任务名称不能为空")
        kind = str(data.get("kind") or "session").strip().lower()
        if kind not in ("session", "keyword"):
            raise ValueError("任务类型只能是 session（会话总结）或 keyword（关键词发现）")
        times = parse_times(data.get("times"))
        weekdays = parse_weekdays(data.get("weekdays"))
        window_mode, window_value, window_unit = validate_window(
            data.get("window_mode", "since_last"), data.get("window_value", 24), data.get("window_unit", "hours")
        )
        try:
            max_messages = int(data.get("max_messages_per_chat", 300))
            max_chars = int(data.get("max_chars_per_chat", 16000))
        except (TypeError, ValueError):
            raise ValueError("条数/字符上限必须是整数")
        max_messages = max(10, min(2000, max_messages))
        max_chars = max(2000, min(100000, max_chars))
        quiet_start = parse_quiet_time(data.get("quiet_start"))
        quiet_end = parse_quiet_time(data.get("quiet_end"))
        if bool(quiet_start) != bool(quiet_end):
            raise ValueError("免打扰开始和结束时间需要同时填写或同时留空")

        def opt_id(value: Any, table: str) -> int | None:
            if value in (None, "", 0, "0"):
                return None
            try:
                n = int(value)
            except (TypeError, ValueError):
                raise ValueError("关联的配置 id 无效")
            return n

        llm_id = opt_id(data.get("llm_profile_id"), "llm_profiles")
        bark_id = opt_id(data.get("bark_profile_id"), "bark_profiles")
        chats: list[dict[str, Any]] = []
        seen_chats: set[str] = set()
        for item in data.get("chats") or []:
            if not isinstance(item, dict):
                continue
            chat_id = str(item.get("chat_id") or "").strip()
            if not chat_id or chat_id in seen_chats:
                continue
            seen_chats.add(chat_id)
            chat_name = str(item.get("chat_name") or chat_id).strip() or chat_id
            keywords = split_keywords(item.get("keywords"))[:60]
            wm = str(item.get("window_mode") or "inherit")
            if wm == "inherit":
                wv, wu = 24.0, "hours"
            else:
                if wm not in ("hours", "days"):
                    raise ValueError("会话窗口只能是继承全局 / 最近 N 小时 / 最近 N 天")
                try:
                    wv = float(item.get("window_value", 24))
                except (TypeError, ValueError):
                    raise ValueError("会话窗口数值不正确")
                if not (0 < wv <= 24 * 366):
                    raise ValueError("会话窗口数值超出范围")
                wu = "days" if item.get("window_unit") == "days" else "hours"
            chats.append({
                "chat_id": chat_id, "chat_name": chat_name, "keywords": keywords,
                "window_mode": wm, "window_value": wv, "window_unit": wu,
            })
        watch: list[dict[str, Any]] = []
        seen_kw: set[str] = set()
        for item in data.get("watch_keywords") or []:
            if not isinstance(item, dict):
                kw = str(item).strip()
                item = {"keyword": kw}
            kw = str(item.get("keyword") or "").strip()
            if not kw:
                continue
            key = kw.casefold()
            if key in seen_kw:
                continue
            seen_kw.add(key)
            action = str(item.get("action") or "report")
            if action not in WATCH_ACTIONS:
                raise ValueError("关键词动作只能是 report / alert / both")
            try:
                cooldown = int(item.get("cooldown_min", 30))
                daily = int(item.get("daily_limit", 20))
            except (TypeError, ValueError):
                raise ValueError("冷却时间/每日上限必须是整数")
            watch.append({
                "keyword": kw, "action": action,
                "enabled": 1 if item.get("enabled", True) else 0,
                "cooldown_min": max(1, min(1440, cooldown)),
                "daily_limit": max(1, min(200, daily)),
            })
        if kind == "session":
            if not chats:
                raise ValueError("会话总结任务至少需要选择一个监控会话")
            watch = []
        else:
            if not watch:
                raise ValueError("关键词发现任务至少需要设置一个关键词")
            chats = []
        now = now_ts()
        conn = self.connect()
        try:
            if llm_id is not None and not conn.execute("SELECT 1 FROM llm_profiles WHERE id=?", (llm_id,)).fetchone():
                raise ValueError("所选 LLM 配置不存在")
            if bark_id is not None and not conn.execute("SELECT 1 FROM bark_profiles WHERE id=?", (bark_id,)).fetchone():
                raise ValueError("所选 Bark 配置不存在")
            payload = (
                name, 1 if data.get("enabled") else 0, json.dumps(times, ensure_ascii=False),
                json.dumps(weekdays), window_mode, window_value, window_unit, llm_id, bark_id,
                str(data.get("prompt") or "").strip()[:4000], 1 if data.get("send_empty") else 0,
                max_messages, max_chars, 1 if data.get("include_official") else 0,
                1 if data.get("include_self", True) else 0, quiet_start, quiet_end, kind, now,
            )
            if task_id:
                exists = conn.execute("SELECT id FROM tasks WHERE id=?", (int(task_id),)).fetchone()
                if not exists:
                    raise ValueError("任务不存在")
                conn.execute(
                    "UPDATE tasks SET name=?, enabled=?, times_json=?, weekdays_json=?, window_mode=?, window_value=?, window_unit=?, llm_profile_id=?, bark_profile_id=?, prompt=?, send_empty=?, max_messages_per_chat=?, max_chars_per_chat=?, include_official=?, include_self=?, quiet_start=?, quiet_end=?, kind=?, updated_at=? WHERE id=?",
                    (*payload[:-1], now, int(task_id)),
                )
                tid = int(task_id)
                conn.execute("DELETE FROM task_chats WHERE task_id=?", (tid,))
                conn.execute("DELETE FROM task_watch_keywords WHERE task_id=?", (tid,))
            else:
                cur = conn.execute(
                    "INSERT INTO tasks(name, enabled, times_json, weekdays_json, window_mode, window_value, window_unit, llm_profile_id, bark_profile_id, prompt, send_empty, max_messages_per_chat, max_chars_per_chat, include_official, include_self, quiet_start, quiet_end, kind, updated_at, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (*payload, now),
                )
                tid = int(cur.lastrowid)
            for idx, c in enumerate(chats):
                conn.execute(
                    "INSERT INTO task_chats(task_id, chat_id, chat_name, keywords_json, window_mode, window_value, window_unit, sort) VALUES(?,?,?,?,?,?,?,?)",
                    (tid, c["chat_id"], c["chat_name"], json.dumps(c["keywords"], ensure_ascii=False), c["window_mode"], c["window_value"], c["window_unit"], idx),
                )
            for idx, w in enumerate(watch):
                conn.execute(
                    "INSERT INTO task_watch_keywords(task_id, keyword, action, enabled, cooldown_min, daily_limit, sort) VALUES(?,?,?,?,?,?,?)",
                    (tid, w["keyword"], w["action"], w["enabled"], w["cooldown_min"], w["daily_limit"], idx),
                )
            conn.commit()
        finally:
            conn.close()
        task = self.get_task(tid)
        assert task is not None
        return task

    def delete_task(self, task_id: int) -> None:
        conn = self.connect()
        try:
            for table in (
                "task_chats", "task_watch_keywords", "task_seen_messages", "task_seen_keyword_hits",
                "task_seen_alerts", "task_alert_state", "task_runtime", "task_schedule_fires",
                "run_requests",
            ):
                conn.execute(f"DELETE FROM {table} WHERE task_id=?", (int(task_id),))
            conn.execute("DELETE FROM tasks WHERE id=?", (int(task_id),))
            conn.commit()
        finally:
            conn.close()

    # ----------------------------------------------------------- runtime data
    def get_runtime(self, task_id: int) -> dict[str, Any]:
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM task_runtime WHERE task_id=?", (int(task_id),)).fetchone()
            return dict(row) if row else {"task_id": int(task_id), "alert_cursor_ts": 0, "updated_at": 0}
        finally:
            conn.close()

    def set_alert_cursor(self, task_id: int, cursor: int) -> None:
        conn = self.connect()
        try:
            conn.execute(
                "INSERT INTO task_runtime(task_id, alert_cursor_ts, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(task_id) DO UPDATE SET alert_cursor_ts=MAX(task_runtime.alert_cursor_ts, excluded.alert_cursor_ts), updated_at=excluded.updated_at",
                (int(task_id), int(cursor), now_ts()),
            )
            conn.commit()
        finally:
            conn.close()

    def create_run(self, task_id: int, task_name: str, trigger: str, scheduled_for: int | None = None) -> int:
        conn = self.connect()
        try:
            cur = conn.execute(
                "INSERT INTO runs(task_id, task_name, trigger, scheduled_for, started_at, status, created_at) VALUES(?,?,?,?,?,'running',?)",
                (int(task_id), task_name, trigger, scheduled_for, now_ts(), now_ts()),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()

    def update_run(self, run_id: int, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        vals = list(fields.values())
        conn = self.connect()
        try:
            conn.execute(f"UPDATE runs SET {cols} WHERE id=?", (*vals, int(run_id)))
            conn.commit()
        finally:
            conn.close()

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM runs WHERE id=?", (int(run_id),)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["report"] = self._decode_report(d.pop("report_json", ""))
            return d
        finally:
            conn.close()

    @staticmethod
    def _decode_report(raw: str) -> dict[str, Any] | None:
        if not raw:
            return None
        try:
            v = json.loads(raw)
            return v if isinstance(v, dict) else None
        except ValueError:
            return None

    def list_runs(self, task_id: int | None = None, limit: int = 30) -> list[dict[str, Any]]:
        limit = max(1, min(200, int(limit)))
        conn = self.connect()
        try:
            if task_id:
                rows = conn.execute("SELECT * FROM runs WHERE task_id=? ORDER BY id DESC LIMIT ?", (int(task_id), limit)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        finally:
            conn.close()
        out = []
        for row in rows:
            d = dict(row)
            d["report"] = self._decode_report(d.pop("report_json", ""))
            out.append(d)
        return out

    def update_task_after_run(self, task_id: int, *, status: str, success: bool) -> None:
        conn = self.connect()
        try:
            ts = now_ts()
            if success:
                conn.execute("UPDATE tasks SET last_run_at=?, last_success_at=?, last_status=? WHERE id=?", (ts, ts, status, int(task_id)))
            else:
                conn.execute("UPDATE tasks SET last_run_at=?, last_status=? WHERE id=?", (ts, status, int(task_id)))
            conn.commit()
        finally:
            conn.close()

    def enqueue_run(self, task_id: int, trigger: str = "manual") -> int:
        conn = self.connect()
        try:
            if not conn.execute("SELECT 1 FROM tasks WHERE id=?", (int(task_id),)).fetchone():
                raise ValueError("任务不存在")
            cur = conn.execute(
                "INSERT INTO run_requests(task_id, action, trigger, requested_at, status) VALUES(?,?,?,?,'pending')",
                (int(task_id), "run", trigger, now_ts()),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()

    # seen helpers used by engine
    def seen_message_keys(self, task_id: int, chat_id: str) -> set[tuple[int, int]]:
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT db_shard, local_id FROM task_seen_messages WHERE task_id=? AND chat_id=?",
                (int(task_id), chat_id),
            ).fetchall()
            return {(int(r[0]), int(r[1])) for r in rows}
        finally:
            conn.close()

    def mark_messages_seen(self, task_id: int, items: list[tuple[str, int, int]]) -> None:
        if not items:
            return
        conn = self.connect()
        try:
            ts = now_ts()
            conn.executemany(
                "INSERT OR IGNORE INTO task_seen_messages(task_id, chat_id, db_shard, local_id, seen_at) VALUES(?,?,?,?,?)",
                [(int(task_id), cid, int(shard), int(lid), ts) for cid, shard, lid in items],
            )
            conn.commit()
        finally:
            conn.close()

    def seen_report_hits(self, task_id: int, keyword: str) -> set[tuple[str, int, int]]:
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT chat_id, db_shard, local_id FROM task_seen_keyword_hits WHERE task_id=? AND keyword=?",
                (int(task_id), keyword),
            ).fetchall()
            return {(str(r[0]), int(r[1]), int(r[2])) for r in rows}
        finally:
            conn.close()

    def mark_report_hits_seen(self, task_id: int, hits: list[tuple[str, str, int, int]]) -> None:
        if not hits:
            return
        conn = self.connect()
        try:
            ts = now_ts()
            conn.executemany(
                "INSERT OR IGNORE INTO task_seen_keyword_hits(task_id, keyword, chat_id, db_shard, local_id, seen_at) VALUES(?,?,?,?,?,?)",
                [(int(task_id), kw, cid, int(shard), int(lid), ts) for kw, cid, shard, lid in hits],
            )
            conn.commit()
        finally:
            conn.close()

    def seen_alert_exists(self, task_id: int, keyword: str, chat_id: str, shard: int, local_id: int) -> bool:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT 1 FROM task_seen_alerts WHERE task_id=? AND keyword=? AND chat_id=? AND db_shard=? AND local_id=?",
                (int(task_id), keyword, chat_id, int(shard), int(local_id)),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def mark_alert_seen(self, task_id: int, keyword: str, chat_id: str, shard: int, local_id: int) -> None:
        conn = self.connect()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO task_seen_alerts(task_id, keyword, chat_id, db_shard, local_id, sent_at) VALUES(?,?,?,?,?,?)",
                (int(task_id), keyword, chat_id, int(shard), int(local_id), now_ts()),
            )
            conn.commit()
        finally:
            conn.close()

    def seen_alert_keys(self, task_id: int, keyword: str) -> set[tuple[str, int, int]]:
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT chat_id, db_shard, local_id FROM task_seen_alerts WHERE task_id=? AND keyword=?",
                (int(task_id), keyword),
            ).fetchall()
            return {(str(r[0]), int(r[1]), int(r[2])) for r in rows}
        finally:
            conn.close()

    def get_alert_state(self, task_id: int, keyword: str) -> dict[str, Any]:
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT * FROM task_alert_state WHERE task_id=? AND keyword=? AND chat_id='*'",
                (int(task_id), keyword),
            ).fetchone()
            return dict(row) if row else {"last_alert_at": 0, "day_key": "", "day_count": 0}
        finally:
            conn.close()

    def record_alert(self, task_id: int, keyword: str, now: int | None = None) -> None:
        ts = int(now or now_ts())
        day_key = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
        conn = self.connect()
        try:
            cur = conn.execute(
                "SELECT day_key, day_count FROM task_alert_state WHERE task_id=? AND keyword=? AND chat_id='*'",
                (int(task_id), keyword),
            ).fetchone()
            count = (int(cur["day_count"]) + 1) if cur and cur["day_key"] == day_key else 1
            conn.execute(
                "INSERT INTO task_alert_state(task_id, keyword, chat_id, last_alert_at, day_key, day_count) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(task_id, keyword, chat_id) DO UPDATE SET last_alert_at=excluded.last_alert_at, day_key=excluded.day_key, day_count=excluded.day_count",
                (int(task_id), keyword, "*", ts, day_key, count),
            )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------ status file
    def read_status(self) -> dict[str, Any]:
        try:
            raw = self.status_path.read_text(encoding="utf-8")
            v = json.loads(raw)
            return v if isinstance(v, dict) else {}
        except (OSError, ValueError):
            return {}

    def write_status(self, payload: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.status_path.with_name(f".{self.status_path.name}.{os.getpid()}.tmp")
        data = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
        os.replace(tmp, self.status_path)

    # --------------------------------------------------------- schedule helpers
    @staticmethod
    def scheduled_slots(task: dict[str, Any], start_ts: int, end_ts: int) -> list[int]:
        """All scheduled epoch seconds in [start_ts, end_ts] within the last ~8 days."""
        if not task.get("enabled"):
            return []
        times = task.get("times") or []
        weekdays = set(int(x) for x in (task.get("weekdays") or []))
        slots: set[int] = set()
        start_day = datetime.fromtimestamp(start_ts).replace(hour=0, minute=0, second=0, microsecond=0)
        end_day = datetime.fromtimestamp(end_ts).replace(hour=0, minute=0, second=0, microsecond=0)
        day = start_day
        while day <= end_day:
            if not weekdays or day.isoweekday() in weekdays:
                for t in times:
                    try:
                        hh, mm = [int(x) for x in t.split(":")]
                        slot = int(day.replace(hour=hh, minute=mm).timestamp())
                        if start_ts <= slot <= end_ts:
                            slots.add(slot)
                    except (ValueError, IndexError):
                        continue
            day = day.replace(hour=0, minute=0, second=0, microsecond=0) + __import__("datetime").timedelta(days=1)
        return sorted(slots)

    def next_schedule_slot(self, task: dict[str, Any], after_ts: int | None = None) -> int | None:
        if not task.get("enabled"):
            return None
        now = int(after_ts or now_ts())
        slots = self.scheduled_slots(task, now - 86400, now + 8 * 86400)
        for s in slots:
            if s > now:
                return s
        return None
