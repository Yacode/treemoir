import Foundation

/// Local-only AI privacy settings/helpers shared by People and AI model screens.
enum AIPrivacy {
    static let redactKey = "treemoir.ai.redactSensitive"
    static let confirmKey = "treemoir.ai.confirmRemote"
    static let remoteLimitKey = "treemoir.ai.remoteExcerptLimit"
    static let egressKey = "treemoir.ai.egressRedact"
    static let defaultRemoteLimit = 6000
    static let maxExcerptLimit = 9000
    static let ollamaDefaultBaseURL = "http://127.0.0.1:11434/v1"

    static func host(_ raw: String?) -> String {
        var s = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty else { return "—" }
        if !s.contains("://") { s = "http://" + s }
        if let host = URL(string: s)?.host, !host.isEmpty {
            return host.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
        }
        return "—"
    }

    static func isLocalURL(_ raw: String?) -> Bool {
        let h = host(raw)
        if h == "127.0.0.1" || h == "localhost" || h == "::1" || h == "0:0:0:0:0:0:0:1" { return true }
        return h.hasSuffix(".localhost")
    }

    static func modeLabel(_ raw: String?) -> String {
        isLocalURL(raw) ? "本机" : "远程"
    }

    static func calibrationLabel(_ raw: String?) -> String {
        isLocalURL(raw) ? "本机模型 · 数据不出本机" : "远程模型 · 会收到抽样聊天摘录"
    }

    static func remoteLimit() -> Int {
        let v = UserDefaults.standard.integer(forKey: remoteLimitKey)
        return v == 9000 ? 9000 : defaultRemoteLimit
    }
}
