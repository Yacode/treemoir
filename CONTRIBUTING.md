# Contributing to Treemoir

Thanks for your interest in Treemoir. This project handles some of the most sensitive data a person has — private chat history — so privacy, read-only behavior and careful engineering come first.

## Project layout and status

Treemoir 3.3.0 is the **V6 native app**: a SwiftUI + AppKit macOS app in `native/` plus the local Python engine in `engine/` (API server, sync/search, people, push, MCP), Rust `engine/fastsearch`, and Node `engine/refresh` helper.

Good contributions:
- tests for edge cases using synthetic fixtures;
- public documentation improvements;
- native SwiftUI/AppKit accessibility, keyboard, layout and copy fixes;
- Python engine bug fixes with a focused repro and small diff;
- build and runtime tooling improvements.

Please open an issue or draft PR before large refactors so we can coordinate.

## Development setup

See [docs/BUILDING.md](docs/BUILDING.md). Short version:

```bash
./scripts/prepare_runtime.sh

# Native app
swift build --package-path native -c release

# Python tests (synthetic fixtures; no real WeChat data needed)
PYTHONPATH=engine/src:engine/appsupport:runtime/site-packages \
  runtime/python/bin/python3 -m unittest discover -s tests -p 'test_*.py' -v

# Node helper test
node tests/test_refresh_helpers.mjs
```

Requirements: macOS 14.7+ / Swift 5.9 (Xcode Command Line Tools), Node.js 22+ (24 recommended), Python 3.13, Rust (for `wxidx-search`).

## Ground rules

1. **No real personal data.** Never commit or paste real chat content, screenshots of real conversations, real names, wxid/WeChat IDs, phone numbers, emails, company names, absolute home-directory paths, API keys, Bark keys, cookies or database files. Tests must use synthetic fixtures (`wxid_test`, `wxid_demo`, etc.).
2. **No secrets in git history either.** If you accidentally commit a secret, rotate it and rewrite the commit before pushing. Never rely on deleting a file in a later commit.
3. **Read-only against WeChat, own data only.** Code must not modify WeChat's data, send messages, or extract keys from WeChat processes. The refresh helper only decrypts snapshots using the master key the user imported into Keychain; the master key is supplied by the user.
4. **Keep privacy promises accurate.** If a feature makes a network request, say exactly what is sent and to whom. Do not claim “data never leaves the device” if AI summary or Bark push is enabled.
5. **Keep diffs focused.** One change per PR; include tests where practical; update docs and `THIRD_PARTY_NOTICES.md` when adding dependencies or assets.
6. **License.** By contributing you agree that your contribution is licensed under the repository's MIT License. Do not add code or assets with incompatible licenses. Do not add PyMuPDF (AGPL/commercial) to the distributed runtime.

## Pull requests

- Fill in the PR template, describe the user-visible effect and how you tested it.
- Run Python tests, `node tests/test_refresh_helpers.mjs`, `swift build --package-path native`, and `bash -n` on any shell scripts you touch.
- Include screenshots only if they are from synthetic/demo data and contain no real names or chats; otherwise describe the visual change in words.
- CI runs Python tests, static checks, Rust `cargo check` and Swift builds.

## Code style

- Swift: SwiftUI + AppKit, macOS 14.7+ deployment target, follow the existing `DesignSystem` tokens; no WKWebView/HTML UI.
- Python: standard library + `unittest`, type hints where surrounding code uses them; keep server/API changes backwards compatible where practical.
- JavaScript: vanilla JS/ES modules; Node `engine/refresh` uses only built-ins (`node:crypto`, `node:sqlite`).
- Rust: keep `wxidx-search` dependency-free unless discussed.
- Shell: `set -euo pipefail`, quote variables; `scripts/` targets macOS.
- Chinese user-facing copy should read naturally and stay honest about limits; English docs should be clear and concise.

## Code of conduct

By participating you agree to follow [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md). For security issues, use [SECURITY.md](SECURITY.md) instead of a public issue.
