import AppKit
import SwiftUI

// MARK: - Formatting helpers

enum Fmt {
    static func time(_ ts: Int?) -> String {
        guard let ts, ts > 0 else { return "" }
        return TreemoirDateFormat.timestamp(ts)
    }

    static func day(_ ts: Int?) -> String {
        guard let ts, ts > 0 else { return "" }
        return TreemoirDateFormat.day(ts)
    }

    static func number(_ n: Int) -> String {
        TreemoirNumberFormat.decimal(n)
    }

    static func size(_ n: Int?) -> String {
        guard let n, n > 0 else { return "" }
        if n < 1024 { return "\(n) B" }
        if n < 1024 * 1024 {
            let kb = Int((Double(n) / 1024.0).rounded())
            return "\(kb) KB"
        }
        let tenths = Int((Double(n) * 10.0 / 1_048_576.0).rounded())
        return "\(tenths / 10).\(tenths % 10) MB"
    }
}

// MARK: - Highlighted snippet

enum SnippetRenderer {
    private static func decodeEntities(_ text: String) -> String {
        guard text.contains("&") else { return text }
        var out = text
        out = out.replacingOccurrences(of: "&lt;", with: "<")
        out = out.replacingOccurrences(of: "&gt;", with: ">")
        out = out.replacingOccurrences(of: "&quot;", with: "\"")
        out = out.replacingOccurrences(of: "&#x27;", with: "'")
        out = out.replacingOccurrences(of: "&#39;", with: "'")
        out = out.replacingOccurrences(of: "&amp;", with: "&")
        return out
    }

    static func attributed(snippet: String, fontSize: CGFloat = 13.5, weight: Font.Weight = .regular) -> AttributedString {
        let source = snippet.isEmpty ? "" : snippet
        var result = AttributedString()
        var rest = source
        var inMark = false
        while true {
            let marker = inMark ? "</mark>" : "<mark>"
            if let range = rest.range(of: marker) {
                let chunk = decodeEntities(String(rest[..<range.lowerBound]))
                if !chunk.isEmpty { result.append(styled(chunk, mark: inMark, fontSize: fontSize, weight: weight)) }
                inMark.toggle()
                rest = String(rest[range.upperBound...])
            } else {
                let tail = decodeEntities(rest)
                if !tail.isEmpty { result.append(styled(tail, mark: inMark, fontSize: fontSize, weight: weight)) }
                break
            }
        }
        return result
    }

    private static func styled(_ text: String, mark: Bool, fontSize: CGFloat, weight: Font.Weight) -> AttributedString {
        var part = AttributedString(text)
        part.font = .system(size: fontSize, weight: mark ? .semibold : weight)
        part.foregroundColor = mark ? Palette.accentInk : Palette.ink
        if mark { part.backgroundColor = Palette.honeySoft }
        return part
    }

    static func plain(_ text: String, fontSize: CGFloat = 13.5, weight: Font.Weight = .regular) -> AttributedString {
        var part = AttributedString(text)
        part.font = .system(size: fontSize, weight: weight)
        part.foregroundColor = Palette.ink
        return part
    }
}

// MARK: - Search view

struct SearchView: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: SearchModel
    @ObservedObject private var dbg = DebugBus.shared
    @FocusState private var searchFocused: Bool

    @State private var showMoreModes = false
    @State private var showScopePopover = false
    @State private var showTimePopover = false
    @State private var showTypePopover = false
    @State private var showMoreFilters = false
    @State private var showRecentClearConfirm = false
    @State private var chats: [ChatSummary] = []
    @State private var chatsLoading = false
    @State private var chatsError: String?
    @State private var chatFilter = ""
    @State private var chatSearchTask: Task<Void, Never>?
    @State private var debugMoreFiltersShown = false

    var body: some View {
        ZStack(alignment: .trailing) {
            Group {
                switch model.viewMode {
                case .home:
                    homeView
                case .results:
                    resultsView
                case .gallery:
                    GalleryView(gallery: app.gallery, search: model)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)

            if model.contextItem != nil, model.viewMode == .results {
                contextPanel
                    .transition(Motion.reduce ? .identity : .opacity.combined(with: .offset(x: 5)))
                    .zIndex(10)
            }
        }
        .background(Palette.bg)
        .onChange(of: app.focusSearchTrigger) { _, _ in
            if model.viewMode == .gallery { model.viewMode = model.submittedQuery.isEmpty ? .home : .results }
            searchFocused = true
        }
        .onChange(of: app.escapeTrigger) { _, _ in
            if model.contextItem != nil {
                model.closeContext()
            } else {
                let wasGallery = model.viewMode == .gallery
                model.handleEscape()
                if model.viewMode == .gallery {
                    model.viewMode = model.submittedQuery.isEmpty ? .home : .results
                }
                if !wasGallery { searchFocused = false }
            }
        }
        .onAppear {
            if ProcessInfo.processInfo.environment["TREEMOIR_OPEN_MORE_FILTERS"] == "1", !debugMoreFiltersShown {
                debugMoreFiltersShown = true
                DispatchQueue.main.asyncAfter(deadline: .now() + 2.2) {
                    if model.viewMode == .results { showMoreFilters = true }
                }
            }
        }
        .alert("清空最近回看？", isPresented: $showRecentClearConfirm) {
            Button("清空", role: .destructive) { model.clearRecent() }
            Button("取消", role: .cancel) {}
        } message: {
            Text("只会清掉这台 Mac 上记住的搜索词，不会影响聊天记录。")
        }
    }

    private var modeBinding: Binding<SearchMode> {
        Binding(
            get: { model.mode },
            set: { newMode in setMode(newMode) }
        )
    }

    private func setMode(_ newMode: SearchMode) {
        guard model.mode != newMode else { return }
        model.mode = newMode
        if model.viewMode == .results, !model.submittedQuery.isEmpty {
            model.performSearch()
        }
    }

    private func openGallery() {
        model.closeContext()
        app.gallery.open(chatId: model.selectedChatId, chatName: model.selectedChatName)
        model.viewMode = .gallery
    }

    private func openGalleryForChat(_ chatId: String, _ chatName: String) {
        model.closeContext()
        app.gallery.open(chatId: chatId, chatName: chatName)
        model.viewMode = .gallery
    }

    private func openAttachmentFromResult(_ att: AttachmentInfo, siblings: [AttachmentInfo]) {
        app.attachments.open(att, imageSiblings: siblings)
    }

    // MARK: - Home

    private var homeView: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 26) {
                heroSection
                examplesSection
                recentSection
            }
            .frame(maxWidth: 840, alignment: .leading)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 40)
            .padding(.top, 62)
            .padding(.bottom, 44)
        }
        .scrollIndicators(.automatic)
    }

    private var greeting: String {
        let hour = Calendar.current.component(.hour, from: Date())
        if hour >= 5 && hour < 12 { return "早上好，想找哪段记忆？" }
        if hour >= 12 && hour < 18 { return "下午好，想找哪段记忆？" }
        if hour >= 18 && hour < 23 { return "晚上好，想找哪段记忆？" }
        return "夜深了，想翻翻哪段记录？"
    }

    private var heroSection: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 8) {
                    Text("TREEMOIR · 你的本地微信记忆库")
                        .font(TypeScale.kicker)
                        .tracking(0.6)
                        .foregroundStyle(Palette.accentInk)
                    Text(greeting)
                        .font(.system(size: 30, weight: .semibold))
                        .foregroundStyle(Palette.ink)
                    Text("直接用大白话搜，记不清原话也没关系。")
                        .font(.system(size: 14))
                        .foregroundStyle(Palette.ink2)
                }
                Spacer(minLength: 16)
                if let img = BrandAssets.nsImage("logo-primary-128") {
                    Image(nsImage: img)
                        .resizable()
                        .interpolation(.high)
                        .frame(width: 64, height: 64)
                        .opacity(0.92)
                        .accessibilityHidden(true)
                }
            }
            .padding(.bottom, 22)

            HStack(spacing: 10) {
                SearchField(
                    placeholder: "搜一句话、一个文件，或者一个人",
                    text: $model.query,
                    large: true,
                    focus: $searchFocused,
                    onSubmit: { model.performSearch() }
                )
                Button("搜索") { model.performSearch() }
                    .buttonStyle(PrimaryButtonStyle(size: .large))
                    .disabled(model.query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }

            HStack(spacing: 10) {
                ModeSegmented(mode: modeBinding)
                Button {
                    showMoreModes = true
                } label: {
                    HStack(spacing: 4) {
                        Text("更多搜索方式")
                        Image(systemName: "chevron.down").font(.system(size: 9, weight: .semibold))
                    }
                }
                .buttonStyle(GhostButtonStyle(size: .small))
                .popover(isPresented: $showMoreModes, arrowEdge: .bottom) { modePopover }
                Text(model.mode.hint)
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
                    .lineLimit(1)
                    .padding(.leading, 2)
                Spacer(minLength: 0)
            }
            .padding(.top, 12)

            HStack(spacing: 6) {
                Text("回车搜索 ·")
                KbdHint(text: "/")
                Text("聚焦搜索 ·")
                KbdHint(text: "⌘K")
                Text("快捷命令 · 搜索只在本机完成")
                Spacer(minLength: 8)
                Button {
                    openGallery()
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "photo.on.rectangle.angled").font(.system(size: 10.5))
                        Text("浏览全部附件")
                        Image(systemName: "arrow.right").font(.system(size: 9, weight: .semibold))
                    }
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.accentInk)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("浏览全部会话附件")
            }
            .font(TypeScale.xs)
            .foregroundStyle(Palette.ink3)
            .padding(.top, 12)

            bootstrapSummary
                .padding(.top, 18)
        }
    }

    @ViewBuilder
    private var bootstrapSummary: some View {
        switch app.connection {
        case .connecting:
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("正在连接本地记忆库…").font(TypeScale.small).foregroundStyle(Palette.ink3)
            }
        case .offline(let detail):
            VStack(alignment: .leading, spacing: 8) {
                InfoBanner(kind: .warning, title: "还没有连接到本地记忆库",
                           message: detail,
                           actionTitle: "重试", action: { Task { await app.refreshConnection() } })
                if let tech = app.backendTechnicalDetail, !tech.isEmpty {
                    DisclosureGroup {
                        Text(tech)
                            .font(TypeScale.monoSmall)
                            .foregroundStyle(Palette.ink2)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(8)
                            .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
                            .padding(.top, 4)
                    } label: {
                        Text("技术详情").font(TypeScale.xs).foregroundStyle(Palette.accentInk)
                    }
                }
            }
        case .connected:
            if let b = app.bootstrap {
                HStack(spacing: 16) {
                    if b.warming == true {
                        InfoBanner(kind: .warm, title: "正在打开你的记忆库…",
                                   message: "数据有点多，正在加急整理，马上就好。")
                    } else {
                        summaryStat(icon: "tray.full", text: "已收好 \(Fmt.number(b.messagesTotal ?? 0)) 条聊天记录")
                        summaryStat(icon: "bubble.left.and.bubble.right", text: "\(Fmt.number(b.chatCount ?? 0)) 个会话")
                    }
                    Spacer(minLength: 0)
                }
            }
        }
    }

    private func summaryStat(icon: String, text: String) -> some View {
        HStack(spacing: 5) {
            Image(systemName: icon)
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(Palette.accentInk)
            Text(text)
                .font(TypeScale.xs)
                .foregroundStyle(Palette.ink2)
        }
    }

    private var examplesSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("试试这些")
                .font(TypeScale.section)
                .foregroundStyle(Palette.ink)
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 236), spacing: 10, alignment: .top)], spacing: 10) {
                ForEach(SearchModel.examples, id: \.q) { ex in
                    ExampleCard(query: ex.q, hint: ex.hint) {
                        model.query = ex.q
                        model.performSearch()
                    }
                }
            }
        }
    }

    private var recentSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("最近回看")
                    .font(TypeScale.section)
                    .foregroundStyle(Palette.ink)
                Spacer()
                if model.recentEnabled && !model.recentSearches.isEmpty {
                    Button("清空") { showRecentClearConfirm = true }
                        .buttonStyle(.plain)
                        .font(TypeScale.small)
                        .foregroundStyle(Palette.accentInk)
                    Text("·").foregroundStyle(Palette.ink3)
                    Button("关闭") {
                        model.disableRecent()
                        app.toast("已关闭最近回看，可在状态与设置里重新打开", style: .info)
                    }
                    .buttonStyle(.plain)
                    .font(TypeScale.small)
                    .foregroundStyle(Palette.ink3)
                }
            }
            if !model.recentEnabled {
                Card(padding: 14) {
                    HStack(spacing: 10) {
                        Image(systemName: "clock.badge.xmark")
                            .foregroundStyle(Palette.ink3)
                        Text("「最近回看」已关闭。只保存在这台 Mac 上，不会上传。")
                            .font(TypeScale.small)
                            .foregroundStyle(Palette.ink2)
                        Spacer()
                        Button("重新打开") {
                            model.enableRecent()
                            app.toast("已打开最近回看", style: .ok)
                        }
                        .buttonStyle(GhostButtonStyle(size: .small))
                    }
                }
            } else if model.recentSearches.isEmpty {
                Card(padding: 14) {
                    HStack(spacing: 9) {
                        Image(systemName: "clock")
                            .font(.system(size: 13))
                            .foregroundStyle(Palette.ink3)
                        Text("还没有回看过消息。搜到一条后点开它，就会出现在这里。")
                            .font(TypeScale.small)
                            .foregroundStyle(Palette.ink3)
                    }
                }
            } else {
                Card(padding: 6) {
                    VStack(spacing: 0) {
                        ForEach(Array(model.recentSearches.enumerated()), id: \.element.id) { index, item in
                            Button {
                                model.query = item.q
                                model.mode = SearchMode(rawValue: item.mode) ?? .auto
                                model.performSearch()
                            } label: {
                                HStack(spacing: 10) {
                                    Image(systemName: "clock")
                                        .font(.system(size: 12))
                                        .foregroundStyle(Palette.ink3)
                                    Text(item.q)
                                        .font(TypeScale.bodyMedium)
                                        .foregroundStyle(Palette.ink)
                                        .lineLimit(1)
                                    if let m = SearchMode(rawValue: item.mode), m != .auto {
                                        TagBadge(text: m.label, style: .neutral)
                                    }
                                    Spacer()
                                    Text(Fmt.day(item.ts))
                                        .font(TypeScale.xs)
                                        .foregroundStyle(Palette.ink3)
                                    Image(systemName: "chevron.right")
                                        .font(.system(size: 9, weight: .semibold))
                                        .foregroundStyle(Palette.ink3)
                                }
                                .padding(.horizontal, 10)
                                .frame(height: 38)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            if index < model.recentSearches.count - 1 {
                                Rectangle().fill(Palette.border).frame(height: 1).padding(.horizontal, 10)
                            }
                        }
                    }
                }
            }
        }
    }

    // MARK: - Results

    private var resultsView: some View {
        VStack(spacing: 0) {
            resultSearchBar
            filterBar
            ZStack(alignment: .top) {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 12) {
                        resultContent
                    }
                    .frame(maxWidth: Metrics.contentMaxWidth, alignment: .leading)
                    .frame(maxWidth: .infinity)
                    .padding(.horizontal, 28)
                    .padding(.top, 18)
                    .padding(.bottom, 48)
                    .opacity(model.loading && !model.items.isEmpty ? 0.62 : 1)
                }
                .scrollIndicators(.automatic)
                if model.loading || model.refiningSemantic {
                    ProgressView()
                        .progressViewStyle(.linear)
                        .controlSize(.mini)
                        .tint(Palette.accent)
                        .frame(maxWidth: .infinity, maxHeight: 2)
                        .transition(.opacity)
                }
            }
        }
        .background(Palette.bg)
    }

    private var resultSearchBar: some View {
        HStack(spacing: 10) {
            SearchField(
                placeholder: "搜一句话、一个文件，或者一个人",
                text: $model.query,
                large: false,
                focus: $searchFocused,
                onSubmit: { model.performSearch() },
                onClear: {
                    if model.viewMode == .results {
                        model.resetToHome(clearQuery: true)
                    }
                }
            )
            .frame(maxWidth: 540)
            ModeSegmented(mode: modeBinding, compact: true)
            Button {
                showMoreModes = true
            } label: {
                HStack(spacing: 4) {
                    Text("更多搜索方式")
                    Image(systemName: "chevron.down").font(.system(size: 9, weight: .semibold))
                }
            }
            .buttonStyle(GhostButtonStyle(size: .small))
            .popover(isPresented: $showMoreModes, arrowEdge: .bottom) { modePopover }
            Button("搜索") { model.performSearch() }
                .buttonStyle(PrimaryButtonStyle(size: .small))
                .disabled(model.query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 28)
        .padding(.vertical, 12)
        .background(Palette.bg)
        .overlay(alignment: .bottom) { Rectangle().fill(Palette.border).frame(height: 1) }
    }

    private var advancedFilterCount: Int {
        var n = 0
        if !model.senderFilter.isEmpty { n += 1 }
        if !model.extFilter.isEmpty { n += 1 }
        if model.minSizeBytes != nil || model.maxSizeBytes != nil { n += 1 }
        if model.hasAttachmentsFilter { n += 1 }
        if model.groupOnlyFilter { n += 1 }
        if model.customFrom != nil || model.customTo != nil { n += 1 }
        return n
    }

    private var filterBar: some View {
        VStack(spacing: 0) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    Button {
                        showScopePopover = true
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "bubble.left.and.bubble.right")
                                .font(.system(size: 10.5, weight: .medium))
                            Text(scopeTitle)
                                .lineLimit(1)
                            Image(systemName: "chevron.down").font(.system(size: 8.5, weight: .semibold))
                        }
                        .font(.system(size: 12.5, weight: model.selectedChatId != nil ? .semibold : .medium))
                        .foregroundStyle(model.selectedChatId != nil ? Palette.accentInk : Palette.ink2)
                        .padding(.horizontal, 10)
                        .frame(height: 30)
                        .background(Capsule().fill(model.selectedChatId != nil ? Palette.accentSoft : Palette.surface))
                        .overlay(Capsule().stroke(model.selectedChatId != nil ? Palette.accentLine : Palette.border, lineWidth: 1))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("选择会话范围，当前\(scopeTitle)")
                    .popover(isPresented: $showScopePopover, arrowEdge: .bottom) { scopePopover }

                    Button {
                        showTimePopover = true
                    } label: {
                        filterLabel(timeFilterTitle, active: model.timeRange != .all || model.customFrom != nil || model.customTo != nil)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("选择时间范围，当前\(timeFilterTitle)")
                    .popover(isPresented: $showTimePopover, arrowEdge: .bottom) { timePopover }

                    Button {
                        showTypePopover = true
                    } label: {
                        filterLabel(typeFilterTitle, active: !model.selectedType.isEmpty)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("选择消息类型，当前\(typeFilterTitle)")
                    .popover(isPresented: $showTypePopover, arrowEdge: .bottom) { typePopover }

                    Button {
                        showMoreFilters = true
                    } label: {
                        filterLabel(advancedFilterCount > 0 ? "更多筛选（\(advancedFilterCount)）" : "更多筛选", active: advancedFilterCount > 0)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("更多筛选，已启用 \(advancedFilterCount) 项")
                    .popover(isPresented: $showMoreFilters, arrowEdge: .bottom) {
                        MoreFiltersPopover(model: model, isPresented: $showMoreFilters)
                    }

                    Spacer(minLength: 0)

                    Button {
                        openGallery()
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "photo.on.rectangle.angled").font(.system(size: 11, weight: .medium))
                            Text(model.selectedChatId != nil ? "看这个会话的附件" : "看全部会话的附件")
                        }
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(Palette.ink2)
                        .padding(.horizontal, 10)
                        .frame(height: 30)
                        .background(Capsule().fill(Palette.surface))
                        .overlay(Capsule().stroke(Palette.border, lineWidth: 1))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(model.selectedChatId != nil ? "打开这个会话的附件图库" : "打开全部会话的附件图库")
                }
                .padding(.horizontal, 28)
                .padding(.vertical, 9)
            }
            if !model.activeFilterChips.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 7) {
                        Text("当前筛选：")
                            .font(TypeScale.xs)
                            .foregroundStyle(Palette.ink3)
                        ForEach(model.activeFilterChips) { chip in
                            Button {
                                model.removeFilter(chip.key)
                            } label: {
                                HStack(spacing: 5) {
                                    Text(chip.label).lineLimit(1)
                                    Image(systemName: "xmark")
                                        .font(.system(size: 8.5, weight: .bold))
                                }
                                .font(TypeScale.xs)
                                .foregroundStyle(Palette.accentInk)
                                .padding(.horizontal, 8)
                                .frame(height: 25)
                                .background(Capsule().fill(Palette.accentSoft))
                                .overlay(Capsule().stroke(Palette.accentLine, lineWidth: 1))
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("移除筛选：\(chip.label)")
                            .help("移除这个筛选条件")
                        }
                        Button("清除全部") { model.clearFilters() }
                            .buttonStyle(.plain)
                            .font(TypeScale.xs)
                            .foregroundStyle(Palette.ink3)
                            .accessibilityLabel("清除全部筛选")
                    }
                    .padding(.horizontal, 28)
                    .padding(.bottom, 8)
                }
            }
        }
        .background(Palette.bg)
        .overlay(alignment: .bottom) { Rectangle().fill(Palette.border).frame(height: 1) }
    }

    private func filterLabel(_ text: String, active: Bool) -> some View {
        HStack(spacing: 5) {
            Text(text).lineLimit(1)
            Image(systemName: "chevron.down").font(.system(size: 8.5, weight: .semibold))
        }
        .font(.system(size: 12.5, weight: active ? .semibold : .medium))
        .foregroundStyle(active ? Palette.accentInk : Palette.ink2)
        .padding(.horizontal, 10)
        .frame(height: 30)
        .background(Capsule().fill(active ? Palette.accentSoft : Palette.surface))
        .overlay(Capsule().stroke(active ? Palette.accentLine : Palette.border, lineWidth: 1))
    }

    private var scopeTitle: String {
        if let name = model.selectedChatName, !name.isEmpty {
            return "范围：\(name)"
        }
        return "范围：全部会话"
    }

    private var typeFilterTitle: String {
        if model.selectedType.isEmpty { return "全部类型" }
        let types = app.bootstrap?.types ?? []
        if let found = types.first(where: { $0.key == model.selectedType }) {
            return "类型：\(found.displayLabel)"
        }
        return "类型：\(model.selectedType)"
    }

    private var timeFilterTitle: String {
        if let from = model.customFrom, let to = model.customTo {
            let a = TreemoirDateFormat.isoDay(from)
            let b = TreemoirDateFormat.isoDay(to)
            return a == b ? "时间：\(a)" : "时间：\(a) 至 \(b)"
        }
        return model.timeRange == .all ? "时间：不限" : "时间：\(model.timeRange.shortLabel)"
    }

    // MARK: - Popovers

    private var modePopover: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("三种找法")
                .font(TypeScale.section)
                .foregroundStyle(Palette.ink)
            ForEach(SearchMode.allCases) { item in
                Button {
                    setMode(item)
                    showMoreModes = false
                } label: {
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 6) {
                            Text(item.label).font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                            Text(item.tag).font(TypeScale.xs).foregroundStyle(Palette.accentInk)
                            if model.mode == item {
                                Image(systemName: "checkmark")
                                    .font(.system(size: 10, weight: .bold))
                                    .foregroundStyle(Palette.accent)
                            }
                        }
                        Text(item.hint)
                            .font(TypeScale.xs)
                            .foregroundStyle(Palette.ink2)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(10)
                    .frame(width: 300, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                            .fill(model.mode == item ? Palette.accentSoft : Palette.surface)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                            .stroke(model.mode == item ? Palette.accentLine : Palette.border, lineWidth: 1)
                    )
                }
                .buttonStyle(.plain)
            }
            Text("搜索只在本机完成。")
                .font(TypeScale.xs)
                .foregroundStyle(Palette.ink3)
        }
        .padding(14)
    }

    private var scopePopover: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("在哪里面找？").font(TypeScale.section).foregroundStyle(Palette.ink)
                Spacer()
                if chatsLoading { ProgressView().controlSize(.small) }
            }
            HStack(spacing: 7) {
                Image(systemName: "magnifyingglass").font(.system(size: 12)).foregroundStyle(Palette.ink3)
                TextField("搜会话名或群名", text: $chatFilter)
                    .textFieldStyle(.plain)
                    .font(TypeScale.small)
            }
            .padding(.horizontal, 9)
            .frame(height: 32)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))

            if let chatsError {
                Text(chatsError).font(TypeScale.xs).foregroundStyle(Palette.danger)
            }
            ScrollView {
                LazyVStack(spacing: 2) {
                    scopeRow(name: "全部会话", detail: nil, selected: model.selectedChatId == nil) {
                        model.selectChat(nil)
                        showScopePopover = false
                    }
                    ForEach(filteredChats) { chat in
                        scopeRow(name: chat.displayName, detail: chat.msgCount, selected: model.selectedChatId == chat.chatId) {
                            model.selectChat(chat)
                            showScopePopover = false
                        }
                    }
                    if filteredChats.isEmpty && !chatsLoading {
                        Text("没有匹配的会话").font(TypeScale.xs).foregroundStyle(Palette.ink3).padding(.vertical, 10)
                    }
                }
            }
            .frame(height: 280)
            Text("点一下只看它 · 共 \(Fmt.number(chats.count)) 个最近会话")
                .font(TypeScale.xs)
                .foregroundStyle(Palette.ink3)
        }
        .padding(14)
        .frame(width: 320)
        .onAppear {
            chatFilter = ""
            loadChats(query: "")
        }
        .onChange(of: chatFilter) { _, newValue in
            scheduleChatSearch(newValue)
        }
    }

    private func loadChats(query: String) {
        chatSearchTask?.cancel()
        chatsLoading = true
        chatsError = nil
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        chatSearchTask = Task {
            do {
                let res = try await app.api.chats(query: q, limit: 80)
                guard !Task.isCancelled else { return }
                chats = res.items ?? []
                chatsLoading = false
            } catch is CancellationError {
                return
            } catch {
                guard !Task.isCancelled else { return }
                chatsError = "会话列表加载失败，可直接搜索"
                chatsLoading = false
            }
        }
    }

    private func scheduleChatSearch(_ raw: String) {
        let q = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        chatSearchTask?.cancel()
        let token = q
        chatSearchTask = Task {
            if !q.isEmpty {
                try? await Task.sleep(nanoseconds: 220_000_000)
                guard !Task.isCancelled else { return }
            }
            do {
                let res = try await app.api.chats(query: token, limit: 80)
                guard !Task.isCancelled, chatFilter.trimmingCharacters(in: .whitespacesAndNewlines) == token else { return }
                chats = res.items ?? []
                chatsError = nil
                chatsLoading = false
            } catch is CancellationError {
                return
            } catch {
                guard !Task.isCancelled else { return }
                chatsError = "会话列表加载失败，可直接搜索"
                chatsLoading = false
            }
        }
    }

    private var filteredChats: [ChatSummary] {
        let needle = chatFilter.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if needle.isEmpty { return chats }
        return chats.filter { $0.displayName.lowercased().contains(needle) }
    }

    private func scopeRow(name: String, detail: Int?, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                    .font(.system(size: 12))
                    .foregroundStyle(selected ? Palette.accent : Palette.ink3)
                Text(name)
                    .font(.system(size: 12.5, weight: selected ? .semibold : .regular))
                    .foregroundStyle(Palette.ink)
                    .lineLimit(1)
                Spacer(minLength: 6)
                if let detail {
                    Text(Fmt.number(detail))
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                }
            }
            .padding(.horizontal, 8)
            .frame(height: 32)
            .background(
                RoundedRectangle(cornerRadius: Metrics.radiusSm)
                    .fill(selected ? Palette.accentSoft : Color.clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private var timePopover: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("时间范围").font(TypeScale.section).foregroundStyle(Palette.ink).padding(.bottom, 4)
            ForEach(TimeRangeFilter.allCases) { range in
                Button {
                    model.selectTimeRange(range)
                    showTimePopover = false
                } label: {
                    HStack {
                        Text(range.label).font(TypeScale.small)
                        Spacer()
                        if model.timeRange == range {
                            Image(systemName: "checkmark").font(.system(size: 10, weight: .bold)).foregroundStyle(Palette.accent)
                        }
                    }
                    .foregroundStyle(Palette.ink)
                    .padding(.horizontal, 8)
                    .frame(width: 190, height: 30)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(model.timeRange == range && model.customFrom == nil ? Palette.accentSoft : Color.clear))
                }
                .buttonStyle(.plain)
            }
            Rectangle().fill(Palette.border).frame(height: 1).padding(.vertical, 4)
            Button {
                showTimePopover = false
                showMoreFilters = true
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "calendar").font(.system(size: 11, weight: .medium))
                    Text("自定义日期范围…").font(TypeScale.small)
                    Spacer()
                    Image(systemName: "chevron.right").font(.system(size: 9, weight: .semibold)).foregroundStyle(Palette.ink3)
                }
                .foregroundStyle(Palette.ink)
                .padding(.horizontal, 8)
                .frame(width: 190, height: 30)
            }
            .buttonStyle(.plain)
        }
        .padding(12)
    }

    private var typePopover: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("消息类型").font(TypeScale.section).foregroundStyle(Palette.ink).padding(.bottom, 4)
            Button {
                model.selectType("", label: "")
                showTypePopover = false
            } label: {
                HStack {
                    Text("全部类型").font(TypeScale.small)
                    Spacer()
                    if model.selectedType.isEmpty {
                        Image(systemName: "checkmark").font(.system(size: 10, weight: .bold)).foregroundStyle(Palette.accent)
                    }
                }
                .foregroundStyle(Palette.ink)
                .padding(.horizontal, 8)
                .frame(width: 210, height: 30)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(model.selectedType.isEmpty ? Palette.accentSoft : Color.clear))
            }
            .buttonStyle(.plain)
            ForEach(app.bootstrap?.types ?? []) { t in
                Button {
                    model.selectType(t.key, label: t.displayLabel)
                    showTypePopover = false
                } label: {
                    HStack {
                        Text(t.displayLabel).font(TypeScale.small)
                        if let c = t.count {
                            Text(Fmt.number(c)).font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        }
                        Spacer()
                        if model.selectedType == t.key {
                            Image(systemName: "checkmark").font(.system(size: 10, weight: .bold)).foregroundStyle(Palette.accent)
                        }
                    }
                    .foregroundStyle(Palette.ink)
                    .padding(.horizontal, 8)
                    .frame(width: 210, height: 30)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(model.selectedType == t.key ? Palette.accentSoft : Color.clear))
                }
                .buttonStyle(.plain)
            }
        }
        .padding(12)
        .frame(maxHeight: 340)
    }

    // MARK: - Result content

    @ViewBuilder
    private var resultContent: some View {
        if model.loading && model.items.isEmpty {
            DelayedLoadingView(label: model.submittedQuery.isEmpty ? "正在读取消息…" : "正在搜索“\(model.submittedQuery)”…")
        } else if let error = model.error, model.items.isEmpty {
            errorState(error)
        } else if model.items.isEmpty {
            emptyState
        } else {
            resultHeader
            if !model.submittedQuery.isEmpty { banners }
            ForEach(model.items) { item in
                let siblings = (item.attachments ?? []).filter {
                    ($0.kind == "image" || $0.kind == "thumb") && !$0.isLocked
                }
                ResultCard(item: item, query: model.submittedQuery, mode: model.mode,
                           semanticPending: model.semanticPending,
                           onOpenContext: {
                               Motion.run(.easeOut(duration: 0.2)) { model.openContext(item) }
                           },
                           onOpenAttachment: { att in
                               openAttachmentFromResult(att, siblings: siblings)
                           })
            }
            loadMoreSection
        }
    }

    private var resultHeader: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(resultHeadTitle)
                .font(TypeScale.title)
                .foregroundStyle(Palette.ink)
                .lineLimit(1)
                .truncationMode(.tail)
            HStack(spacing: 6) {
                Text(resultMetaText)
                    .font(TypeScale.small)
                    .foregroundStyle(Palette.ink2)
            }
            DisclosureGroup {
                Text("耗时 \(model.tookMs) 毫秒 · 已显示 \(model.items.count) / \(model.total) 条 · 模式 \(model.mode.label)")
                    .font(TypeScale.monoSmall)
                    .foregroundStyle(Palette.ink2)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(8)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
                    .padding(.top, 4)
            } label: {
                Text("技术详情").font(TypeScale.xs).foregroundStyle(Palette.accentInk)
            }
        }
        .padding(.top, 2)
        .padding(.bottom, 2)
    }

    private var resultHeadTitle: String {
        if model.submittedQuery.isEmpty {
            if let name = model.selectedChatName, !name.isEmpty { return "最近消息 · 仅“\(name)”" }
            return "最近消息"
        }
        return "“\(model.submittedQuery)”的搜索结果"
    }

    private var isSemanticFallback: Bool {
        !model.submittedQuery.isEmpty && model.mode != .fts && !model.semanticPending &&
            (model.keywordTotal ?? 0) == 0 && model.total > 0
    }

    private var resultMetaText: String {
        if model.submittedQuery.isEmpty {
            return "已显示最近 \(Fmt.number(model.items.count)) 条"
        }
        if isSemanticFallback {
            return "下面是意思相近的 \(Fmt.number(model.total)) 条"
        }
        if model.mode == .fts {
            return "找到 \(Fmt.number(model.total)) 条包含“\(model.submittedQuery)”的消息"
        }
        if model.totalCapped {
            return "结果很多，先显示最相关的 \(Fmt.number(model.items.count)) 条"
        }
        let prefix = model.hasActiveFilters ? "在当前筛选下找到 " : "找到 "
        return prefix + "\(Fmt.number(model.total)) 条相关记录"
    }

    @ViewBuilder
    private var banners: some View {
        if model.semanticPending {
            InfoBanner(kind: .warm, title: nil,
                       message: model.total > 0 ? "先给你看原文命中的，正在把意思最接近的排到前面…" : "正在按意思找…")
        }
        if isSemanticFallback {
            VStack(alignment: .leading, spacing: 8) {
                InfoBanner(kind: .info,
                           title: "没有找到原文包含“\(model.submittedQuery)”的记录",
                           message: "以下是意思相近的 \(Fmt.number(model.total)) 条，可能只是提到了相近的话题。")
                HStack(spacing: 8) {
                    Button("只看原文命中") { setMode(.fts) }
                        .buttonStyle(PrimaryButtonStyle(size: .small))
                    Button("换个说法再搜") {
                        model.query = ""
                        searchFocused = true
                    }
                    .buttonStyle(GhostButtonStyle(size: .small))
                }
                .padding(.leading, 2)
            }
        }
        if model.reordered {
            InfoBanner(kind: .info, title: "已把意思最接近的排到前面",
                       message: model.firstItems?.isEmpty == false ? "智能排序会参考意思有多接近；想按原文顺序看，可以保持原顺序。" : "",
                       actionTitle: "保持原顺序", action: { model.keepOriginalOrder() })
        }
        if model.semanticFailed || (model.degraded && model.mode != .fts) {
            InfoBanner(kind: .warning, title: nil,
                       message: "按意思搜索暂时用不了，现在只按原文找。")
        }
        if model.submittedQuery.count == 1 {
            InfoBanner(kind: .info, title: nil,
                       message: "只输入 1 个字时结果会比较杂；再加一个词一起搜，会更准。")
        } else if model.submittedQuery.count > 20 {
            InfoBanner(kind: .info, title: nil,
                       message: "句子比较长时结果会偏向意思相近；想找原话可以切到“原文”。")
        }
    }

    private var emptyState: some View {
        EmptyStateView(
            illustration: "illust-empty-noresult",
            title: "没有找到包含“\(model.submittedQuery)”的消息",
            message: "没有消息包含这几个字。如果记不清原话，可以换个说法，或者放宽筛选条件。",
            buttons: AnyView(
                VStack(spacing: 10) {
                    HStack(spacing: 8) {
                        Button("换个说法再搜") {
                            model.query = ""
                            searchFocused = true
                        }
                        .buttonStyle(PrimaryButtonStyle(size: .small))
                        Button(model.mode == .fts ? "用智能再找一次" : "只搜原文") {
                            setMode(model.mode == .fts ? .auto : .fts)
                        }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        if model.hasActiveFilters {
                            Button("清除全部筛选") { model.clearFilters() }
                                .buttonStyle(GhostButtonStyle(size: .small))
                        }
                    }
                    HStack(spacing: 6) {
                        Text("试试更短、更常见的词：").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        ForEach(Array(SearchModel.examples.prefix(3)), id: \.q) { ex in
                            Button(ex.q) {
                                model.query = ex.q
                                model.performSearch()
                            }
                            .buttonStyle(.plain)
                            .font(TypeScale.xs)
                            .foregroundStyle(Palette.accentInk)
                            .padding(.horizontal, 8)
                            .frame(height: 24)
                            .background(Capsule().fill(Palette.accentSoft))
                        }
                    }
                }
            )
        )
        .padding(.top, 20)
    }

    private func errorState(_ error: APIError) -> some View {
        VStack(spacing: 12) {
            if let img = BrandAssets.nsImage("illust-firstrun") {
                Image(nsImage: img)
                    .resizable()
                    .interpolation(.high)
                    .scaledToFit()
                    .frame(maxWidth: 170, maxHeight: 130)
            }
            Text(error.title)
                .font(TypeScale.section)
                .foregroundStyle(Palette.ink)
            Text(error.detail)
                .font(TypeScale.small)
                .foregroundStyle(Palette.ink2)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 480)
                .fixedSize(horizontal: false, vertical: true)
            if let tech = error.technicalDetail, !tech.isEmpty {
                DisclosureGroup {
                    Text(tech)
                        .font(TypeScale.monoSmall)
                        .foregroundStyle(Palette.ink2)
                        .textSelection(.enabled)
                        .frame(maxWidth: 480, alignment: .leading)
                        .padding(8)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
                        .padding(.top, 4)
                } label: {
                    Text("技术详情").font(TypeScale.xs).foregroundStyle(Palette.accentInk)
                }
                .frame(maxWidth: 480)
            }
            HStack(spacing: 8) {
                Button("重试") {
                    if model.submittedQuery.isEmpty, let cid = model.selectedChatId, let cname = model.selectedChatName {
                        model.browseChat(chatId: cid, chatName: cname)
                    } else {
                        model.performSearch()
                    }
                }
                .buttonStyle(PrimaryButtonStyle(size: .small))
                Button("回首页") { model.resetToHome(clearQuery: true) }
                    .buttonStyle(GhostButtonStyle(size: .small))
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 34)
    }

    private var loadMoreSection: some View {
        VStack(spacing: 8) {
            if model.submittedQuery.isEmpty {
                Text("已显示最近 \(Fmt.number(model.items.count)) 条")
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
                if model.page < model.pages {
                    Button(model.loadingMore ? "正在加载…" : "加载更早的消息") { model.loadMore() }
                        .buttonStyle(GhostButtonStyle(size: .regular))
                        .disabled(model.loadingMore)
                }
            } else if model.totalCapped {
                Text("已显示 \(Fmt.number(model.items.count)) 条最相关的结果。加个词，更容易找到想要的。")
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
                if model.items.count < model.total {
                    Button(model.loadingMore ? "正在加载…" : "加载更多") { model.loadMore() }
                        .buttonStyle(GhostButtonStyle(size: .regular))
                        .disabled(model.loadingMore)
                }
            } else if model.items.count < model.total {
                Text("已显示 \(Fmt.number(model.items.count)) / \(Fmt.number(model.total)) 条")
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
                Button(model.loadingMore ? "正在加载…" : "加载更多") { model.loadMore() }
                    .buttonStyle(GhostButtonStyle(size: .regular))
                    .disabled(model.loadingMore)
            } else {
                Text("已显示全部 \(Fmt.number(model.items.count)) 条")
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
            }
            if let loadErr = model.loadMoreError {
                Text(loadErr).font(TypeScale.xs).foregroundStyle(Palette.danger)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.top, 10)
        .padding(.bottom, 8)
    }

    // MARK: - Context panel

    private var contextPanel: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Image(systemName: "text.bubble")
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(Palette.accentInk)
                VStack(alignment: .leading, spacing: 1) {
                    Text("消息上下文")
                        .font(TypeScale.section)
                        .foregroundStyle(Palette.ink)
                    if let name = model.contextItem?.displayChatName, !name.isEmpty {
                        Text(name)
                            .font(TypeScale.xs)
                            .foregroundStyle(Palette.ink3)
                            .lineLimit(1)
                    }
                }
                Spacer()
                Button {
                    Motion.run(.easeOut(duration: 0.18)) { model.closeContext() }
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 12, weight: .semibold))
                }
                .buttonStyle(IconButtonStyle(size: 28))
                .help("关闭（Esc）")
                .accessibilityLabel("关闭上下文")
            }
            .padding(.horizontal, 16)
            .frame(height: 54)
            .overlay(alignment: .bottom) { Rectangle().fill(Palette.border).frame(height: 1) }

            if model.contextLoading {
                VStack(spacing: 10) {
                    ProgressView().controlSize(.small)
                    Text("正在读取上下文…")
                        .font(TypeScale.small)
                        .foregroundStyle(Palette.ink3)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if model.contextError != nil {
                VStack(spacing: 10) {
                    Image(systemName: "exclamationmark.triangle")
                        .font(.system(size: 20))
                        .foregroundStyle(Palette.warning)
                    Text("这段上下文没读出来")
                        .font(TypeScale.bodySemibold)
                        .foregroundStyle(Palette.ink)
                    Text("本机服务可能正忙，稍后再试一次。")
                        .font(TypeScale.small)
                        .foregroundStyle(Palette.ink2)
                    if let item = model.contextItem {
                        Button("重试") { model.openContext(item) }
                            .buttonStyle(PrimaryButtonStyle(size: .small))
                    }
                }
                .padding(20)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let ctx = model.context {
                let before = ctx.context?.before ?? []
                let after = ctx.context?.after ?? []
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 0) {
                            contextOlderControls(hasMore: ctx.context?.hasMoreBefore ?? false)
                            if !before.isEmpty {
                                Text("之前")
                                    .font(TypeScale.xs)
                                    .foregroundStyle(Palette.ink3)
                                    .padding(.leading, 20)
                                    .padding(.bottom, 4)
                            }
                            ForEach(before, id: \.id) { m in
                                contextRowView(m, isMain: false, isLast: false)
                                    .id("ctx-row-\(m.id)")
                            }
                            if let message = ctx.message {
                                contextRowView(message, isMain: true, isLast: after.isEmpty)
                                    .id("context-main-row")
                            }
                            if !after.isEmpty {
                                Text("之后")
                                    .font(TypeScale.xs)
                                    .foregroundStyle(Palette.ink3)
                                    .padding(.leading, 20)
                                    .padding(.top, 4)
                                    .padding(.bottom, 4)
                                ForEach(after, id: \.id) { m in
                                    contextRowView(m, isMain: false, isLast: m.id == after.last?.id)
                                        .id("ctx-row-\(m.id)")
                                }
                            }
                            contextNewerControls(hasMore: ctx.context?.hasMoreAfter ?? false)
                            if let atts = ctx.attachments, !atts.isEmpty {
                                Text("附件")
                                    .font(TypeScale.xs)
                                    .foregroundStyle(Palette.ink3)
                                    .padding(.leading, 2)
                                    .padding(.top, 14)
                                    .padding(.bottom, 6)
                                let siblings = atts.filter { ($0.kind == "image" || $0.kind == "thumb") && !$0.isLocked }
                                LazyVStack(spacing: 6) {
                                    ForEach(atts, id: \.id) { att in
                                        Button {
                                            app.attachments.open(att, imageSiblings: siblings)
                                        } label: {
                                            HStack(spacing: 8) {
                                                Image(systemName: attachmentIcon(att.kind))
                                                    .font(.system(size: 12, weight: .medium))
                                                    .foregroundStyle(Palette.accentInk)
                                                    .frame(width: 20)
                                                VStack(alignment: .leading, spacing: 1) {
                                                    Text(attachmentName(att))
                                                        .font(TypeScale.xs)
                                                        .foregroundStyle(Palette.ink)
                                                        .lineLimit(1)
                                                        .truncationMode(.middle)
                                                    Text([att.ext?.uppercased(), Fmt.size(att.size), att.isLocked ? "未解锁" : nil]
                                                            .compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · "))
                                                        .font(.system(size: 10.5))
                                                        .foregroundStyle(Palette.ink3)
                                                        .lineLimit(1)
                                                }
                                                Spacer(minLength: 4)
                                                Image(systemName: "chevron.right")
                                                    .font(.system(size: 9, weight: .semibold))
                                                    .foregroundStyle(Palette.ink3)
                                            }
                                            .padding(.horizontal, 10)
                                            .frame(height: 40)
                                            .background(RoundedRectangle(cornerRadius: Metrics.radiusSm, style: .continuous).fill(Palette.surface2))
                                            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm, style: .continuous).stroke(Palette.border, lineWidth: 1))
                                            .contentShape(Rectangle())
                                        }
                                        .buttonStyle(.plain)
                                        .accessibilityLabel("打开附件：\(attachmentName(att))")
                                    }
                                }
                            }
                        }
                        .padding(.horizontal, 14)
                        .padding(.vertical, 12)
                    }
                    .onChange(of: (ctx.context?.before ?? []).count) { oldCount, newCount in
                        guard newCount > oldCount else { return }
                        let beforeNow = ctx.context?.before ?? []
                        let idx = newCount - oldCount
                        guard idx >= 0, idx < beforeNow.count else { return }
                        let anchor = "ctx-row-\(beforeNow[idx].id)"
                        DispatchQueue.main.async {
                            withAnimation(nil) { proxy.scrollTo(anchor, anchor: .top) }
                        }
                    }
                    .onChange(of: dbg.contextAnchor) { _, anchor in
                        guard !anchor.isEmpty else { return }
                        DispatchQueue.main.async {
                            withAnimation(nil) { proxy.scrollTo(anchor, anchor: anchor.contains("newer") ? .bottom : .top) }
                        }
                    }
                }
                if let message = ctx.message {
                    contextFooter(message: message)
                }
            }
        }
        .frame(width: 430)
        .frame(maxHeight: .infinity)
        .background(Palette.surface)
        .overlay(alignment: .leading) { Rectangle().fill(Palette.border).frame(width: 1) }
        .shadow(color: Palette.shadowLg, radius: 24, x: -8, y: 0)
    }

    @ViewBuilder
    private func contextOlderControls(hasMore: Bool) -> some View {
        VStack(spacing: 5) {
            if hasMore {
                Button {
                    model.loadOlderContext()
                } label: {
                    HStack(spacing: 5) {
                        if model.contextLoadingOlder {
                            ProgressView().controlSize(.mini)
                            Text("正在加载…")
                        } else {
                            Image(systemName: "arrow.up").font(.system(size: 10, weight: .semibold))
                            Text("加载更早的消息")
                        }
                    }
                }
                .buttonStyle(GhostButtonStyle(size: .small))
                .disabled(model.contextLoadingOlder || model.contextLoadingNewer)
                .accessibilityLabel("加载更早的消息")
            } else {
                Text("已到最早消息")
                    .font(.system(size: 10.5))
                    .foregroundStyle(Palette.ink3)
                    .padding(.vertical, 2)
            }
            if let err = model.contextOlderError, !err.isEmpty {
                HStack(spacing: 6) {
                    Text("加载更早的消息没成功，请稍后重试")
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.danger)
                        .lineLimit(2)
                    Button("重试") { model.loadOlderContext() }
                        .buttonStyle(GhostButtonStyle(size: .small))
                }
                .help(err)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.bottom, 8)
        .id("context-older-controls")
    }

    @ViewBuilder
    private func contextNewerControls(hasMore: Bool) -> some View {
        VStack(spacing: 5) {
            if hasMore {
                Button {
                    model.loadNewerContext()
                } label: {
                    HStack(spacing: 5) {
                        if model.contextLoadingNewer {
                            ProgressView().controlSize(.mini)
                            Text("正在加载…")
                        } else {
                            Text("加载更晚的消息")
                            Image(systemName: "arrow.down").font(.system(size: 10, weight: .semibold))
                        }
                    }
                }
                .buttonStyle(GhostButtonStyle(size: .small))
                .disabled(model.contextLoadingOlder || model.contextLoadingNewer)
                .accessibilityLabel("加载更晚的消息")
            } else {
                Text("已到最新消息")
                    .font(.system(size: 10.5))
                    .foregroundStyle(Palette.ink3)
                    .padding(.vertical, 2)
            }
            if let err = model.contextNewerError, !err.isEmpty {
                HStack(spacing: 6) {
                    Text("加载更晚的消息没成功，请稍后重试")
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.danger)
                        .lineLimit(2)
                    Button("重试") { model.loadNewerContext() }
                        .buttonStyle(GhostButtonStyle(size: .small))
                }
                .help(err)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.top, 6)
        .padding(.bottom, 4)
        .id("context-newer-controls")
    }

    private func contextFooter(message: ContextMessage) -> some View {
        HStack(spacing: 8) {
            if let chatId = message.chatId ?? model.contextItem?.chatId, !chatId.isEmpty {
                Button("只看这个会话") { jumpToContextChat(message) }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    .accessibilityLabel("在聊天检索中只看这个会话")
            }
            if (model.contextItem?.chatKind ?? "other") != "group" {
                Button("查看人物") { jumpToContextPerson(message) }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    .accessibilityLabel("在人物页查看这个人")
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 14)
        .frame(height: 48)
        .background(Palette.surface)
        .overlay(alignment: .top) { Rectangle().fill(Palette.border).frame(height: 1) }
    }

    private func jumpToContextChat(_ message: ContextMessage) {
        let chatId = message.chatId ?? model.contextItem?.chatId ?? ""
        let name = message.chatName ?? model.contextItem?.displayChatName ?? chatId
        guard !chatId.isEmpty else { return }
        model.closeContext()
        if model.submittedQuery.isEmpty {
            model.browseChat(chatId: chatId, chatName: name)
        } else {
            model.selectChat(chatId: chatId, name: name)
        }
    }

    private func jumpToContextPerson(_ message: ContextMessage) {
        let name = (model.contextItem?.displayChatName ?? message.chatName ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        model.closeContext()
        selectedPersonJump(name)
    }

    private func selectedPersonJump(_ name: String) {
        app.jumpToPeople(name: name)
    }

    private func contextRowView(_ m: ContextMessage, isMain: Bool, isLast: Bool) -> some View {
        ContextRowView(message: m, isMain: isMain, isLast: isLast) {
            copyContextMessage(m)
        }
        .equatable()
    }

    private func copyContextMessage(_ m: ContextMessage) {
        let body = ContextRowView.cleanedContent(m)
        let sender = ContextRowView.isSystem(m) ? "系统消息" : m.displaySender
        let line = "[\(Fmt.time(m.time))] \(sender)：\(body)"
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(line, forType: .string)
        app.toast("已复制这条消息", style: .ok)
    }

    private func attachmentIcon(_ kind: String?) -> String {
        switch kind {
        case "image", "thumb": return "photo"
        case "video": return "video"
        case "voice": return "waveform"
        case "emoji": return "face.smiling"
        default: return "doc"
        }
    }

    private func attachmentName(_ att: AttachmentInfo) -> String {
        switch att.kind {
        case "image": return "图片"
        case "video": return "视频"
        case "thumb": return "缩略图"
        case "voice": return "语音"
        case "emoji": return "表情"
        default: return att.fileName ?? "附件"
        }
    }
}

// MARK: - Example card / result card

struct ExampleCard: View {
    let query: String
    let hint: String
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(query)
                        .font(TypeScale.bodySemibold)
                        .foregroundStyle(Palette.ink)
                        .lineLimit(1)
                    Text(hint)
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                        .lineLimit(1)
                }
                Spacer(minLength: 4)
                Image(systemName: "arrow.up.right")
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(hovering ? Palette.accentInk : Palette.ink3)
            }
            .padding(.horizontal, 13)
            .padding(.vertical, 11)
            .background(
                RoundedRectangle(cornerRadius: Metrics.radiusMd + 2, style: .continuous)
                    .fill(hovering ? Palette.surface2 : Palette.surface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: Metrics.radiusMd + 2, style: .continuous)
                    .stroke(hovering ? Palette.accentLine : Palette.border, lineWidth: 1)
            )
            .shadow(color: Palette.shadowSm, radius: 2, x: 0, y: 1)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { inside in
            if inside { Perf.count("hover.example") }
            hovering = inside
        }
        .accessibilityLabel("示例搜索：\(query)，\(hint)")
    }
}

struct ResultCard: View {
    let item: SearchItem
    let query: String
    let mode: SearchMode
    let semanticPending: Bool
    let onOpenContext: () -> Void
    let onOpenAttachment: (AttachmentInfo) -> Void
    private let bodyText: AttributedString
    @State private var hovering = false
    @FocusState private var cardFocused: Bool

    init(item: SearchItem, query: String, mode: SearchMode, semanticPending: Bool,
         onOpenContext: @escaping () -> Void, onOpenAttachment: @escaping (AttachmentInfo) -> Void) {
        self.item = item
        self.query = query
        self.mode = mode
        self.semanticPending = semanticPending
        self.onOpenContext = onOpenContext
        self.onOpenAttachment = onOpenAttachment
        if let snippet = item.snippet, !snippet.isEmpty {
            self.bodyText = SnippetRenderer.attributed(snippet: snippet, fontSize: 13.5)
        } else {
            self.bodyText = SnippetRenderer.plain(item.content ?? "", fontSize: 13.5)
        }
    }

    private var showSender: Bool {
        guard let sender = item.sender, !sender.isEmpty else { return false }
        return sender != item.displayChatName
    }

    private var showMatchTag: Bool {
        !query.isEmpty && mode != .fts && !semanticPending
    }

    private var showTypeTag: Bool {
        guard let label = item.typeLabel, !label.isEmpty else { return false }
        return label != "文本"
    }

    private var attachments: [AttachmentInfo] {
        item.attachments ?? []
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Button(action: onOpenContext) {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 8) {
                        Image(systemName: item.chatKind == "group" ? "person.3" : "bubble.left")
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(Palette.ink3)
                        Text(item.displayChatName)
                            .font(TypeScale.bodySemibold)
                            .foregroundStyle(Palette.ink)
                            .lineLimit(1)
                        if showSender {
                            Text(item.isSender == true ? "我" : (item.sender ?? ""))
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(item.isSender == true ? Palette.accentInk : Palette.ink2)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 1.5)
                                .background(Capsule().fill(item.isSender == true ? Palette.accentSoft.opacity(0.7) : Palette.surface2))
                                .lineLimit(1)
                        }
                        if showMatchTag {
                            TagBadge(text: item.isOriginalHit ? "原文命中" : "意思相近",
                                     style: item.isOriginalHit ? .accent : .honey)
                        }
                        if showTypeTag, let label = item.typeLabel {
                            TagBadge(text: label, style: .neutral)
                        }
                        Spacer(minLength: 8)
                        Text(Fmt.time(item.time))
                            .font(TypeScale.xs)
                            .foregroundStyle(Palette.ink3)
                            .lineLimit(1)
                    }
                    Text(bodyText)
                        .font(TypeScale.body)
                        .foregroundStyle(Palette.ink)
                        .multilineTextAlignment(.leading)
                        .lineLimit(5)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 15)
                .padding(.top, 13)
                .padding(.bottom, attachments.isEmpty ? 13 : 9)
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .focused($cardFocused)
            .accessibilityLabel("\(item.displayChatName)，\(Fmt.time(item.time))，\(item.content ?? "")")
            .accessibilityHint("打开消息上下文")

            if !attachments.isEmpty {
                attachmentRow(attachments)
                    .padding(.horizontal, 15)
                    .padding(.bottom, 11)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous)
                .fill(hovering ? Palette.surface2 : Palette.surface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous)
                .stroke(cardFocused ? Palette.accent : (hovering ? Palette.borderStrong : Palette.border),
                        lineWidth: cardFocused ? 2.2 : 1)
        )
        .shadow(color: Palette.shadowSm, radius: 3, x: 0, y: 1)
        .onAppear { Perf.count("result.rowAppear") }
        .onHover { inside in
            if inside { Perf.count("hover.resultCard") }
            hovering = inside
        }
    }

    private func attachmentIcon(_ att: AttachmentInfo) -> String {
        switch att.kind {
        case "image", "thumb": return "photo"
        case "video": return "video"
        case "voice": return "waveform"
        case "emoji": return "face.smiling"
        default: return "doc"
        }
    }

    private func chipTitle(_ att: AttachmentInfo) -> String {
        switch att.kind {
        case "image", "thumb": return "图片"
        case "video": return "视频"
        case "voice": return "语音"
        case "emoji": return "表情"
        default: return att.fileName?.isEmpty == false ? att.fileName! : "附件"
        }
    }

    @ViewBuilder
    private func attachmentRow(_ atts: [AttachmentInfo]) -> some View {
        HStack(spacing: 6) {
            ForEach(Array(atts.prefix(3)), id: \.id) { att in
                Button {
                    onOpenAttachment(att)
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: attachmentIcon(att))
                            .font(.system(size: 10))
                        Text(chipTitle(att))
                            .lineLimit(1)
                        if att.isLocked {
                            Image(systemName: "lock.fill").font(.system(size: 8.5))
                        }
                    }
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.accentInk)
                    .padding(.horizontal, 8)
                    .frame(height: 25)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm, style: .continuous).fill(Palette.accentSoft.opacity(0.72)))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm, style: .continuous).stroke(Palette.accentLine.opacity(0.7), lineWidth: 1))
                }
                .buttonStyle(.plain)
                .help("打开附件预览")
                .accessibilityLabel("打开附件：\(chipTitle(att))")
            }
            if atts.count > 3 {
                Text("+\(atts.count - 3)")
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
                    .padding(.leading, 2)
            }
            Spacer(minLength: 0)
        }
    }
}

// MARK: - More filters popover

struct MoreFiltersPopover: View {
    @ObservedObject var model: SearchModel
    @Binding var isPresented: Bool
    @State private var draft: MoreFiltersDraft

    init(model: SearchModel, isPresented: Binding<Bool>) {
        self.model = model
        self._isPresented = isPresented
        self._draft = State(initialValue: model.currentMoreFiltersDraft())
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("更多筛选")
                .font(TypeScale.section)
                .foregroundStyle(Palette.ink)
            LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], alignment: .leading, spacing: 10) {
                field(title: "发送者", placeholder: "搜群名、好友名或群昵称", text: $draft.sender)
                field(title: "文件类型", placeholder: "pdf, docx", text: $draft.ext)
                field(title: "最小大小（KB）", placeholder: "0", text: $draft.minKB)
                field(title: "最大大小（KB）", placeholder: "500", text: $draft.maxKB)
            }
            VStack(alignment: .leading, spacing: 7) {
                Toggle("限定日期范围", isOn: $draft.useDateRange)
                    .toggleStyle(.checkbox)
                    .tint(Palette.accent)
                    .font(TypeScale.smallMedium)
                    .foregroundStyle(Palette.ink)
                if draft.useDateRange {
                    HStack(spacing: 10) {
                        dateField(title: "从", date: $draft.fromDate)
                        dateField(title: "到", date: $draft.toDate)
                    }
                }
            }
            HStack(spacing: 16) {
                Toggle("只看带附件的消息", isOn: $draft.hasAttachments)
                    .toggleStyle(.checkbox)
                    .tint(Palette.accent)
                Toggle("只看群聊", isOn: $draft.groupOnly)
                    .toggleStyle(.checkbox)
                    .tint(Palette.accent)
            }
            .font(TypeScale.small)
            .foregroundStyle(Palette.ink)
            Text("按这台 Mac 的时区计算，精确到天。")
                .font(TypeScale.xs)
                .foregroundStyle(Palette.ink3)
            HStack(spacing: 8) {
                Button("重置") {
                    draft = MoreFiltersDraft()
                }
                .buttonStyle(GhostButtonStyle(size: .small))
                Spacer()
                Button("取消") { isPresented = false }
                    .buttonStyle(GhostButtonStyle(size: .small))
                Button("应用筛选") {
                    model.applyMoreFilters(draft)
                    isPresented = false
                }
                .buttonStyle(PrimaryButtonStyle(size: .small))
            }
            .padding(.top, 2)
        }
        .padding(14)
        .frame(width: 400)
    }

    private func field(title: String, placeholder: String, text: Binding<String>) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(TypeScale.xs).foregroundStyle(Palette.ink2)
            TextField(placeholder, text: text)
                .textFieldStyle(.plain)
                .font(TypeScale.small)
                .foregroundStyle(Palette.ink)
                .padding(.horizontal, 9)
                .frame(height: 30)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                .accessibilityLabel(title)
        }
    }

    private func dateField(title: String, date: Binding<Date>) -> some View {
        HStack(spacing: 6) {
            Text(title).font(TypeScale.xs).foregroundStyle(Palette.ink2)
            DatePicker("", selection: date, displayedComponents: .date)
                .labelsHidden()
                .datePickerStyle(.compact)
                .environment(\.locale, Locale(identifier: "zh_CN"))
                .accessibilityLabel("日期\(title)")
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

extension String {
    var nilIfEmpty: String? { isEmpty ? nil : self }
}


// MARK: - Context row (equatable, lazy list friendly)

struct ContextRowView: View, Equatable {
    let message: ContextMessage
    let isMain: Bool
    let isLast: Bool
    let onCopy: () -> Void

    static func == (lhs: ContextRowView, rhs: ContextRowView) -> Bool {
        lhs.message == rhs.message && lhs.isMain == rhs.isMain && lhs.isLast == rhs.isLast
    }

    static func isSystem(_ m: ContextMessage) -> Bool {
        if m.isSystem == true { return true }
        let raw = m.content ?? ""
        if raw.range(of: "<sysmsg", options: .caseInsensitive) != nil || raw.contains("<![CDATA[") { return true }
        return raw.hasPrefix("系统提示：")
    }

    static func cleanedContent(_ m: ContextMessage) -> String {
        let raw = m.content ?? ""
        if raw.range(of: "<sysmsg", options: .caseInsensitive) != nil || raw.contains("<![CDATA[") {
            return "系统消息"
        }
        var text = raw
        if text.hasPrefix("系统提示：") { text.removeFirst(5) }
        return text.isEmpty ? "（无文本内容）" : text
    }

    private var system: Bool { Self.isSystem(message) }
    private var content: String { Self.cleanedContent(message) }
    private var sender: String { system ? "系统消息" : message.displaySender }

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            ZStack(alignment: .top) {
                if !isLast {
                    Rectangle()
                        .fill(Palette.border)
                        .frame(width: 1.5)
                        .frame(maxHeight: .infinity)
                        .padding(.top, 15)
                }
                Circle()
                    .fill(isMain ? Palette.accent : (system ? Palette.ink3 : Palette.borderStrong))
                    .frame(width: isMain ? 9 : 7, height: isMain ? 9 : 7)
                    .padding(.top, isMain ? 12 : 13)
            }
            .frame(width: 10)

            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 6) {
                    Text(sender)
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(message.isSender == true && !system ? Palette.accentInk : Palette.ink)
                        .lineLimit(1)
                    if isMain {
                        TagBadge(text: "当前消息", style: .accent)
                    }
                    if system {
                        TagBadge(text: "系统", style: .neutral)
                    }
                    Spacer(minLength: 4)
                    Text(Fmt.time(message.time))
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                    Button(action: onCopy) {
                        Image(systemName: "doc.on.doc")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(Palette.ink3)
                            .frame(width: 22, height: 22)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help("复制这条消息")
                    .accessibilityLabel("复制这条消息")
                }
                Text(content)
                    .font(.system(size: 13))
                    .foregroundStyle(system ? Palette.ink2 : Palette.ink)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                    .fill(isMain ? Palette.accentSoft.opacity(0.72) : (system ? Palette.surface2.opacity(0.65) : Palette.surface2))
            )
            .overlay(
                RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                    .stroke(isMain ? Palette.accentLine : Palette.border, lineWidth: 1)
            )
            .padding(.bottom, 8)
        }
        .onAppear { Perf.count("context.rowAppear") }
    }
}


// MARK: - Delayed loading indicator (avoids flashing for sub-150ms searches)

struct DelayedLoadingView: View {
    let label: String
    @State private var visible = false

    var body: some View {
        Group {
            if visible {
                VStack(alignment: .leading, spacing: 10) {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text(label)
                            .font(TypeScale.small)
                            .foregroundStyle(Palette.ink3)
                    }
                    .padding(.top, 4)
                    SkeletonCard()
                    SkeletonCard()
                    SkeletonCard()
                }
                .transition(.opacity)
            } else {
                Color.clear.frame(height: 1)
            }
        }
        .animation(Motion.anim(.easeOut(duration: 0.12)), value: visible)
        .task(id: label) {
            visible = false
            try? await Task.sleep(nanoseconds: 150_000_000)
            if !Task.isCancelled { visible = true }
        }
    }
}
