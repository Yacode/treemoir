use crate::index::{messages_have_ingest_seq, type_rule, Hit, Index, QueryFilters, TypeRule};
use crate::sqlite::Db;
use std::collections::HashSet;
use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::sync::{Arc, RwLock};
use std::thread;
use std::time::{Duration, UNIX_EPOCH};

#[derive(Clone)]
struct DeltaDoc {
    chat_id: String,
    chat_name: String,
    shard: u16,
    local_id: i64,
    time: i64,
    base_type: u32,
    appmsg_type: i32,
    sender_name: String,
    sender_username: String,
    is_sender: u8,
    content: String,
    content_lower: String,
    ingest_seq: i64,
}

#[derive(Default)]
struct DeltaState {
    docs: Vec<DeltaDoc>,
    last_sig: (u64, u64, u64, u64),
    truncated: bool,
    build_seq: i64,
    rebuilding: bool,
    stale: bool,
    last_logged: usize,
}

impl DeltaDoc {
    fn to_hit(&self, score: f64) -> Hit {
        Hit {
            chat_id: self.chat_id.clone(),
            chat_name: self.chat_name.clone(),
            shard: self.shard,
            local_id: self.local_id,
            time: self.time,
            base_type: self.base_type,
            appmsg_type: self.appmsg_type,
            sender_name: self.sender_name.clone(),
            sender_username: self.sender_username.clone(),
            is_sender: self.is_sender,
            content: self.content.clone(),
            score,
        }
    }
}

fn file_sig(path: &Path) -> (u64, u64) {
    match fs::metadata(path) {
        Ok(m) => {
            let mt = m
                .modified()
                .ok()
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|d| d.as_nanos() as u64)
                .unwrap_or(0);
            (m.len(), mt)
        }
        Err(_) => (0, 0),
    }
}

const DELTA_LIMIT: usize = 50_000;

fn refresh_delta(
    db_path: &Path,
    build_epoch: i64,
    build_seq: i64,
) -> Result<(Vec<DeltaDoc>, (u64, u64, u64, u64), bool, i64), String> {
    let db_sig = file_sig(db_path);
    let wal_sig = file_sig(&PathBuf::from(format!("{}-wal", db_path.display())));
    let sig = (db_sig.0, db_sig.1, wal_sig.0, wal_sig.1);
    let db = Db::open_readonly_stable(&db_path.to_string_lossy())?;
    // Prefer the monotonic ingest watermark: it catches late-arriving messages
    // whose create_time is older than the index build timestamp, and updates to
    // existing rows.  Databases not yet migrated fall back to the legacy epoch.
    let has_seq = messages_have_ingest_seq(&db);
    let sql = if has_seq {
        // Use the bare indexed column (messages_ingest_idx).  Wrapping it in
        // coalesce(...,0) made SQLite full-scan all 2M rows on every 0.7s tick,
        // which is what burned 40-62% CPU while idle.  NULL seq rows belonged to
        // the base build and are not delta candidates anyway.
        format!(
            "SELECT m.chat_id, coalesce(c.display_name, m.chat_id), m.db_shard, m.local_id, \
                    m.create_time, m.base_type, m.appmsg_type, coalesce(m.sender_name,''), \
                    coalesce(m.sender_username,''), m.is_sender, coalesce(m.content,''), \
                    m.ingest_seq \
             FROM messages m LEFT JOIN chats c ON c.chat_id = m.chat_id \
             WHERE m.ingest_seq > {} \
             ORDER BY m.ingest_seq DESC LIMIT {}",
            build_seq,
            DELTA_LIMIT + 1
        )
    } else {
        format!(
            "SELECT m.chat_id, coalesce(c.display_name, m.chat_id), m.db_shard, m.local_id, \
                    m.create_time, m.base_type, m.appmsg_type, coalesce(m.sender_name,''), \
                    coalesce(m.sender_username,''), m.is_sender, coalesce(m.content,''), 0 \
             FROM messages m LEFT JOIN chats c ON c.chat_id = m.chat_id \
             WHERE m.create_time > {} ORDER BY m.create_time DESC, m.local_id DESC LIMIT {}",
            build_epoch,
            DELTA_LIMIT + 1
        )
    };
    let mut st = db.prep(&sql)?;
    let mut docs = Vec::new();
    while st.step()? {
        let content = st.text(10);
        docs.push(DeltaDoc {
            chat_id: st.text(0),
            chat_name: st.text(1),
            shard: st.i32(2).max(0) as u16,
            local_id: st.i64(3),
            time: st.i64(4),
            base_type: st.i32(5).max(0) as u32,
            appmsg_type: st.opt_i32(6).unwrap_or(-1),
            sender_name: st.text(7),
            sender_username: st.text(8),
            is_sender: if st.i32(9) != 0 { 1 } else { 0 },
            content_lower: content.to_lowercase(),
            content,
            ingest_seq: st.i64(11),
        });
    }
    let truncated = docs.len() > DELTA_LIMIT;
    if truncated {
        docs.truncate(DELTA_LIMIT);
    }
    let max_seq = docs.iter().map(|d| d.ingest_seq).max().unwrap_or(build_seq);
    Ok((docs, sig, truncated, max_seq))
}

fn spawn_rebuild(
    db_path: PathBuf,
    dir: PathBuf,
    index: Arc<RwLock<Arc<Index>>>,
    state: Arc<RwLock<DeltaState>>,
) {
    {
        let mut s = state.write().unwrap();
        if s.rebuilding {
            return;
        }
        s.rebuilding = true;
    }
    thread::spawn(move || {
        println!("[searchd] delta reached rebuild threshold; rebuilding index in background");
        match crate::index::build_index(&db_path, &dir) {
            Ok(sum) => match Index::load(&crate::index::index_path(&dir)) {
                Ok(new_idx) => {
                    let new_seq = new_idx.build_seq;
                    let new_epoch = new_idx.build_epoch;
                    {
                        let mut g = index.write().unwrap();
                        *g = Arc::new(new_idx);
                    }
                    {
                        let mut s = state.write().unwrap();
                        s.docs.clear();
                        s.last_sig = (0, 0, 0, 0);
                        s.truncated = false;
                        s.stale = false;
                        s.build_seq = new_seq;
                        s.rebuilding = false;
                    }
                    println!(
                        "[searchd] rebuild complete docs={} epoch={} seq={} in {:.1}s",
                        sum.n_docs, new_epoch, new_seq, sum.seconds
                    );
                }
                Err(e) => {
                    let mut s = state.write().unwrap();
                    s.rebuilding = false;
                    eprintln!("[searchd] reload after rebuild failed: {}", e);
                }
            },
            Err(e) => {
                let mut s = state.write().unwrap();
                s.rebuilding = false;
                eprintln!("[searchd] background rebuild failed: {}", e);
            }
        }
    });
}

fn start_delta_refresher(
    db_path: PathBuf,
    dir: PathBuf,
    index: Arc<RwLock<Arc<Index>>>,
    state: Arc<RwLock<DeltaState>>,
    threshold: usize,
) {
    // 0.7s polling was a leftover from the full-table-scan days.  With the indexed
    // watermark query a 2s tick (configurable) is cheap and still far below the
    // watcher's sync cadence; unchanged file signatures never open SQLite at all.
    let interval_ms = std::env::var("WXIDX_DELTA_INTERVAL_MS")
        .ok()
        .and_then(|v| v.parse::<u64>().ok())
        .unwrap_or(2_000)
        .clamp(250, 60_000);
    thread::spawn(move || loop {
        let (build_epoch, build_seq) = {
            let g = index.read().unwrap();
            (g.build_epoch, g.build_seq)
        };
        let db_sig = file_sig(&db_path);
        let wal_sig = file_sig(&PathBuf::from(format!("{}-wal", db_path.display())));
        let sig = (db_sig.0, db_sig.1, wal_sig.0, wal_sig.1);
        let (unchanged, rebuilding) = {
            let s = state.read().unwrap();
            (s.last_sig == sig && s.build_seq == build_seq, s.rebuilding)
        };
        if !unchanged {
            match refresh_delta(&db_path, build_epoch, build_seq) {
                Ok((docs, sig2, truncated, _max_seq)) => {
                    let changed = docs.len();
                    let stale = truncated || changed >= threshold;
                    let log_now = {
                        let mut s = state.write().unwrap();
                        s.docs = docs;
                        s.last_sig = sig2;
                        s.truncated = truncated;
                        s.stale = stale;
                        s.build_seq = build_seq;
                        // Log once per distinct delta size instead of every tick:
                        // the watcher touches the WAL repeatedly without changing the
                        // delta, which used to print 15k+ duplicate lines.
                        if changed != s.last_logged {
                            s.last_logged = changed;
                            changed > 0
                        } else {
                            false
                        }
                    };
                    if stale && !rebuilding {
                        spawn_rebuild(
                            db_path.clone(),
                            dir.clone(),
                            index.clone(),
                            state.clone(),
                        );
                    }
                    if log_now {
                        if !stale {
                            println!("[searchd] delta refreshed: {} new messages since index build", changed);
                        } else {
                            println!(
                                "[searchd] delta {} docs (index lagging; rebuild in progress)",
                                changed
                            );
                        }
                    }
                }
                Err(e) => {
                    // DB may be busy or in the middle of a checkpoint; retry next tick.
                    eprintln!("[searchd] delta refresh failed: {}", e);
                }
            }
        }
        thread::sleep(Duration::from_millis(interval_ms));
    });
}

fn matches_delta(d: &DeltaDoc, f: &QueryFilters, rules: &[TypeRule]) -> bool {
    if let Some(a) = f.after {
        if d.time < a {
            return false;
        }
    }
    if let Some(b) = f.before {
        if d.time > b {
            return false;
        }
    }
    if let Some(bt) = f.base_type {
        if d.base_type != bt {
            return false;
        }
    }
    if !rules.is_empty() && !rules.iter().any(|r| r.matches(d.base_type, d.appmsg_type)) {
        return false;
    }
    if let Some(chat) = &f.chat {
        let raw = chat.trim();
        let exact = (raw.contains('@') || raw.starts_with("wxid_")) && raw.len() > 6;
        if exact {
            if d.chat_id != raw {
                return false;
            }
        } else {
            let low = raw.to_lowercase();
            if !d.chat_id.to_lowercase().contains(&low) && !d.chat_name.to_lowercase().contains(&low) {
                return false;
            }
        }
    }
    if f.group_only && !d.chat_id.ends_with("@chatroom") {
        return false;
    }
    if let Some(s) = &f.sender {
        let sl = s.trim().to_lowercase();
        if !sl.is_empty()
            && d.sender_username.to_lowercase() != sl
            && !d.sender_name.to_lowercase().contains(&sl)
        {
            return false;
        }
    }
    true
}

fn delta_search(
    docs: &[DeltaDoc],
    tokens: &[String],
    qf: &QueryFilters,
    want: usize,
    op: &str,
) -> (Vec<Hit>, u32, bool, String) {
    if tokens.is_empty() {
        return (Vec::new(), 0, false, op.to_string());
    }
    let lowered: Vec<String> = tokens.iter().map(|t| t.trim().to_lowercase()).filter(|t| !t.is_empty()).collect();
    if lowered.is_empty() {
        return (Vec::new(), 0, false, op.to_string());
    }
    let rules: Vec<TypeRule> = qf.types.iter().map(|s| type_rule(s)).collect();
    let mut matches: Vec<(f64, usize)> = Vec::new();
    let mut matched_count: u32 = 0;
    for (i, d) in docs.iter().enumerate() {
        if !matches_delta(d, qf, &rules) {
            continue;
        }
        let mut hits = 0usize;
        for t in &lowered {
            if !t.is_empty() && d.content_lower.contains(t.as_str()) {
                hits += 1;
            }
        }
        let ok = match op {
            "and" => hits == lowered.len(),
            "or" | "prefix" => hits > 0,
            "none" => hits == lowered.len(),
            _ => hits == lowered.len(),
        };
        if ok {
            matched_count = matched_count.saturating_add(1).min(1001);
            let score = 0.8 + 1.15 * hits as f64;
            matches.push((score, i));
        }
    }
    let mut used_op = op.to_string();
    if matches.is_empty() && op == "and" {
        // fall back to OR within the delta
        for (i, d) in docs.iter().enumerate() {
            if !matches_delta(d, qf, &rules) {
                continue;
            }
            let mut hits = 0usize;
            for t in &lowered {
                if !t.is_empty() && d.content_lower.contains(t.as_str()) {
                    hits += 1;
                }
            }
            if hits > 0 {
                matched_count = matched_count.saturating_add(1).min(1001);
                matches.push((0.6 + 1.0 * hits as f64, i));
            }
        }
        if !matches.is_empty() {
            used_op = "or".to_string();
        }
    }
    matches.sort_by(|a, b| b.0.total_cmp(&a.0).then_with(|| docs[b.1].time.cmp(&docs[a.1].time)));
    let total = matched_count.min(1000);
    let capped = matched_count > 1000;
    let hits: Vec<Hit> = matches
        .into_iter()
        .take(want)
        .map(|(score, i)| docs[i].to_hit(score))
        .collect();
    (hits, total, capped, used_op)
}

fn hex_encode(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for &b in bytes {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0x0f) as usize] as char);
    }
    out
}
fn hex_decode(s: &str) -> Result<Vec<u8>, String> {
    let bytes = s.as_bytes();
    if bytes.len() % 2 != 0 {
        return Err("odd hex length".to_string());
    }
    let mut out = Vec::with_capacity(bytes.len() / 2);
    let mut i = 0;
    while i < bytes.len() {
        let hi = hex_val(bytes[i])?;
        let lo = hex_val(bytes[i + 1])?;
        out.push((hi << 4) | lo);
        i += 2;
    }
    Ok(out)
}
fn hex_val(b: u8) -> Result<u8, String> {
    match b {
        b'0'..=b'9' => Ok(b - b'0'),
        b'a'..=b'f' => Ok(b - b'a' + 10),
        b'A'..=b'F' => Ok(b - b'A' + 10),
        _ => Err("bad hex".to_string()),
    }
}
fn dec_hex_text(s: &str) -> Result<String, String> {
    if s.is_empty() {
        return Ok(String::new());
    }
    let b = hex_decode(s)?;
    Ok(String::from_utf8_lossy(&b).into_owned())
}
fn enc_hex_text(s: &str) -> String {
    hex_encode(s.as_bytes())
}

struct SearchReply {
    op: String,
    total: u32,
    capped: bool,
    hits: Vec<Hit>,
    stale: bool,
}

fn handle_query(index: &Index, delta_state: &DeltaState, line: &str) -> Result<SearchReply, String> {
    let parts: Vec<&str> = line.split('\t').collect();
    if parts.len() < 10 {
        return Err(format!("bad request fields: {}", parts.len()));
    }
    // Q, after, before, base_type, types_csv, chat_hex, sender_hex, group, want, tokens_csv
    let parse_opt_i64 = |s: &str| -> Option<i64> {
        if s.is_empty() { None } else { s.parse::<i64>().ok() }
    };
    let after = parse_opt_i64(parts[1]);
    let before = parse_opt_i64(parts[2]);
    let base_type = parts[3].parse::<u32>().ok();
    let types: Vec<String> = parts[4]
        .split(',')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    let chat = dec_hex_text(parts[5])?;
    let sender = dec_hex_text(parts[6])?;
    let group_only = parts[7] == "1";
    let want = parts[8].parse::<usize>().unwrap_or(20).clamp(1, 1000);
    let mut tokens: Vec<String> = Vec::new();
    if !parts[9].is_empty() {
        for tok in parts[9].split(',') {
            let t = dec_hex_text(tok)?;
            if !t.trim().is_empty() {
                tokens.push(t);
            }
        }
    }
    let qf = QueryFilters {
        after,
        before,
        base_type,
        types,
        chat: if chat.is_empty() { None } else { Some(chat) },
        sender: if sender.is_empty() { None } else { Some(sender) },
        group_only,
    };
    let (op, base_total, base_capped, base_pairs) = index.search(&tokens, &qf, want);
    let mut hits: Vec<Hit> = base_pairs
        .into_iter()
        .map(|(doc, score)| index.hit(doc, score))
        .collect();
    // Delta holds new AND updated rows; a delta key overrides the stale base copy.
    if !delta_state.docs.is_empty() {
        let delta_keys: HashSet<(String, u16, i64)> = delta_state
            .docs
            .iter()
            .map(|d| (d.chat_id.clone(), d.shard, d.local_id))
            .collect();
        hits.retain(|h| !delta_keys.contains(&(h.chat_id.clone(), h.shard, h.local_id)));
    }
    // Choose the same operator as the base query.
    let delta_op = if op == "none" { "and" } else { op.as_str() };
    let (delta_hits, delta_total, delta_capped, _used_op) =
        delta_search(&delta_state.docs, &tokens, &qf, want, delta_op);
    let mut total = base_total.saturating_add(delta_total);
    let mut capped = base_capped || delta_capped;
    if total >= 1000 {
        total = 1000;
        capped = true;
    }
    if !delta_hits.is_empty() {
        hits.extend(delta_hits);
        let mut seen: HashSet<String> = HashSet::with_capacity(hits.len());
        hits.retain(|h| seen.insert(format!("{}:{}:{}", h.chat_id, h.shard, h.local_id)));
        hits.sort_by(|a, b| b.score.total_cmp(&a.score).then_with(|| b.time.cmp(&a.time)));
        hits.truncate(want);
    }
    let final_op = if op == "none" && !hits.is_empty() { "or".to_string() } else if op == "none" { "none".to_string() } else { op };
    let stale = delta_state.truncated || delta_state.stale;
    Ok(SearchReply { op: final_op, total, capped, hits, stale })
}

fn write_reply(stream: &mut UnixStream, res: &Result<SearchReply, String>) {
    match res {
        Ok(r) => {
            let mut out = String::with_capacity(256 + r.hits.len() * 512);
            out.push_str(&format!("OK\t{}\t{}\t{}\t{}\t{}\n", r.op, r.total, if r.capped { 1 } else { 0 }, r.hits.len(), if r.stale { 1 } else { 0 }));
            for h in &r.hits {
                out.push_str(&format!(
                    "{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{:.6}\n",
                    enc_hex_text(&h.chat_id),
                    enc_hex_text(&h.chat_name),
                    h.shard,
                    h.local_id,
                    h.time,
                    h.base_type,
                    h.appmsg_type,
                    enc_hex_text(&h.sender_name),
                    enc_hex_text(&h.sender_username),
                    h.is_sender,
                    enc_hex_text(&h.content),
                    h.score
                ));
            }
            let _ = stream.write_all(out.as_bytes());
        }
        Err(e) => {
            let _ = stream.write_all(format!("ERR\t{}\n", e).as_bytes());
        }
    }
}

fn serve_conn(mut stream: UnixStream, index: Arc<RwLock<Arc<Index>>>, delta: Arc<RwLock<DeltaState>>) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));
    let reader_stream = match stream.try_clone() {
        Ok(s) => s,
        Err(_) => return,
    };
    let mut reader = BufReader::new(reader_stream);
    let mut line = String::new();
    loop {
        line.clear();
        match reader.read_line(&mut line) {
            Ok(0) => break,
            Ok(_) => {
                let trimmed = line.trim_end_matches(['\r', '\n']);
                if trimmed.is_empty() {
                    continue;
                }
                if trimmed == "PING" {
                    let _ = stream.write_all(b"PONG\n");
                    continue;
                }
                let res = if trimmed.starts_with("Q\t") {
                    let ds = delta.read().unwrap();
                    let idx = { let g = index.read().unwrap(); g.clone() };
                    handle_query(&idx, &ds, trimmed)
                } else {
                    Err("unknown command".to_string())
                };
                write_reply(&mut stream, &res);
            }
            Err(_) => break,
        }
    }
}

pub fn serve(
    socket: &Path,
    db_path: &Path,
    dir: &Path,
    index: Arc<RwLock<Arc<Index>>>,
) -> Result<(), String> {
    if socket.exists() {
        let _ = fs::remove_file(socket);
    }
    if let Some(parent) = socket.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("create socket dir: {}", e))?;
    }
    let listener = UnixListener::bind(socket).map_err(|e| format!("bind {}: {}", socket.display(), e))?;
    let _ = fs::set_permissions(socket, fs::Permissions::from_mode(0o600));
    let threshold = std::env::var("WXIDX_REBUILD_DELTA")
        .ok()
        .and_then(|v| v.parse::<usize>().ok())
        .unwrap_or(20_000)
        .max(1);
    let delta = Arc::new(RwLock::new(DeltaState::default()));
    let (build_epoch, build_seq, n_docs, n_terms) = {
        let g = index.read().unwrap();
        (g.build_epoch, g.build_seq, g.n_docs, g.terms.len())
    };
    // Initial delta load (best effort) before accepting so the first query is fresh.
    if let Ok((docs, sig, truncated, _max_seq)) = refresh_delta(db_path, build_epoch, build_seq) {
        let mut d = delta.write().unwrap();
        let n = docs.len();
        d.docs = docs;
        d.last_sig = sig;
        d.truncated = truncated;
        d.build_seq = build_seq;
        d.stale = truncated || n >= threshold;
        if n > 0 {
            println!("[searchd] delta initial: {} new messages since index build", n);
        }
        if d.stale {
            drop(d);
            spawn_rebuild(db_path.to_path_buf(), dir.to_path_buf(), index.clone(), delta.clone());
        }
    }
    start_delta_refresher(db_path.to_path_buf(), dir.to_path_buf(), index.clone(), delta.clone(), threshold);
    println!("[searchd] ready socket={} docs={} terms={}", socket.display(), n_docs, n_terms);
    for conn in listener.incoming() {
        match conn {
            Ok(stream) => {
                let idx = index.clone();
                let dlt = delta.clone();
                thread::spawn(move || serve_conn(stream, idx, dlt));
            }
            Err(e) => {
                eprintln!("[searchd] accept error: {}", e);
            }
        }
    }
    Ok(())
}
