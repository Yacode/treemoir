# Security Policy

Treemoir processes private chat data locally, so we take security and privacy reports seriously.

## Reporting a vulnerability

**Please do not open a public issue for security vulnerabilities.**

Use GitHub's private vulnerability reporting: open the repository's **Security** tab → **Report a vulnerability** (GitHub Security Advisory). This creates a private conversation visible only to the maintainers.

If GitHub private reporting is unavailable, contact the maintainers privately through the repository's listed maintainer contact instead of posting details publicly. Never include real chat content, real WeChat account IDs, master keys, API keys or Bark keys in a report — use redacted or synthetic examples and describe the affected version/commit and reproduction steps.

## Supported versions

| Version | Status |
|---|---|
| Treemoir 3.3.3 (V6 native app) | current; security fixes supported |
| legacy 2.x Web UI builds | superseded; not part of the public tree |

No public binary release has been published yet. If you built from source, include the commit hash in your report.

## Scope and security model

In scope:
- local API authentication/token handling or exposure beyond `127.0.0.1`;
- path traversal, XSS, injection or arbitrary file read/write in the API/MCP server or native app;
- accidental exfiltration of chat data, keys or logs;
- defects in how the local refresh helper snapshots/decrypts databases (e.g. leaving plaintext in unexpected locations or failing to clean temporary files);
- dependency or build-script supply-chain issues.

Out of scope:
- physical access to an unlocked Mac or a user account already compromised;
- requiring the user's own macOS password, Keychain access or Full Disk Access to read their data;
- attacks that depend on a malicious local process already running as the same user;
- WeChat client vulnerabilities (report those to Tencent);
- the absence of features documented as limitations (e.g. not notarized yet, manual key import).

## Handling of local secrets and read-only promise

- The refresh helper (`engine/refresh`) only processes **the user's own local data**, read-only, using the master key the user imported into macOS Keychain; it contains no key extraction, memory dump, injection or bypass code.
- The WeChat database master key is stored in macOS Keychain under `com.treemoir.keys` and never printed or written to config/log files.
- LLM API keys and Bark device keys are stored in macOS Keychain under `com.treemoir.push`; the UI shows only redacted values.
- Legacy service names are supplied at runtime (environment / `paths.json`), never hard-coded.
- The app data directory and logs are created with owner-only permissions (`0700` / `0600`) where supported.
- The refresh helper writes decrypted snapshots only into the app's own plain mirror directory and removes temporary files after use.

Please include only the minimum information needed to reproduce an issue, and redact anything personal.
