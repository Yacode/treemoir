import Foundation

/// Relative share calculation for the “来往平衡” two-sided bars. Both sides sum
/// to exactly 100 after rounding; all-zero / no-data returns nil (grey state).
enum BalanceShare {
    static func shares(me rawMe: Double, ta rawTa: Double) -> (mePct: Int, taPct: Int, balanced: Bool)? {
        let me = max(0.0, rawMe.isFinite ? rawMe : 0.0)
        let ta = max(0.0, rawTa.isFinite ? rawTa : 0.0)
        guard me + ta > 0 else { return nil }
        let mePct = min(100, max(0, Int((me / (me + ta) * 100.0).rounded())))
        let taPct = 100 - mePct
        return (mePct, taPct, abs(mePct - taPct) <= 3)
    }

    static func note(mePct: Int, taPct: Int) -> String {
        let diff = mePct - taPct
        if abs(diff) <= 3 { return "大致均衡" }
        return diff > 0 ? "你这边多 \(diff)%" : "TA 那边多 \(-diff)%"
    }
}
