import AppKit
import Combine
import SwiftUI

@main
struct TreemoirApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var app = AppState()

    var body: some Scene {
        Window("Treemoir", id: "main") {
            RootView()
                .environmentObject(app)
                .onAppear { appDelegate.appState = app }
        }
        .defaultSize(width: 1100, height: 720)
        .windowResizability(.contentMinSize)
        .commands { AppCommands(app: app) }

        Settings {
            SettingsView()
                .environmentObject(app)
        }
        .windowResizability(.contentMinSize)
    }
}

// MARK: - AppDelegate (menubar item + lifecycle)

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    weak var appState: AppState?

    private var statusItem: NSStatusItem?
    private var statusMenu: NSMenu?
    private var statusHeader: NSMenuItem?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        NSApp.appearance = AppearanceMode.initial().nsAppearance
        setupStatusItem()
        if ProcessInfo.processInfo.environment["TREEMOIR_BATCH_SHOTS"] == nil {
            NSApp.activate(ignoringOtherApps: true)
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        appState?.shutdownForTermination()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        appState?.openMainWindow()
        return true
    }

    private func setupStatusItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let button = item.button {
            if let icon = BrandAssets.menuBarIcon() {
                button.image = icon
            } else {
                button.title = "T"
            }
            button.toolTip = "Treemoir · 你的本地微信记忆库"
            button.setAccessibilityLabel("Treemoir 菜单栏")
        }
        let menu = NSMenu()
        menu.delegate = self
        let header = NSMenuItem(title: "Treemoir · 你的本地微信记忆库", action: nil, keyEquivalent: "")
        header.isEnabled = false
        menu.addItem(header)
        statusHeader = header
        menu.addItem(.separator())

        let openMain = NSMenuItem(title: "打开 Treemoir", action: #selector(openMainWindow), keyEquivalent: "")
        openMain.target = self
        menu.addItem(openMain)

        let welcome = NSMenuItem(title: "重新打开欢迎向导…", action: #selector(openWelcomeWizard), keyEquivalent: "")
        welcome.target = self
        menu.addItem(welcome)

        let selfCheck = NSMenuItem(title: "运行自检…", action: #selector(runSelfCheck), keyEquivalent: "")
        selfCheck.target = self
        menu.addItem(selfCheck)
        menu.addItem(.separator())

        let quit = NSMenuItem(title: "退出 Treemoir", action: #selector(quitApp), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)

        item.menu = menu
        statusItem = item
        statusMenu = menu
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        guard menu === statusMenu, let app = appState else { return }
        statusHeader?.title = "Treemoir · \(app.connection.label)"
    }

    @objc private func openMainWindow() {
        appState?.openMainWindow()
    }

    @objc private func openWelcomeWizard() {
        appState?.openWelcome(step: nil)
    }

    @objc private func runSelfCheck() {
        appState?.runSelfCheck()
    }

    @objc private func quitApp() {
        NSApp.terminate(nil)
    }
}

extension AppearanceMode {
    static func initial() -> AppearanceMode {
        let env = ProcessInfo.processInfo.environment
        if let raw = env["TREEMOIR_APPEARANCE"], let mode = AppearanceMode(rawValue: raw) {
            return mode
        }
        if let saved = UserDefaults.standard.string(forKey: "treemoir.appearance"),
           let mode = AppearanceMode(rawValue: saved) {
            return mode
        }
        return .system
    }
}

// MARK: - Root view

struct RootView: View {
    @EnvironmentObject private var app: AppState
    @Environment(\.openWindow) private var openWindow
    @State private var keyMonitor: Any?

    var body: some View {
        ZStack {
            HStack(spacing: 0) {
                SidebarView()
                Rectangle()
                    .fill(Palette.railBorder)
                    .frame(width: 1)
                ZStack {
                    content
                        .id(app.section)
                        .transition(Motion.reduce ? .identity : .opacity.combined(with: .offset(y: 4)))
                        .onAppear { Perf.end("page.switch") }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(Palette.bg)
                .animation(Motion.anim(.easeOut(duration: 0.18)), value: app.section)
            }
            AttachmentOverlayHost(model: app.attachments)
                .environmentObject(app)
                .zIndex(40)
            if app.showCommandPalette {
                CommandPaletteView()
                    .environmentObject(app)
                    .transition(.opacity)
                    .zIndex(50)
            }
            ToastHost(center: app.toastCenter)
                .zIndex(30)
        }
        .frame(minWidth: 960, minHeight: 620)
        .background(Palette.bg)
        .background(
            WindowAccessor { window in
                window.title = "Treemoir"
                window.identifier = NSUserInterfaceItemIdentifier("treemoir.main")
                if window.frameAutosaveName != "TreemoirMainWindow" {
                    window.setFrameAutosaveName("TreemoirMainWindow")
                }
            }
        )
        .onAppear {
            app.openMainAction = { openWindow(id: "main") }
            app.start()
            installKeyMonitor()
        }
        .onChange(of: app.section) { _, newValue in
            Perf.begin("page.switch")
            Perf.count("page.switch.\(newValue.rawValue)")
        }
        .onDisappear {
            if let monitor = keyMonitor {
                NSEvent.removeMonitor(monitor)
                keyMonitor = nil
            }
        }
    }

    @ViewBuilder
    private var content: some View {
        switch app.section {
        case .search:
            SearchView(model: app.search)
        case .push:
            PushView(model: app.push)
        case .people:
            PeopleView(model: app.people)
        case .settings:
            StatusSettingsView(model: app.status)
        }
    }

    private func installKeyMonitor() {
        guard keyMonitor == nil else { return }
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            MainActor.assumeIsolated {
                handleKey(event)
            }
        }
    }

    private func handleKey(_ event: NSEvent) -> NSEvent? {
        guard event.window?.identifier?.rawValue == "treemoir.main" else { return event }
        let editing = event.window?.firstResponder is NSTextView
        if app.attachments.isOpen {
            if event.keyCode == 53 { // Esc: leave Quick Look first, then close preview
                if app.attachments.quickLookVisible {
                    app.attachments.quickLookVisible = false
                } else {
                    app.attachments.close()
                }
                return nil
            }
            if event.keyCode == 49 && !editing { // Space toggles native Quick Look
                app.attachments.toggleQuickLook()
                return nil
            }
            if event.keyCode == 123 && !editing { app.attachments.prevImage(); return nil }
            if event.keyCode == 124 && !editing { app.attachments.nextImage(); return nil }
            return event
        }
        if app.showCommandPalette {
            if event.keyCode == 53 {
                app.showCommandPalette = false
                return nil
            }
            return event
        }
        if event.keyCode == 53 { // Esc
            if app.section == .search {
                app.escapeTrigger += 1
                return nil
            }
            return event
        }
        if event.charactersIgnoringModifiers == "/" &&
            event.modifierFlags.intersection([.command, .option, .control]).isEmpty &&
            !editing {
            app.focusSearch()
            return nil
        }
        return event
    }
}

// MARK: - Sidebar

struct SidebarView: View {
    @EnvironmentObject private var app: AppState
    @Environment(\.openSettings) private var openSettings

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            brandHeader
            VStack(spacing: 4) {
                ForEach(SidebarSection.allCases) { section in
                    SidebarRow(section: section, selected: app.section == section) {
                        app.section = section
                    }
                }
            }
            .padding(.horizontal, 12)
            .padding(.top, 10)

            Spacer(minLength: 12)

            VStack(spacing: 10) {
                Button {
                    app.showCommandPalette = true
                } label: {
                    HStack(spacing: 8) {
                        KbdHint(text: "⌘K")
                        Text("快捷命令")
                            .font(TypeScale.smallMedium)
                            .foregroundStyle(Palette.ink2)
                        Spacer(minLength: 0)
                        Image(systemName: "chevron.right")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(Palette.ink3)
                    }
                    .padding(.horizontal, 10)
                    .frame(height: 36)
                    .background(
                        RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                            .fill(Palette.surface)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                            .stroke(Palette.border, lineWidth: 1)
                    )
                }
                .buttonStyle(.plain)
                .accessibilityLabel("快捷命令，⌘K")

                HStack(spacing: 7) {
                    StatusDot(color: statusColor, pulsing: statusPulsing)
                    Text(app.connection.label)
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                        .lineLimit(1)
                        .truncationMode(.tail)
                        .help(connectionHelp)
                    Spacer(minLength: 2)
                    Button {
                        openSettings()
                    } label: {
                        Image(systemName: "gearshape")
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(Palette.ink3)
                            .frame(width: 24, height: 24)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help("设置（⌘,）")
                    .accessibilityLabel("打开设置")
                }
                .padding(.horizontal, 2)
            }
            .padding(.horizontal, 12)
            .padding(.bottom, 14)
        }
        .frame(width: Metrics.sidebarWidth)
        .frame(maxHeight: .infinity)
        .background(Palette.railBg)
    }

    private var statusColor: Color {
        switch app.connection {
        case .connecting: return Palette.warning
        case .connected: return Palette.success
        case .offline: return Palette.danger
        }
    }

    private var statusPulsing: Bool {
        if case .connecting = app.connection { return true }
        return false
    }

    private var connectionHelp: String {
        switch app.connection {
        case .connecting: return "正在连接本地记忆库"
        case .connected(let version): return "本地记忆库已连接\(version.isEmpty ? "" : "，后端版本 \(version)")"
        case .offline(let detail): return detail
        }
    }

    private var brandHeader: some View {
        Button {
            app.showAbout()
        } label: {
            HStack(spacing: 10) {
                if let img = BrandAssets.nsImage("logo-primary-128") {
                    Image(nsImage: img)
                        .resizable()
                        .interpolation(.high)
                        .frame(width: 34, height: 34)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text("Treemoir")
                        .font(.system(size: 17, weight: .semibold))
                        .foregroundStyle(Palette.ink)
                    Text("你的本地微信记忆库")
                        .font(.system(size: 10.5, weight: .regular))
                        .foregroundStyle(Palette.ink3)
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 14)
            .padding(.top, 18)
            .padding(.bottom, 12)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help("关于 Treemoir")
        .accessibilityLabel("Treemoir，你的本地微信记忆库")
    }
}

struct AttachmentOverlayHost: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: AttachmentPreviewModel

    var body: some View {
        if model.isOpen {
            AttachmentPreviewOverlay(model: model)
                .environmentObject(app)
        }
    }
}

struct ToastHost: View {
    @ObservedObject var center: ToastCenter

    var body: some View {
        if let toast = center.toast {
            VStack {
                Spacer()
                ToastView(message: toast.text, style: toast.style)
                    .padding(.bottom, 26)
            }
            .transition(Motion.reduce ? .identity : .opacity.combined(with: .offset(y: 4)))
            .allowsHitTesting(false)
        }
    }
}

struct SidebarRow: View {
    let section: SidebarSection
    let selected: Bool
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 10) {
                Image(systemName: section.icon)
                    .font(.system(size: 13.5, weight: .medium))
                    .frame(width: 18)
                    .foregroundStyle(selected ? Palette.accentInk : Palette.ink2)
                Text(section.title)
                    .font(.system(size: 13.5, weight: selected ? .semibold : .regular))
                    .foregroundStyle(selected ? Palette.accentInk : Palette.ink)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 11)
            .frame(height: 38)
            .background(
                RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                    .fill(selected ? Palette.selection : (hovering ? Palette.surface2.opacity(0.7) : Color.clear))
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .accessibilityLabel(section.accessibilityLabel)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

// MARK: - Window helper / commands

struct WindowAccessor: NSViewRepresentable {
    let onWindow: (NSWindow) -> Void

    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        DispatchQueue.main.async {
            if let window = view.window { onWindow(window) }
        }
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        DispatchQueue.main.async {
            if let window = nsView.window { onWindow(window) }
        }
    }
}

struct AppCommands: Commands {
    @ObservedObject var app: AppState

    var body: some Commands {
        CommandGroup(replacing: .appInfo) {
            Button("关于 Treemoir") { app.showAbout() }
        }
        CommandGroup(replacing: .newItem) {
            Button("打开欢迎向导…") { app.openWelcome(step: nil) }
            Button("运行自检…") { app.runSelfCheck() }
            Divider()
            Button("关闭窗口") { NSApp.keyWindow?.performClose(nil) }
                .keyboardShortcut("w", modifiers: .command)
        }
        CommandGroup(after: .pasteboard) {
            Divider()
            Button(app.section == .people ? "搜索人物" : "搜索聊天记录") {
                if app.section == .people {
                    app.peopleSearchTrigger += 1
                } else {
                    app.focusSearch()
                }
            }
                .keyboardShortcut("f", modifiers: .command)
        }
        CommandGroup(after: .sidebar) {
            Divider()
            ForEach(SidebarSection.allCases) { section in
                Button(section.title) { app.section = section }
            }
            Button("快捷命令…") { app.showCommandPalette = true }
                .keyboardShortcut("k", modifiers: .command)
            Divider()
            Button("浅色外观") { app.setAppearance(.light) }
            Button("深色外观") { app.setAppearance(.dark) }
            Button("跟随系统外观") { app.setAppearance(.system) }
        }
        CommandGroup(replacing: .help) {
            Button("重新打开欢迎向导…") { app.openWelcome(step: nil) }
            Button("运行自检…") { app.runSelfCheck() }
            Button("Treemoir 帮助") { app.section = .settings }
        }
    }
}

// MARK: - Command palette (⌘K)

struct PaletteCommand: Identifiable {
    let id: String
    let title: String
    let subtitle: String
    let icon: String
    var shortcut: String? = nil
    let action: () -> Void
}

struct CommandPaletteView: View {
    @EnvironmentObject private var app: AppState
    @State private var text = ""
    @State private var selectedIndex = 0
    @FocusState private var focused: Bool

    private var allCommands: [PaletteCommand] {
        var list: [PaletteCommand] = [
            PaletteCommand(id: "go-search", title: "前往 聊天检索", subtitle: "搜索聊天记录、文件和人物", icon: "magnifyingglass", shortcut: nil) {
                app.section = .search
                app.focusSearch()
            },
            PaletteCommand(id: "go-push", title: "前往 消息推送", subtitle: "推送任务、向导与运行记录", icon: "bell") {
                app.section = .push
            },
            PaletteCommand(id: "go-people", title: "前往 人物", subtitle: "人物库与人物详情", icon: "person.2") {
                app.section = .people
            },
            PaletteCommand(id: "go-settings", title: "前往 状态与设置", subtitle: "健康状态、日志与关于", icon: "gearshape") {
                app.section = .settings
            },
            PaletteCommand(id: "gallery", title: "打开附件图库", subtitle: "按会话浏览图片、视频与文件", icon: "photo.on.rectangle.angled") {
                app.section = .search
                app.search.closeContext()
                app.search.viewMode = .results
                let chatId = app.search.selectedChatId
                let chatName = app.search.selectedChatName
                app.gallery.open(chatId: chatId, chatName: chatName)
                app.search.viewMode = .gallery
            },
            PaletteCommand(id: "welcome", title: "重新打开欢迎向导…", subtitle: "四步检查这台 Mac", icon: "sparkles") {
                app.openWelcome(step: nil)
            },
            PaletteCommand(id: "selfcheck", title: "运行自检…", subtitle: "检查微信、权限、主密钥与组件", icon: "checkmark.shield") {
                app.runSelfCheck()
            },
            PaletteCommand(id: "theme-light", title: "外观：浅色", subtitle: "暖纸主题", icon: "sun.max") {
                app.setAppearance(.light)
                app.toast("已切换到浅色外观", style: .info)
            },
            PaletteCommand(id: "theme-dark", title: "外观：深色", subtitle: "暖夜主题", icon: "moon") {
                app.setAppearance(.dark)
                app.toast("已切换到深色外观", style: .info)
            },
            PaletteCommand(id: "theme-system", title: "外观：跟随系统", subtitle: "随 macOS 自动切换", icon: "circle.lefthalf.filled") {
                app.setAppearance(.system)
                app.toast("外观已跟随系统", style: .info)
            },
            PaletteCommand(id: "about", title: "关于 Treemoir", subtitle: "版本 3.0.0 (build 1)", icon: "info.circle") {
                app.showAbout()
            },
        ]
        let needle = text.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if !needle.isEmpty {
            list = list.filter { $0.title.lowercased().contains(needle) || $0.subtitle.lowercased().contains(needle) }
        }
        return list
    }

    var body: some View {
        ZStack(alignment: .top) {
            Palette.overlay
                .ignoresSafeArea()
                .onTapGesture { app.showCommandPalette = false }
            VStack(spacing: 0) {
                HStack(spacing: 9) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(Palette.ink3)
                    TextField("输入命令或页面名称…", text: $text)
                        .textFieldStyle(.plain)
                        .font(.system(size: 15))
                        .foregroundStyle(Palette.ink)
                        .focused($focused)
                        .onSubmit { runSelected() }
                        .onKeyPress(.downArrow) { moveSelection(1); return .handled }
                        .onKeyPress(.upArrow) { moveSelection(-1); return .handled }
                    KbdHint(text: "esc")
                }
                .padding(.horizontal, 14)
                .frame(height: 48)
                Rectangle().fill(Palette.border).frame(height: 1)
                if allCommands.isEmpty {
                    VStack(spacing: 6) {
                        Image(systemName: "magnifyingglass")
                            .font(.system(size: 20))
                            .foregroundStyle(Palette.ink3)
                        Text("没有找到匹配的命令").font(TypeScale.small).foregroundStyle(Palette.ink3)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 26)
                } else {
                    ScrollViewReader { proxy in
                        ScrollView {
                            LazyVStack(spacing: 2) {
                                ForEach(Array(allCommands.enumerated()), id: \.element.id) { index, cmd in
                                    Button {
                                        run(cmd)
                                    } label: {
                                        HStack(spacing: 10) {
                                            Image(systemName: cmd.icon)
                                                .font(.system(size: 13, weight: .medium))
                                                .foregroundStyle(index == selectedIndex ? Palette.accentInk : Palette.ink2)
                                                .frame(width: 20)
                                            VStack(alignment: .leading, spacing: 1) {
                                                Text(cmd.title)
                                                    .font(TypeScale.bodyMedium)
                                                    .foregroundStyle(Palette.ink)
                                                Text(cmd.subtitle)
                                                    .font(TypeScale.xs)
                                                    .foregroundStyle(Palette.ink3)
                                            }
                                            Spacer(minLength: 0)
                                            if let shortcut = cmd.shortcut { KbdHint(text: shortcut) }
                                            Image(systemName: "return")
                                                .font(.system(size: 10, weight: .medium))
                                                .foregroundStyle(Palette.ink3)
                                                .opacity(index == selectedIndex ? 0.85 : 0.18)
                                        }
                                        .padding(.horizontal, 10)
                                        .padding(.vertical, 8)
                                        .background(
                                            RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                                                .fill(index == selectedIndex ? Palette.surface2 : Color.clear)
                                        )
                                        .overlay(
                                            RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                                                .stroke(index == selectedIndex ? Palette.accentLine : Color.clear, lineWidth: 1)
                                        )
                                        .contentShape(Rectangle())
                                    }
                                    .buttonStyle(.plain)
                                    .id(cmd.id)
                                    .onHover { inside in
                                        if inside { selectedIndex = index }
                                    }
                                }
                            }
                            .padding(8)
                        }
                        .frame(maxHeight: 350)
                        .onChange(of: selectedIndex) { _, newValue in
                            let list = allCommands
                            if list.indices.contains(newValue) {
                                Motion.run(.easeOut(duration: 0.12)) { proxy.scrollTo(list[newValue].id, anchor: .center) }
                            }
                        }
                    }
                }
                Rectangle().fill(Palette.border).frame(height: 1)
                HStack(spacing: 12) {
                    Text("↑↓ 选择 · Enter 执行 · Esc 关闭").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    Spacer()
                    Text("搜索只在本机完成").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                .padding(.horizontal, 14)
                .frame(height: 32)
            }
            .frame(width: 560)
            .background(
                RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous)
                    .fill(Palette.surface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous)
                    .stroke(Palette.borderStrong, lineWidth: 1)
            )
            .shadow(color: Palette.shadowLg, radius: 28, x: 0, y: 12)
            .padding(.top, 86)
        }
        .onAppear {
            DispatchQueue.main.async { focused = true }
        }
        .onChange(of: text) { _, _ in
            selectedIndex = 0
        }
    }

    private func moveSelection(_ delta: Int) {
        let count = allCommands.count
        guard count > 0 else { return }
        selectedIndex = min(max(0, selectedIndex + delta), count - 1)
    }

    private func run(_ cmd: PaletteCommand) {
        app.showCommandPalette = false
        DispatchQueue.main.async { cmd.action() }
    }

    private func runSelected() {
        let list = allCommands
        guard !list.isEmpty else { return }
        let idx = min(max(0, selectedIndex), list.count - 1)
        run(list[idx])
    }
}
