import Foundation

/// Shared date/time presentation used by search, galleries, people and push views.
/// All output uses the user's local calendar/time zone and a single spaced zh-CN style:
/// `10 月 26 日 18:55` (with the year added when it is not the current year).
///
/// Formatters are expensive to create, so they are cached per (format, calendar,
/// time zone). A cached `DateFormatter` is configured once and only read afterwards
/// (Foundation's formatter formatting is thread-safe on macOS 10.9+).
enum TreemoirDateFormat {
    static let locale = Locale(identifier: "zh_CN")

    private struct FormatterKey: Hashable {
        let format: String
        let calendar: String
        let timeZone: String
    }

    private static let cacheLock = NSLock()
    private static var cache: [FormatterKey: DateFormatter] = [:]
    private static let cacheLimit = 48

    private static func formatter(format: String, calendar: Calendar) -> DateFormatter {
        let key = FormatterKey(format: format,
                               calendar: String(describing: calendar.identifier),
                               timeZone: calendar.timeZone.identifier)
        cacheLock.lock()
        if let cached = cache[key] {
            cacheLock.unlock()
            return cached
        }
        cacheLock.unlock()

        let f = DateFormatter()
        f.locale = locale
        f.calendar = calendar
        f.timeZone = calendar.timeZone
        f.dateFormat = format

        cacheLock.lock()
        if cache.count >= cacheLimit { cache.removeAll(keepingCapacity: true) }
        if let existing = cache[key] {
            cacheLock.unlock()
            return existing
        }
        cache[key] = f
        cacheLock.unlock()
        return f
    }

    static func string(from date: Date, format: String, calendar: Calendar = .current) -> String {
        formatter(format: format, calendar: calendar).string(from: date)
    }

    /// Cache-friendly day stamp (`yyyy-MM-dd`) for filters and custom range chips.
    static func isoDay(_ ts: Int, calendar: Calendar = .current) -> String {
        let date = Date(timeIntervalSince1970: TimeInterval(ts))
        return string(from: date, format: "yyyy-MM-dd", calendar: calendar)
    }

    static func timestamp(_ ts: Int?, now: Date = Date(), calendar: Calendar = .current) -> String {
        guard let ts, ts > 0 else { return "" }
        let date = Date(timeIntervalSince1970: TimeInterval(ts))
        let year = calendar.component(.year, from: date)
        let nowYear = calendar.component(.year, from: now)
        if year == nowYear {
            return string(from: date, format: "M 月 d 日 HH:mm", calendar: calendar)
        }
        return string(from: date, format: "yyyy 年 M 月 d 日 HH:mm", calendar: calendar)
    }

    static func day(_ ts: Int?, now: Date = Date(), calendar: Calendar = .current) -> String {
        guard let ts, ts > 0 else { return "" }
        let date = Date(timeIntervalSince1970: TimeInterval(ts))
        let year = calendar.component(.year, from: date)
        let nowYear = calendar.component(.year, from: now)
        if year == nowYear {
            return string(from: date, format: "M 月 d 日", calendar: calendar)
        }
        return string(from: date, format: "yyyy 年 M 月 d 日", calendar: calendar)
    }

    static func minute(_ date: Date, calendar: Calendar = .current) -> String {
        string(from: date, format: "HH:mm", calendar: calendar)
    }

    /// Parses `YYYY-MM-DD`, `YYYY-MM-DD HH:mm` and `YYYY-MM-DDTHH:mm[:ss]` in the given calendar.
    static func parse(_ raw: String, calendar: Calendar = .current) -> Date? {
        let pattern = "^(\\d{4})-(\\d{2})-(\\d{2})(?:[ T](\\d{2}):(\\d{2})(?::(\\d{2}))?)?"
        guard let m = raw.range(of: pattern, options: .regularExpression) else { return nil }
        let s = String(raw[m]).replacingOccurrences(of: "T", with: " ")
        let parts = s.split(separator: " ")
        let ymd = parts[0].split(separator: "-").compactMap { Int($0) }
        guard ymd.count == 3 else { return nil }
        let hm = parts.count > 1 ? parts[1].split(separator: ":").compactMap { Int($0) } : []
        var comps = DateComponents()
        comps.year = ymd[0]
        comps.month = ymd[1]
        comps.day = ymd[2]
        comps.hour = hm.count > 0 ? hm[0] : 0
        comps.minute = hm.count > 1 ? hm[1] : 0
        comps.second = hm.count > 2 ? hm[2] : 0
        var cal = calendar
        cal.locale = locale
        return cal.date(from: comps)
    }

    /// Push/settings "next run" style: today -> `今天 18:00`, same year -> `12 月 29 日 18:00`,
    /// other years include the year. Unparseable input is returned unchanged.
    static func friendlyTime(_ raw: String?, now: Date = Date(), calendar: Calendar = .current) -> String {
        guard let raw, !raw.isEmpty else { return "—" }
        guard let date = parse(raw, calendar: calendar) else { return raw }
        let time = minute(date, calendar: calendar)
        if calendar.isDate(date, inSameDayAs: now) {
            return "今天 \(time)"
        }
        let year = calendar.component(.year, from: date)
        let nowYear = calendar.component(.year, from: now)
        let md = string(from: date, format: "M 月 d 日", calendar: calendar)
        return year == nowYear ? "\(md) \(time)" : "\(year) 年 \(md) \(time)"
    }

    /// Human-friendly date (or date + time) for `updatedAt` strings.
    static func friendlyDateText(_ raw: String?) -> String {
        guard let raw, !raw.isEmpty else { return "—" }
        guard let date = parse(raw) else { return raw }
        let hasTime = raw.range(of: "\\d{2}:\\d{2}", options: .regularExpression) != nil
        return string(from: date, format: hasTime ? "M 月 d 日 HH:mm" : "M 月 d 日")
    }

    /// Start/end range. Seconds within the same minute are treated as one time
    /// (`12 月 28 日 18:00`, not `12 月 28 日 18:00 至 18:00`).
    static func range(_ a: Int?, _ b: Int?, now: Date = Date(), calendar: Calendar = .current) -> String {
        guard let a, let b else { return "—" }
        let da = Date(timeIntervalSince1970: TimeInterval(a))
        let db = Date(timeIntervalSince1970: TimeInterval(b))
        if calendar.isDate(da, inSameDayAs: db) {
            let ta = minute(da, calendar: calendar)
            let tb = minute(db, calendar: calendar)
            if ta == tb { return timestamp(a, now: now, calendar: calendar) }
            return "\(timestamp(a, now: now, calendar: calendar)) 至 \(tb)"
        }
        let sa = timestamp(a, now: now, calendar: calendar)
        let sb = timestamp(b, now: now, calendar: calendar)
        return sa == sb ? sa : "\(sa) 至 \(sb)"
    }
}

/// Locale-stable integer grouping (`1234567` -> `1,234,567`) without allocating a
/// `NumberFormatter` on every row render. Matches zh_CN decimal grouping.
enum TreemoirNumberFormat {
    static func decimal(_ n: Int) -> String {
        if n == 0 { return "0" }
        let negative = n < 0
        let digits = Array(String(n.magnitude))
        var out = String()
        out.reserveCapacity(digits.count + digits.count / 3 + (negative ? 1 : 0))
        if negative { out.append("-") }
        for (index, digit) in digits.enumerated() {
            if index > 0 && (digits.count - index) % 3 == 0 { out.append(",") }
            out.append(digit)
        }
        return out
    }
}
