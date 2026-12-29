import AppKit
import Foundation

/// Loads brand-final assets from the app bundle (or the repo during `swift run`).
enum BrandAssets {
    private static let repoRootCandidates: [URL] = {
        var roots: [URL] = []
        let fm = FileManager.default
        let cwd = URL(fileURLWithPath: fm.currentDirectoryPath, isDirectory: true)
        roots.append(cwd)
        roots.append(cwd.deletingLastPathComponent())
        roots.append(cwd.deletingLastPathComponent().deletingLastPathComponent())
        if let exe = Bundle.main.executableURL?.resolvingSymlinksInPath() {
            var dir = exe.deletingLastPathComponent()
            for _ in 0..<8 {
                roots.append(dir)
                dir = dir.deletingLastPathComponent()
            }
        }
        return roots
    }()

    private static func repoRelativePath(for name: String, ext: String) -> String? {
        switch "\(name).\(ext)" {
        case "AppIcon.icns": return "native/Resources/AppIcon.icns"
        case "AppIcon-1024.png": return "native/Resources/AppIcon-1024.png"
        case "MenuBarIcon.png": return "native/Resources/MenuBarIcon.png"
        case "MenuBarIcon@2x.png": return "native/Resources/MenuBarIcon@2x.png"
        case "logo-primary-128.png": return "native/Resources/logo-primary-128.png"
        case "logo-horizontal-128.png": return "native/Resources/logo-horizontal-128.png"
        case "illust-empty-noresult.png": return "native/Resources/illust-empty-noresult.png"
        case "illust-firstrun.png": return "native/Resources/illust-firstrun.png"
        case "illust-allclear.png": return "native/Resources/illust-allclear.png"
        default: return nil
        }
    }

    static func url(for name: String, ext: String) -> URL? {
        if let bundled = Bundle.main.url(forResource: name, withExtension: ext) {
            return bundled
        }
        if let dir = ProcessInfo.processInfo.environment["TREEMOIR_RESOURCES_DIR"], !dir.isEmpty {
            let candidate = URL(fileURLWithPath: dir).appendingPathComponent("\(name).\(ext)")
            if FileManager.default.fileExists(atPath: candidate.path) { return candidate }
        }
        if let rel = repoRelativePath(for: name, ext: ext) {
            for root in repoRootCandidates {
                let candidate = root.appendingPathComponent(rel)
                if FileManager.default.fileExists(atPath: candidate.path) { return candidate }
            }
        }
        return nil
    }

    static func nsImage(_ name: String, ext: String = "png") -> NSImage? {
        guard let url = url(for: name, ext: ext) else { return nil }
        return NSImage(contentsOf: url)
    }

    static func menuBarIcon() -> NSImage? {
        if let img = nsImage("MenuBarIcon@2x", ext: "png") ?? nsImage("MenuBarIcon", ext: "png") {
            img.size = NSSize(width: 18, height: 18)
            img.isTemplate = true
            return img
        }
        if let fallback = NSImage(systemSymbolName: "circle.circle", accessibilityDescription: "Treemoir") {
            fallback.isTemplate = true
            return fallback
        }
        return nil
    }
}
