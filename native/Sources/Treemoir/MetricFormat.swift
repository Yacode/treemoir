import Foundation

/// Single source of truth for relationship metric values and deltas.
/// All headline indices use one decimal place; deltas use the same rounding
/// (half-step threshold 0.05) so the temperature card, relationship-change
/// card, metric cells and neutral summary always show the exact same number.
enum MetricFormat {
    static let deltaEpsilon = 0.05

    static func rounded1(_ value: Double) -> Double {
        guard value.isFinite else { return 0.0 }
        let r = (value * 10.0).rounded() / 10.0
        return abs(r) < 1e-9 ? 0.0 : r
    }

    static func value(_ value: Double?) -> String {
        guard let value, value.isFinite else { return "—" }
        return String(format: "%.1f", rounded1(value))
    }

    /// Signed delta for summaries, e.g. `+0.6`, `-1.0`; `持平` inside tolerance; `—` when unavailable.
    static func signedDelta(_ delta: Double?) -> String {
        guard let delta, delta.isFinite else { return "—" }
        let r = rounded1(delta)
        if abs(r) < deltaEpsilon { return "持平" }
        return String(format: "%+.1f", r)
    }

    /// Directional delta for cards, e.g. `↑ 0.6`, `↓ 1.0`; never returns `↑0` / `↓0`.
    static func arrowDelta(_ delta: Double?) -> String {
        guard let delta, delta.isFinite else { return "—" }
        let r = rounded1(delta)
        if abs(r) < deltaEpsilon { return "持平" }
        let arrow = r > 0 ? "↑" : "↓"
        return "\(arrow) \(String(format: "%.1f", abs(r)))"
    }

    static func isPositive(_ delta: Double?) -> Bool {
        guard let delta, delta.isFinite else { return false }
        return rounded1(delta) >= deltaEpsilon
    }

    static func isNegative(_ delta: Double?) -> Bool {
        guard let delta, delta.isFinite else { return false }
        return rounded1(delta) <= -deltaEpsilon
    }

    static func previousCurrent(_ previous: Double?, _ current: Double?) -> String? {
        guard let previous, let current, previous.isFinite, current.isFinite else { return nil }
        return "\(value(previous)) → \(value(current))"
    }

    /// Neutral, complete three-metric summary using the same formatted deltas as the cards.
    static func neutralSummary(relation: Double?, interaction: Double?, emotion: Double?) -> String? {
        if relation == nil && interaction == nil && emotion == nil { return nil }
        let r = signedDelta(relation)
        let i = signedDelta(interaction)
        let e = signedDelta(emotion)
        return "较上期：关系指数 \(r)，互动指数 \(i)，情绪指数 \(e)。"
    }
}
