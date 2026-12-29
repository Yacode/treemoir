import Foundation

struct NativeRuntimeSnapshot {
    let ready: Bool
    let port: Int?
    let token: String?
    let pid: Int?
}

/// Owns the bundled headless Python supervisor when no existing service is running.
/// If a healthy service (new or legacy 2.1.1) is already live, it attaches and never
/// kills or replaces that external process.
@MainActor
final class SupervisorController {
    let homeURL: URL
    let resourcesURL: URL?

    private(set) var process: Process?
    private(set) var ownsProcess = false
    private(set) var attachedExternalPID: Int?
    private(set) var attachedLegacy = false
    private(set) var lastError: String?
    private(set) var lastTechnicalDetail: String?
    private(set) var intentionallyStopped = false

    private var logHandle: FileHandle?
    var onUnexpectedExit: (() -> Void)?

    init(homeURL: URL, resourcesURL: URL? = nil) {
        self.homeURL = homeURL.standardizedFileURL
        self.resourcesURL = resourcesURL
    }

    var isAutoStartEnabled: Bool {
        let raw = (ProcessInfo.processInfo.environment["TREEMOIR_SUPERVISOR_AUTOSTART"] ?? "1")
            .trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return !["0", "false", "no", "off"].contains(raw)
    }

    static func resolveResourcesURL() -> URL? {
        let fm = FileManager.default
        let env = ProcessInfo.processInfo.environment
        if let raw = env["TREEMOIR_RESOURCES_DIR"]?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty {
            let dir = URL(fileURLWithPath: (raw as NSString).expandingTildeInPath, isDirectory: true)
            if validResources(dir) { return dir }
        }
        if let res = Bundle.main.resourceURL, validResources(res) { return res }
        var dir = URL(fileURLWithPath: CommandLine.arguments[0]).resolvingSymlinksInPath().deletingLastPathComponent()
        for _ in 0..<8 {
            if validResources(dir) { return dir }
            let res = dir.appendingPathComponent("Resources", isDirectory: true)
            if validResources(res) { return res }
            let parent = dir.deletingLastPathComponent()
            if parent.path == dir.path { break }
            dir = parent
        }
        let cwd = URL(fileURLWithPath: fm.currentDirectoryPath, isDirectory: true)
        if validResources(cwd) { return cwd }
        return nil
    }

    static func validResources(_ dir: URL) -> Bool {
        let fm = FileManager.default
        return fm.fileExists(atPath: dir.appendingPathComponent("engine/appsupport/supervisor.py").path)
            && fm.isExecutableFile(atPath: dir.appendingPathComponent("runtime/python/bin/python3").path)
    }

    // MARK: - Runtime discovery

    func readRuntime() -> NativeRuntimeSnapshot {
        let path = homeURL.appendingPathComponent("runtime.json")
        guard let data = try? Data(contentsOf: path),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return NativeRuntimeSnapshot(ready: false, port: nil, token: nil, pid: nil)
        }
        let port = obj["port"] as? Int
        let token = obj["token"] as? String
        let pid = obj["pid"] as? Int
        let ready = (obj["ready"] as? Bool) == true && port != nil && port! > 0 && !(token?.isEmpty ?? true)
        return NativeRuntimeSnapshot(ready: ready, port: port, token: token, pid: pid)
    }

    func isProcessAlive(_ pid: Int) -> Bool {
        guard pid > 0 else { return false }
        if kill(pid_t(pid), 0) == 0 { return true }
        return errno == EPERM
    }

    func isRuntimeAlive(_ snapshot: NativeRuntimeSnapshot) -> Bool {
        guard let pid = snapshot.pid, pid != Int(getpid()) else { return false }
        return isProcessAlive(pid)
    }

    func markExternalAttached(pid: Int?, legacy: Bool) {
        guard !ownsProcess else { return }
        attachedExternalPID = pid
        attachedLegacy = legacy
    }

    func clearExternalAttachment() {
        guard !ownsProcess else { return }
        attachedExternalPID = nil
        attachedLegacy = false
    }

    func waitForExternalReady(pid: Int, timeout: Double = 18.0) async -> NativeRuntimeSnapshot? {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if !isProcessAlive(pid) { return nil }
            let rt = readRuntime()
            if rt.ready, rt.pid == pid, rt.port != nil, rt.token != nil { return rt }
            try? await Task.sleep(nanoseconds: 250_000_000)
        }
        return nil
    }

    // MARK: - Owned supervisor lifecycle

    func startOwned() async -> Bool {
        guard isAutoStartEnabled else {
            lastError = "后台服务自动启动已关闭。"
            return false
        }
        if let proc = process, proc.isRunning {
            ownsProcess = true
            return true
        }
        guard let res = resourcesURL ?? Self.resolveResourcesURL() else {
            fail("内置组件不完整，请重新安装 Treemoir。",
                 technical: "找不到内置的本地记忆库组件（resourcesURL=nil）")
            return false
        }
        let fm = FileManager.default
        let python = res.appendingPathComponent("runtime/python/bin/python3").path
        let script = res.appendingPathComponent("engine/appsupport/supervisor.py").path
        guard fm.isExecutableFile(atPath: python), fm.fileExists(atPath: script) else {
            fail("内置组件不完整，请重新安装 Treemoir。",
                 technical: "缺少 Python 或 supervisor.py：python=\(python)，script=\(script)")
            return false
        }

        let logsDir = homeURL.appendingPathComponent("logs", isDirectory: true)
        do {
            try fm.createDirectory(at: homeURL, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            try fm.createDirectory(at: logsDir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        } catch {
            fail("无法准备数据目录，请稍后再试。",
                 technical: "无法创建数据目录 \(homeURL.path)：\(error.localizedDescription)")
            return false
        }
        let logURL = logsDir.appendingPathComponent("supervisor.log")
        if !fm.fileExists(atPath: logURL.path) {
            fm.createFile(atPath: logURL.path, contents: nil, attributes: [.posixPermissions: 0o600])
        }
        guard let handle = try? FileHandle(forWritingTo: logURL) else {
            fail("无法写入运行日志，请稍后再试。",
                 technical: "无法写入后台服务日志：\(logURL.path)")
            return false
        }
        _ = try? handle.seekToEnd()

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: python)
        proc.arguments = ["-u", script]
        proc.currentDirectoryURL = homeURL
        var env = ProcessInfo.processInfo.environment
        env["TREEMOIR_HOME"] = homeURL.path
        env["WECHAT_INDEX_HOME"] = homeURL.path
        env["WECHAT_INDEX_PARENT_PID"] = String(getpid())
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONWARNINGS"] = "ignore::SyntaxWarning"
        env["HF_HUB_OFFLINE"] = "1"
        env["HF_HUB_DISABLE_TELEMETRY"] = "1"
        proc.environment = env
        proc.standardInput = FileHandle.nullDevice
        proc.standardOutput = handle
        proc.standardError = handle
        proc.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async {
                guard let self else { return }
                let wasIntentional = self.intentionallyStopped
                self.ownsProcess = false
                self.process = nil
                try? self.logHandle?.close()
                self.logHandle = nil
                if !wasIntentional {
                    self.lastError = "后台服务意外退出，请点“刷新状态”或重新打开 Treemoir 重试。"
                    self.lastTechnicalDetail = nil
                    self.onUnexpectedExit?()
                }
            }
        }

        do {
            try proc.run()
            process = proc
            logHandle = handle
            ownsProcess = true
            intentionallyStopped = false
            attachedExternalPID = nil
            attachedLegacy = false
            lastError = nil
            lastTechnicalDetail = nil
        } catch {
            try? handle.close()
            fail("内置组件没能启动，请点“重试”；如果反复出现，请重新安装 Treemoir。",
                 technical: "后台服务无法启动：\(error.localizedDescription)")
            return false
        }

        let timeout = Double(ProcessInfo.processInfo.environment["TREEMOIR_SUPERVISOR_START_TIMEOUT"] ?? "") ?? 45.0
        let deadline = Date().addingTimeInterval(max(5.0, timeout))
        let childPID = Int(proc.processIdentifier)
        while Date() < deadline {
            if !proc.isRunning {
                fail("后台服务启动后马上退出了，请点“重试”；如果反复出现，请查看运行日志。",
                     technical: "后台服务启动后马上退出；日志末尾：\n\(tailLog())")
                cleanupFailedStart()
                return false
            }
            let rt = readRuntime()
            if rt.ready, rt.pid == childPID, rt.port != nil, rt.token != nil {
                return true
            }
            try? await Task.sleep(nanoseconds: 250_000_000)
        }
        fail("后台服务启动超时，请稍后点“重试”。",
             technical: "后台服务启动超时；日志末尾：\n\(tailLog())")
        stopOwned()
        return false
    }

    /// Stores plain copy for the UI and keeps low-level details for logs/技术详情 only.
    /// Never schedules an automatic restart.
    private func fail(_ message: String, technical: String?) {
        lastError = message
        lastTechnicalDetail = technical
        guard let technical, !technical.isEmpty else { return }
        let dir = homeURL.appendingPathComponent("logs", isDirectory: true)
        let fm = FileManager.default
        if fm.fileExists(atPath: dir.path) {
            let url = dir.appendingPathComponent("native-app.log")
            let line = "[\(ISO8601DateFormatter().string(from: Date()))] \(technical)\n"
            if let data = line.data(using: .utf8) {
                if !fm.fileExists(atPath: url.path) {
                    fm.createFile(atPath: url.path, contents: nil, attributes: [.posixPermissions: 0o600])
                }
                if let h = try? FileHandle(forWritingTo: url) {
                    _ = try? h.seekToEnd()
                    try? h.write(contentsOf: data)
                    try? h.close()
                }
            }
        }
    }

    private func cleanupFailedStart() {
        if let proc = process, proc.isRunning {
            proc.terminate()
        }
        process = nil
        ownsProcess = false
        try? logHandle?.close()
        logHandle = nil
    }

    func stopOwned() {
        intentionallyStopped = true
        guard let proc = process else {
            ownsProcess = false
            return
        }
        if proc.isRunning {
            proc.terminate()
            let deadline = Date().addingTimeInterval(6.0)
            while proc.isRunning && Date() < deadline {
                usleep(50_000)
            }
            if proc.isRunning {
                kill(proc.processIdentifier, SIGKILL)
                usleep(100_000)
            }
        }
        process = nil
        ownsProcess = false
        attachedExternalPID = nil
        attachedLegacy = false
        try? logHandle?.close()
        logHandle = nil
    }

    func tailLog(limit: Int = 900) -> String {
        let url = homeURL.appendingPathComponent("logs/supervisor.log")
        guard let data = try? Data(contentsOf: url) else { return "" }
        let slice = data.count > limit ? data.suffix(limit) : data
        return String(data: slice, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }
}
