import AppKit
import Foundation
import SwiftUI

struct ServiceState: Decodable, Hashable {
    let status: String?
    let pid: Int?
    let error: String?
}

struct SettingsSetupWechat: Decodable, Hashable {
    let detected: Bool?
    let version: String?
    let build: String?
    let supported: Bool?
    let status: String?
    let message: String?
}

struct SettingsSetup: Decodable {
    let error: String?
    let tccDenied: Bool?
    let assetsExists: Bool?
    let wechat: SettingsSetupWechat?
}

struct SettingsIndex: Decodable {
    let messagesTotal: Int?
    let coveragePct: Double?
    let chunks: Int?
    let pending: Int?
    let updatedAt: String?
    let lastCycleAt: Int?
    let lastError: String?
    let watchErrors: Int?
}

struct SettingsPushStatus: Decodable {
    let status: String?
    let nextRunText: String?
    let enabledTasks: Int?
    let currentTaskId: Int?
    let currentTaskName: String?
    let lastError: String?
}

struct SettingsMedia: Decodable {
    let status: String?
    let phase: String?
    let v2Decoded: Int?
    let v2Total: Int?
    let ocrDone: Int?
    let ocrTotal: Int?
    let updatedAt: String?
}

struct SettingsMCP: Decodable {
    let command: String?
    let configJson: String?
}

struct SettingsStatusResponse: Decodable {
    let ok: Bool?
    let version: String?
    let home: String?
    let dataDir: String?
    let logsDir: String?
    let configPath: String?
    let ready: Bool?
    let startedAt: String?
    let updatedAt: String?
    let port: Int?
    let services: [String: ServiceState]?
    let setup: SettingsSetup?
    let index: SettingsIndex?
    let push: SettingsPushStatus?
    let media: SettingsMedia?
    let mcp: SettingsMCP?
    let error: String?
    let message: String?
}

struct MediaProgressResponse: Decodable {
    let disabled: Bool?
    let phase: String?
    let v2Total: Int?
    let v2Decoded: Int?
    let v2Failed: Int?
    let v2Pending: Int?
    let ocrTotal: Int?
    let ocrDone: Int?
    let ocrFailed: Int?
    let ocrPending: Int?
    let updatedAt: String?
}

@MainActor
final class StatusModel: ObservableObject {
    let api: APIClient
    @Published var status: SettingsStatusResponse?
    @Published var welcome: WelcomeStatus?
    @Published var push: PushStateResponse?
    @Published var loading = false
    @Published var loadedOnce = false
    @Published var error: String?
    @Published var rechecking = false
    @Published var actionMessage: String?
    @Published var actionStyle: ToastStyle = .ok

    private var started = false

    init(api: APIClient) { self.api = api }

    func startIfNeeded() {
        guard !started else { return }
        started = true
        Task { await refresh() }
    }

    func refresh(silent: Bool = false) async {
        if loading { return }
        if !silent { loading = true }
        async let s: SettingsStatusResponse? = try? api.settingsStatus()
        async let w: WelcomeStatus? = try? api.welcome()
        async let p: PushStateResponse? = try? api.pushState()
        let (st, wl, ps) = await (s, w, p)
        if let st { status = st; error = nil }
        else if status == nil { error = "状态没读出来，请稍后再试" }
        if let wl { welcome = wl }
        if let ps { push = ps }
        loading = false
        loadedOnce = true
    }

    func recheck() async {
        guard !rechecking else { return }
        rechecking = true
        do {
            welcome = try await api.welcomeRecheck()
            await refresh(silent: true)
            setMessage("已重新检查", style: .ok)
        } catch {
            setMessage("重新检查没成功，请稍后再试", style: .error)
        }
        rechecking = false
    }

    func openPermission() async {
        do {
            let res = try await api.welcomeOpenPermission()
            setMessage(res.message ?? (res.ok == true ? "已打开系统设置" : "没能自动打开系统设置，请手动到 系统设置 → 隐私与安全性 → 完全磁盘访问权限 里开启"), style: res.ok == true ? .ok : .error)
        } catch {
            setMessage("没能打开系统设置，请手动到 系统设置 → 隐私与安全性 → 完全磁盘访问权限 里开启", style: .error)
        }
    }

    func openFolder(_ target: String) async {
        do {
            _ = try await api.settingsOpen(target: target)
            setMessage(target == "logs" ? "已打开运行日志文件夹" : "已打开数据文件夹", style: .ok)
        } catch {
            // 服务端无法打开时，退回到本机 Finder 打开已知目录（只打开本地目录）
            let path: String? = {
                if target == "logs" { return status?.logsDir }
                if target == "data" { return status?.dataDir }
                if target == "home" { return status?.home }
                return nil
            }()
            if let path, FileManager.default.fileExists(atPath: path), NSWorkspace.shared.open(URL(fileURLWithPath: path)) {
                setMessage(target == "logs" ? "已打开运行日志文件夹" : "已打开数据文件夹", style: .ok)
            } else {
                setMessage("没打开成功，可以手动到访达里找这个文件夹", style: .error)
            }
        }
    }

    func setMessage(_ text: String, style: ToastStyle = .ok) {
        actionMessage = text
        actionStyle = style
    }

    var mcpConfigJSON: String {
        if let json = status?.mcp?.configJson, !json.isEmpty { return json }
        let command = status?.mcp?.command ?? "/Applications/Treemoir.app/Contents/Resources/bin/wechat-index-mcp"
        let obj: [String: Any] = ["mcpServers": ["treemoir": ["command": command]]]
        if let data = try? JSONSerialization.data(withJSONObject: obj, options: [.prettyPrinted, .sortedKeys]),
           let text = String(data: data, encoding: .utf8) {
            return text
        }
        return "{\"mcpServers\":{\"treemoir\":{\"command\":\"\(command)\"}}}"
    }

    func copyMCPConfig() {
        let json = mcpConfigJSON
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(json, forType: .string)
        setMessage("已复制 MCP 配置", style: .ok)
    }

    func diagnosticsText() -> String {
        guard let st = status else { return "{}" }
        let svc = (st.services ?? [:]).map { "\($0.key):\($0.value.status ?? "?")" }.sorted().joined(separator: ", ")
        let diag: [String: Any] = [
            "app": "Treemoir 3.0.0 (build 1)",
            "backend_version": st.version ?? "—",
            "started_at": st.startedAt ?? "—",
            "services": svc,
            "port": st.port ?? 0,
            "messages_total": st.index?.messagesTotal ?? 0,
            "coverage_pct": st.index?.coveragePct ?? 0,
            "pending": st.index?.pending ?? 0,
            "setup_error": st.setup?.error ?? "",
            "tcc_denied": st.setup?.tccDenied ?? false,
            "last_error": st.index?.lastError ?? "",
            "data_dir": (st.dataDir ?? "").replacingOccurrences(of: NSHomeDirectory(), with: "~"),
        ]
        if let data = try? JSONSerialization.data(withJSONObject: diag, options: [.prettyPrinted, .sortedKeys]),
           let text = String(data: data, encoding: .utf8) {
            return text
        }
        return "{}"
    }

    func copyDiagnostics() {
        let text = diagnosticsText()
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        setMessage("已复制诊断信息（不含聊天正文）", style: .ok)
    }

    var hasData: Bool {
        let setup = status?.setup
        return (setup?.assetsExists ?? false) || ((status?.index?.messagesTotal ?? 0) > 0)
    }

    var healthChecks: [WelcomeCheck] {
        let checks = welcome?.checks ?? []
        let wanted = ["permission", "key", "components"]
        return wanted.compactMap { id in checks.first(where: { $0.id == id }) }
    }

    var recentErrorText: String {
        guard let st = status else { return "暂无错误" }
        var bits: [String] = []
        if let setupError = st.setup?.error, !setupError.isEmpty, setupError != "NO_ACCOUNTS" {
            if !hasData { bits.append("尚未读取到微信数据") }
        }
        if let last = st.index?.lastError, !last.isEmpty { bits.append(String(last.prefix(120))) }
        if st.setup?.tccDenied == true { bits.append("需要开启“完全磁盘访问权限”") }
        return bits.isEmpty ? "暂无错误" : bits.joined(separator: "；")
    }

    var syncStatusText: String {
        guard let st = status else { return "—" }
        let svc = st.services ?? [:]
        let webOk = st.ready == true && (svc["web"]?.status == "running")
        if !webOk { return "后台服务没有运行" }
        let setup = st.setup
        let wechat = setup?.wechat
        if setup?.error == "NO_ACCOUNTS" {
            return hasData ? "微信现在没在线（已有记录可正常搜索）" : "还没找到微信账号"
        }
        if setup?.tccDenied == true { return "需要开启“完全磁盘访问权限”" }
        if wechat?.detected == true, wechat?.supported == false { return "微信版本暂未验证，自动同步已暂停" }
        if svc["watch"]?.status == "running" {
            if let p = st.index?.pending, p > 0 { return "正在同步新消息…（还有 \(PushFormat.niceNumber(p)) 条待整理）" }
            return "正在同步新消息…"
        }
        if let err = st.index?.lastError, !err.isEmpty { return "同步出了点问题：\(String(err.prefix(80)))" }
        return "已是最新"
    }

    var serviceStatusText: String {
        guard let st = status else { return "检查中…" }
        return (st.ready == true && (st.services?["web"]?.status == "running")) ? "运行中" : "未响应"
    }

    var wechatStatusText: String {
        guard let st = status else { return "—" }
        let setup = st.setup
        if let w = setup?.wechat, w.detected == true {
            return "\(w.version ?? "")\(w.supported == true ? " · 已验证" : " · 尚未验证")"
        }
        if setup?.error == "NO_ACCOUNTS" && hasData { return "微信现在没在线 · 已有记录可搜索" }
        return "未检测到或还没登录"
    }

    var indexStatusText: String {
        guard let st = status else { return "—" }
        if let n = st.index?.messagesTotal, n > 0 { return "已收好 \(PushFormat.niceNumber(n)) 条聊天记录" }
        return "还没有可以搜索的聊天记录"
    }

    var coverageText: String {
        guard let st = status, let pct = st.index?.coveragePct else { return "智能搜索：正在准备…" }
        return "智能搜索：已覆盖 \(Int(pct.rounded()))% 的消息 · 其余消息仍可按原文找到"
    }

    var pushStatusText: String {
        guard let st = status else { return "—" }
        let p = st.push
        if p?.status == "running" {
            if let next = p?.nextRunText, !next.isEmpty {
                return "正常 · 下次 \(PushFormat.friendlyTime(next))"
            }
            return "正常 · 暂无任务"
        }
        if p?.status == "starting" { return "正在启动…" }
        return "定时推送没有运行"
    }

    var mediaProgressText: String? {
        guard let st = status, let media = st.media else { return nil }
        if media.phase == "decode" {
            return "正在整理图片 \(PushFormat.niceNumber(media.v2Decoded)) / \(PushFormat.niceNumber(media.v2Total))"
        }
        if media.phase == "ocr" {
            return "正在识别图片里的文字 \(PushFormat.niceNumber(media.ocrDone)) / \(PushFormat.niceNumber(media.ocrTotal))"
        }
        if media.status == "running" {
            return "正在整理图片和文字 \(PushFormat.niceNumber(media.v2Decoded)) / \(PushFormat.niceNumber(media.v2Total))"
        }
        return nil
    }

    var technicalDetailsText: String {
        guard let st = status else { return "正在读取…" }
        let idx = st.index
        return [
            "本机服务 127.0.0.1:\(st.port.map(String.init) ?? "—")（仅本机可访问）",
            "数据来源：\(st.dataDir ?? "—")",
            "已收好 \(PushFormat.niceNumber(idx?.messagesTotal)) 条聊天记录 · 智能搜索覆盖 \(idx?.coveragePct.map { "\(Int($0.rounded()))%" } ?? "—") · 待整理 \(idx?.pending.map { PushFormat.niceNumber($0) } ?? "—")",
            "索引更新时间：\(idx?.updatedAt ?? "—")",
            "运行日志：\(st.logsDir ?? "—")",
            "版本：\(st.version ?? "—") · 启动于 \(st.startedAt ?? "—")",
        ].joined(separator: "\n")
    }
}
