import Foundation
import os

/// Lightweight, opt-in instrumentation for the 3.1 smoothness work. Signposts are
/// emitted to the points-of-interest log and cheap counters are kept in memory;
/// nothing is persisted or sent anywhere.
final class PerfCounterStore: @unchecked Sendable {
    private let lock = NSLock()
    private var counts: [String: Int] = [:]
    private var totalMs: [String: Double] = [:]
    private var starts: [String: UInt64] = [:]

    private func now() -> UInt64 { DispatchTime.now().uptimeNanoseconds }

    func increment(_ key: String, _ delta: Int = 1) {
        lock.lock(); counts[key, default: 0] += delta; lock.unlock()
    }

    func begin(_ key: String) {
        lock.lock()
        starts[key] = now()
        counts["start.\(key)", default: 0] += 1
        lock.unlock()
    }

    @discardableResult
    func end(_ key: String) -> Double? {
        lock.lock()
        let start = starts.removeValue(forKey: key)
        lock.unlock()
        guard let start else { return nil }
        let ms = Double(now() &- start) / 1_000_000.0
        lock.lock()
        counts["done.\(key)", default: 0] += 1
        totalMs[key, default: 0] += ms
        lock.unlock()
        return ms
    }

    func reset() {
        lock.lock()
        counts.removeAll()
        totalMs.removeAll()
        starts.removeAll()
        lock.unlock()
    }

    func summary() -> String {
        lock.lock()
        let c = counts
        let t = totalMs
        lock.unlock()
        var lines: [String] = []
        let keys = Set(c.keys).union(t.keys).sorted()
        for key in keys {
            let count = c[key] ?? 0
            if let total = t[key], let done = c["done.\(key)"], done > 0 {
                let avg = String(format: "%.2f", total / Double(done))
                let sum = String(format: "%.2f", total)
                lines.append("\(key) done=\(done) avgMs=\(avg) totalMs=\(sum)")
            } else {
                lines.append("\(key)=\(count)")
            }
        }
        return lines.joined(separator: "; ")
    }
}

enum Perf {
    static let store = PerfCounterStore()
    private static let signposter = OSSignposter(subsystem: "com.treemoir.app", category: .pointsOfInterest)

    static func count(_ key: String, _ delta: Int = 1) {
        store.increment(key, delta)
    }

    static func begin(_ key: String) {
        store.begin(key)
        signposter.emitEvent("PerfBegin", "\(key)")
    }

    @discardableResult
    static func end(_ key: String) -> Double? {
        signposter.emitEvent("PerfEnd", "\(key)")
        return store.end(key)
    }

    static func measure<T>(_ key: String, _ body: () -> T) -> T {
        begin(key)
        defer { end(key) }
        return body()
    }

    static func reset() { store.reset() }
    static func summary() -> String { store.summary() }
    static func printSummary(tag: String = "perf") {
        print("[\(tag)] \(summary())")
    }
}
