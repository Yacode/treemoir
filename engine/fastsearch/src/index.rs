// Immutable on-disk keyword index + fast query engine for Treemoir.
//
// The index is rebuilt from assets.db (messages + messages_fts) and loaded once
// into the resident `wxidx-search` daemon.  Queries never touch SQLite for the
// base snapshot; new messages after the build are handled as a tiny substring
// delta by the daemon.
use crate::sqlite::Db;
use std::cmp::Reverse;
use std::collections::{BinaryHeap, HashMap, HashSet};
use std::fs::{self, File};
use std::io::{BufWriter, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

const MAGIC: &[u8; 8] = b"WXFSIDX2";
const HEADER_LEN: usize = 160;
const TOP_THRESHOLD: usize = 64;
const TOP_KEEP: usize = 128;
const COUNT_CAP: u32 = 1000;

#[derive(Clone, Hash, PartialEq, Eq)]
struct DocKey {
    chat: u32,
    shard: u16,
    local: i64,
}

#[derive(Clone)]
pub struct Chat {
    pub id: String,
    pub name: String,
    pub kind: String,
}

#[derive(Clone)]
pub struct Term {
    pub df: u32,
    pub post_off: u64,
    pub post_len: u32,
    pub top_off: u64,
    pub top_cnt: u32,
}

pub struct Index {
    pub build_epoch: i64,
    pub build_seq: i64,
    pub chats: Vec<Chat>,
    pub chat_by_id: HashMap<String, u32>,
    pub sender_names: Vec<String>,
    pub sender_users: Vec<String>,
    pub sender_names_lower: Vec<String>,
    pub sender_users_lower: Vec<String>,
    pub n_docs: usize,
    pub avgdl: f64,
    // doc arrays, indexed by doc_id
    pub time: Vec<i64>,
    pub chat_idx: Vec<u32>,
    pub shard: Vec<u16>,
    pub local: Vec<i64>,
    pub base_type: Vec<u32>,
    pub appmsg_type: Vec<i32>,
    pub sender_name_idx: Vec<u32>,
    pub sender_user_idx: Vec<u32>,
    pub is_sender: Vec<u8>,
    pub doc_len: Vec<u16>,
    pub content_off: Vec<u64>,
    pub content_len: Vec<u32>,
    pub content: Vec<u8>,
    pub terms: HashMap<String, Term>,
    pub sorted_terms: Vec<String>,
    pub postings: Vec<u8>,
    pub top: Vec<u8>,
}

#[derive(Clone)]
pub struct QueryFilters {
    pub after: Option<i64>,
    pub before: Option<i64>,
    pub base_type: Option<u32>,
    pub types: Vec<String>,
    pub chat: Option<String>,
    pub sender: Option<String>,
    pub group_only: bool,
}

impl QueryFilters {
    pub fn is_empty(&self) -> bool {
        self.after.is_none()
            && self.before.is_none()
            && self.base_type.is_none()
            && self.types.is_empty()
            && self.chat.is_none()
            && self.sender.is_none()
            && !self.group_only
    }
}

#[derive(Clone)]
pub struct ResolvedFilters {
    pub after: Option<i64>,
    pub before: Option<i64>,
    pub base_type: Option<u32>,
    pub type_rules: Vec<TypeRule>,
    pub chat_ids: Option<HashSet<u32>>,
    pub sender_lower: Option<String>,
    pub group_only: bool,
}

#[derive(Clone)]
pub enum TypeRule {
    Base(u32),
    Appmsg(u32),
    BaseApp(u32, i32),
    Other,
}

impl TypeRule {
    pub fn matches(&self, base: u32, app: i32) -> bool {
        match *self {
            TypeRule::Base(b) => base == b,
            TypeRule::Appmsg(a) => base == 49 && app == a as i32,
            TypeRule::BaseApp(b, a) => base == b && app == a,
            TypeRule::Other => !matches!(base, 1 | 3 | 34 | 43 | 47 | 49 | 10000),
        }
    }
}

pub fn type_rule(label: &str) -> TypeRule {
    let raw = label.trim().to_lowercase();
    if let Ok(n) = raw.parse::<u32>() {
        return TypeRule::Base(n);
    }
    match raw.as_str() {
        "text" => TypeRule::Base(1),
        "image" => TypeRule::Base(3),
        "voice" => TypeRule::Base(34),
        "video" => TypeRule::Base(43),
        "sticker" | "emoji" => TypeRule::Base(47),
        "file" => TypeRule::BaseApp(49, 6),
        "link" => TypeRule::BaseApp(49, 5),
        "app" => TypeRule::Base(49),
        "system" => TypeRule::Base(10000),
        "other" => TypeRule::Other,
        _ => TypeRule::Base(u32::MAX),
    }
}

impl Index {
    pub fn chat_name(&self, idx: u32) -> &str {
        self.chats
            .get(idx as usize)
            .map(|c| c.name.as_str())
            .unwrap_or("")
    }

    pub fn content_of(&self, doc: u32) -> &str {
        let d = doc as usize;
        if d >= self.n_docs {
            return "";
        }
        let off = self.content_off[d] as usize;
        let len = self.content_len[d] as usize;
        if off + len <= self.content.len() {
            std::str::from_utf8(&self.content[off..off + len]).unwrap_or("")
        } else {
            ""
        }
    }

    pub fn resolve(&self, f: &QueryFilters) -> ResolvedFilters {
        let mut type_rules: Vec<TypeRule> = Vec::new();
        for t in &f.types {
            type_rules.push(type_rule(t));
        }
        let chat_ids = f.chat.as_ref().map(|raw| {
            let raw = raw.trim();
            let lower = raw.to_lowercase();
            let exact = (raw.contains('@') || raw.starts_with("wxid_")) && raw.len() > 6;
            let mut set = HashSet::new();
            for (i, c) in self.chats.iter().enumerate() {
                let ok = if exact {
                    c.id == raw
                } else {
                    c.id.to_lowercase().contains(&lower) || c.name.to_lowercase().contains(&lower)
                };
                if ok {
                    set.insert(i as u32);
                }
            }
            set
        });
        ResolvedFilters {
            after: f.after,
            before: f.before,
            base_type: f.base_type,
            type_rules,
            chat_ids,
            sender_lower: f.sender.as_ref().map(|s| s.trim().to_lowercase()).filter(|s| !s.is_empty()),
            group_only: f.group_only,
        }
    }

    pub fn matches(&self, doc: u32, f: &ResolvedFilters) -> bool {
        let d = doc as usize;
        if let Some(a) = f.after {
            if self.time[d] < a {
                return false;
            }
        }
        if let Some(b) = f.before {
            if self.time[d] > b {
                return false;
            }
        }
        let base = self.base_type[d];
        let app = self.appmsg_type[d];
        if let Some(bt) = f.base_type {
            if base != bt {
                return false;
            }
        }
        if !f.type_rules.is_empty()
            && !f.type_rules.iter().any(|r| r.matches(base, app))
        {
            return false;
        }
        if let Some(ids) = &f.chat_ids {
            if !ids.contains(&self.chat_idx[d]) {
                return false;
            }
        }
        if f.group_only && !self.chats[self.chat_idx[d] as usize].id.ends_with("@chatroom") {
            return false;
        }
        if let Some(s) = &f.sender_lower {
            let u = self.sender_users_lower[self.sender_user_idx[d] as usize].as_str();
            let n = self.sender_names_lower[self.sender_name_idx[d] as usize].as_str();
            // Python/SQLite semantics: sender_username exact OR sender_name LIKE %s%.
            // The daemon receives the raw value; keep case-insensitive matching.
            if u != s && !n.contains(s) {
                return false;
            }
        }
        true
    }

    fn idf(&self, df: u32) -> f64 {
        let n = self.n_docs.max(1) as f64;
        let df = df as f64;
        ((n - df + 0.5) / (df + 0.5) + 1.0).ln()
    }

    fn bm25(&self, tf: u32, dl: u16, df: u32) -> f64 {
        let k1 = 1.2f64;
        let b = 0.75f64;
        let avg = if self.avgdl > 0.0 { self.avgdl } else { 1.0 };
        let denom = tf as f64 + k1 * (1.0 - b + b * (dl as f64 / avg));
        if denom <= 0.0 {
            0.0
        } else {
            self.idf(df) * (tf as f64 * (k1 + 1.0)) / denom
        }
    }

    fn posting_slice(&self, t: &Term) -> &[u8] {
        let off = t.post_off as usize;
        let end = (off + t.post_len as usize).min(self.postings.len());
        if off >= end {
            &[]
        } else {
            &self.postings[off..end]
        }
    }

    fn top_entries(&self, t: &Term) -> impl Iterator<Item = (u32, f64)> + '_ {
        let off = t.top_off as usize;
        let cnt = t.top_cnt as usize;
        let blob = &self.top[off.min(self.top.len())..];
        (0..cnt).filter_map(move |i| {
            let p = i * 8;
            if p + 8 > blob.len() {
                return None;
            }
            let doc = u32::from_le_bytes([blob[p], blob[p + 1], blob[p + 2], blob[p + 3]]);
            let score = f32::from_le_bytes([blob[p + 4], blob[p + 5], blob[p + 6], blob[p + 7]]);
            Some((doc, score as f64))
        })
    }

    pub fn search(
        &self,
        tokens: &[String],
        qf: &QueryFilters,
        want: usize,
    ) -> (String, u32, bool, Vec<(u32, f64)>) {
        let tokens: Vec<String> = tokens
            .iter()
            .map(|t| t.trim().to_lowercase())
            .filter(|t| !t.is_empty())
            .collect();
        if tokens.is_empty() || want == 0 {
            return ("none".to_string(), 0, false, Vec::new());
        }
        let rf = self.resolve(qf);
        let entries: Vec<Option<&Term>> = tokens.iter().map(|t| self.terms.get(t)).collect();
        let all_present = entries.iter().all(|e| e.is_some());
        if all_present {
            let ts: Vec<&Term> = entries.iter().map(|e| e.unwrap()).collect();
            let (hits, total, capped) = if ts.len() == 1 {
                self.search_single(ts[0], &rf, want)
            } else {
                self.search_and(&ts, &rf, want)
            };
            if !hits.is_empty() {
                return ("and".to_string(), total, capped, hits);
            }
            // AND had terms but zero docs matching filters: legacy FTS returns
            // empty AND and then tries OR; if OR also empty returns none.
        }
        // OR pass over existing exact terms
        let existing: Vec<&Term> = entries.iter().filter_map(|e| *e).collect();
        if !existing.is_empty() {
            let (hits, total, capped) = if existing.len() == 1 {
                self.search_single(existing[0], &rf, want)
            } else {
                self.search_or(&existing, &rf, want)
            };
            if !hits.is_empty() {
                return ("or".to_string(), total, capped, hits);
            }
        }
        // Prefix pass: expand every token as a prefix, intersect matching docs.
        let prefixes: Vec<Vec<&Term>> = tokens
            .iter()
            .map(|tok| self.prefix_terms(tok))
            .collect();
        if !prefixes.is_empty() && prefixes.iter().all(|p| !p.is_empty()) {
            if prefixes.iter().all(|p| p.len() == 1) {
                let ts: Vec<&Term> = prefixes.iter().map(|p| p[0]).collect();
                let (hits, total, capped) = if ts.len() == 1 {
                    self.search_single(ts[0], &rf, want)
                } else {
                    self.search_and(&ts, &rf, want)
                };
                if !hits.is_empty() {
                    return ("prefix".to_string(), total, capped, hits);
                }
            } else {
                // Union terms for each prefix group, then intersect the groups.
                let hunt = self.search_prefix_groups(&prefixes, &rf, want);
                if !hunt.3.is_empty() {
                    return ("prefix".to_string(), hunt.0, hunt.1, hunt.3);
                }
            }
        }
        ("none".to_string(), 0, false, Vec::new())
    }

    fn prefix_terms(&self, token: &str) -> Vec<&Term> {
        let mut out = Vec::new();
        // Binary search on sorted terms; collect up to 256 matching terms.
        let start = match self.sorted_terms.binary_search_by(|s| s.as_str().cmp(token)) {
            Ok(i) => i.saturating_sub(0),
            Err(i) => i,
        };
        for key in self.sorted_terms.iter().skip(start) {
            if !key.starts_with(token) {
                break;
            }
            if let Some(t) = self.terms.get(key) {
                out.push(t);
                if out.len() >= 256 {
                    break;
                }
            }
        }
        out
    }

    fn search_single(
        &self,
        t: &Term,
        rf: &ResolvedFilters,
        want: usize,
    ) -> (Vec<(u32, f64)>, u32, bool) {
        let df = t.df;
        let total_cap = df.min(COUNT_CAP);
        let capped = df > COUNT_CAP;
        if rf_is_empty(rf) && t.top_cnt > 0 && want <= t.top_cnt as usize {
            let hits: Vec<(u32, f64)> = self.top_entries(t).take(want).collect();
            return (hits, total_cap, capped);
        }
        let mut heap: BinaryHeap<Reverse<ScoreDoc>> = BinaryHeap::with_capacity(want + 1);
        let mut matched: u32 = 0;
        let mut iter = PostingIter::new(self.posting_slice(t));
        while let Some((doc, tf)) = iter.next() {
            if !self.matches(doc, rf) {
                continue;
            }
            matched = matched.saturating_add(1).min(COUNT_CAP + 1);
            let sc = self.bm25(tf, self.doc_len[doc as usize], df);
            push_top(&mut heap, want, doc, sc);
        }
        let total = matched.min(COUNT_CAP);
        let capped = matched > COUNT_CAP;
        (heap_sorted(heap), total, capped)
    }

    fn search_and(
        &self,
        terms: &[&Term],
        rf: &ResolvedFilters,
        want: usize,
    ) -> (Vec<(u32, f64)>, u32, bool) {
        let mut iters: Vec<PostingIter<'_>> = terms.iter().map(|t| PostingIter::new(self.posting_slice(t))).collect();
        let mut cur: Vec<Option<(u32, u32)>> = iters.iter_mut().map(|it| it.next()).collect();
        let mut heap: BinaryHeap<Reverse<ScoreDoc>> = BinaryHeap::with_capacity(want + 1);
        let mut matched: u32 = 0;
        'outer: loop {
            if cur.iter().any(|c| c.is_none()) {
                break;
            }
            let mut max_doc = 0u32;
            for c in &cur {
                max_doc = max_doc.max(c.unwrap().0);
            }
            let mut all_same = true;
            for i in 0..cur.len() {
                let (doc, _) = cur[i].unwrap();
                if doc < max_doc {
                    all_same = false;
                    // advance this iterator until doc >= max_doc
                    loop {
                        match iters[i].next() {
                            Some((d, tf)) => {
                                cur[i] = Some((d, tf));
                                if d >= max_doc {
                                    break;
                                }
                            }
                            None => {
                                cur[i] = None;
                                break 'outer;
                            }
                        }
                    }
                }
            }
            if !all_same {
                continue;
            }
            let doc = max_doc;
            if self.matches(doc, rf) {
                matched = matched.saturating_add(1).min(COUNT_CAP + 1);
                let mut sc = 0.0f64;
                for (i, t) in terms.iter().enumerate() {
                    let tf = cur[i].unwrap().1;
                    sc += self.bm25(tf, self.doc_len[doc as usize], t.df);
                }
                push_top(&mut heap, want, doc, sc);
            }
            for i in 0..iters.len() {
                cur[i] = iters[i].next();
            }
        }
        let total = matched.min(COUNT_CAP);
        (heap_sorted(heap), total, matched > COUNT_CAP)
    }

    fn search_or(
        &self,
        terms: &[&Term],
        rf: &ResolvedFilters,
        want: usize,
    ) -> (Vec<(u32, f64)>, u32, bool) {
        // Fast unfiltered OR: merge each term's precomputed top list.  For terms
        // without a top list (rare words, df < TOP_THRESHOLD) score their postings.
        if rf_is_empty(rf) && terms.iter().all(|t| t.top_cnt > 0 || t.df as usize <= TOP_THRESHOLD) && want <= TOP_KEEP {
            let mut cand: HashMap<u32, f64> = HashMap::new();
            for t in terms {
                if t.top_cnt > 0 {
                    for (doc, sc) in self.top_entries(t) {
                        *cand.entry(doc).or_insert(0.0) += sc;
                    }
                } else {
                    let mut it = PostingIter::new(self.posting_slice(t));
                    while let Some((doc, tf)) = it.next() {
                        let sc = self.bm25(tf, self.doc_len[doc as usize], t.df);
                        *cand.entry(doc).or_insert(0.0) += sc;
                    }
                }
            }
            let mut hits: Vec<(u32, f64)> = cand.into_iter().collect();
            hits.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| b.0.cmp(&a.0)));
            hits.truncate(want);
            // total: exact union for small OR sets, capped above 1000.
            let sum_df: u64 = terms.iter().map(|t| t.df as u64).sum();
            let (total, capped) = if sum_df <= 5000 {
                let mut seen: HashSet<u32> = HashSet::new();
                for t in terms {
                    let mut it = PostingIter::new(self.posting_slice(t));
                    while let Some((doc, _)) = it.next() {
                        seen.insert(doc);
                        if seen.len() as u32 > COUNT_CAP {
                            break;
                        }
                    }
                    if seen.len() as u32 > COUNT_CAP {
                        break;
                    }
                }
                if seen.len() as u32 > COUNT_CAP {
                    (COUNT_CAP, true)
                } else {
                    (seen.len() as u32, false)
                }
            } else {
                (COUNT_CAP, true)
            };
            return (hits, total, capped);
        }
        // General (filtered) OR: score every filtered posting.
        let mut scores: HashMap<u32, f64> = HashMap::new();
        for t in terms {
            let mut it = PostingIter::new(self.posting_slice(t));
            while let Some((doc, tf)) = it.next() {
                if !self.matches(doc, rf) {
                    continue;
                }
                let sc = self.bm25(tf, self.doc_len[doc as usize], t.df);
                *scores.entry(doc).or_insert(0.0) += sc;
            }
        }
        let mut hits: Vec<(u32, f64)> = scores.into_iter().collect();
        hits.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| b.0.cmp(&a.0)));
        let total = hits.len() as u32;
        let capped = total > COUNT_CAP;
        if capped {
            hits.truncate(COUNT_CAP as usize);
        }
        hits.truncate(want);
        (hits, total.min(COUNT_CAP), capped)
    }

    fn search_prefix_groups(
        &self,
        groups: &[Vec<&Term>],
        rf: &ResolvedFilters,
        want: usize,
    ) -> (u32, bool, String, Vec<(u32, f64)>) {
        // For each prefix group, accumulate the best score per doc from that group;
        // then intersect docs present in all groups.  Prefix queries are rare, so
        // a bounded scan is acceptable.
        let mut per_group: Vec<HashMap<u32, f64>> = Vec::with_capacity(groups.len());
        for group in groups {
            let mut m: HashMap<u32, f64> = HashMap::new();
            for t in group {
                let mut it = PostingIter::new(self.posting_slice(t));
                while let Some((doc, tf)) = it.next() {
                    if !self.matches(doc, rf) {
                        continue;
                    }
                    let sc = self.bm25(tf, self.doc_len[doc as usize], t.df);
                    let e = m.entry(doc).or_insert(0.0);
                    if sc > *e {
                        *e = sc;
                    }
                }
            }
            if m.is_empty() {
                return (0, false, "prefix".to_string(), Vec::new());
            }
            per_group.push(m);
        }
        if per_group.is_empty() {
            return (0, false, "prefix".to_string(), Vec::new());
        }
        let mut cand: HashMap<u32, f64> = HashMap::new();
        for (doc, sc) in &per_group[0] {
            if per_group.iter().skip(1).all(|m| m.contains_key(doc)) {
                let mut total = *sc;
                for m in per_group.iter().skip(1) {
                    total += *m.get(doc).unwrap_or(&0.0);
                }
                cand.insert(*doc, total);
            }
        }
        let mut hits: Vec<(u32, f64)> = cand.into_iter().collect();
        hits.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| b.0.cmp(&a.0)));
        let total = hits.len() as u32;
        let capped = total > COUNT_CAP;
        hits.truncate(want.min(COUNT_CAP as usize));
        (total.min(COUNT_CAP), capped, "prefix".to_string(), hits)
    }

    pub fn hit(&self, doc: u32, score: f64) -> Hit {
        let d = doc as usize;
        Hit {
            chat_id: self.chats[self.chat_idx[d] as usize].id.clone(),
            chat_name: self.chats[self.chat_idx[d] as usize].name.clone(),
            shard: self.shard[d],
            local_id: self.local[d],
            time: self.time[d],
            base_type: self.base_type[d],
            appmsg_type: self.appmsg_type[d],
            sender_name: self.sender_names[self.sender_name_idx[d] as usize].clone(),
            sender_username: self.sender_users[self.sender_user_idx[d] as usize].clone(),
            is_sender: self.is_sender[d],
            content: self.content_of(doc).to_string(),
            score,
        }
    }
}

fn rf_is_empty(rf: &ResolvedFilters) -> bool {
    rf.after.is_none()
        && rf.before.is_none()
        && rf.base_type.is_none()
        && rf.type_rules.is_empty()
        && rf.chat_ids.is_none()
        && rf.sender_lower.is_none()
        && !rf.group_only
}

pub struct Hit {
    pub chat_id: String,
    pub chat_name: String,
    pub shard: u16,
    pub local_id: i64,
    pub time: i64,
    pub base_type: u32,
    pub appmsg_type: i32,
    pub sender_name: String,
    pub sender_username: String,
    pub is_sender: u8,
    pub content: String,
    pub score: f64,
}

#[derive(Copy, Clone)]
struct ScoreDoc {
    score: f64,
    doc: u32,
}
impl PartialEq for ScoreDoc {
    fn eq(&self, other: &Self) -> bool {
        self.score == other.score && self.doc == other.doc
    }
}
impl Eq for ScoreDoc {}
impl PartialOrd for ScoreDoc {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        Some(self.cmp(other))
    }
}
impl Ord for ScoreDoc {
    fn cmp(&self, other: &Self) -> std::cmp::Ordering {
        self.score
            .total_cmp(&other.score)
            .then_with(|| self.doc.cmp(&other.doc))
    }
}

fn push_top(heap: &mut BinaryHeap<Reverse<ScoreDoc>>, want: usize, doc: u32, score: f64) {
    let item = Reverse(ScoreDoc { score, doc });
    if heap.len() < want {
        heap.push(item);
    } else if let Some(Reverse(worst)) = heap.peek() {
        if score > worst.score || (score == worst.score && doc > worst.doc) {
            heap.pop();
            heap.push(item);
        }
    }
}

fn heap_sorted(heap: BinaryHeap<Reverse<ScoreDoc>>) -> Vec<(u32, f64)> {
    let mut v: Vec<ScoreDoc> = heap.into_iter().map(|Reverse(s)| s).collect();
    v.sort_by(|a, b| b.score.total_cmp(&a.score).then_with(|| b.doc.cmp(&a.doc)));
    v.into_iter().map(|s| (s.doc, s.score)).collect()
}

struct PostingIter<'a> {
    buf: &'a [u8],
    pos: usize,
    prev: u32,
}
impl<'a> PostingIter<'a> {
    fn new(buf: &'a [u8]) -> Self {
        PostingIter { buf, pos: 0, prev: 0 }
    }
    fn next(&mut self) -> Option<(u32, u32)> {
        if self.pos >= self.buf.len() {
            return None;
        }
        let (delta, n1) = read_varint(self.buf, self.pos)?;
        self.pos = n1;
        let (tf, n2) = read_varint(self.buf, self.pos)?;
        self.pos = n2;
        self.prev = self.prev.wrapping_add(delta as u32);
        Some((self.prev, tf as u32))
    }
}

fn read_varint(buf: &[u8], mut pos: usize) -> Option<(u64, usize)> {
    let mut out = 0u64;
    let mut shift = 0u32;
    while pos < buf.len() {
        let b = buf[pos];
        pos += 1;
        out |= ((b & 0x7f) as u64) << shift;
        if b & 0x80 == 0 {
            return Some((out, pos));
        }
        shift += 7;
        if shift >= 64 {
            return None;
        }
    }
    None
}

fn write_varint(out: &mut Vec<u8>, mut v: u64) {
    loop {
        let mut b = (v & 0x7f) as u8;
        v >>= 7;
        if v != 0 {
            b |= 0x80;
        }
        out.push(b);
        if v == 0 {
            break;
        }
    }
}

// ---------------------------------------------------------------- binary I/O
struct Cursor<'a> {
    data: &'a [u8],
    pos: usize,
}
impl<'a> Cursor<'a> {
    fn new(data: &'a [u8], pos: usize) -> Self {
        Cursor { data, pos }
    }
    fn take(&mut self, n: usize) -> Result<&'a [u8], String> {
        if self.pos + n > self.data.len() {
            return Err("index file truncated".to_string());
        }
        let s = &self.data[self.pos..self.pos + n];
        self.pos += n;
        Ok(s)
    }
    fn u32(&mut self) -> Result<u32, String> {
        let b = self.take(4)?;
        Ok(u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
    }
    fn i32(&mut self) -> Result<i32, String> {
        let b = self.take(4)?;
        Ok(i32::from_le_bytes([b[0], b[1], b[2], b[3]]))
    }
    fn u16(&mut self) -> Result<u16, String> {
        let b = self.take(2)?;
        Ok(u16::from_le_bytes([b[0], b[1]]))
    }
    fn u64(&mut self) -> Result<u64, String> {
        let b = self.take(8)?;
        Ok(u64::from_le_bytes([b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7]]))
    }
    fn i64(&mut self) -> Result<i64, String> {
        let b = self.take(8)?;
        Ok(i64::from_le_bytes([b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7]]))
    }
    fn f64(&mut self) -> Result<f64, String> {
        let b = self.take(8)?;
        Ok(f64::from_le_bytes([b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7]]))
    }
    fn string(&mut self) -> Result<String, String> {
        let n = self.u32()? as usize;
        if n > (1 << 28) {
            return Err("invalid string length in index".to_string());
        }
        let b = self.take(n)?;
        Ok(String::from_utf8_lossy(b).into_owned())
    }
}

fn put_u32(out: &mut Vec<u8>, v: u32) { out.extend_from_slice(&v.to_le_bytes()); }
fn put_i32(out: &mut Vec<u8>, v: i32) { out.extend_from_slice(&v.to_le_bytes()); }
fn put_u16(out: &mut Vec<u8>, v: u16) { out.extend_from_slice(&v.to_le_bytes()); }
fn put_u64(out: &mut Vec<u8>, v: u64) { out.extend_from_slice(&v.to_le_bytes()); }
fn put_i64(out: &mut Vec<u8>, v: i64) { out.extend_from_slice(&v.to_le_bytes()); }
fn put_str(out: &mut Vec<u8>, s: &str) {
    let b = s.as_bytes();
    put_u32(out, b.len() as u32);
    out.extend_from_slice(b);
}

pub fn index_path(dir: &Path) -> PathBuf { dir.join("index.bin") }

impl Index {
    pub fn load(path: &Path) -> Result<Index, String> {
        let mut data = Vec::new();
        File::open(path)
            .map_err(|e| format!("open index {}: {}", path.display(), e))?
            .read_to_end(&mut data)
            .map_err(|e| format!("read index: {}", e))?;
        if data.len() < HEADER_LEN || &data[0..8] != MAGIC {
            return Err("index file has wrong magic/version".to_string());
        }
        let mut h = Cursor::new(&data, 8);
        let build_epoch = h.i64()?;
        let n_docs = h.u64()? as usize;
        let n_chats = h.u64()? as usize;
        let n_sender_names = h.u64()? as usize;
        let n_sender_users = h.u64()? as usize;
        let n_terms = h.u64()? as usize;
        let avgdl = h.f64()?;
        let chats_off = h.u64()? as usize;
        let sender_names_off = h.u64()? as usize;
        let sender_users_off = h.u64()? as usize;
        let docs_off = h.u64()? as usize;
        let content_start = h.u64()? as usize;
        let content_size = h.u64()? as usize;
        let terms_off = h.u64()? as usize;
        let postings_off = h.u64()? as usize;
        let postings_len = h.u64()? as usize;
        let top_off = h.u64()? as usize;
        let top_len = h.u64()? as usize;
        // Header slot 152..160: monotonic ingest watermark covered by this index.
        let build_seq = h.i64().unwrap_or(0);

        let mut c = Cursor::new(&data, chats_off);
        let cnt = c.u32()? as usize;
        if cnt != n_chats { return Err("chat count mismatch".to_string()); }
        let mut chats = Vec::with_capacity(cnt);
        for _ in 0..cnt {
            chats.push(Chat { id: c.string()?, name: c.string()?, kind: c.string()? });
        }
        let mut chat_by_id = HashMap::with_capacity(chats.len());
        for (i, ch) in chats.iter().enumerate() {
            chat_by_id.insert(ch.id.clone(), i as u32);
        }
        let mut c = Cursor::new(&data, sender_names_off);
        let cnt = c.u32()? as usize;
        if cnt != n_sender_names { return Err("sender name count mismatch".to_string()); }
        let mut sender_names = Vec::with_capacity(cnt);
        for _ in 0..cnt { sender_names.push(c.string()?); }
        let mut c = Cursor::new(&data, sender_users_off);
        let cnt = c.u32()? as usize;
        if cnt != n_sender_users { return Err("sender user count mismatch".to_string()); }
        let mut sender_users = Vec::with_capacity(cnt);
        for _ in 0..cnt { sender_users.push(c.string()?); }

        let mut c = Cursor::new(&data, docs_off);
        let check = c.u32()? as usize;
        if check != n_docs { return Err("doc count mismatch".to_string()); }
        let mut time = Vec::with_capacity(n_docs);
        for _ in 0..n_docs { time.push(c.i64()?); }
        let mut chat_idx = Vec::with_capacity(n_docs);
        for _ in 0..n_docs { chat_idx.push(c.u32()?); }
        let mut shard = Vec::with_capacity(n_docs);
        for _ in 0..n_docs { shard.push(c.u16()?); }
        let mut local = Vec::with_capacity(n_docs);
        for _ in 0..n_docs { local.push(c.i64()?); }
        let mut base_type = Vec::with_capacity(n_docs);
        for _ in 0..n_docs { base_type.push(c.u32()?); }
        let mut appmsg_type = Vec::with_capacity(n_docs);
        for _ in 0..n_docs { appmsg_type.push(c.i32()?); }
        let mut sender_name_idx = Vec::with_capacity(n_docs);
        for _ in 0..n_docs { sender_name_idx.push(c.u32()?); }
        let mut sender_user_idx = Vec::with_capacity(n_docs);
        for _ in 0..n_docs { sender_user_idx.push(c.u32()?); }
        let is_sender = c.take(n_docs)?.to_vec();
        let mut doc_len = Vec::with_capacity(n_docs);
        for _ in 0..n_docs { doc_len.push(c.u16()?); }
        let mut content_off = Vec::with_capacity(n_docs);
        for _ in 0..n_docs { content_off.push(c.u64()?); }
        let mut content_len = Vec::with_capacity(n_docs);
        for _ in 0..n_docs { content_len.push(c.u32()?); }

        let content = data
            .get(content_start..content_start + content_size)
            .ok_or("content section out of range".to_string())?
            .to_vec();

        let mut c = Cursor::new(&data, terms_off);
        let cnt = c.u32()? as usize;
        if cnt != n_terms { return Err("term count mismatch".to_string()); }
        let mut terms = HashMap::with_capacity(cnt * 2);
        for _ in 0..cnt {
            let token = c.string()?;
            let df = c.u32()?;
            let post_off = c.u64()?;
            let post_len = c.u32()?;
            let top_off = c.u64()?;
            let top_cnt = c.u32()?;
            terms.insert(token, Term { df, post_off, post_len, top_off, top_cnt });
        }
        let mut sorted_terms: Vec<String> = terms.keys().cloned().collect();
        sorted_terms.sort_unstable();
        let postings = data
            .get(postings_off..postings_off + postings_len)
            .ok_or("postings section out of range".to_string())?
            .to_vec();
        let top = data
            .get(top_off..top_off + top_len)
            .ok_or("top section out of range".to_string())?
            .to_vec();
        let sender_names_lower = sender_names.iter().map(|s| s.to_lowercase()).collect();
        let sender_users_lower = sender_users.iter().map(|s| s.to_lowercase()).collect();
        Ok(Index {
            build_epoch,
            build_seq,
            chats,
            chat_by_id,
            sender_names,
            sender_users,
            sender_names_lower,
            sender_users_lower,
            n_docs,
            avgdl,
            time,
            chat_idx,
            shard,
            local,
            base_type,
            appmsg_type,
            sender_name_idx,
            sender_user_idx,
            is_sender,
            doc_len,
            content_off,
            content_len,
            content,
            terms,
            sorted_terms,
            postings,
            top,
        })
    }
}

// ------------------------------------------------------------------- builder
struct TermBuild {
    token: String,
    docs: Vec<(u32, u32)>,
    top: Vec<(u32, f32)>,
}

pub struct BuildSummary {
    pub n_docs: usize,
    pub n_terms: usize,
    pub n_postings: usize,
    pub file_bytes: u64,
    pub seconds: f64,
    pub build_epoch: i64,
    pub build_seq: i64,
}

struct CountingWriter {
    inner: BufWriter<File>,
    pos: u64,
}
impl CountingWriter {
    fn new(file: File, pos: u64) -> Self {
        CountingWriter { inner: BufWriter::with_capacity(1 << 20, file), pos }
    }
    fn write_all(&mut self, buf: &[u8]) -> Result<(), String> {
        self.inner.write_all(buf).map_err(|e| format!("write index: {}", e))?;
        self.pos += buf.len() as u64;
        Ok(())
    }
    fn flush(&mut self) -> Result<(), String> {
        self.inner.flush().map_err(|e| format!("flush index: {}", e))
    }
}

pub fn messages_have_ingest_seq(db: &Db) -> bool {
    if let Ok(mut st) = db.prep(
        "SELECT count(*) FROM pragma_table_info('messages') WHERE name='ingest_seq'",
    ) {
        if st.step().is_ok() {
            return st.i64(0) > 0;
        }
    }
    false
}

pub fn build_index(db_path: &Path, dir: &Path) -> Result<BuildSummary, String> {
    let t0 = Instant::now();
    fs::create_dir_all(dir).map_err(|e| format!("create index dir: {}", e))?;
    let db = Db::open_ro(&db_path.to_string_lossy())?;
    // 1. chats
    let mut chats: Vec<Chat> = Vec::new();
    let mut chat_ids: HashMap<String, u32> = HashMap::new();
    {
        let mut st = db.prep("SELECT chat_id, display_name, kind FROM chats")?;
        while st.step()? {
            let id = st.text(0);
            let name = st.text(1);
            let kind = st.text(2);
            let idx = chats.len() as u32;
            chat_ids.insert(id.clone(), idx);
            chats.push(Chat { id, name: if name.is_empty() { String::new() } else { name }, kind });
        }
    }
    // 2. messages (sorted by create_time ascending so doc ids are chronological)
    let mut time: Vec<i64> = Vec::new();
    let mut chat_idx: Vec<u32> = Vec::new();
    let mut shard: Vec<u16> = Vec::new();
    let mut local: Vec<i64> = Vec::new();
    let mut base_type: Vec<u32> = Vec::new();
    let mut appmsg_type: Vec<i32> = Vec::new();
    let mut sender_name_idx: Vec<u32> = Vec::new();
    let mut sender_user_idx: Vec<u32> = Vec::new();
    let mut is_sender: Vec<u8> = Vec::new();
    let mut content_off: Vec<u64> = Vec::new();
    let mut content_len: Vec<u32> = Vec::new();
    let mut content: Vec<u8> = Vec::new();
    let mut sender_names: Vec<String> = Vec::new();
    let mut sender_users: Vec<String> = Vec::new();
    let mut sender_name_map: HashMap<String, u32> = HashMap::new();
    let mut sender_user_map: HashMap<String, u32> = HashMap::new();
    let mut key_map: HashMap<DocKey, u32> = HashMap::new();
    let mut build_seq: i64 = 0;
    {
        let has_seq = messages_have_ingest_seq(&db);
        let sql = if has_seq {
            "SELECT chat_id, db_shard, local_id, create_time, base_type, appmsg_type, \
                    sender_name, sender_username, is_sender, content, coalesce(ingest_seq,0) \
             FROM messages ORDER BY create_time ASC, local_id ASC"
        } else {
            "SELECT chat_id, db_shard, local_id, create_time, base_type, appmsg_type, \
                    sender_name, sender_username, is_sender, content, 0 \
             FROM messages ORDER BY create_time ASC, local_id ASC"
        };
        let mut st = db.prep(sql)?;
        while st.step()? {
            let seq = st.i64(10);
            if seq > build_seq { build_seq = seq; }
            let cid = st.text(0);
            let ci = *chat_ids.get(&cid).unwrap_or(&u32::MAX);
            if ci == u32::MAX {
                // message from an unknown chat (rare ghost); skip
                continue;
            }
            let sh = st.i32(1).max(0) as u16;
            let lid = st.i64(2);
            let ts = st.i64(3);
            let bt = st.i32(4).max(0) as u32;
            let at = st.opt_i32(5).unwrap_or(-1);
            let sn = st.text(6);
            let su = st.text(7);
            let ism = if st.i32(8) != 0 { 1u8 } else { 0u8 };
            let cnt = st.text(9);
            let sni = match sender_name_map.get(&sn) {
                Some(v) => *v,
                None => {
                    let id = sender_names.len() as u32;
                    sender_names.push(sn.clone());
                    sender_name_map.insert(sn, id);
                    id
                }
            };
            let sui = match sender_user_map.get(&su) {
                Some(v) => *v,
                None => {
                    let id = sender_users.len() as u32;
                    sender_users.push(su.clone());
                    sender_user_map.insert(su, id);
                    id
                }
            };
            let doc_id = time.len() as u32;
            time.push(ts);
            chat_idx.push(ci);
            shard.push(sh);
            local.push(lid);
            base_type.push(bt);
            appmsg_type.push(at);
            sender_name_idx.push(sni);
            sender_user_idx.push(sui);
            is_sender.push(ism);
            content_off.push(content.len() as u64);
            let cb = cnt.as_bytes();
            content_len.push(cb.len() as u32);
            content.extend_from_slice(cb);
            key_map.insert(DocKey { chat: ci, shard: sh, local: lid }, doc_id);
        }
    }
    let n_docs = time.len();
    let mut doc_len = vec![0u16; n_docs];
    // 3. postings from messages_fts.content_tok (already jieba-tokenised at sync time)
    let mut term_map: HashMap<String, u32> = HashMap::new();
    let mut term_builds: Vec<TermBuild> = Vec::new();
    let mut n_postings: usize = 0;
    {
        let mut st = db.prep("SELECT content_tok, chat_id, db_shard, local_id FROM messages_fts")?;
        while st.step()? {
            let toks = st.text(0);
            let cid = st.text(1);
            let ci = match chat_ids.get(&cid) {
                Some(v) => *v,
                None => continue,
            };
            let sh = st.i32(2).max(0) as u16;
            let lid = st.i64(3);
            let doc = match key_map.get(&DocKey { chat: ci, shard: sh, local: lid }) {
                Some(v) => *v,
                None => continue,
            };
            let mut local_counts: HashMap<u32, u32> = HashMap::new();
            let mut dlen: u32 = 0;
            for raw in toks.split_whitespace() {
                let lowered;
                let tok: &str = if raw.bytes().any(|b| b.is_ascii_uppercase()) {
                    lowered = raw.to_ascii_lowercase();
                    &lowered
                } else {
                    raw
                };
                if tok.is_empty() || tok.len() > 200 || !tok.chars().any(|c| c.is_alphanumeric()) {
                    continue;
                }
                let tid = match term_map.get(tok) {
                    Some(id) => *id,
                    None => {
                        let id = term_builds.len() as u32;
                        let token = tok.to_string();
                        term_map.insert(token.clone(), id);
                        term_builds.push(TermBuild { token, docs: Vec::new(), top: Vec::new() });
                        id
                    }
                };
                *local_counts.entry(tid).or_insert(0) += 1;
                dlen += 1;
            }
            doc_len[doc as usize] = dlen.min(65535) as u16;
            for (tid, tf) in local_counts {
                term_builds[tid as usize].docs.push((doc, tf));
                n_postings += 1;
            }
        }
    }
    // 4. avgdl + per-term idf/top lists
    // FTS rows arrive in rowid order, which is not chronological doc_id order;
    // every posting list must be sorted by doc_id before delta-varint encoding.
    for tb in term_builds.iter_mut() {
        tb.docs.sort_unstable_by_key(|&(doc, _)| doc);
    }
    let total_tokens: u64 = doc_len.iter().map(|&x| x as u64).sum();
    let avgdl = if n_docs > 0 { total_tokens as f64 / n_docs as f64 } else { 1.0 };
    let idf_of = |df: u32| -> f64 {
        let n = n_docs.max(1) as f64;
        let df = df as f64;
        ((n - df + 0.5) / (df + 0.5) + 1.0).ln()
    };
    for tb in term_builds.iter_mut() {
        let df = tb.docs.len() as u32;
        if tb.docs.len() >= TOP_THRESHOLD {
            let keep = tb.docs.len().min(TOP_KEEP);
            let idf = idf_of(df);
            let k1 = 1.2f64;
            let bb = 0.75f64;
            let denom_base = 1.0 - bb + bb * (1.0 / if avgdl > 0.0 { avgdl } else { 1.0 });
            let mut heap: BinaryHeap<Reverse<ScoreDoc>> = BinaryHeap::with_capacity(keep + 1);
            for &(doc, tf) in &tb.docs {
                let dl = doc_len[doc as usize] as f64;
                let denom = tf as f64 + k1 * denom_base * dl;
                let sc = if denom > 0.0 { idf * (tf as f64 * (k1 + 1.0)) / denom } else { 0.0 };
                push_top(&mut heap, keep, doc, sc);
            }
            tb.top = heap_sorted(heap)
                .into_iter()
                .map(|(d, s)| (d, s as f32))
                .collect();
        }
    }
    // 5. write binary index atomically
    let tmp = dir.join(format!("index.bin.tmp.{}", std::process::id()));
    let file = File::create(&tmp).map_err(|e| format!("create {}: {}", tmp.display(), e))?;
    let mut w = CountingWriter::new(file, 0);
    let placeholder = vec![0u8; HEADER_LEN];
    w.write_all(&placeholder)?;

    // chats
    let chats_off = w.pos;
    let mut buf: Vec<u8> = Vec::new();
    put_u32(&mut buf, chats.len() as u32);
    for ch in &chats {
        put_str(&mut buf, &ch.id);
        put_str(&mut buf, &ch.name);
        put_str(&mut buf, &ch.kind);
    }
    w.write_all(&buf)?;
    // sender names / users
    let sender_names_off = w.pos;
    buf.clear();
    put_u32(&mut buf, sender_names.len() as u32);
    for s in &sender_names { put_str(&mut buf, s); }
    w.write_all(&buf)?;
    let sender_users_off = w.pos;
    buf.clear();
    put_u32(&mut buf, sender_users.len() as u32);
    for s in &sender_users { put_str(&mut buf, s); }
    w.write_all(&buf)?;
    // docs
    let docs_off = w.pos;
    buf.clear();
    put_u32(&mut buf, n_docs as u32);
    for v in &time { put_i64(&mut buf, *v); }
    w.write_all(&buf)?; buf.clear();
    for v in &chat_idx { put_u32(&mut buf, *v); }
    w.write_all(&buf)?; buf.clear();
    for v in &shard { put_u16(&mut buf, *v); }
    w.write_all(&buf)?; buf.clear();
    for v in &local { put_i64(&mut buf, *v); }
    w.write_all(&buf)?; buf.clear();
    for v in &base_type { put_u32(&mut buf, *v); }
    w.write_all(&buf)?; buf.clear();
    for v in &appmsg_type { put_i32(&mut buf, *v); }
    w.write_all(&buf)?; buf.clear();
    for v in &sender_name_idx { put_u32(&mut buf, *v); }
    w.write_all(&buf)?; buf.clear();
    for v in &sender_user_idx { put_u32(&mut buf, *v); }
    w.write_all(&buf)?;
    w.write_all(&is_sender)?; buf.clear();
    for v in &doc_len { put_u16(&mut buf, *v); }
    w.write_all(&buf)?; buf.clear();
    for v in &content_off { put_u64(&mut buf, *v); }
    w.write_all(&buf)?; buf.clear();
    for v in &content_len { put_u32(&mut buf, *v); }
    w.write_all(&buf)?; buf.clear();
    // content
    let content_off_pos = w.pos;
    let content_len_bytes = content.len() as u64;
    w.write_all(&content)?;
    // postings
    let postings_off = w.pos;
    let mut term_meta: Vec<(u64, u32, u64, u32)> = Vec::with_capacity(term_builds.len());
    let mut pb: Vec<u8> = Vec::new();
    for tb in &term_builds {
        pb.clear();
        let mut prev = 0u32;
        for &(doc, tf) in &tb.docs {
            write_varint(&mut pb, (doc - prev) as u64);
            write_varint(&mut pb, tf as u64);
            prev = doc;
        }
        let off = w.pos - postings_off;
        w.write_all(&pb)?;
        term_meta.push((off, pb.len() as u32, 0, 0));
    }
    let postings_len = w.pos - postings_off;
    // top lists
    let top_off = w.pos;
    let mut tb_buf: Vec<u8> = Vec::new();
    for (i, tb) in term_builds.iter().enumerate() {
        tb_buf.clear();
        for &(doc, sc) in &tb.top {
            put_u32(&mut tb_buf, doc);
            tb_buf.extend_from_slice(&sc.to_le_bytes());
        }
        let off = w.pos - top_off;
        w.write_all(&tb_buf)?;
        term_meta[i].2 = off;
        term_meta[i].3 = tb.top.len() as u32;
    }
    let top_len = w.pos - top_off;
    // terms dictionary
    let terms_off = w.pos;
    buf.clear();
    put_u32(&mut buf, term_builds.len() as u32);
    for (i, tb) in term_builds.iter().enumerate() {
        put_str(&mut buf, &tb.token);
        put_u32(&mut buf, tb.docs.len() as u32);
        put_u64(&mut buf, term_meta[i].0);
        put_u32(&mut buf, term_meta[i].1);
        put_u64(&mut buf, term_meta[i].2);
        put_u32(&mut buf, term_meta[i].3);
    }
    w.write_all(&buf)?;
    w.flush()?;
    // patch header
    let build_epoch = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let mut h = Vec::with_capacity(HEADER_LEN);
    h.extend_from_slice(MAGIC);
    put_i64(&mut h, build_epoch);
    put_u64(&mut h, n_docs as u64);
    put_u64(&mut h, chats.len() as u64);
    put_u64(&mut h, sender_names.len() as u64);
    put_u64(&mut h, sender_users.len() as u64);
    put_u64(&mut h, term_builds.len() as u64);
    h.extend_from_slice(&avgdl.to_le_bytes());
    put_u64(&mut h, chats_off);
    put_u64(&mut h, sender_names_off);
    put_u64(&mut h, sender_users_off);
    put_u64(&mut h, docs_off);
    put_u64(&mut h, content_off_pos);
    put_u64(&mut h, content_len_bytes);
    put_u64(&mut h, terms_off);
    put_u64(&mut h, postings_off);
    put_u64(&mut h, postings_len);
    put_u64(&mut h, top_off);
    put_u64(&mut h, top_len);
    put_i64(&mut h, build_seq);
    h.resize(HEADER_LEN, 0);
    drop(w);
    let mut f = std::fs::OpenOptions::new()
        .write(true)
        .open(&tmp)
        .map_err(|e| format!("open tmp for header: {}", e))?;
    f.seek(SeekFrom::Start(0)).map_err(|e| e.to_string())?;
    f.write_all(&h).map_err(|e| e.to_string())?;
    f.sync_all().map_err(|e| e.to_string())?;
    drop(f);
    let final_path = index_path(dir);
    std::fs::rename(&tmp, &final_path).map_err(|e| format!("rename index: {}", e))?;
    let file_bytes = fs::metadata(&final_path).map(|m| m.len()).unwrap_or(0);
    let secs = t0.elapsed().as_secs_f64();
    let _ = db;
    Ok(BuildSummary {
        n_docs,
        n_terms: term_builds.len(),
        n_postings,
        file_bytes,
        seconds: secs,
        build_epoch,
        build_seq,
    })
}
