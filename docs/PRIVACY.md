# Privacy and Security

Treemoir exists to make your own chat history searchable without handing it to a cloud service. This document describes exactly what the app does with your data.

## What stays on your Mac

- **Indexing and search** — reading local WeChat files (with your permission and your own database key), decrypting a read-only mirror into the app's own directory, building the SQLite/FTS index, embeddings, thumbnails and OCR text. All of this runs locally.
- **Local API** — headless local HTTP API bound to `127.0.0.1` only. Every `/api/*` request from the native app requires a random token from `runtime.json` (mode `0600`) via `Authorization: Bearer` or `X-WCA-Token` headers. No static web UI is served; the native app is the only client.
- **MCP server** — stdio only, read-only. It opens no network sockets (its only socket is a local Unix socket for the shared search service), does not trigger sync or write to the index.
- **Logs and data** — stored under `~/Library/Application Support/Treemoir/` (legacy `WeChatIndex/` is read-compatible until you migrate) with owner-only permissions where supported. Logs are for local troubleshooting and are not uploaded anywhere.
- **No telemetry** — there is no analytics, crash reporting or usage tracking.

## What can leave your Mac (only when you enable it)

1. **AI summaries (push messages) and AI person impressions** — when you configure an OpenAI-compatible LLM endpoint and enable AI for a push task or person impression, the relevant message excerpts/prompt are sent to the endpoint **you configured** (e.g. a cloud provider or a local model server). Without an AI endpoint, push tasks can still use a simple built-in summary (no AI call); person impressions stay off.
2. **Bark notifications** — push tasks send generated digest content to the Bark server you configure (default `https://api.day.app` or your self-hosted Bark server) using your device key, so your phone can receive notifications.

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
