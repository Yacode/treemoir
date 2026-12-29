-- assets.db — WeChat chat-asset contract (t1)
-- Owner: t1 (data-engineer). Consumers: t2 (sync/extract messages), t3 (embed + hybrid search),
-- t4 (attachment text extraction / export), t5 (web UI).
--
-- Conventions
--   * Chat identity  : chats.chat_id = WeChat username (wxid_… / <id>@chatroom / gh_…).
--                      chats.md5     = the Msg_<md5> table suffix == msg/attach/<md5> dir name.
--   * Message identity: (chat_id, db_shard, local_id). The message_<N>.db.sqlite files are
--                      *time-partitioned* copies of the same per-chat table: Msg_<md5> exists in
--                      several shards, each holding a disjoint create_time window, and local_id
--                      restarts inside every shard. Never key on (chat_id, local_id) alone.
--   * Timestamps     : unix seconds (INTEGER), matching Msg_*.create_time.
--   * Incremental sync: sync_state holds a per-source cursor; messages use
--                      (create_time, local_id) ascending as the natural cursor.
--   * FTS5           : the FTS tables store *pre-segmented* text (jieba words joined by spaces);
--                      queries must pass the same segmentation. Raw text stays in the base table.
--
-- Idempotent: every statement uses IF NOT EXISTS; wca init-db may be re-run safely.

PRAGMA user_version = 1;

-- ---------------------------------------------------------------- accounts / chats

CREATE TABLE IF NOT EXISTS account (
    account_id      TEXT PRIMARY KEY,            -- <account_id>
    wxid            TEXT NOT NULL,               -- <wxid>
    display_name    TEXT,
    wechat_root     TEXT,                        -- absolute path of xwechat_files/<account>
    plain_db_root   TEXT,                        -- absolute path of db_storage
    created_at      INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS chats (
    chat_id         TEXT PRIMARY KEY,            -- username
    md5             TEXT NOT NULL UNIQUE,        -- Msg_<md5> / msg/attach/<md5>
    display_name    TEXT,
    kind            TEXT NOT NULL DEFAULT 'other'
                    CHECK (kind IN ('contact','group','official','service','system','other')),
    local_type      INTEGER,                     -- contact.local_type when known
    is_hidden       INTEGER NOT NULL DEFAULT 0,  -- session.is_hidden
    msg_count       INTEGER NOT NULL DEFAULT 0,
    first_ts        INTEGER,
    last_ts         INTEGER,
    last_msg_ts     INTEGER,
    last_msg_summary TEXT,
    attach_dir      TEXT,                        -- abs path msg/attach/<md5> when it exists
    attach_count    INTEGER NOT NULL DEFAULT 0,
    unmapped        INTEGER NOT NULL DEFAULT 0,  -- 1 = chat not present in contact DB
    updated_at      INTEGER
);

CREATE INDEX IF NOT EXISTS chats_last_ts_idx ON chats(last_ts DESC);
CREATE INDEX IF NOT EXISTS chats_kind_idx    ON chats(kind);

CREATE TABLE IF NOT EXISTS contacts (
    username        TEXT PRIMARY KEY,
    display_name    TEXT,                        -- remark > nick_name > alias > username
    remark          TEXT,
    nick_name       TEXT,
    alias           TEXT,
    local_type      INTEGER,
    is_group        INTEGER NOT NULL DEFAULT 0,
    is_friend       INTEGER NOT NULL DEFAULT 0,
    delete_flag     INTEGER NOT NULL DEFAULT 0,
    description     TEXT,
    head_img_md5    TEXT,
    md5             TEXT,                        -- md5(username): joins chats.md5 / attach dirs
    updated_at      INTEGER
);

CREATE INDEX IF NOT EXISTS contacts_md5_idx ON contacts(md5);
CREATE INDEX IF NOT EXISTS contacts_name_idx ON contacts(display_name);

CREATE TABLE IF NOT EXISTS chat_members (
    chat_id         TEXT NOT NULL REFERENCES chats(chat_id) ON DELETE CASCADE,
    member_username TEXT NOT NULL,
    display_name    TEXT,
    PRIMARY KEY (chat_id, member_username)
) WITHOUT ROWID;

-- ---------------------------------------------------------------- messages

CREATE TABLE IF NOT EXISTS messages (
    chat_id         TEXT NOT NULL REFERENCES chats(chat_id) ON DELETE CASCADE,
    local_id        INTEGER NOT NULL,            -- Msg_*.local_id
    db_shard        INTEGER NOT NULL,            -- message_<N>.db.sqlite
    server_id       INTEGER,
    local_type      INTEGER NOT NULL,            -- raw 32-bit value from Msg_*.local_type
    base_type       INTEGER NOT NULL,            -- local_type & 0xFFFFFFFF (1 text, 3 image, 34 voice, 43 video, 49 appmsg, …)
    sub_type        INTEGER NOT NULL DEFAULT 0,  -- local_type >> 32
    appmsg_type     INTEGER,                     -- <appmsg><type> for base_type=49 (6 = file, 5 = link, 33/36 = mini program …)
    sort_seq        INTEGER,
    create_time     INTEGER NOT NULL,
    status          INTEGER,
    sender_id       INTEGER,                     -- Msg_*.real_sender_id (-> Name2Id.rowid)
    sender_username TEXT,                        -- resolved via Name2Id / chat_members
    sender_name     TEXT,                        -- contact display name when known
    is_sender       INTEGER NOT NULL DEFAULT 0,  -- 1 = sent by the account owner
    content         TEXT,                        -- normalized plain text (XML stripped for appmsg)
    raw_content     TEXT,                        -- fully decompressed message_content (may be XML)
    content_encoding TEXT NOT NULL DEFAULT 'plain'
                    CHECK (content_encoding IN ('plain','zstd','missing')),
    attachment_id   INTEGER REFERENCES attachments(attachment_id) ON DELETE SET NULL,
    ingest_seq      INTEGER,                     -- monotonic ingest watermark, bumped on every write
    PRIMARY KEY (chat_id, db_shard, local_id)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS messages_time_idx    ON messages(create_time);
CREATE INDEX IF NOT EXISTS messages_chat_time_idx ON messages(chat_id, create_time);
-- Covering index for People recent_me/recent_other activity aggregation (index-only scan).
CREATE INDEX IF NOT EXISTS messages_activity_idx ON messages(chat_id, is_sender, create_time);
CREATE UNIQUE INDEX IF NOT EXISTS messages_identity_uq ON messages(chat_id, db_shard, local_id);
CREATE INDEX IF NOT EXISTS messages_type_idx    ON messages(base_type);
CREATE INDEX IF NOT EXISTS messages_sender_idx  ON messages(sender_username);
-- Covering indexes for the attachment indexer (t3): without them loading the
-- image/video/appmsg reference maps scans the whole 2M-row table (~30 s/run).
CREATE INDEX IF NOT EXISTS messages_ref_cover_idx
    ON messages(base_type, chat_id, create_time, db_shard, local_id);
CREATE INDEX IF NOT EXISTS messages_appmsg_idx
    ON messages(appmsg_type) WHERE appmsg_type IS NOT NULL;
-- /api/meta and every "type distribution" aggregate: SELECT base_type, appmsg_type,
-- count(*) FROM messages GROUP BY 1,2 — 80.6 s without this index on 2.05M rows,
-- 0.16 s with it.  Keep it in every rebuilt database.
CREATE INDEX IF NOT EXISTS messages_types_idx
    ON messages(base_type, appmsg_type);
-- Ingest watermark used by the native keyword daemon's delta and by incremental
-- maintenance: new/updated rows are found by ingest_seq, never by create_time,
-- so late-arriving old-timestamp messages are not missed.
CREATE INDEX IF NOT EXISTS messages_ingest_idx
    ON messages(ingest_seq);

-- Keyword index: content_tok holds jieba-segmented text (space separated).
-- NOTE: local_id restarts in every message shard, so db_shard is part of the
-- message identity; keep it in the FTS payload too (join key, not indexed).
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    content_tok,
    chat_id UNINDEXED,
    db_shard UNINDEXED,
    local_id UNINDEXED,
    tokenize = 'unicode61 remove_diacritics 2'
);

-- ---------------------------------------------------------------- attachments

CREATE TABLE IF NOT EXISTS attachments (
    attachment_id   INTEGER PRIMARY KEY,
    kind            TEXT NOT NULL
                    CHECK (kind IN ('file','image','video','voice','emoji','thumb','other')),
    chat_id         TEXT REFERENCES chats(chat_id) ON DELETE CASCADE,
    local_id        INTEGER,                     -- owning message id within chat_id (NULL = dir-only)
    msg_time        INTEGER,
    rel_path        TEXT,                        -- path relative to wechat_root (e.g. msg/file/2025-08/x.xlsx)
    abs_path        TEXT NOT NULL,
    file_name       TEXT,
    ext             TEXT,
    mime            TEXT,
    size            INTEGER,
    mtime           INTEGER,
    content_md5     TEXT,                        -- md5 of bytes on disk (dedupe key)
    sha256          TEXT,                        -- sha256 of bytes on disk (primary dedupe key, t3)
    declared_md5    TEXT,                        -- md5 advertised by the message XML (files/images/videos)
    mapping         TEXT NOT NULL DEFAULT 'unknown'
                    CHECK (mapping IN ('exact','dir','approx','unknown')),
    mapping_kind    TEXT,                        -- exact | dir | approx | ghost (t3 UI semantics)
    mapping_confidence REAL,                     -- 0..1; images/videos are capped low (approx)
    mapping_note    TEXT,
    decrypt_state   TEXT NOT NULL DEFAULT 'n/a'
                    CHECK (decrypt_state IN ('n/a','plain','xor','v1','v2_locked','truncated')),
    text_status     TEXT NOT NULL DEFAULT 'pending'
                    CHECK (text_status IN ('pending','done','failed','skipped','n/a')),
    extract_state   TEXT NOT NULL DEFAULT 'pending',   -- pending | done | failed | skipped | n/a
    ocr_status      TEXT NOT NULL DEFAULT 'none',      -- none | pending | done | failed | skipped
    text_chars      INTEGER NOT NULL DEFAULT 0,
    meta_json       TEXT,                        -- ffprobe / image dimensions / error detail
    thumb_path      TEXT,                        -- relative to work_dir/thumbs/<sha256>.jpg
    decoded_path    TEXT,                        -- relative to work_dir/decoded/... (V2 decrypted cache)
    dup_of          INTEGER REFERENCES attachments(attachment_id) ON DELETE SET NULL,
    created_at      INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS attachments_abs_uq ON attachments(abs_path);
CREATE INDEX IF NOT EXISTS attachments_md5_idx   ON attachments(content_md5);
CREATE INDEX IF NOT EXISTS attachments_chat_idx  ON attachments(chat_id, msg_time);
CREATE INDEX IF NOT EXISTS attachments_kind_idx  ON attachments(kind, text_status);
CREATE INDEX IF NOT EXISTS attachments_decl_idx  ON attachments(declared_md5);
CREATE INDEX IF NOT EXISTS attachments_sha_idx   ON attachments(sha256);
CREATE INDEX IF NOT EXISTS attachments_name_idx  ON attachments(file_name, size);
-- --has-attachments / --ext filters are an EXISTS against attachments keyed on
-- (chat_id, local_id); without this index that probe degrades to scanning every
-- attachment of the chat (measured: 100 s+ on the real 2 M-message DB).
CREATE INDEX IF NOT EXISTS attachments_msg_idx   ON attachments(chat_id, local_id);

CREATE TABLE IF NOT EXISTS file_texts (
    attachment_id   INTEGER PRIMARY KEY REFERENCES attachments(attachment_id) ON DELETE CASCADE,
    extractor       TEXT NOT NULL,               -- pymupdf | pypdf | docx | openpyxl | csv | plain | ocr | …
    text            TEXT,
    chars           INTEGER NOT NULL DEFAULT 0,
    pages           INTEGER,
    truncated       INTEGER NOT NULL DEFAULT 0,
    error           TEXT,
    extracted_at    INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);

CREATE VIRTUAL TABLE IF NOT EXISTS file_texts_fts USING fts5(
    text_tok,
    attachment_id UNINDEXED,
    tokenize = 'unicode61 remove_diacritics 2'
);

-- ---------------------------------------------------------------- embeddings (t3)

CREATE TABLE IF NOT EXISTS embeddings (
    owner_kind      TEXT NOT NULL CHECK (owner_kind IN ('message','attachment','chat')),
    owner_id        TEXT NOT NULL,               -- '<chat_id>:<local_id>' | '<attachment_id>' | chat_id
    model           TEXT NOT NULL,               -- e.g. BAAI/bge-small-zh-v1.5
    dim             INTEGER NOT NULL,
    vec             BLOB NOT NULL,               -- float32 little-endian, dim * 4 bytes
    created_at      INTEGER NOT NULL DEFAULT (strftime('%s','now')),
    PRIMARY KEY (owner_kind, owner_id, model)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS embeddings_model_idx ON embeddings(model);

-- ---------------------------------------------------------------- sync bookkeeping

CREATE TABLE IF NOT EXISTS sync_state (
    source          TEXT PRIMARY KEY,            -- 'message_0' | 'contact' | 'session' | 'attach' | 'fts'
    cursor_ts       INTEGER NOT NULL DEFAULT 0,  -- last processed create_time
    cursor_local_id INTEGER NOT NULL DEFAULT 0,  -- tie-breaker within cursor_ts
    rows_seen       INTEGER NOT NULL DEFAULT 0,
    rows_written    INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'idle'
                    CHECK (status IN ('idle','running','ok','error')),
    note            TEXT,
    updated_at      INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS schema_meta (
    key             TEXT PRIMARY KEY,
    value           TEXT,
    updated_at      INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);

INSERT OR IGNORE INTO schema_meta (key, value) VALUES
    ('schema_version',     '1'),
    ('fts_tokenizer',      'jieba'),
    ('messages_identity',  'chat_id,db_shard,local_id');

-- ---------------------------------------------------------------- convenience views

CREATE VIEW IF NOT EXISTS v_message AS
SELECT m.chat_id,
       c.display_name       AS chat_name,
       c.kind               AS chat_kind,
       m.local_id,
       m.create_time,
       datetime(m.create_time,'unixepoch','localtime') AS created_at_local,
       m.base_type,
       m.appmsg_type,
       m.sender_username,
       m.sender_name,
       m.is_sender,
       m.content,
       m.attachment_id
FROM messages m
JOIN chats c ON c.chat_id = m.chat_id;

CREATE VIEW IF NOT EXISTS v_attachment AS
SELECT a.attachment_id,
       a.kind,
       a.chat_id,
       ch.display_name AS chat_name,
       a.local_id,
       a.msg_time,
       a.file_name,
       a.ext,
       a.size,
       a.mapping,
       a.decrypt_state,
       a.text_status,
       a.abs_path,
       a.content_md5,
       a.declared_md5,
       f.extractor,
       f.chars AS text_chars
FROM attachments a
LEFT JOIN chats ch ON ch.chat_id = a.chat_id
LEFT JOIN file_texts f ON f.attachment_id = a.attachment_id;