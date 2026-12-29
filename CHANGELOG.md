# Changelog

All notable changes to Treemoir are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses semantic-ish release numbering aligned with its V6 milestones.

## [3.3.4] - 2026-12-29

Treemoir 3.3.4 (build 9) is a performance hotfix for person detail on 3.3.3; scoring formulas, UI口径, privacy and sampling are unchanged.

### Fixed

- `get_person` no longer calls `_closeness_all(mode)` / `_effective_polar_map()` for one person; uses single-person `_window_profile_for_pid`/`_build_single_closeness`/`_effective_polar_one` (real 9,538-person clone: 0.05–0.4s per window vs 117–546s before; 5 concurrent requests ~0.6s wall).
- Stable cache fingerprint (DB path + inode; ignores WAL/mtime/person_activity writes), per-window single-flight locks for `_closeness_all`, batch window metrics for list sorting (no per-person SQL), non-blocking background prewarm, explicit cache clear on refresh/POST mutations.
- `include_love=1`: single-flight + fingerprint-persisted cache; `scan_love_dimensions` uses `(chat_id, create_time)` index and caps very large chats to the latest 20,000 messages (`limited` flag); normal chats exact.
- `_basic_message_stats` samples the latest 12,000 messages in the window for huge chats (small chats exact), avoiding multi-second GROUP BY on 5y windows.
- Tests: `tests/test_v6_11.py` synthetic 9000+ person DB (mock no full scan, window switching, 5 concurrent requests, stable fingerprint/WAL, single-flight, list timing); workspace 179 tests OK; Swift build passes.

### Changed

- Version unified to **3.3.4 (build 9)** across Info.plist, engine, MCP `SERVER_INFO`, API/UI/docs/templates/installer/install-migration; DMG `Treemoir-3.3.4.dmg` + `.sha256`; no new GUI screenshots.

## [3.3.3] - 2026-12-29

Treemoir 3.3.3 (build 8) reworks window-local relationship metrics, segmented trends, equal-length period comparison, window-scoped dimensions, and chart legend/axis/color fixes on top of 3.3.2 (all 3.3.2 privacy/sampling/egress/P0 fixes retained).

### Added

- Window-local 8 metrics: contact = window active days / window days; effective interaction density = window denoised effective interactions per week (次/周 + count); reciprocity from window me/TA counts only; continuity from window active coverage and longest gap; inactive days = window-local no-contact time (full window when no contact); window emotion/negative; relationship index = effective density 28% + contact 16% + continuity 16% + reciprocity 14% + emotion 20% + petname-affection 6%, multiplied by negative bite (floor 0.35), with public formula copy and retained small-sample confidence calibration.
- Non-overlapping trend segments per window (1m day ≤30, 3m week 13, 6m/12m month, 2y/3y/5y quarter, all year); each point recomputed from only its segment, empty segments `has_data=false`, all points 1-decimal; dynamic labels (M/D, YY年M月, YYYY Qn, YYYY) and unit/period fields.
- Equal-length previous-window comparison (1m 30d, 3m 90d, 6m/12m/2y/3y/5y calendar months, correct year/Feb boundaries); no-data prev/delta null; `all` basis `none` with no deltas and UI "全部范围不做上期对比"; trend summary aligned with changes.
- Window-scoped friendship/love dimensions via monthly keyword aggregates (unit follows window), love formula more sensitive to petname/intimacy density, distinct colors: friendship `Palette.success` green, love new `Palette.love` rose; main legend line styles (emotion dashed) and dynamic axis labels.
- Tests `tests/test_v6_10.py`: synthetic 2018-2020 dense+petnames → 2021-22 decline → 2025-26 sparse/no-petname; asserts all-year peak-valley ≥30, 5y previous-window delta, 3m vs 12m metric differences, all no delta, window-bounds/leap-Feb checks, dimensions/love sensitivity, static legend/axis/copy markers.

### Changed

- Version unified to **3.3.3 (build 8)** across Info.plist, engine, MCP `SERVER_INFO`, APIs/UI/docs/templates/installer/install-migration; docs describe window-local formulas, period comparison and chart fixes.

### Fixed

- Flat trend curves (non-overlapping segments replace rolling-window points), window-insensitive metrics, all-range bogus delta, duplicate red friendship/love legend colors, month-only x-axis labels, fixed rolling-12m dimension charts, and missing 次/周 effective interaction density.

## [3.3.2] - 2026-12-29

Treemoir 3.3.2 (build 7) adds AI privacy transparency, key-excerpt sampling (opening + high-density nodes + recent high-density; never full chat text), a global outbound egress redaction filter, optional local-model support, and P0 fixes for person-story truncation/timeout on top of 3.3.1; no bundled model and no background auto-generation.

### Added

- Deterministic key-excerpt sampler in `people_ai.sample_chat_history`: opening earliest 6–10 valid messages (after noise filter), top 3–5 rolling 3-day high-density windows spaced ≥14 days and preferring year coverage, recent 30-day (fallback 90-day) high-density window + last 8 messages; filters emoji-only/links/system/marketing/spam/low-signal and `base_type` noise; budget ~15% opening / ~55% dense / ~30% recent; never sends all messages even for small chats; minimal metadata; prompt explicitly says key excerpts, not full text, and asks not to invent uncovered years.
- Story confirmation (single + batch) shows configured model name, service host, remote/local badge, actual key-excerpt/prompt character counts, and a read-only "查看将发送的摘录" preview (no network). Cancel sends/stores nothing.
- Global outbound egress filter `engine/src/wca/egress.py` (`redact_outbound`, `should_redact_target`): applied to all remote LLM system/user prompts (all push/person features) and all remote Bark notification fields; phone/18-digit ID/16–19 digit or grouped bank cards/emails/wxid/long accounts → `[手机号]`/`[证件号]`/`[卡号]`/`[邮箱]`/`[微信号]`; preserves dates/times/amounts/decimals/ordinary numbers; idempotent/configurable; localhost/127.0.0.1/::1/RFC1918/internal domains skipped; unknown targets redacted (fail-closed). AI privacy settings add "出境数据脱敏（默认开启，强烈建议保持）".
- Local-model optional guidance: AI model local badge, "填入本机 Ollama 默认地址" (`http://127.0.0.1:11434/v1`), LM Studio note, Ollama step card, local `/models` without key falls back to no Authorization header.
- P0 person-story generation fix: `max_tokens` 1800→4096 (retries same; finish_reason=length/truncation retries with 8192; gateway rejection of 4096 logs and falls back lower); prompt makes merged `story` optional (backend merges from `story_chapters`, old `story` still compatible); parser reports `truncated`/`invalid_json` and never misclassifies nested chapter objects as `missing_expected_fields`; `_request_llm_route` exposes `finish_reason`; client `peopleAIGenerate` timeout 120s→600s and distinguishes timeout/network errors, passes backend `message` to toast, keeps generating state; human copy "AI 这次写得太长了被截断了，已自动重试仍未完成，请稍后再试".
- Tests: `tests/test_v6_9.py` covering egress rules/boundaries/HTTP bodies (remote LLM + Bark), local skip, sampling categories/noise/budget/small-chat/determinism, long-chapter success without story field, truncated parsing, finish_reason length retry/error, gateway 4096 fallback, preview==real remote request redacted, client timeout/error copy, and privacy UI/docs markers.

### Changed

- Copy/UI/docs/public templates no longer imply full chat text: subtitles, empty state, button, confirm/batch copy, preview and USER_GUIDE/PRIVACY/README/RELEASE_NOTES/CHANGELOG describe key excerpts (opening / densest days / recent snippets) and "不会发送聊天全文".
- Version unified to **3.3.2 (build 7)** across Info.plist, engine, MCP `SERVER_INFO`, API endpoints, UI/docs/templates and DMG/installer scripts; no new GUI screenshots.

### Fixed

- AI parse-failure logs no longer include prompt/response snippets; push LLM errors omit raw response bodies. Local `/models` requests do not send fallback stored keys.

### Known limitations

- Rule-based redaction cannot remove names, addresses or contextual semantics; remote provider trust still matters; real remote AI calls are not made in this round. The reported 3.3.1 failure attempt did send 3 real remote requests (excerpts sent, no result saved).


## [3.3.1] - 2026-12-29

Treemoir 3.3.1 (build 6) is a copy/consistency and first-sort responsiveness patch on top of 3.3.0; no new feature.

### Fixed

- Single-person story generation confirmation now states the sampled key-excerpt scope sent to the configured AI service (3.3.2 further clarifies opening + high-density nodes + recent snippets, not full text).
- Shared `MetricFormat`: all headline indices use one decimal place; temperature card, relationship-change card, metric cells and neutral three-metric summary show identical values/deltas (e.g. `+0.6`, `↑ 0.6`, `56.0 → 56.6`); `|delta| < 0.05` shows「持平」and never `↓0/↑0`; summary covers relation/interaction/emotion without qualitative「更亲近/稍疏远」.
- Docs: USER_GUIDE §12 prompt v4 multi-chapter description (updated in 3.3.2 to key excerpts, not full text); RELEASE_NOTES 3.3.0 love wording corrected (default only 4 friendship sides; opt-in love 3 sides); public templates synchronized.
- Copy: 来往平衡「左侧是你 · 右侧是 TA · 中线各 50%」/「你 · N% / N% · TA」, no-data only「还没法比较」; love switch single sub-line; unified「可信度」; emotion label「双向偏暖」; formula sample row shows window/effective sample +「最近联系」; effective interaction caption「有效互动量 · 占样本 N%」; batch/edit copy「人物故事」/「包含开始」; human-readable story/evidence dates without repeated year; ungenerated story subtitle「AI 尚未整理人物故事…」.

### Changed

- People activity prewarm: startup background thread builds `person_activity` without blocking UI or triggering sync/rebuild; per-people-DB lock serializes builds; new covering index `messages_activity_idx` on `messages(chat_id, is_sender, create_time)`; first `recent_me`/`recent_other` sort shows「第一次整理最近发消息时间，稍等几秒…」then uses cache.
- Version unified to **3.3.1 (build 6)** across app Info.plist, engine, MCP `SERVER_INFO`, API endpoints, UI/docs/templates and DMG/installer scripts; no new GUI screenshots (reuses 3.3 evidence with index in `fix-3.3.1.md`).

### Known limitations

- Same as 3.3.0; real 9,538-person dataset not re-measured in this workspace (isolated synthetic benchmark numbers are reported in `docs/versions/v6/fix-3.3.1.md`).

## [3.3.0] - 2026-12-29

Treemoir 3.3.0 (build 5) restores the core relationship metrics on the default People detail screen, adds precision calibration and same-window deltas, turns the AI impression into a full-history multi-chapter narrative story, fixes story line-break rendering and fills the metric grid width, and limits shared groups while preserving the 3.2.0 list/header/sorts, 3.1.0 smoothness and 3.0.1 opt-in love index.

### Added

- Restored first-screen **彼此的温度 / 关系指数** card: ring, temperature label, same-window delta (`↑ n`, `a → b`, or `—`), 8 metric cells in an adaptive equal-width grid (4 columns × 2 rows at 1280×800; each cell shows value, delta/—, one-line caption and mini progress bar), embedded **来往平衡** bars, and collapsed formula/sample/confidence/update disclosure.
- Restored **关系变化** card with relation/interaction/emotion deltas, neutral summary and `PersonTrendChart`; insufficient data shows「数据还不够，暂时画不出变化」.
- Restored default **友情指数 · 4 个侧面** and opt-in **爱情指数 · 3 个侧面** (default hidden and not computed; manual per-person `include_love=1`), removed experimental fold, technical formulas moved to bottom collapsed「口径与公式（技术详情）」.
- New `engine/src/wca/metrics_precision.py` (`metrics-precision-v1`): system/pat/red-packet/transfer/marketing/emoji-only/single-character noise filtering, long-paste/link weight caps, negative false-positive guards, small-sample shrinking with confidence/sample/active-day metadata (「样本少，仅供参考」), safe zero boundaries, deterministic math.
- Person detail now returns `precision` and `changes` metadata; trends are calibrated with the same sample so cards and charts agree; no-data responses keep deltas `null`.
- **人物故事** prompt v4: key-excerpt sampler (opening + high-density nodes + recent high-density; upgraded in 3.3.2, never full chat text), `story_chapters` (period/title/text) + merged `story` + `story_scope=full_history`, preserved fields `recent_focus/notes/how_*/relationship_type/label/suggested_tags/evidence_refs` (≤8 refs, per-chapter period), newline/escaped-newline/Markdown normalization, editable story replaces stale chapters, old cached stories remain readable with a regenerate hint.
- Metric cards: adaptive equal-width grid (4 columns × 2 rows at 1280×800) with value, same-window delta/—, caption and mini bar; relationship-change stats fill width.
- Header tags moved into compact chips with ≤3 AI suggestions ✓/✕; shared groups summarized by work/family/hobby/other counts + first 3 chips +「查看全部 N 个」categorized scrollable sheet; 「关于 TA」 shows aliases/nickname, birthday when found, personality keywords and handwritten note.
- Tests: `tests/test_v6_7.py` plus updated static/version tests covering noise/weights/negative guards/math/shrink/deltas/full-history sampling/chapters/newlines/evidence cap/story edit/no-data/story/group/adaptive-grid/regression markers.

### Changed

- Removed the 3.2.0 关系速览 4-fact card (`RelationshipOverviewCard` / `PersonFactTile`), recent-contact big card, interaction/who-initiates/known-duration facts and header summary line.
- Renamed user-facing AI 人物印象 to 人物故事 across People/Push/Status/Welcome copy; edit sheet now edits the story.
- Version unified to **3.3.0 (build 5)** across app Info.plist, engine, MCP `SERVER_INFO`, API endpoints, UI and public docs/templates.

### Fixed

- Small/tiny samples can no longer inflate relationship/interaction scores to near-perfect; low-confidence state is explicit and sample size shown.
- Negative sentiment no longer false-positives on laughter/negated phrases; inactive/continuity/reciprocity zero boundaries are safe and deterministic.
- No previous point / empty window no longer invents a `0.0` delta; empty detail shows `—`.

### Known limitations

- Same as 3.2.0: ad-hoc signed/not notarized, ~409 MB bundle, ~1.1 GB active semantic search memory (idle unload), ~30 s sync, pypdf-only PDF extraction, no speech transcription, no auto-update, no relationship graph/circle/scatter views, external AI/Bark configured by the user.
- Relationship indices, temperature, 7 sides and love index are chat-behaviour/keyword estimates for relationship observation, not psychological truth. Love index remains hidden and opt-in per person.

## [3.2.0] - 2026-12-29

Treemoir 3.2.0（build 4）redesigns the People page as “find someone + understand one person” per `docs/design/people-redesign.md`, with structured, editable, evidence-backed AI impressions and collapsible experimental scores.

### Added

- People list: title + count only (no KPI bar), overflow menu for batch impressions/refresh stats/add person, search placeholder and ⌘F focus, filter popover (family/partner/friend/colleague/client/service/other, tag, shared group, has note, has AI impression), active filter chips wrapped via FlowLayout (no clipping), clean two-line rows with recent time and relation · affiliation, lazy pagination and empty states.
- Global persisted observation-period selector in the People page header (8 periods) drives every detail overview plus density/closeness sorts; detail card shows only “关系速览 · <period>”. Eight server-side global sorts: recent chat, recent message from me, recent message from TA, conversation density (avg messages per month), closeness (global period), total messages, name, default rank; `/api/people/list` accepts `sort` new values and `window` (all people sorted before pagination; cached activity/density/closeness).
- “来往平衡” two-sided balance bars in the relationship overview: relationship and interaction rows, left me / right TA normalized to 100% integers, center 50% marker and label, neutral notes, grey no-data state, accessibility labels (`BalanceShare` tested for rounding/boundaries/all-zero).
- Detail header actions redesigned: single primary “看聊天记录”, lightweight “编辑资料”, and an overflow menu with add note / add relationship note / generate or update impression / refresh stats.
- Merged CI fix `908ed62` (`PushView` split into smaller view builders).
- Compact relationship overview with 8 observation periods (`1m/3m/6m/12m/2y/3y/5y/all`) and four checkable facts (last contact, interactions, who initiates, shared groups/first chat) plus collapsible basic stats.
- Structured AI impression card: relationship positioning, address terms (3 each), recent focus (1–3), notes (0–3), per-block evidence with date/sender/quote and “看原消息” links, edit/“你改过”/confirm/clear/regenerate states, humanized errors, legacy story fallback, no `closeness` display.
- Tags section: formal user tags plus controlled-vocabulary AI suggestions (max 3, accept/ignore persisted).
- Collapsible “人物观察（实验性）” with reference-only warning and opt-in love index; collapsed technical “评分与公式（技术详情）”.
- Backend: prompt v2 fields `recent_focus`, `notes`, `suggested_tags` (controlled vocab), `evidence_refs` mapped to real message ids/dates/senders; `person_ai_state` persistence; API endpoints `/api/people/ai/edit`, `/api/people/ai/confirm`, `/api/people/ai/clear`, `/api/people/ai/tag`, `/api/people/tags`; `facts`/`basic_stats` on person detail; list filters.
- Tests: `tests/test_v6_5.py` covering new schema/old cache compatibility, evidence mapping, edit/confirm/clear/regeneration, tag accept/ignore, list filters, default no-love behavior and UI/static markers.

### Changed

- People first screen no longer renders the relationship index ring/temperature dashboard, interaction/contact/negative/continuity/reciprocity/effective/closeness metrics or seven-dimension big cards; those live only in default-collapsed experimental/technical sections.
- Version unified to 3.2.0 (build 4) across app Info.plist, engine, MCP SERVER_INFO, API endpoints, UI and public docs/templates.

### Fixed

- Regeneration preserves manual edits and accepted formal tags; ignored AI suggestions stay ignored; explicit clear removes AI content/edits/confirmation but keeps formal tags.
- Evidence references only expose “看原消息” when mapped to a real `message_id`; unmatched quotes remain quote-only.

### Known limitations

- Same as 3.1.0: ad-hoc signed/not notarized, ~409 MB bundle, ~1.1 GB active semantic search memory (600 s idle unload unchanged), ~30 s sync, pypdf-only PDF extraction, no speech transcription, no auto-update, no relationship graph/circles/scatter views, external AI/Bark configured by the user.
- AI impressions and keyword estimates are memory aids, not factual verdicts; love index remains hidden and opt-in.

## [3.1.0] - 2026-12-29

Treemoir 3.1.0（build 3）is the smoothness-focused follow-up to 3.0.1 (build 2): measured UI/rendering optimizations plus the six 3.0.1 copy/error-handling polish items.

### Added

- Lightweight `OSSignposter` + in-memory `Perf` counters for search submit→results, page switch, people period switch, context open/page/row appear and hover; debug batch `m310` for one-launch synthetic smoothness validation.
- Cached/lightweight formatting tests covering time zones, DST, leap day, year boundaries and integer grouping boundaries; P2 copy/error-flow tests.
- `docs/versions/v6/3.1/` screenshots for the 8-period selector (light/dark) and true context earliest/latest boundaries.

### Changed

- `TreemoirDateFormat` caches `DateFormatter` per (format, calendar, time zone) and adds cached `isoDay`; integer grouping is a lightweight manual formatter (`TreemoirNumberFormat`); `Fmt.size` avoids C format allocation; result snippet `AttributedString` is built once per card.
- Context panel uses `LazyVStack`, stable IDs and an `Equatable` `ContextRowView`; appending older/newer pages preserves scroll position without rebuilding all rows; panel transition is a 5pt opacity offset.
- Result/example/gallery/focusable cards use static hover shadows plus border/background changes; no hover shadow-radius animation; hover does not rebuild card body text or refresh tables.
- Toast moved to an isolated `ToastCenter`/`ToastHost`; attachment overlay observed by a dedicated host; search/semantic results appear in one refined pass (no visible FTS→semantic reorder jump); search/person/period switches keep old content dimmed with a thin progress line, and no loading/skeleton appears under 150 ms.
- Page transitions are 180 ms easeOut opacity + 4pt offset; all transitions respect macOS Reduce Motion.

### Fixed

- Single-person AI impression errors return `{"ok":false,"message":...}` with humanized copy; unconfigured copy is「还没有可用的 AI 模型配置，请到“消息推送 → AI 模型”里添加。」; no raw「服务端异常：」or exception text in the toast.
- Replaced external「LLM 配置」wording with「AI 模型」in push store/engine and people AI.
- Batch format failure reason unified to「AI 返回的格式不对（已重试 2 次），这次没有保存结果」; summary still `N 位人物没生成：…（M 位）`.
- Context load error rows show only「加载更早/更晚的消息没成功，请稍后重试」+ Retry; overall context failure does not show raw errors.
- Love index unqualified badge changed from「爱情指数 没有」to「爱情指数 未达门槛」.
- Removed internal installation-status sentence from `RELEASE_NOTES.md`; README meta sentence now「The installer does not overwrite an existing app or install into /Applications automatically.」; root docs and public templates synced.

### Known limitations

- Same as 3.0.1: ad-hoc signed/not notarized, ~408 MB bundle, ~1.1 GB active shared semantic search memory (not increased here), ~30 s sync, pypdf-only PDF extraction, no speech transcription, no auto-update, no relationship graph/circles/scatter views, external AI/Bark configured by the user.

## [3.0.1] - 2026-12-29

Treemoir 3.0.1（build 2）is a focused follow-up to 3.0.0 (build 1): friendship-first people dimensions with opt-in on-demand love index, eight observation periods, robust LLM JSON handling, CI Swift compile fix and clean DMG favicon/version metadata.

### Added

- People observation periods: `1m / 3m / 6m / 12m (default) / 2y / 3y / 5y / all` selector above the detail content; temperature, chat statistics, trend granularity/x-axis and window-dependent metrics update together with a loading state (no stale numbers from the previous period); the selected period is retained across person switches.
- Per-person opt-in love index switch (`显示爱情指数（手动开启后才会计算）`), persisted locally in UserDefaults; enabling sends `include_love=1` only for that person, computes 3 love sides + love index + love trend on demand and caches it; switching periods does not recompute love.
- Shared robust LLM JSON extractor (`engine/src/wca/llm_json.py`) for people impressions and push card JSON; bounded retries with strict JSON-only prompt at temperature 0; human-readable batch failure summary.

### Changed

- Default people detail shows only `友情指数 · 4 个侧面` and friendship quarter trend; no love badge/sides/curve/legend by default. Default `/api/people/person` and `/api/people/dimensions` never compute or return love fields; default `scan_private_dimensions` / `ensure_dimension_snapshots` do not run the romance word list or love dimensions.
- Default friendship-only precompute still fills friendship monthly/quarterly metrics; love monthly columns/evidence are populated only by `scan_love_dimensions` on an `include_love=1` request for one person.
- `normalize_ai_result` tolerates missing fields, extra keys, string/list substitution and numeric strings; empty objects, HTML error pages and objects without expected fields are rejected; failures never write partial person impressions.
- Version unified to 3.0.1 (build 2) across app Info.plist, `wca.__version__`, MCP `SERVER_INFO`, `/api/meta`, `/api/bootstrap`, `/api/settings/status`, `/api/welcome`, UI About/Settings/Welcome and public docs.

### Fixed

- Removed default exposure/computation of love index (including for family relations such as 妈妈) and excluded love fields from default API responses.
- Filled the 4 missing observation windows (`6m`, `2y`, `3y`, `5y`; all 8 tested for non-empty/reasonable responses) and merged the old `统计范围` row into `观察周期`.
- Hardened `_parse_json_text` / `_parse_json_object`: BOM/whitespace, think/reasoning blocks, closed/unclosed ```json fences, leading/trailing explanation, multiple objects, nested braces/braces in strings, trailing commas/text, full-width quotes/Chinese colon with limited non-destructive repair.
- Fixed CI Swift type-check timeout in `PushView.swift` `.onAppear` by extracting explicitly typed helper methods (`handlePushAppear`, `scheduleDebugHooks`).
- Fixed DMG `favicon.svg` title from old internal name to Treemoir; DMG remains required to include `LICENSE` and `THIRD_PARTY_NOTICES.md`.

### Known limitations

- Same as 3.0.0: ad-hoc signed/not notarized, ~408 MB bundle, ~1.1 GB active shared semantic search memory, ~30 s sync, pypdf-only PDF extraction, no speech transcription, no auto-update, no relationship graph/circles/scatter views, external AI/Bark services configured by the user.
- Love index is hidden by default, computed only for a manually enabled person and cached locally; it is intended only as a relationship observation aid, not a factual verdict.

## [3.0.0] - 2026-12-29

Treemoir 3.0.0（build 1）is the first complete native macOS release (SwiftUI + AppKit). It replaces the earlier internal Web UI transition builds (original name WeChatIndex) with a native four-section app and a bundled headless local engine.

### Added

- Native macOS app (`native/`, Swift Package): main window with Chat Search / Push / People / Status & Settings, Dock and menu-bar icon, command palette (`⌘K`), Settings window (`⌘,`), appearance (light / dark / system) and reduced-motion support.
- Chat search: smart vs literal modes, session/time/type/sender/extension/size/attachment/group filters, highlighted results, dedup load-more, context panel, attachment gallery, image viewer, native Quick Look, native Markdown-safe document preview, copy/download/open-in-new-window.
- People library: list search/category/sort/load-more, temperature gauge, Swift Charts relationship trend, seven-dimension profile, statistics, AI person impressions with explicit confirmation, profile editing, aliases/tags, relationship notes, add person, refresh statistics, "view chats" jump.
- Push center: task cards with more-menu actions and confirmations; 3-step task wizard with validation and save-only-on-last; AI model profiles with multiple routes, shared primary key, fetch-models and route testing; Bark notifications with link parsing, masked cards, manual editor, test and delete confirmations; run history with filters, expanded summary, copy and resend confirmation.
- Status & Settings: service/health summary, recheck, media progress, errors, redacted diagnostics copy, logs/data folder open, appearance, recent-search privacy toggle/clear, push summary shortcuts, real MCP config copy, logs/about and reopen welcome wizard.
- Native 4-step welcome wizard: real host checks, organize progress and blocked states (background/next hidden while blocked), data/no-data completion copy, completion/skip writes `onboarding.json` (`native` / `native-skip`).
- Bundled supervisor lifecycle (`SupervisorController.swift`): Treemoir.app can start the bundled headless Python supervisor, attach to an existing healthy external service without killing it, monitor readiness, stop its own process gracefully on quit, and never auto-restart crashed services (the user retries manually).
- Packaging: `scripts/package_dmg_native.sh` builds `Treemoir-3.0.0.dmg` + SHA256 with app, Applications link, installer notes, user guide, release notes and changelog.
- Documentation: native user guide, release notes, changelog, architecture/privacy/building/design docs, MIT `LICENSE`, third-party notices, public sanitized source export.

### Changed

- Product identity unified as **Treemoir**: bundle id `com.treemoir.app`, app/display name Treemoir, default data home `~/Library/Application Support/Treemoir/`, Keychain services `com.treemoir.keys` / `com.treemoir.push`.
- Engine/backend/MCP version unified to **3.0.0** (`/api/meta`, `/api/bootstrap`, `/api/settings/status`, `/api/welcome`, MCP `serverInfo.version`). MCP `serverInfo.name` is `treemoir`; tool names stay `wechat_*` for compatibility.
- Native API defaults to header auth (`Authorization: Bearer` / `X-WCA-Token`); legacy 2.1.1 cookie handshake is disabled unless explicitly enabled for debugging (`TREEMOIR_LEGACY_API_COMPAT=1`).
- Legacy `~/Library/Application Support/WeChatIndex/` and legacy Keychain entries remain read-compatible at runtime without moving or deleting old data; new installs start fresh in the Treemoir home.
- People active-day statistics are recomputed from message dates; native UI shows `—` when unavailable.
- Build strips build-machine absolute paths from Python sysconfig/libpython install name and no longer ships Python bytecode; `people_seed.json` is empty; brand assets ship in `native/Resources/`.
- Public export (`docs/opensource/build_public_export.py`) is idempotent on the cleaned V6 tree and produces a neutral single-commit export with 0 sensitive-scan findings.

### Removed

- Legacy 2.x Web UI (`engine/src/wca/web/**`: HTML/CSS/JS/cytoscape/cluster_labels) and static routing.
- Relationship-network and circle/cluster modules/endpoints (`clusters.py`, `/api/people/network`, `/api/people/clusters`, network builder) and their tests; V6 ships only the people library.
- Real profile seed data and personal affiliations/names from engine source; old Web/graph test suites.
- PyMuPDF/other unused or license-incompatible bundled packages (PDF text uses pypdf).

### Fixed

- Task wizard window mode uses backend-valid values (`since_last` / `hours` / `days`) with matching validation.
- Editing existing LLM/Bark profiles opens the existing values instead of a blank new form.
- Reduced-motion mode disables transitions and looping pulse animations.
- Welcome wizard blocked states no longer show background/next buttons; no-data completion uses the correct title/button.
- MCP config labels/branding and user-facing old product-name strings cleaned.
- Bundle path and metadata leaks removed (model quant metadata, Python sysconfig, libpython install name, runtime bytecode).

### Known limitations

- Package size ~408 MB (above the ≤300 MB target); ad-hoc signed, not Developer ID signed or notarized (right-click → Open needed on first launch); no auto-update.
- Shared semantic search service active memory ~1.1 GB (idles down after ~10 minutes); new-message sync cycle ~30 s.
- WeChat master key must be imported manually via the bundled CLI (hidden input, Keychain only); no key extraction/bypass code.
- PDF text extraction uses pypdf (complex/scanned PDFs may be incomplete); no speech transcription; semantic coverage depends on embedded messages.
- Unverified WeChat versions pause automatic refresh; AI summaries/person impressions and Bark notifications require user-configured external services.
- Relationship graph, circles/clusters and scatter views are intentionally not included.

### Open-source notes

- License: MIT (`LICENSE`, copyright Treemoir Contributors).
- Third-party notices: `THIRD_PARTY_NOTICES.md`; the read-only refresh helper under `engine/refresh/` contains no key extraction or bypass code; tests use synthetic fixtures only.

## Legacy pre-open-source history (summary)

- **2.1.1** (2026-12-29): Web UI transition build; removed relationship-network/circle entry points, kept people library.
- **2.1.0**: Web UI/content polish, attachment document preview, cold-start improvements.
- **2.0.0**: first-run welcome wizard, DMG packaging and backup-before-upgrade.
- **1.x**: local index/search/MCP and shared search service evolution (superseded by Treemoir 3.0.0).
