import AppKit
import SwiftUI

// Debug-only state bus used by the one-shot M2 screenshot batch. It is inert unless
// the process is launched with TREEMOIR_BATCH_SHOTS=m2; normal users never touch it.

@MainActor
final class DebugBus: ObservableObject {
    static let shared = DebugBus()

    @Published var revision = 0

    var peopleSheet = ""          // "", edit, add, relation, ai, aiConfirm
    var peopleAnchor = ""         // temperature, trend, dimensions, ai, stats
    var peopleRefreshAlert = false

    var pushKindChooser = false
    var pushWizard = false
    var wizardKind = "session"
    var wizardEditingFirst = false
    var wizardCopy = false
    var wizardStep = 1
    var wizardValidate = false
    var pushLLMEditor = false
    var pushLLMNew = false
    var pushLLMBackup = false
    var pushBarkEditor = false
    var pushBarkNew = false
    var taskMoreTaskId = -999
    var historyExpandFirst = false

    var settingsAnchor = ""
    var settingsTech = false
    var settingsMCP = false

    var welcomeStep = ""

    func bump() { revision &+= 1 }

    func resetSheets() {
        peopleSheet = ""
        peopleRefreshAlert = false
        pushKindChooser = false
        pushWizard = false
        pushLLMEditor = false
        pushBarkEditor = false
        taskMoreTaskId = -999
        bump()
    }
}

@MainActor
final class BatchShotRunner {
    let app: AppState
    let outDir: URL
    private var started = false

    init(app: AppState, outDir: URL) {
        self.app = app
        self.outDir = outDir
    }

    func startIfRequested() {
        let env = ProcessInfo.processInfo.environment
        let shotMode = env["TREEMOIR_BATCH_SHOTS"] ?? ""
        guard ["m2", "m3"].contains(shotMode), !started else { return }
        started = true
        try? FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)
        try? FileManager.default.removeItem(at: outDir.appendingPathComponent(".shot-request"))
        try? FileManager.default.removeItem(at: outDir.appendingPathComponent(".shot-done"))
        Task { await run() }
    }

    private func settle(_ seconds: Double) async {
        try? await Task.sleep(nanoseconds: UInt64(max(0.05, seconds) * 1_000_000_000))
    }

    private var mainWindow: NSWindow? {
        NSApp.windows.first(where: { $0.identifier?.rawValue == "treemoir.main" })
    }

    private var welcomeWindow: NSWindow? {
        NSApp.windows.first(where: { $0.identifier?.rawValue == "treemoir.welcome" })
    }

    private func shoot(_ name: String, window: NSWindow? = nil) {
        let target = window ?? mainWindow
        guard let w = target else { return }
        requestShot(windowNumber: w.windowNumber, name: name)
        // SwiftUI sheets/alerts are separate windows attached to the main window.
        if window == nil, let sheet = mainWindow?.attachedSheet {
            requestShot(windowNumber: sheet.windowNumber, name: name.replacingOccurrences(of: ".png", with: "-sheet.png"))
            if let nested = sheet.attachedSheet {
                requestShot(windowNumber: nested.windowNumber, name: name.replacingOccurrences(of: ".png", with: "-sheet2.png"))
            }
        }
    }

    private func requestShot(windowNumber: Int, name: String) {
        let req = outDir.appendingPathComponent(".shot-request")
        let ack = outDir.appendingPathComponent(".shot-done")
        try? FileManager.default.removeItem(at: ack)
        let payload = "\(windowNumber)|\(name)\n"
        try? payload.write(to: req, atomically: true, encoding: .utf8)
        let deadline = Date().addingTimeInterval(6)
        while Date() < deadline {
            if FileManager.default.fileExists(atPath: ack.path) { break }
            RunLoop.current.run(until: Date().addingTimeInterval(0.04))
        }
        try? FileManager.default.removeItem(at: req)
        try? FileManager.default.removeItem(at: ack)
    }

    private func apply(_ update: (DebugBus) -> Void) {
        update(DebugBus.shared)
        DebugBus.shared.bump()
    }

    private func waitForPeople() async {
        for _ in 0..<50 {
            if app.people.detail != nil { break }
            await settle(0.15)
        }
    }

    private func waitForPush() async {
        for _ in 0..<50 {
            if app.push.loadedOnce { break }
            await settle(0.15)
        }
    }

    private func capturePeople(_ suffix: String, anchor: String) async {
        app.section = .people
        apply { $0.peopleAnchor = anchor }
        await settle(1.0)
        shoot("m2-\(suffix)-people-\(anchor.isEmpty ? "top" : anchor).png")
    }

    private func run() async {
        let env = ProcessInfo.processInfo.environment
        let mode = env["TREEMOIR_BATCH_SCOPE"] ?? (env["TREEMOIR_BATCH_SHOTS"] == "m3" ? "m3" : "all")

        // Wait for the window and first loads.
        await settle(2.2)
        guard mainWindow != nil else { return }

        if mode == "m3" {
            await runM3()
            apply { $0.resetSheets() }
            await settle(0.5)
            NSApp.terminate(nil)
            return
        }

        if mode == "all" || mode == "people" {
            app.setAppearance(.light)
            app.section = .people
            app.pushTab = .tasks
            await waitForPeople()
            await settle(1.0)
            await capturePeople("light", anchor: "top")
            app.setAppearance(.dark)
            await settle(0.7)
            shoot("m2-dark-people-top.png")
            app.setAppearance(.light)
            await settle(0.7)

            // Select the next archived person to show trend / AI sections.
            if let target = app.people.items.dropFirst().first {
                app.people.select(id: target.id, window: "12m", force: true)
            }
            await settle(2.4)
            await capturePeople("light", anchor: "trend")
            app.setAppearance(.dark)
            await settle(0.7)
            shoot("m2-dark-people-trend.png")
            app.setAppearance(.light)
            await settle(0.6)
            await capturePeople("light", anchor: "ai")
            app.setAppearance(.dark)
            await settle(0.6)
            shoot("m2-dark-people-ai.png")
            app.setAppearance(.light)
            await settle(0.6)

            // Edit sheet
            apply { $0.peopleSheet = "edit"; $0.peopleAnchor = "" }
            await settle(1.4)
            shoot("m2-light-people-edit.png")
            apply { $0.peopleSheet = "" }
            await settle(0.9)

            // Relation sheet
            apply { $0.peopleSheet = "relation" }
            await settle(1.2)
            shoot("m2-light-people-relation.png")
            apply { $0.peopleSheet = "" }
            await settle(0.9)

            // AI generate confirmation (never confirmed automatically)
            apply { $0.peopleSheet = "aiConfirm" }
            await settle(1.2)
            shoot("m2-light-people-ai-confirm.png")
            apply { $0.peopleSheet = "" }
            await settle(0.9)

            // Add person sheet
            apply { $0.peopleSheet = "add" }
            await settle(1.4)
            shoot("m2-light-people-add.png")
            apply { $0.peopleSheet = "" }
            await settle(0.8)
        }

        if mode == "all" || mode == "push" {
            app.setAppearance(.light)
            app.section = .push
            app.pushTab = .tasks
            await waitForPush()
            await settle(1.0)
            shoot("m2-light-push-tasks.png")
            app.setAppearance(.dark)
            await settle(0.7)
            shoot("m2-dark-push-tasks.png")
            app.setAppearance(.light)
            await settle(0.6)

            // Task card expanded "更多" menu
            if let first = app.push.tasks.first {
                apply { $0.taskMoreTaskId = first.id }
                await settle(0.8)
                shoot("m2-light-push-task-more.png")
                apply { $0.taskMoreTaskId = -999 }
                await settle(0.5)
            }

            // AI models tab + editor
            app.pushTab = .llm
            await settle(1.0)
            shoot("m2-light-push-llm.png")
            apply { $0.pushLLMEditor = true; $0.pushLLMNew = false; $0.pushLLMBackup = false }
            await settle(1.4)
            shoot("m2-light-push-llm-editor.png")
            apply { $0.pushLLMBackup = true }
            await settle(0.7)
            shoot("m2-light-push-llm-editor-backup.png")
            apply { $0.pushLLMEditor = false; $0.pushLLMBackup = false }
            await settle(1.0)

            // Bark tab + editor
            app.pushTab = .bark
            await settle(1.0)
            shoot("m2-light-push-bark.png")
            apply { $0.pushBarkEditor = true; $0.pushBarkNew = false }
            await settle(1.4)
            shoot("m2-light-push-bark-editor.png")
            apply { $0.pushBarkEditor = false }
            await settle(0.9)

            // History tab + expanded first run
            app.pushTab = .history
            await settle(1.0)
            apply { $0.historyExpandFirst = true }
            await settle(0.8)
            shoot("m2-light-push-history.png")
            app.setAppearance(.dark)
            await settle(0.6)
            shoot("m2-dark-push-history.png")
            app.setAppearance(.light)
            await settle(0.6)
            apply { $0.historyExpandFirst = false }

            // Task wizard, 3 steps + validation
            app.pushTab = .tasks
            await settle(0.8)
            apply { $0.pushWizard = true; $0.wizardKind = "session"; $0.wizardEditingFirst = false; $0.wizardCopy = false; $0.wizardStep = 1; $0.wizardValidate = false }
            await settle(1.5)
            shoot("m2-light-push-wizard-step1.png")
            apply { $0.wizardStep = 2 }
            await settle(0.8)
            shoot("m2-light-push-wizard-step2.png")
            apply { $0.wizardStep = 3 }
            await settle(0.8)
            shoot("m2-light-push-wizard-step3.png")
            // validation: step 1 with no chats selected triggers alert
            apply { $0.wizardStep = 1; $0.wizardValidate = false }
            await settle(0.6)
            apply { $0.wizardValidate = true }
            await settle(1.0)
            shoot("m2-light-push-wizard-validation.png")
            apply { $0.wizardValidate = false; $0.pushWizard = false }
            await settle(1.0)

            // Kind chooser
            apply { $0.pushKindChooser = true }
            await settle(1.0)
            shoot("m2-light-push-kind-chooser.png")
            apply { $0.pushKindChooser = false }
            await settle(0.8)
        }

        if mode == "all" || mode == "settings" {
            app.setAppearance(.light)
            app.section = .settings
            await settle(3.2)
            shoot("m2-light-settings-top.png")
            await app.status.refresh(silent: true)
            await settle(1.0)
            apply { $0.settingsAnchor = "appearance"; $0.settingsTech = false; $0.settingsMCP = false }
            await settle(0.9)
            shoot("m2-light-settings-appearance-privacy.png")
            apply { $0.settingsAnchor = "mcp"; $0.settingsTech = true; $0.settingsMCP = true }
            await settle(1.2)
            shoot("m2-light-settings-mcp.png")
            app.setAppearance(.dark)
            await settle(0.8)
            shoot("m2-dark-settings-mcp.png")
            apply { $0.settingsAnchor = "status"; $0.settingsTech = false }
            await settle(0.9)
            shoot("m2-dark-settings-top.png")
            apply { $0.settingsAnchor = "about"; $0.settingsTech = false; $0.settingsMCP = false }
            await settle(0.9)
            shoot("m2-dark-settings-about.png")
            app.setAppearance(.light)
            await settle(0.7)
            apply { $0.settingsAnchor = "about" }
            await settle(0.8)
            shoot("m2-light-settings-about.png")
        }

        if mode == "all" || mode == "welcome" {
            await captureWelcome()
        }

        // Leave no modal state behind and quit cleanly (one launch, one exit).
        apply { $0.resetSheets() }
        await settle(0.6)
        NSApp.terminate(nil)
    }

    private func runM3() async {
        app.setAppearance(.light)
        app.section = .settings
        // Wait for the native supervisor (fresh temp home) to become ready.
        for _ in 0..<240 {
            if app.connection.isConnected { break }
            await settle(0.2)
        }
        await settle(2.0)
        shoot("m3-light-settings-supervisor.png")
        app.section = .search
        await settle(1.2)
        shoot("m3-light-search-home.png")
        app.openWelcome(step: .check)
        await settle(2.2)
        shoot("m3-light-welcome-clean-check.png", window: welcomeWindow)
        app.closeWelcome()
        await settle(0.5)
    }

    private func decodeWelcome(_ json: String) -> WelcomeStatus? {
        let dec = JSONDecoder()
        dec.keyDecodingStrategy = .convertFromSnakeCase
        guard let data = json.data(using: .utf8) else { return nil }
        return try? dec.decode(WelcomeStatus.self, from: data)
    }

    private func setWelcomeStep(_ raw: String) {
        apply { $0.welcomeStep = raw }
        switch raw {
        case "check": app.welcome.step = .check
        case "organize": app.welcome.step = .organize
        case "done": app.welcome.step = .done
        default: app.welcome.step = .welcome
        }
    }

    private func captureWelcome() async {
        app.setAppearance(.light)
        app.openWelcome(step: .welcome)
        await settle(2.2)
        shoot("m2-light-welcome-welcome.png", window: welcomeWindow)
        setWelcomeStep("check")
        await settle(0.8)
        shoot("m2-light-welcome-check.png", window: welcomeWindow)
        setWelcomeStep("organize")
        await settle(0.8)
        shoot("m2-light-welcome-organize.png", window: welcomeWindow)
        setWelcomeStep("done")
        await settle(0.8)
        shoot("m2-light-welcome-done.png", window: welcomeWindow)

        app.setAppearance(.dark)
        setWelcomeStep("welcome")
        await settle(0.8)
        shoot("m2-dark-welcome-welcome.png", window: welcomeWindow)
        app.setAppearance(.light)
        await settle(0.5)

        // Synthetic fixture states (never call real AI/push/network writes).
        let cleanJSON = """
        {"ok":true,"version":"2.1.1","checks":[
          {"id":"wechat","title":"微信","status":"action","label":"未检测到微信","detail":"请先安装并登录微信，再重新检查。","action":"recheck"},
          {"id":"permission","title":"完全磁盘访问权限","status":"skip","label":"装好微信并登录后再检查","detail":"还没有可检查的微信数据目录。"},
          {"id":"key","title":"主密钥","status":"skip","label":"装好微信并登录后再检查","detail":"还没有可检查的微信账号。"},
          {"id":"components","title":"运行组件","status":"ok","label":"搜索、图片文字识别、本机模型与同步组件都已就绪","detail":"都随应用一起装好。"},
          {"id":"index","title":"聊天记录","status":"skip","label":"还没有可以搜索的聊天记录","detail":"第一次整理需要从微信只读解密并建立索引。"}],
          "stage":{"code":"blocked","label":"还没检测到可用的微信","detail":"请确认已安装并登录微信；当前版本未验证时，自动同步会暂停。装好后点“重新检查”。","action":"recheck"},
          "index":{"messages_total":0,"coverage_pct":null,"chunks":0,"pending":0,"chat_count":0,"people_count":0,"media_phase":"","media_ocr_done":0,"media_ocr_total":0},
          "setup":{"error":"NO_ACCOUNTS","tcc_denied":false,"data_root_exists":false,"assets_exists":false,"accounts":[]},
          "permission":{"status":"skip","tcc_denied":false,"data_root_exists":false},
          "key":{"status":"skip","has_key":false,"account":"","service":"","import_cmd":"/Applications/Treemoir.app/Contents/Resources/bin/wechat-index-key-import"},
          "wechat":{"detected":false,"version":"","build":"","status":"not_installed","supported":false}}
        """
        if let s = decodeWelcome(cleanJSON) {
            app.welcome.status = s
            app.welcome.loaded = true
            app.welcome.step = .check
            await settle(0.8)
            shoot("m2-light-welcome-clean-check.png", window: welcomeWindow)
            app.welcome.step = .organize
            await settle(0.8)
            shoot("m2-light-welcome-clean-blocked.png", window: welcomeWindow)
            app.welcome.step = .done
            await settle(0.8)
            shoot("m2-light-welcome-clean-done.png", window: welcomeWindow)
        }

        let permJSON = """
        {"ok":true,"version":"2.1.1","checks":[
          {"id":"wechat","title":"微信","status":"ok","label":"微信 4.2.0 · 已验证","detail":"已检测到微信，读取只读。"},
          {"id":"permission","title":"完全磁盘访问权限","status":"action","label":"还没有读到微信的聊天文件","detail":"需要打开“完全磁盘访问权限”，Treemoir 才读得到它们。已有数据不会受影响。","action":"open_permission"},
          {"id":"key","title":"主密钥","status":"skip","label":"开启权限后再检查","detail":"还没有可检查的微信账号。"},
          {"id":"components","title":"运行组件","status":"ok","label":"搜索、图片文字识别、本机模型与同步组件都已就绪","detail":"都随应用一起装好。"},
          {"id":"index","title":"聊天记录","status":"skip","label":"还没有可以搜索的聊天记录","detail":"第一次整理需要从微信只读解密并建立索引。"}],
          "stage":{"code":"blocked","label":"还没有读到微信的聊天文件","detail":"需要打开“完全磁盘访问权限”，Treemoir 才读得到它们。已有数据不会受影响。","action":"open_permission"},
          "index":{"messages_total":0,"coverage_pct":null,"chunks":0,"pending":0,"chat_count":0,"people_count":0,"media_phase":"","media_ocr_done":0,"media_ocr_total":0},
          "setup":{"error":"DATA_ACCESS_DENIED","tcc_denied":true,"data_root_exists":true,"assets_exists":false,"accounts":["demo"]},
          "permission":{"status":"action","tcc_denied":true,"data_root_exists":true},
          "key":{"status":"skip","has_key":false,"account":"","service":"","import_cmd":"/Applications/Treemoir.app/Contents/Resources/bin/wechat-index-key-import"},
          "wechat":{"detected":true,"version":"4.2.0","build":"270416","status":"supported","supported":true}}
        """
        if let s = decodeWelcome(permJSON) {
            app.welcome.status = s
            app.welcome.loaded = true
            app.welcome.step = .check
            await settle(0.8)
            shoot("m2-light-welcome-perm-check.png", window: welcomeWindow)
            app.welcome.step = .organize
            await settle(0.8)
            shoot("m2-light-welcome-perm-blocked.png", window: welcomeWindow)
        }

        let keyJSON = """
        {"ok":true,"version":"2.1.1","checks":[
          {"id":"wechat","title":"微信","status":"ok","label":"微信 4.2.0 · 已验证","detail":"已检测到微信，读取只读。"},
          {"id":"permission","title":"完全磁盘访问权限","status":"ok","label":"已获得完全磁盘访问权限","detail":"可以读取微信的聊天文件。"},
          {"id":"key","title":"主密钥","status":"action","label":"缺少主密钥","detail":"读取新消息需要主密钥。可以在终端运行 Treemoir 自带的导入命令，或从旧 Mac 迁移；没有密钥也可以先用已有索引。","action":"import_key"},
          {"id":"components","title":"运行组件","status":"ok","label":"搜索、图片文字识别、本机模型与同步组件都已就绪","detail":"都随应用一起装好。"},
          {"id":"index","title":"聊天记录","status":"action","label":"还没有可以搜索的聊天记录","detail":"第一次整理需要从微信只读解密并建立索引。"}],
          "stage":{"code":"organizing","label":"正在整理你的聊天记录","detail":"第一次会久一点，通常几分钟。可以先去忙别的，不用守着这个窗口；整理会在后台继续。"},
          "index":{"messages_total":0,"coverage_pct":null,"chunks":0,"pending":0,"chat_count":0,"people_count":0,"media_phase":"","media_ocr_done":0,"media_ocr_total":0},
          "setup":{"error":null,"tcc_denied":false,"data_root_exists":true,"assets_exists":true,"accounts":["demo"]},
          "permission":{"status":"ok","tcc_denied":false,"data_root_exists":true},
          "key":{"status":"missing","has_key":false,"account":"demo","service":"com.treemoir.keys","import_cmd":"/Applications/Treemoir.app/Contents/Resources/bin/wechat-index-key-import"},
          "wechat":{"detected":true,"version":"4.2.0","build":"270416","status":"supported","supported":true}}
        """
        if let s = decodeWelcome(keyJSON) {
            app.welcome.status = s
            app.welcome.loaded = true
            app.welcome.step = .check
            await settle(0.8)
            shoot("m2-light-welcome-key-check.png", window: welcomeWindow)
        }

        // Restore real loaded status then close welcome window.
        await app.welcome.load()
        app.welcome.step = .welcome
        app.closeWelcome()
        await settle(0.5)
    }
}
