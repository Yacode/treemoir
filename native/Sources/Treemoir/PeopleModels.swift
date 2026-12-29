import Foundation
import SwiftUI

// MARK: - List models

struct PersonCategory: Decodable, Identifiable, Hashable {
    let key: String
    let label: String?
    let count: Int?
    var id: String { key }
    var displayLabel: String { label ?? key }
}

struct PersonAffiliation: Decodable, Identifiable, Hashable {
    let key: String
    let label: String?
    let domain: String?
    let color: String?
    var id: String { key }
    var displayLabel: String { label ?? key }
}

struct PersonStats: Decodable, Hashable {
    let total: Int?
    let me: Int?
    let other: Int?
    let first: String?
    let last: String?
    let firstTs: Int?
    let lastTs: Int?
    let me2026: Int?
    let bucket: String?
    let groupTotal: Int?
    let groups: Int?
    let activeDays: Int?
    let textTotal: Int?
}

struct PersonSummary: Decodable, Identifiable, Hashable {
    let id: String
    let rank: Int?
    let name: String?
    let displayName: String?
    let shortName: String?
    let wxid: String?
    let chatId: String?
    let relationType: String?
    let relationTypeLabel: String?
    let relationLabel: String?
    let confidence: String?
    let summary: String?
    let affiliation: String?
    let affiliationLabel: String?
    let affiliationDomain: String?
    let affiliationColor: String?
    let tags: [String]?
    let isSelf: Bool?
    let source: String?
    let fieldCount: Int?
    let total: Int?
    let groupTotal: Int?
    let stats: PersonStats?

    var title: String {
        let d = (displayName?.isEmpty == false) ? displayName! : (name ?? id)
        return sanitizePersonName(d)
    }
    var subtitle: String {
        if isSelf == true { return "本人" }
        let label = (relationLabel?.isEmpty == false) ? relationLabel! : (relationTypeLabel ?? "")
        return label.replacingOccurrences(of: "未分类", with: "还没标注")
    }
}

func sanitizePersonName(_ name: String) -> String {
    let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.isEmpty { return "未命名联系人" }
    if trimmed.lowercased().hasPrefix("wxid_") && !trimmed.contains(" ") { return "未命名联系人" }
    return trimmed
}

struct PeopleListResponse: Decodable {
    let ok: Bool?
    let items: [PersonSummary]?
    let total: Int?
    let categories: [PersonCategory]?
    let affiliations: [PersonAffiliation]?
    let brief: Bool?
    let offset: Int?
    let limit: Int?
    let error: String?
    let message: String?
}

struct PeopleOverview: Decodable {
    let persons: Int?
    let groups: Int?
    let relationships: Int?
    let groupLinks: Int?
    let withFields: Int?
    let totalMessages: Int?
    let updated: PeopleOverviewUpdated?
}

struct PeopleOverviewUpdated: Decodable {
    let at: Int?
    let seconds: Double?
    let persons: Int?
}

struct PeopleOverviewResponse: Decodable {
    let ok: Bool?
    let overview: PeopleOverview?
}

// MARK: - Detail models

struct PersonFieldLines: Decodable {
    let lines: [String]

    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let arr = try? c.decode([String].self) {
            lines = arr
        } else if let s = try? c.decode(String.self) {
            lines = s.split(separator: "\n").map(String.init)
        } else {
            lines = []
        }
    }
}

struct PersonAlias: Decodable, Hashable {
    let id: Int?
    let alias: String?
    let kind: String?
    let groupId: String?
    let firstSeen: String?
    let lastSeen: String?
    let count: Int?
    let note: String?
    var stableId: String { "\(id ?? 0)-\(alias ?? "")" }
}

struct PersonGroupRef: Decodable, Identifiable, Hashable {
    let chatId: String?
    let groupName: String?
    let msgCount: Int?
    let rank: Int?
    let groupNickname: String?
    let role: String?
    var id: String { (chatId ?? groupName ?? "") + "\(msgCount ?? 0)" }
}

struct PersonRelationship: Decodable, Hashable {
    let id: Int?
    let sourceId: String?
    let targetId: String?
    let sourceName: String?
    let targetName: String?
    let otherId: String?
    let otherName: String?
    let kind: String?
    let kindLabel: String?
    let label: String?
    let tier: String?
    let strength: Double?
    let confirmed: Bool?
    let note: String?
    var stableId: String { "\(id ?? 0)" }
    var identityKey: String { stableId }
}

struct PersonAIEvidenceRef: Decodable, Hashable {
    let quote: String?
    let date: String?
    let sender: String?
    let messageId: String?
    let period: String?
}

struct PersonStoryChapter: Decodable, Hashable {
    let period: String?
    let title: String?
    let text: String?
}

struct PeopleAIProfilePrivacy: Decodable, Hashable {
    let name: String?
    let model: String?
    let host: String?
    let baseUrl: String?
    let isLocal: Bool?
    let mode: String?
    let modeLabel: String?
    let display: String?
    let notice: String?
}

struct PeopleAIPreviewResponse: Decodable {
    let ok: Bool?
    let personId: String?
    let title: String?
    let profile: PeopleAIProfilePrivacy?
    let profileName: String?
    let model: String?
    let host: String?
    let isLocal: Bool?
    let mode: String?
    let modeLabel: String?
    let profileDisplay: String?
    let notice: String?
    let sampleChars: Int?
    let promptChars: Int?
    let maxExcerptChars: Int?
    let redactionEnabled: Bool?
    let sampledMessages: Int?
    let totalTextMessages: Int?
    let historyYears: [String]?
    let systemSummary: String?
    let prompt: String?
    let message: String?
}

struct PersonAIResult: Decodable, Hashable {
    let relationshipType: String?
    let relationshipLabel: String?
    let closeness: Double?
    let summary: String?
    let howTheyCallMe: [String]?
    let howICallThem: [String]?
    let recentFocus: [String]?
    let notes: [String]?
    let story: String?
    let storyChapters: [PersonStoryChapter]?
    let storyScope: String?
    let evidence: [String]?
    let evidenceRefs: [PersonAIEvidenceRef]?
    let suggestedTags: [String]?
}

struct PersonAI: Decodable, Hashable {
    let result: PersonAIResult?
    let model: String?
    let status: String?
    let error: String?
    let updatedAt: Int?
    let profileId: Int?
    let confirmed: Bool?
    let edited: Bool?
    let editedFields: [String]?
    let ignoredTags: [String]?
}

struct PersonBasicStats: Decodable, Hashable {
    let topHour: Int?
    let topType: String?
    let topTypeKey: Int?
}

struct PersonFacts: Decodable, Hashable {
    let window: String?
    let windowLabel: String?
    let lastContactTs: Int?
    let interactions: Int?
    let me: Int?
    let other: Int?
    let firstTs: Int?
    let groupCount: Int?
    let topHour: Int?
    let topType: String?
}

struct PersonTrendPoint: Decodable, Hashable {
    let key: String?
    let ym: String?
    let period: String?
    let unit: String?
    let label: String?
    let relationIndex: Double?
    let relationMeToThem: Double?
    let relationThemToMe: Double?
    let interactionIndex: Double?
    let interactionMeToThem: Double?
    let interactionThemToMe: Double?
    let contactIndex: Double?
    let emotionIndex: Double?
    let emotionSelfIndex: Double?
    let emotionOtherIndex: Double?
    let negativeIndex: Double?
    let negativeEffect: Double?
    let closeness: Double?
    let hasData: Bool?
}

struct PersonTrendSummary: Decodable, Hashable {
    let relationIndex: Double?
    let interactionIndex: Double?
    let emotionIndex: Double?
    let current: Double?
    let delta: Double?
    let high: Double?
    let low: Double?
    let points: Int?
}

struct PersonTrend: Decodable, Hashable {
    let window: String?
    let windowLabel: String?
    let unit: String?
    let basis: String?
    let count: Int?
    let months: [PersonTrendPoint]?
    let summary: PersonTrendSummary?
}

struct PersonDimensionPoint: Decodable, Hashable {
    let period: String?
    let label: String?
    let unit: String?
    let hasData: Bool?
    let experience: Double?
    let interests: Double?
    let support: Double?
    let valuesScore: Double?
    let friendshipTotal: Double?
    let physical: Double?
    let moral: Double?
    let loveTotal: Double?
    let confidence: String?
    let physicalConfirmed: Int?
    let moralConfirmed: Int?
    let loveEligible: Int?
    let loveState: String?
}

struct PersonDimensionEvidence: Decodable, Hashable {
    let dim: String?
    let ts: Int?
    let sender: String?
    let snippet: String?
}

struct PersonDimensions: Decodable, Hashable {
    let period: String?
    let latest: PersonDimensionPoint?
    let trend: [PersonDimensionPoint]?
    let evidence: [PersonDimensionEvidence]?
    let window: String?
    let windowLabel: String?
    let unit: String?
}

struct PersonWindowStats: Decodable, Hashable {
    let unit: String?
    let total: Int?
    let me: Int?
    let other: Int?
    let first: String?
    let last: String?
    let activeDays: Int?
    let activeMonths: Int?
}

struct PersonPrecision: Decodable, Hashable {
    let sampleSize: Int?
    let effectiveSampleSize: Int?
    let activeDays: Int?
    let confidence: String?
    let note: String?
    let noiseRatio: Double?
    let burstRatio: Double?
    let calibrated: Bool?
    let version: String?
}

struct PersonChanges: Decodable, Hashable {
    let basis: String?
    let deltaUnit: String?
    let currentStart: String?
    let currentEnd: String?
    let previousStart: String?
    let previousEnd: String?
    let relationCurrent: Double?
    let relationPrev: Double?
    let relationDelta: Double?
    let interactionCurrent: Double?
    let interactionPrev: Double?
    let interactionDelta: Double?
    let emotionCurrent: Double?
    let emotionPrev: Double?
    let emotionDelta: Double?
}

struct PersonDetail: Decodable {
    let id: String
    let rank: Int?
    let name: String?
    let displayName: String?
    let shortName: String?
    let wxid: String?
    let chatId: String?
    let relationType: String?
    let relationTypeLabel: String?
    let relationLabel: String?
    let confidence: String?
    let summary: String?
    let affiliation: String?
    let affiliationLabel: String?
    let affiliationDomain: String?
    let affiliationColor: String?
    let effectiveAffiliationLabel: String?
    let effectiveAffiliationColor: String?
    let stats: PersonStats?
    let tags: [String]?
    let isSelf: Bool?
    let source: String?
    let fieldCount: Int?
    let total: Int?
    let groupTotal: Int?
    let fields: [String: PersonFieldLines]?
    let evidence: [String]?
    let aliases: [PersonAlias]?
    let groups: [PersonGroupRef]?
    let totalInteraction: Double?
    let reciprocity: Double?
    let effectivePrivate: Double?
    let negativeEffect: Double?
    let activeMonths: Int?
    let inactiveDays: Double?
    let recencyFactor: Double?
    let continuityFactor: Double?
    let emotionLabel: String?
    let emotionIndex: Double?
    let emotionSelfLabel: String?
    let emotionSelfIndex: Double?
    let emotionOtherLabel: String?
    let emotionOtherIndex: Double?
    let negativeIndex: Double?
    let relationIndex: Double?
    let interactionIndex: Double?
    let relationMeToThem: Double?
    let relationThemToMe: Double?
    let interactionMeToThem: Double?
    let interactionThemToMe: Double?
    let contactIndex: Double?
    let closeness: Double?
    let closenessRank: Int?
    let effectiveDensity: Double?
    let effectiveCount: Double?
    let effectiveDensityScore: Double?
    let longestGapDays: Int?
    let windowDays: Int?
    let activeDays: Int?
    let hasData: Bool?
    let window: String?
    let windowLabel: String?
    let lastTs: Int?
    let lastContactTs: Int?
    let ai: PersonAI?
    let trend: PersonTrend?
    let dimensions: PersonDimensions?
    let windowStats: PersonWindowStats?
    let facts: PersonFacts?
    let basicStats: PersonBasicStats?
    let precision: PersonPrecision?
    let changes: PersonChanges?
    let relationships: [PersonRelationship]?
    let closenessBreakdown: [PersonClosenessBreakdown]?

    var title: String {
        let d = (displayName?.isEmpty == false) ? displayName! : (name ?? id)
        return sanitizePersonName(d)
    }
    var fieldSections: [(key: String, lines: [String])] {
        guard let fields else { return [] }
        return fields.keys.sorted { a, b in
            let order = ["身份": 0, "叫法": 1, "与我的关系": 2, "家庭情况": 3, "职业/角色": 4, "年龄": 5, "地域": 6]
            let ia = order[a] ?? 99, ib = order[b] ?? 99
            return ia == ib ? a < b : ia < ib
        }.map { ($0, fields[$0]?.lines ?? []) }.filter { !$0.lines.isEmpty }
    }
}

struct PersonClosenessBreakdown: Decodable, Hashable {
    let chatId: String?
    let name: String?
    let memberCount: Int?
    let contribution: Double?
}

struct PersonResponse: Decodable {
    let ok: Bool?
    let person: PersonDetail?
    let error: String?
    let message: String?
}

struct PeopleAIJob: Decodable {
    let id: Int?
    let status: String?
    let scope: String?
    let profileId: Int?
    let total: Int?
    let done: Int?
    let failed: Int?
    let current: String?
    let lastError: String?
    let startedAt: Int?
    let finishedAt: Int?
    let updatedAt: Int?
}

struct PeopleAIJobResponse: Decodable {
    let ok: Bool?
    let job: PeopleAIJob?
}

struct PeopleAIGenerateResponse: Decodable {
    let ok: Bool?
    let cached: Bool?
    let personId: String?
    let ai: PersonAIResult?
    let model: String?
    let updatedAt: Int?
    let error: String?
    let message: String?
    let personAi: PersonAI?
}

struct PeoplePersonActionResponse: Decodable {
    let ok: Bool?
    let ai: PersonAI?
    let tags: [String]?
    let person: PersonDetail?
    let message: String?
}

struct PeopleAIBatchResponse: Decodable {
    let ok: Bool?
    let job: PeopleAIJob?
    let total: Int?
    let error: String?
    let message: String?
}

struct PeopleCandidate: Decodable, Identifiable, Hashable {
    let chatId: String
    let name: String?
    let kind: String?
    let msgCount: Int?
    let lastTs: Int?
    var id: String { chatId }
    var displayName: String { sanitizePersonName(name ?? chatId) }
}

struct PeopleCandidatesResponse: Decodable {
    let ok: Bool?
    let items: [PeopleCandidate]?
}

struct PeopleRefreshResponse: Decodable {
    let ok: Bool?
    let refreshed: Int?
    let seconds: Double?
    let error: String?
    let message: String?
}

// MARK: - People model

@MainActor
final class PeopleModel: ObservableObject {
    let api: APIClient

    @Published var items: [PersonSummary] = []
    @Published var total = 0
    @Published var categories: [PersonCategory] = []
    @Published var affiliations: [PersonAffiliation] = []
    @Published var overview: PeopleOverview?

    @Published var query = ""
    @Published var category = ""
    @Published var relationFilter = ""
    @Published var tagFilter = ""
    @Published var groupOnly = false
    @Published var hasNote = false
    @Published var hasAI = false
    @Published var sort = "rank"

    @Published var loadingList = false
    @Published var loadingMore = false
    @Published var listError: String?
    @Published var listLoaded = false

    @Published var selectedId: String?
    @Published var detail: PersonDetail?
    @Published var detailWindow = "12m"
    @Published var loveEnabledIds: Set<String> = []
    @Published var loadingDetail = false
    @Published var detailSlowLoading = false
    @Published var detailError: String?

    @Published var aiJob: PeopleAIJob?
    @Published var aiGenerating = false
    @Published var aiError: String?
    @Published var focusedBanner: String?
    @Published var toastMessage: String?

    let pageSize = 80
    private var listTask: Task<Void, Never>?
    private var detailTask: Task<Void, Never>?
    private var detailSlowTask: Task<Void, Never>?
    private var detailCache: [String: PersonDetail] = [:]
    private var pendingWindowPerf = false
    private var started = false
    private var debugSelectID: String?

    init(api: APIClient) {
        self.api = api
        if let q = ProcessInfo.processInfo.environment["TREEMOIR_PEOPLE_QUERY"], !q.isEmpty {
            query = q
        }
        if let c = ProcessInfo.processInfo.environment["TREEMOIR_PEOPLE_CATEGORY"], !c.isEmpty {
            category = c
        }
        if let s = ProcessInfo.processInfo.environment["TREEMOIR_PEOPLE_SORT"], !s.isEmpty {
            sort = s
        }
        if let savedWindow = UserDefaults.standard.string(forKey: PeopleModel.windowDefaultsKey),
           PeopleModel.windowKeys.contains(savedWindow) {
            detailWindow = savedWindow
        }
        if let w = ProcessInfo.processInfo.environment["TREEMOIR_PEOPLE_WINDOW"], !w.isEmpty {
            detailWindow = w
        }
        if let id = ProcessInfo.processInfo.environment["TREEMOIR_PEOPLE_ID"], !id.isEmpty {
            debugSelectID = id
        }
        let savedLove = UserDefaults.standard.stringArray(forKey: PeopleModel.loveDefaultsKey) ?? []
        loveEnabledIds = Set(savedLove)
    }

    static let loveDefaultsKey = "treemoir.people.love.enabledIds"
    static let windowDefaultsKey = "treemoir.people.globalWindow"
    static let windowKeys: Set<String> = ["1m", "3m", "6m", "12m", "2y", "3y", "5y", "all"]

    func isLoveEnabled(for id: String) -> Bool {
        loveEnabledIds.contains(id)
    }

    func setLoveEnabled(_ enabled: Bool, for id: String) {
        var next = loveEnabledIds
        if enabled { next.insert(id) } else { next.remove(id) }
        guard next != loveEnabledIds else { return }
        loveEnabledIds = next
        UserDefaults.standard.set(Array(next).sorted(), forKey: PeopleModel.loveDefaultsKey)
        if selectedId == id {
            select(id: id, window: detailWindow, force: true)
        }
    }

    var hasMore: Bool { items.count < total }

    func startIfNeeded() {
        guard !started else { return }
        started = true
        Task {
            await loadInitial()
            if let job = try? await api.peopleAIJob() { aiJob = job.job }
        }
    }

    func loadInitial() async {
        async let list: () = reloadList(reset: true)
        async let ov: () = loadOverview()
        _ = await (list, ov)
    }

    func loadOverview() async {
        do {
            overview = try await api.peopleOverview().overview
        } catch { /* KPI 读取失败不阻塞人物列表 */ }
    }

    func reloadList(reset: Bool = true) {
        listTask?.cancel()
        let snapshotQuery = query
        let snapshotCategory = category
        let snapshotRelation = relationFilter
        let snapshotTag = tagFilter
        let snapshotGroup = groupOnly
        let snapshotNote = hasNote
        let snapshotAI = hasAI
        let snapshotSort = sort
        let snapshotWindow = detailWindow
        let off = reset ? 0 : items.count
        if reset {
            loadingList = true
            loadingMore = false
            listError = nil
        } else {
            guard !loadingMore, !loadingList else { return }
            loadingMore = true
        }
        listTask = Task { [weak self] in
            guard let self else { return }
            do {
                let res = try await self.api.peopleList(q: snapshotQuery, category: snapshotCategory,
                                                        relation: snapshotRelation, tag: snapshotTag,
                                                        groupOnly: snapshotGroup, hasNote: snapshotNote,
                                                        hasAI: snapshotAI, sort: snapshotSort,
                                                        window: snapshotWindow, offset: off,
                                                        limit: self.pageSize, brief: true)
                guard !Task.isCancelled else { return }
                guard self.query == snapshotQuery, self.category == snapshotCategory,
                      self.relationFilter == snapshotRelation, self.tagFilter == snapshotTag,
                      self.groupOnly == snapshotGroup, self.hasNote == snapshotNote,
                      self.hasAI == snapshotAI, self.sort == snapshotSort,
                      self.detailWindow == snapshotWindow else { return }
                let newItems = res.items ?? []
                if reset {
                    self.items = newItems
                } else {
                    let seen = Set(self.items.map { $0.id })
                    self.items.append(contentsOf: newItems.filter { !seen.contains($0.id) })
                }
                self.total = res.total ?? self.items.count
                if let cats = res.categories, !cats.isEmpty { self.categories = cats }
                if let affs = res.affiliations { self.affiliations = affs }
                self.loadingList = false
                self.loadingMore = false
                self.listLoaded = true
                self.listError = nil
                if reset {
                    if let debugID = self.debugSelectID {
                        self.debugSelectID = nil
                        self.select(id: debugID, window: nil, force: true)
                    } else if let sel = self.selectedId, self.items.contains(where: { $0.id == sel }) {
                        // keep current selection
                    } else if let first = self.items.first {
                        self.select(id: first.id, window: nil, force: true)
                    } else {
                        self.selectedId = nil
                        self.detail = nil
                    }
                }
            } catch is CancellationError {
                return
            } catch {
                guard !Task.isCancelled else { return }
                let apiError = (error as? APIError) ?? APIError.network(error.localizedDescription)
                if reset {
                    self.loadingList = false
                    self.listError = apiError.detail
                    self.listLoaded = true
                } else {
                    self.loadingMore = false
                    self.toastMessage = "加载更多没成功，请再试一次"
                }
            }
        }
    }

    func loadMore() {
        guard hasMore, !loadingList, !loadingMore else { return }
        reloadList(reset: false)
    }

    private func cacheKey(id: String, window: String, love: Bool) -> String {
        "\(id)|\(window)|\(love ? 1 : 0)"
    }

    func select(id: String, window: String? = nil, force: Bool = false, clearDetail: Bool = false) {
        if !force, selectedId == id, window == nil, detail != nil { return }
        selectedId = id
        if let window { detailWindow = window }
        let win = detailWindow
        let includeLove = isLoveEnabled(for: id)
        let key = cacheKey(id: id, window: win, love: includeLove)
        if let cached = detailCache[key] {
            // Same person/window/love state previously loaded: show it at once,
            // then refresh quietly in the background.
            detail = cached
        }
        // Keep the previous detail visible (dimmed + thin progress after 150 ms)
        // instead of blanking the pane with a full-height spinner.
        detailTask?.cancel()
        detailSlowTask?.cancel()
        loadingDetail = true
        detailSlowLoading = false
        detailError = nil
        Perf.begin("people.detail")
        detailSlowTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 150_000_000)
            guard !Task.isCancelled else { return }
            if self?.loadingDetail == true { self?.detailSlowLoading = true }
        }
        detailTask = Task { [weak self] in
            guard let self else { return }
            do {
                let res = try await self.api.person(id: id, window: win, includeLove: includeLove)
                guard !Task.isCancelled, self.selectedId == id, self.detailWindow == win,
                      self.isLoveEnabled(for: id) == includeLove else { return }
                if let p = res.person {
                    self.detailCache[key] = p
                    self.detail = p
                    self.detailError = nil
                } else {
                    self.detail = nil
                    self.detailError = "人物不存在"
                }
                self.loadingDetail = false
                self.detailSlowLoading = false
                Perf.end("people.detail")
                if self.pendingWindowPerf {
                    self.pendingWindowPerf = false
                    Perf.end("people.window")
                }
            } catch is CancellationError {
                return
            } catch {
                guard !Task.isCancelled, self.selectedId == id else { return }
                let apiError = (error as? APIError) ?? APIError.network(error.localizedDescription)
                self.loadingDetail = false
                self.detailSlowLoading = false
                self.detail = nil
                self.detailError = apiError.detail
                Perf.end("people.detail")
                if self.pendingWindowPerf {
                    self.pendingWindowPerf = false
                    Perf.end("people.window")
                }
            }
        }
    }

    func changeWindow(_ window: String) {
        guard detailWindow != window, PeopleModel.windowKeys.contains(window) else { return }
        detailWindow = window
        UserDefaults.standard.set(window, forKey: PeopleModel.windowDefaultsKey)
        if sort == "density" || sort == "closeness" {
            reloadList(reset: true)
        }
        pendingWindowPerf = true
        Perf.begin("people.window")
        if let id = selectedId {
            // Keep the previous content visible while the new window loads; the
            // pane dims slightly and shows a thin progress indicator after 150 ms.
            select(id: id, window: window, force: true)
        } else {
            pendingWindowPerf = false
            Perf.end("people.window")
        }
    }

    func handleFocusFromContext(_ name: String?) async {
        guard let raw = name?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else { return }
        focusedBanner = raw
        query = raw
        category = ""
        sort = "rank"
        reloadList(reset: true)
    }

    func clearFocusBanner() {
        focusedBanner = nil
    }

    var hasActiveFilters: Bool {
        !relationFilter.isEmpty || !tagFilter.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ||
            groupOnly || hasNote || hasAI
    }

    func clearFilters() {
        relationFilter = ""
        tagFilter = ""
        groupOnly = false
        hasNote = false
        hasAI = false
        reloadList(reset: true)
    }

    func applyFilters() {
        reloadList(reset: true)
    }

    func previewAI(id: String? = nil, scope: String? = nil, limit: Int? = nil,
                   redactSensitive: Bool = true, remoteLimit: Int = AIPrivacy.defaultRemoteLimit,
                   egressRedact: Bool = true) async throws -> PeopleAIPreviewResponse {
        try await api.peopleAIPreview(id: id, scope: scope, limit: limit,
                                      redactSensitive: redactSensitive, remoteLimit: remoteLimit,
                                      egressRedact: egressRedact)
    }

    func generateAI(force: Bool = true, redactSensitive: Bool = true,
                    remoteLimit: Int = AIPrivacy.defaultRemoteLimit,
                    egressRedact: Bool = true) async -> Bool {
        guard let id = selectedId, !aiGenerating else { return false }
        aiGenerating = true
        aiError = nil
        defer { aiGenerating = false }
        do {
            let res = try await api.peopleAIGenerate(id: id, force: force,
                                                     redactSensitive: redactSensitive,
                                                     remoteLimit: remoteLimit,
                                                     egressRedact: egressRedact)
            if res.ok == false || res.ai == nil {
                let msg = res.message?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                aiError = !msg.isEmpty ? msg : (res.error?.isEmpty == false ? res.error! : "人物故事没写成，请稍后再试")
                toastMessage = aiError
                return false
            }
            if let ai = res.ai {
                let updated = res.personAi ?? PersonAI(result: ai, model: res.model, status: "ok", error: "",
                                                       updatedAt: res.updatedAt, profileId: detail?.ai?.profileId,
                                                       confirmed: detail?.ai?.confirmed, edited: detail?.ai?.edited,
                                                       editedFields: detail?.ai?.editedFields, ignoredTags: detail?.ai?.ignoredTags)
                if let current = detail, current.id == id {
                    detail = detailWithAI(current, ai: updated)
                }
                toastMessage = res.cached == true ? "人物故事已生成（沿用之前的结果）" : "人物故事写好了"
                return true
            }
            aiError = "人物故事没写成，请稍后再试"
            toastMessage = aiError
            return false
        } catch let error as APIError {
            // Backend returns humanized copy in `message`; distinguish client
            // timeout / connection failures instead of swallowing every error.
            switch error {
            case .timeout:
                aiError = "AI 写得太久，等待超过客户端时限；请稍后再试。"
            case .network:
                aiError = "连不上 AI 服务或本机后台，请检查网络后重试。"
            case .server(_, let message):
                let msg = message.trimmingCharacters(in: .whitespacesAndNewlines)
                aiError = msg.isEmpty ? "人物故事没写成，请稍后再试。" : msg
            default:
                aiError = "人物故事没写成，请稍后再试。"
            }
            toastMessage = aiError
            return false
        } catch {
            aiError = "人物故事没写成，请稍后再试。"
            toastMessage = aiError
            return false
        }
    }

    private func detailWithAI(_ p: PersonDetail, ai: PersonAI) -> PersonDetail {
        PersonDetail(id: p.id, rank: p.rank, name: p.name, displayName: p.displayName, shortName: p.shortName,
                     wxid: p.wxid, chatId: p.chatId, relationType: p.relationType, relationTypeLabel: p.relationTypeLabel,
                     relationLabel: p.relationLabel, confidence: p.confidence, summary: p.summary,
                     affiliation: p.affiliation, affiliationLabel: p.affiliationLabel,
                     affiliationDomain: p.affiliationDomain, affiliationColor: p.affiliationColor,
                     effectiveAffiliationLabel: p.effectiveAffiliationLabel, effectiveAffiliationColor: p.effectiveAffiliationColor,
                     stats: p.stats, tags: p.tags, isSelf: p.isSelf, source: p.source, fieldCount: p.fieldCount,
                     total: p.total, groupTotal: p.groupTotal, fields: p.fields, evidence: p.evidence,
                     aliases: p.aliases, groups: p.groups, totalInteraction: p.totalInteraction,
                     reciprocity: p.reciprocity, effectivePrivate: p.effectivePrivate, negativeEffect: p.negativeEffect,
                     activeMonths: p.activeMonths, inactiveDays: p.inactiveDays, recencyFactor: p.recencyFactor,
                     continuityFactor: p.continuityFactor, emotionLabel: p.emotionLabel, emotionIndex: p.emotionIndex,
                     emotionSelfLabel: p.emotionSelfLabel, emotionSelfIndex: p.emotionSelfIndex,
                     emotionOtherLabel: p.emotionOtherLabel, emotionOtherIndex: p.emotionOtherIndex,
                     negativeIndex: p.negativeIndex, relationIndex: p.relationIndex, interactionIndex: p.interactionIndex,
                     relationMeToThem: p.relationMeToThem, relationThemToMe: p.relationThemToMe,
                     interactionMeToThem: p.interactionMeToThem, interactionThemToMe: p.interactionThemToMe,
                     contactIndex: p.contactIndex, closeness: p.closeness, closenessRank: p.closenessRank,
                     effectiveDensity: p.effectiveDensity, effectiveCount: p.effectiveCount,
                     effectiveDensityScore: p.effectiveDensityScore, longestGapDays: p.longestGapDays,
                     windowDays: p.windowDays, activeDays: p.activeDays, hasData: p.hasData,
                     window: p.window, windowLabel: p.windowLabel, lastTs: p.lastTs, lastContactTs: p.lastContactTs,
                     ai: ai, trend: p.trend, dimensions: p.dimensions, windowStats: p.windowStats,
                     facts: p.facts, basicStats: p.basicStats, precision: p.precision,
                     changes: p.changes, relationships: p.relationships,
                     closenessBreakdown: p.closenessBreakdown)
    }

    private func applyPersonAction(_ res: PeoplePersonActionResponse) {
        if let p = res.person {
            detail = p
            if let id = selectedId, let w = p.window {
                detailCache[cacheKey(id: id, window: w, love: isLoveEnabled(for: id))] = p
            }
        }
    }

    private func actionBody(id: String, extra: [String: Any] = [:]) -> [String: Any] {
        var body: [String: Any] = extra
        body["id"] = id
        body["window"] = detailWindow
        body["include_love"] = isLoveEnabled(for: id)
        return body
    }

    @discardableResult
    func editAI(_ fields: [String: Any]) async -> Bool {
        guard let id = selectedId else { return false }
        do {
            let res = try await api.peopleAIAction(path: "/api/people/ai/edit",
                                                   body: actionBody(id: id, extra: ["fields": fields]))
            applyPersonAction(res)
            aiError = nil
            toastMessage = "人物故事已更新"
            return true
        } catch {
            aiError = "没保存成功，请稍后再试"
            return false
        }
    }

    @discardableResult
    func confirmAI() async -> Bool {
        guard let id = selectedId else { return false }
        do {
            let res = try await api.peopleAIAction(path: "/api/people/ai/confirm",
                                                   body: actionBody(id: id, extra: ["confirmed": true]))
            applyPersonAction(res)
            aiError = nil
            toastMessage = "已确认这份人物故事"
            return true
        } catch {
            aiError = "没确认成功，请稍后再试"
            return false
        }
    }

    @discardableResult
    func clearAI() async -> Bool {
        guard let id = selectedId else { return false }
        do {
            let res = try await api.peopleAIAction(path: "/api/people/ai/clear", body: actionBody(id: id))
            applyPersonAction(res)
            aiError = nil
            toastMessage = "已清空这份人物故事"
            return true
        } catch {
            aiError = "没清空成功，请稍后再试"
            return false
        }
    }

    @discardableResult
    func respondSuggestedTag(_ tag: String, accept: Bool) async -> Bool {
        guard let id = selectedId else { return false }
        do {
            let res = try await api.peopleAIAction(path: "/api/people/ai/tag",
                                                   body: actionBody(id: id, extra: ["tag": tag, "action": accept ? "accept" : "ignore"]))
            applyPersonAction(res)
            toastMessage = accept ? "已添加标签「\(tag)」" : "已忽略建议「\(tag)」"
            return true
        } catch {
            toastMessage = "标签没保存成功，请稍后再试"
            return false
        }
    }

    @discardableResult
    func saveTags(_ tags: [String]) async -> Bool {
        guard let id = selectedId else { return false }
        do {
            let res = try await api.peopleAIAction(path: "/api/people/tags",
                                                   body: actionBody(id: id, extra: ["tags": tags]))
            applyPersonAction(res)
            return true
        } catch {
            toastMessage = "标签没保存成功，请稍后再试"
            return false
        }
    }

    func loadAIJob() async {
        if let job = try? await api.peopleAIJob() { aiJob = job.job }
    }

    func refreshStats() async -> Bool {
        guard let id = selectedId else { return false }
        do {
            let res = try await api.refreshPeople(id: id)
            if res.ok == true {
                await loadOverview()
                reloadList(reset: true)
                select(id: id, window: detailWindow, force: true)
                toastMessage = "统计已更新"
                return true
            }
            toastMessage = res.error ?? "统计没更新成功，请稍后再试"
            return false
        } catch {
            toastMessage = "统计没更新成功，请稍后再试"
            return false
        }
    }

    func savePerson(_ body: [String: Any]) async -> Bool {
        do {
            let res = try await api.savePerson(body: body)
            if let p = res.person {
                selectedId = p.id
                if let full = try? await api.person(id: p.id, window: detailWindow, includeLove: isLoveEnabled(for: p.id)) {
                    detail = full.person
                } else {
                    detail = p
                }
                debugSelectID = p.id
                reloadList(reset: true)
                toastMessage = "档案已保存"
                return true
            }
            toastMessage = res.message ?? "没有保存成功，请稍后再试"
            return false
        } catch {
            let apiError = (error as? APIError) ?? APIError.network(error.localizedDescription)
            toastMessage = apiError.detail
            return false
        }
    }

    func saveRelation(_ body: [String: Any]) async -> Bool {
        do {
            _ = try await api.saveRelation(body: body)
            if let id = selectedId { select(id: id, window: detailWindow, force: true) }
            toastMessage = "关系备注已保存"
            return true
        } catch {
            toastMessage = "没有保存成功，请稍后再试"
            return false
        }
    }

    func deleteRelation(id: Int) async -> Bool {
        do {
            _ = try await api.deleteRelation(id: id)
            if let pid = selectedId { select(id: pid, window: detailWindow, force: true) }
            toastMessage = "已删除备注"
            return true
        } catch {
            toastMessage = "没删掉，请稍后再试"
            return false
        }
    }

    func addPersonFromChat(chatId: String) async -> Bool {
        do {
            let res = try await api.addPersonChat(chatId: chatId)
            if let p = res.person {
                debugSelectID = p.id
                toastMessage = "已加入人物库：\(p.title)"
                reloadList(reset: true)
                return true
            }
            return false
        } catch {
            toastMessage = "添加没成功，请稍后再试"
            return false
        }
    }
}
