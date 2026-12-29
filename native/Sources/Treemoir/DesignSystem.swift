import AppKit
import SwiftUI

// MARK: - Dynamic palette (年轮 Nianlun design tokens, light / dark)

extension NSColor {
    static func tmDynamic(light: NSColor, dark: NSColor) -> NSColor {
        NSColor(name: nil) { appearance in
            let match = appearance.bestMatch(from: [.darkAqua, .aqua])
            return match == .darkAqua ? dark : light
        }
    }

    static func hex(_ value: UInt32, alpha: CGFloat = 1) -> NSColor {
        let r = CGFloat((value >> 16) & 0xff) / 255.0
        let g = CGFloat((value >> 8) & 0xff) / 255.0
        let b = CGFloat(value & 0xff) / 255.0
        return NSColor(srgbRed: r, green: g, blue: b, alpha: alpha)
    }
}

enum Palette {
    static let bg = Color(nsColor: .tmDynamic(light: .hex(0xF6EFE2), dark: .hex(0x1F1714)))
    static let bgElevated = Color(nsColor: .tmDynamic(light: .hex(0xEFE5D5), dark: .hex(0x261C18)))
    static let surface = Color(nsColor: .tmDynamic(light: .hex(0xFFFBF4), dark: .hex(0x2A201C)))
    static let surface2 = Color(nsColor: .tmDynamic(light: .hex(0xFAF4E9), dark: .hex(0x33271F)))
    static let surface3 = Color(nsColor: .tmDynamic(light: .hex(0xF3EADC), dark: .hex(0x3C2E25)))
    static let border = Color(nsColor: .tmDynamic(light: .hex(0xE8DCCB), dark: .hex(0x3F3028)))
    static let borderStrong = Color(nsColor: .tmDynamic(light: .hex(0xD8C8B4), dark: .hex(0x544035)))
    static let ink = Color(nsColor: .tmDynamic(light: .hex(0x33241E), dark: .hex(0xF4EADF)))
    static let ink2 = Color(nsColor: .tmDynamic(light: .hex(0x6E5B52), dark: .hex(0xC9B7AA)))
    static let ink3 = Color(nsColor: .tmDynamic(light: .hex(0x7A675C), dark: .hex(0xA08A7D)))
    static let inkDisabled = Color(nsColor: .tmDynamic(light: .hex(0xB8A99D), dark: .hex(0x6E5B50)))

    static let accent = Color(nsColor: .tmDynamic(light: .hex(0xA8492F), dark: .hex(0xE0785A)))
    static let accentHover = Color(nsColor: .tmDynamic(light: .hex(0x963E26), dark: .hex(0xEA8B6F)))
    static let accentBrand = Color(nsColor: .tmDynamic(light: .hex(0xC0563A), dark: .hex(0xE0785A)))
    static let accentSoft = Color(nsColor: .tmDynamic(light: .hex(0xF6E1D8), dark: .hex(0x3E2820)))
    static let accentInk = Color(nsColor: .tmDynamic(light: .hex(0x9C4A30), dark: .hex(0xF0A48E)))
    static let accentLine = Color(nsColor: .tmDynamic(light: .hex(0xE7C5B6), dark: .hex(0x5A352A)))
    static let onAccent = Color(nsColor: .tmDynamic(light: .hex(0xFFFBF4), dark: .hex(0x1F1714)))

    static let honey = Color(nsColor: .tmDynamic(light: .hex(0xE4A853), dark: .hex(0xE9B568)))
    static let honeySoft = Color(nsColor: .tmDynamic(light: .hex(0xF7E6C8), dark: .hex(0x3D2F1E)))

    static let success = Color(nsColor: .tmDynamic(light: .hex(0x4F7A5E), dark: .hex(0x8FBF9F)))
    static let successSoft = Color(nsColor: .tmDynamic(light: .hex(0xE7F0E8), dark: .hex(0x24332A)))
    static let warning = Color(nsColor: .tmDynamic(light: .hex(0x9A6A1F), dark: .hex(0xE0B36A)))
    static let warningSoft = Color(nsColor: .tmDynamic(light: .hex(0xF8ECD5), dark: .hex(0x3A2E1C)))
    static let danger = Color(nsColor: .tmDynamic(light: .hex(0xA93B36), dark: .hex(0xF09088)))
    static let dangerSoft = Color(nsColor: .tmDynamic(light: .hex(0xF9E3E1), dark: .hex(0x3D2320)))
    static let info = Color(nsColor: .tmDynamic(light: .hex(0x3F6B8A), dark: .hex(0x8CB6CF)))
    static let love = Color(nsColor: .tmDynamic(light: .hex(0xC4456D), dark: .hex(0xF08CA8)))
    static let infoSoft = Color(nsColor: .tmDynamic(light: .hex(0xE4EEF3), dark: .hex(0x1F2F3A)))

    static let railBg = Color(nsColor: .tmDynamic(light: .hex(0xFBF5EA), dark: .hex(0x1A1310)))
    static let railBorder = Color(nsColor: .tmDynamic(light: .hex(0xE8DCCB), dark: .hex(0x362A24)))

    static let shadowSm = Color(nsColor: .tmDynamic(light: NSColor.hex(0x33241E, alpha: 0.07), dark: NSColor.hex(0x000000, alpha: 0.35)))
    static let shadowMd = Color(nsColor: .tmDynamic(light: NSColor.hex(0x33241E, alpha: 0.11), dark: NSColor.hex(0x000000, alpha: 0.48)))
    static let shadowLg = Color(nsColor: .tmDynamic(light: NSColor.hex(0x33241E, alpha: 0.16), dark: NSColor.hex(0x000000, alpha: 0.58)))
    static let overlay = Color(nsColor: .tmDynamic(light: NSColor.hex(0x1F1714, alpha: 0.42), dark: NSColor.hex(0x000000, alpha: 0.58)))
    static let selection = Color(nsColor: .tmDynamic(light: NSColor.hex(0xF6E1D8, alpha: 0.9), dark: NSColor.hex(0x3E2820, alpha: 0.95)))
}

// MARK: - Typography / metrics

enum TypeScale {
    static let hero = Font.system(size: 28, weight: .semibold)
    static let title = Font.system(size: 20, weight: .semibold)
    static let section = Font.system(size: 15, weight: .semibold)
    static let body = Font.system(size: 13.5, weight: .regular)
    static let bodyMedium = Font.system(size: 13.5, weight: .medium)
    static let bodySemibold = Font.system(size: 13.5, weight: .semibold)
    static let small = Font.system(size: 12.5, weight: .regular)
    static let smallMedium = Font.system(size: 12.5, weight: .medium)
    static let xs = Font.system(size: 11.5, weight: .regular)
    static let kicker = Font.system(size: 12, weight: .semibold)
    static let mono = Font.system(size: 12, weight: .regular, design: .monospaced)
    static let monoSmall = Font.system(size: 11, weight: .regular, design: .monospaced)
}

enum Motion {
    /// Respect macOS "Reduce motion": use instant state changes and no pulsing.
    static var reduce: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }
    static func anim(_ animation: Animation) -> Animation? { reduce ? nil : animation }
    static func run(_ animation: Animation, _ body: () -> Void) {
        if reduce { body() } else { withAnimation(animation) { body() } }
    }
}

enum Metrics {
    static let sidebarWidth: CGFloat = 218
    static let radiusXs: CGFloat = 6
    static let radiusSm: CGFloat = 8
    static let radiusMd: CGFloat = 10
    static let radiusLg: CGFloat = 14
    static let radiusXl: CGFloat = 18
    static let cardPadding: CGFloat = 16
    static let contentMaxWidth: CGFloat = 900
}

// MARK: - Card

struct Card<Content: View>: View {
    var padding: CGFloat = Metrics.cardPadding
    var radius: CGFloat = Metrics.radiusLg
    @ViewBuilder var content: () -> Content

    var body: some View {
        content()
            .padding(padding)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: radius, style: .continuous)
                    .fill(Palette.surface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: radius, style: .continuous)
                    .stroke(Palette.border, lineWidth: 1)
            )
            .shadow(color: Palette.shadowSm, radius: 3, x: 0, y: 1)
    }
}

// MARK: - Buttons

enum ButtonSize {
    case small, regular, large

    var height: CGFloat {
        switch self {
        case .small: return 30
        case .regular: return 38
        case .large: return 44
        }
    }

    var hPad: CGFloat {
        switch self {
        case .small: return 11
        case .regular: return 16
        case .large: return 20
        }
    }

    var font: Font {
        switch self {
        case .small: return .system(size: 12.5, weight: .medium)
        case .regular: return .system(size: 13.5, weight: .semibold)
        case .large: return .system(size: 14.5, weight: .semibold)
        }
    }
}

struct PrimaryButtonStyle: ButtonStyle {
    var size: ButtonSize = .regular
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(size.font)
            .foregroundStyle(Palette.onAccent)
            .padding(.horizontal, size.hPad)
            .frame(minHeight: size.height)
            .background(
                RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                    .fill(configuration.isPressed ? Palette.accentHover : Palette.accent)
            )
            .opacity(isEnabled ? 1 : 0.45)
            .scaleEffect(configuration.isPressed ? 0.985 : 1)
            .animation(Motion.anim(.easeOut(duration: 0.12)), value: configuration.isPressed)
    }
}

struct GhostButtonStyle: ButtonStyle {
    var size: ButtonSize = .regular
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(size.font)
            .foregroundStyle(Palette.ink)
            .padding(.horizontal, size.hPad)
            .frame(minHeight: size.height)
            .background(
                RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                    .fill(configuration.isPressed ? Palette.surface3 : Palette.surface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                    .stroke(Palette.borderStrong, lineWidth: 1)
            )
            .opacity(isEnabled ? 1 : 0.45)
            .scaleEffect(configuration.isPressed ? 0.985 : 1)
            .animation(Motion.anim(.easeOut(duration: 0.12)), value: configuration.isPressed)
    }
}

struct SoftButtonStyle: ButtonStyle {
    var size: ButtonSize = .regular
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(size.font)
            .foregroundStyle(Palette.accentInk)
            .padding(.horizontal, size.hPad)
            .frame(minHeight: size.height)
            .background(
                RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                    .fill(configuration.isPressed ? Palette.accentLine : Palette.accentSoft)
            )
            .opacity(isEnabled ? 1 : 0.45)
            .scaleEffect(configuration.isPressed ? 0.985 : 1)
            .animation(Motion.anim(.easeOut(duration: 0.12)), value: configuration.isPressed)
    }
}

struct IconButtonStyle: ButtonStyle {
    var size: CGFloat = 30
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12.5, weight: .semibold))
            .foregroundStyle(Palette.ink2)
            .frame(width: size, height: size)
            .background(
                RoundedRectangle(cornerRadius: Metrics.radiusSm, style: .continuous)
                    .fill(configuration.isPressed ? Palette.surface3 : Color.clear)
            )
            .contentShape(Rectangle())
    }
}

// MARK: - Search field

struct SearchField: View {
    let placeholder: String
    @Binding var text: String
    var large: Bool = false
    var focus: FocusState<Bool>.Binding
    var onSubmit: () -> Void = {}
    var onClear: (() -> Void)? = nil

    var body: some View {
        HStack(spacing: 9) {
            Image(systemName: "magnifyingglass")
                .font(.system(size: large ? 18 : 14.5, weight: .medium))
                .foregroundStyle(focus.wrappedValue ? Palette.accent : Palette.ink3)
            TextField(placeholder, text: $text)
                .textFieldStyle(.plain)
                .font(.system(size: large ? 18 : 14))
                .foregroundStyle(Palette.ink)
                .focused(focus)
                .onSubmit(onSubmit)
                .accessibilityLabel("搜索聊天记录")
            if !text.isEmpty {
                Button {
                    text = ""
                    onClear?()
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 14))
                        .foregroundStyle(Palette.ink3)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("清空搜索")
            }
        }
        .padding(.horizontal, large ? 16 : 12)
        .frame(height: large ? 56 : 40)
        .background(
            RoundedRectangle(cornerRadius: large ? Metrics.radiusXl : 11, style: .continuous)
                .fill(Palette.surface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: large ? Metrics.radiusXl : 11, style: .continuous)
                .stroke(focus.wrappedValue ? Palette.accent : Palette.border, lineWidth: focus.wrappedValue ? 1.8 : 1)
        )
        .shadow(color: focus.wrappedValue ? Palette.shadowMd : Palette.shadowSm,
                radius: large ? (focus.wrappedValue ? 12 : 6) : 3,
                x: 0, y: large ? 4 : 1)
        .animation(Motion.anim(.easeOut(duration: 0.16)), value: focus.wrappedValue)
        .contentShape(Rectangle())
        .onTapGesture { focus.wrappedValue = true }
    }
}

// MARK: - Mode segmented control

struct ModeSegmented: View {
    @Binding var mode: SearchMode
    var compact: Bool = false

    var body: some View {
        HStack(spacing: 2) {
            ForEach([SearchMode.auto, .fts]) { item in
                Button {
                    mode = item
                } label: {
                    Text(item.label)
                        .font(.system(size: compact ? 12.5 : 13, weight: mode == item ? .semibold : .regular))
                        .foregroundStyle(mode == item ? Palette.accentInk : Palette.ink2)
                        .padding(.horizontal, compact ? 11 : 14)
                        .frame(height: compact ? 28 : 32)
                        .background(
                            RoundedRectangle(cornerRadius: Metrics.radiusSm, style: .continuous)
                                .fill(mode == item ? Palette.surface : Color.clear)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: Metrics.radiusSm, style: .continuous)
                                .stroke(mode == item ? Palette.border : Color.clear, lineWidth: 1)
                        )
                        .shadow(color: mode == item ? Palette.shadowSm : .clear, radius: 1.5, x: 0, y: 1)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("搜索方式：\(item.label)")
                .accessibilityAddTraits(mode == item ? .isSelected : [])
            }
        }
        .padding(3)
        .background(
            RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                .fill(Palette.surface2)
        )
        .overlay(
            RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                .stroke(Palette.border, lineWidth: 1)
        )
        .animation(Motion.anim(.easeOut(duration: 0.16)), value: mode)
    }
}

// MARK: - Chips / badges

struct ChipButton: View {
    let title: String
    var active: Bool = false
    var icon: String? = nil
    var action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 5) {
                if let icon {
                    Image(systemName: icon).font(.system(size: 11, weight: .medium))
                }
                Text(title).font(.system(size: 12.5, weight: active ? .semibold : .medium))
            }
            .foregroundStyle(active ? Palette.accentInk : Palette.ink2)
            .padding(.horizontal, 11)
            .frame(height: 30)
            .background(
                Capsule(style: .continuous)
                    .fill(active ? Palette.accentSoft : Palette.surface)
            )
            .overlay(
                Capsule(style: .continuous)
                    .stroke(active ? Palette.accentLine : Palette.border, lineWidth: 1)
            )
        }
        .buttonStyle(.plain)
    }
}

struct TagBadge: View {
    enum Style { case neutral, accent, success, honey, warning, danger, info }
    let text: String
    var style: Style = .neutral

    private var fg: Color {
        switch style {
        case .neutral: return Palette.ink3
        case .accent: return Palette.accentInk
        case .success: return Palette.success
        case .honey: return Palette.warning
        case .warning: return Palette.warning
        case .danger: return Palette.danger
        case .info: return Palette.info
        }
    }

    private var bg: Color {
        switch style {
        case .neutral: return Palette.surface2
        case .accent: return Palette.accentSoft
        case .success: return Palette.successSoft
        case .honey: return Palette.honeySoft
        case .warning: return Palette.warningSoft
        case .danger: return Palette.dangerSoft
        case .info: return Palette.infoSoft
        }
    }

    var body: some View {
        Text(text)
            .font(.system(size: 10.5, weight: .semibold))
            .foregroundStyle(fg)
            .padding(.horizontal, 6.5)
            .padding(.vertical, 2)
            .background(Capsule(style: .continuous).fill(bg))
    }
}

struct KbdHint: View {
    let text: String
    var body: some View {
        Text(text)
            .font(.system(size: 10.5, weight: .medium, design: .monospaced))
            .foregroundStyle(Palette.ink3)
            .padding(.horizontal, 5)
            .padding(.vertical, 2)
            .background(
                RoundedRectangle(cornerRadius: 5, style: .continuous)
                    .fill(Palette.surface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 5, style: .continuous)
                    .stroke(Palette.border, lineWidth: 1)
            )
    }
}

// MARK: - Status dot / banners / toast / skeleton / empty states

struct StatusDot: View {
    var color: Color
    var pulsing: Bool = false
    @State private var dim = false

    var body: some View {
        Circle()
            .fill(color)
            .frame(width: 7, height: 7)
            .overlay(Circle().stroke(color.opacity(0.25), lineWidth: 3))
            .opacity(pulsing && dim ? 0.45 : 1)
            .onAppear {
                guard pulsing else { return }
                if !Motion.reduce {
                    withAnimation(.easeInOut(duration: 0.9).repeatForever(autoreverses: true)) { dim = true }
                }
            }
    }
}

struct InfoBanner: View {
    enum Kind { case info, warning, danger, success, warm }
    let kind: Kind
    let title: String?
    let message: String
    var actionTitle: String? = nil
    var action: (() -> Void)? = nil

    private var accent: Color {
        switch kind {
        case .info: return Palette.info
        case .warning, .warm: return Palette.warning
        case .danger: return Palette.danger
        case .success: return Palette.success
        }
    }

    private var bg: Color {
        switch kind {
        case .info: return Palette.infoSoft
        case .warning, .warm: return Palette.warningSoft
        case .danger: return Palette.dangerSoft
        case .success: return Palette.successSoft
        }
    }

    private var icon: String {
        switch kind {
        case .info: return "info.circle.fill"
        case .warning, .warm: return "exclamationmark.triangle.fill"
        case .danger: return "xmark.octagon.fill"
        case .success: return "checkmark.circle.fill"
        }
    }

    var body: some View {
        HStack(alignment: .top, spacing: 9) {
            Image(systemName: icon)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(accent)
                .padding(.top, 1)
            VStack(alignment: .leading, spacing: 2) {
                if let title {
                    Text(title).font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                }
                Text(message).font(TypeScale.small).foregroundStyle(Palette.ink2).fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 8)
            if let actionTitle, let action {
                Button(actionTitle, action: action)
                    .buttonStyle(GhostButtonStyle(size: .small))
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).fill(bg))
        .overlay(
            RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                .stroke(accent.opacity(0.22), lineWidth: 1)
        )
    }
}

enum ToastStyle {
    case ok, error, info
    var icon: String {
        switch self {
        case .ok: return "checkmark.circle.fill"
        case .error: return "exclamationmark.circle.fill"
        case .info: return "info.circle.fill"
        }
    }
    var color: Color {
        switch self {
        case .ok: return Palette.success
        case .error: return Palette.danger
        case .info: return Palette.info
        }
    }
}

struct ToastView: View {
    let message: String
    var style: ToastStyle = .ok

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: style.icon).foregroundStyle(style.color)
            Text(message).font(TypeScale.bodyMedium).foregroundStyle(Palette.ink)
        }
        .padding(.horizontal, 14)
        .frame(height: 40)
        .background(
            Capsule(style: .continuous)
                .fill(Palette.surface)
        )
        .overlay(Capsule(style: .continuous).stroke(Palette.borderStrong, lineWidth: 1))
        .shadow(color: Palette.shadowMd, radius: 12, x: 0, y: 5)
        .accessibilityLabel(message)
    }
}

struct SkeletonBlock: View {
    var height: CGFloat = 14
    var width: CGFloat? = nil
    @State private var pulse = false

    var body: some View {
        RoundedRectangle(cornerRadius: 6, style: .continuous)
            .fill(Palette.surface3)
            .frame(width: width, height: height)
            .opacity(pulse ? 0.45 : 0.95)
            .onAppear {
                if !Motion.reduce {
                    withAnimation(.easeInOut(duration: 0.85).repeatForever(autoreverses: true)) { pulse = true }
                }
            }
    }
}

struct SkeletonCard: View {
    var body: some View {
        Card {
            VStack(alignment: .leading, spacing: 11) {
                HStack(spacing: 8) {
                    SkeletonBlock(height: 13, width: 110)
                    SkeletonBlock(height: 12, width: 46)
                    Spacer()
                    SkeletonBlock(height: 11, width: 76)
                }
                SkeletonBlock(height: 14)
                SkeletonBlock(height: 14, width: 320)
            }
        }
    }
}

struct FocusableCardButton<Content: View>: View {
    let action: () -> Void
    let accessibilityLabel: String
    var accessibilityHint: String? = nil
    @ViewBuilder let content: (_ hovering: Bool, _ focused: Bool) -> Content
    @FocusState private var focused: Bool
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            content(hovering, focused)
        }
        .buttonStyle(.plain)
        .focused($focused)
        .onHover { inside in
            if inside { Perf.count("hover.focusableCard") }
            hovering = inside
        }
        .accessibilityLabel(accessibilityLabel)
        .accessibilityHint(accessibilityHint ?? "")
    }
}

struct EmptyStateView: View {
    let illustration: String
    let title: String
    let message: String
    var buttons: AnyView? = nil

    var body: some View {
        VStack(spacing: 14) {
            if let img = BrandAssets.nsImage(illustration) {
                Image(nsImage: img)
                    .resizable()
                    .interpolation(.high)
                    .scaledToFit()
                    .frame(maxWidth: 180, maxHeight: 140)
                    .accessibilityHidden(true)
            }
            Text(title).font(TypeScale.section).foregroundStyle(Palette.ink)
            Text(message)
                .font(TypeScale.small)
                .foregroundStyle(Palette.ink2)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: 460)
            if let buttons {
                buttons.padding(.top, 2)
            }
        }
        .padding(.vertical, 28)
        .frame(maxWidth: .infinity)
    }
}

// MARK: - Flow layout (wrapping chips / metadata)

struct FlowLayout: Layout {
    var spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowHeight: CGFloat = 0
        var maxX: CGFloat = 0
        for (index, view) in subviews.enumerated() {
            let size = view.sizeThatFits(.unspecified)
            if index > 0 && x + size.width > maxWidth {
                x = 0
                y += rowHeight + spacing
                rowHeight = 0
            }
            x += size.width
            maxX = max(maxX, x)
            x += spacing
            rowHeight = max(rowHeight, size.height)
        }
        return CGSize(width: maxWidth.isFinite ? maxWidth : maxX, height: y + rowHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        var y = bounds.minY
        var rowHeight: CGFloat = 0
        for (index, view) in subviews.enumerated() {
            let size = view.sizeThatFits(.unspecified)
            if index > 0 && x + size.width > bounds.maxX {
                x = bounds.minX
                y += rowHeight + spacing
                rowHeight = 0
            }
            view.place(at: CGPoint(x: x, y: y), anchor: .topLeading, proposal: ProposedViewSize(size))
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
    }
}
