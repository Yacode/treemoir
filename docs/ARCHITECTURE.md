# Architecture

Treemoir is a **native macOS app (SwiftUI + AppKit)** plus a local Python engine. Everything except the optional AI summary call and Bark push stays on the machine.

## Components

### 1. Native app (`native/`)

- Swift Package `native/Package.swift` (macOS 14.7+, Swift 5.9), product `Treemoir`.
- `native/Sources/Treemoir/`: `TreemoirApp.swift` (app lifecycle/menu bar/window), `AppState.swift`, `APIClient.swift` (talks to the local API over `127.0.0.1` with a Bearer token), `SupervisorController.swift` (starts/attaches/stops the bundled headless supervisor), `SearchView.swift`, `AttachmentModels.swift` / `AttachmentViews.swift` / `GalleryView.swift`, `MarkdownDocumentView.swift`, `PeopleModels.swift` / `PeopleView.swift`, `PushModels.swift` / `PushView.swift` / `PushSheets.swift`, `StatusModels.swift` / `StatusView.swift`, `SettingsView.swift`, `WelcomeWizardView.swift`, `DesignSystem.swift`, `BrandAssets.swift`, `Models.swift`, `DateFormatting.swift`, `Performance.swift`. Debug-only batch screenshot helpers live in `DebugBatch.swift` and stay inert unless launched with `TREEMOIR_BATCH_SHOTS`.
- `native/Info.plist`: bundle id `com.treemoir.app`, version `3.3.4`, minimum macOS 14.7.
- `native/Resources/`: project brand assets (app icon, menu-bar icon, logos, empty-state illustrations, favicon). The build copies them into the app bundle and never needs private design source files.
- No WKWebView and no HTML UI; the legacy 2.x Web UI and relationship-network / circle views were removed.

### 2. Local Python engine (`engine/src/wca/`, `engine/appsupport/`)

- `webui.py` — headless local HTTP API server bound to `127.0.0.1` only. The native app authenticates `/api/*` requests with `Authorization: Bearer <token>` or `X-WCA-Token: <token>` (token from `runtime.json`, mode `0600`). No static web pages are shipped or routed (`STATIC_ROUTES = {}`). The legacy 2.1.1 cookie handshake is only enabled in the native client through an explicit debug switch (`TREEMOIR_LEGACY_API_COMPAT=1`) when attaching to an already-running external legacy service.
- `webui.py` / `search.py` / `search_service.py` / `search_client.py` / `fastsearch.py` — hybrid search: SQLite FTS5 + local `bge-small-zh-v1.5` vectors via FAISS/HNSW, a shared Unix-socket search service, and an optional Rust `wxidx-search` fast keyword path.
- `sync.py` / `watch.py` — read-only incremental ingestion from the app's decrypted mirror into `assets.db` (SQLite + FTS5).
- `egress.py` (`redact_outbound`, `should_redact_target`): global outbound redaction for remote LLM prompts and Bark payloads; loopback/RFC1918/internal domains skipped; `people.py` / `metrics_precision.py` / `people_privacy.py` / `people_ai.py` / `dimensions.py` / `llm_json.py` — editable local people profiles and calibrated relationship metrics (3.3.2 privacy: model/host/remote-local classification, key-excerpt sampler opening+dense 3-day nodes+recent high-density never full text, remote 6,000/local 9,000 char caps, local preview prompt identical to sent prompt, P0 max_tokens 4096/truncation classification/finish_reason retry; no prompt/raw response logs) (3.3.4 perf hotfix: person detail uses single-person `_window_profile_for_pid`/`_effective_polar_one` with no full `_closeness_all`; stable cache fingerprint + per-window single-flight; non-blocking prewarm; love scan capped 20k latest messages + fingerprint cache; basic stats sample 12k) (noise filtering for system/pat/red-packet/transfer/marketing/emoji-only/single-character messages, capped long/link message weights, negative false-positive guards, deterministic small-sample shrinkage with confidence/sample metadata, 3.3.3 window-local 8 metrics (contact active-days ratio, effective interaction density 次/周, reciprocity within window, continuity+longest gap, window inactive days, window emotion/negative), non-overlapping segmented trend (day/week/month/quarter/year, has_data gaps), previous-equal-length-window deltas with all-range no delta, window-scoped friendship/love dimensions with petname-density sensitivity and distinct green/rose legend colors, shared one-decimal formatting and neutral summaries; group chat is auxiliary only; startup prewarms person activity and uses the covering messages_activity_idx index for recent_me/recent_other sorts). Default detail includes restored temperature/relationship-change cards, 4 friendship sides + opt-in 3 love sides (per-person `include_love=1`, hidden and not computed by default), narrative **人物故事** from prompt v4 (key-excerpt sampler: opening + 3-day high-density nodes + recent high-density/last messages; never full chat text; `story_chapters` period/title/text + merged `story` optional/merged by backend + `story_scope`; newline/markdown normalization; editable with per-chapter evidence refs ≤8, confirmed/edited state, controlled-vocabulary suggested tags in `person_ai` / `person_ai_state`), categorized shared-group summary, and collapsed technical formulas. Robust JSON extraction/retry. No real seed profiles are bundled (`people_seed.json` is empty). Relationship-network/cluster endpoints and modules have been removed; only the people library is served.
- `push/*` — scheduled digest tasks, OpenAI-compatible LLM summaries (primary + fallback routes), Bark notifications, run history.
- `files.py` / `wxmedia.py` / `engine/ocr/vision_ocr.swift` — read-only media decode, thumbnails, document text extraction and OCR (macOS Vision helper; optional Tesseract fallback).
- `engine/appsupport/supervisor.py` — child-process supervisor for the API server, watcher, search/push/media workers; writes `runtime.json` (0600) for the native app. Launched by `SupervisorController` on demand with `WECHAT_INDEX_PARENT_PID`; exits cleanly on SIGTERM or when the parent app is gone.
- `engine/appsupport/mcp_server.py` — read-only MCP stdio server (newline-delimited JSON-RPC 2.0) exposing search/chats/message/attachments/status tools; never writes, syncs or opens network sockets.
- `engine/fastsearch/` — Rust `wxidx-search` helper (no third-party crates).
- `engine/refresh/` — Node.js helper that snapshots WeChat 4.x SQLCipher databases and decrypts them with the master key from macOS Keychain into the app's own private plain mirror. **Read-only with respect to WeChat; it contains no key extraction or bypass code** — the key is imported by the user via the protected CLI. `wechat_version.py` gates refresh on verified WeChat versions.

### 3. Storage layout

All app data lives outside the app bundle. New installs use `~/Library/Application Support/Treemoir/`; an existing legacy `~/Library/Application Support/WeChatIndex/` directory is read-compatible until the user migrates (nothing is deleted or rewritten automatically):

```
config.toml, paths.json, runtime.json (0600), onboarding.json
data/assets.db + vectors/ + thumbs/ + decoded/ + models/ + fastsearch/
plain/<account>/db_storage/        decrypted read-only mirror of WeChat DBs
people/people.sqlite               editable people profiles (local only)
push/push.sqlite                   push tasks, routes, history
logs/                              supervisor/web/watch/embed/push logs
```

Secrets:
- WeChat master key: macOS Keychain service `com.treemoir.keys`, account `wechat-account:<account>`.
- LLM API keys and Bark device keys: macOS Keychain service `com.treemoir.push`, accounts `llm:<id>` / `bark:<id>`.
- Legacy service names are **never hard-coded in source**; upgrades can provide them at runtime via `TREEMOIR_LEGACY_KEYCHAIN_SERVICE[S]` / `TREEMOIR_LEGACY_PUSH_KEYCHAIN_SERVICE[S]` or `paths.json` `keychainService`. A legacy hit is copied into the new service and the old item is kept.

### 4. MCP server

`wechat-index-mcp` runs as a stdio MCP server, resolves its bundle (or repo layout), loads the Python engine, opens `assets.db` read-only and talks to the shared search service over a local Unix socket.

Tools: `wechat_search`, `wechat_chats`, `wechat_message`, `wechat_attachments`, `wechat_index_status`.

## Data flow summary

```
WeChat local data (read-only)
   └─(user-imported key in Keychain)→ refresh helper → app private plain mirror
        └─ sync/watch → assets.db (+ FTS5) → search service / MCP
                                          └─ native app via 127.0.0.1 API
User-configured AI endpoint ←(only AI summary / person impression)→ push/people
User-configured Bark server ←(only notification delivery)→ push worker
```
