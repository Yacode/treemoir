import AppKit
import Foundation
import SwiftUI

enum SidebarSection: String, CaseIterable, Identifiable {
    case search
    case push
    case people
    case settings

    var id: String { rawValue }

    var title: String {
        switch self {
        case .search: return "聊天检索"
        case .push: return "消息推送"
        case .people: return "人物"
        case .settings: return "状态与设置"
        }
    }

    var icon: String {
        switch self {
        case .search: return "magnifyingglass"
        case .push: return "bell"
        case .people: return "person.2"
        case .settings: return "gearshape"
        }
    }

    var accessibilityLabel: String {
        switch self {
        case .people: return "人物（仅人物库）"
        default: return title
        }
    }
}

enum AppearanceMode: String, CaseIterable, Identifiable {
    case system
    case light
    case dark

    var id: String { rawValue }

    var label: String {
        switch self {
        case .system: return "跟随系统"
        case .light: return "浅色"
        case .dark: return "深色"
        }
    }

    var nsAppearance: NSAppearance? {
        switch self {
        case .system: return nil
        case .light: return NSAppearance(named: .aqua)
        case .dark: return NSAppearance(named: .darkAqua)
        }
    }
}

enum ConnectionState {
    case connecting
    case connected(version: String)
    case offline(String)

    var label: String {
        switch self {
        case .connecting: return "正在连接本地记忆库…"
        case .connected: return "已连接本地记忆库"
        case .offline: return "未连接本地记忆库"
        }
    }

    var isConnected: Bool {
        if case .connected = self { return true }
        return false
    }
}

struct ToastMessage: Identifiable {
    let id = UUID()
    let text: String
    let style: ToastStyle
}

@MainActor
final class ToastCenter: ObservableObject {
    @Published var toast: ToastMessage?
    private var work: DispatchWorkItem?

    func show(_ text: String, style: ToastStyle = .ok) {
        work?.cancel()
        Motion.run(.easeOut(duration: 0.18)) {
            self.toast = ToastMessage(text: text, style: style)
        }
        let item = DispatchWorkItem { [weak self] in
            Motion.run(.easeIn(duration: 0.2)) { self?.toast = nil }
        }
        work = item
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.4, execute: item)
    }
}

struct RecentSearch: Codable, Identifiable, Hashable {
    let q: String
    let ts: Int
    let mode: String
    var id: String { "\(q)|\(mode)" }
}

@MainActor
final class AppState: ObservableObject {
    @Published var section: SidebarSection = .search
    @Published var connection: ConnectionState = .connecting
    /// Low-level start/attach details shown only in a collapsed 技术详情 block and logs.
    @Published var backendTechnicalDetail: String?
    @Published var bootstrap: BootstrapResponse?
    @Published var appearance: AppearanceMode
    @Published var showCommandPalette = false
    @Published var focusSearchTrigger = 0
    @Published var escapeTrigger = 0

    @Published var peopleFocus: String?
    @Published var peopleSearchTrigger = 0
    @Published var pushTab: PushTab = .tasks

    let api: APIClient
    let supervisor: SupervisorController
    let search: SearchModel
    let welcome: WelcomeModel
    let gallery: GalleryModel
    let attachments: AttachmentPreviewModel
    let people: PeopleModel
    let push: PushModel
    let status: StatusModel
    let toastCenter = ToastCenter()
    var openMainAction: (() -> Void)?

    private var started = false
    private var welcomeController: WelcomeWindowController?
    private var batchRunner: BatchShotRunner?
    private var refreshInFlight = false

    init() {
        let env = ProcessInfo.processInfo.environment
        let defaults = UserDefaults.standard
        let saved = defaults.string(forKey: "treemoir.appearance")
        var mode = AppearanceMode(rawValue: saved ?? "") ?? .system
        if let envMode = env["TREEMOIR_APPEARANCE"], let parsed = AppearanceMode(rawValue: envMode) {
            mode = parsed
        }
        self.appearance = mode
        let client = APIClient()
        self.api = client
        self.supervisor = SupervisorController(homeURL: client.homeURL)
        self.search = SearchModel(api: client)
        self.welcome = WelcomeModel(api: client)
        self.gallery = GalleryModel(api: client)
        self.attachments = AttachmentPreviewModel(api: client)
        self.people = PeopleModel(api: client)
        self.push = PushModel(api: client)
        self.status = StatusModel(api: client)
        supervisor.onUnexpectedExit = { [weak self] in
            self?.handleSupervisorUnexpectedExit()
        }
    }

    func start() {
        guard !started else { return }
        started = true
        applyAppearance()
        let env = ProcessInfo.processInfo.environment
        if let raw = env["TREEMOIR_INITIAL_SECTION"], let parsed = SidebarSection(rawValue: raw) {
            section = parsed
        }
        Task { await refreshConnection() }
        if let rawMode = env["TREEMOIR_INITIAL_MODE"], let m = SearchMode(rawValue: rawMode) {
            search.mode = m
        }
        if let rawFilters = env["TREEMOIR_INITIAL_FILTERS"],
           let data = rawFilters.data(using: .utf8),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            if let sender = obj["sender"] as? String { search.senderFilter = sender }
            if let ext = obj["ext"] as? String { search.extFilter = ext }
            if let kb = obj["min_kb"] as? NSNumber { search.minSizeBytes = Int(kb.doubleValue * 1024) }
            if let kb = obj["max_kb"] as? NSNumber { search.maxSizeBytes = Int(kb.doubleValue * 1024) }
            if let flag = obj["has_att"] as? Bool { search.hasAttachmentsFilter = flag }
            if let flag = obj["group"] as? Bool { search.groupOnlyFilter = flag }
            if let type = obj["type"] as? String {
                search.selectedType = type
                let label = (bootstrap?.types ?? []).first(where: { $0.key == type })?.displayLabel ?? type
                search.selectedTypeLabel = label
            }
            if let range = obj["time"] as? String, let r = TimeRangeFilter(rawValue: range) {
                search.timeRange = r
            }
            if let chat = obj["chat_id"] as? String {
                search.selectedChatId = chat
                search.selectedChatName = (obj["chat_name"] as? String) ?? chat
            }
        }
        if let q = env["TREEMOIR_INITIAL_QUERY"], !q.isEmpty {
            search.query = q
            search.performSearch()
        }
        if env["TREEMOIR_START_GALLERY"] == "1" {
            let kind = env["TREEMOIR_START_GALLERY_KIND"]
            let chatId = env["TREEMOIR_START_GALLERY_CHAT_ID"]
            let chatName = env["TREEMOIR_START_GALLERY_CHAT_NAME"]
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) { [weak self] in
                guard let self else { return }
                self.section = .search
                self.search.viewMode = .results
                self.gallery.open(chatId: chatId, chatName: chatName)
                self.search.viewMode = .gallery
                if let kind, !kind.isEmpty {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) { [weak self] in
                        self?.gallery.selectKind(kind)
                    }
                }
            }
        }
        if let raw = env["TREEMOIR_START_ATTACHMENT_ID"], let aid = Int(raw) {
            DispatchQueue.main.asyncAfter(deadline: .now() + 2.2) { [weak self] in
                self?.attachments.open(id: aid)
                if env["TREEMOIR_START_ATTACHMENT_QUICKLOOK"] == "1" {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) { [weak self] in
                        self?.attachments.toggleQuickLook()
                    }
                }
            }
        }
        if env["TREEMOIR_OPEN_PALETTE"] == "1" {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.4) { [weak self] in
                self?.showCommandPalette = true
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.85) { [weak self] in
            self?.autoOpenWelcomeIfNeeded()
        }
        if ["m2", "m3", "m301", "m310", "m320", "m321", "m330"].contains(env["TREEMOIR_BATCH_SHOTS"] ?? "") {
            let dir = env["TREEMOIR_BATCH_DIR"] ?? NSTemporaryDirectory() + "treemoir-m2-shots"
            let runner = BatchShotRunner(app: self, outDir: URL(fileURLWithPath: dir))
            batchRunner = runner
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.6) { [weak runner] in
                runner?.startIfRequested()
            }
        }
    }

    func refreshConnection() async {
        if refreshInFlight { return }
        refreshInFlight = true
        defer { refreshInFlight = false }
        connection = .connecting
        if let reason = await prepareBackend() {
            bootstrap = nil
            connection = .offline(reason)
            return
        }
        do {
            let b = try await api.bootstrap()
            bootstrap = b
            backendTechnicalDetail = nil
            connection = .connected(version: b.appVersion ?? "")
        } catch {
            bootstrap = nil
            let apiError = (error as? APIError) ?? APIError.network(error.localizedDescription)
            backendTechnicalDetail = apiError.technicalDetail
            connection = .offline(apiError.detail)
        }
    }

    /// Attach to a healthy existing backend, or launch the bundled headless supervisor.
    /// Never kills or replaces an external process. Returns an error message on failure.
    private func prepareBackend() async -> String? {
        let env = ProcessInfo.processInfo.environment
        if !supervisor.isAutoStartEnabled {
            return nil
        }
        if supervisor.ownsProcess, let proc = supervisor.process, proc.isRunning {
            return nil
        }
        let snap = supervisor.readRuntime()
        if supervisor.isRuntimeAlive(snap) {
            var rt = snap
            if !rt.ready, let pid = snap.pid {
                if let ready = await supervisor.waitForExternalReady(pid: pid, timeout: 12.0) {
                    rt = ready
                } else {
                    return "检测到已有后台进程正在启动或暂时没有响应，请稍候点“重试”。"
                }
            }
            do {
                _ = try await api.health()
                api.disableLegacyCompat()
                supervisor.markExternalAttached(pid: rt.pid, legacy: false)
                backendTechnicalDetail = nil
                return nil
            } catch let apiError as APIError {
                if case .unauthorized = apiError {
                    // Legacy 2.1.1 external service: only with an explicit opt-in switch.
                    if env["TREEMOIR_LEGACY_API_COMPAT"] == "1" {
                        api.enableLegacyCompat()
                        do {
                            _ = try await api.health()
                            supervisor.markExternalAttached(pid: rt.pid, legacy: true)
                            return nil
                        } catch {
                            api.disableLegacyCompat()
                            let detail = (error as? APIError)?.technicalDetail ?? error.localizedDescription
                            backendTechnicalDetail = detail
                            return "连接旧版后台失败。请先从菜单栏退出旧版，再重新打开 Treemoir。"
                        }
                    }
                    backendTechnicalDetail = "检测到旧版后台（2.1.1）不支持当前鉴权；调试兼容开关：TREEMOIR_LEGACY_API_COMPAT=1。"
                    return "检测到旧版Treemoir还在后台运行，它和 Treemoir 暂时不能同时使用。请先从菜单栏退出旧版，再重新打开 Treemoir。"
                }
                backendTechnicalDetail = apiError.technicalDetail
                return apiError.detail
            } catch {
                let apiError = (error as? APIError) ?? APIError.network(error.localizedDescription)
                backendTechnicalDetail = apiError.technicalDetail
                return apiError.detail
            }
        }

        // No live runtime: launch our bundled supervisor for this home.
        api.disableLegacyCompat()
        let ok = await supervisor.startOwned()
        if ok {
            backendTechnicalDetail = nil
            return nil
        }
        backendTechnicalDetail = supervisor.lastTechnicalDetail
        return supervisor.lastError ?? "本地记忆库后台服务没有启动，请稍后重试。"
    }

    /// Never auto-restart the supervisor in a loop. Surface a clear offline state;
    /// the user retries manually via "重试 / 刷新状态" (or restarts Treemoir).
    private func handleSupervisorUnexpectedExit() {
        bootstrap = nil
        backendTechnicalDetail = supervisor.lastTechnicalDetail
        let reason = supervisor.lastError ?? "后台服务意外退出。"
        connection = .offline("\(reason)\n后台服务不会自动反复重启；请点“重试”手动重新启动。")
        toast("后台服务意外退出，请点“重试”手动重新启动", style: .error)
    }

    func shutdownForTermination() {
        supervisor.onUnexpectedExit = nil
        supervisor.stopOwned()
    }

    func applyAppearance() {
        NSApp.appearance = appearance.nsAppearance
    }

    func setAppearance(_ mode: AppearanceMode) {
        appearance = mode
        UserDefaults.standard.set(mode.rawValue, forKey: "treemoir.appearance")
        applyAppearance()
    }

    func toast(_ text: String, style: ToastStyle = .ok) {
        toastCenter.show(text, style: style)
    }

    func focusSearch() {
        section = .search
        focusSearchTrigger += 1
    }

    func openMainWindow() {
        NSApp.activate(ignoringOtherApps: true)
        if let w = NSApp.windows.first(where: { $0.identifier?.rawValue == "treemoir.main" }) {
            w.makeKeyAndOrderFront(nil)
            return
        }
        openMainAction?()
    }

    func openWelcome(step: WelcomeStep? = nil) {
        welcome.open(step: step)
        if welcomeController == nil {
            welcomeController = WelcomeWindowController(app: self)
        }
        welcomeController?.show()
    }

    func closeWelcome() {
        welcomeController?.hide()
    }

    func runSelfCheck() {
        openWelcome(step: .check)
        welcome.recheck()
    }

    func jumpToPeople(name: String) {
        peopleFocus = name.isEmpty ? nil : name
        section = .people
    }

    func openPush(tab: PushTab? = nil) {
        if let tab { pushTab = tab }
        section = .push
    }

    func autoOpenWelcomeIfNeeded() {
        let env = ProcessInfo.processInfo.environment
        if env["TREEMOIR_BATCH_SHOTS"] != nil { return }
        if env["TREEMOIR_OPEN_WELCOME"] == "1" {
            openWelcome(step: nil)
            return
        }
        if env["TREEMOIR_NO_AUTO_WELCOME"] == "1" { return }
        let onboarding = api.homeURL.appendingPathComponent("onboarding.json")
        if let data = try? Data(contentsOf: onboarding),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           (obj["done"] as? Bool) == true {
            return
        }
        openWelcome(step: nil)
    }

    func showAbout() {
        let credits = NSMutableAttributedString(
            string: "Every chat leaves a ring.\n",
            attributes: [
                .font: NSFont.systemFont(ofSize: 12, weight: .semibold),
                .foregroundColor: NSColor.labelColor,
            ]
        )
        credits.append(NSAttributedString(
            string: "你的本地微信记忆库\n本地只读 · 搜索只在本机完成",
            attributes: [
                .font: NSFont.systemFont(ofSize: 11.5),
                .foregroundColor: NSColor.secondaryLabelColor,
            ]
        ))
        let paragraph = NSMutableParagraphStyle()
        paragraph.alignment = .center
        credits.addAttribute(.paragraphStyle, value: paragraph, range: NSRange(location: 0, length: credits.length))
        let options: [NSApplication.AboutPanelOptionKey: Any] = [
            .applicationName: "Treemoir",
            .applicationVersion: "3.0.0",
            .version: "1",
            .credits: credits,
        ]
        NSApp.activate(ignoringOtherApps: true)
        NSApp.orderFrontStandardAboutPanel(options: options)
    }
}

// MARK: - Search model

enum SearchViewMode {
    case home
    case results
    case gallery
}

enum TimeRangeFilter: String, CaseIterable, Identifiable {
    case all
    case today
    case week
    case month

    var id: String { rawValue }

    var label: String {
        switch self {
        case .all: return "时间：不限"
        case .today: return "时间：今天"
        case .week: return "时间：近 7 天"
        case .month: return "时间：近 30 天"
        }
    }

    var shortLabel: String {
        switch self {
        case .all: return "不限"
        case .today: return "今天"
        case .week: return "近 7 天"
        case .month: return "近 30 天"
        }
    }

    func fromEpoch() -> Int? {
        let now = Date()
        let cal = Calendar.current
        switch self {
        case .all: return nil
        case .today: return Int(cal.startOfDay(for: now).timeIntervalSince1970)
        case .week: return Int(now.addingTimeInterval(-7 * 86400).timeIntervalSince1970)
        case .month: return Int(now.addingTimeInterval(-30 * 86400).timeIntervalSince1970)
        }
    }
}

enum WelcomeStep: Int, CaseIterable, Identifiable {
    case welcome = 0
    case check
    case organize
    case done

    var id: Int { rawValue }

    var title: String {
        switch self {
        case .welcome: return "欢迎"
        case .check: return "检查这台 Mac"
        case .organize: return "整理"
        case .done: return "完成"
        }
    }
}

struct MoreFiltersDraft: Equatable {
    var sender = ""
    var ext = ""
    var minKB = ""
    var maxKB = ""
    var hasAttachments = false
    var groupOnly = false
    var useDateRange = false
    var fromDate = Date().addingTimeInterval(-30 * 86400)
    var toDate = Date()
}

struct ActiveFilterChip: Identifiable, Equatable {
    enum Key: String { case chat, type, time, sender, ext, size, hasAtt, group }
    let key: Key
    let label: String
    var id: String { key.rawValue }
}

@MainActor
final class SearchModel: ObservableObject {
    static let examples: [(q: String, hint: String)] = [
        ("家长会 几点", "老师通知的时间"),
        ("上次的报价单", "找那份文件"),
        ("收货地址", "快递 / 网购"),
        ("发票抬头", "报销用"),
        ("孩子老师 电话", "联系方式"),
        ("体检报告", "检查结果"),
        ("车牌号", "停车 / 违章"),
        ("快递单号", "查物流"),
        ("会议纪要", "开会记录"),
        ("楼下物业 电话", "生活服务"),
    ]

    let api: APIClient
    let limit = 20

    @Published var query = ""
    @Published var submittedQuery = ""
    @Published var mode: SearchMode = .auto
    @Published var viewMode: SearchViewMode = .home

    @Published var selectedChatId: String?
    @Published var selectedChatName: String?
    @Published var selectedType: String = ""
    @Published var selectedTypeLabel: String = ""
    @Published var timeRange: TimeRangeFilter = .all

    @Published var senderFilter = ""
    @Published var extFilter = ""
    @Published var minSizeBytes: Int?
    @Published var maxSizeBytes: Int?
    @Published var hasAttachmentsFilter = false
    @Published var groupOnlyFilter = false
    @Published var customFrom: Int?
    @Published var customTo: Int?

    @Published var items: [SearchItem] = []
    @Published var total = 0
    @Published var page = 1
    @Published var pages = 1
    @Published var tookMs = 0
    @Published var keywordTotal: Int?
    @Published var semanticOnlyTotal = 0
    @Published var degraded = false
    @Published var degradedReason: String?
    @Published var modeUsed: String?
    @Published var totalCapped = false
    @Published var note: String?

    @Published var loading = false
    @Published var loadingMore = false
    @Published var refiningSemantic = false
    @Published var semanticPending = false
    @Published var reordered = false
    @Published var semanticFailed = false
    @Published var firstItems: [SearchItem]?
    @Published var error: APIError?
    @Published var loadMoreError: String?

    @Published var contextItem: SearchItem?
    @Published var context: MessageContextResponse?
    @Published var contextLoading = false
    @Published var contextError: String?
    @Published var contextLoadingOlder = false
    @Published var contextLoadingNewer = false
    @Published var contextOlderError: String?
    @Published var contextNewerError: String?
    private var contextGeneration = 0

    @Published var recentSearches: [RecentSearch] = []
    @Published var recentEnabled = true

    private var searchTask: Task<Void, Never>?
    private var generation = 0
    private var ftsSnapshot: SearchResponse?
    private var browseChatId: String?
    private var debugContextOpened = false

    init(api: APIClient) {
        self.api = api
        loadRecent()
    }

    // MARK: Recent history

    private func loadRecent() {
        let defaults = UserDefaults.standard
        if defaults.object(forKey: "treemoir.recentEnabled") != nil {
            recentEnabled = defaults.bool(forKey: "treemoir.recentEnabled")
        }
        if let data = defaults.data(forKey: "treemoir.recentSearches"),
           let list = try? JSONDecoder().decode([RecentSearch].self, from: data) {
            recentSearches = Array(list.prefix(8))
        }
    }

    private func persistRecent() {
        if let data = try? JSONEncoder().encode(recentSearches) {
            UserDefaults.standard.set(data, forKey: "treemoir.recentSearches")
        }
    }

    private func saveRecent(_ q: String) {
        guard recentEnabled, !q.isEmpty else { return }
        var list = recentSearches.filter { !($0.q == q && $0.mode == mode.rawValue) }
        list.insert(RecentSearch(q: q, ts: Int(Date().timeIntervalSince1970), mode: mode.rawValue), at: 0)
        recentSearches = Array(list.prefix(8))
        persistRecent()
    }

    func clearRecent() {
        recentSearches = []
        persistRecent()
    }

    func disableRecent() {
        recentEnabled = false
        UserDefaults.standard.set(false, forKey: "treemoir.recentEnabled")
    }

    func enableRecent() {
        recentEnabled = true
        UserDefaults.standard.set(true, forKey: "treemoir.recentEnabled")
    }

    // MARK: Search lifecycle

    func resetToHome(clearQuery: Bool = true) {
        generation += 1
        searchTask?.cancel()
        if clearQuery { query = "" }
        submittedQuery = ""
        viewMode = .home
        browseChatId = nil
        items = []
        total = 0
        page = 1
        pages = 1
        tookMs = 0
        keywordTotal = nil
        semanticOnlyTotal = 0
        degraded = false
        modeUsed = nil
        totalCapped = false
        loading = false
        loadingMore = false
        refiningSemantic = false
        semanticPending = false
        reordered = false
        semanticFailed = false
        firstItems = nil
        ftsSnapshot = nil
        error = nil
        loadMoreError = nil
        closeContext()
    }

    func performSearch() {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else {
            resetToHome(clearQuery: false)
            return
        }
        query = q
        submittedQuery = q
        browseChatId = nil
        viewMode = .results
        saveRecent(q)
        generation += 1
        let gen = generation
        searchTask?.cancel()
        error = nil
        loadMoreError = nil
        // Keep the previous rows visible (dimmed) until the new answer arrives;
        // this avoids a blank flash for fast 2–30 ms searches.
        loading = true
        loadingMore = false
        semanticPending = false
        reordered = false
        semanticFailed = false
        firstItems = nil
        ftsSnapshot = nil
        let requested = mode
        refiningSemantic = requested != .fts
        Perf.begin("search.submit")
        Perf.count("search.submit")
        closeContext()
        searchTask = Task { [weak self] in
            await self?.runSearch(query: q, gen: gen, requested: requested)
        }
    }

    func browseChat(chatId: String, chatName: String) {
        selectedChatId = chatId
        selectedChatName = chatName
        query = ""
        submittedQuery = ""
        browseChatId = chatId
        viewMode = .results
        generation += 1
        let gen = generation
        searchTask?.cancel()
        error = nil
        loadMoreError = nil
        loading = true
        loadingMore = false
        refiningSemantic = false
        semanticPending = false
        reordered = false
        semanticFailed = false
        firstItems = nil
        ftsSnapshot = nil
        Perf.begin("search.browse")
        Perf.count("search.browse")
        closeContext()
        searchTask = Task { [weak self] in
            guard let self else { return }
            do {
                let res = try await self.api.search(query: "", mode: .fts, page: 1, limit: self.limit,
                                                    chat: chatId, type: self.selectedType.isEmpty ? nil : self.selectedType,
                                                    from: self.effectiveFrom, to: self.effectiveTo,
                                                    sender: self.senderFilter, ext: self.extFilter,
                                                    minSize: self.minSizeBytes, maxSize: self.maxSizeBytes,
                                                    hasAttachments: self.hasAttachmentsFilter, groupOnly: self.groupOnlyFilter)
                guard gen == self.generation, !Task.isCancelled else { return }
                self.apply(res)
                self.loading = false
                Perf.end("search.browse")
            } catch is CancellationError {
                return
            } catch {
                guard gen == self.generation else { return }
                self.failResults((error as? APIError) ?? APIError.network(error.localizedDescription), key: "search.browse")
            }
        }
    }

    private func failResults(_ apiError: APIError, key: String = "search.submit") {
        refiningSemantic = false
        semanticPending = false
        loading = false
        items = []
        total = 0
        page = 1
        pages = 1
        error = apiError
        Perf.end(key)
    }

    private func runSearch(query q: String, gen: Int, requested: SearchMode) async {
        let chat = selectedChatId
        let type = selectedType.isEmpty ? nil : selectedType
        let from = effectiveFrom
        let to = effectiveTo
        let sender = senderFilter
        let ext = extFilter
        let minSize = minSizeBytes
        let maxSize = maxSizeBytes
        let hasAtt = hasAttachmentsFilter
        let group = groupOnlyFilter
        do {
            if requested != .fts {
                let first = try await api.search(query: q, mode: .fts, page: 1, limit: limit,
                                                 chat: chat, type: type, from: from, to: to,
                                                 sender: sender, ext: ext, minSize: minSize, maxSize: maxSize,
                                                 hasAttachments: hasAtt, groupOnly: group)
                guard gen == generation, !Task.isCancelled else { return }
                ftsSnapshot = first
                refiningSemantic = true
                loading = true
                do {
                    let final = try await api.search(query: q, mode: requested, page: 1, limit: limit,
                                                     chat: chat, type: type, from: from, to: to,
                                                     sender: sender, ext: ext, minSize: minSize, maxSize: maxSize,
                                                     hasAttachments: hasAtt, groupOnly: group)
                    guard gen == generation, !Task.isCancelled else { return }
                    let oldFirst = (first.items ?? []).first?.messageId
                    let newFirst = (final.items ?? []).first?.messageId
                    let changed = (first.items ?? []).count > 1 && (final.items ?? []).count > 1 && oldFirst != newFirst
                    // Apply the refined ranking in one shot (no intermediate FTS
                    // list swap), so the rows never visibly jump/reorder.
                    apply(final)
                    reordered = changed
                    firstItems = changed ? (first.items ?? []) : nil
                    semanticPending = false
                    refiningSemantic = false
                    loading = false
                    Perf.end("search.submit")
                    maybeDebugOpenContext()
                } catch is CancellationError {
                    return
                } catch {
                    guard gen == generation else { return }
                    refiningSemantic = false
                    semanticPending = false
                    semanticFailed = true
                    if (first.items ?? []).isEmpty {
                        failResults((error as? APIError) ?? APIError.network(error.localizedDescription))
                    } else {
                        apply(first)
                        loading = false
                        Perf.end("search.submit")
                    }
                }
            } else {
                let res = try await api.search(query: q, mode: .fts, page: 1, limit: limit,
                                               chat: chat, type: type, from: from, to: to,
                                               sender: sender, ext: ext, minSize: minSize, maxSize: maxSize,
                                               hasAttachments: hasAtt, groupOnly: group)
                guard gen == generation, !Task.isCancelled else { return }
                apply(res)
                loading = false
                refiningSemantic = false
                Perf.end("search.submit")
                maybeDebugOpenContext()
            }
        } catch is CancellationError {
            return
        } catch {
            guard gen == generation else { return }
            failResults((error as? APIError) ?? APIError.network(error.localizedDescription))
        }
    }

    private func maybeDebugOpenContext() {
        guard ProcessInfo.processInfo.environment["TREEMOIR_START_CONTEXT"] == "1",
              !debugContextOpened, let first = items.first else { return }
        debugContextOpened = true
        DispatchQueue.main.async { [weak self] in
            self?.openContext(first)
        }
    }

    private func apply(_ res: SearchResponse) {
        items = res.items ?? []
        total = res.total ?? items.count
        page = res.page ?? 1
        pages = res.pages ?? 1
        tookMs = res.tookMs ?? 0
        keywordTotal = res.keywordTotal
        semanticOnlyTotal = res.semanticOnlyTotal ?? 0
        degraded = res.degraded ?? false
        degradedReason = res.degradedReason
        modeUsed = res.modeUsed
        totalCapped = res.totalCapped ?? false
        note = res.note
        loading = false
        refiningSemantic = false
        semanticPending = false
    }

    func loadMore() {
        guard !loadingMore, !loading, viewMode == .results else { return }
        let isBrowse = submittedQuery.isEmpty && browseChatId != nil
        guard isBrowse || !submittedQuery.isEmpty else { return }
        if isBrowse {
            guard page < pages else { return }
        } else {
            guard items.count < total else { return }
        }
        let next = page + 1
        let gen = generation
        let requested = isBrowse ? SearchMode.fts : ((mode == .auto || mode == .hybrid) ? mode : SearchMode.fts)
        let chat = isBrowse ? browseChatId : selectedChatId
        let type = selectedType.isEmpty ? nil : selectedType
        let from = effectiveFrom
        let to = effectiveTo
        let sender = senderFilter
        let ext = extFilter
        let minSize = minSizeBytes
        let maxSize = maxSizeBytes
        let hasAtt = hasAttachmentsFilter
        let group = groupOnlyFilter
        loadingMore = true
        loadMoreError = nil
        Task { [weak self] in
            guard let self else { return }
            do {
                let res = try await self.api.search(query: isBrowse ? "" : self.submittedQuery, mode: requested, page: next,
                                                    limit: self.limit, chat: chat, type: type, from: from, to: to,
                                                    sender: sender, ext: ext, minSize: minSize, maxSize: maxSize,
                                                    hasAttachments: hasAtt, groupOnly: group)
                guard gen == self.generation else { return }
                let seen = Set(self.items.map { $0.id })
                let fresh = (res.items ?? []).filter { !seen.contains($0.id) }
                self.items.append(contentsOf: fresh)
                self.page = res.page ?? next
                self.pages = res.pages ?? self.pages
                self.total = res.total ?? self.total
                self.tookMs = res.tookMs ?? self.tookMs
                self.keywordTotal = res.keywordTotal
                self.semanticOnlyTotal = res.semanticOnlyTotal ?? self.semanticOnlyTotal
                self.degraded = res.degraded ?? self.degraded
                self.modeUsed = res.modeUsed ?? self.modeUsed
                self.totalCapped = res.totalCapped ?? self.totalCapped
                self.loadingMore = false
            } catch is CancellationError {
                self.loadingMore = false
            } catch {
                guard gen == self.generation else { return }
                self.loadingMore = false
                self.loadMoreError = "加载更多没成功，请再试一次"
            }
        }
    }

    func handleEscape() {
        if contextItem != nil {
            closeContext()
            return
        }
        if viewMode == .gallery {
            viewMode = submittedQuery.isEmpty ? .home : .results
            return
        }
        if viewMode == .results {
            resetToHome(clearQuery: true)
            return
        }
        if !query.isEmpty {
            query = ""
        }
    }

    func keepOriginalOrder() {
        if let snap = ftsSnapshot {
            mode = .fts
            apply(snap)
            reordered = false
            firstItems = nil
            semanticPending = false
            semanticFailed = false
            ftsSnapshot = nil
            loading = false
        } else {
            mode = .fts
            performSearch()
        }
    }

    // MARK: Filters

    var effectiveFrom: Int? { customFrom ?? timeRange.fromEpoch() }
    var effectiveTo: Int? { customTo }

    func selectChat(_ chat: ChatSummary?) {
        selectedChatId = chat?.chatId
        selectedChatName = chat?.displayName
        rerunIfNeeded()
    }

    func selectChat(chatId: String, name: String) {
        selectedChatId = chatId
        selectedChatName = name
        rerunIfNeeded()
    }

    func selectType(_ key: String, label: String = "") {
        if key.isEmpty {
            selectedType = ""
            selectedTypeLabel = ""
        } else {
            selectedType = key
            selectedTypeLabel = label
        }
        rerunIfNeeded()
    }

    func selectTimeRange(_ range: TimeRangeFilter) {
        timeRange = range
        customFrom = nil
        customTo = nil
        rerunIfNeeded()
    }

    func applyMoreFilters(_ draft: MoreFiltersDraft) {
        senderFilter = draft.sender.trimmingCharacters(in: .whitespacesAndNewlines)
        extFilter = draft.ext.trimmingCharacters(in: .whitespacesAndNewlines)
        minSizeBytes = SearchModel.kbToBytes(draft.minKB)
        maxSizeBytes = SearchModel.kbToBytes(draft.maxKB)
        hasAttachmentsFilter = draft.hasAttachments
        groupOnlyFilter = draft.groupOnly
        if draft.useDateRange {
            let cal = Calendar.current
            let start = cal.startOfDay(for: min(draft.fromDate, draft.toDate))
            let endDay = cal.startOfDay(for: max(draft.fromDate, draft.toDate))
            customFrom = Int(start.timeIntervalSince1970)
            customTo = Int(endDay.timeIntervalSince1970) + 86399
        } else {
            customFrom = nil
            customTo = nil
        }
        rerunIfNeeded()
    }

    func currentMoreFiltersDraft() -> MoreFiltersDraft {
        var d = MoreFiltersDraft()
        d.sender = senderFilter
        d.ext = extFilter
        if let minSizeBytes { d.minKB = String(Int((Double(minSizeBytes) / 1024.0).rounded())) }
        if let maxSizeBytes { d.maxKB = String(Int((Double(maxSizeBytes) / 1024.0).rounded())) }
        d.hasAttachments = hasAttachmentsFilter
        d.groupOnly = groupOnlyFilter
        if let from = customFrom, let to = customTo {
            d.useDateRange = true
            d.fromDate = Date(timeIntervalSince1970: TimeInterval(from))
            d.toDate = Date(timeIntervalSince1970: TimeInterval(to))
        }
        return d
    }

    static func kbToBytes(_ raw: String) -> Int? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let kb = Double(trimmed), kb >= 0 else { return nil }
        return Int((kb * 1024.0).rounded())
    }

    var hasActiveFilters: Bool {
        selectedChatId != nil || !selectedType.isEmpty || timeRange != .all || customFrom != nil || customTo != nil ||
            !senderFilter.isEmpty || !extFilter.isEmpty || minSizeBytes != nil || maxSizeBytes != nil ||
            hasAttachmentsFilter || groupOnlyFilter
    }

    var activeFilterChips: [ActiveFilterChip] {
        var chips: [ActiveFilterChip] = []
        if let name = selectedChatName ?? selectedChatId {
            chips.append(.init(key: .chat, label: "只看“\(name)”"))
        }
        if !selectedType.isEmpty {
            chips.append(.init(key: .type, label: "只看“\(selectedTypeLabel.isEmpty ? selectedType : selectedTypeLabel)”"))
        }
        if let from = customFrom, let to = customTo {
            let a = TreemoirDateFormat.isoDay(from)
            let b = TreemoirDateFormat.isoDay(to)
            if a == b { chips.append(.init(key: .time, label: a)) }
            else { chips.append(.init(key: .time, label: "\(a) 至 \(b)")) }
        } else if customFrom != nil || customTo != nil {
            chips.append(.init(key: .time, label: "自定义时间"))
        } else if timeRange != .all {
            let label = timeRange == .today ? "今天" : (timeRange == .week ? "近 7 天" : "近 30 天")
            chips.append(.init(key: .time, label: label))
        }
        if !senderFilter.isEmpty {
            chips.append(.init(key: .sender, label: "发送者：\(senderFilter)"))
        }
        if !extFilter.isEmpty {
            chips.append(.init(key: .ext, label: "文件类型：\(extFilter)"))
        }
        if minSizeBytes != nil || maxSizeBytes != nil {
            let a = minSizeBytes.map { String(Int((Double($0) / 1024.0).rounded())) } ?? "0"
            let b = maxSizeBytes.map { String(Int((Double($0) / 1024.0).rounded())) } ?? "不限"
            chips.append(.init(key: .size, label: "大小 \(a)–\(b) KB"))
        }
        if hasAttachmentsFilter {
            chips.append(.init(key: .hasAtt, label: "只看带附件的消息"))
        }
        if groupOnlyFilter {
            chips.append(.init(key: .group, label: "只看群聊"))
        }
        return chips
    }

    func removeFilter(_ key: ActiveFilterChip.Key) {
        switch key {
        case .chat: selectedChatId = nil; selectedChatName = nil
        case .type: selectedType = ""; selectedTypeLabel = ""
        case .time: customFrom = nil; customTo = nil; timeRange = .all
        case .sender: senderFilter = ""
        case .ext: extFilter = ""
        case .size: minSizeBytes = nil; maxSizeBytes = nil
        case .hasAtt: hasAttachmentsFilter = false
        case .group: groupOnlyFilter = false
        }
        rerunIfNeeded()
    }

    func clearFilters() {
        selectedChatId = nil
        selectedChatName = nil
        selectedType = ""
        selectedTypeLabel = ""
        timeRange = .all
        customFrom = nil
        customTo = nil
        senderFilter = ""
        extFilter = ""
        minSizeBytes = nil
        maxSizeBytes = nil
        hasAttachmentsFilter = false
        groupOnlyFilter = false
        rerunIfNeeded()
    }

    private func rerunIfNeeded() {
        guard viewMode == .results else { return }
        if !submittedQuery.isEmpty {
            query = submittedQuery
            performSearch()
        } else if let chatId = selectedChatId, let name = selectedChatName ?? selectedChatId {
            browseChat(chatId: chatId, chatName: name)
        }
    }

    // MARK: Context panel

    func openContext(_ item: SearchItem) {
        Perf.begin("context.open")
        contextGeneration &+= 1
        let generation = contextGeneration
        contextItem = item
        context = nil
        contextError = nil
        contextLoading = true
        contextLoadingOlder = false
        contextLoadingNewer = false
        contextOlderError = nil
        contextNewerError = nil
        guard let mid = item.messageId, !mid.isEmpty else {
            contextLoading = false
            contextError = "这条消息缺少 message_id，无法查看上下文"
            return
        }
        Task { [weak self] in
            guard let self else { return }
            do {
                let res = try await self.api.message(messageId: mid, context: 10, beforeLimit: 10, afterLimit: 10)
                guard self.contextGeneration == generation, self.contextItem?.id == item.id else { return }
                self.context = res
                self.contextLoading = false
                Perf.end("context.open")
            } catch {
                guard self.contextGeneration == generation, self.contextItem?.id == item.id else { return }
                self.contextLoading = false
                let apiError = (error as? APIError) ?? APIError.network(error.localizedDescription)
                Perf.count("context.open.error")
                self.contextError = "这段上下文没读出来，请稍后再试"
                _ = apiError.technicalDetail
            }
        }
    }

    func openContextByMessageId(_ messageId: String, chatId: String? = nil,
                                chatName: String? = nil, content: String? = nil) {
        guard !messageId.isEmpty else { return }
        let item = SearchItem.contextStub(messageId: messageId, chatId: chatId, chatName: chatName, content: content)
        viewMode = .results
        submittedQuery = ""
        loading = false
        loadingMore = false
        refiningSemantic = false
        error = nil
        loadMoreError = nil
        items = [item]
        total = 1
        page = 1
        pages = 1
        closeContext()
        openContext(item)
    }

    func loadOlderContext() {
        guard let ctx = context, let item = contextItem,
              let mid = item.messageId, !mid.isEmpty,
              let neighbors = ctx.context,
              neighbors.hasMoreBefore == true,
              let cursor = neighbors.olderCursor, !cursor.isEmpty,
              !contextLoadingOlder, !contextLoadingNewer else { return }
        contextLoadingOlder = true
        contextOlderError = nil
        Perf.begin("context.older")
        let generation = contextGeneration
        Task { [weak self] in
            guard let self else { return }
            do {
                let res = try await self.api.message(messageId: mid, context: 0,
                                                     beforeLimit: 20, afterLimit: 0, olderCursor: cursor)
                guard self.contextGeneration == generation, self.contextItem?.id == item.id else { return }
                if let old = self.context, let fresh = res.context {
                    var seen = Set<String>()
                    var merged: [ContextMessage] = []
                    for m in (fresh.before ?? []) + (old.context?.before ?? []) where seen.insert(m.id).inserted {
                        merged.append(m)
                    }
                    let nb = MessageContextNeighbors(
                        before: merged, after: old.context?.after,
                        hasMoreBefore: fresh.hasMoreBefore ?? false,
                        hasMoreAfter: old.context?.hasMoreAfter,
                        olderCursor: fresh.olderCursor, newerCursor: old.context?.newerCursor)
                    self.context = MessageContextResponse(message: old.message, context: nb, attachments: old.attachments)
                }
                self.contextLoadingOlder = false
                Perf.end("context.older")
            } catch {
                guard self.contextGeneration == generation, self.contextItem?.id == item.id else { return }
                self.contextLoadingOlder = false
                Perf.count("context.older.error")
                self.contextOlderError = "加载更早的消息没成功，请稍后重试"
            }
        }
    }

    func loadNewerContext() {
        guard let ctx = context, let item = contextItem,
              let mid = item.messageId, !mid.isEmpty,
              let neighbors = ctx.context,
              neighbors.hasMoreAfter == true,
              let cursor = neighbors.newerCursor, !cursor.isEmpty,
              !contextLoadingOlder, !contextLoadingNewer else { return }
        contextLoadingNewer = true
        contextNewerError = nil
        Perf.begin("context.newer")
        let generation = contextGeneration
        Task { [weak self] in
            guard let self else { return }
            do {
                let res = try await self.api.message(messageId: mid, context: 0,
                                                     beforeLimit: 0, afterLimit: 20, newerCursor: cursor)
                guard self.contextGeneration == generation, self.contextItem?.id == item.id else { return }
                if let old = self.context, let fresh = res.context {
                    var seen = Set<String>()
                    var merged: [ContextMessage] = []
                    for m in (old.context?.after ?? []) + (fresh.after ?? []) where seen.insert(m.id).inserted {
                        merged.append(m)
                    }
                    let nb = MessageContextNeighbors(
                        before: old.context?.before, after: merged,
                        hasMoreBefore: old.context?.hasMoreBefore,
                        hasMoreAfter: fresh.hasMoreAfter ?? false,
                        olderCursor: old.context?.olderCursor, newerCursor: fresh.newerCursor)
                    self.context = MessageContextResponse(message: old.message, context: nb, attachments: old.attachments)
                }
                self.contextLoadingNewer = false
                Perf.end("context.newer")
            } catch {
                guard self.contextGeneration == generation, self.contextItem?.id == item.id else { return }
                self.contextLoadingNewer = false
                Perf.count("context.newer.error")
                self.contextNewerError = "加载更晚的消息没成功，请稍后重试"
            }
        }
    }
    func closeContext() {
        contextGeneration &+= 1
        contextItem = nil
        context = nil
        contextLoading = false
        contextError = nil
        contextLoadingOlder = false
        contextLoadingNewer = false
        contextOlderError = nil
        contextNewerError = nil
    }
}

// MARK: - Welcome model

@MainActor
final class WelcomeModel: ObservableObject {
    let api: APIClient
    @Published var step: WelcomeStep = .welcome
    @Published var status: WelcomeStatus?
    @Published var loading = false
    @Published var rechecking = false
    @Published var saving = false
    @Published var errorText: String?
    @Published var loaded = false

    init(api: APIClient) {
        self.api = api
    }

    var checks: [WelcomeCheck] { status?.checks ?? [] }

    func open(step: WelcomeStep?) {
        if let step { self.step = step }
        Task { await load() }
    }

    func load() async {
        if loading { return }
        loading = true
        errorText = nil
        do {
            status = try await api.welcome()
            loaded = true
        } catch {
            let apiError = (error as? APIError) ?? APIError.network(error.localizedDescription)
            errorText = apiError.detail
        }
        loading = false
    }

    func recheck() {
        guard !rechecking else { return }
        rechecking = true
        errorText = nil
        Task {
            do {
                status = try await api.welcomeRecheck()
                loaded = true
            } catch {
                let apiError = (error as? APIError) ?? APIError.network(error.localizedDescription)
                errorText = apiError.detail
            }
            rechecking = false
        }
    }

    func complete(skipped: Bool) async -> Bool {
        guard !saving else { return false }
        saving = true
        errorText = nil
        do {
            status = try await api.welcomeComplete(skipped: skipped, via: skipped ? "native-skip" : "native")
            saving = false
            return true
        } catch {
            let apiError = (error as? APIError) ?? APIError.network(error.localizedDescription)
            errorText = apiError.detail
            saving = false
            return false
        }
    }
}

// MARK: - Welcome window controller (AppKit window hosting SwiftUI)

@MainActor
final class WelcomeWindowController: NSObject, NSWindowDelegate {
    private let app: AppState
    private var window: NSWindow?

    init(app: AppState) {
        self.app = app
        super.init()
    }

    func show() {
        if window == nil {
            let root = WelcomeWizardView(welcome: app.welcome).environmentObject(app)
            let hosting = NSHostingController(rootView: root)
            let w = NSWindow(contentViewController: hosting)
            w.title = "欢迎使用 Treemoir"
            w.styleMask = [.titled, .closable, .miniaturizable]
            w.setContentSize(NSSize(width: 780, height: 660))
            w.minSize = NSSize(width: 720, height: 600)
            w.isReleasedWhenClosed = false
            w.identifier = NSUserInterfaceItemIdentifier("treemoir.welcome")
            w.delegate = self
            w.center()
            w.setFrameAutosaveName("TreemoirWelcomeWindow")
            window = w
        }
        if ProcessInfo.processInfo.environment["TREEMOIR_BATCH_SHOTS"] == nil {
            NSApp.activate(ignoringOtherApps: true)
        }
        window?.makeKeyAndOrderFront(nil)
    }

    func hide() {
        window?.orderOut(nil)
    }
}
