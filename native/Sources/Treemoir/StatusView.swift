import AppKit
import SwiftUI

struct StatusSettingsView: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: StatusModel
    @ObservedObject private var dbg = DebugBus.shared

    @State private var showTechnical = false
    @State private var showMCP = false
    @State private var clearRecentConfirm = false

    private let themeOptions: [(mode: AppearanceMode, title: String, sub: String)] = [
        (.light, "浅色", "暖纸"),
        (.dark, "深色", "暖夜"),
        (.system, "跟随系统", "随 Mac 外观"),
    ]

    var body: some View {
        ScrollViewReader { proxy in
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                pageHeader
                statusCard.id("status")
                appearanceCard.id("appearance")
                privacyCard.id("privacy")
                pushCard.id("push")
                mcpCard.id("mcp")
                aboutCard.id("about")
            }
            .frame(maxWidth: 940, alignment: .leading)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 28)
            .padding(.top, 24)
            .padding(.bottom, 40)
        }
        .background(Palette.bg)
        .onAppear {
            model.startIfNeeded()
            let env = ProcessInfo.processInfo.environment
            if env["TREEMOIR_SETTINGS_EXPAND_TECH"] == "1" { showTechnical = true }
            if env["TREEMOIR_SETTINGS_EXPAND_MCP"] == "1" { showMCP = true }
            if let anchor = env["TREEMOIR_SETTINGS_ANCHOR"], !anchor.isEmpty {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.9) {
                    withAnimation(nil) { proxy.scrollTo(anchor, anchor: .top) }
                }
            }
            applyDebugBus(proxy)
        }
        .onChange(of: dbg.revision) { _, _ in applyDebugBus(proxy) }
        }
        .onChange(of: model.actionMessage) { _, newValue in
            guard let text = newValue, !text.isEmpty else { return }
            app.toast(text, style: model.actionStyle)
            model.actionMessage = nil
        }
        .alert("清空最近回看？", isPresented: $clearRecentConfirm) {
            Button("清空", role: .destructive) {
                app.search.clearRecent()
                app.toast("已清空最近回看", style: .ok)
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("只会清掉这台 Mac 首页记住的搜索词，不会影响聊天记录。")
        }
    }

    private func applyDebugBus(_ proxy: ScrollViewProxy) {
        showTechnical = dbg.settingsTech
        showMCP = dbg.settingsMCP
        let anchor = dbg.settingsAnchor
        guard !anchor.isEmpty else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) {
            withAnimation(nil) { proxy.scrollTo(anchor, anchor: .top) }
        }
    }

    // MARK: Header

    private var pageHeader: some View {
        HStack(alignment: .center, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text("状态与设置")
                    .font(.system(size: 26, weight: .semibold))
                    .foregroundStyle(Palette.ink)
                Text("运行状态、外观、隐私、推送和给 AI 助手用的配置，都在这里。")
                    .font(TypeScale.small)
                    .foregroundStyle(Palette.ink2)
            }
            Spacer()
            if let updated = model.status?.updatedAt, !updated.isEmpty {
                Text("更新于 \(PushFormat.friendlyTimeText(updated))")
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
            }
            Button(model.loading ? "刷新中…" : "刷新状态") {
                Task {
                    if !app.connection.isConnected { await app.refreshConnection() }
                    await model.refresh(silent: true)
                    if model.error == nil { app.toast("状态已刷新", style: .ok) }
                }
            }
            .buttonStyle(GhostButtonStyle(size: .small))
            .disabled(model.loading)
            .accessibilityLabel("刷新状态")
        }
    }

    // MARK: Status card

    private var statusCard: some View {
        SettingsCard(title: "运行状态") {
            if let err = model.error, model.status == nil {
                InfoBanner(kind: .danger, title: "状态没读出来", message: err,
                           actionTitle: "重试", action: {
                    Task {
                        if !app.connection.isConnected { await app.refreshConnection() }
                        await model.refresh(silent: true)
                    }
                })
            } else {
                VStack(spacing: 7) {
                    statusRow("本机服务", model.serviceStatusText, tone: model.serviceStatusText == "运行中" ? .ok : .bad)
                    statusRow("新消息同步", model.syncStatusText, tone: model.syncStatusText.contains("运行") || model.syncStatusText == "已是最新" || model.syncStatusText.contains("正在同步") ? .ok : .warn)
                    statusRow("微信", model.wechatStatusText, tone: model.wechatStatusText.contains("已验证") ? .ok : .warn)
                    statusRow("聊天记录", model.indexStatusText, tone: (model.status?.index?.messagesTotal ?? 0) > 0 ? .ok : .warn)
                    statusRow("智能搜索", model.coverageText, tone: (model.status?.index?.coveragePct ?? 0) >= 50 ? .ok : .warn)
                    if let media = model.mediaProgressText {
                        statusRow("图片与文件", media, tone: .warn)
                    }
                    statusRow("定时推送", model.pushStatusText, tone: model.pushStatusText.contains("正常") ? .ok : .bad)
                    statusRow("最近错误", model.recentErrorText, tone: model.recentErrorText == "暂无错误" ? .ok : .warn)
                }
                Divider().overlay(Palette.border).padding(.vertical, 4)
                VStack(spacing: 6) {
                    if model.loadedOnce && model.healthChecks.isEmpty {
                        Text("检查结果暂时没读出来，请稍后点“重新检查”。")
                            .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    ForEach(model.healthChecks) { check in
                        healthRow(check)
                    }
                }
                FlowLayout(spacing: 8) {
                    Button(model.rechecking ? "正在检查…" : "重新检查") {
                        Task {
                            if !app.connection.isConnected {
                                await app.refreshConnection()
                            }
                            if app.connection.isConnected {
                                await model.recheck()
                            } else {
                                await model.refresh(silent: true)
                            }
                        }
                    }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    .disabled(model.rechecking)
                    .accessibilityLabel("重新检查运行状态")
                    Button("查看运行日志") {
                        Task { await model.openFolder("logs") }
                    }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    Button("打开数据文件夹") {
                        Task { await model.openFolder("data") }
                    }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    Button("复制诊断信息") { model.copyDiagnostics() }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .accessibilityLabel("复制诊断信息，不含聊天正文")
                    Button("打开欢迎向导与自检") {
                        app.openWelcome(step: .check)
                        app.welcome.recheck()
                    }
                    .buttonStyle(GhostButtonStyle(size: .small))
                }
                .padding(.top, 4)
                DisclosureGroup(isExpanded: $showTechnical) {
                    Text(model.technicalDetailsText)
                        .font(TypeScale.monoSmall)
                        .foregroundStyle(Palette.ink2)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(10)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
                        .padding(.top, 6)
                } label: {
                    Text("技术详情（排查问题时用）")
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.accentInk)
                }
                .padding(.top, 2)
            }
        }
    }

    private enum Tone { case ok, warn, bad }

    private func toneColor(_ tone: Tone) -> Color {
        switch tone {
        case .ok: return Palette.success
        case .warn: return Palette.warning
        case .bad: return Palette.danger
        }
    }

    private func statusRow(_ label: String, _ value: String, tone: Tone) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(label)
                .font(TypeScale.small)
                .foregroundStyle(Palette.ink3)
                .frame(width: 84, alignment: .leading)
            StatusDot(color: toneColor(tone))
                .padding(.top, 1)
            Text(value)
                .font(TypeScale.smallMedium)
                .foregroundStyle(tone == .ok ? Palette.ink : toneColor(tone))
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
    }

    private func healthRow(_ check: WelcomeCheck) -> some View {
        let status = check.status ?? "skip"
        let (label, color, icon): (String, Color, String) = {
            switch status {
            case "ok": return ("已就绪", Palette.success, "checkmark.circle.fill")
            case "action": return ("需处理", Palette.warning, "exclamationmark.triangle.fill")
            default: return ("可跳过", Palette.ink3, "minus.circle")
            }
        }()
        return HStack(alignment: .top, spacing: 9) {
            Image(systemName: icon)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(color)
                .frame(width: 18)
                .padding(.top, 1)
            VStack(alignment: .leading, spacing: 2) {
                Text("\(check.title ?? "") · \(check.displayLabel)")
                    .font(TypeScale.smallMedium)
                    .foregroundStyle(Palette.ink)
                    .fixedSize(horizontal: false, vertical: true)
                if let detail = check.detail, !detail.isEmpty {
                    Text(detail)
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 6)
            if check.action == "open_permission" {
                Button("去系统设置开启") {
                    Task {
                        await model.openPermission()
                        await model.recheck()
                    }
                }
                .buttonStyle(GhostButtonStyle(size: .small))
            } else if check.action == "import_key" {
                Button("查看导入步骤") {
                    app.openWelcome(step: .check)
                    app.welcome.recheck()
                }
                .buttonStyle(GhostButtonStyle(size: .small))
            }
            TagBadge(text: label, style: status == "ok" ? .success : (status == "action" ? .warning : .neutral))
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
    }

    // MARK: Appearance

    private var appearanceCard: some View {
        SettingsCard(title: "外观") {
            Text("选一个看着舒服的。跟随系统时，Mac 切换浅色 / 深色外观，这里也会跟着变。")
                .font(TypeScale.small).foregroundStyle(Palette.ink2)
            HStack(spacing: 10) {
                ForEach(themeOptions, id: \.title) { opt in
                    let active = app.appearance == opt.mode
                    Button {
                        app.setAppearance(opt.mode)
                    } label: {
                        VStack(alignment: .leading, spacing: 7) {
                            ThemeSwatch(mode: opt.mode)
                            HStack(spacing: 6) {
                                Text(opt.title).font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                                Text(opt.sub).font(TypeScale.xs).foregroundStyle(Palette.ink3)
                            }
                        }
                        .padding(10)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(active ? Palette.accentSoft.opacity(0.65) : Palette.surface2))
                        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(active ? Palette.accent : Palette.border, lineWidth: active ? 1.8 : 1))
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("外观：\(opt.title)，\(opt.sub)")
                    .accessibilityAddTraits(active ? .isSelected : [])
                }
            }
            Text("开启了 macOS「减弱动态效果」时，界面会减少过渡动画。")
                .font(TypeScale.xs).foregroundStyle(Palette.ink3)
        }
    }

    // MARK: Privacy

    private var privacyCard: some View {
        SettingsCard(title: "搜索与隐私") {
            InfoBanner(kind: .info, title: nil,
                       message: "索引与搜索在本机完成；消息推送摘要与人物故事会发送给你自己配置的 AI 服务，手机通知经你填写的服务器发送。")
            VStack(spacing: 10) {
                HStack(alignment: .center, spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("在首页显示「最近回看」").font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                        Text("只保存在这台 Mac 上，不会上传").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    }
                    Spacer()
                    Toggle("", isOn: Binding(
                        get: { app.search.recentEnabled },
                        set: { newValue in
                            if newValue { app.search.enableRecent() } else { app.search.disableRecent() }
                            app.toast(newValue ? "已打开最近回看" : "已关闭最近回看", style: .ok)
                        }
                    ))
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .tint(Palette.accent)
                    .accessibilityLabel("在首页显示最近回看")
                }
                Divider().overlay(Palette.border)
                HStack(alignment: .center, spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("清空「最近回看」").font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                        Text("清掉首页看过的搜索词记录（当前 \(app.search.recentSearches.count) 条）").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    }
                    Spacer()
                    Button("清空") { clearRecentConfirm = true }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .disabled(app.search.recentSearches.isEmpty)
                }
                Divider().overlay(Palette.border)
                HStack(alignment: .center, spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("数据文件夹").font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                        Text(app.api.homePathDisplay).font(TypeScale.xs).foregroundStyle(Palette.ink3).lineLimit(1).truncationMode(.middle)
                        if let compat = app.api.homeCompatLabel {
                            Text(compat).font(TypeScale.xs).foregroundStyle(Palette.warning)
                        }
                    }
                    Spacer()
                    Button("在访达中显示") {
                        Task { await model.openFolder("data") }
                    }
                    .buttonStyle(GhostButtonStyle(size: .small))
                }
            }
            .padding(12)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
            Text("聊天记录和附件只读；Treemoir 不会改动微信里的聊天，也不会替你发消息。搜索和索引都在本机完成。")
                .font(TypeScale.xs).foregroundStyle(Palette.ink3)
        }
    }

    // MARK: Push summary

    private var pushCard: some View {
        let tasks = model.push?.tasks ?? []
        let enabled = tasks.filter { $0.enabled == true }.count
        let llms = model.push?.llmProfiles?.count ?? 0
        let barks = model.push?.barkProfiles?.count ?? 0
        let worker = model.push?.worker
        let next = tasks.filter { $0.enabled == true && !(($0.nextRunText ?? "").isEmpty) }.map { $0.nextRunText ?? "" }.sorted().first
        return SettingsCard(title: "消息推送") {
            VStack(spacing: 8) {
                simpleRow("推送服务", (worker?.running == true) ? "运行中" : "已停止", tone: (worker?.running == true) ? .ok : .bad)
                simpleRow("下次推送", next.map { PushFormat.friendlyTime($0) } ?? "暂无任务", tone: next == nil ? .ok : .ok)
                simpleRow("启用中的任务", "\(enabled) 个（共 \(tasks.count) 个任务）", tone: .ok)
                simpleRow("AI 模型 / 手机通知", "\(llms) 个 AI 模型 / \(barks) 个手机通知", tone: .ok)
            }
            Text("推送摘要会经你配置的 AI 模型生成，再通过你填写的 Bark 服务发到手机。密钥和设备码保存在这台 Mac 的钥匙串里。")
                .font(TypeScale.xs).foregroundStyle(Palette.ink3)
            FlowLayout(spacing: 8) {
                Button("管理推送任务") { app.openPush(tab: .tasks) }.buttonStyle(GhostButtonStyle(size: .small))
                Button("AI 模型") { app.openPush(tab: .llm) }.buttonStyle(GhostButtonStyle(size: .small))
                Button("手机通知") { app.openPush(tab: .bark) }.buttonStyle(GhostButtonStyle(size: .small))
                Button("运行记录") { app.openPush(tab: .history) }.buttonStyle(GhostButtonStyle(size: .small))
            }
        }
    }

    private func simpleRow(_ label: String, _ value: String, tone: Tone) -> some View {
        HStack(spacing: 8) {
            Text(label).font(TypeScale.small).foregroundStyle(Palette.ink3).frame(width: 130, alignment: .leading)
            Text(value).font(TypeScale.smallMedium).foregroundStyle(tone == .ok ? Palette.ink : toneColor(tone))
            Spacer(minLength: 0)
        }
    }

    // MARK: MCP

    private var mcpCard: some View {
        SettingsCard(title: "给 AI 助手用（MCP）") {
            Text("让 Claude、Codex 等支持 MCP 的 AI 助手，安全、只读地查询这座本地索引。把下面的配置复制到 AI 助手的 MCP 设置里即可；它只能读，不能改聊天，也不能发消息。")
                .font(TypeScale.small).foregroundStyle(Palette.ink2).fixedSize(horizontal: false, vertical: true)
            FlowLayout(spacing: 8) {
                Button("复制 MCP 配置") { model.copyMCPConfig() }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                    .accessibilityLabel("复制 MCP 配置到剪贴板")
            }
            DisclosureGroup(isExpanded: $showMCP) {
                ScrollView(.horizontal, showsIndicators: true) {
                    Text(model.mcpConfigJSON)
                        .font(TypeScale.monoSmall)
                        .foregroundStyle(Palette.ink)
                        .textSelection(.enabled)
                        .padding(10)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
                .padding(.top, 4)
            } label: {
                Text("查看配置内容").font(TypeScale.xs).foregroundStyle(Palette.accentInk)
            }
            Text("说明：command 指向 Treemoir 自带的只读 MCP 入口（工具名保持 wechat_* 兼容）；它不需要联网账号，也不会把你的聊天记录发到外面。配置里的路径只在这台 Mac 上有效。")
                .font(TypeScale.xs).foregroundStyle(Palette.ink3).fixedSize(horizontal: false, vertical: true)
        }
    }

    // MARK: About

    private var aboutCard: some View {
        SettingsCard(title: "日志与关于") {
            HStack(spacing: 12) {
                if let img = BrandAssets.nsImage("logo-primary-128") {
                    Image(nsImage: img).resizable().interpolation(.high).frame(width: 42, height: 42)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text("Treemoir · 你的本地微信记忆库").font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                    Text("版本 3.0.0 (build 1) · Every chat leaves a ring.").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                Spacer()
            }
            Text("把你 Mac 上的微信聊天整理成一座私人记忆库：想不起原话的约定、翻不到的报价单、很久没联系的人，都能按原文、按意思、按人找回来。索引与搜索都在本机完成；只有你主动开启消息推送或人物故事时，相关摘录才会发给你配置的 AI 服务。")
                .font(TypeScale.small).foregroundStyle(Palette.ink2).fixedSize(horizontal: false, vertical: true)
            VStack(spacing: 8) {
                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("运行日志").font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                        Text((model.status?.logsDir ?? "—").replacingOccurrences(of: NSHomeDirectory(), with: "~"))
                            .font(TypeScale.xs).foregroundStyle(Palette.ink3).lineLimit(1).truncationMode(.middle)
                    }
                    Spacer()
                    Button("查看运行日志") { Task { await model.openFolder("logs") } }
                        .buttonStyle(GhostButtonStyle(size: .small))
                }
                Divider().overlay(Palette.border)
                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("检查更新").font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                        Text("自动更新还没做，现在装的就是最新版本。").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    }
                    Spacer()
                    Text("当前版本 3.0.0 (build 1)").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
            }
            .padding(12)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
            FlowLayout(spacing: 8) {
                Button("重新打开欢迎向导") { app.openWelcome(step: nil) }
                    .buttonStyle(GhostButtonStyle(size: .small))
                Button("运行自检") { app.runSelfCheck() }
                    .buttonStyle(GhostButtonStyle(size: .small))
                Button("关于 Treemoir") { app.showAbout() }
                    .buttonStyle(GhostButtonStyle(size: .small))
            }
            Text("你的数据保存在这台 Mac 上：索引、附件、人物档案和推送记录都在本机；AI 密钥和 Bark 设备码存在 macOS 钥匙串里。")
                .font(TypeScale.xs).foregroundStyle(Palette.ink3).fixedSize(horizontal: false, vertical: true)
        }
    }
}

// MARK: - Card / theme swatch

struct SettingsCard<Content: View>: View {
    let title: String
    @ViewBuilder let content: () -> Content

    var body: some View {
        VStack(alignment: .leading, spacing: 11) {
            Text(title).font(TypeScale.section).foregroundStyle(Palette.ink)
            content()
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).stroke(Palette.border, lineWidth: 1))
        .shadow(color: Palette.shadowSm, radius: 3, x: 0, y: 1)
    }
}

struct ThemeSwatch: View {
    let mode: AppearanceMode

    var body: some View {
        HStack(spacing: 4) {
            if mode == .light || mode == .system {
                VStack(spacing: 3) {
                    RoundedRectangle(cornerRadius: 2).fill(Color(nsColor: .hex(0xF6EFE2))).frame(height: 14)
                    RoundedRectangle(cornerRadius: 2).fill(Color(nsColor: .hex(0xFFFBF4))).frame(height: 14)
                        .overlay(RoundedRectangle(cornerRadius: 2).stroke(Color(nsColor: .hex(0xE8DCCB)), lineWidth: 0.5))
                }
            }
            if mode == .dark || mode == .system {
                VStack(spacing: 3) {
                    RoundedRectangle(cornerRadius: 2).fill(Color(nsColor: .hex(0x1F1714))).frame(height: 14)
                    RoundedRectangle(cornerRadius: 2).fill(Color(nsColor: .hex(0x2A201C))).frame(height: 14)
                        .overlay(RoundedRectangle(cornerRadius: 2).stroke(Color(nsColor: .hex(0x3F3028)), lineWidth: 0.5))
                }
            }
        }
        .frame(height: 34)
    }
}
