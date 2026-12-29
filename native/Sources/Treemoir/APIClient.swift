import Foundation

enum APIError: Error, LocalizedError {
    case noRuntime(String)
    case badRuntime(String)
    case network(String)
    case timeout(String)
    case unauthorized(String)
    case server(Int, String)
    case decoding(String)

    var errorDescription: String? { detail }

    var title: String {
        switch self {
        case .noRuntime: return "还没有连接到本地记忆库"
        case .badRuntime: return "本地服务信息不完整"
        case .network: return "连不上本机服务"
        case .timeout: return "等待时间过长"
        case .unauthorized: return "本地服务没有接受这次连接"
        case .server: return "本机服务刚才出了点问题"
        case .decoding: return "本机服务返回了无法识别的内容"
        }
    }

    /// Plain user-facing copy. Internal paths, HTTP codes and low-level transport
    /// messages stay in `technicalDetail` (shown only in a collapsed 技术详情 block / logs).
    var detail: String {
        switch self {
        case .noRuntime:
            return "还没有找到后台服务。稍等几秒，或点“重试”。"
        case .badRuntime:
            return "本地服务信息不完整，请点“重试”或重新打开 Treemoir。"
        case .network:
            return "后台服务可能还在启动，或者刚刚退出了。聊天数据没有丢。"
        case .timeout:
            return "等待时间有点久，请稍后再试。"
        case .unauthorized(let message):
            if message.isEmpty || message == "unauthenticated" {
                return "本地服务没有接受这次连接，请点“重试”或重新打开 Treemoir。"
            }
            return message
        case .server(_, let message):
            return message.isEmpty ? "本机服务刚才出了点问题，请点“重试”。" : message
        case .decoding:
            return "本机服务返回了无法识别的内容，请点“重试”。"
        }
    }

    var technicalDetail: String? {
        switch self {
        case .noRuntime(let path):
            return "runtime.json：\(path)（未找到运行中的后台服务）"
        case .badRuntime(let why):
            return "runtime.json 无法读取：\(why)"
        case .network(let message):
            return message
        case .timeout(let message):
            return message
        case .unauthorized(let message):
            return message
        case .server(let status, let message):
            return "HTTP \(status)：\(message)"
        case .decoding(let message):
            return message
        }
    }
}

struct RuntimeSnapshot {
    let path: String
    let port: Int?
    let ready: Bool
    let pid: Int?
}

final class NoRedirectDelegate: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession,
                    task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        // Never follow redirects during the legacy token handshake: we only want
        // the Set-Cookie header from the 302 response, not a web page.
        completionHandler(nil)
    }
}

final class APIClient {
    let homeURL: URL
    let isLegacyHomeCompat: Bool
    private let session: URLSession
    private let redirectlessSession: URLSession
    private let decoder: JSONDecoder
    private var legacyCookie: String?
    private var legacyCompatEnabled = false
    private let legacyLock = NSLock()
    private let noRedirectDelegate = NoRedirectDelegate()

    init(homeURL: URL? = nil) {
        if let homeURL {
            self.homeURL = homeURL
            self.isLegacyHomeCompat = false
        } else {
            let info = APIClient.resolveHomeInfo()
            self.homeURL = info.url
            self.isLegacyHomeCompat = info.legacyCompat
        }
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 25
        config.timeoutIntervalForResource = 60
        config.httpAdditionalHeaders = ["Accept": "application/json"]
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        self.session = URLSession(configuration: config)
        let legacyConfig = URLSessionConfiguration.ephemeral
        legacyConfig.timeoutIntervalForRequest = 10
        self.redirectlessSession = URLSession(configuration: legacyConfig, delegate: noRedirectDelegate, delegateQueue: nil)
        let dec = JSONDecoder()
        dec.keyDecodingStrategy = .convertFromSnakeCase
        self.decoder = dec
    }

    static func resolveHomeInfo() -> (url: URL, legacyCompat: Bool) {
        let env = ProcessInfo.processInfo.environment
        for key in ["TREEMOIR_HOME", "WECHAT_INDEX_HOME"] {
            if let raw = env[key]?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty {
                return (URL(fileURLWithPath: (raw as NSString).expandingTildeInPath, isDirectory: true), false)
            }
        }
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Library/Application Support")
        let fresh = support.appendingPathComponent("Treemoir", isDirectory: true)
        let legacy = support.appendingPathComponent("WeChatIndex", isDirectory: true)
        let fm = FileManager.default
        let hasState: (URL) -> Bool = { dir in
            ["runtime.json", "config.toml", "paths.json"].contains { fm.fileExists(atPath: dir.appendingPathComponent($0).path) }
                || fm.fileExists(atPath: dir.appendingPathComponent("data/assets.db").path)
        }
        if hasState(fresh) { return (fresh, false) }
        if hasState(legacy) { return (legacy, true) }
        return (fresh, false)
    }

    static func resolveHome() -> URL {
        resolveHomeInfo().url
    }

    var homePathDisplay: String {
        (homeURL.path as NSString).abbreviatingWithTildeInPath
    }

    var homeCompatLabel: String? {
        guard isLegacyHomeCompat else { return nil }
        return "正在只读兼容旧版数据目录；新建用户默认使用 ~/Library/Application Support/Treemoir/"
    }

    var runtimePathDisplay: String {
        (homeURL.appendingPathComponent("runtime.json").path as NSString).abbreviatingWithTildeInPath
    }

    func runtimeSnapshot() -> RuntimeSnapshot {
        let path = homeURL.appendingPathComponent("runtime.json")
        guard let data = try? Data(contentsOf: path),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return RuntimeSnapshot(path: runtimePathDisplay, port: nil, ready: false, pid: nil)
        }
        let port = obj["port"] as? Int
        let token = obj["token"] as? String
        let ready = (obj["ready"] as? Bool) == true && port != nil && !(token?.isEmpty ?? true)
        return RuntimeSnapshot(path: runtimePathDisplay, port: port, ready: ready, pid: obj["pid"] as? Int)
    }

    private func loadRuntime() throws -> (port: Int, token: String) {
        let path = homeURL.appendingPathComponent("runtime.json")
        guard FileManager.default.fileExists(atPath: path.path) else {
            throw APIError.noRuntime(runtimePathDisplay)
        }
        let data: Data
        do {
            data = try Data(contentsOf: path)
        } catch {
            throw APIError.badRuntime(error.localizedDescription)
        }
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw APIError.badRuntime("不是合法的 JSON")
        }
        guard let port = obj["port"] as? Int, port > 0 else {
            throw APIError.badRuntime("缺少 port")
        }
        guard let token = obj["token"] as? String, !token.isEmpty else {
            throw APIError.badRuntime("缺少 token")
        }
        return (port, token)
    }

    private func makeRequest(port: Int, token: String, cookie: String?,
                             path: String, query: [String: String],
                             method: String, body: Data?,
                             timeout: TimeInterval = 25) throws -> URLRequest {
        var comps = URLComponents()
        comps.scheme = "http"
        comps.host = "127.0.0.1"
        comps.port = port
        comps.path = path
        if !query.isEmpty {
            comps.queryItems = query.keys.sorted().map { URLQueryItem(name: $0, value: query[$0]) }
        }
        guard let url = comps.url else {
            throw APIError.network("无法构造本机地址")
        }
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.timeoutInterval = timeout
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue(token, forHTTPHeaderField: "X-WCA-Token")
        req.setValue("1", forHTTPHeaderField: "X-WCA-Request")
        if let cookie, !cookie.isEmpty {
            req.setValue(cookie, forHTTPHeaderField: "Cookie")
        }
        if let body {
            req.httpBody = body
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return req
    }

    /// Legacy 2.x compatibility: old webui only knows `?token=` -> 302 + HttpOnly cookie.
    /// This handshake never follows the redirect and never requests/reads HTML pages.
    private func legacyHandshake(port: Int, token: String) async throws -> String? {
        var comps = URLComponents()
        comps.scheme = "http"
        comps.host = "127.0.0.1"
        comps.port = port
        comps.path = "/api/health"
        comps.queryItems = [URLQueryItem(name: "token", value: token)]
        guard let url = comps.url else { return nil }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.timeoutInterval = 10
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        let (_, response) = try await redirectlessSession.data(for: req)
        guard let http = response as? HTTPURLResponse else { return nil }
        guard http.statusCode == 302 || http.statusCode == 301 || http.statusCode == 303 else {
            return nil
        }
        guard let raw = http.value(forHTTPHeaderField: "Set-Cookie") else { return nil }
        let pair = raw.split(separator: ";", maxSplits: 1).first.map(String.init)?.trimmingCharacters(in: .whitespaces) ?? ""
        guard pair.hasPrefix("wca_session=") else { return nil }
        return pair
    }

    private func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        do {
            let (data, response) = try await session.data(for: request)
            guard let http = response as? HTTPURLResponse else {
                throw APIError.network("没有收到 HTTP 响应")
            }
            return (data, http)
        } catch let error as APIError {
            throw error
        } catch let error as URLError {
            if error.code == .cancelled { throw CancellationError() }
            if error.code == .timedOut { throw APIError.timeout(error.localizedDescription) }
            throw APIError.network(error.localizedDescription)
        } catch {
            throw APIError.network(error.localizedDescription)
        }
    }

    private func decode<T: Decodable>(_ type: T.Type, data: Data, response: HTTPURLResponse) throws -> T {
        guard (200...299).contains(response.statusCode) else {
            let message = parseErrorMessage(data) ?? HTTPURLResponse.localizedString(forStatusCode: response.statusCode)
            if response.statusCode == 401 {
                throw APIError.unauthorized(message)
            }
            throw APIError.server(response.statusCode, message)
        }
        do {
            return try decoder.decode(T.self, from: data)
        } catch {
            throw APIError.decoding(String(describing: error))
        }
    }

    private func parseErrorMessage(_ data: Data) -> String? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return (obj["message"] as? String) ?? (obj["error"] as? String)
    }

    /// Opt-in only for an already-running external legacy 2.1.1 service detected at startup.
    /// Our own bundled supervisor always uses header auth; never enable by default.
    func enableLegacyCompat() {
        legacyLock.lock()
        legacyCompatEnabled = true
        legacyCookie = nil
        legacyLock.unlock()
    }

    func disableLegacyCompat() {
        legacyLock.lock()
        legacyCompatEnabled = false
        legacyCookie = nil
        legacyLock.unlock()
    }

    private func legacyCookieValue() -> String? {
        legacyLock.lock()
        let value = legacyCookie
        legacyLock.unlock()
        return value
    }

    private func setLegacyCookie(_ value: String?) {
        legacyLock.lock()
        legacyCookie = value
        legacyLock.unlock()
    }

    private func legacyCompatIsEnabled() -> Bool {
        legacyLock.lock()
        let value = legacyCompatEnabled
        legacyLock.unlock()
        return value
    }

    private func fetch(path: String, query: [String: String] = [:],
                       method: String = "GET", body: Data? = nil,
                       timeout: TimeInterval = 25) async throws -> (Data, HTTPURLResponse) {
        let (port, token) = try loadRuntime()
        let req = try makeRequest(port: port, token: token, cookie: legacyCookieValue(),
                                  path: path, query: query, method: method, body: body, timeout: timeout)
        var (data, http) = try await send(req)
        if http.statusCode == 401 && legacyCookieValue() == nil && legacyCompatIsEnabled() {
            // Only an explicitly attached external legacy 2.x service uses the minimal
            // `?token=` handshake (no redirect following, no HTML/Web UI request).
            if let cookie = try? await legacyHandshake(port: port, token: token) {
                setLegacyCookie(cookie)
                let retry = try makeRequest(port: port, token: token, cookie: cookie,
                                            path: path, query: query, method: method, body: body, timeout: timeout)
                (data, http) = try await send(retry)
            }
        }
        return (data, http)
    }

    private func perform<T: Decodable>(_ type: T.Type, path: String, query: [String: String] = [:],
                                       method: String = "GET", body: Data? = nil,
                                       timeout: TimeInterval = 25) async throws -> T {
        let (data, http) = try await fetch(path: path, query: query, method: method, body: body, timeout: timeout)
        return try decode(type, data: data, response: http)
    }

    // MARK: - Endpoints

    func health() async throws -> HealthResponse {
        try await perform(HealthResponse.self, path: "/api/health")
    }

    func bootstrap() async throws -> BootstrapResponse {
        try await perform(BootstrapResponse.self, path: "/api/bootstrap")
    }

    func search(query: String, mode: SearchMode, page: Int, limit: Int,
                chat: String? = nil, type: String? = nil,
                from: Int? = nil, to: Int? = nil,
                sender: String? = nil, ext: String? = nil,
                minSize: Int? = nil, maxSize: Int? = nil,
                hasAttachments: Bool = false, groupOnly: Bool = false) async throws -> SearchResponse {
        var params: [String: String] = [
            "q": query,
            "mode": mode.rawValue,
            "page": String(page),
            "limit": String(limit),
        ]
        if let chat, !chat.isEmpty { params["chat"] = chat }
        if let type, !type.isEmpty { params["type"] = type }
        if let from { params["from"] = String(from) }
        if let to { params["to"] = String(to) }
        if let sender, !sender.isEmpty { params["sender"] = sender }
        if let ext, !ext.isEmpty { params["ext"] = ext }
        if let minSize, minSize > 0 { params["min_size"] = String(minSize) }
        if let maxSize, maxSize > 0 { params["max_size"] = String(maxSize) }
        if hasAttachments { params["has_attachments"] = "1" }
        if groupOnly { params["group"] = "1" }
        return try await perform(SearchResponse.self, path: "/api/search", query: params)
    }

    func attachments(chat: String? = nil, kind: String = "all", month: String? = nil,
                     page: Int = 1, limit: Int = 60, stats: Bool = true) async throws -> AttachmentsResponse {
        var params: [String: String] = [
            "kind": kind,
            "page": String(page),
            "limit": String(limit),
            "stats": stats ? "1" : "0",
        ]
        if let chat, !chat.isEmpty { params["chat"] = chat }
        if let month, !month.isEmpty { params["month"] = month }
        return try await perform(AttachmentsResponse.self, path: "/api/attachments", query: params, timeout: 60)
    }

    func attachmentMeta(id: Int) async throws -> AttachmentInfo {
        try await perform(AttachmentInfo.self, path: "/api/attachment",
                          query: ["id": String(id), "meta": "1"], timeout: 30)
    }

    func attachmentText(id: Int) async throws -> String {
        let (data, http) = try await fetch(path: "/api/attachment",
                                           query: ["id": String(id), "as": "text"], timeout: 60)
        guard (200...299).contains(http.statusCode) else {
            let message = parseErrorMessage(data) ?? HTTPURLResponse.localizedString(forStatusCode: http.statusCode)
            throw APIError.server(http.statusCode, message)
        }
        guard let text = String(data: data, encoding: .utf8) else {
            throw APIError.decoding("附件正文不是 UTF-8 文本")
        }
        return text
    }

    func attachmentData(id: Int, asMode: String = "inline") async throws -> Data {
        let (data, http) = try await fetch(path: "/api/attachment",
                                           query: ["id": String(id), "as": asMode], timeout: 120)
        guard (200...299).contains(http.statusCode) else {
            let message = parseErrorMessage(data) ?? HTTPURLResponse.localizedString(forStatusCode: http.statusCode)
            if http.statusCode == 401 { throw APIError.unauthorized(message) }
            throw APIError.server(http.statusCode, message)
        }
        return data
    }

    /// Downloads an unlocked attachment into the app's private cache and returns its file URL.
    func cacheAttachment(id: Int, filename: String?) async throws -> URL {
        let data = try await attachmentData(id: id, asMode: "inline")
        let safe = APIClient.sanitizeFilename(filename ?? "attachment-\(id)")
        let dir = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first!
            .appendingPathComponent("com.treemoir.app", isDirectory: true)
            .appendingPathComponent("Attachments", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let url = dir.appendingPathComponent("\(id)-\(safe)")
        try data.write(to: url, options: .atomic)
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
        return url
    }

    func saveAttachment(id: Int, to destination: URL) async throws {
        let data = try await attachmentData(id: id, asMode: "download")
        try data.write(to: destination, options: .atomic)
    }

    static func sanitizeFilename(_ raw: String) -> String {
        let cleaned = raw.components(separatedBy: CharacterSet(charactersIn: "/\\:?%*|\"<>")).joined(separator: "_")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if cleaned.isEmpty || cleaned == "." || cleaned == ".." { return "attachment" }
        return String(cleaned.prefix(160))
    }

    func chats(query: String = "", limit: Int = 80) async throws -> ChatsResponse {
        var params: [String: String] = ["limit": String(limit)]
        if !query.isEmpty { params["q"] = query }
        return try await perform(ChatsResponse.self, path: "/api/chats", query: params)
    }

    func message(messageId: String, context: Int = 3,
                 beforeLimit: Int? = nil, afterLimit: Int? = nil,
                 olderCursor: String? = nil, newerCursor: String? = nil) async throws -> MessageContextResponse {
        var query = ["message_id": messageId, "context": String(context)]
        if let beforeLimit { query["before_limit"] = String(beforeLimit) }
        if let afterLimit { query["after_limit"] = String(afterLimit) }
        if let olderCursor, !olderCursor.isEmpty { query["older_cursor"] = olderCursor }
        if let newerCursor, !newerCursor.isEmpty { query["newer_cursor"] = newerCursor }
        return try await perform(MessageContextResponse.self, path: "/api/message", query: query)
    }

    func welcome() async throws -> WelcomeStatus {
        try await perform(WelcomeStatus.self, path: "/api/welcome")
    }

    func welcomeRecheck() async throws -> WelcomeStatus {
        try await perform(WelcomeStatus.self, path: "/api/welcome/recheck", method: "POST", body: Data("{}".utf8))
    }

    func welcomeOpenPermission() async throws -> SimpleResponse {
        try await perform(SimpleResponse.self, path: "/api/welcome/open-permission", method: "POST", body: Data("{}".utf8))
    }

    func welcomeComplete(skipped: Bool, via: String) async throws -> WelcomeStatus {
        let payload: [String: Any] = ["skipped": skipped, "via": via]
        let body = try JSONSerialization.data(withJSONObject: payload)
        return try await perform(WelcomeStatus.self, path: "/api/welcome/complete", method: "POST", body: body)
    }

    private func postJSON<T: Decodable>(_ type: T.Type, path: String, body: [String: Any] = [:],
                                        timeout: TimeInterval = 60) async throws -> T {
        let data = try JSONSerialization.data(withJSONObject: body)
        return try await perform(type, path: path, method: "POST", body: data, timeout: timeout)
    }

    // MARK: - People（仅人物库；从不调用 network / clusters）

    func peopleList(q: String = "", category: String = "", relation: String = "", tag: String = "",
                    groupOnly: Bool = false, hasNote: Bool = false, hasAI: Bool = false,
                    sort: String = "rank", window: String = "12m", offset: Int = 0, limit: Int = 60,
                    brief: Bool = true) async throws -> PeopleListResponse {
        var params: [String: String] = [
            "offset": String(offset),
            "limit": String(limit),
            "sort": sort,
            "window": window,
        ]
        if !q.isEmpty { params["q"] = q }
        if !category.isEmpty { params["category"] = category }
        if !relation.isEmpty { params["relation"] = relation }
        if !tag.isEmpty { params["tag"] = tag }
        if groupOnly { params["group_only"] = "1" }
        if hasNote { params["has_note"] = "1" }
        if hasAI { params["has_ai"] = "1" }
        if brief { params["brief"] = "1" }
        return try await perform(PeopleListResponse.self, path: "/api/people/list", query: params, timeout: 40)
    }

    func peopleOverview() async throws -> PeopleOverviewResponse {
        try await perform(PeopleOverviewResponse.self, path: "/api/people/overview", timeout: 30)
    }

    func person(id: String, window: String = "12m", includeLove: Bool = false) async throws -> PersonResponse {
        var query = ["id": id, "window": window]
        if includeLove { query["include_love"] = "1" }
        return try await perform(PersonResponse.self, path: "/api/people/person",
                                 query: query, timeout: 40)
    }

    func peopleAIJob() async throws -> PeopleAIJobResponse {
        try await perform(PeopleAIJobResponse.self, path: "/api/people/ai/job", timeout: 20)
    }

    func peopleAIPreview(id: String? = nil, scope: String? = nil, limit: Int? = nil,
                         redactSensitive: Bool = true,
                         remoteLimit: Int = AIPrivacy.defaultRemoteLimit,
                         egressRedact: Bool = true) async throws -> PeopleAIPreviewResponse {
        var body: [String: Any] = [
            "redact_sensitive": redactSensitive,
            "remote_limit": remoteLimit,
            "egress_redact": egressRedact,
        ]
        if let id, !id.isEmpty { body["id"] = id }
        if let scope, !scope.isEmpty { body["scope"] = scope }
        if let limit { body["limit"] = limit }
        return try await postJSON(PeopleAIPreviewResponse.self, path: "/api/people/ai/preview", body: body, timeout: 60)
    }

    func peopleAIGenerate(id: String, force: Bool = true, redactSensitive: Bool = true,
                          remoteLimit: Int = AIPrivacy.defaultRemoteLimit,
                          egressRedact: Bool = true) async throws -> PeopleAIGenerateResponse {
        try await postJSON(PeopleAIGenerateResponse.self, path: "/api/people/ai/generate",
                           body: ["id": id, "force": force,
                                  "redact_sensitive": redactSensitive,
                                  "remote_limit": remoteLimit,
                                  "egress_redact": egressRedact], timeout: 600)
    }

    func peopleAIAction(path: String, body: [String: Any]) async throws -> PeoplePersonActionResponse {
        try await postJSON(PeoplePersonActionResponse.self, path: path, body: body, timeout: 60)
    }

    func peopleAIBatch(scope: String, limit: Int?, force: Bool,
                       redactSensitive: Bool = true,
                       remoteLimit: Int = AIPrivacy.defaultRemoteLimit,
                       egressRedact: Bool = true) async throws -> PeopleAIBatchResponse {
        var body: [String: Any] = ["scope": scope, "force": force,
                                   "redact_sensitive": redactSensitive,
                                   "remote_limit": remoteLimit,
                                   "egress_redact": egressRedact]
        if let limit { body["limit"] = limit }
        return try await postJSON(PeopleAIBatchResponse.self, path: "/api/people/ai/batch", body: body)
    }

    func peopleChatCandidates(q: String = "", limit: Int = 18) async throws -> PeopleCandidatesResponse {
        try await perform(PeopleCandidatesResponse.self, path: "/api/people/chat_candidates",
                          query: ["q": q, "limit": String(limit)])
    }

    func savePerson(body: [String: Any]) async throws -> PersonResponse {
        try await postJSON(PersonResponse.self, path: "/api/people/person/save", body: body)
    }

    func addPersonChat(chatId: String) async throws -> PersonResponse {
        try await postJSON(PersonResponse.self, path: "/api/people/person/add_chat", body: ["chat_id": chatId])
    }

    func refreshPeople(id: String? = nil) async throws -> PeopleRefreshResponse {
        var body: [String: Any] = [:]
        if let id { body["id"] = id }
        return try await postJSON(PeopleRefreshResponse.self, path: "/api/people/refresh", body: body, timeout: 180)
    }

    func saveRelation(body: [String: Any]) async throws -> SimpleResponse {
        try await postJSON(SimpleResponse.self, path: "/api/people/relation/save", body: body)
    }

    func deleteRelation(id: Int) async throws -> SimpleResponse {
        try await postJSON(SimpleResponse.self, path: "/api/people/relation/delete", body: ["id": id])
    }

    // MARK: - Push（只读查看 + 用户显式确认后才调用的写/网络入口）

    func pushState() async throws -> PushStateResponse {
        try await perform(PushStateResponse.self, path: "/api/push/state", timeout: 30)
    }

    func chatsForPush(q: String = "", limit: Int = 20) async throws -> PushChatsResponse {
        try await perform(PushChatsResponse.self, path: "/api/push/chats",
                          query: ["q": q, "limit": String(limit)], timeout: 30)
    }

    func pushPreview(taskId: Int, from: Int? = nil, to: Int? = nil) async throws -> PushPreviewResponse {
        var body: [String: Any] = [:]
        if let from { body["from"] = from }
        if let to { body["to"] = to }
        return try await postJSON(PushPreviewResponse.self, path: "/api/push/tasks/\(taskId)/preview", body: body, timeout: 120)
    }

    func pushSaveTask(_ body: [String: Any]) async throws -> PushTaskSaveResponse {
        try await postJSON(PushTaskSaveResponse.self, path: "/api/push/tasks", body: body)
    }

    func pushDeleteTask(id: Int) async throws -> SimpleResponse {
        try await postJSON(SimpleResponse.self, path: "/api/push/tasks/\(id)/delete", body: [:])
    }

    func pushRunTask(id: Int) async throws -> SimpleResponse {
        try await postJSON(SimpleResponse.self, path: "/api/push/tasks/\(id)/run", body: [:])
    }

    func pushResendRun(id: Int) async throws -> SimpleResponse {
        try await postJSON(SimpleResponse.self, path: "/api/push/runs/\(id)/resend", body: [:])
    }

    func pushSaveLLM(_ body: [String: Any]) async throws -> PushSaveResponse {
        try await postJSON(PushSaveResponse.self, path: "/api/push/llm", body: body)
    }

    func pushDeleteLLM(id: Int) async throws -> SimpleResponse {
        try await postJSON(SimpleResponse.self, path: "/api/push/llm/\(id)/delete", body: [:])
    }

    func pushTestLLM(id: Int, routeId: Int?) async throws -> PushTestResult {
        var body: [String: Any] = [:]
        if let routeId { body["route_id"] = routeId }
        return try await postJSON(PushTestResult.self, path: "/api/push/llm/\(id)/test", body: body, timeout: 120)
    }

    func pushTestAllLLM(id: Int) async throws -> PushTestAllResult {
        try await postJSON(PushTestAllResult.self, path: "/api/push/llm/\(id)/test-all", body: [:], timeout: 180)
    }

    func pushFetchModels(_ body: [String: Any]) async throws -> PushModelsResponse {
        try await postJSON(PushModelsResponse.self, path: "/api/push/llm/models", body: body, timeout: 60)
    }

    func pushSaveBark(_ body: [String: Any]) async throws -> PushSaveResponse {
        try await postJSON(PushSaveResponse.self, path: "/api/push/bark", body: body)
    }

    func pushDeleteBark(id: Int) async throws -> SimpleResponse {
        try await postJSON(SimpleResponse.self, path: "/api/push/bark/\(id)/delete", body: [:])
    }

    func pushParseBark(text: String) async throws -> BarkParseResponse {
        try await postJSON(BarkParseResponse.self, path: "/api/push/bark/parse", body: ["text": text], timeout: 30)
    }

    func pushImportBark(text: String, test: Bool) async throws -> BarkImportResponse {
        try await postJSON(BarkImportResponse.self, path: "/api/push/bark/import",
                           body: ["text": text, "test": test], timeout: 90)
    }

    func pushTestBark(id: Int) async throws -> PushTestResult {
        try await postJSON(PushTestResult.self, path: "/api/push/bark/\(id)/test", body: [:], timeout: 60)
    }

    // MARK: - Settings / status

    func settingsStatus() async throws -> SettingsStatusResponse {
        try await perform(SettingsStatusResponse.self, path: "/api/settings/status", timeout: 30)
    }

    func mediaProgress() async throws -> MediaProgressResponse {
        try await perform(MediaProgressResponse.self, path: "/api/media-progress", timeout: 20)
    }

    func settingsOpen(target: String) async throws -> SimpleResponse {
        try await postJSON(SimpleResponse.self, path: "/api/settings/open", body: ["target": target])
    }
}
