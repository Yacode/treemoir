# Treemoir (English)

[中文 README](README.md) · [Download latest release](https://github.com/Yacode/treemoir/releases/latest)

> **Every chat leaves a ring.**

**Treemoir** is a native macOS app (SwiftUI + AppKit) with a local-first, read-only engine for your WeChat chat memory. It builds a private, searchable index of the chats, files, images and documents already stored on this Mac, so you can find a conversation by meaning, by exact words, by person, by group or by time.

Treemoir is an independent open-source project. It is **not affiliated with, endorsed by, or sponsored by Tencent or WeChat**. It only reads your own local data (with your permission and your own database key); it never modifies WeChat's data and never sends messages on your behalf.

- **Version:** 3.3.4 (build 9) · V6 native app
- **Platform:** macOS 14.7+ on Apple Silicon
- **License:** MIT · **Bundle ID:** `com.treemoir.app`
- **Docs:** [User Guide](USER_GUIDE.md) · [Release Notes](RELEASE_NOTES.md) · [Changelog](CHANGELOG.md) · [Architecture](docs/ARCHITECTURE.md) · [Building](docs/BUILDING.md) · [Privacy](docs/PRIVACY.md)

---

## Features (Treemoir 3.3.4)

- **Native macOS UI** — SwiftUI + AppKit app (`native/`): warm-paper / warm-night design system, main window with Chat Search / Push / People / Status & Settings, dock + menu-bar icon, command palette (`⌘K`), settings window (`⌘,`), native four-step welcome wizard, reduced-motion support, no WKWebView.
- **Chat search** — hybrid full-text + semantic search (SQLite FTS5 + local `bge-small-zh-v1.5` vectors via FAISS), smart/literal modes, filters by chat / sender / time / message type / extension / size / attachments / groups, context drawer with stable cursor pagination (**initial 10 before/10 after, “加载更早的消息” / “加载更晚的消息” adds 20 at a time with boundary hints**, lazy rows and stable IDs), refined smart results shown in one shot (no visible FTS→semantic reorder jump), previous rows kept dimmed with a thin progress line while searching, results highlighting and deduped load-more.
- **Attachments & gallery** — read-only media decoding for local WeChat caches, thumbnails, image viewer, native Quick Look, Markdown-safe document previews, copy/download/open in new window; macOS Vision OCR helper with optional Tesseract fallback; PDF text via pypdf.
- **People library (only)** — 3.3.4 keeps the 3.3.0 core relationship view with window-local metrics/segmented trends plus 3.3.2 AI privacy transparency/redaction and local-model support (copy/format consistency polish on top of 3.3.0) on the default first screen while keeping the 3.2.0 list work: clean two-line list with quick search, filter popover (relation type / tag / shared group / has note / has story) with wrapped active chips, eight sort modes (**recent chat / recent message from me / recent message from TA / conversation density (avg messages per month) / closeness (global period) / total messages / name / default**) sorted server-side across the whole people library before pagination, and lazy loading; a persisted **global observation period** selector (8 periods) in the page header drives every detail card and the density/closeness sorts. The default detail stack is: compact header (avatar/name, relation + AI confirm + tags + add tag + ≤3 AI suggested tags; 看聊天记录 / 编辑资料 / ⋯ menu) → **彼此的温度 / 关系指数** ring with temperature band, same-window delta text, 8 metric cells in a compact 4-column/adaptive grid (value + delta + caption + mini bar, filling width with no blank grid cells), **来往平衡** bars and a collapsed formula/sample/confidence disclosure → **关系变化** card (relation/interaction/emotion deltas, neutral summary, Swift Charts trend; insufficient data shows a clear message) → **友情指数 · 4 个侧面** (with opt-in per-person **爱情指数 · 3 个侧面**, hidden and not computed unless manually enabled) → **人物故事** narrative card built from **selected key excerpts, never full chat text** (deterministic opening + rolling 3-day high-density nodes spaced ≥14 days + recent high-density/last snippets; noise filtered; budget 15/55/30; prompt v4 asks for `story_chapters` with period/title/text, merged `story` optional and merged by backend, normalized line breaks/markdown, per-chapter evidence refs ≤8 with 看原消息, compact profile chips, 近况, collapsible 相处备忘, edit/你改过/confirm/clear, legacy cache banner) → **关于 TA** (aliases/nickname, birthday when found, personality keywords, handwritten note; shared groups collapsed to categorized counts + first 3 chips + 查看全部 N 个 sheet) → collapsed **口径与公式（技术详情）**. **AI privacy (3.3.2):** story/batch generation shows the configured model name, service host and remote/local mode (local = 127.0.0.1/localhost/::1), actual key-excerpt/prompt char counts, a network-free “查看将发送的摘录” preview, and persisted privacy toggles: global outbound egress redaction (default on; all remote LLM prompts and Bark notifications pass through `wca/egress.py`; phone/ID/bank card/email/wxid/long IDs → `[手机号]`/`[证件号]`/`[卡号]`/`[邮箱]`/`[微信号]`; dates/amounts/ordinary numbers preserved; localhost/RFC1918/internal domains skipped) and before-send redaction; names/addresses/semantics are not auto-redacted. Remote models default to a conservative ≤6,000-char cap (setting can restore 9,000; local 9,000); confirmation never auto-sends and batches start only after manual confirm. P0 story generation fix: max_tokens 4096 (8192 retry on truncation), optional duplicate `story`, truncated JSON classified not as missing fields, client timeout 600s, human truncation/timeout copy. No built-in model is bundled; local Ollama/LM Studio is optional guidance, remote works as the default path. Metrics (3.3.3) are recomputed inside the selected observation window: contact = active days / window days; effective density = window effective interactions per week (shown as 次/周); reciprocity uses only window me/TA counts; continuity = window active coverage adjusted by longest gap; inactive days = window-local no-contact span (no contact in window = full window); emotion/negative from window keyword counts; relationship index composes window density 28% / contact 16% / continuity 16% / reciprocity 14% / emotion 20% / petname-affection 6% with negative bite. Trends are non-overlapping segments following the window unit (day/week/month/quarter/year; gaps stay has_data=false), axes use segment labels (M/D, YY年M月, YYYY Qn, YYYY), and period comparison is the previous equal-length window (1m=30d vs prior 30d, 3m=90d vs prior 90d, 6m/12m/2y/3y/5y by calendar months; 全部 shows no delta and says 全部范围不做上期对比). Friendship dimensions use green (Palette.success), love uses distinct rose (Palette.love), and both follow the selected window (month/quarter/year) with petname-density-sensitive love. Precision calibration (noise filtering, capped long/link weights, small-sample shrink + confidence/“样本少，仅供参考”) remains; all are chat-behaviour estimates, not psychological truth. **Performance hotfix (3.3.4/build 9):** person detail uses a single-person window profile instead of computing all ~9,500 people (`get_person` never calls `_closeness_all` / full polar map); cache fingerprints are stable across WAL/person_activity writes with single-flight locks per window; background prewarm is non-blocking; `include_love=1` uses single-chat indexed scan capped to the latest 20,000 messages and cached; basic stats sample the latest 12,000 messages in the window. Scoring formulas and 3.3.3 display口径 are unchanged. **No relationship graph, circles/clusters or scatter views.**
- **Push** — scheduled digest or keyword-watch tasks; 3-step validated wizard; OpenAI-compatible LLM summaries with primary + fallback routes (keys in macOS Keychain); Bark notifications (official or self-hosted, masked cards, import/test/edit); run history with filters, expanded summaries and resend confirmation.
- **Status & Settings** — health summary + recheck, media progress, recent error summary, redacted diagnostics copy, open logs/data folder, appearance, recent-search privacy toggle/clear, push summary shortcuts, real MCP config copy, logs/about and reopen welcome wizard.
- **MCP** — read-only stdio Model Context Protocol server; `serverInfo.name` is `treemoir`, `serverInfo.version` is `3.3.4`; tool names remain `wechat_search`, `wechat_chats`, `wechat_message`, `wechat_attachments`, `wechat_index_status` for compatibility.
- **Bundled supervisor** — Treemoir.app starts the bundled headless Python supervisor on demand, attaches to an existing healthy service without killing it, stops its own process gracefully on quit, and never auto-restarts in a loop after an unexpected exit (the user retries manually).
- **Read-only refresh helper** — Node.js helper under `engine/refresh/` snapshots and decrypts local WeChat 4.x SQLCipher databases using the user's own key stored in macOS Keychain, into the app's own private mirror. It is read-only with respect to WeChat and contains no key extraction or bypass code.

---

## Architecture

```
┌───────────────────────────────────────────────────────────────────┐
│ Treemoir.app (native SwiftUI + AppKit, Swift Package in native/)  │
│  • search · gallery/viewer · people library · push · settings     │
│  • native welcome wizard · menu bar · supervisor lifecycle        │
└───────────────┬───────────────────────────────────────────────────┘
                │ 127.0.0.1 + Authorization: Bearer / X-WCA-Token
┌───────────────▼───────────────────────────────────────────────────┐
│ Python engine (engine/src/wca, engine/appsupport, local API)     │
│  supervisor · local API server · sync/watch · search · embed      │
│  people · push · media/OCR · read-only MCP stdio server           │
│  data: ~/Library/Application Support/Treemoir/                    │
│        (legacy ~/Library/Application Support/WeChatIndex/ is      │
│         read-compatible until the user migrates)                  │
└───────┬──────────────────────┬────────────────────────┬───────────┘
        │                      │                        │
┌───────▼────────┐   ┌─────────▼─────────┐   ┌──────────▼──────────┐
│ Rust fastsearch│   │ Node refresh      │   │ OCR / Vision helper │
│ wxidx-search   │   │ SQLCipher reader  │   │ + optional Tesseract│
│ (optional fast │   │ (user's own key,  │   │ (local only)        │
│  keyword path) │   │  macOS Keychain)  │   └─────────────────────┘
└────────────────┘   └───────────────────┘
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for components and data flow.

### Repository layout

```
native/             SwiftUI/AppKit Mac app (Package.swift, Sources/Treemoir, Resources, Info.plist)
engine/             Python engine (src/wca), supervisor/API/MCP (appsupport),
                    Rust fastsearch, Node read-only refresh helper, Vision OCR helper, schema
scripts/            build_native.sh, package_dmg_native.sh, prepare_runtime.sh,
                    install_app.sh, key import, migration and helper scripts
tests/              Python + Node tests (synthetic fixtures only; no real WeChat data needed)
docs/               Architecture, building, privacy, design, user docs
                    (private development tree also keeps versioned reports/screenshots)
.github/            Issue/PR templates and CI workflow
```

---

## Privacy and security

- **Local first:** indexing and search run on this Mac. The Python engine listens only on `127.0.0.1` and requires a random token from `runtime.json` (mode `0600`) via `Authorization: Bearer` or `X-WCA-Token` headers for `/api/*`. The native app is the only client; no static Web UI is served.
- **Limited egress:** only two optional paths send data off-device, both configured by you: (1) AI summaries / person stories go to the OpenAI-compatible AI service you configure; (2) phone notifications go to the Bark server you configure. No telemetry, analytics or crash reporting.
- **Read-only on WeChat:** Treemoir never edits WeChat's data and never sends messages for you. The refresh helper only decrypts snapshots into the app's own private mirror.
- **Keys in Keychain:** WeChat master key → `com.treemoir.keys`; LLM API keys and Bark device keys → `com.treemoir.push`. Legacy service names are never hard-coded; upgrades can expose them at runtime via environment/`paths.json` and are copied into the new services while keeping the old items.
- **Data directory:** new installs use `~/Library/Application Support/Treemoir/`; an existing legacy `~/Library/Application Support/WeChatIndex/` directory is read-compatible and never moved or deleted automatically.
- **No bundled personal data:** no real profiles, screenshots, chat databases, logs or build artifacts are part of this repository. `people_seed.json` is empty.

Full details: [docs/PRIVACY.md](docs/PRIVACY.md) and [SECURITY.md](SECURITY.md).

---

## Install

Download `Treemoir-3.3.4.dmg` and `Treemoir-3.3.4.dmg.sha256`, verify the checksum, open the DMG and drag `Treemoir.app` to Applications. The build is **ad-hoc signed and not notarized**: on first launch use right-click → Open (or System Settings → Privacy & Security → Open Anyway). The in-app four-step welcome wizard checks WeChat, Full Disk Access, the master key (import with the bundled hidden-input CLI), runtime components and index status. Full instructions: [USER_GUIDE.md](USER_GUIDE.md).

Upgrading from 2.x: do not overwrite the old app until you have a backup; existing legacy data and Keychain entries are kept and read-compatible. The installer does not overwrite an existing app or install into /Applications automatically.

---

## Build from source

Vendor runtimes, model weights and OCR language data are **not committed** to keep the repository small and license-clean. Prepare them locally, then build the native app:

```bash
# 1. Prepare runtime/site-packages, Node.js 24, OCR data and the embedding model
./scripts/prepare_runtime.sh

# 2. Build SwiftUI/AppKit app with Swift Package Manager
swift build --package-path native -c release

# 3. Assemble dist/Treemoir.app (bundles runtime/engine/helpers) and package DMG
./scripts/build_native.sh
./scripts/package_dmg_native.sh    # dist/Treemoir-3.3.4.dmg + .sha256

# 4. Tests (synthetic fixtures only; no real WeChat data required)
PYTHONPATH=engine/src:engine/appsupport:runtime/site-packages \
  runtime/python/bin/python3 -m unittest discover -s tests -p 'test_*.py'
```

Requirements: macOS 14.7+, Apple Silicon, Xcode Command Line Tools / Swift 5.9, Rust toolchain (for `wxidx-search`), Node.js 24 (refresh helper/tests), Python 3.13. Full steps and runtime layout: [docs/BUILDING.md](docs/BUILDING.md).

Optional local install (for maintainers/acceptance only; not run by CI or release packaging):

```bash
./scripts/install_app.sh   # copies dist/Treemoir.app to /Applications/Treemoir.app with version backup
```

---

## MCP configuration

The native app copies an MCP configuration for you. A typical stdio configuration:

```json
{
  "mcpServers": {
    "treemoir": {
      "command": "/Applications/Treemoir.app/Contents/Resources/bin/wechat-index-mcp"
    }
  }
}
```

The launcher filename `wechat-index-mcp` is kept for compatibility; it starts the read-only MCP stdio server (`serverInfo.name = "treemoir"`, `serverInfo.version = "3.3.4"`) and opens no network sockets; the only socket it uses is a local Unix socket for the shared search service. Tool names remain `wechat_*`.

---

## Known limitations

- **Ad-hoc signing / no notarization:** Gatekeeper requires right-click → Open on first launch; macOS may re-ask Full Disk Access after upgrades. No App Store listing.
- **No auto-update.**
- **Package size ~408 MB** (above the ≤300 MB target: bundled Python/Node runtimes and local model). Shared semantic search service uses ~1.1 GB memory when active (idles down after ~10 minutes). New-message sync cycle is about 30 seconds.
- **Permissions & key:** reading WeChat's container requires Full Disk Access; the master key must be imported by you into Keychain using the bundled protected CLI (input hidden, key never printed). No automatic key extraction is included.
- **Semantic coverage:** vectors cover only embedded messages; the UI reports coverage. Full historical embedding/OCR can take a long time. PDF text extraction uses pypdf (complex/scanned PDFs may be incomplete); speech transcription is not provided yet.
- **Push/AI are opt-in:** LLM summaries depend on an external OpenAI-compatible endpoint; Bark notifications depend on your Bark server/device key. LLM JSON parsing tolerates fences/reasoning/trailing commas with bounded retries and never stores partial results. The love index is opt-in per person, computed on demand only, and is never included in default people responses. No relationship graph, circles/clusters or scatter views are included.

---

## Contributing & Security

See [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md). Never include real chat data, personal profiles, screenshots of real conversations, account IDs, keys or database files in issues, pull requests, tests or fixtures.

Report vulnerabilities privately via GitHub Security Advisories — see [SECURITY.md](SECURITY.md).

## License

Treemoir is released under the [MIT License](LICENSE) (Copyright © 2026 Treemoir Contributors). Third-party components and licenses are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

*Treemoir 3.3.4 · Every chat leaves a ring. · 你的本地微信记忆库*
