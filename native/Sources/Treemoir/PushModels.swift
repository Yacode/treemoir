import Foundation
import SwiftUI

// MARK: - Push API models

enum PushTab: String, CaseIterable, Identifiable {
    case tasks, llm, bark, history

    var id: String { rawValue }

    var title: String {
        switch self {
        case .tasks: return "推送任务"
        case .llm: return "AI 模型"
        case .bark: return "手机通知"
        case .history: return "运行记录"
        }
    }

    var icon: String {
        switch self {
        case .tasks: return "list.bullet.rectangle"
        case .llm: return "brain"
        case .bark: return "iphone"
        case .history: return "clock.arrow.circlepath"
        }
    }
}

struct LLMRoute: Decodable, Identifiable, Hashable {
    let id: Int?
    let profileId: Int?
    let sort: Int?
    let label: String?
    let baseUrl: String?
    let model: String?
    let usePrimaryKey: Bool?
    let isPrimary: Bool?
    let hasApiKey: Bool?
    var stableId: String { "\(id ?? 0)-\(label ?? "")-\(model ?? "")" }
}

struct LLMProfile: Decodable, Identifiable, Hashable {
    let id: Int
    let name: String?
    let baseUrl: String?
    let model: String?
    let temperature: Double?
    let maxTokens: Int?
    let timeoutSec: Int?
    let hasApiKey: Bool?
    let routes: [LLMRoute]?

    var displayName: String { (name?.isEmpty == false) ? name! : "AI 模型" }
    var cleanModel: String { PushFormat.cleanModelName(model) }
    var primaryBaseURL: String {
        (routes?.first(where: { $0.isPrimary == true })?.baseUrl)
            ?? (routes?.first?.baseUrl)
            ?? baseUrl ?? ""
    }
    var primaryHost: String { AIPrivacy.host(primaryBaseURL) }
    var isLocalEndpoint: Bool { AIPrivacy.isLocalURL(primaryBaseURL) }
    var privacyLabel: String { AIPrivacy.calibrationLabel(primaryBaseURL) }
}

struct BarkProfile: Decodable, Identifiable, Hashable {
    let id: Int
    let name: String?
    let serverUrl: String?
    let groupName: String?
    let sound: String?
    let level: String?
    let icon: String?
    let url: String?
    let isArchive: Int?
    let renderFormat: String?
    let detailLevel: String?
    let allowSplit: Int?
    let useEmoji: Int?
    let hasDeviceKey: Bool?

    var displayName: String { PushFormat.stripBarkName(name) }
    var displayGroup: String {
        let g = (groupName ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if g.isEmpty || g == "\u{5FAE}\u{4FE1}\u{7D22}\u{5F15}" { return "Treemoir" }
        return g
    }
}

struct PushTaskChat: Decodable, Hashable {
    let id: Int?
    let taskId: Int?
    let chatId: String
    let chatName: String?
    let windowMode: String?
    let windowValue: Double?
    let windowUnit: String?
    let keywords: [String]?
    let sort: Int?
    let isGroup: Bool?
    var displayName: String { sanitizePersonName(chatName ?? chatId) }
}

struct PushWatchKeyword: Decodable, Hashable {
    let id: Int?
    let keyword: String?
    let action: String?
    let enabled: Int?
    let cooldownMin: Int?
    let dailyLimit: Int?
    let sort: Int?
    var isEnabled: Bool { (enabled ?? 1) != 0 }
}

struct PushTask: Decodable, Identifiable, Hashable {
    let id: Int
    let name: String?
    let enabled: Bool?
    let kind: String?
    let times: [String]?
    let weekdays: [Int]?
    let windowMode: String?
    let windowValue: Double?
    let windowUnit: String?
    let llmProfileId: Int?
    let barkProfileId: Int?
    let prompt: String?
    let sendEmpty: Bool?
    let maxMessagesPerChat: Int?
    let maxCharsPerChat: Int?
    let includeOfficial: Bool?
    let includeSelf: Bool?
    let quietStart: String?
    let quietEnd: String?
    let lastRunAt: Int?
    let lastSuccessAt: Int?
    let lastStatus: String?
    let createdAt: Int?
    let updatedAt: Int?
    let chats: [PushTaskChat]?
    let watchKeywords: [PushWatchKeyword]?
    let nextRunAt: Int?
    let nextRunText: String?

    var displayName: String { (name?.isEmpty == false) ? name! : "任务 #\(id)" }
    var isEnabled: Bool { enabled ?? false }
    var isKeyword: Bool { kind == "keyword" }
}

struct PushRunStats: Decodable, Hashable {
    let chats: Int?
    let includedMessages: Int?
    let keywordHits: Int?
    let crossHits: Int?
    let keywords: Int?
}

struct PushRunRouteUsed: Decodable, Hashable {
    let label: String?
    let model: String?
}

struct PushRunRouteItem: Decodable, Hashable {
    let label: String?
    let model: String?
    let ok: Bool?
    let used: Bool?
    let latencyMs: Int?
    let error: String?
}

struct PushRunLLMRoute: Decodable, Hashable {
    let used: PushRunRouteUsed?
    let fallback: Bool?
    let routes: [PushRunRouteItem]?
}

struct PushRunReport: Decodable, Hashable {
    let title: String?
    let overview: String?
    let stats: PushRunStats?
    let llmRoute: PushRunLLMRoute?
}

struct PushRun: Decodable, Identifiable, Hashable {
    let id: Int
    let taskId: Int?
    let taskName: String?
    let trigger: String?
    let scheduledFor: Int?
    let startedAt: Int?
    let finishedAt: Int?
    let status: String?
    let windowStart: Int?
    let windowEnd: Int?
    let messageCount: Int?
    let keywordHitCount: Int?
    let crossHitCount: Int?
    let reportText: String?
    let barkStatus: String?
    let barkResponse: String?
    let llmStatus: String?
    let error: String?
    let createdAt: Int?
    let report: PushRunReport?

    var isSkipped: Bool { status == "skipped" || llmStatus == "skipped" }
}

struct PushWorker: Decodable, Hashable {
    let pid: Int?
    let updatedAt: String?
    let running: Bool?
    let currentTaskId: Int?
    let currentTaskName: String?
    let currentAction: String?
    let lastError: String?
    let nextRunAt: Int?
    let nextRunText: String?
    let enabledTasks: Int?

    var isRunning: Bool { running == true }
}

struct PushStateResponse: Decodable {
    let ok: Bool?
    let serverNow: Int?
    let llmProfiles: [LLMProfile]?
    let barkProfiles: [BarkProfile]?
    let tasks: [PushTask]?
    let runs: [PushRun]?
    let worker: PushWorker?
    let error: String?
    let message: String?
}

struct PushBarkPart: Decodable, Hashable {
    let title: String?
    let subtitle: String?
    let body: String?
    let markdown: String?
}

struct PushBarkCard: Decodable, Hashable {
    let title: String?
    let parts: [PushBarkPart]?
    let format: String?
    let detailLevel: String?
    let allowSplit: Bool?
}

struct PushPreviewResponse: Decodable {
    let ok: Bool?
    let error: String?
    let message: String?
    let report: PushRunReport?
    let reportText: String?
    let barkCard: PushBarkCard?
    let barkParts: [String]?
}

struct PushTaskSaveResponse: Decodable {
    let ok: Bool?
    let task: PushTask?
    let error: String?
    let message: String?
}

struct PushSaveResponse: Decodable {
    let ok: Bool?
    let error: String?
    let message: String?
}

struct PushTestResult: Decodable {
    let ok: Bool?
    let error: String?
    let message: String?
    let latencyMs: Int?
}

struct PushRouteTestInfo: Decodable {
    let id: Int?
    let label: String?
    let model: String?
}

struct PushRouteTestResult: Decodable {
    let ok: Bool?
    let error: String?
    let message: String?
    let latencyMs: Int?
    let route: PushRouteTestInfo?
}

struct PushTestAllResult: Decodable {
    let ok: Bool?
    let error: String?
    let results: [PushRouteTestResult]?
}

struct PushModelsResponse: Decodable {
    let ok: Bool?
    let models: [String]?
    let count: Int?
    let baseUrl: String?
    let error: String?
}

struct BarkParsed: Decodable {
    let serverUrl: String?
    let maskedKey: String?
    let isCustomServer: Bool?
}

struct BarkParseResponse: Decodable {
    let ok: Bool?
    let error: String?
    let serverUrl: String?
    let maskedKey: String?
    let isCustomServer: Bool?
}

struct BarkImportResponse: Decodable {
    let ok: Bool?
    let error: String?
    let message: String?
    let parsed: BarkParsed?
    let test: PushTestResult?
}

struct PushChatCandidate: Decodable, Identifiable, Hashable {
    let chatId: String
    let name: String?
    let kind: String?
    let isGroup: Bool?
    let messageCount: Int?
    let lastTs: Int?
    let lastTimeText: String?
    var id: String { chatId }
    var displayName: String { sanitizePersonName(name ?? chatId) }
}

struct PushChatsResponse: Decodable {
    let ok: Bool?
    let items: [PushChatCandidate]?
}

// MARK: - Formatting helpers (shared with push views)

enum PushFormat {
    static func cleanModelName(_ raw: String?) -> String {
        guard var m = raw else { return "—" }
        let patterns = ["^(cn|global|main|backup\\d*)[:\\-]"]
        for p in patterns {
            if let r = m.range(of: p, options: .regularExpression) {
                m.removeSubrange(r)
            }
        }
        let t = m.trimmingCharacters(in: .whitespacesAndNewlines)
        return t.isEmpty ? "—" : t
    }

    static func modelBrand(_ raw: String?) -> String {
        let m = cleanModelName(raw)
        let low = m.lowercased()
        if m == "—" { return "AI" }
        if low.contains("deepseek") { return "DeepSeek" }
        if low.contains("claude") { return "Claude" }
        if low.contains("gpt") || low.contains("openai") { return "OpenAI" }
        if low.contains("qwen") || m.contains("通义") { return "通义千问" }
        if low.contains("glm") || low.contains("zhipu") { return "智谱" }
        if low.contains("kimi") || low.contains("moonshot") { return "Kimi" }
        if low.contains("gemini") { return "Gemini" }
        if low.contains("llama") { return "Llama" }
        return m
    }

    static func stripBarkName(_ raw: String?) -> String {
        guard let raw else { return "手机通知" }
        let stripped = raw.replacingOccurrences(of: "[（(][^）)]*(?:\\.[A-Za-z]{2,}|https?:|/)[^）)]*[）)]", with: "", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return stripped.isEmpty ? "手机通知" : stripped
    }

    static func taskTypeLabel(_ t: PushTask) -> String {
        t.isKeyword ? "关键词发现" : "群聊摘要"
    }

    static func statusLabel(_ s: String?) -> String {
        switch s {
        case "sent": return "已发送"
        case "skipped": return "没有新消息"
        case "error": return "发送失败"
        case "running": return "发送中"
        case "partial": return "部分发送"
        default: return s ?? "—"
        }
    }

    static func triggerLabel(_ s: String?) -> String {
        switch s {
        case "schedule": return "定时"
        case "manual": return "现在推送"
        default: return s ?? ""
        }
    }

    static func actionLabel(_ a: String?) -> String {
        switch a {
        case "report": return "只写进摘要"
        case "alert": return "只立刻提醒"
        case "both": return "写进摘要，也立刻提醒"
        default: return a ?? "只写进摘要"
        }
    }

    static func weekdayText(_ arr: [Int]?) -> String {
        guard let arr, !arr.isEmpty else { return "每天" }
        let names = [1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"]
        return arr.sorted().map { names[$0] ?? "\($0)" }.joined(separator: "、")
    }

    static func windowText(mode: String?, value: Double?, unit: String?) -> String {
        if (mode ?? "since_last") == "since_last" {
            return "从上次推送之后算起（第一次看最近 24 小时）"
        }
        let v = value ?? 24
        let rounded = (v * 100).rounded() / 100
        let num = rounded == rounded.rounded() ? String(Int(rounded)) : String(rounded)
        return "最近 \(num)\(mode == "days" || unit == "days" ? " 天" : " 小时")"
    }

    static func friendlyTimeText(_ raw: String?) -> String {
        TreemoirDateFormat.friendlyDateText(raw)
    }

    static func friendlyTime(_ raw: String?) -> String {
        TreemoirDateFormat.friendlyTime(raw)
    }

    static func formatRange(_ a: Int?, _ b: Int?) -> String {
        TreemoirDateFormat.range(a, b)
    }

    static func fmtTs(_ ts: Int?) -> String {
        guard let ts, ts > 0 else { return "—" }
        return TreemoirDateFormat.timestamp(ts, now: Date())
    }

    static func niceNumber(_ n: Int?) -> String {
        TreemoirNumberFormat.decimal(n ?? 0)
    }
}

// MARK: - Push model

@MainActor
final class PushModel: ObservableObject {
    let api: APIClient
    @Published var state: PushStateResponse?
    @Published var loading = false
    @Published var loadedOnce = false
    @Published var error: String?
    @Published var actionMessage: String?
    @Published var actionStyle: ToastStyle = .ok

    init(api: APIClient) { self.api = api }

    var tasks: [PushTask] { state?.tasks ?? [] }
    var llms: [LLMProfile] { state?.llmProfiles ?? [] }
    var barks: [BarkProfile] { state?.barkProfiles ?? [] }
    var runs: [PushRun] { state?.runs ?? [] }
    var worker: PushWorker? { state?.worker }

    func startIfNeeded() {
        guard !loadedOnce, !loading else { return }
        Task { await load() }
    }

    func load(silent: Bool = false) async {
        if loading { return }
        if !silent { loading = true }
        do {
            state = try await api.pushState()
            error = nil
        } catch let caught {
            let apiError = (caught as? APIError) ?? APIError.network(caught.localizedDescription)
            if state == nil {
                self.error = apiError.detail
            } else {
                actionMessage = apiError.detail
                actionStyle = .error
            }
        }
        loading = false
        loadedOnce = true
    }

    func reload() async { await load(silent: true) }

    func setMessage(_ text: String, style: ToastStyle = .ok) {
        actionMessage = text
        actionStyle = style
    }

    func llmName(_ id: Int?) -> String {
        guard let id else { return "没设置 AI" }
        return llms.first(where: { $0.id == id })?.displayName ?? "没设置 AI"
    }

    func llmSummary(_ id: Int?) -> String {
        guard let id, let p = llms.first(where: { $0.id == id }) else { return "还没设置 AI" }
        let n = (p.routes ?? []).count
        return p.displayName + (n > 1 ? "（另备 \(n - 1) 条线路）" : "")
    }

    func barkName(_ id: Int?) -> String {
        guard let id, let b = barks.first(where: { $0.id == id }) else { return "还没设置手机通知" }
        return b.displayName
    }

    // MARK: Write / network entry points — always called from explicit user confirmation.

    func saveTask(_ body: [String: Any]) async -> Bool {
        do {
            _ = try await api.pushSaveTask(body)
            await load(silent: true)
            setMessage((body["enabled"] as? Bool) == true ? "已保存并启用" : "已保存", style: .ok)
            return true
        } catch {
            setMessage("没有保存成功，填写的内容还在。", style: .error)
            return false
        }
    }

    func toggleTask(_ task: PushTask) async {
        let updated = bodyFromTask(task, enabled: !task.isEnabled)
        do {
            _ = try await api.pushSaveTask(updated)
            await load(silent: true)
            setMessage(task.isEnabled ? "已暂停“\(task.displayName)”，不会再定时推送" : "已恢复“\(task.displayName)”", style: .ok)
        } catch {
            setMessage("操作没成功，请稍后再试", style: .error)
        }
    }

    func deleteTask(_ task: PushTask) async {
        do {
            _ = try await api.pushDeleteTask(id: task.id)
            await load(silent: true)
            setMessage("已删除“\(task.displayName)”", style: .ok)
        } catch {
            setMessage("删除没成功，请稍后再试", style: .error)
        }
    }

    func runTaskNow(_ task: PushTask) async {
        do {
            _ = try await api.pushRunTask(id: task.id)
            await load(silent: true)
            setMessage("已加入执行队列", style: .ok)
        } catch {
            setMessage("这次推送没发出去：请稍后再试", style: .error)
        }
    }

    func resendRun(_ run: PushRun) async {
        do {
            _ = try await api.pushResendRun(id: run.id)
            await load(silent: true)
            setMessage("已再次发送", style: .ok)
        } catch {
            setMessage("再发送没成功，请稍后再试", style: .error)
        }
    }

    func previewTask(_ task: PushTask, from: Int?, to: Int?) async -> PushPreviewResponse? {
        do {
            return try await api.pushPreview(taskId: task.id, from: from, to: to)
        } catch {
            let apiError = (error as? APIError) ?? APIError.network(error.localizedDescription)
            setMessage("预览没出来：\(apiError.detail.prefix(120))", style: .error)
            return nil
        }
    }

    func deleteLLM(_ profile: LLMProfile) async {
        do {
            _ = try await api.pushDeleteLLM(id: profile.id)
            await load(silent: true)
            setMessage("已删除“\(profile.displayName)”", style: .ok)
        } catch {
            setMessage("删除没成功，请稍后再试", style: .error)
        }
    }

    func deleteBark(_ profile: BarkProfile) async {
        do {
            _ = try await api.pushDeleteBark(id: profile.id)
            await load(silent: true)
            setMessage("已删除“\(profile.displayName)”", style: .ok)
        } catch {
            setMessage("删除没成功，请稍后再试", style: .error)
        }
    }

    func saveLLM(_ body: [String: Any]) async -> Bool {
        do {
            let res = try await api.pushSaveLLM(body)
            if res.ok == false {
                setMessage(res.error ?? res.message ?? "没有保存成功，请稍后再试", style: .error)
                return false
            }
            await load(silent: true)
            setMessage("AI 模型已保存", style: .ok)
            return true
        } catch {
            setMessage("没有保存成功，请稍后再试", style: .error)
            return false
        }
    }

    func testLLM(_ profile: LLMProfile, routeId: Int?) async -> PushTestResult? {
        do {
            let res = try await api.pushTestLLM(id: profile.id, routeId: routeId)
            if res.ok == true {
                setMessage("✓ 连接成功：\(res.message ?? "")", style: .ok)
            } else {
                setMessage("✗ 失败：\(res.error ?? "未知错误")", style: .error)
            }
            return res
        } catch {
            setMessage("测试没成功，请稍后再试", style: .error)
            return nil
        }
    }

    func testAllLLM(_ profile: LLMProfile) async -> PushTestAllResult? {
        do {
            let res = try await api.pushTestAllLLM(id: profile.id)
            setMessage(res.ok == true ? "全部线路连接成功" : "部分或全部线路失败", style: res.ok == true ? .ok : .error)
            return res
        } catch {
            setMessage("测试没成功，请稍后再试", style: .error)
            return nil
        }
    }

    func fetchModels(_ body: [String: Any]) async -> PushModelsResponse? {
        do {
            let res = try await api.pushFetchModels(body)
            if res.ok == true {
                setMessage("已获取 \(res.models?.count ?? 0) 个模型", style: .ok)
            } else {
                setMessage("读取失败：\(res.error ?? "未知错误")", style: .error)
            }
            return res
        } catch {
            setMessage("读取失败，请稍后再试", style: .error)
            return nil
        }
    }

    func saveBark(_ body: [String: Any]) async -> Bool {
        do {
            let res = try await api.pushSaveBark(body)
            if res.ok == false {
                setMessage(res.error ?? res.message ?? "没有保存成功，请稍后再试", style: .error)
                return false
            }
            await load(silent: true)
            setMessage("手机通知已保存", style: .ok)
            return true
        } catch {
            setMessage("没有保存成功，请稍后再试", style: .error)
            return false
        }
    }

    func testBark(_ profile: BarkProfile) async -> PushTestResult? {
        do {
            let res = try await api.pushTestBark(id: profile.id)
            setMessage(res.ok == true ? "测试通知已发出，看看手机收到了吗？" : "测试通知没发出去，请检查手机通知设置后再试",
                       style: res.ok == true ? .ok : .error)
            return res
        } catch {
            setMessage("测试没成功，请稍后再试", style: .error)
            return nil
        }
    }

    func parseBark(_ text: String) async -> BarkParseResponse? {
        do { return try await api.pushParseBark(text: text) }
        catch { return nil }
    }

    func importBark(_ text: String, test: Bool) async -> BarkImportResponse? {
        do {
            let res = try await api.pushImportBark(text: text, test: test)
            await load(silent: true)
            if res.ok == true { setMessage("已保存，测试通知已发到手机，看看收到了吗？", style: .ok) }
            else { setMessage(res.message ?? res.error ?? "导入失败", style: .error) }
            return res
        } catch {
            setMessage("没有导入成功，请稍后再试", style: .error)
            return nil
        }
    }

    func searchChats(_ q: String) async -> [PushChatCandidate] {
        do {
            return try await api.chatsForPush(q: q, limit: 20).items ?? []
        } catch {
            return []
        }
    }

    func bodyFromTask(_ task: PushTask, enabled: Bool? = nil, name: String? = nil, id: Int?? = nil,
                      chats: [[String: Any]]? = nil, watch: [[String: Any]]? = nil,
                      times: [String]? = nil, weekdays: [Int]? = nil,
                      windowMode: String? = nil, windowValue: Double? = nil, windowUnit: String? = nil,
                      llmId: Int?? = nil, barkId: Int?? = nil, prompt: String? = nil,
                      sendEmpty: Bool? = nil, includeOfficial: Bool? = nil, includeSelf: Bool? = nil,
                      quietStart: String? = nil, quietEnd: String? = nil,
                      maxMessages: Int? = nil, maxChars: Int? = nil) -> [String: Any] {
        var body: [String: Any] = [
            "name": name ?? task.name ?? task.displayName,
            "enabled": enabled ?? task.isEnabled,
            "kind": task.kind ?? "session",
            "times": times ?? (task.times ?? ["18:00"]),
            "weekdays": weekdays ?? (task.weekdays ?? []),
            "window_mode": windowMode ?? (task.windowMode ?? "since_last"),
            "window_value": windowValue ?? (task.windowValue ?? 24),
            "window_unit": windowUnit ?? (task.windowUnit ?? "hours"),
            "prompt": prompt ?? (task.prompt ?? ""),
            "send_empty": sendEmpty ?? (task.sendEmpty ?? false),
            "max_messages_per_chat": maxMessages ?? (task.maxMessagesPerChat ?? 300),
            "max_chars_per_chat": maxChars ?? (task.maxCharsPerChat ?? 16000),
            "include_official": includeOfficial ?? (task.includeOfficial ?? false),
            "include_self": includeSelf ?? (task.includeSelf ?? true),
            "quiet_start": quietStart ?? (task.quietStart ?? ""),
            "quiet_end": quietEnd ?? (task.quietEnd ?? ""),
        ]
        if let explicit = id { body["id"] = explicit }
        else if let existing = task.id as Int? { body["id"] = existing }
        if let explicit = llmId { body["llm_profile_id"] = explicit ?? NSNull() }
        else if let lid = task.llmProfileId { body["llm_profile_id"] = lid }
        if let explicit = barkId { body["bark_profile_id"] = explicit ?? NSNull() }
        else if let bid = task.barkProfileId { body["bark_profile_id"] = bid }
        if let chats { body["chats"] = chats }
        else if let existing = task.chats {
            body["chats"] = existing.map { c in
                [
                    "chat_id": c.chatId,
                    "chat_name": c.displayName,
                    "keywords": c.keywords ?? [],
                    "window_mode": c.windowMode ?? "inherit",
                    "window_value": c.windowValue ?? 24,
                    "window_unit": c.windowUnit ?? "hours",
                ] as [String: Any]
            }
        }
        if let watch { body["watch_keywords"] = watch }
        else if let existing = task.watchKeywords {
            body["watch_keywords"] = existing.map { w in
                [
                    "keyword": w.keyword ?? "",
                    "action": w.action ?? "report",
                    "enabled": w.isEnabled,
                    "cooldown_min": w.cooldownMin ?? 30,
                    "daily_limit": w.dailyLimit ?? 20,
                ] as [String: Any]
            }
        }
        return body
    }
}
