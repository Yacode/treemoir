import Foundation

// MARK: - Runtime / health

struct RuntimeInfo: Decodable {
    let port: Int?
    let token: String?
    let ready: Bool?
    let pid: Int?
    let shuttingDown: Bool?
    let webStatus: String?
    let watchStatus: String?
    let pushStatus: String?
    let searchStatus: String?
}

struct HealthResponse: Decodable {
    let ok: Bool?
    let apiVersion: String?
    let backend: String?
    let messages: Int?
    let warming: Bool?
}

// MARK: - Bootstrap

struct BootstrapResponse: Decodable {
    let apiVersion: String?
    let backend: String?
    let appVersion: String?
    let generatedAt: Int?
    let messagesTotal: Int?
    let chatCount: Int?
    let recentChats: [ChatSummary]?
    let types: [TypeCount]?
    let warming: Bool?
    let degraded: Bool?
    let degradedReason: String?
    let examples: [String]?
    let coverage: Coverage?
}

struct Coverage: Decodable {
    let messagesTotal: Int?
    let coveredMessages: Int?
    let coveragePct: Double?
    let chunks: Int?
    let vectorReady: Bool?
    let model: String?
}

struct ChatSummary: Decodable, Identifiable, Hashable {
    let chatId: String
    let chatName: String?
    let kind: String?
    let msgCount: Int?
    let lastTs: Int?

    var id: String { chatId }
    var displayName: String { (chatName?.isEmpty == false) ? chatName! : chatId }
}

struct ChatsResponse: Decodable {
    let items: [ChatSummary]?
}

struct TypeCount: Decodable, Identifiable, Hashable {
    let key: String
    let label: String?
    let count: Int?

    var id: String { key }
    var displayLabel: String { label ?? key }
}

// MARK: - Search

enum SearchMode: String, CaseIterable, Identifiable, Codable {
    case auto
    case hybrid
    case fts

    var id: String { rawValue }

    var label: String {
        switch self {
        case .auto: return "智能"
        case .hybrid: return "综合"
        case .fts: return "原文"
        }
    }

    var tag: String {
        switch self {
        case .auto: return "日常用这个"
        case .hybrid: return "只记得大概意思"
        case .fts: return "找人名、单号、原话"
        }
    }

    var hint: String {
        switch self {
        case .auto: return "先按原文快速找，再按意思把最相关的排到前面。"
        case .hybrid: return "原文和意思一起算，记不清原话时更容易找到。"
        case .fts: return "只找一字不差包含这些字的消息。"
        }
    }
}

struct SearchResponse: Decodable {
    let apiVersion: String?
    let query: String?
    let modeRequested: String?
    let modeUsed: String?
    let degraded: Bool?
    let degradedReason: String?
    let tookMs: Int?
    let total: Int?
    let page: Int?
    let limit: Int?
    let pages: Int?
    let coverage: Coverage?
    let items: [SearchItem]?
    let totalCapped: Bool?
    let totalFloor: Bool?
    let keywordTotal: Int?
    let semanticOnlyTotal: Int?
    let note: String?
}

struct SearchItem: Decodable, Identifiable, Hashable {
    let messageId: String?
    let chatId: String?
    let chatName: String?
    let chatKind: String?
    let sender: String?
    let isSender: Bool?
    let time: Int?
    let type: Int?
    let appmsgType: Int?
    let typeLabel: String?
    let content: String?
    let snippet: String?
    let score: Double?
    let matchKind: String?
    let attachments: [AttachmentInfo]?

    var id: String {
        if let messageId, !messageId.isEmpty { return messageId }
        return "\(chatId ?? ""):\(time ?? 0):\(content?.prefix(24) ?? "")"
    }
    var displayChatName: String {
        if let chatName, !chatName.isEmpty { return chatName }
        if let chatId, !chatId.isEmpty { return chatId }
        return "未知会话"
    }
    var isOriginalHit: Bool {
        if matchKind == "fts" || matchKind == "both" { return true }
        if let snippet, snippet.contains("<mark>") { return true }
        return false
    }
}

extension SearchItem {
    static func contextStub(messageId: String, chatId: String?, chatName: String?, content: String? = nil) -> SearchItem {
        SearchItem(messageId: messageId, chatId: chatId, chatName: chatName, chatKind: "contact",
                   sender: nil, isSender: nil, time: nil, type: 1, appmsgType: nil, typeLabel: nil,
                   content: content, snippet: nil, score: nil, matchKind: nil, attachments: nil)
    }
}

struct AttachmentInfo: Decodable, Hashable, Identifiable {
    let attachmentId: Int?
    let kind: String?
    let fileName: String?
    let ext: String?
    let mime: String?
    let size: Int?
    let msgTime: Int?
    let time: Int?
    let mapping: String?
    let mappingLabel: String?
    let mappingNote: String?
    let mappingConfidence: Double?
    let decryptState: String?
    let decryptLabel: String?
    let decoded: Bool?
    let previewReady: Bool?
    let textStatus: String?
    let textChars: Int?
    let textAvailable: Bool?
    let dupOf: Int?
    let previewUrl: String?
    let downloadUrl: String?
    let thumbUrl: String?
    let thumbReady: Bool?
    let chatId: String?
    let chatName: String?
    let month: String?

    var id: String { attachmentId.map(String.init) ?? "\(chatId ?? ""):\(fileName ?? ""):\(size ?? 0)" }
    var isLocked: Bool { decryptState == "v2_locked" && decoded != true && previewReady != true }
    var isTruncated: Bool { decryptState == "truncated" }
    var kindLabel: String {
        switch kind {
        case "image": return "图片"
        case "video": return "视频"
        case "file": return "文件"
        case "voice": return "语音"
        case "emoji": return "表情"
        case "thumb": return "缩略图"
        default: return "其他"
        }
    }
    var displayName: String {
        switch kind {
        case "image", "thumb": return "图片"
        case "video": return "视频"
        case "voice": return "语音"
        case "emoji": return "表情"
        default: return (fileName?.isEmpty == false) ? fileName! : "附件 \(attachmentId.map(String.init) ?? "")"
        }
    }
    var mappingText: String {
        switch mapping {
        case "approx": return "可能属于这个会话"
        case "unknown": return "不确定属于哪条消息"
        case "exact", "dir": return "这个会话的附件"
        default:
            if let label = mappingLabel, !label.isEmpty {
                if label.contains("归属未知") { return "不确定属于哪条消息" }
                if label.contains("会话目录中的附件") { return "这个会话的附件" }
                if label.contains("可能属于该会话的附件") { return "可能属于这个会话" }
                return label
            }
            return ""
        }
    }
    var timeValue: Int? { msgTime ?? time }
}

struct AttachmentsCounts: Decodable, Hashable {
    let all: Int?
    let locked: Int?
    let file: Int?
    let image: Int?
    let video: Int?
    let voice: Int?
    let thumb: Int?
    let emoji: Int?
    let other: Int?

    func count(for kind: String) -> Int {
        switch kind {
        case "all": return all ?? 0
        case "file": return file ?? 0
        case "image": return image ?? 0
        case "video": return video ?? 0
        case "voice": return voice ?? 0
        case "thumb": return thumb ?? 0
        case "emoji": return emoji ?? 0
        case "other": return other ?? 0
        default: return 0
        }
    }
}

struct AttachmentMonth: Decodable, Hashable, Identifiable {
    let month: String
    let count: Int?
    let locked: Int?
    var id: String { month }
}

struct AttachmentsResponse: Decodable {
    let apiVersion: String?
    let chatId: String?
    let chatName: String?
    let kind: String?
    let month: String?
    let page: Int?
    let limit: Int?
    let total: Int?
    let pages: Int?
    let counts: AttachmentsCounts?
    let months: [AttachmentMonth]?
    let items: [AttachmentInfo]?
    let statsIncluded: Bool?
    let tookMs: Int?
}

// MARK: - Message context

struct MessageContextResponse: Decodable {
    let message: ContextMessage?
    let context: MessageContextNeighbors?
    let attachments: [AttachmentInfo]?
}

struct MessageContextNeighbors: Decodable {
    let before: [ContextMessage]?
    let after: [ContextMessage]?
    let hasMoreBefore: Bool?
    let hasMoreAfter: Bool?
    let olderCursor: String?
    let newerCursor: String?
}

struct ContextMessage: Decodable, Identifiable, Hashable {
    let messageId: String?
    let chatId: String?
    let chatName: String?
    let sender: String?
    let isSender: Bool?
    let time: Int?
    let baseType: Int?
    let appmsgType: Int?
    let content: String?
    let isSystem: Bool?

    var id: String { messageId ?? "\(time ?? 0):\(content?.prefix(20) ?? "")" }
    var displaySender: String {
        if isSender == true { return "我" }
        return (sender?.isEmpty == false) ? sender! : "未知"
    }
}

// MARK: - Welcome / self-check

struct WelcomeStatus: Decodable {
    let ok: Bool?
    let version: String?
    let home: String?
    let onboarding: WelcomeOnboarding?
    let checks: [WelcomeCheck]?
    let stage: WelcomeStage?
    let index: WelcomeIndex?
    let setup: WelcomeSetup?
    let permission: WelcomePermission?
    let key: WelcomeKey?
    let wechat: WelcomeWechat?
    let mcp: WelcomeMCP?
    let links: [String: String]?
}

struct WelcomeMCP: Decodable {
    let command: String?
    let configJson: String?
}

struct SimpleResponse: Decodable {
    let ok: Bool?
    let opened: Bool?
    let message: String?
}

struct WelcomeOnboarding: Decodable {
    let done: Bool?
    let skipped: Bool?
    let via: String?
    let completedAt: String?
    let version: String?
}

struct WelcomeCheck: Decodable, Identifiable {
    let id: String
    let title: String?
    let status: String?
    let label: String?
    let detail: String?
    let action: String?

    /// Avoid "微信 微信 4.2.0 · 已验证" when a label repeats the row title.
    var displayLabel: String {
        let t = (title ?? "").trimmingCharacters(in: .whitespaces)
        let raw = (label ?? "").trimmingCharacters(in: .whitespaces)
        if !t.isEmpty, raw.hasPrefix(t + " ") {
            return String(raw.dropFirst(t.count + 1)).trimmingCharacters(in: .whitespaces)
        }
        return raw
    }
}

struct WelcomeStage: Decodable {
    let code: String?
    let label: String?
    let detail: String?
    let action: String?
}

struct WelcomeIndex: Decodable {
    let messagesTotal: Int?
    let coveragePct: Double?
    let chunks: Int?
    let pending: Int?
    let chatCount: Int?
    let peopleCount: Int?
    let mediaPhase: String?
    let mediaOcrDone: Int?
    let mediaOcrTotal: Int?
}

struct WelcomeSetup: Decodable {
    let error: String?
    let tccDenied: Bool?
    let dataRootExists: Bool?
    let assetsExists: Bool?
    let accountId: String?
    let accounts: [String]?
}

struct WelcomePermission: Decodable {
    let status: String?
    let tccDenied: Bool?
    let dataRootExists: Bool?
}

struct WelcomeKey: Decodable {
    let status: String?
    let hasKey: Bool?
    let account: String?
    let service: String?
    let importCmd: String?
}

struct WelcomeWechat: Decodable {
    let detected: Bool?
    let version: String?
    let build: String?
    let status: String?
    let supported: Bool?
    let message: String?
    let guidance: String?
}
