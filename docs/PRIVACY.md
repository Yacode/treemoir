# Privacy and Security

Treemoir exists to make your own chat history searchable without handing it to a cloud service. This document describes exactly what the app does with your data.

## What stays on your Mac

- **Indexing and search** — reading local WeChat files (with your permission and your own database key), decrypting a read-only mirror into the app's own directory, building the SQLite/FTS index, embeddings, thumbnails and OCR text. All of this runs locally.
- **Local API** — headless local HTTP API bound to `127.0.0.1` only. Every `/api/*` request from the native app requires a random token from `runtime.json` (mode `0600`) via `Authorization: Bearer` or `X-WCA-Token` headers. No static web UI is served; the native app is the only client.
- **MCP server** — stdio only, read-only. It opens no network sockets (its only socket is a local Unix socket for the shared search service), does not trigger sync or write to the index.
- **Logs and data** — stored under `~/Library/Application Support/Treemoir/` (legacy `WeChatIndex/` is read-compatible until you migrate) with owner-only permissions where supported. Logs are for local troubleshooting and are not uploaded anywhere.
- **No telemetry** — there is no analytics, crash reporting or usage tracking.

## What can leave your Mac (only when you enable it)

1. **AI summaries (push messages) and AI person stories** — Treemoir does **not** bundle or silently choose an AI model. The model used is the one you configure in Push → AI Models (on this Mac the AI Models page shows the actual configured profile and host, e.g. a remote DeepSeek endpoint, or a local endpoint). Remote models receive selected key excerpts (opening + high-density nodes + recent high-density/last messages; never full chat text) and a little metadata, always passed through the global outbound egress redaction filter for public endpoints; local models (host 127.0.0.1 / localhost / ::1) do not leave this Mac and internal targets may skip egress redaction. Without an AI endpoint, push tasks can still use a simple built-in summary (no AI call); person stories stay off.
2. **Bark notifications** — push tasks send generated digest content to the Bark server you configure (default `https://api.day.app` or your self-hosted Bark server) using your device key, so your phone can receive notifications.

### AI person stories: what is sent, how much, and redaction (3.3.2; unchanged in 3.3.3/3.3.4)

- **Generation is always user-confirmed.** Single-person and batch story generation first show the configured model name, service host and a remote/local badge, then wait for an explicit confirm; cancelling sends nothing and stores nothing. There is no background auto-generation or auto-send of person stories.
- **What is sampled (never full chat text).** `sample_chat_history` is a deterministic key-excerpt sampler from the person's own single chat: (1) **opening** — earliest 6–10 valid text messages after noise filtering (how they met); (2) **high-density nodes** — rolling 3-day windows scored by valid message count + text characters, top 3–5 nodes spaced ≥14 days apart and preferring different years/stages; (3) **recent high-density** — densest window in the last 30 days (fallback 90 days) + last 8 messages. Pure emoji/links/system/marketing/repeated spam/low-signal messages and `base_type` noise are filtered out. Budget shares are ~15% opening / ~55% dense nodes / ~30% recent. **Even for very small chats, only selected excerpts are sent — never all messages.** Metadata is minimal (name, relation type/label, compact stats, year counts, topics); the prompt explicitly says these are key excerpts, not full text, and asks the model not to invent uncovered years. It never uploads the full chat database, attachments, media, keys or other chats.
- **How much.** The excerpt block is capped: remote models default to **≤6,000 characters** (can be raised to ≤9,000 in AI Models privacy settings); local models use **≤9,000 characters**. Before sending, the confirm sheet calls the local preview endpoint (no network) and shows the actual key-excerpt/prompt character counts and a read-only “view excerpts to be sent” preview of the exact local prompt.
- **Global outbound egress redaction (default on, strongly recommended).** `engine/src/wca/egress.py::redact_outbound` runs over **every piece of user content leaving this Mac for a public/remote destination** — all LLM system/user prompts (person stories, batch stories, push summaries/reports/group summaries; applied in the LLM route layer by target host) and Bark notification title/body/subtitle/markdown/copy. Public/unknown targets fail closed (redacted); localhost/127.0.0.1/::1, RFC1918 private networks and configured internal domains are skipped. Phone numbers (`1[3-9]` + 9 digits), 18-digit ID numbers, 16–19 digit/grouped bank card numbers, emails, `wxid_…`/`gh_…` and long alphanumeric account IDs are replaced with `[手机号]` / `[证件号]` / `[卡号]` / `[邮箱]` / `[微信号]`. Dates, times, amounts/prices, decimals and ordinary numbers are preserved; rules are configurable and idempotent. AI/Privacy settings expose an「出境数据脱敏（默认开启，强烈建议保持）」toggle. Names, addresses and free-text chat semantics are **not** automatically fully redacted; choose a model service you trust, or use a local model.
- **Long-output guard (P0).** Character/story requests use `max_tokens=4096` (retry with 8192 when the provider reports `finish_reason=length` or JSON is truncated; gateway 4096 rejection falls back and is logged); the prompt no longer asks the model to repeat a merged `story` (backend merges `story_chapters`; legacy `story` is still accepted); truncated top-level JSON is classified as `truncated`/`invalid_json` instead of being misread from a nested chapter object. Client timeout is 600 seconds and timeout/network errors are shown as human-readable messages.
- **No built-in model / optional local models.** You can keep using a remote model (sampled excerpts + default redaction + explicit confirmation; risk depends on your trust in that provider). If you later want data to stay fully on this Mac, AI Models includes optional guidance: install Ollama (`brew install ollama`), pull a local model (`ollama pull qwen2.5:7b` or another), click “fill local Ollama default URL” (`http://127.0.0.1:11434/v1`) and “read available models”. LM Studio or any OpenAI-compatible local server also works; a local API key may be blank/any value. Local model speed/quality depends on your Mac and model.
- **No prompt/response logs.** Parse-failure logs record only attempt number, response length and reason; raw prompts/responses are not written to logs or stored as plaintext files (generated story results are stored in the local people database by design; keys stay in macOS Keychain).

No other network requests are made by the engine. The app does not auto-update in this release.

## Read-only promise and refresh helper

- WeChat's own data directory and databases are opened read-only. The `engine/refresh` Node.js helper copies consistent snapshots first, decrypts them into the app's private mirror directory using SQLCipher 4, and never modifies WeChat's files.
- The helper processes **only your own local data** with a key **you** imported. It contains **no key extraction, memory dumping, process injection or bypass code**; `wechat_version.py` only reads WeChat's `Info.plist` version as a safety gate and pauses automatic refresh on unverified versions.
- The app does not send messages, post to Moments, add/remove friends or perform write actions in WeChat.
- The key import CLI stores your existing 64-bit master key in macOS Keychain; it never prints the key and does not extract keys from WeChat processes. Input is hidden.

## Secrets

- **WeChat master key:** macOS Keychain, service `com.treemoir.keys`, account `wechat-account:<account>`.
- **LLM API keys and Bark device keys:** macOS Keychain, service `com.treemoir.push`, accounts `llm:<id>` / `bark:<id>`.
- Config files and logs do not contain plaintext keys. The UI redacts secrets in previews and responses.
- Upgrading users: legacy Keychain service names are not hard-coded; they can be supplied at runtime via environment (`TREEMOIR_LEGACY_KEYCHAIN_SERVICE[S]`, `TREEMOIR_LEGACY_PUSH_KEYCHAIN_SERVICE[S]`) or `paths.json`. A legacy hit is copied to the new service and the legacy item is always kept.

## Local authentication notes

- `runtime.json` in the app data directory contains the local port/token and is created with mode `0600`; it is read by the native app. Anyone who can read it as your user can call the local API, so protect your user account and disk encryption.
- The API server binds `127.0.0.1` only and checks the Host header. Do not expose the port to the network or reverse-proxy it.

## Permissions

- **Full Disk Access** is needed to read WeChat's container (`~/Library/Containers/com.tencent.xinWeChat/...`). The app guides you to System Settings → Privacy & Security → Full Disk Access.
- **Keychain access** is used for the app's own Keychain items. macOS may prompt once.

## Data deletion

- Quit the app, then delete `~/Library/Application Support/Treemoir/` (and optionally the legacy `~/Library/Application Support/WeChatIndex/` if you have migrated) to remove the index, decrypted mirror, people profiles, push history and logs.
- Remove the app's Keychain items in Keychain Access (search for `com.treemoir.` or legacy `wechatindex` items).
- Deleting app data does not touch WeChat's own data.

## Open-source repository hygiene

This repository intentionally contains no real chat data, screenshots of real chats, real personal profiles, account IDs, API keys or database files. Tests use synthetic fixtures only. If you believe any sensitive data has been committed, please report it privately via [SECURITY.md](../SECURITY.md).
