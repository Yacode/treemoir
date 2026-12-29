mod index;
mod server;
mod sqlite;

use std::path::{Path, PathBuf};
use std::sync::{Arc, RwLock};
use std::time::{Duration, Instant};

fn usage() -> ! {
    eprintln!("usage: wxidx-search build --db <assets.db> --dir <fastsearch-dir>");
    eprintln!("       wxidx-search serve --db <assets.db> --dir <fastsearch-dir> --socket <path> [--no-build]");
    eprintln!("       wxidx-search info  --dir <fastsearch-dir>");
    std::process::exit(2);
}

fn find_arg(args: &[String], name: &str) -> Option<String> {
    let mut i = 0;
    while i < args.len() {
        if args[i] == name {
            if i + 1 < args.len() {
                return Some(args[i + 1].clone());
            }
            return None;
        }
        if let Some(rest) = args[i].strip_prefix(&format!("{}=", name)) {
            return Some(rest.to_string());
        }
        i += 1;
    }
    None
}

fn has_flag(args: &[String], name: &str) -> bool {
    args.iter().any(|a| a == name)
}

fn build_cmd(db: &Path, dir: &Path) -> Result<(), String> {
    println!("[searchd] building index from {}", db.display());
    let sum = index::build_index(db, dir)?;
    println!(
        "[searchd] built index: docs={} terms={} postings={} bytes={} epoch={} seq={} in {:.1}s",
        sum.n_docs, sum.n_terms, sum.n_postings, sum.file_bytes, sum.build_epoch, sum.build_seq, sum.seconds
    );
    Ok(())
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.len() < 2 {
        usage();
    }
    let cmd = args[1].as_str();
    let db = find_arg(&args, "--db").map(PathBuf::from);
    let dir = find_arg(&args, "--dir").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    match cmd {
        "build" => {
            let db = db.unwrap_or_else(|| usage());
            if let Err(e) = build_cmd(&db, &dir) {
                eprintln!("[searchd] build failed: {}", e);
                std::process::exit(1);
            }
        }
        "info" => {
            match index::Index::load(&index::index_path(&dir)) {
                Ok(idx) => {
                    println!(
                        "{{\"docs\":{},\"chats\":{},\"terms\":{},\"postings_bytes\":{},\"content_bytes\":{},\"build_epoch\":{},\"build_seq\":{}}}",
                        idx.n_docs,
                        idx.chats.len(),
                        idx.terms.len(),
                        idx.postings.len(),
                        idx.content.len(),
                        idx.build_epoch,
                        idx.build_seq
                    );
                }
                Err(e) => {
                    eprintln!("[searchd] info failed: {}", e);
                    std::process::exit(1);
                }
            }
        }
        "serve" => {
            let db = db.unwrap_or_else(|| usage());
            let socket = find_arg(&args, "--socket")
                .map(PathBuf::from)
                .unwrap_or_else(|| dir.join("search.sock"));
            let no_build = has_flag(&args, "--no-build");
            let ipath = index::index_path(&dir);
            let mut idx = index::Index::load(&ipath);
            if idx.is_err() {
                if no_build {
                    eprintln!("[searchd] index missing/invalid: {}", idx.err().unwrap());
                    std::process::exit(1);
                }
                if let Err(e) = build_cmd(&db, &dir) {
                    eprintln!("[searchd] initial build failed: {}", e);
                    std::process::exit(1);
                }
                match index::Index::load(&ipath) {
                    Ok(i) => idx = Ok(i),
                    Err(e) => {
                        eprintln!("[searchd] reload after build failed: {}", e);
                        std::process::exit(1);
                    }
                }
            }
            let index = Arc::new(RwLock::new(Arc::new(idx.unwrap())));
            let t0 = Instant::now();
            {
                let guard = index.read().unwrap();
                println!(
                    "[searchd] loaded index docs={} terms={} seq={} in {:.2}s",
                    guard.n_docs,
                    guard.terms.len(),
                    guard.build_seq,
                    t0.elapsed().as_secs_f64()
                );
            }
            if let Err(e) = server::serve(&socket, &db, &dir, index) {
                eprintln!("[searchd] server exited: {}", e);
                std::process::exit(1);
            }
        }
        _ => usage(),
    }
    let _ = Duration::from_secs(0);
}
