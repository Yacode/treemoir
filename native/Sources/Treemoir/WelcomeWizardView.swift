import AppKit
import SwiftUI

struct WelcomeWizardView: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var welcome: WelcomeModel
    @State private var actionMessage: String?
    @State private var debugApplied = false

    private var messagesTotal: Int { welcome.status?.index?.messagesTotal ?? 0 }
    private var stageCode: String { welcome.status?.stage?.code ?? "organizing" }

    var body: some View {
        VStack(spacing: 0) {
            header
            ScrollView {
                stepContent
                    .padding(28)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: Metrics.radiusXl, style: .continuous)
                            .fill(Palette.surface)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: Metrics.radiusXl, style: .continuous)
                            .stroke(Palette.border, lineWidth: 1)
                    )
                    .shadow(color: Palette.shadowSm, radius: 5, x: 0, y: 2)
                    .padding(.horizontal, 26)
                    .padding(.top, 14)
                    .padding(.bottom, 6)
            }
            footer
        }
        .frame(minWidth: 720, idealWidth: 780, minHeight: 600, idealHeight: 660)
        .background(Palette.bg)
        .onAppear {
            applyDebugStep()
            if !welcome.loaded {
                Task { await welcome.load() }
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.6) { applyDebugAction() }
        }
        .onChange(of: welcome.loaded) { _, loaded in
            if loaded {
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { applyDebugAction() }
            }
        }
    }

    // Debug hooks used only for reproducible validation/screenshots against a temp fixture home.
    private func applyDebugStep() {
        let env = ProcessInfo.processInfo.environment
        guard let raw = env["TREEMOIR_WELCOME_STEP"]?.lowercased(), !raw.isEmpty else { return }
        switch raw {
        case "1", "welcome": welcome.step = .welcome
        case "2", "check": welcome.step = .check
        case "3", "organize": welcome.step = .organize
        case "4", "done": welcome.step = .done
        default: break
        }
    }

    private func applyDebugAction() {
        guard !debugApplied, welcome.loaded else { return }
        let env = ProcessInfo.processInfo.environment
        guard let act = env["TREEMOIR_WELCOME_AUTO"]?.lowercased(), !act.isEmpty else { return }
        debugApplied = true
        switch act {
        case "finish": finish(skipped: false, goSearch: false)
        case "finish-search": finish(skipped: false, goSearch: true)
        case "skip": skipWizard()
        default: break
        }
    }

    // MARK: Header / footer

    private var header: some View {
        VStack(spacing: 12) {
            HStack(spacing: 10) {
                if let img = BrandAssets.nsImage("logo-primary-128") {
                    Image(nsImage: img)
                        .resizable()
                        .interpolation(.high)
                        .frame(width: 36, height: 36)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text("Treemoir")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(Palette.ink)
                    Text("你的本地微信记忆库")
                        .font(.system(size: 10.5))
                        .foregroundStyle(Palette.ink3)
                }
                Spacer()
                Text(welcome.step.title)
                    .font(TypeScale.smallMedium)
                    .foregroundStyle(Palette.accentInk)
                Text("\(welcome.step.rawValue + 1) / 4")
                    .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                    .foregroundStyle(Palette.ink3)
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Palette.surface3)
                    Capsule()
                        .fill(LinearGradient(colors: [Palette.accentBrand, Palette.honey],
                                             startPoint: .leading, endPoint: .trailing))
                        .frame(width: max(8, geo.size.width * CGFloat(welcome.step.rawValue + 1) / 4.0))
                }
            }
            .frame(height: 4)
        }
        .padding(.horizontal, 28)
        .padding(.top, 20)
        .padding(.bottom, 4)
    }

    @ViewBuilder
    private var footer: some View {
        HStack(spacing: 10) {
            if welcome.step == .welcome {
                Button("我先看看界面") { skipWizard() }
                    .buttonStyle(GhostButtonStyle(size: .regular))
                Spacer()
                Button("开始设置") {
                    actionMessage = nil
                    welcome.step = .check
                    if !welcome.loaded { Task { await welcome.load() } }
                }
                .buttonStyle(PrimaryButtonStyle(size: .regular))
            } else if welcome.step == .check {
                Button("上一步") {
                    actionMessage = nil
                    welcome.step = .welcome
                }
                .buttonStyle(GhostButtonStyle(size: .regular))
                Spacer()
                Button(welcome.rechecking ? "正在检查…" : "重新检查") { welcome.recheck() }
                    .buttonStyle(GhostButtonStyle(size: .regular))
                    .disabled(welcome.rechecking)
                Button("下一步") {
                    actionMessage = nil
                    welcome.step = .organize
                }
                .buttonStyle(PrimaryButtonStyle(size: .regular))
            } else if welcome.step == .organize {
                let blocked = stageCode != "organizing" && stageCode != "ready"
                let ready = stageCode == "ready"
                Button("上一步") {
                    actionMessage = nil
                    welcome.step = .check
                }
                .buttonStyle(GhostButtonStyle(size: .regular))
                Spacer()
                if !blocked {
                    Button(ready ? "先看看界面" : "后台继续，我先用着") {
                        finish(skipped: false, goSearch: true)
                    }
                    .buttonStyle(GhostButtonStyle(size: .regular))
                    .disabled(welcome.saving)
                    Button("下一步") {
                        actionMessage = nil
                        welcome.step = .done
                    }
                    .buttonStyle(PrimaryButtonStyle(size: .regular))
                } else if messagesTotal == 0 {
                    Button("先看看界面") { finish(skipped: false, goSearch: true) }
                        .buttonStyle(GhostButtonStyle(size: .regular))
                        .disabled(welcome.saving)
                }
            } else {
                let hasData = messagesTotal > 0
                Button("上一步") {
                    actionMessage = nil
                    welcome.step = .organize
                }
                .buttonStyle(GhostButtonStyle(size: .regular))
                Spacer()
                Button("复制 MCP 配置（给 AI 助手用）") { copyMCP() }
                    .buttonStyle(GhostButtonStyle(size: .regular))
                Button(welcome.saving ? "正在保存…" : (hasData ? "开始搜索" : "先看看界面")) {
                    finish(skipped: false, goSearch: true)
                }
                .buttonStyle(PrimaryButtonStyle(size: .regular))
                .disabled(welcome.saving)
            }
        }
        .padding(.horizontal, 28)
        .padding(.top, 12)
        .padding(.bottom, 18)
    }

    private func skipWizard() {
        Task {
            let ok = await welcome.complete(skipped: true)
            if ok {
                app.closeWelcome()
                app.section = .search
                app.toast("随时可以从菜单栏重新打开欢迎向导", style: .info)
            }
        }
    }

    private func finish(skipped: Bool, goSearch: Bool) {
        Task {
            let ok = await welcome.complete(skipped: skipped)
            if ok {
                app.closeWelcome()
                if goSearch {
                    app.section = .search
                    app.focusSearch()
                }
                app.toast(skipped ? "已跳过向导" : "欢迎设置完成，开始找吧", style: .ok)
            }
        }
    }

    private func copyMCP() {
        if let json = welcome.status?.mcp?.configJson, !json.isEmpty {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(json, forType: .string)
            actionMessage = "已复制 MCP 配置"
            app.toast("已复制 MCP 配置", style: .ok)
        } else if let cmd = welcome.status?.mcp?.command, !cmd.isEmpty {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(cmd, forType: .string)
            actionMessage = "已复制 MCP 命令"
            app.toast("已复制 MCP 命令", style: .ok)
        } else {
            actionMessage = "还没有可复制的 MCP 配置"
        }
    }

    // MARK: Step content

    @ViewBuilder
    private var stepContent: some View {
        switch welcome.step {
        case .welcome: welcomeStep
        case .check: checkStep
        case .organize: organizeStep
        case .done: doneStep
        }
    }

    private var errorBanner: some View {
        Group {
            if let error = welcome.errorText {
                InfoBanner(kind: .warning, title: "还没有读到检查结果",
                           message: error,
                           actionTitle: "重试", action: { Task { await welcome.load() } })
            }
        }
    }

    // MARK: Step 1 — 欢迎

    private var welcomeStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Treemoir · 年轮")
                .font(TypeScale.kicker)
                .tracking(0.5)
                .foregroundStyle(Palette.accentInk)
            Text("把聊过的日子，\n收进一座年轮")
                .font(.system(size: 30, weight: .semibold))
                .foregroundStyle(Palette.ink)
                .lineSpacing(5)
            Text("Treemoir 会整理这台 Mac 上的微信聊天，让你想找哪句话、哪份文件、哪个人时，都能找回来。")
                .font(.system(size: 14))
                .foregroundStyle(Palette.ink2)
                .fixedSize(horizontal: false, vertical: true)

            HStack {
                Spacer()
                ZStack {
                    ForEach(0..<4, id: \.self) { idx in
                        Circle()
                            .stroke(idx % 2 == 0 ? Palette.honey.opacity(0.65) : Palette.accent.opacity(0.32),
                                    lineWidth: idx == 3 ? 1.4 : 1.6)
                            .frame(width: 170 - CGFloat(idx) * 34, height: 170 - CGFloat(idx) * 34)
                    }
                    if let img = BrandAssets.nsImage("logo-primary-128") {
                        Image(nsImage: img)
                            .resizable()
                            .interpolation(.high)
                            .frame(width: 112, height: 112)
                    }
                }
                .frame(height: 180)
                Spacer()
            }
            .padding(.vertical, 4)

            Text("索引与搜索都在本机完成；只有你主动开启消息推送或人物印象时，相关摘录才会发送给你自己配置的 AI 服务，手机通知经你填写的服务器发送。")
                .font(TypeScale.xs)
                .foregroundStyle(Palette.ink3)
                .fixedSize(horizontal: false, vertical: true)
            Text("Every chat leaves a ring.")
                .font(.system(size: 12, weight: .medium, design: .serif))
                .foregroundStyle(Palette.accentInk)
                .padding(.top, 2)
        }
    }

    // MARK: Step 2 — 检查这台 Mac

    private var checkStep: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("检查这台 Mac")
                .font(TypeScale.kicker)
                .tracking(0.5)
                .foregroundStyle(Palette.accentInk)
            Text("只读你的微信，不动你的聊天")
                .font(.system(size: 25, weight: .semibold))
                .foregroundStyle(Palette.ink)
            Text("先确认下面几项。每一项都来自这台 Mac 的真实检查；需要处理的，照着提示做就好。")
                .font(.system(size: 13.5))
                .foregroundStyle(Palette.ink2)
                .fixedSize(horizontal: false, vertical: true)

            errorBanner

            if welcome.loading && welcome.status == nil {
                HStack(spacing: 9) {
                    ProgressView().controlSize(.small)
                    Text("正在检查这台 Mac…").font(TypeScale.small).foregroundStyle(Palette.ink3)
                }
                .padding(.vertical, 18)
            } else if let status = welcome.status {
                permissionBanner(status)
                cleanBanner(status)

                VStack(spacing: 0) {
                    ForEach(status.checks ?? []) { check in
                        checkRow(check)
                        if check.id != (status.checks ?? []).last?.id {
                            Rectangle().fill(Palette.border).frame(height: 1)
                        }
                    }
                }
                .background(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).fill(Palette.surface2))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).stroke(Palette.border, lineWidth: 1))

                if status.key?.status == "missing" || (status.checks ?? []).contains(where: { $0.id == "key" && $0.status == "action" }) {
                    keyHelp(status)
                }

                Text("索引与搜索都在本机完成；只有你主动开启消息推送或人物印象时，相关摘录才会发送给你自己配置的 AI 服务，手机通知经你填写的服务器发送。")
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
                    .fixedSize(horizontal: false, vertical: true)
            } else if welcome.errorText == nil {
                HStack(spacing: 9) {
                    ProgressView().controlSize(.small)
                    Text("正在检查这台 Mac…").font(TypeScale.small).foregroundStyle(Palette.ink3)
                }
            }
        }
    }

    @ViewBuilder
    private func permissionBanner(_ status: WelcomeStatus) -> some View {
        let perm = (status.checks ?? []).first(where: { $0.id == "permission" })
        if status.permission?.tccDenied == true || perm?.action == "open_permission" {
            VStack(alignment: .leading, spacing: 9) {
                HStack(alignment: .top, spacing: 9) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .foregroundStyle(Palette.danger)
                    VStack(alignment: .leading, spacing: 3) {
                        Text("还没有读到微信的聊天文件")
                            .font(TypeScale.bodySemibold)
                            .foregroundStyle(Palette.ink)
                        Text("需要打开“完全磁盘访问权限”，Treemoir 才读得到它们。已有数据不会受影响；暂时不开启的话，下一步会停在这里，随时可以回来继续。")
                            .font(TypeScale.small)
                            .foregroundStyle(Palette.ink2)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                HStack(spacing: 8) {
                    Button("去系统设置开启") { openPermission() }
                        .buttonStyle(PrimaryButtonStyle(size: .small))
                    Button(welcome.rechecking ? "正在检查…" : "重新检查") { welcome.recheck() }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .disabled(welcome.rechecking)
                }
            }
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).fill(Palette.dangerSoft))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).stroke(Palette.danger.opacity(0.25), lineWidth: 1))
        }
    }

    @ViewBuilder
    private func cleanBanner(_ status: WelcomeStatus) -> some View {
        if status.wechat?.detected == false {
            InfoBanner(kind: .warning,
                       title: "还没检测到可用的微信",
                       message: status.wechat?.message?.isEmpty == false ? (status.wechat?.message ?? "") : "请确认已安装并登录微信；装好后点“重新检查”。",
                       actionTitle: welcome.rechecking ? "检查中…" : "重新检查",
                       action: { welcome.recheck() })
        } else if status.wechat?.supported == false {
            InfoBanner(kind: .warning,
                       title: "微信 \(status.wechat?.version ?? "") · 尚未验证",
                       message: (status.wechat?.message ?? "") + " 当前版本未验证，自动同步会暂停；已有记录仍可按原文搜索。可以更新 Treemoir 或手动导入密钥。")
        }
    }

    private func checkRow(_ check: WelcomeCheck) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: iconForStatus(check.status))
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(colorForStatus(check.status))
                .frame(width: 20)
                .padding(.top, 1)
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(check.title ?? "")
                        .font(TypeScale.bodySemibold)
                        .foregroundStyle(Palette.ink)
                    Text(check.displayLabel)
                        .font(TypeScale.small)
                        .foregroundStyle(Palette.ink2)
                        .lineLimit(2)
                }
                if let detail = check.detail, !detail.isEmpty {
                    Text(detail)
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 4)
            if check.action == "open_permission" {
                Button("去系统设置开启") { openPermission() }
                    .buttonStyle(GhostButtonStyle(size: .small))
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
    }

    private func iconForStatus(_ status: String?) -> String {
        switch status {
        case "ok": return "checkmark.circle.fill"
        case "action": return "exclamationmark.triangle.fill"
        default: return "minus.circle"
        }
    }

    private func colorForStatus(_ status: String?) -> Color {
        switch status {
        case "ok": return Palette.success
        case "action": return Palette.warning
        default: return Palette.ink3
        }
    }

    private func keyHelp(_ status: WelcomeStatus) -> some View {
        let cmd = status.key?.importCmd ?? ""
        return VStack(alignment: .leading, spacing: 8) {
            Text("导入主密钥")
                .font(TypeScale.bodySemibold)
                .foregroundStyle(Palette.ink)
            Text("读取新消息需要主密钥。在这台 Mac 的“终端”里运行下面这条命令，按提示输入 64 位微信主密钥（输入不回显，不会显示在屏幕上）。导入后回到这里点“重新检查”。密钥只写入系统钥匙串；没有密钥也可以先用已有索引。")
                .font(TypeScale.xs)
                .foregroundStyle(Palette.ink2)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                Text(cmd.isEmpty ? "wechat-index-key-import" : cmd)
                    .font(TypeScale.monoSmall)
                    .foregroundStyle(Palette.ink)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .textSelection(.enabled)
                Spacer(minLength: 4)
                Button("复制命令") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(cmd, forType: .string)
                    actionMessage = "已复制导入命令"
                    app.toast("已复制导入命令", style: .ok)
                }
                .buttonStyle(GhostButtonStyle(size: .small))
            }
            .padding(.horizontal, 10)
            .frame(height: 36)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
            Text("从旧 Mac 迁移：在新 Mac 上安装并登录微信后，用旧 Mac 上的密钥重新导入；钥匙串条目不会随安装包自动搬过来。")
                .font(TypeScale.xs)
                .foregroundStyle(Palette.ink3)
                .fixedSize(horizontal: false, vertical: true)
            Button(welcome.rechecking ? "正在检查…" : "已导入，重新检查") { welcome.recheck() }
                .buttonStyle(PrimaryButtonStyle(size: .small))
                .disabled(welcome.rechecking)
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).fill(Palette.surface2))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).stroke(Palette.border, lineWidth: 1))
    }

    private func openPermission() {
        Task {
            do {
                let res = try await app.api.welcomeOpenPermission()
                if let msg = res.message, !msg.isEmpty { app.toast(msg, style: res.ok == true ? .info : .error) }
            } catch {
                app.toast("没能打开系统设置，请手动到 系统设置 → 隐私与安全性 → 完全磁盘访问权限 里开启", style: .error)
            }
        }
    }

    // MARK: Step 3 — 整理

    private var organizeStep: some View {
        let status = welcome.status
        let index = status?.index
        let stage = status?.stage
        let code = stage?.code ?? "organizing"
        let title: String = {
            switch code {
            case "ready": return "聊天记录已经整理好了"
            case "blocked": return stage?.label ?? "整理暂时被拦住了"
            case "waiting_wechat": return stage?.label ?? "还没找到微信账号"
            default: return "正在整理你的聊天记录"
            }
        }()
        return VStack(alignment: .leading, spacing: 14) {
            Text("整理聊天记录")
                .font(TypeScale.kicker)
                .tracking(0.5)
                .foregroundStyle(Palette.accentInk)
            Text(title)
                .font(.system(size: 24, weight: .semibold))
                .foregroundStyle(Palette.ink)
            Text(stage?.detail ?? "第一次会久一点，通常几分钟。可以先去忙别的，不用守着这个窗口；整理会在后台继续。")
                .font(.system(size: 13.5))
                .foregroundStyle(Palette.ink2)
                .fixedSize(horizontal: false, vertical: true)

            errorBanner

            if code == "blocked" || code == "waiting_wechat" {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(alignment: .top, spacing: 9) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .foregroundStyle(Palette.danger)
                        VStack(alignment: .leading, spacing: 3) {
                            Text(stage?.label ?? "还没有读到微信的聊天文件")
                                .font(TypeScale.bodySemibold)
                                .foregroundStyle(Palette.ink)
                            Text(stage?.detail ?? "需要打开“完全磁盘访问权限”，Treemoir 才读得到它们。已有数据不会受影响。")
                                .font(TypeScale.small)
                                .foregroundStyle(Palette.ink2)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    HStack(spacing: 8) {
                        if stage?.action == "open_permission" {
                            Button("去系统设置开启") { openPermission() }
                                .buttonStyle(PrimaryButtonStyle(size: .small))
                        }
                        Button(welcome.rechecking ? "正在检查…" : "重新检查") { welcome.recheck() }
                            .buttonStyle(GhostButtonStyle(size: .small))
                            .disabled(welcome.rechecking)
                    }
                }
                .padding(12)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.warningSoft))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.warning.opacity(0.25), lineWidth: 1))
            }

            progressSection(index: index, code: code)

            LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10),
                                GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], spacing: 10) {
                statCard(label: "已收好", value: index?.messagesTotal.map { Fmt.number($0) } ?? "—", caption: "条聊天记录")
                statCard(label: "智能搜索覆盖", value: index?.coveragePct.map { "\(Int($0.rounded()))%" } ?? "—", caption: "其余可按原文找到")
                statCard(label: "会话", value: index?.chatCount.map { Fmt.number($0) } ?? "—", caption: "个有记录的会话")
                statCard(label: "待整理", value: index?.pending.map { Fmt.number($0) } ?? "—", caption: "条新消息")
            }

            taskList(status)

            Text(organizeNote(code: code))
                .font(TypeScale.xs)
                .foregroundStyle(Palette.ink3)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func organizeNote(code: String) -> String {
        if code != "organizing" && code != "ready" {
            return "整理还没开始。按上面的提示处理好后，再回到这里；也可以先去看看界面。"
        }
        if code == "organizing" {
            return "可以关掉这个窗口，整理会在后台继续；随时回到 状态与设置 看进度。"
        }
        return "以后有新消息会自动跟进；随时回到 状态与设置 看进度。"
    }

    private func progressSection(index: WelcomeIndex?, code: String) -> some View {
        let pct: CGFloat = {
            if code == "ready" { return 1.0 }
            if let c = index?.coveragePct, c > 0 {
                return min(1.0, max(0.04, CGFloat(c / 100.0)))
            }
            return 0.04
        }()
        return VStack(alignment: .leading, spacing: 5) {
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Palette.surface3)
                    Capsule()
                        .fill(LinearGradient(colors: [Palette.accentBrand, Palette.honey],
                                             startPoint: .leading, endPoint: .trailing))
                        .frame(width: max(8, geo.size.width * pct))
                }
            }
            .frame(height: 8)
            Text(code == "ready" ? "整理完成" : (index?.coveragePct.map { "智能搜索覆盖 \(Int($0.rounded()))%" } ?? "准备就绪"))
                .font(TypeScale.xs)
                .foregroundStyle(Palette.ink3)
        }
    }

    private func statCard(label: String, value: String, caption: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(label).font(TypeScale.xs).foregroundStyle(Palette.ink3)
            Text(value)
                .font(.system(size: 18, weight: .semibold))
                .foregroundStyle(Palette.ink)
                .lineLimit(1)
                .minimumScaleFactor(0.7)
            Text(caption).font(.system(size: 10.5)).foregroundStyle(Palette.ink3).lineLimit(1)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
    }

    private func taskList(_ status: WelcomeStatus?) -> some View {
        let index = status?.index
        let messages = index?.messagesTotal ?? 0
        let accounts = status?.setup?.accounts ?? []
        let mediaPhase = index?.mediaPhase ?? ""
        let ocrDone = index?.mediaOcrDone ?? 0
        let ocrTotal = index?.mediaOcrTotal ?? 0
        let rows: [(String, String, String)] = [
            ("找到微信账号", accounts.isEmpty ? "等待检测账号" : "已检测到 \(accounts.count) 个账号", accounts.isEmpty ? "clock" : "check"),
            ("读取聊天记录和文件", messages > 0 ? "已收好 \(Fmt.number(messages)) 条消息" : "等待读取微信聊天记录", messages > 0 ? "check" : "clock"),
            ("建立搜索索引", messages > 0 ? "可按原文与意思搜索" : "还没有可搜索的记录", messages > 0 ? "check" : "clock"),
            ("识别图片里的文字", mediaPhase == "done" ? "图片文字识别已完成" : (ocrTotal > 0 ? "已识别 \(Fmt.number(ocrDone)) / \(Fmt.number(ocrTotal))" : "整理时会自动识别"), mediaPhase == "done" ? "check" : "clock"),
        ]
        return VStack(spacing: 0) {
            ForEach(Array(rows.enumerated()), id: \.offset) { idx, row in
                HStack(spacing: 9) {
                    Image(systemName: row.2 == "check" ? "checkmark.circle.fill" : "clock")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(row.2 == "check" ? Palette.success : Palette.ink3)
                        .frame(width: 18)
                    Text(row.0).font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                    Spacer()
                    Text(row.1).font(TypeScale.xs).foregroundStyle(Palette.ink3).lineLimit(1)
                }
                .padding(.horizontal, 12)
                .frame(height: 34)
                if idx < rows.count - 1 {
                    Rectangle().fill(Palette.border).frame(height: 1)
                }
            }
        }
        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
    }

    // MARK: Step 4 — 完成

    private var doneStep: some View {
        let status = welcome.status
        let index = status?.index
        let messages = index?.messagesTotal ?? 0
        let chats = index?.chatCount ?? 0
        let people = index?.peopleCount ?? 0
        let doneSummary: String = {
            if messages > 0 {
                return "已收好 \(Fmt.number(messages)) 条聊天记录、\(Fmt.number(chats)) 个会话、\(Fmt.number(people)) 位聊过的人。以后有新消息会自动跟进。"
            }
            if status?.stage?.code == "organizing" {
                return "聊天记录还在整理中，可以先看看界面；整理会在后台继续，也可以稍后回到“状态与设置”查看进度。"
            }
            return "还没有收好聊天记录。可以先看看界面，稍后在“状态与设置”里查看同步状态。"
        }()
        return VStack(alignment: .leading, spacing: 14) {
            Text("完成")
                .font(TypeScale.kicker)
                .tracking(0.5)
                .foregroundStyle(Palette.accentInk)
            Text(messages > 0 ? "整理好了，开始找吧" : "先看看界面，准备好再回来")
                .font(.system(size: 26, weight: .semibold))
                .foregroundStyle(Palette.ink)
            Text(doneSummary)
                .font(.system(size: 13.5))
                .foregroundStyle(Palette.ink2)
                .fixedSize(horizontal: false, vertical: true)

            errorBanner

            VStack(spacing: 12) {
                ZStack {
                    ForEach(0..<4, id: \.self) { idx in
                        Circle()
                            .stroke(idx % 2 == 0 ? Palette.honey.opacity(0.7) : Palette.accent.opacity(0.38), lineWidth: 1.5)
                            .frame(width: 118 - CGFloat(idx) * 24, height: 118 - CGFloat(idx) * 24)
                    }
                    if let img = BrandAssets.nsImage("logo-primary-128") {
                        Image(nsImage: img)
                            .resizable()
                            .interpolation(.high)
                            .frame(width: 50, height: 50)
                    }
                }
                .frame(height: 126)
                HStack(spacing: 0) {
                    doneStat(value: messages > 0 ? Fmt.number(messages) : "—", label: "条聊天记录")
                    doneDivider
                    doneStat(value: chats > 0 ? Fmt.number(chats) : "—", label: "个会话")
                    doneDivider
                    doneStat(value: people > 0 ? Fmt.number(people) : "—", label: "位聊过的人")
                }
            }
            .padding(.vertical, 16)
            .frame(maxWidth: .infinity)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusLg).fill(Palette.surface2))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg).stroke(Palette.border, lineWidth: 1))

            if let actionMessage {
                Text(actionMessage).font(TypeScale.xs).foregroundStyle(Palette.accentInk)
            }

            HStack(spacing: 8) {
                Button("打开状态与设置") {
                    app.section = .settings
                    app.closeWelcome()
                }
                .buttonStyle(GhostButtonStyle(size: .small))
                Button("看看人物库") {
                    app.section = .people
                    app.closeWelcome()
                }
                .buttonStyle(GhostButtonStyle(size: .small))
            }
            Text("菜单栏图标在屏幕右上角，点它随时可以打开 Treemoir。以后也可以在 状态与设置 → 日志与关于 里重新打开本向导。")
                .font(TypeScale.xs)
                .foregroundStyle(Palette.ink3)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var doneDivider: some View {
        Rectangle().fill(Palette.border).frame(width: 1, height: 34)
    }

    private func doneStat(value: String, label: String) -> some View {
        VStack(spacing: 3) {
            Text(value).font(.system(size: 20, weight: .semibold)).foregroundStyle(Palette.ink)
            Text(label).font(TypeScale.xs).foregroundStyle(Palette.ink3)
        }
        .frame(maxWidth: .infinity)
    }
}
