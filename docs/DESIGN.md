# Design Notes

Treemoir's visual language comes from **tree rings (年轮)** — every conversation leaves a ring, and the app's mark and spacing system echo that quiet, layered idea. The slogan is **“Every chat leaves a ring.”**

## Principles

1. **Calm, warm, readable** — warm paper light theme and warm night dark theme; high information density without clutter.
2. **One accent, disciplined** — a single terracotta accent for primary actions and selection; honey gold only for rare highlights; thin warm borders and layered surfaces instead of heavy shadows.
3. **Native feel** — the V6 app is built with SwiftUI + AppKit (`native/Sources/Treemoir/DesignSystem.swift`). Controls, menus, shortcuts, focus rings and window behavior follow macOS conventions; no web view is embedded.
4. **Light/dark from one palette** — `Palette` tokens in `DesignSystem.swift` drive both appearances:
   - Background: `#F6EFE2` / `#1F1714`
   - Surface: `#FFFBF4` / `#2A201C`
   - Primary ink: `#33241E` / `#F4EADF`
   - Accent: `#A8492F` / `#E0785A` (terracotta)
   - Highlight: `#E4A853` / `#E9B568` (honey gold)
5. **Accessible by default** — readable contrast, keyboard reachable controls, reduced-motion fallbacks, clear focus states.
6. **Human copy** — honest, plain-language states (empty/loading/error) with clear next actions; no raw error codes or internal jargon.

## Brand assets

- `native/Resources/AppIcon.icns`, `AppIcon-1024.png` — app icon
- `native/Resources/MenuBarIcon.png`, `MenuBarIcon@2x.png` — menu-bar template icon
- `native/Resources/logo-primary-128.png`, `logo-horizontal-128.png` — logo marks used in app screens
- `native/Resources/illust-firstrun.png`, `illust-empty-noresult.png`, `illust-allclear.png` — empty/onboarding illustrations
- `native/Resources/favicon.svg` — favicon/legacy web mark (kept as an asset; the legacy web UI is retired)
