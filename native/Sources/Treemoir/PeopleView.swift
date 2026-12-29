import Charts
import SwiftUI

// MARK: - People page

// MARK: - People page (3.2 redesign: find someone / understand one person)

struct PeopleView: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: PeopleModel
    @ObservedObject private var dbg = DebugBus.shared
    @FocusState private var searchFocused: Bool

    @State private var searchTask: Task<Void, Never>?
    @State private var showEditSheet = false
    @State private var showNoteSheet = false
    @State private var showRelationSheet = false
    @State private var editingRelation: PersonRelationship?
    @State private var showAddSheet = false
    @State private var showAISheet = false
    @State private var showAIEditSheet = false
    @State private var showAIGenerateSheet = false
    @State private var clearAIConfirm = false
    @State private var refreshConfirm = false
    @State private var deleteRelationTarget: PersonRelationship?
    @State private var showFilterPopover = false
    @State private var showTopMenu = false
    @State private var showWindowPopover = false
    @State private var showSortPopover = false
    @State private var showHeaderMore = false
    @State private var filterDraft = PeopleFilterDraft()
    @State private var showTech = false
    @State private var showTagPopover = false
    @State private var newTagText = ""

    private var isDebugBatch: Bool {
        let mode = ProcessInfo.processInfo.environment["TREEMOIR_BATCH_SHOTS"] ?? ""
        return mode == "m320" || mode == "m321" || mode == "m330"
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider().overlay(Palette.border)
            HStack(spacing: 0) {
                listPane
                    .frame(width: 344)
                Rectangle().fill(Palette.border).frame(width: 1)
                detailPane
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .background(Palette.bg)
        .onAppear {
            model.startIfNeeded()
            if let focus = app.peopleFocus, !focus.isEmpty {
                app.peopleFocus = nil
                Task { await model.handleFocusFromContext(focus) }
            }
            if ProcessInfo.processInfo.environment["TREEMOIR_OPEN_PEOPLE_EDIT"] == "1" {
                DispatchQueue.main.asyncAfter(deadline: .now() + 3.0) { if model.detail != nil { showEditSheet = true } }
            }
            if ProcessInfo.processInfo.environment["TREEMOIR_OPEN_PEOPLE_NOTE"] == "1" {
                DispatchQueue.main.asyncAfter(deadline: .now() + 3.0) { if model.detail != nil { showNoteSheet = true } }
            }
            applyDebugBus()
        }
        .onChange(of: dbg.revision) { _, _ in applyDebugBus() }
        .onChange(of: app.peopleSearchTrigger) { _, _ in searchFocused = true }
        .onChange(of: app.peopleFocus) { _, newValue in
            guard let name = newValue, !name.isEmpty else { return }
            app.peopleFocus = nil
            Task { await model.handleFocusFromContext(name) }
        }
        .onChange(of: model.query) { _, _ in
            searchTask?.cancel()
            searchTask = Task {
                try? await Task.sleep(nanoseconds: 220_000_000)
                guard !Task.isCancelled else { return }
                model.reloadList(reset: true)
            }
        }
        .onChange(of: model.toastMessage) { _, newValue in
            guard let text = newValue, !text.isEmpty else { return }
            app.toast(text, style: text.contains("没") || text.contains("失败") ? .error : .ok)
            model.toastMessage = nil
        }
        .sheet(isPresented: $showEditSheet) {
            if let person = model.detail {
                EditPersonSheet(model: model, person: person, isPresented: $showEditSheet)
                    .environmentObject(app)
            }
        }
        .sheet(isPresented: $showNoteSheet) {
            if let person = model.detail {
                QuickNoteSheet(model: model, person: person, isPresented: $showNoteSheet)
                    .environmentObject(app)
            }
        }
        .sheet(isPresented: $showAddSheet) {
            AddPersonSheet(model: model, isPresented: $showAddSheet)
                .environmentObject(app)
        }
        .sheet(isPresented: $showRelationSheet) {
            if let person = model.detail {
                RelationSheet(model: model, person: person, editing: editingRelation, isPresented: $showRelationSheet)
                    .environmentObject(app)
            }
        }
        .sheet(isPresented: $showAISheet) {
            PeopleBatchAISheet(model: model, isPresented: $showAISheet)
                .environmentObject(app)
        }
        .sheet(isPresented: $showAIEditSheet) {
            if let person = model.detail {
                EditAIImpressionSheet(model: model, person: person, isPresented: $showAIEditSheet)
                    .environmentObject(app)
            }
        }
        .sheet(isPresented: $showAIGenerateSheet) {
            if let person = model.detail {
                AIStorySendSheet(model: model, person: person, force: true)
            }
        }
        .alert("更新统计？", isPresented: $refreshConfirm) {
            Button("取消", role: .cancel) {}
            Button("开始更新") {
                Task {
                    let ok = await model.refreshStats()
                    if ok { app.toast("统计已更新", style: .ok) }
                }
            }
        } message: {
            Text("会从本机索引重新统计这位人物的单聊消息、共同群与活跃情况，只更新本机人物库，不会改动微信聊天。")
        }
        .alert("清空这份人物故事？", isPresented: $clearAIConfirm) {
            Button("取消", role: .cancel) {}
            Button("清空", role: .destructive) {
                Task {
                    if await model.clearAI() { app.toast("已清空这份人物故事", style: .info) }
                }
            }
        } message: {
            Text("会清掉 AI 生成的故事、你的修改和确认状态；已经添加的正式标签会保留。")
        }
        .alert("删除这条关系备注？", isPresented: Binding(
            get: { deleteRelationTarget != nil },
            set: { if !$0 { deleteRelationTarget = nil } }
        )) {
            Button("取消", role: .cancel) { deleteRelationTarget = nil }
            Button("删除备注", role: .destructive) {
                if let rel = deleteRelationTarget, let id = rel.id {
                    deleteRelationTarget = nil
                    Task {
                        if await model.deleteRelation(id: id) { app.toast("已删除备注", style: .ok) }
                    }
                }
            }
        } message: {
            Text("“\(model.detail?.title ?? "这位人物")”的这条关系备注会被删除，无法恢复。")
        }
    }

    // MARK: Header (title + count + overflow only)

    private var header: some View {
        HStack(alignment: .center, spacing: 12) {
            Text("人物")
                .font(.system(size: 25, weight: .semibold))
                .foregroundStyle(Palette.ink)
            Text("\(PushFormat.niceNumber(model.overview?.persons ?? model.total)) 位聊过的人")
                .font(TypeScale.small)
                .foregroundStyle(Palette.ink3)
            Spacer(minLength: 8)
            Button {
                showWindowPopover.toggle()
            } label: {
                HStack(spacing: 5) {
                    Image(systemName: "calendar").font(.system(size: 11, weight: .medium))
                    Text("观察周期：\(windowShortLabel(model.detailWindow))")
                        .font(.system(size: 12, weight: .medium))
                        .lineLimit(1)
                    Image(systemName: "chevron.down").font(.system(size: 8, weight: .semibold))
                }
                .foregroundStyle(Palette.accentInk)
                .padding(.horizontal, 10)
                .frame(height: 30)
                .background(Capsule().fill(Palette.accentSoft))
                .overlay(Capsule().stroke(Palette.accentLine, lineWidth: 1))
            }
            .buttonStyle(.plain)
            .help("全局观察周期：切换后所有人物、对话密度与亲密度排序一起更新")
            .accessibilityLabel("全局观察周期，当前\(windowShortLabel(model.detailWindow))")
            .popover(isPresented: $showWindowPopover, arrowEdge: .bottom) {
                globalWindowPopover
            }
            Button {
                showTopMenu.toggle()
            } label: {
                Image(systemName: "ellipsis")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(Palette.ink2)
                    .frame(width: 32, height: 30)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
            }
            .buttonStyle(.plain)
            .help("更多操作")
            .accessibilityLabel("人物页更多操作")
            .popover(isPresented: $showTopMenu, arrowEdge: .bottom) {
                VStack(alignment: .leading, spacing: 2) {
                    topMenuItem("批量生成人物故事", icon: "sparkles") {
                        showTopMenu = false
                        showAISheet = true
                    }
                    topMenuItem("更新统计", icon: "arrow.clockwise") {
                        showTopMenu = false
                        if model.detail == nil {
                            app.toast("先选一位人物，再更新统计", style: .info)
                        } else {
                            refreshConfirm = true
                        }
                    }
                    topMenuItem("添加人物", icon: "person.badge.plus") {
                        showTopMenu = false
                        showAddSheet = true
                    }
                }
                .padding(8)
                .frame(width: 200)
            }
        }
        .padding(.horizontal, 18)
        .padding(.top, 12)
        .padding(.bottom, 10)
    }

    private let globalWindowOptions: [(key: String, label: String)] = [
        ("1m", "近 1 个月"), ("3m", "近 3 个月"), ("6m", "近 6 个月"), ("12m", "近 12 个月"),
        ("2y", "近 2 年"), ("3y", "近 3 年"), ("5y", "近 5 年"), ("all", "全部"),
    ]

    private func windowShortLabel(_ key: String) -> String {
        globalWindowOptions.first(where: { $0.key == key })?.label ?? key
    }

    private var globalWindowPopover: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("观察周期")
                .font(TypeScale.section)
                .foregroundStyle(Palette.ink)
            Text("全局生效：切换后所有人物详情、对话密度与亲密度排序一起更新。")
                .font(TypeScale.xs)
                .foregroundStyle(Palette.ink3)
                .fixedSize(horizontal: false, vertical: true)
            LazyVGrid(columns: [GridItem(.flexible(), spacing: 6), GridItem(.flexible(), spacing: 6)], alignment: .leading, spacing: 6) {
                ForEach(globalWindowOptions, id: \.key) { opt in
                    let active = model.detailWindow == opt.key
                    Button {
                        model.changeWindow(opt.key)
                        showWindowPopover = false
                    } label: {
                        HStack(spacing: 4) {
                            Text(opt.label).lineLimit(1)
                            if active { Image(systemName: "checkmark").font(.system(size: 8.5, weight: .bold)) }
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(PeopleFilterChipStyle(active: active))
                    .accessibilityLabel("观察周期：\(opt.label)")
                    .accessibilityAddTraits(active ? .isSelected : [])
                }
            }
        }
        .padding(14)
        .frame(width: 260)
    }

    private func topMenuItem(_ title: String, icon: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: icon).font(.system(size: 12, weight: .medium)).frame(width: 18)
                Text(title).font(TypeScale.small)
                Spacer(minLength: 0)
            }
            .foregroundStyle(Palette.ink)
            .padding(.horizontal, 8)
            .frame(height: 32)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    // MARK: List pane

    private var listPane: some View {
        VStack(spacing: 0) {
            listControls
            Divider().overlay(Palette.border)
            listContent
        }
        .background(Palette.bg)
    }

    private var listControls: some View {
        VStack(spacing: 8) {
            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(Palette.ink3)
                TextField("搜姓名、备注、别名、群名…", text: $model.query)
                    .textFieldStyle(.plain)
                    .font(TypeScale.small)
                    .foregroundStyle(Palette.ink)
                    .focused($searchFocused)
                    .accessibilityLabel("搜索人物")
                if !model.query.isEmpty {
                    Button {
                        model.query = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.system(size: 12.5))
                            .foregroundStyle(Palette.ink3)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("清空人物搜索")
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 34)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).fill(Palette.surface))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).stroke(Palette.border, lineWidth: 1))

            HStack(spacing: 6) {
                Button("全部") {
                    model.clearFilters()
                }
                .buttonStyle(PeopleFilterChipStyle(active: !model.hasActiveFilters))
                Button {
                    syncDraftFromModel()
                    showFilterPopover = true
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "line.3.horizontal.decrease").font(.system(size: 10.5, weight: .medium))
                        Text(model.hasActiveFilters ? "筛选 · 已选" : "筛选")
                    }
                }
                .buttonStyle(PeopleFilterChipStyle(active: model.hasActiveFilters))
                .popover(isPresented: $showFilterPopover, arrowEdge: .bottom) { filterPopover }
                Spacer(minLength: 4)
                Button {
                    showSortPopover.toggle()
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "arrow.up.arrow.down").font(.system(size: 9.5, weight: .semibold))
                        Text(sortLabel).lineLimit(1)
                        Image(systemName: "chevron.down").font(.system(size: 8.5, weight: .semibold))
                    }
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink2)
                    .padding(.horizontal, 8)
                    .frame(height: 26)
                    .background(Capsule().fill(Palette.surface))
                    .overlay(Capsule().stroke(Palette.border, lineWidth: 1))
                }
                .buttonStyle(.plain)
                .fixedSize()
                .help("排序方式")
                .accessibilityLabel("人物排序，当前\(sortLabel)")
                .popover(isPresented: $showSortPopover, arrowEdge: .bottom) { sortPopover }
            }

            if model.loadingList && !model.items.isEmpty && (model.sort == "recent_me" || model.sort == "recent_other") {
                HStack(spacing: 5) {
                    ProgressView().controlSize(.mini)
                    Text("第一次整理最近发消息时间，稍等几秒…")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    Spacer(minLength: 0)
                }
            }
            if model.hasActiveFilters {
                filterChipsRow
            }
        }
        .padding(.horizontal, 12)
        .padding(.top, 10)
        .padding(.bottom, 8)
    }

    private var sortLabel: String {
        switch model.sort {
        case "recent": return "最近聊天"
        case "recent_me": return "最近我发"
        case "recent_other": return "最近 TA 发"
        case "density": return "对话密度"
        case "closeness": return "亲密度"
        case "total": return "累计消息量"
        case "name": return "姓名"
        default: return "默认顺序"
        }
    }

    private var sortOptions: [(key: String, label: String, caption: String)] {
        let win = windowShortLabel(model.detailWindow)
        return [
            ("recent", "最近聊天时间", "任一方向最后一条"),
            ("recent_me", "最近我发的消息", "我发给 TA 的最后时间"),
            ("recent_other", "最近 TA 发的消息", "TA 发给我的最后时间"),
            ("density", "对话密度（平均每月消息）", "\(win)内消息数 ÷ 月数，全部人物排序"),
            ("closeness", "亲密度（\(win)）", "当前观察周期关系指数，数据少排后"),
            ("total", "累计消息量", "全部时间单聊消息数"),
            ("name", "姓名", "按姓名排序"),
            ("rank", "默认顺序", "人物库默认顺序"),
        ]
    }

    private var sortPopover: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("排序方式")
                .font(TypeScale.section)
                .foregroundStyle(Palette.ink)
                .padding(.bottom, 2)
            ForEach(sortOptions, id: \.key) { option in
                Button {
                    model.sort = option.key
                    model.reloadList(reset: true)
                    showSortPopover = false
                } label: {
                    HStack(alignment: .top, spacing: 7) {
                        Image(systemName: model.sort == option.key ? "checkmark.circle.fill" : "circle")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(model.sort == option.key ? Palette.accent : Palette.ink3.opacity(0.55))
                            .padding(.top, 1)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(option.label).font(.system(size: 12.5, weight: model.sort == option.key ? .semibold : .regular))
                                .foregroundStyle(Palette.ink)
                            Text(option.caption).font(.system(size: 10.5)).foregroundStyle(Palette.ink3)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(.horizontal, 7)
                    .padding(.vertical, 6)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(model.sort == option.key ? Palette.accentSoft.opacity(0.6) : Color.clear))
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("排序：\(option.label)")
                .accessibilityAddTraits(model.sort == option.key ? .isSelected : [])
            }
        }
        .padding(10)
        .frame(width: 290)
    }

    private func syncDraftFromModel() {
        filterDraft = PeopleFilterDraft(relation: model.relationFilter, tag: model.tagFilter,
                                        groupOnly: model.groupOnly, hasNote: model.hasNote, hasAI: model.hasAI)
    }

    private var filterPopover: some View {
        VStack(alignment: .leading, spacing: 11) {
            Text("筛选人物")
                .font(TypeScale.section)
                .foregroundStyle(Palette.ink)
            Text("关系类型")
                .font(TypeScale.xs)
                .foregroundStyle(Palette.ink3)
            LazyVGrid(columns: [GridItem(.flexible(), spacing: 6), GridItem(.flexible(), spacing: 6)], alignment: .leading, spacing: 6) {
                ForEach(relationFilterOptions, id: \.0) { opt in
                    Button(opt.1) { filterDraft.relation = opt.0 }
                        .buttonStyle(PeopleFilterChipStyle(active: filterDraft.relation == opt.0))
                        .frame(maxWidth: .infinity)
                }
            }
            VStack(alignment: .leading, spacing: 4) {
                Text("标签").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                TextField("例如：老同学", text: $filterDraft.tag)
                    .textFieldStyle(.plain)
                    .font(TypeScale.small)
                    .foregroundStyle(Palette.ink)
                    .padding(.horizontal, 9)
                    .frame(height: 30)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
            }
            VStack(alignment: .leading, spacing: 7) {
                Toggle("只看有共同群聊的人", isOn: $filterDraft.groupOnly)
                Toggle("只看有备注的人", isOn: $filterDraft.hasNote)
                Toggle("只看有人物故事的人", isOn: $filterDraft.hasAI)
            }
            .toggleStyle(.checkbox)
            .tint(Palette.accent)
            .font(TypeScale.small)
            .foregroundStyle(Palette.ink)
            Text("输入即筛选；关系类型按家人/伴侣/朋友/同事/客户/服务/其他归类。")
                .font(TypeScale.xs)
                .foregroundStyle(Palette.ink3)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                Button("重置") {
                    filterDraft = PeopleFilterDraft()
                }
                .buttonStyle(GhostButtonStyle(size: .small))
                Spacer()
                Button("取消") { showFilterPopover = false }
                    .buttonStyle(GhostButtonStyle(size: .small))
                Button("应用筛选") {
                    model.relationFilter = filterDraft.relation
                    model.tagFilter = filterDraft.tag.trimmingCharacters(in: .whitespacesAndNewlines)
                    model.groupOnly = filterDraft.groupOnly
                    model.hasNote = filterDraft.hasNote
                    model.hasAI = filterDraft.hasAI
                    model.applyFilters()
                    showFilterPopover = false
                }
                .buttonStyle(PrimaryButtonStyle(size: .small))
            }
        }
        .padding(14)
        .frame(width: 310)
    }

    private let relationFilterOptions: [(String, String)] = [
        ("", "不限"), ("family", "家人"), ("partner", "伴侣"), ("friend", "朋友"),
        ("colleague", "同事"), ("client", "客户"), ("service", "服务"), ("other", "其他"),
    ]

    private func relationLabelForFilter(_ key: String) -> String {
        relationFilterOptions.first(where: { $0.0 == key })?.1 ?? key
    }

    private var filterChipsRow: some View {
        FlowLayout(spacing: 5) {
                if !model.relationFilter.isEmpty {
                    activeFilterChip("关系：\(relationLabelForFilter(model.relationFilter))") {
                        model.relationFilter = ""
                        model.applyFilters()
                    }
                }
                if !model.tagFilter.isEmpty {
                    activeFilterChip("标签：\(model.tagFilter)") {
                        model.tagFilter = ""
                        model.applyFilters()
                    }
                }
                if model.groupOnly {
                    activeFilterChip("有共同群聊") {
                        model.groupOnly = false
                        model.applyFilters()
                    }
                }
                if model.hasNote {
                    activeFilterChip("有备注") {
                        model.hasNote = false
                        model.applyFilters()
                    }
                }
                if model.hasAI {
                    activeFilterChip("有人物故事") {
                        model.hasAI = false
                        model.applyFilters()
                    }
                }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func activeFilterChip(_ label: String, onRemove: @escaping () -> Void) -> some View {
        HStack(spacing: 4) {
            Text(label).font(.system(size: 10.5, weight: .medium))
            Button(action: onRemove) {
                Image(systemName: "xmark").font(.system(size: 8, weight: .bold))
            }
            .buttonStyle(.plain)
            .accessibilityLabel("移除筛选：\(label)")
        }
        .foregroundStyle(Palette.accentInk)
        .padding(.horizontal, 8)
        .frame(height: 22)
        .background(Capsule().fill(Palette.accentSoft))
        .overlay(Capsule().stroke(Palette.accentLine, lineWidth: 1))
    }

    @ViewBuilder
    private var listContent: some View {
        if model.loadingList && model.items.isEmpty {
            VStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text((model.sort == "recent_me" || model.sort == "recent_other")
                     ? "第一次整理最近发消息时间，稍等几秒…"
                     : "正在读取人物…")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if model.listError != nil, model.items.isEmpty {
            VStack(spacing: 10) {
                Image(systemName: "exclamationmark.triangle").font(.system(size: 22)).foregroundStyle(Palette.warning)
                Text("人物列表没读出来").font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                Text("本机服务可能正忙，稍后再试一次。").font(TypeScale.small).foregroundStyle(Palette.ink2)
                Button("重试") { model.reloadList(reset: true) }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
            }
            .padding(20)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if model.items.isEmpty {
            if !model.query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || model.hasActiveFilters {
                VStack(spacing: 10) {
                    Image(systemName: "person.crop.circle.badge.questionmark")
                        .font(.system(size: 30)).foregroundStyle(Palette.ink3)
                    Text("没有找到符合条件的人").font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                    Text("换个写法，或清掉筛选再试一次。").font(TypeScale.small).foregroundStyle(Palette.ink2)
                    Button("清除筛选") {
                        model.query = ""
                        model.clearFilters()
                    }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                }
                .padding(20)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                VStack(spacing: 10) {
                    Image(systemName: "person.2").font(.system(size: 28)).foregroundStyle(Palette.ink3)
                    Text("人物库还是空的").font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                    Text("可以从聊天检索里找会话，或先从本机索引更新统计。").font(TypeScale.small).foregroundStyle(Palette.ink2)
                        .multilineTextAlignment(.center)
                    HStack(spacing: 8) {
                        Button("去聊天检索") {
                            app.section = .search
                        }
                        .buttonStyle(PrimaryButtonStyle(size: .small))
                        Button("更新统计") {
                            Task { _ = await model.refreshStats() }
                        }
                        .buttonStyle(GhostButtonStyle(size: .small))
                    }
                }
                .padding(20)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        } else {
            ScrollView {
                LazyVStack(spacing: 2) {
                    ForEach(model.items) { person in
                        PersonRowView(person: person, selected: model.selectedId == person.id,
                                      showCount: model.sort == "total") {
                            model.select(id: person.id, force: true)
                        }
                        .onAppear {
                            if person.id == model.items.last?.id { model.loadMore() }
                        }
                    }
                    if model.loadingMore {
                        ProgressView().controlSize(.mini).padding(.vertical, 10)
                    } else if model.hasMore {
                        Button("加载更多") { model.loadMore() }
                            .buttonStyle(GhostButtonStyle(size: .small))
                            .padding(.vertical, 10)
                    }
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 6)
            }
        }
    }

    // MARK: Detail pane

    @ViewBuilder
    private var detailPane: some View {
        if model.detail == nil && model.detailError == nil {
            if model.detailSlowLoading {
                VStack(spacing: 10) {
                    ProgressView().controlSize(.small)
                    Text("正在打开档案…").font(TypeScale.small).foregroundStyle(Palette.ink3)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                Color.clear.frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        } else if let err = model.detailError, model.detail == nil {
            VStack(spacing: 10) {
                Image(systemName: "person.crop.circle.badge.questionmark")
                    .font(.system(size: 34))
                    .foregroundStyle(Palette.ink3)
                Text("这份档案没打开").font(TypeScale.section).foregroundStyle(Palette.ink)
                Text("本机服务可能正忙，稍后再试一次。").font(TypeScale.small).foregroundStyle(Palette.ink2)
                Text(err).font(TypeScale.xs).foregroundStyle(Palette.ink3).lineLimit(2)
                if let id = model.selectedId {
                    Button("重试") { model.select(id: id, window: model.detailWindow, force: true) }
                        .buttonStyle(PrimaryButtonStyle(size: .small))
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if let p = model.detail {
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        detailHeader(p).id("top")
                        TemperaturePanel(person: p).id("temperature")
                        RelationshipChangeCard(person: p).id("trend")
                        if let dims = p.dimensions {
                            DimensionsSection(dims: dims, friendGate: 60, accentColor: Palette.success,
                                              loveEnabled: model.isLoveEnabled(for: p.id),
                                              onLoveToggle: { enabled in
                                                  model.setLoveEnabled(enabled, for: p.id)
                                              })
                            .id("dimensions")
                        } else {
                            Card(padding: 14) {
                                Text("还没有足够的季度维度数据；整理更多聊天后再来看。")
                                    .font(TypeScale.small).foregroundStyle(Palette.ink3)
                            }
                            .id("dimensions")
                        }
                        PersonStoryCard(
                            person: p,
                            errorText: model.aiError,
                            isGenerating: model.aiGenerating,
                            forceEvidence: dbg.peopleExpandEvidence,
                            forceNotes: dbg.peopleExpandNotes,
                            onGenerate: { showAIGenerateSheet = true },
                            onEdit: { showAIEditSheet = true },
                            onConfirm: { Task { if await model.confirmAI() { app.toast("已确认这份人物故事", style: .ok); model.toastMessage = nil } } },
                            onClear: { clearAIConfirm = true },
                            onDismissError: { model.aiError = nil },
                            onJumpMessage: { ref in jumpToMessage(ref, person: p) }
                        )
                        .id("ai")
                        AboutPersonCard(person: p, onOpenGroup: { jumpToGroup($0) }, onAllChats: { jumpToChat(p) })
                            .id("about")
                        TechDetailsCard(person: p, expanded: $showTech).id("tech")
                        Color.clear.frame(height: 8)
                    }
                    .padding(.horizontal, 22)
                    .padding(.top, 16)
                    .padding(.bottom, 28)
                    .frame(maxWidth: 980, alignment: .leading)
                    .frame(maxWidth: .infinity)
                }
                .opacity(model.loadingDetail ? 0.62 : 1)
                .overlay(alignment: .top) {
                    if model.detailSlowLoading {
                        ProgressView()
                            .progressViewStyle(.linear)
                            .controlSize(.mini)
                            .tint(Palette.accent)
                            .frame(maxWidth: .infinity)
                            .frame(height: 2)
                    }
                }
                .onAppear { scrollToDebugAnchor(proxy) }
                .onChange(of: model.detail?.id) { _, _ in scrollToDebugAnchor(proxy) }
                .onChange(of: dbg.revision) { _, _ in scrollToDebugAnchor(proxy) }
            }
        } else {
            EmptyStateView(
                illustration: "illust-firstrun",
                title: "选一个人，看看你们的聊天记忆",
                message: "左侧是本地人物库：搜姓名、备注、别名或群名，点一下查看关系指数、关系变化、人物故事与共同群聊。"
            )
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private func applyDebugBus() {
        guard isDebugBatch else { return }
        showFilterPopover = dbg.peopleShowFilter
        showTopMenu = dbg.peopleShowTopMenu
        showWindowPopover = dbg.peopleShowWindowMenu
        showSortPopover = dbg.peopleShowSortMenu
        showHeaderMore = dbg.peopleShowHeaderMenu
        showAIEditSheet = dbg.peopleShowAIEdit
        showEditSheet = dbg.peopleSheet == "edit"
        showAddSheet = dbg.peopleSheet == "add"
        showRelationSheet = dbg.peopleSheet == "relation"
        showAISheet = dbg.peopleSheet == "batchAI"
        showTech = dbg.peopleExpandTech
    }

    private func scrollToDebugAnchor(_ proxy: ScrollViewProxy) {
        let anchor = dbg.peopleAnchor.isEmpty
            ? (ProcessInfo.processInfo.environment["TREEMOIR_PEOPLE_ANCHOR"] ?? "")
            : dbg.peopleAnchor
        guard !anchor.isEmpty, anchor != "top" else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) {
            withAnimation(nil) { proxy.scrollTo(anchor, anchor: .top) }
        }
    }

    // MARK: Header content

    private func relationDisplay(for p: PersonDetail) -> (text: String, isAI: Bool, confirmed: Bool) {
        let raw = (p.relationLabel ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let typeLabel = (p.relationTypeLabel ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let base = raw.replacingOccurrences(of: "未分类", with: "").replacingOccurrences(of: "还没标注", with: "")
        let aiLabel = (p.ai?.result?.relationshipLabel ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let confirmed = p.ai?.confirmed == true
        let baseIsGeneric = base.isEmpty || base == typeLabel || base == "朋友 / 死党" || base == "其他"
        if !aiLabel.isEmpty && baseIsGeneric {
            return (aiLabel, !confirmed, confirmed)
        }
        if !raw.isEmpty && raw != "未分类" { return (raw, false, false) }
        if !typeLabel.isEmpty { return (typeLabel, false, false) }
        return ("还没标注关系", false, false)
    }

    private func detailHeader(_ p: PersonDetail) -> some View {
        let rel = relationDisplay(for: p)
        let tags = headerFormalTags(p)
        let suggestions = (p.ai?.result?.suggestedTags ?? []).filter { !tags.contains($0) }.prefix(3)
        return HStack(alignment: .top, spacing: 12) {
            PersonAvatar(person: p, size: 54)
                .fixedSize()
            VStack(alignment: .leading, spacing: 6) {
                Text(p.title)
                    .font(.system(size: 22, weight: .semibold))
                    .foregroundStyle(Palette.ink)
                    .lineLimit(1)
                    .truncationMode(.tail)
                FlowLayout(spacing: 5) {
                    HStack(spacing: 3) {
                        Text(rel.text)
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(rel.isAI ? Palette.info : Palette.accentInk)
                        if rel.isAI {
                            Button("AI · 确认") {
                                Task {
                                    if await model.confirmAI() { app.toast("已确认关系定位", style: .ok); model.toastMessage = nil }
                                }
                            }
                            .buttonStyle(.plain)
                            .font(.system(size: 10.5, weight: .semibold))
                            .foregroundStyle(Palette.accentInk)
                            .accessibilityLabel("确认 AI 推测的关系定位")
                        }
                    }
                    .padding(.horizontal, 8)
                    .frame(height: 23)
                    .background(Capsule().fill(rel.isAI ? Palette.infoSoft : Palette.accentSoft))
                    .overlay(Capsule().stroke(rel.isAI ? Palette.info.opacity(0.35) : Palette.accentLine, lineWidth: 1))
                    ForEach(tags, id: \.self) { tag in
                        HStack(spacing: 3) {
                            Text(tag).font(.system(size: 11))
                            Button {
                                Task { await model.saveTags(tags.filter { $0 != tag }) }
                            } label: {
                                Image(systemName: "xmark").font(.system(size: 7.5, weight: .bold))
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("删除标签 \(tag)")
                        }
                        .foregroundStyle(Palette.ink2)
                        .padding(.horizontal, 7)
                        .frame(height: 23)
                        .background(Capsule().fill(Palette.surface2))
                        .overlay(Capsule().stroke(Palette.border, lineWidth: 1))
                    }
                    Button {
                        showTagPopover.toggle()
                    } label: {
                        Text("＋ 标签")
                            .font(.system(size: 11))
                            .foregroundStyle(Palette.accentInk)
                            .padding(.horizontal, 7)
                            .frame(height: 23)
                            .background(Capsule().fill(Palette.surface))
                            .overlay(Capsule().stroke(Palette.border, lineWidth: 1))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("添加标签")
                    .popover(isPresented: $showTagPopover, arrowEdge: .bottom) {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("添加标签").font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                            TextField("例如：老同学、摄影", text: $newTagText)
                                .textFieldStyle(.plain)
                                .font(TypeScale.small)
                                .foregroundStyle(Palette.ink)
                                .padding(.horizontal, 8)
                                .frame(height: 28)
                                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
                                .onSubmit { addHeaderTag(p, existing: tags) }
                            HStack {
                                Spacer()
                                Button("添加") { addHeaderTag(p, existing: tags) }
                                    .buttonStyle(PrimaryButtonStyle(size: .small))
                                    .disabled(newTagText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                            }
                        }
                        .padding(12)
                        .frame(width: 230)
                    }
                }
                if !suggestions.isEmpty {
                    HStack(spacing: 5) {
                        Text("AI 建议：").font(.system(size: 10.5)).foregroundStyle(Palette.ink3)
                        ForEach(Array(suggestions), id: \.self) { tag in
                            HStack(spacing: 2) {
                                Text(tag).font(.system(size: 10.5, weight: .medium))
                                Button {
                                    Task { await model.respondSuggestedTag(tag, accept: true) }
                                } label: {
                                    Image(systemName: "checkmark").font(.system(size: 8, weight: .bold)).frame(width: 16, height: 16)
                                }
                                .buttonStyle(.plain)
                                .accessibilityLabel("接受 AI 建议标签 \(tag)")
                                Button {
                                    Task { await model.respondSuggestedTag(tag, accept: false) }
                                } label: {
                                    Image(systemName: "xmark").font(.system(size: 8, weight: .bold)).frame(width: 16, height: 16)
                                }
                                .buttonStyle(.plain)
                                .accessibilityLabel("忽略 AI 建议标签 \(tag)")
                            }
                            .foregroundStyle(Palette.info)
                            .padding(.horizontal, 6)
                            .frame(height: 22)
                            .background(Capsule().fill(Palette.infoSoft))
                        }
                    }
                }
                Text(lastContactDateText(p))
                    .font(.system(size: 10.5))
                    .foregroundStyle(Palette.ink3)
            }
            .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
            HStack(spacing: 6) {
                Button {
                    jumpToChat(p)
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: "bubble.left.and.bubble.right").font(.system(size: 11, weight: .medium))
                        Text("看聊天记录").lineLimit(1)
                    }
                }
                .buttonStyle(PrimaryButtonStyle(size: .small))
                .fixedSize()
                .accessibilityLabel("看聊天记录")
                Button("编辑资料") { showEditSheet = true }
                    .buttonStyle(.plain)
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(Palette.ink2)
                    .padding(.horizontal, 9)
                    .frame(height: 30)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).fill(Palette.surface))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).stroke(Palette.border, lineWidth: 1))
                    .fixedSize()
                Button {
                    showHeaderMore.toggle()
                } label: {
                    Image(systemName: "ellipsis")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(Palette.ink2)
                        .frame(width: 30, height: 30)
                        .background(Circle().fill(Palette.surface))
                        .overlay(Circle().stroke(Palette.border, lineWidth: 1))
                }
                .buttonStyle(.plain)
                .fixedSize()
                .help("更多操作")
                .accessibilityLabel("更多人物操作")
                .popover(isPresented: $showHeaderMore, arrowEdge: .bottom) {
                    headerMorePopover(p)
                }
            }
            .fixedSize(horizontal: true, vertical: false)
        }
        .padding(.bottom, 2)
    }

    private func headerFormalTags(_ p: PersonDetail) -> [String] {
        var out: [String] = []
        for raw in p.tags ?? [] {
            let tag = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if tag.isEmpty || tag == "手动添加" || out.contains(tag) { continue }
            out.append(tag)
        }
        return out
    }

    private func addHeaderTag(_ p: PersonDetail, existing: [String]) {
        let tag = newTagText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !tag.isEmpty else { return }
        var next = existing
        if !next.contains(tag) { next.append(tag) }
        newTagText = ""
        showTagPopover = false
        Task { await model.saveTags(next) }
    }

    private func lastContactDateText(_ p: PersonDetail) -> String {
        let ts = p.lastContactTs ?? p.lastTs ?? p.stats?.lastTs ?? 0
        guard ts > 0 else { return "还没有联系记录" }
        return "上次联系 \(Fmt.day(ts))"
    }

    private func headerMorePopover(_ p: PersonDetail) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            headerAction("添加备注", icon: "note.text") {
                showHeaderMore = false
                showNoteSheet = true
            }
            headerAction("添加关系备注", icon: "person.2") {
                showHeaderMore = false
                editingRelation = nil
                showRelationSheet = true
            }
            Divider().padding(.vertical, 4)
            headerAction(p.ai?.result != nil ? "更新人物故事" : "生成人物故事", icon: "sparkles") {
                showHeaderMore = false
                showAIGenerateSheet = true
            }
            headerAction("更新统计", icon: "arrow.clockwise") {
                showHeaderMore = false
                refreshConfirm = true
            }
        }
        .padding(8)
        .frame(width: 210)
    }

    private func headerAction(_ title: String, icon: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: icon).font(.system(size: 12, weight: .medium)).frame(width: 18)
                Text(title).font(TypeScale.small)
                Spacer(minLength: 0)
            }
            .foregroundStyle(Palette.ink)
            .padding(.horizontal, 8)
            .frame(height: 32)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func jumpToChat(_ p: PersonDetail) {
        guard let chatId = p.chatId, !chatId.isEmpty else { return }
        app.section = .search
        app.search.closeContext()
        app.search.resetToHome(clearQuery: true)
        app.search.query = ""
        app.search.browseChat(chatId: chatId, chatName: p.title)
        app.toast("已打开与 \(p.title) 的聊天记录", style: .info)
    }

    private func jumpToGroup(_ group: PersonGroupRef) {
        let cid = group.chatId ?? ""
        guard !cid.isEmpty else { return }
        let name = group.groupName?.isEmpty == false ? group.groupName! : cid
        app.section = .search
        app.search.closeContext()
        app.search.resetToHome(clearQuery: true)
        app.search.query = ""
        app.search.browseChat(chatId: cid, chatName: name)
    }

    private func jumpToMessage(_ ref: PersonAIEvidenceRef, person: PersonDetail) {
        guard let mid = ref.messageId, !mid.isEmpty else { return }
        app.section = .search
        app.search.openContextByMessageId(mid, chatId: person.chatId, chatName: person.title, content: ref.quote)
    }
}

struct PeopleFilterDraft: Equatable {
    var relation = ""
    var tag = ""
    var groupOnly = false
    var hasNote = false
    var hasAI = false
}

struct PeopleFilterChipStyle: ButtonStyle {
    let active: Bool
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 11.5, weight: active ? .semibold : .regular))
            .foregroundStyle(active ? Palette.accentInk : Palette.ink2)
            .padding(.horizontal, 9)
            .frame(height: 26)
            .background(Capsule().fill(active ? Palette.accentSoft : Palette.surface))
            .overlay(Capsule().stroke(active ? Palette.accentLine : Palette.border, lineWidth: 1))
            .opacity(configuration.isPressed ? 0.72 : 1)
    }
}

// MARK: - List row (clean two-line row)

struct PersonRowView: View {
    let person: PersonSummary
    let selected: Bool
    let showCount: Bool
    let action: () -> Void
    @State private var hovering = false

    private var relationLine: String {
        let raw = (person.relationLabel ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let type = (person.relationTypeLabel ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let rel = raw.isEmpty || raw == "未分类" || raw == "还没标注" ? type : raw
        let identity = (person.affiliationLabel ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        var parts: [String] = []
        if !rel.isEmpty { parts.append(rel) }
        if !identity.isEmpty { parts.append(identity) }
        if parts.isEmpty { parts.append("还没标注") }
        return parts.joined(separator: " · ")
    }

    var body: some View {
        Button(action: action) {
            HStack(spacing: 9) {
                Rectangle()
                    .fill(selected ? Palette.accent : Color.clear)
                    .frame(width: 3, height: 30)
                    .clipShape(Capsule())
                PersonAvatar(summary: person, size: 34)
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 6) {
                        Text(person.title)
                            .font(.system(size: 13.5, weight: selected ? .semibold : .medium))
                            .foregroundStyle(Palette.ink)
                            .lineLimit(1)
                        if showCount, let total = person.total, total > 0 {
                            Text("\(PushFormat.niceNumber(total)) 条")
                                .font(.system(size: 10.5))
                                .foregroundStyle(Palette.ink3)
                        }
                        Spacer(minLength: 4)
                        if let ts = person.stats?.lastTs, ts > 0 {
                            Text(Fmt.day(ts))
                                .font(.system(size: 10.5))
                                .foregroundStyle(Palette.ink3)
                                .lineLimit(1)
                        }
                    }
                    Text(relationLine)
                        .font(.system(size: 11.5))
                        .foregroundStyle(Palette.ink3)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
            }
            .padding(.horizontal, 7)
            .padding(.vertical, 7)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                .fill(selected ? Palette.accentSoft.opacity(0.72) : (hovering ? Palette.surface2.opacity(0.75) : Color.clear)))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { inside in hovering = inside }
        .accessibilityLabel("\(person.title)，\(relationLine)")
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}


// MARK: - Relationship overview (facts, not scores)

func peopleAIStatusDate(_ ts: Int?) -> String {
    guard let ts, ts > 0 else { return "—" }
    return TreemoirDateFormat.day(ts)
}

func peopleEmotionLabel(_ raw: String?) -> String {
    let s = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    if s.isEmpty { return "—" }
    if s == "双向高暖" { return "双向偏暖" }
    return s
}

func peopleEvidenceMetaText(_ ref: PersonAIEvidenceRef) -> String {
    var parts: [String] = []
    let period = (ref.period ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    let rawDate = (ref.date ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    let calendar = Calendar.current
    var year: Int?
    var monthDay: String?
    if !rawDate.isEmpty, let date = TreemoirDateFormat.parse(rawDate, calendar: calendar) {
        year = calendar.component(.year, from: date)
        monthDay = TreemoirDateFormat.string(from: date, format: "M 月 d 日", calendar: calendar)
    }
    if !period.isEmpty {
        parts.append(period)
        if let y = year, let md = monthDay {
            if period.contains(String(y)) {
                parts.append(md)
            } else {
                parts.append("\(y) 年 \(md)")
            }
        } else if !rawDate.isEmpty {
            parts.append(rawDate)
        }
    } else if let y = year, let md = monthDay {
        parts.append("\(y) 年 \(md)")
    } else if !rawDate.isEmpty {
        parts.append(rawDate)
    }
    if let sender = ref.sender?.trimmingCharacters(in: .whitespacesAndNewlines), !sender.isEmpty {
        parts.append(sender)
    }
    return parts.joined(separator: " · ")
}

func peopleRelationTypeLabel(_ raw: String?) -> String {
    switch (raw ?? "").lowercased() {
    case "partner": return "伴侣"
    case "family": return "家人"
    case "friend": return "朋友"
    case "colleague", "work", "old": return "同事"
    case "client": return "客户"
    case "service": return "服务"
    case "acquaintance": return "认识的人"
    case "self": return "本人"
    default: return "其他"
    }
}

// MARK: - 彼此的温度 + 指标 + 来往平衡

func peopleTemperatureLabel(_ relation: Double, total: Int) -> String {
    if total <= 0 { return "还没有足够数据" }
    let v = Int(relation.rounded())
    if v >= 80 { return "非常亲密" }
    if v >= 65 { return "亲密" }
    if v >= 45 { return "一般" }
    if v >= 25 { return "偏疏远" }
    return "疏远"
}

func peopleDeltaBadgeText(_ delta: Double?, prev: Double? = nil, current: Double? = nil) -> String {
    guard delta != nil else { return "较上期 —" }
    let arrow = MetricFormat.arrowDelta(delta)
    if let pc = MetricFormat.previousCurrent(prev, current) {
        return "\(arrow) · 较上期 \(pc)"
    }
    return "较上期 \(arrow)"
}

struct TemperaturePanel: View {
    let person: PersonDetail
    @ObservedObject private var dbg = DebugBus.shared
    @State private var showFormula = false

    private var formulaVisible: Bool { showFormula || dbg.peopleExpandFormula }

    private var relation: Double { person.relationIndex ?? 0 }
    private var totalInteraction: Double { person.totalInteraction ?? 0 }
    private var reciprocityPct: Double { (person.reciprocity ?? 0) * 100.0 }
    private var continuityPct: Double { (person.continuityFactor ?? 0) * 100.0 }
    private var emotion: String { peopleEmotionLabel(person.emotionLabel) }

    private var sampleTotal: Int {
        person.precision?.sampleSize ?? person.windowStats?.total ?? person.stats?.total ?? 0
    }

    private var confidenceLabel: String {
        switch person.precision?.confidence {
        case "high": return "高"
        case "medium": return "中"
        case "low": return "低"
        case "none": return "—"
        default: return "—"
        }
    }

    private var temperatureLabel: String {
        peopleTemperatureLabel(relation, total: sampleTotal)
    }

    private var temperatureStyle: TagBadge.Style {
        if sampleTotal <= 0 { return .neutral }
        let v = Int(relation.rounded())
        if v >= 80 { return .success }
        if v >= 65 { return .accent }
        if v >= 45 { return .info }
        return .neutral
    }

    private var isAllWindow: Bool {
        person.window == "all" || person.changes?.basis == "none"
    }

    private var deltaText: String {
        if isAllWindow { return "较上期 —（全部范围不做上期对比）" }
        return peopleDeltaBadgeText(person.changes?.relationDelta,
                                    prev: person.changes?.relationPrev,
                                    current: person.changes?.relationCurrent)
    }

    private var compactRelationDelta: String {
        MetricFormat.arrowDelta(person.changes?.relationDelta)
    }

    private var metricSpecs: [MetricCellSpec] {
        let sample = sampleTotal
        let effDensity = person.effectiveDensity ?? 0
        let effCount = person.effectiveCount ?? totalInteraction
        let effScore = person.effectiveDensityScore ?? min(100, max(0, effDensity * 10))
        let densityValue: String = sample > 0 ? String(format: "%.1f 次/周", effDensity) : "—"
        let inactiveDaysValue = person.inactiveDays ?? 0
        let windowDays = max(1, person.windowDays ?? 30)
        let inactiveRatio = person.inactiveDays == nil ? 0.0 : max(0.04, 1.0 - min(1.0, inactiveDaysValue / Double(max(1, windowDays))))
        let effCaption = "窗口内有效互动 \(Int(effCount.rounded())) 次"
        return [
            MetricCellSpec(title: "互动指数", value: fmtMetric(person.interactionIndex),
                           delta: MetricFormat.arrowDelta(person.changes?.interactionDelta),
                           caption: "窗口内有效互动密度映射（私聊为主 · 群聊辅助）",
                           ratio: min(1, max(0, (person.interactionIndex ?? 0) / 100.0)), color: Palette.accentBrand),
            MetricCellSpec(title: "联系指数", value: fmtMetric(person.contactIndex), delta: "—",
                           caption: "窗口内活跃天数 / 窗口天数",
                           ratio: min(1, max(0, (person.contactIndex ?? 0) / 100.0)), color: Palette.info),
            MetricCellSpec(title: "负面指数", value: fmtMetric(person.negativeIndex), delta: "—",
                           caption: "窗口内关键词估算 · 越低越稳定",
                           ratio: min(1, max(0, (person.negativeIndex ?? 0) / 100.0)), color: Palette.danger),
            MetricCellSpec(title: "联系连续性", value: fmtMetric(continuityPct), delta: "—",
                           caption: "窗口内活跃连续性 · 最长空档 \(person.longestGapDays ?? 0) 天",
                           ratio: min(1, max(0, continuityPct / 100.0)), color: Palette.success),
            MetricCellSpec(title: "互惠度", value: fmtMetric(reciprocityPct), delta: "—",
                           caption: "窗口内你 / TA 条数均衡度",
                           ratio: min(1, max(0, reciprocityPct / 100.0)), color: Palette.accentBrand),
            MetricCellSpec(title: "有效互动密度", value: densityValue, delta: "—",
                           caption: effCaption,
                           ratio: min(1, max(0, effScore / 100.0)), color: Palette.info),
            MetricCellSpec(title: "情绪指数", value: fmtMetric(person.emotionIndex),
                           delta: MetricFormat.arrowDelta(person.changes?.emotionDelta),
                           caption: "窗口内双向情绪温度",
                           ratio: min(1, max(0, (person.emotionIndex ?? 0) / 100.0)), color: Palette.honey),
            MetricCellSpec(title: "冷淡天数", value: person.inactiveDays.map { "\(Int($0.rounded())) 天" } ?? "—",
                           delta: "—", caption: "窗口内无联系时长 · 无联系=窗口天数",
                           ratio: inactiveRatio, color: Palette.ink3),
        ]
    }

    var body: some View {
        Card(padding: 16) {
            VStack(alignment: .leading, spacing: 12) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text("彼此的温度").font(TypeScale.section).foregroundStyle(Palette.ink)
                    Text(person.windowLabel ?? "近 12 个月")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    Spacer(minLength: 4)
                    Text("基于 \(PushFormat.niceNumber(sampleTotal)) 条聊天 · 可信度 \(confidenceLabel)")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                HStack(alignment: .center, spacing: 14) {
                    ZStack {
                        Circle().stroke(Palette.surface3, lineWidth: 10)
                        Circle()
                            .trim(from: 0, to: max(0.02, min(1, CGFloat(relation) / 100.0)))
                            .stroke(LinearGradient(colors: [Palette.accentBrand, Palette.honey],
                                                   startPoint: .bottomLeading, endPoint: .topTrailing),
                                    style: StrokeStyle(lineWidth: 10, lineCap: .round))
                            .rotationEffect(.degrees(-90))
                        VStack(spacing: 0) {
                            Text(sampleTotal > 0 ? MetricFormat.value(relation) : "—")
                                .font(.system(size: 26, weight: .semibold))
                                .foregroundStyle(Palette.ink)
                            Text("关系指数").font(.system(size: 9.5)).foregroundStyle(Palette.ink3)
                        }
                    }
                    .frame(width: 104, height: 104)
                    VStack(alignment: .leading, spacing: 6) {
                        HStack(spacing: 6) {
                            TagBadge(text: temperatureLabel, style: temperatureStyle)
                            TagBadge(text: "情绪：\(emotion)", style: .honey)
                            if let e = person.emotionIndex {
                                TagBadge(text: "情绪指数 \(MetricFormat.value(e))", style: .neutral)
                            }
                            if let rank = person.closenessRank, rank > 0 {
                                TagBadge(text: "亲近度 #\(rank)", style: .neutral)
                            }
                        }
                        if let note = person.precision?.note, !note.isEmpty,
                           person.precision?.confidence == "low" || person.precision?.confidence == "none" {
                            Text(note).font(TypeScale.xs).foregroundStyle(Palette.warning)
                        }
                        Text("关系指数综合互动频率、情绪温度、负面校正与联系连续性；按当前观察周期估算。")
                            .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Spacer(minLength: 4)
                    VStack(alignment: .trailing, spacing: 3) {
                        Text("较上期").font(.system(size: 10)).foregroundStyle(Palette.ink3)
                        if isAllWindow {
                            Text("—")
                                .font(.system(size: 21, weight: .semibold))
                                .foregroundStyle(Palette.ink3)
                            Text("全部范围不做上期对比").font(.system(size: 10.5, weight: .medium)).foregroundStyle(Palette.ink3)
                        } else {
                            Text(compactRelationDelta)
                                .font(.system(size: 21, weight: .semibold))
                                .foregroundStyle(deltaColor(person.changes?.relationDelta))
                            if let pc = MetricFormat.previousCurrent(person.changes?.relationPrev, person.changes?.relationCurrent) {
                                Text(pc)
                                    .font(.system(size: 10.5, weight: .medium)).foregroundStyle(Palette.ink2)
                            } else {
                                Text("上一等长窗口 —").font(.system(size: 10.5)).foregroundStyle(Palette.ink3)
                            }
                        }
                        Text("可信度 \(confidenceLabel) · 样本 \(PushFormat.niceNumber(sampleTotal))")
                            .font(.system(size: 9.5)).foregroundStyle(Palette.ink3)
                    }
                    .frame(minWidth: 108, alignment: .trailing)
                    .padding(.leading, 4)
                    .accessibilityElement(children: .combine)
                    .accessibilityLabel("较上期 \(deltaText)")
                }
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 138), spacing: 8, alignment: .top)], alignment: .leading, spacing: 8) {
                    ForEach(metricSpecs) { spec in
                        MetricCell(spec: spec)
                    }
                }
                BalanceBarsSection(person: person)
                Button {
                    showFormula.toggle()
                } label: {
                    HStack(spacing: 5) {
                        Text("查看怎么算的 / 口径与公式").font(TypeScale.xs).foregroundStyle(Palette.accentInk)
                        Image(systemName: formulaVisible ? "chevron.up" : "chevron.down")
                            .font(.system(size: 8.5, weight: .semibold)).foregroundStyle(Palette.accentInk)
                        Spacer()
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                if formulaVisible { formulaDisclosure }
            }
        }
    }

    private var formulaDisclosure: some View {
        VStack(alignment: .leading, spacing: 5) {
            formulaLine("关系指数", "全部按当前观察窗口内消息重算：有效互动密度 28% + 联系覆盖 16% + 连续性 16% + 互惠度 14% + 情绪温度 20% + 爱称/亲密词 6%，再乘负面惩罚（下限 0.35）；0–100。不使用历史累计分数。")
            formulaLine("互动指数", "窗口内有效互动密度（次/周）经过饱和映射到 0–100；私聊为主、群聊低权重辅助；单条超长/链接/刷屏降权。")
            formulaLine("联系指数", "窗口内活跃天数 ÷ 窗口天数 × 100（按窗口长度绑定，不再用最近联系衰减代替）。")
            formulaLine("情绪/负面指数", "基于窗口内关键词与聊天类型估算；已排除“哈哈/不是…”等玩笑/否定误伤；窗口内无消息时不编造默认值。")
            formulaLine("联系连续性", "窗口内活跃天数覆盖 × (1 − 最长空档占窗口比 / 2)，最长空档随窗口重算。")
            formulaLine("互惠度", "窗口内 2 × min(我发, TA发) ÷ (我发 + TA发)；双方平衡时接近 100%，任意一方为 0 时为 0。")
            formulaLine("有效互动密度", "窗口内去噪有效互动数（私聊有效互动 + 群聊低权重）÷ 窗口周数；同时显示窗口内有效互动次数。")
            formulaLine("冷淡天数", "窗口内最近一次联系距今天数；窗口内完全无联系时等于窗口天数（不是全历史累计）；最近联系时间单独展示。")
            formulaLine("周期对比", "所选周期 vs 上一等长窗口（1m=近30天vs前30天，3m=近90天vs前90天，6m/12m/2y/3y/5y 同理按自然月对齐）；全部范围不做上期对比、不计算 delta；变化值为指数点差（非百分比）。")
            Text("样本：窗口内 \(PushFormat.niceNumber(sampleTotal)) 条聊天（其中有效样本 \(PushFormat.niceNumber(effectiveSampleTotal)) 条；已按规则排除系统/拍一拍/红包转账提醒/营销/纯表情/单字刷屏）· 窗口 \(person.windowDays ?? 0) 天 · 活跃 \(activeDaysTotal) 天 · 可信度 \(confidenceLabel) · 最近联系 \(lastContactText)")
                .font(.system(size: 10.5)).foregroundStyle(Palette.ink3)
                .fixedSize(horizontal: false, vertical: true)
            Text("以上都是聊天行为估算，不能证明真实心理感受，仅供关系观察参考。")
                .font(.system(size: 10.5)).foregroundStyle(Palette.ink3)
        }
        .padding(10)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2.opacity(0.7)))
    }

    private func formulaLine(_ label: String, _ text: String) -> some View {
        HStack(alignment: .top, spacing: 6) {
            Text(label).font(.system(size: 10.5, weight: .semibold)).foregroundStyle(Palette.ink2).frame(width: 66, alignment: .leading)
            Text(text).font(.system(size: 10.5)).foregroundStyle(Palette.ink3).fixedSize(horizontal: false, vertical: true)
        }
    }

    private var effectiveSampleTotal: Int {
        person.precision?.effectiveSampleSize ?? sampleTotal
    }

    private var activeDaysTotal: Int {
        person.activeDays ?? person.precision?.activeDays ?? person.windowStats?.activeDays ?? 0
    }

    private var lastContactText: String {
        guard let ts = person.lastContactTs ?? person.lastTs, ts > 0 else { return "—" }
        return Fmt.day(ts)
    }

    private func fmtMetric(_ v: Double?) -> String {
        MetricFormat.value(v)
    }

    private func deltaColor(_ delta: Double?) -> Color {
        if MetricFormat.isPositive(delta) { return Palette.success }
        if MetricFormat.isNegative(delta) { return Palette.danger }
        return Palette.ink3
    }
}

struct MetricCellSpec: Identifiable {
    let id = UUID()
    let title: String
    let value: String
    let delta: String
    let caption: String
    let ratio: Double
    let color: Color
}

struct MetricCell: View {
    let spec: MetricCellSpec

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(alignment: .firstTextBaseline, spacing: 4) {
                Text(spec.title).font(.system(size: 10.5, weight: .medium)).foregroundStyle(Palette.ink2).lineLimit(1)
                Spacer(minLength: 2)
                Text("较上期 \(spec.delta)")
                    .font(.system(size: 9.5, weight: .semibold))
                    .foregroundStyle(spec.delta.contains("↓") ? Palette.danger : (spec.delta.contains("↑") ? Palette.accentInk : Palette.ink3))
                    .lineLimit(1)
            }
            Text(spec.value)
                .font(.system(size: 18, weight: .semibold))
                .foregroundStyle(Palette.ink)
                .lineLimit(1)
                .minimumScaleFactor(0.75)
            Text(spec.caption)
                .font(.system(size: 9.5))
                .foregroundStyle(Palette.ink3)
                .lineLimit(1)
                .minimumScaleFactor(0.8)
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Palette.surface3)
                    Capsule().fill(spec.color.opacity(0.85))
                        .frame(width: max(3, geo.size.width * CGFloat(max(0, min(1, spec.ratio)))))
                }
            }
            .frame(height: 4)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, minHeight: 76, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).fill(Palette.surface2.opacity(0.72)))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).stroke(Palette.border.opacity(0.75), lineWidth: 1))
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(spec.title) \(spec.value)，\(spec.caption)")
    }
}

// MARK: - 关系变化

struct RelationshipChangeCard: View {
    let person: PersonDetail

    private var allPoints: [PersonTrendPoint] { person.trend?.months ?? [] }
    private var points: [PersonTrendPoint] {
        allPoints.filter { ($0.hasData ?? true) && $0.relationIndex != nil }
    }
    private var isAllWindow: Bool {
        person.window == "all" || person.changes?.basis == "none"
    }

    private var sampleTotal: Int {
        person.precision?.sampleSize ?? person.windowStats?.total ?? person.stats?.total ?? 0
    }

    private var relationCurrentValue: Double? {
        if let changes = person.changes { return changes.relationCurrent }
        return sampleTotal > 0 ? person.relationIndex : nil
    }
    private var interactionCurrentValue: Double? {
        if let changes = person.changes { return changes.interactionCurrent }
        return sampleTotal > 0 ? person.interactionIndex : nil
    }
    private var emotionCurrentValue: Double? {
        if let changes = person.changes { return changes.emotionCurrent }
        return sampleTotal > 0 ? person.emotionIndex : nil
    }

    private var summary: String {
        if isAllWindow { return "全部范围不做上期对比，仅显示按年分段走势。" }
        let ch = person.changes
        return MetricFormat.neutralSummary(relation: ch?.relationDelta,
                                           interaction: ch?.interactionDelta,
                                           emotion: ch?.emotionDelta)
            ?? "数据还不够，暂时看不出和上一等长窗口的变化。"
    }

    private var unitLabel: String {
        switch person.trend?.unit {
        case "day": return "按天"
        case "week": return "按周"
        case "month": return "按月"
        case "quarter": return "按季度"
        case "year", "year_all": return "按年"
        default: return "按所选周期分段"
        }
    }

    var body: some View {
        Card(padding: 16) {
            VStack(alignment: .leading, spacing: 11) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text("关系变化").font(TypeScale.section).foregroundStyle(Palette.ink)
                    Text("\(person.trend?.windowLabel ?? person.windowLabel ?? "近 12 个月") · \(unitLabel) · 按所选周期分段")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    Spacer()
                }
                HStack(spacing: 10) {
                    changeStat("关系指数", value: relationCurrentValue,
                               delta: person.changes?.relationDelta)
                    changeStat("互动指数", value: interactionCurrentValue,
                               delta: person.changes?.interactionDelta)
                    changeStat("情绪指数", value: emotionCurrentValue,
                               delta: person.changes?.emotionDelta)
                }
                Text(summary)
                    .font(TypeScale.small)
                    .foregroundStyle(Palette.ink2)
                    .fixedSize(horizontal: false, vertical: true)
                if points.count >= 2 {
                    PersonTrendChart(points: allPoints)
                        .frame(height: 190)
                    HStack(spacing: 14) {
                        legendLine("关系指数", Palette.accentBrand)
                        legendLine("互动指数", Palette.info)
                        legendLine("情绪温度", Palette.honey, dashed: true)
                        Spacer()
                        if let last = points.last {
                            Text("最新：关系 \(MetricFormat.value(last.relationIndex)) · 互动 \(MetricFormat.value(last.interactionIndex))")
                                .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        }
                    }
                } else {
                    HStack(spacing: 8) {
                        Image(systemName: "chart.xyaxis.line").font(.system(size: 18)).foregroundStyle(Palette.ink3)
                        VStack(alignment: .leading, spacing: 2) {
                            Text("数据还不够，暂时画不出变化").font(TypeScale.small).foregroundStyle(Palette.ink2)
                            Text("换一个观察周期，或者等更多聊天记录整理进来后再看。").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        }
                    }
                    .padding(.vertical, 8)
                }
            }
        }
    }

    private func changeStat(_ title: String, value: Double?, delta: Double?) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.system(size: 10.5)).foregroundStyle(Palette.ink3)
            HStack(alignment: .firstTextBaseline, spacing: 4) {
                Text(MetricFormat.value(value))
                    .font(.system(size: 16, weight: .semibold)).foregroundStyle(Palette.ink)
                if let delta {
                    Text(MetricFormat.arrowDelta(delta))
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(MetricFormat.isPositive(delta) ? Palette.success : (MetricFormat.isNegative(delta) ? Palette.danger : Palette.ink3))
                } else if isAllWindow {
                    Text("—").font(.system(size: 10)).foregroundStyle(Palette.ink3)
                } else {
                    Text("较上期 —").font(.system(size: 10)).foregroundStyle(Palette.ink3)
                }
            }
        }
        .padding(.horizontal, 9).padding(.vertical, 7)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2.opacity(0.7)))
    }

    private func legendLine(_ label: String, _ color: Color, dashed: Bool = false) -> some View {
        HStack(spacing: 5) {
            if dashed {
                HStack(spacing: 2) {
                    ForEach(0..<3, id: \.self) { _ in Capsule().fill(color).frame(width: 3, height: 2) }
                }
                .frame(width: 14, alignment: .leading)
            } else {
                Capsule().fill(color).frame(width: 14, height: 2)
            }
            Text(label).font(TypeScale.xs).foregroundStyle(Palette.ink3)
        }
        .accessibilityElement(children: .combine)
    }
}

// MARK: - 来往平衡 (two-sided balance bars)

struct BalanceBarsSection: View {
    let person: PersonDetail

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Text("来往平衡").font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                Text("左侧是你 · 右侧是 TA · 中线各 50%")
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
                Spacer(minLength: 0)
            }
            BalanceBarRow(dimension: "关系",
                          me: person.relationMeToThem ?? 0,
                          ta: person.relationThemToMe ?? 0)
            BalanceBarRow(dimension: "互动",
                          me: person.interactionMeToThem ?? 0,
                          ta: person.interactionThemToMe ?? 0)
        }
        .padding(11)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).fill(Palette.surface2.opacity(0.65)))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous).stroke(Palette.border.opacity(0.8), lineWidth: 1))
        .accessibilityElement(children: .contain)
    }
}

struct BalanceBarRow: View {
    let dimension: String
    let me: Double
    let ta: Double

    private var share: (mePct: Int, taPct: Int, balanced: Bool)? {
        BalanceShare.shares(me: me, ta: ta)
    }

    private var note: String {
        guard let s = share else { return "还没法比较" }
        return BalanceShare.note(mePct: s.mePct, taPct: s.taPct)
    }

    private var a11y: String {
        guard let s = share else { return "\(dimension)：还没有可比较的数据" }
        return "\(dimension)：你 \(s.mePct)%，TA \(s.taPct)%，\(BalanceShare.note(mePct: s.mePct, taPct: s.taPct))"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(dimension).font(TypeScale.xs).foregroundStyle(Palette.ink2).frame(width: 30, alignment: .leading)
                Text(share == nil ? "你 —" : "你 · \(share!.mePct)%")
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(Palette.accentBrand)
                Spacer(minLength: 4)
                Text(share == nil ? "TA —" : "\(share!.taPct)% · TA")
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(Palette.info)
            }
            balanceTrack
            HStack(spacing: 6) {
                Spacer(minLength: 0)
                if share != nil {
                    Text("50% 平衡").font(.system(size: 9.5)).foregroundStyle(Palette.ink3)
                    Text("·").font(.system(size: 9.5)).foregroundStyle(Palette.ink3)
                }
                Text(note).font(.system(size: 10.5, weight: .medium)).foregroundStyle(share == nil ? Palette.ink3 : Palette.ink2)
                Spacer(minLength: 0)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(a11y)
    }

    private var balanceTrack: some View {
        GeometryReader { geo in
            let width = max(0, geo.size.width)
            ZStack(alignment: .leading) {
                Capsule(style: .continuous)
                    .fill(Palette.surface3)
                if let s = share {
                    HStack(spacing: 0) {
                        Rectangle()
                            .fill(Palette.accentBrand)
                            .frame(width: width * CGFloat(s.mePct) / 100.0)
                        Rectangle()
                            .fill(Palette.info)
                            .frame(width: width * CGFloat(s.taPct) / 100.0)
                    }
                }
                Rectangle()
                    .fill(Palette.ink.opacity(share == nil ? 0.22 : 0.5))
                    .frame(width: 1, height: 10)
                    .position(x: width / 2.0, y: geo.size.height / 2.0)
            }
            .clipShape(Capsule(style: .continuous))
            .overlay(Capsule(style: .continuous).stroke(Palette.borderStrong.opacity(0.55), lineWidth: 1))
        }
        .frame(height: 10)
        .animation(nil, value: share?.mePct)
    }
}

// MARK: - AI impression card

struct AIEvidenceList: View {
    let refs: [PersonAIEvidenceRef]
    let onJump: (PersonAIEvidenceRef) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Array(refs.prefix(8).enumerated()), id: \.offset) { _, ref in
                VStack(alignment: .leading, spacing: 3) {
                    Text(ref.quote ?? "")
                        .font(.system(size: 12))
                        .foregroundStyle(Palette.ink)
                        .fixedSize(horizontal: false, vertical: true)
                    HStack(spacing: 6) {
                        Text(peopleEvidenceMetaText(ref))
                            .font(.system(size: 10.5))
                            .foregroundStyle(Palette.ink3)
                        Spacer(minLength: 4)
                        if let mid = ref.messageId, !mid.isEmpty {
                            Button("看原消息") { onJump(ref) }
                                .buttonStyle(.plain)
                                .font(.system(size: 10.5, weight: .medium))
                                .foregroundStyle(Palette.accentInk)
                        }
                    }
                }
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm, style: .continuous).fill(Palette.surface))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm, style: .continuous).stroke(Palette.border, lineWidth: 1))
            }
        }
    }
}

func peopleStoryClean(_ raw: String) -> String {
    var s = raw.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
    if s.contains("\\n") {
        s = s.replacingOccurrences(of: "\\r\\n", with: "\n")
            .replacingOccurrences(of: "\\n", with: "\n")
            .replacingOccurrences(of: "\\r", with: "\n")
    }
    let lines = s.split(separator: "\n", omittingEmptySubsequences: false).map { line -> String in
        var l = String(line).trimmingCharacters(in: .whitespaces)
        l = l.replacingOccurrences(of: #"^\s{0,3}#{1,6}\s*"#, with: "", options: .regularExpression)
        l = l.replacingOccurrences(of: #"^\s*[-*]\s+"#, with: "· ", options: .regularExpression)
        l = l.replacingOccurrences(of: #"\*\*(.+?)\*\*"#, with: "$1", options: .regularExpression)
        l = l.replacingOccurrences(of: #"`([^`]+)`"#, with: "$1", options: .regularExpression)
        return l
    }
    var out = lines.joined(separator: "\n")
    out = out.replacingOccurrences(of: #"\n{3,}"#, with: "\n\n", options: .regularExpression)
    return out.trimmingCharacters(in: .whitespacesAndNewlines)
}

struct PersonStoryCard: View {
    let person: PersonDetail
    let errorText: String?
    let isGenerating: Bool
    let forceEvidence: Bool
    let forceNotes: Bool
    let onGenerate: () -> Void
    let onEdit: () -> Void
    let onConfirm: () -> Void
    let onClear: () -> Void
    let onDismissError: () -> Void
    let onJumpMessage: (PersonAIEvidenceRef) -> Void
    @State private var showEvidence = false
    @State private var showNotes = false

    private var ai: PersonAI? { person.ai }
    private var result: PersonAIResult? { person.ai?.result }
    private var refs: [PersonAIEvidenceRef] { result?.evidenceRefs ?? [] }
    private var chapters: [PersonStoryChapter] {
        (result?.storyChapters ?? []).filter {
            !(($0.text ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty) ||
            !(($0.title ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty) ||
            !(($0.period ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
    }

    private var storyText: String {
        let s = peopleStoryClean(result?.story ?? "")
        if !s.isEmpty { return s }
        let focus = (result?.recentFocus ?? []).filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        return focus.joined(separator: "\n")
    }

    private var isLegacyStory: Bool {
        guard let r = result, !chapters.isEmpty == false else { return false }
        let s = (r.story ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return !s.isEmpty && (r.storyScope ?? "") != "full_history" && person.ai?.edited != true
    }

    var body: some View {
        Card(padding: 16) {
            VStack(alignment: .leading, spacing: 10) {
                headerRow
                Text(result != nil
                     ? "AI 根据按开场、高密度节点与最近片段挑出的关键摘录（不是全文），整理成章节故事（开始 · 各年份/阶段 · 近况）· 仅供记忆参考，可修改"
                     : "AI 尚未整理人物故事 · 生成后按开始 / 每年阶段 / 近况写成有章节的故事（仅供记忆参考，可修改）")
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
                if let errorText, !errorText.isEmpty {
                    InfoBanner(kind: .warning, title: nil, message: errorText,
                               actionTitle: "知道了", action: onDismissError)
                }
                if let result {
                    storyBody(result)
                } else {
                    ungeneratedBody
                }
            }
        }
    }

    private var headerRow: some View {
        HStack(spacing: 8) {
            Text("人物故事").font(TypeScale.section).foregroundStyle(Palette.ink)
            if let ai, ai.result != nil {
                if ai.confirmed == true {
                    TagBadge(text: "已确认", style: .success)
                } else {
                    TagBadge(text: "AI 生成", style: .info)
                }
                if ai.edited == true { TagBadge(text: "你改过", style: .honey) }
                if let model = ai.model, !model.isEmpty, ai.confirmed != true {
                    Text("\(model) · \(peopleAIStatusDate(ai.updatedAt))")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3).lineLimit(1)
                }
            } else {
                TagBadge(text: "未生成", style: .neutral)
            }
            Spacer(minLength: 4)
        }
    }

    private var ungeneratedBody: some View {
        VStack(alignment: .leading, spacing: 9) {
            Text("还没有人物故事。可以让 AI 根据按开场、聊得最密的日子与最近片段挑出的关键摘录（不是全文），按「开始 / 每年阶段 / 近况」写成有章节的故事；关键摘录会发给你配置的 AI 服务，只保存在本机。")
                .font(TypeScale.small).foregroundStyle(Palette.ink2)
                .fixedSize(horizontal: false, vertical: true)
            Button(isGenerating ? "生成中…" : "生成人物故事（基于关键摘录）") { onGenerate() }
                .buttonStyle(PrimaryButtonStyle(size: .small))
                .disabled(isGenerating)
        }
        .padding(.top, 1)
    }

    @ViewBuilder
    private func storyBody(_ r: PersonAIResult) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            if chapters.isEmpty {
                Text(storyText.isEmpty ? "还没有写出故事正文，可以点“编辑”补充。" : storyText)
                    .font(.system(size: 13.5))
                    .foregroundStyle(Palette.ink)
                    .lineSpacing(5)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            } else {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(Array(chapters.enumerated()), id: \.offset) { _, chapter in
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 6) {
                                if let period = chapter.period, !period.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                                    Text(period)
                                        .font(.system(size: 10.5, weight: .semibold))
                                        .foregroundStyle(Palette.accentInk)
                                        .padding(.horizontal, 6)
                                        .frame(height: 20)
                                        .background(Capsule().fill(Palette.accentSoft))
                                }
                                if let title = chapter.title, !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                                    Text(title).font(.system(size: 12.5, weight: .semibold)).foregroundStyle(Palette.ink)
                                }
                            }
                            let cleaned = peopleStoryClean(chapter.text ?? "")
                            if !cleaned.isEmpty {
                                Text(cleaned)
                                    .font(.system(size: 13.5))
                                    .foregroundStyle(Palette.ink)
                                    .lineSpacing(5)
                                    .fixedSize(horizontal: false, vertical: true)
                                    .textSelection(.enabled)
                            }
                        }
                    }
                }
            }
            if isLegacyStory {
                Text("旧缓存故事（可能未覆盖关键片段）· 可点「重新生成」按开场 / 高密度节点 / 近况补充章节")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3)
            }
            compactProfile(r)
            if let focus = r.recentFocus?.filter({ !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }), !focus.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    Text("近况").font(.system(size: 10.5, weight: .medium)).foregroundStyle(Palette.ink3)
                    ForEach(Array(focus.prefix(3).enumerated()), id: \.offset) { _, line in
                        Text("· \(line)").font(TypeScale.small).foregroundStyle(Palette.ink2)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            if let notes = r.notes?.filter({ !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }), !notes.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Button {
                        showNotes.toggle()
                    } label: {
                        HStack(spacing: 4) {
                            Text("相处备忘（\(notes.count)）").font(.system(size: 10.5, weight: .medium)).foregroundStyle(Palette.ink3)
                            Image(systemName: (showNotes || forceNotes) ? "chevron.up" : "chevron.down")
                                .font(.system(size: 8, weight: .semibold)).foregroundStyle(Palette.ink3)
                        }
                    }
                    .buttonStyle(.plain)
                    if showNotes || forceNotes {
                        ForEach(Array(notes.prefix(3).enumerated()), id: \.offset) { _, line in
                            Text("· \(line)").font(TypeScale.small).foregroundStyle(Palette.ink2)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            }
            if !refs.isEmpty {
                Button {
                    showEvidence.toggle()
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "quote.bubble").font(.system(size: 10, weight: .medium))
                        Text(showEvidence || forceEvidence ? "收起依据" : "依据（\(refs.count)）")
                        Image(systemName: showEvidence || forceEvidence ? "chevron.up" : "chevron.down")
                            .font(.system(size: 8, weight: .semibold))
                    }
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(Palette.accentInk)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("人物故事依据")
                if showEvidence || forceEvidence {
                    AIEvidenceList(refs: refs, onJump: onJumpMessage)
                }
            }
            actionRow
        }
    }

    private func compactProfile(_ r: PersonAIResult) -> some View {
        let relType = peopleRelationTypeLabel(r.relationshipType)
        let relLabel = (r.relationshipLabel ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let rel = relLabel.isEmpty ? relType : "\(relType) · \(relLabel)"
        let meCalls = (r.howICallThem ?? []).filter { !$0.isEmpty }.prefix(3).joined(separator: "、")
        let theyCalls = (r.howTheyCallMe ?? []).filter { !$0.isEmpty }.prefix(3).joined(separator: "、")
        return FlowLayout(spacing: 6) {
            profileChip("关系定位", rel)
            profileChip("我叫 TA", meCalls.isEmpty ? "—" : meCalls)
            profileChip("TA 叫我", theyCalls.isEmpty ? "—" : theyCalls)
        }
    }

    private func profileChip(_ label: String, _ value: String) -> some View {
        HStack(spacing: 4) {
            Text(label).font(.system(size: 10)).foregroundStyle(Palette.ink3)
            Text(value).font(.system(size: 11, weight: .medium)).foregroundStyle(Palette.ink).lineLimit(1)
        }
        .padding(.horizontal, 7)
        .frame(height: 24)
        .background(Capsule().fill(Palette.surface2.opacity(0.75)))
        .overlay(Capsule().stroke(Palette.border.opacity(0.75), lineWidth: 1))
    }

    private var actionRow: some View {
        HStack(spacing: 7) {
            if ai?.confirmed != true {
                Button(isGenerating ? "生成中…" : "确认无误") { onConfirm() }
                    .buttonStyle(SoftButtonStyle(size: .small))
                    .disabled(isGenerating)
            } else {
                Label("已确认", systemImage: "checkmark.seal.fill")
                    .font(TypeScale.xs).foregroundStyle(Palette.success)
            }
            Button("编辑") { onEdit() }
                .buttonStyle(GhostButtonStyle(size: .small))
            Button(isGenerating ? "生成中…" : "重新生成") { onGenerate() }
                .buttonStyle(GhostButtonStyle(size: .small))
                .disabled(isGenerating)
            Spacer(minLength: 2)
            Button("清空 AI 故事") { onClear() }
                .buttonStyle(.plain)
                .font(TypeScale.xs).foregroundStyle(Palette.danger)
                .accessibilityLabel("清空 AI 故事")
        }
        .padding(.top, 2)
    }
}

// MARK: - AI send confirmation / privacy preview

struct AIPreviewBody: View {
    let preview: PeopleAIPreviewResponse
    let redactionEnabled: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(preview.systemSummary ?? "系统提示（摘要）：只根据按开场/高密度节点/最近片段挑出的关键摘录（不是全文）与人物元数据输出 JSON。")
                .font(.system(size: 10.5)).foregroundStyle(Palette.ink3)
                .fixedSize(horizontal: false, vertical: true)
            Text("实际将发送内容（只读预览，本地生成，未发起网络请求）")
                .font(.system(size: 10.5, weight: .semibold)).foregroundStyle(Palette.ink2)
            ScrollView {
                Text(preview.prompt ?? "")
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(Palette.ink)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(8)
            }
            .frame(maxHeight: 260)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2.opacity(0.7)))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
            Text(redactionEnabled
                 ? "预览中已是脱敏后的文本：手机号/证件号/卡号/邮箱/wxid 等已替换为占位符；不会发送聊天全文。"
                 : "当前已关闭脱敏（仅本机/内网模型可能跳过）：预览中会看到原始敏感数字/账号。")
                .font(TypeScale.xs).foregroundStyle(redactionEnabled ? Palette.ink3 : Palette.warning)
        }
    }
}

struct AIPreviewSheet: View {
    let preview: PeopleAIPreviewResponse?
    @Binding var isPresented: Bool

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                VStack(alignment: .leading, spacing: 1) {
                    Text("将发送的摘录").font(TypeScale.section).foregroundStyle(Palette.ink)
                    Text(preview?.title.map { "示例人物：\($0)" } ?? "").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                Spacer()
                Button("关闭") { isPresented = false }.buttonStyle(GhostButtonStyle(size: .small))
            }
            .padding(.horizontal, 18).frame(height: 52)
            .overlay(alignment: .bottom) { Rectangle().fill(Palette.border).frame(height: 1) }
            ScrollView {
                if let p = preview {
                    AIPreviewBody(preview: p, redactionEnabled: p.redactionEnabled == true)
                        .padding(18)
                } else {
                    Text("还没有可预览的内容").font(TypeScale.small).foregroundStyle(Palette.ink3).padding(24)
                }
            }
        }
        .frame(width: 720, height: 560)
        .background(Palette.bg)
    }
}

struct AIStorySendSheet: View {
    @ObservedObject var model: PeopleModel
    let person: PersonDetail
    let force: Bool
    @Environment(\.dismiss) private var dismiss
    @AppStorage(AIPrivacy.redactKey) private var redactSensitive = true
    @AppStorage(AIPrivacy.remoteLimitKey) private var remoteLimit = AIPrivacy.defaultRemoteLimit
    @AppStorage(AIPrivacy.egressKey) private var egressRedact = true

    @State private var preview: PeopleAIPreviewResponse?
    @State private var loading = true
    @State private var loadError: String?
    @State private var showPrompt = false
    @State private var sending = false
    @State private var sendError: String?

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(force && person.ai?.result != nil ? "重新生成人物故事前，先确认发送内容" : "生成人物故事前，先确认发送内容")
                        .font(TypeScale.section).foregroundStyle(Palette.ink)
                    Text("确认前不会发起 AI 请求；这一步只在本机生成预览。")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                Spacer()
                Button("取消") { dismiss() }.buttonStyle(GhostButtonStyle(size: .small))
            }
            .padding(.horizontal, 18).frame(height: 58)
            .overlay(alignment: .bottom) { Rectangle().fill(Palette.border).frame(height: 1) }
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    if loading {
                        HStack(spacing: 8) {
                            ProgressView().controlSize(.small)
                            Text("正在本地准备将发送的摘录…").font(TypeScale.small).foregroundStyle(Palette.ink3)
                        }
                    }
                    if let loadError, !loadError.isEmpty {
                        InfoBanner(kind: .danger, title: nil, message: loadError)
                        Button("重试") { Task { await loadPreview() } }.buttonStyle(GhostButtonStyle(size: .small))
                    }
                    if let sendError, !sendError.isEmpty {
                        InfoBanner(kind: .danger, title: nil, message: sendError)
                    }
                    if let p = preview {
                        privacyCard(p)
                        promptDisclosure(p)
                    }
                }
                .padding(18)
            }
            Divider().overlay(Palette.border)
            HStack(spacing: 8) {
                Text(preview.map { p in
                    "不会发送聊天全文；只发送按开场、聊得最密的日子、最近片段挑出的约 \(p.sampleChars ?? 0) 字关键摘录（最多约 \(p.maxExcerptChars ?? 0) 字）和少量统计；不上传完整数据库/图片/语音/文件/密钥。"
                } ?? "不会发送聊天全文；只发送按规则挑出的关键摘录和少量统计；不上传完整数据库/图片/语音/文件/密钥。")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3).lineLimit(3)
                Spacer()
                Button("取消") { dismiss() }.buttonStyle(GhostButtonStyle(size: .small))
                Button(sending ? "生成中…" : (force && person.ai?.result != nil ? "确认重新生成" : "确认并发送")) {
                    Task { await send() }
                }
                .buttonStyle(PrimaryButtonStyle(size: .small))
                .disabled(loading || sending || preview == nil)
                .accessibilityLabel("确认并发送人物故事请求")
            }
            .padding(.horizontal, 18).frame(height: 56)
        }
        .frame(width: 740, height: 680)
        .background(Palette.bg)
        .task { await loadPreview() }
        .onChange(of: redactSensitive) { _, _ in Task { await loadPreview() } }
        .onChange(of: remoteLimit) { _, _ in Task { await loadPreview() } }
        .onChange(of: egressRedact) { _, _ in Task { await loadPreview() } }
    }

    private func privacyCard(_ p: PeopleAIPreviewResponse) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 6) {
                TagBadge(text: p.isLocal == true ? "本机模型 · 数据不出本机" : "远程模型", style: p.isLocal == true ? .success : .info)
                Text(p.profileDisplay ?? "\(p.profileName ?? "AI 模型") · \(p.model ?? "—") · \(p.host ?? "—") · \(p.modeLabel ?? "远程")")
                    .font(TypeScale.smallMedium).foregroundStyle(Palette.ink).lineLimit(2)
            }
            Text("将从你们全部聊天里按开场、高密度节点与最近片段挑出约 \(p.sampleChars ?? 0) 字关键摘录（最多约 \(p.maxExcerptChars ?? 0) 字）和少量统计；不会发送聊天全文，也不会上传完整聊天数据库、图片、语音、文件、密钥。")
                .font(TypeScale.small).foregroundStyle(Palette.ink2).fixedSize(horizontal: false, vertical: true)
            if let notice = p.notice, !notice.isEmpty {
                Text(notice).font(TypeScale.xs).foregroundStyle(p.isLocal == true ? Palette.success : Palette.ink3)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Text("提示词总计约 \(p.promptChars ?? 0) 字 · 抽样 \(p.sampledMessages ?? 0) 条消息 · 历史年份 \(p.historyYears?.joined(separator: "、") ?? "—")")
                .font(TypeScale.xs).foregroundStyle(Palette.ink3)
            Toggle(isOn: $redactSensitive) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("发送前脱敏敏感数字").font(TypeScale.small).foregroundStyle(Palette.ink)
                    Text(redactSensitive ? "已开启：手机号/证件号/卡号/邮箱/长账号会显示为占位符" : "已关闭：将发送原始敏感数字/账号")
                        .font(TypeScale.xs).foregroundStyle(redactSensitive ? Palette.ink3 : Palette.warning)
                }
            }
            .toggleStyle(.switch).controlSize(.small).tint(Palette.accent)
            .accessibilityLabel("发送前脱敏敏感数字")
            Text("规则边界：不自动改变姓名、地址或聊天语义；出境脱敏：\(egressRedact ? "已开启（远程请求先过全局过滤器）" : "已关闭（不建议）")。")
                .font(TypeScale.xs).foregroundStyle(Palette.ink3)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusLg).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg).stroke(Palette.border, lineWidth: 1))
    }

    private func promptDisclosure(_ p: PeopleAIPreviewResponse) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Button(showPrompt ? "收起将发送的摘录" : "查看将发送的摘录") {
                showPrompt.toggle()
            }
            .buttonStyle(SoftButtonStyle(size: .small))
            .accessibilityLabel("查看将发送的摘录")
            if showPrompt {
                AIPreviewBody(preview: p, redactionEnabled: p.redactionEnabled == true)
            }
        }
    }

    private func loadPreview() async {
        loading = true
        loadError = nil
        sendError = nil
        do {
            let res = try await model.previewAI(id: person.id, redactSensitive: redactSensitive, remoteLimit: remoteLimit, egressRedact: egressRedact)
            if res.ok == true {
                preview = res
            } else {
                preview = nil
                loadError = res.message ?? "还不能预览将发送内容，请稍后再试。"
            }
        } catch {
            preview = nil
            loadError = ((error as? APIError)?.detail) ?? "预览没准备好，请稍后再试。"
        }
        loading = false
    }

    private func send() async {
        guard preview != nil else { return }
        sending = true
        sendError = nil
        let ok = await model.generateAI(force: force, redactSensitive: redactSensitive, remoteLimit: remoteLimit, egressRedact: egressRedact)
        sending = false
        if ok {
            dismiss()
        } else {
            sendError = model.aiError ?? "人物故事没写成，请稍后再试。"
        }
    }
}

// MARK: - Tags (formal user tags + AI suggestions needing confirmation)

struct TagsSectionView: View {
    @ObservedObject var model: PeopleModel
    let person: PersonDetail
    @State private var newTag = ""

    private var formalTags: [String] {
        var out: [String] = []
        for raw in person.tags ?? [] {
            let tag = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if tag.isEmpty || out.contains(tag) { continue }
            out.append(tag)
        }
        return out
    }

    private var suggestedTags: [String] {
        let formal = Set(formalTags)
        return (person.ai?.result?.suggestedTags ?? []).filter { !$0.isEmpty && !formal.contains($0) }
    }

    var body: some View {
        Card(padding: 15) {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("标签").font(TypeScale.section).foregroundStyle(Palette.ink)
                    Text("你自己添加的标签会直接保存；AI 建议需要你确认")
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                    Spacer(minLength: 0)
                }
                if formalTags.isEmpty {
                    Text("还没有标签。可以添加例如「老同学」「摄影」这样的标签，方便以后筛选。")
                        .font(TypeScale.small)
                        .foregroundStyle(Palette.ink3)
                } else {
                    FlowLayout(spacing: 6) {
                        ForEach(formalTags, id: \.self) { tag in
                            HStack(spacing: 4) {
                                Text(tag).font(.system(size: 11.5, weight: .medium))
                                Button {
                                    Task { await model.saveTags(formalTags.filter { $0 != tag }) }
                                } label: {
                                    Image(systemName: "xmark").font(.system(size: 8, weight: .bold))
                                }
                                .buttonStyle(.plain)
                                .accessibilityLabel("删除标签 \(tag)")
                            }
                            .foregroundStyle(Palette.accentInk)
                            .padding(.horizontal, 8)
                            .frame(height: 24)
                            .background(Capsule().fill(Palette.accentSoft))
                            .overlay(Capsule().stroke(Palette.accentLine, lineWidth: 1))
                        }
                    }
                }
                if !suggestedTags.isEmpty {
                    HStack(alignment: .center, spacing: 6) {
                        Text("AI 建议：").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        FlowLayout(spacing: 6) {
                            ForEach(suggestedTags, id: \.self) { tag in
                                HStack(spacing: 3) {
                                    Text(tag).font(.system(size: 11.5, weight: .medium))
                                    Button {
                                        Task { _ = await model.respondSuggestedTag(tag, accept: true) }
                                    } label: {
                                        Image(systemName: "checkmark").font(.system(size: 9, weight: .bold)).frame(width: 18, height: 18)
                                    }
                                    .buttonStyle(.plain)
                                    .help("接受这个标签")
                                    .accessibilityLabel("接受 AI 建议标签 \(tag)")
                                    Button {
                                        Task { _ = await model.respondSuggestedTag(tag, accept: false) }
                                    } label: {
                                        Image(systemName: "xmark").font(.system(size: 9, weight: .bold)).frame(width: 18, height: 18)
                                    }
                                    .buttonStyle(.plain)
                                    .help("忽略这个建议")
                                    .accessibilityLabel("忽略 AI 建议标签 \(tag)")
                                }
                                .foregroundStyle(Palette.info)
                                .padding(.horizontal, 7)
                                .frame(height: 24)
                                .background(Capsule().fill(Palette.infoSoft))
                                .overlay(Capsule().stroke(Palette.info.opacity(0.35), lineWidth: 1))
                            }
                        }
                    }
                }
                HStack(spacing: 6) {
                    TextField("添加标签，例如：老同学、摄影", text: $newTag)
                        .textFieldStyle(.plain)
                        .font(TypeScale.small)
                        .foregroundStyle(Palette.ink)
                        .padding(.horizontal, 9)
                        .frame(height: 30)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                        .onSubmit { addTag() }
                    Button("添加") { addTag() }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .disabled(newTag.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
        }
    }

    private func addTag() {
        let tag = newTag.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !tag.isEmpty else { return }
        var next = formalTags
        if !next.contains(tag) { next.append(tag) }
        newTag = ""
        Task { await model.saveTags(next) }
    }
}

// MARK: - About (facts)

func peopleGroupCategory(_ name: String) -> String {
    let s = name.lowercased()
    let workWords = ["工作", "项目", "公司", "客户", "部门", "业务", "团队", "会议", "同事", "老板", "领导", "合作", "运营", "销售", "技术", "发布", "推广"]
    let familyWords = ["家族", "家人", "亲人", "爸爸", "妈妈", "父母", "孩子", "宝宝", "亲戚", "长辈", "家庭", "亲子"]
    let hobbyWords = ["摄影", "运动", "健身", "跑步", "旅行", "旅游", "美食", "读书", "音乐", "游戏", "宠物", "爬山", "骑行", "球", "车友", "俱乐部", "兴趣", "户外", "露营", "电影"]
    if workWords.contains(where: { s.contains($0) }) { return "工作" }
    if familyWords.contains(where: { s.contains($0) }) { return "家人" }
    if hobbyWords.contains(where: { s.contains($0) }) { return "兴趣" }
    return "其他"
}

struct AboutPersonCard: View {
    let person: PersonDetail
    let onOpenGroup: (PersonGroupRef) -> Void
    let onAllChats: () -> Void
    @ObservedObject private var dbg = DebugBus.shared
    @State private var showAllGroups = false

    private var aliasText: String {
        var out: [String] = []
        let selfTitle = person.title
        for a in person.aliases ?? [] {
            let s = (a.alias ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if s.isEmpty || s == selfTitle || s.lowercased().hasPrefix("wxid_") { continue }
            if !out.contains(s) { out.append(s) }
        }
        return out.isEmpty ? "" : out.prefix(4).joined(separator: "、")
    }

    private var birthdayText: String {
        for (key, val) in person.fields ?? [:] {
            if key.contains("生日") || key.contains("出生") {
                let joined = val.lines.joined(separator: " ")
                if let t = Self.formatBirthday(joined) { return t }
            }
            for line in val.lines {
                if line.contains("生日") {
                    if let t = Self.formatBirthday(line) { return t }
                }
            }
        }
        if let t = Self.formatBirthday(person.summary ?? "") { return t }
        return ""
    }

    static func formatBirthday(_ raw: String) -> String? {
        let patterns = ["(\\d{4})[-/.年](\\d{1,2})[-/.月](\\d{1,2})日?", "生日[^0-9]{0,4}(\\d{1,2})月(\\d{1,2})日"]
        if let re = try? NSRegularExpression(pattern: patterns[0]),
           let m = re.firstMatch(in: raw, range: NSRange(raw.startIndex..., in: raw)) {
            if m.numberOfRanges >= 4, let mr = Range(m.range(at: 1), in: raw), let mo = Range(m.range(at: 2), in: raw), let d = Range(m.range(at: 3), in: raw),
               let month = Int(raw[mo]), let day = Int(raw[d]) {
                let year = raw[mr]
                return "\(year) 年 \(month) 月 \(day) 日"
            }
        }
        if let re = try? NSRegularExpression(pattern: patterns[1]),
           let m = re.firstMatch(in: raw, range: NSRange(raw.startIndex..., in: raw)) {
            if m.numberOfRanges >= 3, let mo = Range(m.range(at: 1), in: raw), let d = Range(m.range(at: 2), in: raw),
               let month = Int(raw[mo]), let day = Int(raw[d]) {
                return "\(month) 月 \(day) 日"
            }
        }
        return nil
    }

    private var noteText: String {
        person.summary?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }

    private var personalityText: String {
        var out: [String] = []
        for (key, val) in person.fields ?? [:] {
            if key.contains("性格") || key.contains("个性") || key.contains("特点") {
                for line in val.lines where !line.isEmpty { out.append(line) }
            }
        }
        return out.prefix(2).joined(separator: "；")
    }

    private var groups: [PersonGroupRef] { person.groups ?? [] }

    private var groupedCounts: [(String, Int)] {
        let cats = ["工作", "家人", "兴趣", "其他"]
        var counts: [String: Int] = [:]
        for g in groups {
            let name = (g.groupName ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let cat = peopleGroupCategory(name.isEmpty ? (g.chatId ?? "") : name)
            counts[cat, default: 0] += 1
        }
        return cats.compactMap { c in
            let n = counts[c] ?? 0
            return n > 0 ? (c, n) : nil
        }
    }

    private var infoRows: [(String, String)] {
        var rows: [(String, String)] = []
        if !aliasText.isEmpty { rows.append(("别名 / 外号", aliasText)) }
        if !birthdayText.isEmpty { rows.append(("生日", birthdayText)) }
        if !personalityText.isEmpty { rows.append(("性格关键词", personalityText)) }
        if !noteText.isEmpty { rows.append(("手写备注", noteText)) }
        return rows
    }

    var body: some View {
        Card(padding: 15) {
            VStack(alignment: .leading, spacing: 10) {
                Text("关于 TA").font(TypeScale.section).foregroundStyle(Palette.ink)
                if infoRows.isEmpty && groups.isEmpty {
                    Text("还可以补充：生日、外号、性格关键词…")
                        .font(TypeScale.small).foregroundStyle(Palette.ink3)
                } else if infoRows.isEmpty {
                    Text("还可以补充：生日、外号、性格关键词…")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                } else {
                    VStack(alignment: .leading, spacing: 7) {
                        ForEach(Array(infoRows.enumerated()), id: \.offset) { _, row in
                            aboutRow(row.0, row.1)
                        }
                    }
                }
                if !groups.isEmpty {
                    VStack(alignment: .leading, spacing: 7) {
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Text("共同群聊").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                            Text("\(groups.count) 个").font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                            Text(groupedCounts.map { "\($0.0) \($0.1)" }.joined(separator: " · "))
                                .font(TypeScale.xs).foregroundStyle(Palette.ink3).lineLimit(1)
                            Spacer(minLength: 0)
                        }
                        FlowLayout(spacing: 6) {
                            ForEach(groups.prefix(3)) { group in
                                Button { onOpenGroup(group) } label: {
                                    HStack(spacing: 4) {
                                        Image(systemName: "person.3").font(.system(size: 9.5))
                                        Text(groupTitle(group)).lineLimit(1)
                                    }
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(Palette.ink2)
                                    .padding(.horizontal, 8)
                                    .frame(height: 24)
                                    .background(Capsule().fill(Palette.surface2))
                                    .overlay(Capsule().stroke(Palette.border, lineWidth: 1))
                                }
                                .buttonStyle(.plain)
                                .help("查看群聊 \(groupTitle(group))")
                            }
                            if groups.count > 3 {
                                Button {
                                    showAllGroups = true
                                } label: {
                                    Text("查看全部 \(groups.count) 个")
                                        .font(.system(size: 11.5, weight: .medium))
                                        .foregroundStyle(Palette.accentInk)
                                        .padding(.horizontal, 8)
                                        .frame(height: 24)
                                        .background(Capsule().fill(Palette.accentSoft))
                                        .overlay(Capsule().stroke(Palette.accentLine, lineWidth: 1))
                                }
                                .buttonStyle(.plain)
                                .accessibilityLabel("查看全部 \(groups.count) 个共同群聊")
                            }
                        }
                    }
                }
                HStack {
                    Button(action: onAllChats) {
                        HStack(spacing: 4) {
                            Text("看和 TA 的全部聊天")
                            Image(systemName: "arrow.right").font(.system(size: 9.5, weight: .semibold))
                        }
                        .font(TypeScale.small).foregroundStyle(Palette.accentInk)
                    }
                    .buttonStyle(.plain)
                    Spacer()
                }
            }
        }
        .onAppear {
            showAllGroups = dbg.peopleShowAllGroups
        }
        .onChange(of: dbg.peopleShowAllGroups) { _, value in
            showAllGroups = value
        }
        .onChange(of: dbg.revision) { _, _ in
            showAllGroups = dbg.peopleShowAllGroups
        }
        .sheet(isPresented: $showAllGroups) {
            AllGroupsSheet(groups: groups, onOpen: { group in
                showAllGroups = false
                onOpenGroup(group)
            })
        }
    }

    private func aboutRow(_ label: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(label).font(TypeScale.xs).foregroundStyle(Palette.ink3).frame(width: 72, alignment: .leading)
            Text(value).font(TypeScale.small).foregroundStyle(Palette.ink).lineLimit(2)
            Spacer(minLength: 0)
        }
    }

    private func groupTitle(_ g: PersonGroupRef) -> String {
        let name = (g.groupName ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return name.isEmpty ? (g.chatId ?? "群聊") : name
    }
}

struct AllGroupsSheet: View {
    let groups: [PersonGroupRef]
    let onOpen: (PersonGroupRef) -> Void
    @Environment(\.dismiss) private var dismiss

    private var categorized: [(String, [PersonGroupRef])] {
        var map: [String: [PersonGroupRef]] = [:]
        for g in groups {
            let name = (g.groupName ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let cat = peopleGroupCategory(name.isEmpty ? (g.chatId ?? "") : name)
            map[cat, default: []].append(g)
        }
        return ["工作", "家人", "兴趣", "其他"].compactMap { c in
            guard let arr = map[c], !arr.isEmpty else { return nil }
            return (c, arr.sorted { ($0.msgCount ?? 0) > ($1.msgCount ?? 0) })
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("共同群聊（\(groups.count) 个）").font(TypeScale.section).foregroundStyle(Palette.ink)
                Spacer()
                Button("关闭") { dismiss() }.buttonStyle(GhostButtonStyle(size: .small))
            }
            .padding(.horizontal, 18).frame(height: 52)
            .overlay(alignment: .bottom) { Rectangle().fill(Palette.border).frame(height: 1) }
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    ForEach(categorized, id: \.0) { group in
                        VStack(alignment: .leading, spacing: 6) {
                            HStack(spacing: 6) {
                                Text(group.0).font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                                Text("\(group.1.count) 个").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                                Spacer()
                            }
                            VStack(spacing: 4) {
                                ForEach(group.1) { g in
                                    Button {
                                        onOpen(g)
                                    } label: {
                                        HStack(spacing: 8) {
                                            Image(systemName: "person.3").font(.system(size: 11)).foregroundStyle(Palette.ink3)
                                            Text(name(g)).font(TypeScale.small).foregroundStyle(Palette.ink).lineLimit(1)
                                            Spacer()
                                            Text("\(g.msgCount ?? 0) 条消息").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                                        }
                                        .padding(.horizontal, 9).frame(height: 32)
                                        .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
                                        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                                        .contentShape(Rectangle())
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                        }
                    }
                }
                .padding(18)
            }
        }
        .frame(width: 450, height: 480)
        .background(Palette.bg)
    }

    private func name(_ g: PersonGroupRef) -> String {
        let n = (g.groupName ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return n.isEmpty ? (g.chatId ?? "群聊") : n
    }
}

struct TechDetailsCard: View {
    let person: PersonDetail
    @Binding var expanded: Bool

    var body: some View {
        Card(padding: 14) {
            VStack(alignment: .leading, spacing: 9) {
                Button {
                    expanded.toggle()
                } label: {
                    HStack(spacing: 6) {
                        Text("口径与公式（技术详情）").font(TypeScale.smallMedium).foregroundStyle(Palette.ink2)
                        Spacer()
                        Image(systemName: expanded ? "chevron.up" : "chevron.down")
                            .font(.system(size: 9, weight: .semibold)).foregroundStyle(Palette.ink3)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                if expanded {
                    LazyVGrid(columns: [GridItem(.flexible(), spacing: 12), GridItem(.flexible(), spacing: 12)], alignment: .leading, spacing: 5) {
                        techRow("relation_index", person.relationIndex)
                        techRow("interaction_index", person.interactionIndex)
                        techRow("contact_index", person.contactIndex)
                        techRow("emotion_index", person.emotionIndex)
                        techRow("negative_index", person.negativeIndex)
                        techRow("continuity_factor", person.continuityFactor)
                        techRow("reciprocity", person.reciprocity)
                        techRow("inactive_days", person.inactiveDays)
                        techRow("active_months", person.activeMonths.map { Double($0) })
                        techRow("effective_private", person.effectivePrivate)
                        techRow("total_interaction", person.totalInteraction)
                    }
                    Text("以上为当前口径下的原始数值与系数；首屏指标已按样本量校准后展示。")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
            }
        }
    }

    private func techRow(_ label: String, _ value: Double?) -> some View {
        HStack {
            Text(label).font(TypeScale.monoSmall).foregroundStyle(Palette.ink3)
            Spacer(minLength: 4)
            Text(value.map { String(format: "%.2f", $0) } ?? "—")
                .font(TypeScale.monoSmall).foregroundStyle(Palette.ink2)
        }
    }
}

// MARK: - Quick note / AI edit sheets

struct QuickNoteSheet: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: PeopleModel
    let person: PersonDetail
    @Binding var isPresented: Bool
    @State private var note: String
    @State private var saving = false
    @State private var errorText: String?

    init(model: PeopleModel, person: PersonDetail, isPresented: Binding<Bool>) {
        self.model = model
        self.person = person
        self._isPresented = isPresented
        self._note = State(initialValue: person.summary ?? "")
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("添加备注 · \(person.title)").font(TypeScale.section).foregroundStyle(Palette.ink)
                Spacer()
                Button("取消") { isPresented = false }.buttonStyle(GhostButtonStyle(size: .small))
                Button(saving ? "保存中…" : "保存备注") { save() }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                    .disabled(saving)
            }
            .padding(.horizontal, 18)
            .frame(height: 52)
            .overlay(alignment: .bottom) { Rectangle().fill(Palette.border).frame(height: 1) }
            VStack(alignment: .leading, spacing: 8) {
                Text("只保存在这台 Mac 的人物库，显示在人物头部和「关于 TA」。")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                if let errorText, !errorText.isEmpty {
                    InfoBanner(kind: .danger, title: nil, message: errorText)
                }
                TextEditor(text: $note)
                    .font(TypeScale.small)
                    .foregroundStyle(Palette.ink)
                    .frame(height: 110)
                    .padding(6)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                Text("\(note.count) 字").font(TypeScale.xs).foregroundStyle(Palette.ink3)
            }
            .padding(18)
        }
        .frame(width: 480, height: 300)
        .background(Palette.bg)
    }

    private func save() {
        saving = true
        errorText = nil
        let text = note.trimmingCharacters(in: .whitespacesAndNewlines)
        Task {
            let ok = await model.savePerson(["id": person.id, "summary": text])
            saving = false
            if ok {
                isPresented = false
                app.toast("备注已保存", style: .ok)
            } else {
                errorText = model.toastMessage ?? "没有保存成功，请稍后再试"
                model.toastMessage = nil
            }
        }
    }
}

struct EditAIImpressionSheet: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: PeopleModel
    let person: PersonDetail
    @Binding var isPresented: Bool

    @State private var relationType: String
    @State private var relationLabel: String
    @State private var howICallThem: String
    @State private var howTheyCallMe: String
    @State private var recentFocus: String
    @State private var notes: String
    @State private var story: String
    @State private var saving = false
    @State private var errorText: String?

    private let relationTypes: [(String, String)] = [
        ("family", "家人"), ("partner", "伴侣"), ("friend", "朋友"), ("colleague", "同事"),
        ("client", "客户"), ("service", "服务"), ("acquaintance", "认识的人"), ("other", "其他"),
    ]

    init(model: PeopleModel, person: PersonDetail, isPresented: Binding<Bool>) {
        self.model = model
        self.person = person
        self._isPresented = isPresented
        let r = person.ai?.result
        let rt = r?.relationshipType ?? "other"
        self._relationType = State(initialValue: rt == "work" || rt == "old" ? "colleague" : rt)
        self._relationLabel = State(initialValue: r?.relationshipLabel ?? "")
        self._howICallThem = State(initialValue: (r?.howICallThem ?? []).joined(separator: "，"))
        self._howTheyCallMe = State(initialValue: (r?.howTheyCallMe ?? []).joined(separator: "，"))
        self._recentFocus = State(initialValue: (r?.recentFocus ?? []).joined(separator: "\n"))
        self._notes = State(initialValue: (r?.notes ?? []).joined(separator: "\n"))
        self._story = State(initialValue: r?.story ?? "")
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("编辑人物故事 · \(person.title)").font(TypeScale.section).foregroundStyle(Palette.ink)
                Spacer()
                Button("取消") { isPresented = false }.buttonStyle(GhostButtonStyle(size: .small))
                Button(saving ? "保存中…" : "保存修改") { save() }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                    .disabled(saving)
            }
            .padding(.horizontal, 18)
            .frame(height: 52)
            .overlay(alignment: .bottom) { Rectangle().fill(Palette.border).frame(height: 1) }
            ScrollView {
                VStack(alignment: .leading, spacing: 11) {
                    Text("人工修改会覆盖 AI 生成的内容并标为「你改过」；以后重新生成人物故事时仍会保留这些修改，除非你清空人物故事。")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        .fixedSize(horizontal: false, vertical: true)
                    if let errorText, !errorText.isEmpty {
                        InfoBanner(kind: .danger, title: nil, message: errorText)
                    }
                    HStack(spacing: 12) {
                        fieldBox("关系类型") {
                            Picker("关系类型", selection: $relationType) {
                                ForEach(relationTypes, id: \.0) { t in Text(t.1).tag(t.0) }
                            }
                            .labelsHidden().pickerStyle(.menu).accessibilityLabel("关系类型")
                        }
                        fieldBox("关系定位（≤12 字）") {
                            textField("例如：老同学", text: $relationLabel)
                        }
                    }
                    HStack(spacing: 12) {
                        fieldBox("我叫 TA（逗号分隔）") { textField("最多 3 个", text: $howICallThem) }
                        fieldBox("TA 叫我（逗号分隔）") { textField("最多 3 个", text: $howTheyCallMe) }
                    }
                    fieldBox("人物故事（包含开始 / 每年阶段 / 近况，保留章节标题与空行分段）") {
                        textEditor($story, height: 220)
                    }
                    fieldBox("近况（每行一条，最多 3 条）") {
                        textEditor($recentFocus, height: 62)
                    }
                    fieldBox("相处备忘（每行一条，最多 3 条）") {
                        textEditor($notes, height: 62)
                    }
                }
                .padding(18)
            }
        }
        .frame(width: 620, height: 560)
        .background(Palette.bg)
    }

    private func textField(_ placeholder: String, text: Binding<String>) -> some View {
        TextField(placeholder, text: text)
            .textFieldStyle(.plain)
            .font(TypeScale.small)
            .foregroundStyle(Palette.ink)
            .padding(.horizontal, 9)
            .frame(height: 30)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
    }

    private func textEditor(_ text: Binding<String>, height: CGFloat) -> some View {
        TextEditor(text: text)
            .font(TypeScale.small)
            .foregroundStyle(Palette.ink)
            .frame(height: height)
            .padding(5)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
    }

    private func fieldBox<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(TypeScale.xs).foregroundStyle(Palette.ink2)
            content()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func splitList(_ raw: String, separators: String) -> [String] {
        raw.components(separatedBy: CharacterSet(charactersIn: separators))
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }

    private func save() {
        let label = String(relationLabel.trimmingCharacters(in: .whitespacesAndNewlines).prefix(12))
        let fields: [String: Any] = [
            "relationship_type": relationType,
            "relationship_label": label,
            "how_i_call_them": Array(splitList(howICallThem, separators: ",，、").prefix(3)),
            "how_they_call_me": Array(splitList(howTheyCallMe, separators: ",，、").prefix(3)),
            "recent_focus": Array(splitList(recentFocus, separators: "\n").prefix(3)),
            "notes": Array(splitList(notes, separators: "\n").prefix(3)),
            "story": story.trimmingCharacters(in: .whitespacesAndNewlines),
        ]
        saving = true
        errorText = nil
        Task {
            let ok = await model.editAI(fields)
            saving = false
            if ok {
                isPresented = false
                app.toast("人物故事已更新", style: .ok)
            } else {
                errorText = model.aiError ?? "没有保存成功，请稍后再试"
            }
        }
    }
}

struct PersonSection<Content: View>: View {
    let title: String
    var subtitle: String = ""
    @ViewBuilder let content: () -> Content

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(title).font(TypeScale.section).foregroundStyle(Palette.ink)
                if !subtitle.isEmpty {
                    Text(subtitle).font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                Spacer(minLength: 0)
            }
            content()
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).stroke(Palette.border, lineWidth: 1))
        .shadow(color: Palette.shadowSm, radius: 3, x: 0, y: 1)
    }
}

struct PersonAvatar: View {
    let title: String
    let color: Color
    let size: CGFloat

    init(person: PersonDetail, size: CGFloat) {
        self.title = person.title
        self.color = Color(hexString: person.effectiveAffiliationColor ?? person.affiliationColor) ?? categoryColor(person.relationType)
        self.size = size
    }

    init(summary: PersonSummary, size: CGFloat) {
        self.title = summary.title
        self.color = Color(hexString: summary.affiliationColor) ?? categoryColor(summary.relationType)
        self.size = size
    }

    var body: some View {
        ZStack {
            Circle().fill(color)
            Text(avatarInitial(title))
                .font(.system(size: size * 0.42, weight: .semibold))
                .foregroundStyle(.white)
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }

    private func avatarInitial(_ name: String) -> String {
        let s = name.replacingOccurrences(of: "\\s+", with: "", options: .regularExpression)
        guard let first = s.first else { return "?" }
        if first.isASCII && first.isLetter { return String(first).uppercased() }
        return String(first)
    }
}

func affiliationColor(_ p: PersonSummary) -> Color {
    Color(hexString: p.affiliationColor) ?? categoryColor(p.relationType)
}

func categoryColor(_ key: String?) -> Color {
    switch key {
    case "self": return Color(hexString: "#3B6FE0") ?? Palette.accentBrand
    case "partner": return Color(hexString: "#D1495B") ?? Palette.accentBrand
    case "family": return Color(hexString: "#C9862C") ?? Palette.accentBrand
    case "daughter": return Color(hexString: "#B99A1C") ?? Palette.accentBrand
    case "friend": return Color(hexString: "#2B9277") ?? Palette.accentBrand
    case "work": return Color(hexString: "#357FC2") ?? Palette.accentBrand
    case "old": return Color(hexString: "#7A5CC7") ?? Palette.accentBrand
    default: return Color(hexString: "#8592A3") ?? Palette.ink3
    }
}

extension Color {
    init?(hexString: String?) {
        guard let raw = hexString?.trimmingCharacters(in: .whitespacesAndNewlines) else { return nil }
        let s = raw.replacingOccurrences(of: "#", with: "")
        guard s.count == 6, let v = UInt32(s, radix: 16) else { return nil }
        self.init(
            .sRGB,
            red: Double((v >> 16) & 0xff) / 255.0,
            green: Double((v >> 8) & 0xff) / 255.0,
            blue: Double(v & 0xff) / 255.0,
            opacity: 1.0
        )
    }
}

// MARK: - Native trend chart

struct PersonTrendChart: View {
    let points: [PersonTrendPoint]

    private var axisIndices: [Int] {
        let n = points.count
        guard n > 1 else { return [0] }
        let maxLabels = 6
        let step = max(1, Int(ceil(Double(n - 1) / Double(maxLabels - 1))))
        var out = Array(stride(from: 0, to: n, by: step))
        if out.last != n - 1 { out.append(n - 1) }
        return out
    }

    private var runIds: [Int] {
        var out: [Int] = []
        var run = 0
        var lastHadData = false
        for p in points {
            let has = (p.hasData ?? true) && p.relationIndex != nil
            if !has { if lastHadData { run += 1 }; lastHadData = false }
            else { lastHadData = true }
            out.append(run)
        }
        return out
    }

    private func shortLabel(_ p: PersonTrendPoint) -> String {
        if let label = p.label, !label.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return label
        }
        let raw = p.key ?? p.ym ?? ""
        if let _ = raw.range(of: "^(\\d{4})-(\\d{2})-(\\d{2})$", options: .regularExpression) {
            let parts = raw.split(separator: "-")
            if parts.count == 3, let m = Int(parts[1]), let d = Int(parts[2]) { return "\(m)/\(d)" }
        }
        if let _ = raw.range(of: "^(\\d{4})-(\\d{2})$", options: .regularExpression) {
            let parts = raw.split(separator: "-")
            if parts.count == 2, let y = Int(parts[0]), let m = Int(parts[1]) { return "\(y % 100)年\(m)月" }
        }
        if let _ = raw.range(of: "^(\\d{4})-Q([1-4])$", options: .regularExpression) {
            let parts = raw.split(separator: "-")
            if parts.count == 2 { return "\(parts[0]) \(parts[1])" }
        }
        return raw
    }

    var body: some View {
        Chart {
            ForEach(Array(points.enumerated()), id: \.offset) { idx, p in
                let run = idx < runIds.count ? runIds[idx] : 0
                if let v = p.relationIndex {
                    LineMark(x: .value("时间", idx), y: .value("关系指数", v), series: .value("指标", "关系-\(run)"))
                        .foregroundStyle(Palette.accentBrand)
                        .lineStyle(StrokeStyle(lineWidth: 2.2, lineCap: .round, lineJoin: .round))
                        .interpolationMethod(.linear)
                    PointMark(x: .value("时间", idx), y: .value("关系指数", v))
                        .foregroundStyle(Palette.accentBrand)
                        .symbolSize(18)
                }
                if let v = p.interactionIndex {
                    LineMark(x: .value("时间", idx), y: .value("互动指数", v), series: .value("指标", "互动-\(run)"))
                        .foregroundStyle(Palette.info)
                        .lineStyle(StrokeStyle(lineWidth: 1.8, lineCap: .round, lineJoin: .round))
                        .interpolationMethod(.linear)
                }
                if let v = p.emotionIndex {
                    LineMark(x: .value("时间", idx), y: .value("情绪温度", v), series: .value("指标", "情绪-\(run)"))
                        .foregroundStyle(Palette.honey)
                        .lineStyle(StrokeStyle(lineWidth: 1.5, dash: [4, 3]))
                        .interpolationMethod(.linear)
                }
            }
        }
        .chartYScale(domain: 0...100)
        .chartXScale(domain: 0...max(1, points.count - 1))
        .chartXAxis {
            AxisMarks(values: axisIndices) { value in
                AxisGridLine().foregroundStyle(Palette.border)
                AxisTick().foregroundStyle(Palette.border)
                AxisValueLabel {
                    if let idx = value.as(Int.self), points.indices.contains(idx) {
                        Text(shortLabel(points[idx]))
                            .font(.system(size: 10))
                            .foregroundStyle(Palette.ink3)
                    }
                }
            }
        }
        .chartYAxis {
            AxisMarks(position: .leading, values: [0, 25, 50, 75, 100]) { value in
                AxisGridLine().foregroundStyle(Palette.border)
                AxisValueLabel {
                    if let v = value.as(Int.self) {
                        Text("\(v)").font(.system(size: 10)).foregroundStyle(Palette.ink3)
                    }
                }
            }
        }
        .accessibilityLabel("关系趋势折线图（按所选周期分段）")
    }
}

// MARK: - Dimensions section

struct DimensionsSection: View {
    let dims: PersonDimensions
    let friendGate: Double
    let accentColor: Color
    let loveEnabled: Bool
    let onLoveToggle: (Bool) -> Void

    private var latest: PersonDimensionPoint? { dims.latest }
    private var windowLabel: String {
        dims.windowLabel ?? dims.window ?? "近 12 个月"
    }
    private var unitLabel: String {
        switch dims.unit {
        case "day": return "按天"
        case "week": return "按周"
        case "month": return "按月"
        case "quarter": return "按季度"
        case "year": return "按年"
        default: return "按所选周期"
        }
    }

    private func quarterLabel(_ raw: String?) -> String {
        guard let raw, !raw.isEmpty else { return "" }
        if let m = raw.range(of: "^(\\d{4})[-\\s]*Q([1-4])$", options: .regularExpression) {
            let s = String(raw[m])
            let parts = s.split(whereSeparator: { $0 == "-" || $0 == " " })
            if parts.count == 2, let y = parts[0].intValue, let q = Int(parts[1].dropFirst()) {
                let names = [1: "第一", 2: "第二", 3: "第三", 4: "第四"]
                return "\(y) 年\(names[q] ?? "")季度"
            }
        }
        return raw
    }

    private func pointLabel(_ p: PersonDimensionPoint?) -> String {
        guard let p else { return dims.period ?? "" }
        if let l = p.label, !l.isEmpty { return l }
        return quarterLabel(p.period ?? dims.period)
    }

    private func confidenceLabel(_ c: String?) -> String {
        switch c {
        case "high": return "高"
        case "medium": return "中"
        default: return "低"
        }
    }

    private var toggleRow: some View {
        HStack(alignment: .center, spacing: 10) {
            Toggle(isOn: Binding(get: { loveEnabled }, set: { onLoveToggle($0) })) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("显示爱情指数").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                    Text(loveEnabled
                         ? "已开启：3 个爱情侧面与爱情指数只对这位人物按需计算，关闭后立即隐藏。"
                         : "爱情指数默认隐藏 · 手动开启后才会计算，仅对这位人物生效。")
                        .font(.system(size: 10)).foregroundStyle(Palette.ink3)
                }
            }
            .toggleStyle(.switch)
            .controlSize(.small)
            .accessibilityLabel("显示爱情指数（手动开启后才会计算）")
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
    }

    private func friendshipBars(_ d: PersonDimensionPoint) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("友情 · 4 个侧面").font(TypeScale.xs).foregroundStyle(Palette.ink3)
            dimBar("共同经历", d.experience, Palette.success)
            dimBar("共同兴趣", d.interests, Palette.success)
            dimBar("相互支持陪伴", d.support, Palette.success)
            dimBar("相同价值观", d.valuesScore, Palette.success)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func loveBars(_ d: PersonDimensionPoint, eligible: Bool) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("爱情 · 3 个侧面").font(TypeScale.xs).foregroundStyle(Palette.ink3)
            if eligible {
                dimBar("生理/亲密吸引", d.physical, Palette.love)
                dimBar("道德与安全感", d.moral, Palette.love)
                dimBar("友谊基础", d.friendshipTotal, Palette.love)
            } else {
                Text("没有爱情").font(TypeScale.xs).foregroundStyle(Palette.ink3)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    var body: some View {
        PersonSection(title: loveEnabled ? "友情与爱情的 7 个侧面" : "友情指数 · 4 个侧面",
                      subtitle: latest.map { "\(windowLabel) · \(unitLabel) · \(pointLabel($0)) · 可信度 \(confidenceLabel($0.confidence))" } ?? "\(windowLabel) · \(unitLabel)") {
            Text("根据聊天关键词估算，仅供关系观察参考（按所选观察窗口密度）")
                .font(TypeScale.xs).foregroundStyle(Palette.ink3)
            toggleRow
            if let d = latest {
                let eligible: Bool = {
                    if let e = d.loveEligible { return e != 0 }
                    return (d.friendshipTotal ?? 0) >= friendGate
                }()
                HStack(spacing: 8) {
                    TagBadge(text: "友情指数 \(Int((d.friendshipTotal ?? 0).rounded()))", style: .success)
                    if loveEnabled {
                        if eligible {
                            TagBadge(text: "爱情指数 \(Int((d.loveTotal ?? 0).rounded()))", style: .accent)
                        } else {
                            TagBadge(text: "爱情指数 未达门槛", style: .neutral)
                        }
                    }
                    Spacer()
                }
                if loveEnabled {
                    HStack(alignment: .top, spacing: 18) {
                        friendshipBars(d)
                        loveBars(d, eligible: eligible)
                    }
                } else {
                    friendshipBars(d)
                }
                let trend = dims.trend ?? []
                let trendData = trend.filter { ($0.hasData ?? true) && $0.friendshipTotal != nil }
                if trendData.count >= 2 {
                    VStack(alignment: .leading, spacing: 5) {
                        Text((loveEnabled ? "友情与爱情变化曲线" : "友情变化曲线") + " · \(windowLabel) · \(unitLabel)")
                            .font(TypeScale.xs)
                            .foregroundStyle(Palette.ink3)
                        DimensionTrendChart(points: trend, showLove: loveEnabled)
                            .frame(height: 130)
                        HStack(spacing: 14) {
                            DimensionLegendLine(label: "友情", color: Palette.success)
                            if loveEnabled {
                                DimensionLegendLine(label: "爱情", color: Palette.love)
                            }
                        }
                    }
                    .padding(.top, 4)
                } else {
                    Text("当前窗口内数据点不足 2 个；换一个更长的观察周期后再看变化曲线。")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                if let evidence = dims.evidence, !evidence.isEmpty {
                    DisclosureGroup("看看依据了哪些聊天") {
                        VStack(alignment: .leading, spacing: 6) {
                            ForEach(Array(evidence.prefix(8).enumerated()), id: \.offset) { _, e in
                                HStack(alignment: .top, spacing: 6) {
                                    Text(e.sender ?? "").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                                    Text(e.snippet ?? "").font(TypeScale.xs).foregroundStyle(Palette.ink).lineLimit(2)
                                }
                            }
                        }
                        .padding(.top, 4)
                    }
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.accentInk)
                }
                Text(loveEnabled
                     ? "按所选观察周期（\(windowLabel) · \(unitLabel)）聚合聊天关键词密度自动评估，仅供关系观察；爱情指数只对这位人物按需计算，对爱称/亲密词密度更敏感。"
                     : "按所选观察周期（\(windowLabel) · \(unitLabel)）聚合聊天关键词密度自动评估，仅供关系观察；证据较少时会标为可信度低。")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                Text("当前观察窗口内还没有足够的维度数据；换一个周期或整理更多聊天后再来看。")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3)
            }
        }
    }

    private func dimBar(_ label: String, _ value: Double?, _ color: Color) -> some View {
        let v = max(0, min(100, value ?? 0))
        return HStack(spacing: 8) {
            Text(label).font(TypeScale.xs).foregroundStyle(Palette.ink2).frame(width: 88, alignment: .leading)
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Palette.surface3)
                    Capsule().fill(color).frame(width: max(2, geo.size.width * CGFloat(v / 100)))
                }
            }
            .frame(height: 7)
            Text("\(Int(v.rounded()))").font(TypeScale.xs).foregroundStyle(Palette.ink3).frame(width: 26, alignment: .trailing)
        }
    }
}

struct DimensionLegendLine: View {
    let label: String
    let color: Color
    var body: some View {
        HStack(spacing: 5) {
            Capsule().fill(color).frame(width: 14, height: 2)
            Text(label).font(TypeScale.xs).foregroundStyle(Palette.ink3)
        }
    }
}

struct DimensionTrendChart: View {
    let points: [PersonDimensionPoint]
    let showLove: Bool

    private func pointLabel(_ p: PersonDimensionPoint) -> String {
        if let l = p.label, !l.isEmpty { return l }
        let raw = p.period ?? ""
        if raw.count == 4 { return raw }
        return String(raw.suffix(7))
    }

    var body: some View {
        Chart {
            ForEach(Array(points.enumerated()), id: \.offset) { idx, p in
                if (p.hasData ?? true), let v = p.friendshipTotal {
                    LineMark(x: .value("周期", idx), y: .value("友情", v), series: .value("指标", "友情"))
                        .foregroundStyle(Palette.success)
                        .lineStyle(StrokeStyle(lineWidth: 2))
                        .interpolationMethod(.linear)
                    PointMark(x: .value("周期", idx), y: .value("友情", v))
                        .foregroundStyle(Palette.success)
                        .symbolSize(14)
                }
                if showLove, (p.hasData ?? true), let v = p.loveTotal {
                    LineMark(x: .value("周期", idx), y: .value("爱情", v), series: .value("指标", "爱情"))
                        .foregroundStyle(Palette.love)
                        .lineStyle(StrokeStyle(lineWidth: 1.8))
                        .interpolationMethod(.linear)
                    PointMark(x: .value("周期", idx), y: .value("爱情", v))
                        .foregroundStyle(Palette.love)
                        .symbolSize(12)
                }
            }
        }
        .chartYScale(domain: 0...100)
        .chartXAxis {
            AxisMarks(values: .automatic(desiredCount: 5)) { value in
                AxisGridLine().foregroundStyle(Palette.border)
                AxisValueLabel {
                    if let idx = value.as(Int.self), points.indices.contains(idx) {
                        Text(pointLabel(points[idx]))
                            .font(.system(size: 9))
                            .foregroundStyle(Palette.ink3)
                    }
                }
            }
        }
        .chartYAxis {
            AxisMarks(position: .leading, values: [0, 50, 100]) { value in
                AxisGridLine().foregroundStyle(Palette.border)
                AxisValueLabel {
                    if let v = value.as(Int.self) { Text("\(v)").font(.system(size: 9)).foregroundStyle(Palette.ink3) }
                }
            }
        }
        .accessibilityLabel(showLove ? "友情与爱情变化曲线（跟随观察窗口）" : "友情变化曲线（跟随观察窗口）")
    }
}

extension Substring {
    var intValue: Int? { Int(self) }
}

// MARK: - Edit person sheet

struct EditFieldSection: Identifiable {
    let id = UUID()
    var key: String
    var text: String
}

struct EditPersonSheet: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: PeopleModel
    let person: PersonDetail
    @Binding var isPresented: Bool

    @State private var displayName: String
    @State private var name: String
    @State private var shortName: String
    @State private var relationType: String
    @State private var affiliation: String
    @State private var relationLabel: String
    @State private var confidence: String
    @State private var summary: String
    @State private var tags: String
    @State private var sections: [EditFieldSection]
    @State private var saving = false
    @State private var errorText: String?
    @State private var newSectionName = ""

    init(model: PeopleModel, person: PersonDetail, isPresented: Binding<Bool>) {
        self.model = model
        self.person = person
        self._isPresented = isPresented
        self._displayName = State(initialValue: person.displayName ?? person.name ?? "")
        self._name = State(initialValue: person.name ?? "")
        self._shortName = State(initialValue: person.shortName ?? "")
        self._relationType = State(initialValue: person.relationType ?? "other")
        self._affiliation = State(initialValue: person.affiliation ?? "life:other")
        self._relationLabel = State(initialValue: person.relationLabel ?? "")
        self._confidence = State(initialValue: person.confidence ?? "")
        self._summary = State(initialValue: person.summary ?? "")
        self._tags = State(initialValue: (person.tags ?? []).joined(separator: "，"))
        self._sections = State(initialValue: person.fieldSections.map { EditFieldSection(key: $0.key, text: $0.lines.joined(separator: "\n")) })
    }

    private let relationTypes: [(String, String)] = [
        ("self", "本人"), ("partner", "伴侣"), ("family", "家人"), ("daughter", "子女"),
        ("friend", "朋友 / 死党"), ("work", "职场"), ("old", "旧部"),
        ("client", "客户"), ("service", "服务"), ("other", "还没标注"),
    ]

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("编辑档案 · \(person.title)").font(TypeScale.section).foregroundStyle(Palette.ink)
                Spacer()
                Button("取消") { isPresented = false }
                    .buttonStyle(GhostButtonStyle(size: .small))
                Button(saving ? "保存中…" : "保存档案") { save() }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                    .disabled(saving)
            }
            .padding(.horizontal, 18)
            .frame(height: 52)
            .overlay(alignment: .bottom) { Rectangle().fill(Palette.border).frame(height: 1) }
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    Text("修改后只保存在这台 Mac 的人物库，不会改动微信聊天。")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    if let err = errorText, !err.isEmpty {
                        InfoBanner(kind: .danger, title: nil, message: err)
                    }
                    LazyVGrid(columns: [GridItem(.flexible(), spacing: 12), GridItem(.flexible(), spacing: 12)], alignment: .leading, spacing: 10) {
                        editField("显示名称 *", text: $displayName, placeholder: "显示名称")
                        editField("原始备注 / 全名", text: $name, placeholder: "微信备注或全名")
                        editField("简短称呼", text: $shortName, placeholder: "短称呼")
                        pickerField("关系分类", selection: $relationType, options: relationTypes.filter { $0.0 != "self" || person.isSelf == true })
                        if person.isSelf != true {
                            pickerField("单位或归属", selection: $affiliation, options: [("", "不设置")] + model.affiliations.map { ($0.key, $0.displayLabel) })
                        }
                        editField("关系标签", text: $relationLabel, placeholder: "例如：前妻 / 老友 / 领导")
                        pickerField("可信度", selection: $confidence, options: [("", "未标注"), ("A", "A · 有原话为证"), ("B", "B · 多次表现一致"), ("C", "C · 推测，待确认"), ("D", "D · 我自己确认的")])
                        editField("标签（逗号分隔）", text: $tags, placeholder: "核心，朋友")
                    }
                    VStack(alignment: .leading, spacing: 4) {
                        Text("一句话摘要 / 当前状态").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                        TextEditor(text: $summary)
                            .font(TypeScale.small)
                            .foregroundStyle(Palette.ink)
                            .frame(height: 66)
                            .padding(6)
                            .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
                            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                    }
                    HStack {
                        Text("人物档案分段").font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                        Text("每个分段一行一个要点").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        Spacer()
                    }
                    ForEach(Array(sections.enumerated()), id: \.offset) { idx, _ in
                        VStack(alignment: .leading, spacing: 5) {
                            HStack(spacing: 6) {
                                TextField("分段名称", text: $sections[idx].key)
                                    .textFieldStyle(.plain)
                                    .font(TypeScale.smallMedium)
                                    .foregroundStyle(Palette.ink)
                                    .padding(.horizontal, 8).frame(height: 28)
                                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                                Button("移除") { sections.remove(at: idx) }
                                    .buttonStyle(GhostButtonStyle(size: .small))
                            }
                            TextEditor(text: $sections[idx].text)
                                .font(TypeScale.xs)
                                .foregroundStyle(Palette.ink)
                                .frame(height: 62)
                                .padding(5)
                                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                        }
                        .padding(8)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                    }
                    HStack(spacing: 8) {
                        TextField("新分段名称，例如：地域 / 资源能力", text: $newSectionName)
                            .textFieldStyle(.plain)
                            .font(TypeScale.small)
                            .padding(.horizontal, 8).frame(height: 30)
                            .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                        Button("添加分段") {
                            let key = newSectionName.trimmingCharacters(in: .whitespacesAndNewlines)
                            guard !key.isEmpty, !sections.contains(where: { $0.key == key }) else { return }
                            sections.append(EditFieldSection(key: key, text: ""))
                            newSectionName = ""
                        }
                        .buttonStyle(GhostButtonStyle(size: .small))
                    }
                    Text("统计：单聊 \(PushFormat.niceNumber(person.stats?.total)) 条；共同群 \(PushFormat.niceNumber(person.stats?.groups ?? person.groups?.count)) 个。如需更新统计，请保存后点“更新统计”。")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                .padding(18)
            }
        }
        .frame(width: 680, height: 650)
        .background(Palette.bg)
    }

    private func editField(_ title: String, text: Binding<String>, placeholder: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(TypeScale.xs).foregroundStyle(Palette.ink2)
            TextField(placeholder, text: text)
                .textFieldStyle(.plain)
                .font(TypeScale.small)
                .foregroundStyle(Palette.ink)
                .padding(.horizontal, 9).frame(height: 30)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                .accessibilityLabel(title)
        }
    }

    private func pickerField(_ title: String, selection: Binding<String>, options: [(String, String)]) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(TypeScale.xs).foregroundStyle(Palette.ink2)
            Picker(title, selection: selection) {
                ForEach(Array(options.enumerated()), id: \.offset) { _, opt in
                    Text(opt.1).tag(opt.0)
                }
            }
            .labelsHidden()
            .pickerStyle(.menu)
            .accessibilityLabel(title)
        }
    }

    private func save() {
        let dn = displayName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !dn.isEmpty else { errorText = "显示名称不能为空"; return }
        var fieldsDict: [String: [String]] = [:]
        for s in sections {
            let key = s.key.trimmingCharacters(in: .whitespacesAndNewlines)
            if key.isEmpty { continue }
            let lines = s.text.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
            if !lines.isEmpty { fieldsDict[key] = lines }
        }
        let tagList = tags.split(whereSeparator: { ",，\n".contains($0) }).map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        var body: [String: Any] = [
            "id": person.id,
            "name": name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? dn : name.trimmingCharacters(in: .whitespacesAndNewlines),
            "display_name": dn,
            "short_name": shortName.trimmingCharacters(in: .whitespacesAndNewlines),
            "relation_type": relationType,
            "relation_label": relationLabel.trimmingCharacters(in: .whitespacesAndNewlines),
            "confidence": confidence,
            "summary": summary,
            "tags": tagList,
            "fields": fieldsDict,
        ]
        if person.isSelf != true { body["affiliation"] = affiliation }
        saving = true
        errorText = nil
        Task {
            let ok = await model.savePerson(body)
            saving = false
            if ok {
                isPresented = false
                app.toast("档案已保存", style: .ok)
            } else {
                errorText = model.toastMessage ?? "没有保存成功，请稍后再试"
                model.toastMessage = nil
            }
        }
    }
}

// MARK: - Relation sheet

struct RelationSheet: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: PeopleModel
    let person: PersonDetail
    let editing: PersonRelationship?
    @Binding var isPresented: Bool

    @State private var targetId: String = ""
    @State private var kind: String = "other"
    @State private var label: String = ""
    @State private var tier: String = "B"
    @State private var strength: Double = 0.6
    @State private var confirmed = false
    @State private var note: String = ""
    @State private var saving = false
    @State private var errorText: String?

    private let kinds: [(String, String)] = [
        ("partner", "伴侣"), ("family", "家人"), ("parent", "父母 / 子女"), ("friend", "朋友"),
        ("work", "职场"), ("old", "旧部"), ("special", "特殊标注"), ("other", "其他"),
    ]

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text(editing == nil ? "添加人物关系备注" : "编辑人物关系备注").font(TypeScale.section).foregroundStyle(Palette.ink)
                Spacer()
                Button("取消") { isPresented = false }
                    .buttonStyle(GhostButtonStyle(size: .small))
                Button(saving ? "保存中…" : "保存") { save() }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                    .disabled(saving)
            }
            .padding(.horizontal, 18).frame(height: 52)
            .overlay(alignment: .bottom) { Rectangle().fill(Palette.border).frame(height: 1) }
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    if let err = errorText, !err.isEmpty {
                        InfoBanner(kind: .danger, title: nil, message: err)
                    }
                    HStack(spacing: 10) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("谁").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                            Text(person.title).font(TypeScale.small).foregroundStyle(Palette.ink)
                                .padding(.horizontal, 9).frame(height: 30).frame(maxWidth: .infinity, alignment: .leading)
                                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
                        }
                        VStack(alignment: .leading, spacing: 4) {
                            Text("和谁").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                            Picker("和谁", selection: $targetId) {
                                Text("请选择人物").tag("")
                                ForEach(model.items.filter { $0.id != person.id }) { p in
                                    Text(p.title).tag(p.id)
                                }
                            }
                            .labelsHidden().pickerStyle(.menu)
                            .accessibilityLabel("关系另一方")
                        }
                    }
                    LazyVGrid(columns: [GridItem(.flexible(), spacing: 12), GridItem(.flexible(), spacing: 12)], alignment: .leading, spacing: 10) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("关系类型").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                            Picker("关系类型", selection: $kind) {
                                ForEach(Array(kinds.enumerated()), id: \.offset) { _, k in Text(k.1).tag(k.0) }
                            }
                            .labelsHidden().pickerStyle(.menu).accessibilityLabel("关系类型")
                        }
                        VStack(alignment: .leading, spacing: 4) {
                            Text("关系标签").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                            TextField("例如：夫妻 / 大学同学 / 上级", text: $label)
                                .textFieldStyle(.plain).font(TypeScale.small).foregroundStyle(Palette.ink)
                                .padding(.horizontal, 9).frame(height: 30)
                                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                        }
                        VStack(alignment: .leading, spacing: 4) {
                            Text("依据有多可靠").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                            Picker("依据有多可靠", selection: $tier) {
                                Text("A · 有原话").tag("A")
                                Text("B · 多次表现一致").tag("B")
                                Text("C · 推测，待确认").tag("C")
                                Text("D · 我自己确认的").tag("D")
                            }
                            .labelsHidden().pickerStyle(.menu).accessibilityLabel("依据可靠程度")
                        }
                        VStack(alignment: .leading, spacing: 4) {
                            Text("关系强度 \(String(format: "%.2f", strength))").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                            Slider(value: $strength, in: 0...1, step: 0.05).tint(Palette.accent)
                        }
                    }
                    Toggle("已确认 / 有直接证据", isOn: $confirmed)
                        .toggleStyle(.checkbox).tint(Palette.accent)
                        .font(TypeScale.small).foregroundStyle(Palette.ink)
                    VStack(alignment: .leading, spacing: 4) {
                        Text("备注与依据").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                        TextEditor(text: $note)
                            .font(TypeScale.small).foregroundStyle(Palette.ink)
                            .frame(height: 90).padding(6)
                            .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                    }
                    Text("关系备注只保存在这台 Mac 上，不会改动微信聊天。")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                .padding(18)
            }
        }
        .frame(width: 560, height: 500)
        .background(Palette.bg)
        .onAppear {
            if let rel = editing {
                targetId = rel.otherId ?? rel.targetId ?? rel.sourceId ?? ""
                if targetId == person.id { targetId = rel.sourceId ?? "" }
                kind = rel.kind ?? "other"
                label = rel.label ?? ""
                tier = rel.tier ?? "B"
                strength = rel.strength ?? 0.6
                confirmed = rel.confirmed ?? false
                note = rel.note ?? ""
            } else {
                targetId = ""
            }
        }
    }

    private func save() {
        guard !targetId.isEmpty else { errorText = "请选择关系另一端的人物"; return }
        guard targetId != person.id else { errorText = "关系两端不能是同一个人"; return }
        var body: [String: Any] = [
            "source_id": person.id,
            "target_id": targetId,
            "kind": kind,
            "label": label.trimmingCharacters(in: .whitespacesAndNewlines),
            "tier": tier,
            "strength": strength,
            "confirmed": confirmed,
            "note": note,
        ]
        if let id = editing?.id { body["id"] = id }
        saving = true
        errorText = nil
        Task {
            let ok = await model.saveRelation(body)
            saving = false
            if ok {
                isPresented = false
                app.toast("关系备注已保存", style: .ok)
            } else {
                errorText = model.toastMessage ?? "没有保存成功，请稍后再试"
                model.toastMessage = nil
            }
        }
    }
}

// MARK: - Add person sheet

struct AddPersonSheet: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: PeopleModel
    @Binding var isPresented: Bool

    @State private var candidateQuery = ""
    @State private var candidates: [PeopleCandidate] = []
    @State private var candidatesLoading = false
    @State private var candidatesMessage: String?
    @State private var newName = ""
    @State private var newLabel = ""
    @State private var newType = "other"
    @State private var newAffiliation = ""
    @State private var saving = false
    @State private var errorText: String?

    var body: some View {
        VStack(spacing: 0) {
            sheetHeader
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if let err = errorText, !err.isEmpty { InfoBanner(kind: .danger, title: nil, message: err) }
                    candidateSection
                    Divider().overlay(Palette.border)
                    manualSection
                }
                .padding(18)
            }
        }
        .frame(width: 620, height: 560)
        .background(Palette.bg)
        .onAppear { loadCandidates() }
    }

    private var sheetHeader: some View {
        HStack {
            Text("添加人物").font(TypeScale.section).foregroundStyle(Palette.ink)
            Spacer()
            Button("关闭") { isPresented = false }
                .buttonStyle(GhostButtonStyle(size: .small))
        }
        .padding(.horizontal, 18).frame(height: 52)
        .overlay(alignment: .bottom) { Rectangle().fill(Palette.border).frame(height: 1) }
    }

    private var candidateSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("从微信会话添加").font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
            Text("从微信会话里添加；搜一个还没在人物库里的好友或群聊。").font(TypeScale.xs).foregroundStyle(Palette.ink3)
            HStack(spacing: 8) {
                TextField("搜群名或好友名", text: $candidateQuery)
                    .textFieldStyle(.plain).font(TypeScale.small).foregroundStyle(Palette.ink)
                    .padding(.horizontal, 9).frame(height: 30)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                    .onSubmit { loadCandidates() }
                Button("搜索") { loadCandidates() }.buttonStyle(GhostButtonStyle(size: .small))
            }
            if candidatesLoading {
                ProgressView().controlSize(.small)
            } else if let msg = candidatesMessage {
                Text(msg).font(TypeScale.xs).foregroundStyle(Palette.ink3)
            } else {
                VStack(spacing: 4) {
                    ForEach(candidates) { c in candidateRow(c) }
                }
            }
        }
    }

    private func candidateRow(_ c: PeopleCandidate) -> some View {
        HStack(spacing: 9) {
            Circle().fill(Palette.surface3).frame(width: 28, height: 28)
                .overlay(Text(String(c.displayName.prefix(1))).font(.system(size: 12, weight: .semibold)).foregroundStyle(Palette.ink2))
            VStack(alignment: .leading, spacing: 1) {
                Text(c.displayName).font(TypeScale.smallMedium).foregroundStyle(Palette.ink).lineLimit(1)
                Text("\(c.kind ?? "会话") · \(PushFormat.niceNumber(c.msgCount)) 条消息").font(TypeScale.xs).foregroundStyle(Palette.ink3)
            }
            Spacer()
            Button("加入") { addCandidate(c) }
                .buttonStyle(GhostButtonStyle(size: .small))
                .disabled(saving)
        }
        .padding(8)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
    }

    private func addCandidate(_ c: PeopleCandidate) {
        Task {
            saving = true
            let ok = await model.addPersonFromChat(chatId: c.chatId)
            saving = false
            if ok {
                isPresented = false
                app.toast("已加入人物库", style: .ok)
            } else {
                errorText = model.toastMessage ?? "添加没成功，请稍后再试"
                model.toastMessage = nil
            }
        }
    }

    private var manualSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("手动填写").font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
            LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], alignment: .leading, spacing: 10) {
                manualTextField("名称 *", placeholder: "姓名 / 备注名", text: $newName)
                VStack(alignment: .leading, spacing: 4) {
                    Text("关系分类").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                    Picker("关系分类", selection: $newType) {
                        Text("还没标注").tag("other"); Text("朋友 / 死党").tag("friend")
                        Text("职场").tag("work"); Text("旧部").tag("old"); Text("家人").tag("family"); Text("伴侣").tag("partner")
                    }.labelsHidden().pickerStyle(.menu)
                }
                manualTextField("备注", placeholder: "例如：高中同学 / 客户 / 供应商", text: $newLabel)
                VStack(alignment: .leading, spacing: 4) {
                    Text("单位或归属").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                    Picker("单位或归属", selection: $newAffiliation) {
                        Text("不设置").tag("")
                        ForEach(model.affiliations) { a in Text(a.displayLabel).tag(a.key) }
                    }.labelsHidden().pickerStyle(.menu)
                }
            }
            HStack {
                Spacer()
                Button(saving ? "创建中…" : "创建档案") { createManual() }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                    .disabled(saving)
            }
        }
    }

    private func manualTextField(_ title: String, placeholder: String, text: Binding<String>) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(TypeScale.xs).foregroundStyle(Palette.ink2)
            TextField(placeholder, text: text)
                .textFieldStyle(.plain).font(TypeScale.small).foregroundStyle(Palette.ink)
                .padding(.horizontal, 9).frame(height: 30)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
        }
    }

    private func loadCandidates() {
        candidatesLoading = true
        candidatesMessage = nil
        Task {
            do {
                let res = try await model.api.peopleChatCandidates(q: candidateQuery.trimmingCharacters(in: .whitespacesAndNewlines), limit: 18)
                candidates = res.items ?? []
                candidatesMessage = candidates.isEmpty ? (candidateQuery.isEmpty ? "暂无未入库会话，可直接手动新建" : "没有找到匹配的未入库会话") : nil
            } catch {
                candidatesMessage = "读取失败，请稍后再试。"
            }
            candidatesLoading = false
        }
    }

    private func createManual() {
        let n = newName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !n.isEmpty else { errorText = "请填写人物名称"; return }
        var body: [String: Any] = [
            "name": n, "display_name": n, "relation_type": newType,
            "relation_label": newLabel.trimmingCharacters(in: .whitespacesAndNewlines), "summary": "",
            "fields": ["身份": [n]], "tags": [],
        ]
        if !newAffiliation.isEmpty { body["affiliation"] = newAffiliation }
        saving = true
        errorText = nil
        Task {
            let ok = await model.savePerson(body)
            saving = false
            if ok { isPresented = false; app.toast("人物已创建", style: .ok) }
            else { errorText = model.toastMessage ?? "没有创建成功，请稍后再试"; model.toastMessage = nil }
        }
    }
}

// MARK: - Batch AI sheet

struct PeopleBatchAISheet: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: PeopleModel
    @Binding var isPresented: Bool
    @AppStorage(AIPrivacy.redactKey) private var redactSensitive = true
    @AppStorage(AIPrivacy.remoteLimitKey) private var remoteLimit = AIPrivacy.defaultRemoteLimit
    @AppStorage(AIPrivacy.egressKey) private var egressRedact = true

    @State private var scope = "curated"
    @State private var limitText = "50"
    @State private var force = false
    @State private var confirmStart = false
    @State private var starting = false
    @State private var errorText: String?
    @State private var preview: PeopleAIPreviewResponse?
    @State private var loadingPreview = true
    @State private var previewError: String?
    @State private var showPreviewSheet = false

    private let scopes: [(String, String)] = [
        ("curated", "重点人物（有档案 / 关系分类）"),
        ("contacts", "全部私聊联系人"),
        ("all", "全部人物（会比较慢）"),
    ]

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("批量生成人物故事").font(TypeScale.section).foregroundStyle(Palette.ink)
                Spacer()
                Button("关闭") { isPresented = false }.buttonStyle(GhostButtonStyle(size: .small))
            }
            .padding(.horizontal, 18).frame(height: 52)
            .overlay(alignment: .bottom) { Rectangle().fill(Palette.border).frame(height: 1) }
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    Text("使用「消息推送 → AI 模型」里设置的模型；只把所选人物按开场、高密度节点与最近片段挑出的关键摘录（不是全文）与少量统计发给你配置的 AI 服务，结果只保存在本机。生成关系定位、称呼与人物故事。")
                        .font(TypeScale.small).foregroundStyle(Palette.ink2)
                        .fixedSize(horizontal: false, vertical: true)
                    if let err = errorText, !err.isEmpty { InfoBanner(kind: .danger, title: nil, message: err) }
                    LazyVGrid(columns: [GridItem(.flexible(), spacing: 12), GridItem(.flexible(), spacing: 12)], alignment: .leading, spacing: 10) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("范围").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                            Picker("范围", selection: $scope) {
                                ForEach(Array(scopes.enumerated()), id: \.offset) { _, s in Text(s.1).tag(s.0) }
                            }.labelsHidden().pickerStyle(.menu)
                        }
                        VStack(alignment: .leading, spacing: 4) {
                            Text("最多处理多少人（留空=全部）").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                            TextField("50", text: $limitText)
                                .textFieldStyle(.plain).font(TypeScale.small).foregroundStyle(Palette.ink)
                                .padding(.horizontal, 9).frame(height: 30)
                                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                        }
                    }
                    Toggle("全部重新生成（忽略之前的结果）", isOn: $force)
                        .toggleStyle(.checkbox).tint(Palette.accent)
                        .font(TypeScale.small).foregroundStyle(Palette.ink)
                    batchPrivacyCard
                    VStack(alignment: .leading, spacing: 6) {
                        Text("当前后台任务").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        if let job = model.aiJob {
                            let statusText: String = {
                                switch job.status {
                                case "running": return "运行中"
                                case "done": return "已完成"
                                case "error": return "出错"
                                case "interrupted": return "已中断"
                                default: return "空闲"
                                }
                            }()
                            Text("\(statusText) · 范围 \(scopeLabel(job.scope)) · 进度 \(job.done ?? 0) / \(job.total ?? 0)" + ((job.failed ?? 0) > 0 ? " · 失败 \(job.failed ?? 0)" : ""))
                                .font(TypeScale.small).foregroundStyle(Palette.ink)
                            if let err = job.lastError, !err.isEmpty {
                                Text("最近错误：\(err)").font(TypeScale.xs).foregroundStyle(Palette.warning)
                            }
                        } else {
                            Text("还没有后台任务").font(TypeScale.small).foregroundStyle(Palette.ink3)
                        }
                    }
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
                }
                .padding(18)
            }
            Divider().overlay(Palette.border)
            HStack {
                Button("刷新状态") {
                    Task { await model.loadAIJob(); if let job = model.aiJob { errorText = job.lastError } }
                }
                .buttonStyle(GhostButtonStyle(size: .small))
                Spacer()
                Button(starting ? "提交中…" : "开始生成") { confirmStart = true }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                    .disabled(starting || preview == nil)
            }
            .padding(.horizontal, 18).frame(height: 52)
        }
        .frame(width: 620, height: 620)
        .background(Palette.bg)
        .onAppear { Task { await model.loadAIJob(); await loadPreview() } }
        .onChange(of: scope) { _, _ in Task { await loadPreview() } }
        .onChange(of: limitText) { _, _ in Task { await loadPreview() } }
        .onChange(of: redactSensitive) { _, _ in Task { await loadPreview() } }
        .onChange(of: remoteLimit) { _, _ in Task { await loadPreview() } }
        .onChange(of: egressRedact) { _, _ in Task { await loadPreview() } }
        .sheet(isPresented: $showPreviewSheet) {
            AIPreviewSheet(preview: preview, isPresented: $showPreviewSheet)
        }
        .alert("开始批量生成人物故事？", isPresented: $confirmStart) {
            Button("取消", role: .cancel) {}
            Button("开始生成") { start() }
        } message: {
            Text(batchConfirmMessage)
        }
    }

    @ViewBuilder
    private var batchPrivacyCard: some View {
        if loadingPreview {
            HStack(spacing: 6) {
                ProgressView().controlSize(.mini)
                Text("正在本地准备将发送的摘录预览…").font(TypeScale.xs).foregroundStyle(Palette.ink3)
            }
        } else if let err = previewError, !err.isEmpty {
            VStack(alignment: .leading, spacing: 5) {
                Text(err).font(TypeScale.xs).foregroundStyle(Palette.danger)
                Button("重试") { Task { await loadPreview() } }.buttonStyle(GhostButtonStyle(size: .small))
            }
        } else if let p = preview {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) {
                    TagBadge(text: p.isLocal == true ? "本机模型 · 数据不出本机" : "远程模型", style: p.isLocal == true ? .success : .info)
                    Text(p.profileDisplay ?? "\(p.profileName ?? "AI 模型") · \(p.model ?? "—") · \(p.host ?? "—") · \(p.modeLabel ?? "远程")")
                        .font(TypeScale.smallMedium).foregroundStyle(Palette.ink).lineLimit(2)
                }
                Text("将从每个所选人物按开场、高密度节点与最近片段挑出约 \(p.sampleChars ?? 0) 字关键摘录（最多约 \(p.maxExcerptChars ?? 0) 字）和少量统计；不会发送聊天全文，也不会上传完整聊天数据库、图片、语音、文件、密钥。")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink2).fixedSize(horizontal: false, vertical: true)
                if let notice = p.notice, !notice.isEmpty {
                    Text(notice).font(TypeScale.xs).foregroundStyle(p.isLocal == true ? Palette.success : Palette.ink3)
                        .fixedSize(horizontal: false, vertical: true)
                }
                HStack(spacing: 8) {
                    Button("查看将发送的摘录（示例：\(p.title ?? "第一位")）") { showPreviewSheet = true }
                        .buttonStyle(SoftButtonStyle(size: .small))
                    Text("出境脱敏：\(egressRedact ? "已开启" : "已关闭") · 发送前脱敏：\(redactSensitive ? "已开启" : "已关闭")").font(TypeScale.xs).foregroundStyle(egressRedact && redactSensitive ? Palette.ink3 : Palette.warning)
                }
            }
            .padding(11)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
        }
    }

    private var batchConfirmMessage: String {
        guard let p = preview else { return "会把所选人物按开场、高密度节点与最近片段挑出的关键摘录（不是全文）与少量统计发给你配置的 AI 服务，可能需要较长时间；结果只保存在本机。" }
        return "\(p.profileDisplay ?? "AI 模型")\n" +
            "不会发送聊天全文；只会发送按开场、聊得最密的日子、最近片段挑出的约 \(p.sampleChars ?? 0) 字关键摘录（最多约 \(p.maxExcerptChars ?? 0) 字）和少量统计；不上传完整数据库/图片/语音/文件/密钥。\(p.notice ?? "")\n" +
            "结果只保存在本机，可能需要较长时间。"
    }

    private func scopeLabel(_ scope: String?) -> String {
        scopes.first(where: { $0.0 == (scope ?? "") })?.1 ?? (scope ?? "—")
    }

    private func loadPreview() async {
        loadingPreview = true
        previewError = nil
        let limit = Int(limitText.trimmingCharacters(in: .whitespacesAndNewlines))
        do {
            let res = try await model.previewAI(id: nil, scope: scope, limit: limit,
                                                redactSensitive: redactSensitive, remoteLimit: remoteLimit,
                                                egressRedact: egressRedact)
            if res.ok == true {
                preview = res
            } else {
                preview = nil
                previewError = res.message ?? "还不能预览将发送内容。"
            }
        } catch {
            preview = nil
            previewError = ((error as? APIError)?.detail) ?? "预览没准备好，请稍后再试。"
        }
        loadingPreview = false
    }

    private func start() {
        let limit = Int(limitText.trimmingCharacters(in: .whitespacesAndNewlines))
        starting = true
        errorText = nil
        Task {
            do {
                let res = try await model.api.peopleAIBatch(scope: scope, limit: limit, force: force,
                                                             redactSensitive: redactSensitive,
                                                             remoteLimit: remoteLimit,
                                                             egressRedact: egressRedact)
                model.aiJob = res.job
                if res.ok == true {
                    app.toast("已开始生成人物故事：共 \(res.total ?? 0) 人", style: .ok)
                } else {
                    errorText = res.error ?? "启动没成功，请稍后再试"
                }
            } catch {
                let apiError = (error as? APIError) ?? APIError.network(error.localizedDescription)
                errorText = apiError.detail
            }
            starting = false
        }
    }
}
