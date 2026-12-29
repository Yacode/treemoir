import SwiftUI

enum MarkdownBlock: Identifiable {
    case heading(level: Int, text: String)
    case paragraph(String)
    case unordered([String])
    case ordered([(String, String)])
    case quote([String])
    case code(String)
    case divider

    var id: String {
        switch self {
        case .heading(let l, let t): return "h\(l)-\(t.prefix(20))"
        case .paragraph(let t): return "p-\(t.prefix(20))"
        case .unordered(let items): return "ul-\(items.joined(separator: "|").prefix(20))"
        case .ordered(let items): return "ol-\(items.map { $0.1 }.joined(separator: "|").prefix(20))"
        case .quote(let lines): return "q-\(lines.joined(separator: "|").prefix(20))"
        case .code(let c): return "code-\(c.prefix(20))"
        case .divider: return "hr"
        }
    }
}

enum MarkdownParser {
    static func parse(_ raw: String) -> [MarkdownBlock] {
        let lines = raw.replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
            .components(separatedBy: "\n")
        var blocks: [MarkdownBlock] = []
        var paragraph: [String] = []
        var i = 0

        func flushParagraph() {
            guard !paragraph.isEmpty else { return }
            blocks.append(.paragraph(paragraph.joined(separator: "\n")))
            paragraph.removeAll()
        }

        func isFence(_ line: String) -> Bool {
            line.trimmingCharacters(in: .whitespaces).hasPrefix("```")
        }

        while i < lines.count {
            let line = lines[i]
            if isFence(line) {
                flushParagraph()
                i += 1
                var code: [String] = []
                while i < lines.count && !isFence(lines[i]) {
                    code.append(lines[i])
                    i += 1
                }
                if i < lines.count { i += 1 }
                blocks.append(.code(code.joined(separator: "\n")))
                continue
            }
            if line.trimmingCharacters(in: .whitespaces).isEmpty {
                flushParagraph()
                i += 1
                continue
            }
            if let heading = headingMatch(line) {
                flushParagraph()
                blocks.append(.heading(level: heading.0, text: heading.1))
                i += 1
                continue
            }
            if isDivider(line) {
                flushParagraph()
                blocks.append(.divider)
                i += 1
                continue
            }
            if isQuote(line) {
                flushParagraph()
                var quoted: [String] = []
                while i < lines.count && isQuote(lines[i]) {
                    quoted.append(stripQuote(lines[i]))
                    i += 1
                }
                blocks.append(.quote(quoted))
                continue
            }
            if unorderedMatch(line) != nil {
                flushParagraph()
                var items: [String] = []
                while i < lines.count, let more = unorderedMatch(lines[i]) {
                    items.append(more)
                    i += 1
                }
                blocks.append(.unordered(items))
                continue
            }
            if orderedMatch(line) != nil {
                flushParagraph()
                var items: [(String, String)] = []
                while i < lines.count, let more = orderedMatch(lines[i]) {
                    items.append(more)
                    i += 1
                }
                blocks.append(.ordered(items))
                continue
            }
            paragraph.append(line)
            i += 1
        }
        flushParagraph()
        return blocks
    }

    private static func headingMatch(_ line: String) -> (Int, String)? {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        guard trimmed.hasPrefix("#") else { return nil }
        var level = 0
        for ch in trimmed {
            if ch == "#" { level += 1 } else { break }
        }
        guard level >= 1 && level <= 6 else { return nil }
        let idx = trimmed.index(trimmed.startIndex, offsetBy: level)
        guard idx < trimmed.endIndex, trimmed[idx] == " " || trimmed[idx] == "\t" else { return nil }
        var text = String(trimmed[idx...]).trimmingCharacters(in: .whitespaces)
        while text.hasSuffix("#") { text.removeLast() }
        return (level, text.trimmingCharacters(in: .whitespaces))
    }

    private static func isDivider(_ line: String) -> Bool {
        let t = line.trimmingCharacters(in: .whitespaces)
        guard t.count >= 3 else { return false }
        let first = t.first!
        guard "-*_".contains(first) else { return false }
        var count = 0
        for ch in t {
            if ch == first { count += 1 }
            else if ch != " " && ch != "\t" { return false }
        }
        return count >= 3
    }

    private static func isQuote(_ line: String) -> Bool {
        line.trimmingCharacters(in: .whitespaces).hasPrefix(">")
    }

    private static func stripQuote(_ line: String) -> String {
        var t = line.trimmingCharacters(in: .whitespaces)
        if t.hasPrefix(">") { t.removeFirst() }
        if t.hasPrefix(" ") { t.removeFirst() }
        return t
    }

    private static func unorderedMatch(_ line: String) -> String? {
        let t = line.trimmingCharacters(in: .whitespaces)
        guard t.count >= 2, let first = t.first, "-*+".contains(first) else { return nil }
        let rest = t.dropFirst()
        guard let second = rest.first, second == " " || second == "\t" else { return nil }
        return String(rest.dropFirst()).trimmingCharacters(in: .whitespaces)
    }

    private static func orderedMatch(_ line: String) -> (String, String)? {
        let t = line.trimmingCharacters(in: .whitespaces)
        var digits = ""
        var idx = t.startIndex
        while idx < t.endIndex, t[idx].isNumber {
            digits.append(t[idx])
            idx = t.index(after: idx)
        }
        guard !digits.isEmpty, idx < t.endIndex else { return nil }
        let marker = t[idx]
        guard marker == "." || marker == ")" else { return nil }
        let after = t.index(after: idx)
        guard after < t.endIndex, t[after] == " " || t[after] == "\t" else { return nil }
        let body = String(t[t.index(after: after)...]).trimmingCharacters(in: .whitespaces)
        return (digits, body)
    }

    static func inline(_ raw: String, fontSize: CGFloat = 13.5) -> AttributedString {
        let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        let parsed = (try? AttributedString(markdown: raw, options: options)) ?? AttributedString(raw)
        var output = AttributedString()
        for run in parsed.runs {
            var piece = AttributedString(parsed[run.range])
            let intent = run.inlinePresentationIntent
            let isCode = intent?.contains(.code) ?? false
            let isStrong = intent?.contains(.stronglyEmphasized) ?? false
            let isEm = intent?.contains(.emphasized) ?? false
            if isCode {
                piece.font = .system(size: max(10.5, fontSize - 1.2), design: .monospaced)
                piece.foregroundColor = Palette.accentInk
                piece.backgroundColor = Palette.honeySoft
            } else if isStrong {
                piece.font = .system(size: fontSize, weight: .semibold)
                piece.foregroundColor = Palette.ink
            } else if isEm {
                piece.font = .system(size: fontSize).italic()
                piece.foregroundColor = Palette.ink
            } else {
                piece.font = .system(size: fontSize)
                piece.foregroundColor = Palette.ink
            }
            if run.link != nil {
                piece.foregroundColor = Palette.accentInk
                piece.underlineStyle = .single
            }
            output.append(piece)
        }
        return output
    }
}

struct MarkdownDocumentView: View {
    let text: String

    private var blocks: [MarkdownBlock] { MarkdownParser.parse(text) }

    var body: some View {
        VStack(alignment: .leading, spacing: 11) {
            if blocks.isEmpty {
                Text("这份文件没有可显示的正文。")
                    .font(TypeScale.small)
                    .foregroundStyle(Palette.ink3)
            } else {
                ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                    blockView(block)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .textSelection(.enabled)
    }

    @ViewBuilder
    private func blockView(_ block: MarkdownBlock) -> some View {
        switch block {
        case .heading(let level, let text):
            Text(MarkdownParser.inline(text, fontSize: level <= 2 ? 19 : (level == 3 ? 16.5 : 15)))
                .font(.system(size: level <= 2 ? 19 : (level == 3 ? 16.5 : 15), weight: .semibold))
                .foregroundStyle(Palette.ink)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, level <= 2 ? 6 : 2)
        case .paragraph(let text):
            Text(MarkdownParser.inline(text, fontSize: 13.5))
                .fixedSize(horizontal: false, vertical: true)
                .lineSpacing(3)
        case .unordered(let items):
            VStack(alignment: .leading, spacing: 5) {
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text("•").font(.system(size: 13.5, weight: .semibold)).foregroundStyle(Palette.accentInk)
                        Text(MarkdownParser.inline(item, fontSize: 13.5))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .padding(.leading, 4)
        case .ordered(let items):
            VStack(alignment: .leading, spacing: 5) {
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text("\(item.0).").font(.system(size: 13, weight: .medium, design: .monospaced)).foregroundStyle(Palette.ink3)
                        Text(MarkdownParser.inline(item.1, fontSize: 13.5))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .padding(.leading, 4)
        case .quote(let lines):
            HStack(alignment: .top, spacing: 10) {
                RoundedRectangle(cornerRadius: 2).fill(Palette.accentBrand.opacity(0.55)).frame(width: 3)
                Text(MarkdownParser.inline(lines.joined(separator: "\n"), fontSize: 13.5))
                    .fixedSize(horizontal: false, vertical: true)
                    .foregroundStyle(Palette.ink2)
            }
            .padding(.vertical, 2)
        case .code(let code):
            ScrollView(.horizontal, showsIndicators: true) {
                Text(code.isEmpty ? " " : code)
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(Palette.ink)
                    .textSelection(.enabled)
                    .padding(11)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
        case .divider:
            Rectangle().fill(Palette.border).frame(height: 1).padding(.vertical, 2)
        }
    }
}
