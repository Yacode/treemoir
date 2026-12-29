import Charts
import SwiftUI

// MARK: - People page

struct PeopleView: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: PeopleModel
    @ObservedObject private var dbg = DebugBus.shared

    @State private var searchTask: Task<Void, Never>?
    @State private var showEditSheet = false
    @State private var showRelationSheet = false
    @State private var editingRelation: PersonRelationship?
    @State private var showAddSheet = false
    @State private var showAISheet = false
    @State private var aiConfirm = false
    @State private var refreshConfirm = false
    @State private var deleteRelationTarget: PersonRelationship?

    private let windowOptions: [(key: String, label: String)] = [
        ("1m", "近 1 个月"), ("3m", "近 3 个月"), ("6m", "近 6 个月"), ("12m", "近 12 个月"),
        ("2y", "近 2 年"), ("3y", "近 3 年"), ("5y", "近 5 年"), ("all", "全部"),
    ]

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider().overlay(Palette.border)
            HStack(spacing: 0) {
                listPane
                    .frame(width: 372)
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
            if ProcessInfo.processInfo.environment["TREEMOIR_OPEN_PEOPLE_AI_CONFIRM"] == "1" {
                DispatchQueue.main.asyncAfter(deadline: .now() + 3.0) { if model.detail != nil { aiConfirm = true } }
            }
            if ProcessInfo.processInfo.environment["TREEMOIR_OPEN_PEOPLE_RELATION"] == "1" {
                DispatchQueue.main.asyncAfter(deadline: .now() + 3.0) { if model.detail != nil { showRelationSheet = true } }
            }
            applyDebugBus()
        }
        .onChange(of: dbg.revision) { _, _ in applyDebugBus() }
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
        .alert("用 AI 生成人物印象？", isPresented: $aiConfirm) {
            Button("取消", role: .cancel) {}
            Button("继续生成") {
                Task {
                    let ok = await model.generateAI(force: true)
                    if ok {
                        app.toast((model.toastMessage ?? "人物印象写好了"), style: .ok)
                        model.toastMessage = nil
                    } else {
                        app.toast(model.aiError ?? "人物印象没写成，请稍后再试", style: .error)
                    }
                }
            }
        } message: {
            Text("会把这位人物的聊天摘录与统计发给你在“消息推送 → AI 模型”里配置的 AI 服务；结果只保存在本机。")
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

    // MARK: Header

    private var header: some View {
        HStack(alignment: .center, spacing: 16) {
            VStack(alignment: .leading, spacing: 4) {
                Text("人物")
                    .font(.system(size: 26, weight: .semibold))
                    .foregroundStyle(Palette.ink)
                Text("仅人物库：记住聊过的人，和那些聊过的事。")
                    .font(TypeScale.small)
                    .foregroundStyle(Palette.ink2)
            }
            Spacer(minLength: 8)
            if let o = model.overview {
                HStack(spacing: 16) {
                    kpi("\(PushFormat.niceNumber(o.persons))", "聊过的人")
                    kpi("\(PushFormat.niceNumber(o.withFields))", "有详细档案")
                    kpi("\(PushFormat.niceNumber(o.groups))", "群聊")
                }
            }
            HStack(spacing: 7) {
                Button {
                    showAISheet = true
                    Task { await model.loadAIJob() }
                } label: {
                    Label("人物印象", systemImage: "sparkles")
                }
                .buttonStyle(GhostButtonStyle(size: .small))
                .accessibilityLabel("批量生成人物印象")
                Button {
                    refreshConfirm = true
                } label: {
                    Label("更新统计", systemImage: "arrow.clockwise")
                }
                .buttonStyle(GhostButtonStyle(size: .small))
                .accessibilityLabel("更新全部人物统计")
                Button {
                    showAddSheet = true
                } label: {
                    Label("添加人物", systemImage: "plus")
                }
                .buttonStyle(PrimaryButtonStyle(size: .small))
                .accessibilityLabel("添加人物")
            }
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 14)
        .background(Palette.surface)
    }

    private func kpi(_ value: String, _ label: String) -> some View {
        VStack(alignment: .trailing, spacing: 1) {
            Text(value).font(.system(size: 15, weight: .semibold)).foregroundStyle(Palette.ink)
            Text(label).font(.system(size: 10.5)).foregroundStyle(Palette.ink3)
        }
    }

    // MARK: List pane

    private var listPane: some View {
        VStack(spacing: 0) {
            VStack(spacing: 8) {
                HStack(spacing: 8) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(Palette.ink3)
                    TextField("搜索姓名、别名、备注、标签、群名…", text: $model.query)
                        .textFieldStyle(.plain)
                        .font(TypeScale.small)
                        .foregroundStyle(Palette.ink)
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

                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        categoryChip(key: "", label: "全部", count: model.total)
                        ForEach(model.categories) { cat in
                            let label = cat.key == "self" ? "我" : (cat.label ?? cat.key).replacingOccurrences(of: "未分类", with: "还没标注")
                            categoryChip(key: cat.key, label: label, count: cat.count ?? 0)
                        }
                    }
                }

                HStack {
                    Text(model.listError == nil ? "\(PushFormat.niceNumber(model.total)) 人" : "读取失败")
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                    Spacer()
                    Menu {
                        Button("默认顺序") { model.sort = "rank"; model.reloadList(reset: true) }
                        Button("单聊消息量") { model.sort = "total"; model.reloadList(reset: true) }
                        Button("姓名") { model.sort = "name"; model.reloadList(reset: true) }
                    } label: {
                        HStack(spacing: 4) {
                            Text("排序：\(sortLabel)")
                            Image(systemName: "chevron.down").font(.system(size: 8.5, weight: .semibold))
                        }
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink2)
                    }
                    .menuStyle(.borderlessButton)
                    .fixedSize()
                    .accessibilityLabel("人物排序")
                }
            }
            .padding(.horizontal, 14)
            .padding(.top, 12)
            .padding(.bottom, 8)

            Divider().overlay(Palette.border)

            if let focus = model.focusedBanner {
                HStack(spacing: 7) {
                    Image(systemName: "scope").font(.system(size: 11, weight: .medium))
                    Text("已定位人物：\(focus)").font(TypeScale.xs).lineLimit(1)
                    Spacer(minLength: 4)
                    Button {
                        model.clearFocusBanner()
                    } label: {
                        Image(systemName: "xmark").font(.system(size: 9, weight: .semibold))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("关闭定位提示")
                }
                .foregroundStyle(Palette.accentInk)
                .padding(.horizontal, 12)
                .frame(height: 30)
                .background(Palette.accentSoft)
            }

            ScrollView {
                LazyVStack(spacing: 4) {
                    if model.loadingList && model.items.isEmpty {
                        ForEach(0..<8, id: \.self) { _ in
                            HStack(spacing: 10) {
                                SkeletonBlock(height: 34, width: 34)
                                VStack(alignment: .leading, spacing: 5) {
                                    SkeletonBlock(height: 12, width: 120)
                                    SkeletonBlock(height: 10, width: 80)
                                }
                                Spacer()
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 8)
                        }
                    } else if let err = model.listError, model.items.isEmpty {
                        VStack(spacing: 10) {
                            Image(systemName: "person.crop.circle.badge.exclamationmark")
                                .font(.system(size: 30))
                                .foregroundStyle(Palette.ink3)
                            Text("人物库暂时没打开").font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                            Text(err).font(TypeScale.xs).foregroundStyle(Palette.ink2).multilineTextAlignment(.center).lineLimit(3)
                            Button("重试") { model.reloadList(reset: true) }
                                .buttonStyle(PrimaryButtonStyle(size: .small))
                        }
                        .padding(22)
                        .frame(maxWidth: .infinity)
                    } else if model.items.isEmpty && model.listLoaded {
                        VStack(spacing: 8) {
                            Image(systemName: "person.2")
                                .font(.system(size: 26))
                                .foregroundStyle(Palette.ink3)
                            Text(model.query.isEmpty ? "还没有人物档案" : "没有找到叫“\(model.query)”的人")
                                .font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                            Text(model.query.isEmpty ? "可以点右上角“添加人物”，从微信会话或手动创建。" : "换成微信备注名、群昵称，或者少输几个字试试。")
                                .font(TypeScale.xs).foregroundStyle(Palette.ink2).multilineTextAlignment(.center)
                            if !model.query.isEmpty || !model.category.isEmpty {
                                Button("清空搜索") {
                                    model.query = ""
                                    model.category = ""
                                    model.reloadList(reset: true)
                                }
                                .buttonStyle(GhostButtonStyle(size: .small))
                            }
                        }
                        .padding(24)
                        .frame(maxWidth: .infinity)
                    } else {
                        ForEach(model.items) { person in
                            PersonRowView(person: person, selected: model.selectedId == person.id) {
                                model.select(id: person.id)
                            }
                            .onAppear {
                                if person.id == model.items.last?.id { model.loadMore() }
                            }
                        }
                        if model.loadingMore {
                            ProgressView().controlSize(.small).padding(.vertical, 10)
                        } else if model.hasMore {
                            Button("加载更多") { model.loadMore() }
                                .buttonStyle(GhostButtonStyle(size: .small))
                                .padding(.vertical, 8)
                        } else if !model.items.isEmpty {
                            Text("已显示全部 \(PushFormat.niceNumber(model.items.count)) 人")
                                .font(TypeScale.xs)
                                .foregroundStyle(Palette.ink3)
                                .padding(.vertical, 10)
                        }
                    }
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 6)
            }
        }
        .background(Palette.surface.opacity(0.55))
    }

    private var sortLabel: String {
        switch model.sort {
        case "total": return "单聊消息量"
        case "name": return "姓名"
        default: return "默认顺序"
        }
    }

    private func categoryChip(key: String, label: String, count: Int) -> some View {
        let active = model.category == key
        return Button {
            model.category = key
            model.reloadList(reset: true)
        } label: {
            HStack(spacing: 4) {
                Text(label).font(.system(size: 11.5, weight: active ? .semibold : .regular))
                if key != "other" {
                    Text(PushFormat.niceNumber(count)).font(.system(size: 10))
                        .foregroundStyle(active ? Palette.accentInk.opacity(0.8) : Palette.ink3)
                }
            }
            .foregroundStyle(active ? Palette.accentInk : Palette.ink2)
            .padding(.horizontal, 9)
            .frame(height: 26)
            .background(Capsule().fill(active ? Palette.accentSoft : Palette.surface))
            .overlay(Capsule().stroke(active ? Palette.accentLine : Palette.border, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("人物分类：\(label)")
        .accessibilityAddTraits(active ? .isSelected : [])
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
                VStack(alignment: .leading, spacing: 16) {
                    detailHeader(p)
                    detailWindowBar(p)
                    if let summary = p.summary, !summary.isEmpty, summary != "—" {
                        Text(summary)
                            .font(.system(size: 13.5))
                            .foregroundStyle(Palette.ink)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(14)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(RoundedRectangle(cornerRadius: Metrics.radiusLg).fill(Palette.surface))
                            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg).stroke(Palette.border, lineWidth: 1))
                    }
                    if let tags = p.tags, !tags.isEmpty {
                        FlowLayout(spacing: 6) {
                            ForEach(visibleTags(tags), id: \.self) { tag in
                                TagBadge(text: personTagText(tag), style: .neutral)
                            }
                        }
                    }
                    temperatureCard(p).id("temperature")
                    trendCard(p).id("trend")
                    if let dims = p.dimensions {
                        DimensionsSection(dims: dims, friendGate: 60, accentColor: Palette.accentBrand,
                                          loveEnabled: model.isLoveEnabled(for: p.id),
                                          onLoveToggle: { enabled in
                                              model.setLoveEnabled(enabled, for: p.id)
                                          }).id("dimensions")
                    }
                    aiSection(p).id("ai")
                    statsSection(p).id("stats")
                    fieldsSection(p)
                    aliasesSection(p)
                    groupsSection(p)
                    relationshipsSection(p)
                    evidenceSection(p)
                    Color.clear.frame(height: 8)
                }
                .padding(.horizontal, 24)
                .padding(.top, 18)
                .padding(.bottom, 28)
                .frame(maxWidth: 940, alignment: .leading)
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
                message: "左侧是本地人物库：搜索姓名、备注、群昵称，点一下查看温度、关系趋势与人物印象。"
            )
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private func applyDebugBus() {
        showEditSheet = dbg.peopleSheet == "edit"
        showAddSheet = dbg.peopleSheet == "add"
        showRelationSheet = dbg.peopleSheet == "relation"
        showAISheet = dbg.peopleSheet == "ai"
        aiConfirm = dbg.peopleSheet == "aiConfirm"
        refreshConfirm = dbg.peopleRefreshAlert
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

    private func detailHeader(_ p: PersonDetail) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 12) {
                PersonAvatar(person: p, size: 56)
                VStack(alignment: .leading, spacing: 5) {
                    HStack(spacing: 7) {
                        Text(p.title)
                            .font(.system(size: 22, weight: .semibold))
                            .foregroundStyle(Palette.ink)
                        if p.isSelf == true {
                            TagBadge(text: "你", style: .accent)
                        }
                        if let tier = p.confidence, !tier.isEmpty {
                            TagBadge(text: confidenceText(tier), style: .neutral)
                        }
                    }
                    FlowLayout(spacing: 6) {
                        HStack(spacing: 5) {
                            Circle().fill(Color(hexString: p.affiliationColor) ?? Palette.borderStrong).frame(width: 7, height: 7)
                            Text(personMetaText(p))
                                .font(TypeScale.small)
                                .foregroundStyle(Palette.ink2)
                        }
                        if let aff = p.affiliationLabel, !aff.isEmpty, aff != "我" {
                            TagBadge(text: (p.affiliationDomain == "work" ? "工作" : "生活") + " · " + aff, style: .neutral)
                        }
                    }
                }
                Spacer(minLength: 8)
                FlowLayout(spacing: 6) {
                    Button("编辑") { showEditSheet = true }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .accessibilityLabel("编辑人物档案")
                    Button("关系备注") {
                        editingRelation = nil
                        showRelationSheet = true
                    }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    .accessibilityLabel("添加人物关系备注")
                    Button("更新统计") { refreshConfirm = true }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .accessibilityLabel("更新人物统计")
                    if let chatId = p.chatId, !chatId.isEmpty {
                        Button {
                            jumpToChat(p)
                        } label: {
                            Label("看聊天记录", systemImage: "arrow.up.right.square")
                        }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .accessibilityLabel("在聊天检索中查看与\(p.title)的聊天记录")
                    } else if p.isSelf != true {
                        Button {
                            jumpToSearchByName(p)
                        } label: {
                            Label("看聊天记录", systemImage: "arrow.up.right.square")
                        }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .accessibilityLabel("在聊天检索中搜索\(p.title)")
                    }
                }
            }
        }
    }

    private func personMetaText(_ p: PersonDetail) -> String {
        let type = (p.relationTypeLabel ?? "").replacingOccurrences(of: "未分类", with: "还没标注")
        let rel = p.relationLabel ?? ""
        if rel.isEmpty || rel == type { return type.isEmpty ? "还没标注" : type }
        return type.isEmpty ? rel : "\(type) · \(rel)"
    }

    private func confidenceText(_ c: String) -> String {
        switch c {
        case "A": return "A · 有原话为证"
        case "B": return "B · 多次表现一致"
        case "C": return "C · 推测，待确认"
        case "D": return "D · 我自己确认的"
        default: return c
        }
    }

    private func visibleTags(_ tags: [String]) -> [String] {
        tags.filter { t in
            let v = t.trimmingCharacters(in: .whitespaces)
            if v.isEmpty { return false }
            if v.range(of: "^TOP\\d+$", options: [.regularExpression, .caseInsensitive]) != nil { return false }
            if v.range(of: "^#\\d+$", options: .regularExpression) != nil { return false }
            return true
        }
    }

    private func personTagText(_ t: String) -> String {
        t.replacingOccurrences(of: "^([0-9]{4})仍", with: "$1 仍", options: .regularExpression)
    }

    private func detailWindowBar(_ p: PersonDetail) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Text("观察周期").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                Text("切换后温度、聊天统计与关系趋势一起更新")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                Spacer()
            }
            FlowLayout(spacing: 6) {
                ForEach(windowOptions, id: \.key) { opt in
                    let active = model.detailWindow == opt.key
                    Button {
                        model.changeWindow(opt.key)
                    } label: {
                        Text(opt.label)
                            .font(.system(size: 11.5, weight: active ? .semibold : .regular))
                            .foregroundStyle(active ? Palette.accentInk : Palette.ink2)
                            .padding(.horizontal, 10)
                            .frame(height: 26)
                            .background(Capsule().fill(active ? Palette.accentSoft : Palette.surface))
                            .overlay(Capsule().stroke(active ? Palette.accentLine : Palette.border, lineWidth: 1))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("观察周期：\(opt.label)")
                    .accessibilityAddTraits(active ? .isSelected : [])
                }
            }
        }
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

    private func jumpToSearchByName(_ p: PersonDetail) {
        app.section = .search
        app.search.closeContext()
        app.search.query = p.title
        app.search.mode = .auto
        app.search.performSearch()
    }

    // MARK: Temperature

    private func temperatureCard(_ p: PersonDetail) -> some View {
        let rel = Int((p.relationIndex ?? 0).rounded())
        let emotion = p.emotionLabel ?? "—"
        return PersonSection(title: "彼此的温度", subtitle: p.windowLabel ?? "") {
            HStack(alignment: .center, spacing: 18) {
                ZStack {
                    Circle()
                        .stroke(Palette.surface3, lineWidth: 10)
                    Circle()
                        .trim(from: 0, to: max(0.02, min(1, CGFloat(rel) / 100)))
                        .stroke(LinearGradient(colors: [Palette.accentBrand, Palette.honey], startPoint: .bottomLeading, endPoint: .topTrailing),
                                style: StrokeStyle(lineWidth: 10, lineCap: .round))
                        .rotationEffect(.degrees(-90))
                    VStack(spacing: 0) {
                        Text("\(rel)")
                            .font(.system(size: 26, weight: .semibold))
                            .foregroundStyle(Palette.ink)
                        Text("关系指数").font(.system(size: 9.5)).foregroundStyle(Palette.ink3)
                    }
                }
                .frame(width: 96, height: 96)
                VStack(alignment: .leading, spacing: 7) {
                    HStack(spacing: 6) {
                        TagBadge(text: "情绪：\(emotion)", style: .honey)
                        if let rank = p.closenessRank, rank > 0 {
                            TagBadge(text: "亲近度 #\(rank)", style: .neutral)
                        }
                        if let e = p.emotionIndex {
                            TagBadge(text: "情绪指数 \(Int(e.rounded()))", style: .neutral)
                        }
                    }
                    Text("关系指数综合了互动频率、情绪温度与联系连续性；互动指数看双向交流是否均衡。")
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                        .fixedSize(horizontal: false, vertical: true)
                    HStack(spacing: 14) {
                        miniMetric("互动指数", p.interactionIndex)
                        miniMetric("联系指数", p.contactIndex)
                        miniMetric("负面指数", p.negativeIndex)
                        miniMetric("联系连续性", p.continuityFactor.map { $0 * 100 })
                    }
                }
            }
            VStack(spacing: 9) {
                metricBar("你 → TA · 关系", p.relationMeToThem, Palette.accentBrand)
                metricBar("TA → 你 · 关系", p.relationThemToMe, Palette.honey)
                metricBar("你 → TA · 互动", p.interactionMeToThem, Palette.accentBrand.opacity(0.72))
                metricBar("TA → 你 · 互动", p.interactionThemToMe, Palette.honey.opacity(0.82))
            }
            .padding(.top, 4)
            HStack(spacing: 14) {
                Text("有效互动 \(fmtDouble(p.totalInteraction))")
                Text("互惠度 \(fmtPercent(p.reciprocity))")
                if let days = p.inactiveDays {
                    Text("已有 \(Int(days.rounded())) 天没联系")
                } else {
                    Text("还没有联系记录")
                }
                Spacer()
            }
            .font(TypeScale.xs)
            .foregroundStyle(Palette.ink3)
        }
    }

    private func miniMetric(_ label: String, _ value: Double?) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(value.map { String(Int($0.rounded())) } ?? "—")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(Palette.ink)
            Text(label).font(.system(size: 10)).foregroundStyle(Palette.ink3)
        }
    }

    private func metricBar(_ label: String, _ value: Double?, _ color: Color) -> some View {
        let v = max(0, min(100, value ?? 0))
        return HStack(spacing: 8) {
            Text(label).font(TypeScale.xs).foregroundStyle(Palette.ink2).frame(width: 108, alignment: .leading)
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Palette.surface3)
                    Capsule().fill(color).frame(width: max(2, geo.size.width * CGFloat(v / 100)))
                }
            }
            .frame(height: 7)
            Text(String(Int(v.rounded()))).font(TypeScale.xs).foregroundStyle(Palette.ink3).frame(width: 26, alignment: .trailing)
        }
    }

    private func fmtDouble(_ v: Double?) -> String {
        guard let v else { return "—" }
        if v >= 100 { return String(Int(v.rounded())) }
        return String(format: "%.1f", v)
    }

    private func fmtPercent(_ v: Double?) -> String {
        guard let v else { return "—" }
        return String(format: "%.0f%%", v * 100)
    }

    // MARK: Trend

    private func trendCard(_ p: PersonDetail) -> some View {
        let points = (p.trend?.months ?? []).filter { ($0.hasData ?? true) }
        return PersonSection(title: "关系趋势", subtitle: p.trend?.windowLabel ?? p.windowLabel ?? "") {
            if points.count >= 2 {
                PersonTrendChart(points: points)
                    .frame(height: 210)
                HStack(spacing: 14) {
                    legendDot("关系指数", Palette.accentBrand)
                    legendDot("互动指数", Palette.info)
                    legendDot("情绪温度", Palette.honey)
                    Spacer()
                    if let last = points.last {
                        Text("最新：关系 \(Int((last.relationIndex ?? 0).rounded())) · 互动 \(Int((last.interactionIndex ?? 0).rounded()))")
                            .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    }
                }
            } else {
                VStack(spacing: 6) {
                    Image(systemName: "chart.xyaxis.line")
                        .font(.system(size: 24))
                        .foregroundStyle(Palette.ink3)
                    Text("这个范围里还没有足够的趋势数据").font(TypeScale.small).foregroundStyle(Palette.ink2)
                    Text("换一个观察周期，或者等更多聊天记录整理进来后再看。").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 22)
            }
        }
    }

    private func legendDot(_ label: String, _ color: Color) -> some View {
        HStack(spacing: 5) {
            Circle().fill(color).frame(width: 7, height: 7)
            Text(label).font(TypeScale.xs).foregroundStyle(Palette.ink3)
        }
    }

    // MARK: AI

    private func aiSection(_ p: PersonDetail) -> some View {
        PersonSection(title: "人物印象", subtitle: "关系 · 称呼 · 关于 TA 的故事") {
            if model.aiGenerating {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("AI 生成中…").font(TypeScale.small).foregroundStyle(Palette.ink2)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 16)
            } else if let ai = p.ai, let r = ai.result, let relLabel = r.relationshipLabel, !relLabel.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    HStack(spacing: 8) {
                        TagBadge(text: relLabel, style: .accent)
                        if let closeness = r.closeness {
                            Text("亲近程度 \(Int(closeness.rounded()))").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                        }
                        Spacer()
                    }
                    if let summary = r.summary, !summary.isEmpty {
                        Text(summary).font(.system(size: 13.5, weight: .medium)).foregroundStyle(Palette.ink)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if let they = r.howTheyCallMe, !they.isEmpty {
                        aiTermRow("TA 怎么叫你", they)
                    }
                    if let me = r.howICallThem, !me.isEmpty {
                        aiTermRow("你怎么叫 TA", me)
                    }
                    if let story = r.story, !story.isEmpty {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("关于 TA 的故事").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                            Text(story).font(TypeScale.small).foregroundStyle(Palette.ink2)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    if let evidence = r.evidence, !evidence.isEmpty {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("依据的聊天片段").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                            ForEach(Array(evidence.prefix(6).enumerated()), id: \.offset) { _, line in
                                HStack(alignment: .top, spacing: 6) {
                                    Text("·").foregroundStyle(Palette.accentInk)
                                    Text(line).font(TypeScale.xs).foregroundStyle(Palette.ink2)
                                        .fixedSize(horizontal: false, vertical: true)
                                }
                            }
                        }
                        .padding(10)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                    }
                    HStack(spacing: 8) {
                        Text("由 \(PushFormat.modelBrand(ai.model)) 生成" + (aiTimeText(ai.updatedAt)?.isEmpty == false ? " · \(aiTimeText(ai.updatedAt) ?? "")" : ""))
                            .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        Spacer()
                        Button("重新生成人物印象") { aiConfirm = true }
                            .buttonStyle(GhostButtonStyle(size: .small))
                            .accessibilityLabel("重新生成人物印象")
                    }
                }
            } else {
                VStack(alignment: .leading, spacing: 10) {
                    Text("还没有人物印象。可以让 AI 读一读你们聊过的一些片段，写下 TA 怎么叫你、你们的关系和几件小事。聊天摘录会发给你在“AI 模型”里设置的服务，结果只保存在本机。")
                        .font(TypeScale.small)
                        .foregroundStyle(Palette.ink2)
                        .fixedSize(horizontal: false, vertical: true)
                    Button {
                        aiConfirm = true
                    } label: {
                        Label("生成人物印象", systemImage: "sparkles")
                    }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                    .accessibilityLabel("生成人物印象")
                }
            }
            if let err = model.aiError, !err.isEmpty {
                Text(err).font(TypeScale.xs).foregroundStyle(Palette.danger).lineLimit(3)
            }
        }
    }

    private func aiTermRow(_ title: String, _ terms: [String]) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(TypeScale.xs).foregroundStyle(Palette.ink3)
            FlowLayout(spacing: 6) {
                ForEach(terms, id: \.self) { t in
                    Text(t).font(TypeScale.xs).foregroundStyle(Palette.accentInk)
                        .padding(.horizontal, 8).frame(height: 24)
                        .background(Capsule().fill(Palette.accentSoft))
                }
            }
        }
    }

    private func aiTimeText(_ ts: Int?) -> String? {
        guard let ts else { return nil }
        let d = Date(timeIntervalSince1970: TimeInterval(ts))
        return TreemoirDateFormat.string(from: d, format: "M 月 d 日")
    }

    // MARK: Stats

    private func statsSection(_ p: PersonDetail) -> some View {
        let st = p.stats
        let ws = p.windowStats
        let total = ws?.total ?? st?.total ?? 0
        let me = ws?.me ?? st?.me ?? 0
        let other = ws?.other ?? (total - me)
        let first = ((ws?.first?.isEmpty == false) ? ws?.first : st?.first) ?? "—"
        let last = ((ws?.last?.isEmpty == false) ? ws?.last : st?.last) ?? "—"
        let activeCell: (String, String, String) = {
            if let ws {
                if ws.unit == "day" {
                    return (PushFormat.niceNumber(ws.activeDays ?? 0), "活跃天数", "天")
                }
                return (PushFormat.niceNumber(ws.activeMonths ?? 0), "活跃月份", "个月")
            }
            return ((st?.activeDays ?? 0) > 0 ? PushFormat.niceNumber(st?.activeDays) : "—", "活跃天数", "天")
        }()
        let cells: [(String, String, String)] = [
            (PushFormat.niceNumber(total), "单聊消息", "条"),
            (PushFormat.niceNumber(me), "你发出", "条"),
            (PushFormat.niceNumber(other), "对方发出", "条"),
            ("\(first) → \(last)", "首末联系", ""),
            activeCell,
            (PushFormat.niceNumber(st?.groups ?? p.groups?.count), "共同群", "个"),
        ]
        let periodLabel = p.windowLabel ?? "近 12 个月"
        return PersonSection(title: "聊天统计", subtitle: "当前观察周期：\(periodLabel) · 只统计本机索引里的聊天") {
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 112), spacing: 10)], spacing: 10) {
                ForEach(Array(cells.enumerated()), id: \.offset) { _, c in
                    VStack(alignment: .leading, spacing: 3) {
                        Text(c.0).font(.system(size: 16, weight: .semibold)).foregroundStyle(Palette.ink).lineLimit(1).minimumScaleFactor(0.7)
                        Text(c.1).font(TypeScale.xs).foregroundStyle(Palette.ink2)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
                }
            }
        }
    }

    // MARK: Fields

    private func humanizedFieldSections(_ p: PersonDetail) -> [(key: String, lines: [String])] {
        var out: [(key: String, lines: [String])] = []
        for sec in p.fieldSections {
            let lines = sec.lines.map(humanizeFieldLine).filter { !$0.isEmpty }
            if !lines.isEmpty { out.append((sec.key, lines)) }
        }
        return out
    }

    /// Turns legacy algorithm wording stored in old profile fields into plain language.
    private func humanizeFieldLine(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty else { return "" }
        s = s.replacingOccurrences(of: "微信账号主人；本机索引的“我”", with: "你：这台 Mac 上当前登录的微信账号")
        s = s.replacingOccurrences(of: "微信账号主人；本机索引的\"我\"", with: "你：这台 Mac 上当前登录的微信账号")
        if s.hasPrefix("微信账号主人") {
            s = s.replacingOccurrences(of: "微信账号主人", with: "你：这台 Mac 上当前登录的微信账号")
            s = s.replacingOccurrences(of: "；?本机索引的[“\"]我[”\"]", with: "", options: .regularExpression)
        }
        s = s.replacingOccurrences(of: "中位\\s*\\d+\\s*字", with: "", options: .regularExpression)
        s = s.replacingOccurrences(of: "\\d+(?:\\.\\d+)?\\s*秒能读完的短句", with: "", options: .regularExpression)
        let numerals: [(String, String)] = [
            ("一", "1"), ("二", "2"), ("两", "2"), ("三", "3"), ("四", "4"),
            ("五", "5"), ("六", "6"), ("七", "7"), ("八", "8"), ("九", "9"), ("十", "10"),
        ]
        for (cn, digit) in numerals {
            s = s.replacingOccurrences(of: "\(cn)个称呼", with: "\(digit) 个称呼")
        }
        s = s.replacingOccurrences(of: "[；;]\\s*[；;]+", with: "；", options: .regularExpression)
        s = s.replacingOccurrences(of: "^[；;，,\\s]+|[；;，,\\s]+$", with: "", options: .regularExpression)
        return s
    }

    private func fieldsSection(_ p: PersonDetail) -> some View {
        let sections = humanizedFieldSections(p)
        return PersonSection(title: "人物档案", subtitle: sections.isEmpty ? "" : "\(sections.count) 个分段") {
            if sections.isEmpty {
                Text("还没有结构化档案，点右上角“编辑”补充身份、家庭、职业、关系与关键事件。")
                    .font(TypeScale.small)
                    .foregroundStyle(Palette.ink3)
            } else {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 280), spacing: 10, alignment: .top)], spacing: 10) {
                    ForEach(Array(sections.enumerated()), id: \.offset) { _, sec in
                        VStack(alignment: .leading, spacing: 6) {
                            Text(sec.key).font(TypeScale.smallMedium).foregroundStyle(Palette.accentInk)
                            if sec.lines.count > 1 {
                                VStack(alignment: .leading, spacing: 4) {
                                    ForEach(Array(sec.lines.enumerated()), id: \.offset) { _, line in
                                        HStack(alignment: .top, spacing: 5) {
                                            Text("·").foregroundStyle(Palette.ink3)
                                            Text(line).font(TypeScale.xs).foregroundStyle(Palette.ink).fixedSize(horizontal: false, vertical: true)
                                        }
                                    }
                                }
                            } else {
                                Text(sec.lines.first ?? "").font(TypeScale.xs).foregroundStyle(Palette.ink).fixedSize(horizontal: false, vertical: true)
                            }
                        }
                        .padding(12)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
                    }
                }
            }
        }
    }

    // MARK: Aliases / groups / relationships / evidence

    private func aliasesSection(_ p: PersonDetail) -> some View {
        let aliases = (p.aliases ?? []).filter { a in
            guard let alias = a.alias, !alias.isEmpty else { return false }
            if (a.kind ?? "").lowercased() == "wechat_id" { return false }
            if alias.lowercased().hasPrefix("wxid_") && alias == p.wxid { return false }
            return true
        }
        return Group {
            if !aliases.isEmpty {
                PersonSection(title: "称呼与别名", subtitle: "\(aliases.count) 个") {
                    FlowLayout(spacing: 6) {
                        ForEach(aliases, id: \.stableId) { a in
                            let label = aliasKindLabel(a.kind)
                            let text = (a.alias ?? "").replacingOccurrences(of: "^wxid_[A-Za-z0-9_\\-]+$", with: "某位联系人", options: [.regularExpression, .caseInsensitive])
                            HStack(spacing: 4) {
                                Text(text).font(TypeScale.xs).foregroundStyle(Palette.ink)
                                if let count = a.count, count > 0 {
                                    Text("×\(PushFormat.niceNumber(count))").font(.system(size: 10)).foregroundStyle(Palette.ink3)
                                }
                                if !label.isEmpty {
                                    Text(label).font(.system(size: 10)).foregroundStyle(Palette.ink3)
                                }
                            }
                            .padding(.horizontal, 8)
                            .frame(height: 26)
                            .background(Capsule().fill(Palette.surface2))
                            .overlay(Capsule().stroke(Palette.border, lineWidth: 1))
                        }
                    }
                }
            }
        }
    }

    private func aliasKindLabel(_ kind: String?) -> String {
        switch kind {
        case "remark", "note": return "备注"
        case "real_name": return "真名"
        case "alias": return "别名"
        case "group_nick", "group_nickname", "group": return "群昵称"
        default: return ""
        }
    }

    private func groupsSection(_ p: PersonDetail) -> some View {
        let groups = p.groups ?? []
        return Group {
            if !groups.isEmpty {
                PersonSection(title: "关联群聊", subtitle: "\(groups.count) 个") {
                    VStack(spacing: 0) {
                        ForEach(Array(groups.prefix(18).enumerated()), id: \.offset) { idx, g in
                            HStack(spacing: 8) {
                                Image(systemName: "person.3")
                                    .font(.system(size: 11))
                                    .foregroundStyle(Palette.ink3)
                                Text(sanitizePersonName(g.groupName ?? g.chatId ?? "群聊"))
                                    .font(TypeScale.xs)
                                    .foregroundStyle(Palette.ink)
                                    .lineLimit(1)
                                Spacer()
                                Text(((g.rank ?? 0) > 0 ? "第 \(g.rank ?? 0) · " : "") + "\(PushFormat.niceNumber(g.msgCount)) 条")
                                    .font(TypeScale.xs)
                                    .foregroundStyle(Palette.ink3)
                            }
                            .padding(.horizontal, 10)
                            .frame(height: 32)
                            if idx < min(groups.count, 18) - 1 {
                                Rectangle().fill(Palette.border).frame(height: 1)
                            }
                        }
                    }
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
                    if groups.count > 18 {
                        Text("仅展示发言量最高的 18 个群，共 \(groups.count) 个。").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    }
                }
            }
        }
    }

    private func relationshipsSection(_ p: PersonDetail) -> some View {
        let rels = p.relationships ?? []
        return PersonSection(title: "人物关系备注", subtitle: "\(rels.count) 条") {
            if rels.isEmpty {
                Text("关系备注只保存在这台 Mac 上，不会改动微信聊天。")
                    .font(TypeScale.small).foregroundStyle(Palette.ink3)
            } else {
                VStack(spacing: 6) {
                    ForEach(rels, id: \.stableId) { r in
                        HStack(alignment: .top, spacing: 8) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("\(r.otherName ?? r.targetName ?? "—") · \(r.label ?? r.kindLabel ?? r.kind ?? "关系")")
                                    .font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                                if let note = r.note, !note.isEmpty {
                                    Text(note).font(TypeScale.xs).foregroundStyle(Palette.ink2).lineLimit(3)
                                }
                            }
                            Spacer(minLength: 4)
                            if let tier = r.tier, !tier.isEmpty {
                                TagBadge(text: tier, style: .neutral)
                            }
                            Button("编辑") {
                                editingRelation = r
                                showRelationSheet = true
                            }
                            .buttonStyle(GhostButtonStyle(size: .small))
                            .accessibilityLabel("编辑关系备注")
                            Button("删除") { deleteRelationTarget = r }
                                .buttonStyle(GhostButtonStyle(size: .small))
                                .accessibilityLabel("删除关系备注")
                        }
                        .padding(10)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
                    }
                }
            }
            Button {
                editingRelation = nil
                showRelationSheet = true
            } label: {
                Label("添加关系备注", systemImage: "plus")
            }
            .buttonStyle(GhostButtonStyle(size: .small))
        }
    }

    private func evidenceSection(_ p: PersonDetail) -> some View {
        let lines = (p.evidence ?? []).filter { !$0.isEmpty }
        return Group {
            if !lines.isEmpty {
                PersonSection(title: "依据：聊天原文", subtitle: "\(lines.count) 条") {
                    VStack(alignment: .leading, spacing: 5) {
                        ForEach(Array(lines.prefix(10).enumerated()), id: \.offset) { _, line in
                            HStack(alignment: .top, spacing: 6) {
                                Text("·").foregroundStyle(Palette.ink3)
                                Text(line).font(TypeScale.xs).foregroundStyle(Palette.ink2).fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                }
            }
        }
    }
}

// MARK: - Section container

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

// MARK: - Person row / avatar

struct PersonRowView: View {
    let person: PersonSummary
    let selected: Bool
    let action: () -> Void
    @State private var hovering = false
    @FocusState private var focused: Bool

    var body: some View {
        Button(action: action) {
            HStack(spacing: 10) {
                PersonAvatar(summary: person, size: 36)
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 5) {
                        Text(person.title)
                            .font(.system(size: 13, weight: selected ? .semibold : .medium))
                            .foregroundStyle(Palette.ink)
                            .lineLimit(1)
                        if let rank = person.rank, person.isSelf != true, rank > 0 {
                            Text("#\(rank)").font(.system(size: 10)).foregroundStyle(Palette.ink3)
                        }
                    }
                    HStack(spacing: 4) {
                        Circle().fill(affiliationColor(person)).frame(width: 6, height: 6)
                        Text(person.subtitle.isEmpty ? "还没标注" : person.subtitle)
                            .font(TypeScale.xs)
                            .foregroundStyle(Palette.ink3)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 4)
                VStack(alignment: .trailing, spacing: 2) {
                    Text(person.total.map { "\(PushFormat.niceNumber($0)) 条" } ?? (person.chatId == nil ? "还没单聊过" : "—"))
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(Palette.ink2)
                        .lineLimit(1)
                    if let last = person.stats?.last, !last.isEmpty {
                        Text("最近 \(last)").font(.system(size: 10.5)).foregroundStyle(Palette.ink3)
                    } else if let tag = person.tags?.first {
                        Text(tag).font(.system(size: 10.5)).foregroundStyle(Palette.ink3).lineLimit(1)
                    }
                }
            }
            .padding(.horizontal, 9)
            .padding(.vertical, 8)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                    .fill(selected ? Palette.accentSoft : (hovering ? Palette.surface2 : Color.clear))
            )
            .overlay(
                RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                    .stroke(focused ? Palette.accent : Color.clear, lineWidth: 1.8)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .focused($focused)
        .onHover { hovering = $0 }
        .accessibilityLabel("\(person.title)，\(person.subtitle)，\(person.total.map { "\($0) 条消息" } ?? "")")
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

    private func shortLabel(_ p: PersonTrendPoint) -> String {
        let raw = p.key ?? p.ym ?? ""
        if let m = raw.range(of: "^(\\d{4})-(\\d{2})$", options: .regularExpression) {
            let s = String(raw[m])
            let parts = s.split(separator: "-")
            if parts.count == 2 { return "\(Int(parts[1]) ?? 0)月" }
        }
        return p.label ?? raw
    }

    var body: some View {
        Chart {
            ForEach(Array(points.enumerated()), id: \.offset) { idx, p in
                if let v = p.relationIndex {
                    LineMark(x: .value("时间", idx), y: .value("关系指数", v), series: .value("指标", "关系指数"))
                        .foregroundStyle(Palette.accentBrand)
                        .lineStyle(StrokeStyle(lineWidth: 2.2, lineCap: .round, lineJoin: .round))
                        .interpolationMethod(.catmullRom)
                    PointMark(x: .value("时间", idx), y: .value("关系指数", v))
                        .foregroundStyle(Palette.accentBrand)
                        .symbolSize(18)
                }
                if let v = p.interactionIndex {
                    LineMark(x: .value("时间", idx), y: .value("互动指数", v), series: .value("指标", "互动指数"))
                        .foregroundStyle(Palette.info)
                        .lineStyle(StrokeStyle(lineWidth: 1.8, lineCap: .round, lineJoin: .round))
                        .interpolationMethod(.catmullRom)
                }
                if let v = p.emotionIndex {
                    LineMark(x: .value("时间", idx), y: .value("情绪温度", v), series: .value("指标", "情绪温度"))
                        .foregroundStyle(Palette.honey)
                        .lineStyle(StrokeStyle(lineWidth: 1.5, dash: [4, 3]))
                        .interpolationMethod(.catmullRom)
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
        .accessibilityLabel("关系趋势折线图")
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
                    Text("手动开启后才会计算，仅对这位人物生效").font(.system(size: 10)).foregroundStyle(Palette.ink3)
                }
            }
            .toggleStyle(.switch)
            .controlSize(.small)
            .accessibilityLabel("显示爱情指数（手动开启后才会计算）")
            Spacer()
            Text(loveEnabled ? "已开启" : "默认关闭")
                .font(TypeScale.xs)
                .foregroundStyle(loveEnabled ? Palette.accentInk : Palette.ink3)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
    }

    private func friendshipBars(_ d: PersonDimensionPoint) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("友情 · 4 个侧面").font(TypeScale.xs).foregroundStyle(Palette.ink3)
            dimBar("共同经历", d.experience, accentColor)
            dimBar("共同兴趣", d.interests, accentColor)
            dimBar("相互支持陪伴", d.support, accentColor)
            dimBar("相同价值观", d.valuesScore, accentColor)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func loveBars(_ d: PersonDimensionPoint, eligible: Bool) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("爱情 · 3 个侧面").font(TypeScale.xs).foregroundStyle(Palette.ink3)
            if eligible {
                dimBar("生理/亲密吸引", d.physical, Palette.accentBrand)
                dimBar("道德与安全感", d.moral, Palette.accentBrand)
                dimBar("友谊基础", d.friendshipTotal, Palette.accentBrand)
            } else {
                Text("没有爱情").font(TypeScale.xs).foregroundStyle(Palette.ink3)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    var body: some View {
        PersonSection(title: loveEnabled ? "友情与爱情的 7 个侧面" : "友情指数 · 4 个侧面",
                      subtitle: latest.map { "\(quarterLabel($0.period ?? dims.period)) · 可信程度 \(confidenceLabel($0.confidence))" } ?? "") {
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
                if loveEnabled ? trend.filter({ $0.friendshipTotal != nil }).count >= 2 : trend.filter({ $0.friendshipTotal != nil }).count >= 2 {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(loveEnabled ? "每季度变化曲线 · 滚动近 12 个月数据，每季度更新" : "友情季度变化曲线 · 滚动近 12 个月数据，每季度更新")
                            .font(TypeScale.xs)
                            .foregroundStyle(Palette.ink3)
                        DimensionTrendChart(points: trend, showLove: loveEnabled)
                            .frame(height: 130)
                        HStack(spacing: 14) {
                            HStack(spacing: 5) { Circle().fill(accentColor).frame(width: 7, height: 7); Text("友情").font(TypeScale.xs).foregroundStyle(Palette.ink3) }
                            if loveEnabled {
                                HStack(spacing: 5) { Circle().fill(Palette.accentBrand).frame(width: 7, height: 7); Text("爱情").font(TypeScale.xs).foregroundStyle(Palette.ink3) }
                            }
                        }
                    }
                    .padding(.top, 4)
                } else {
                    Text("目前只有 1 个季度快照；下一次季度评估后自动生成变化曲线。")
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
                     ? "每季度根据近 12 个月的聊天自动评估一次，仅供关系观察；爱情指数只对这位人物按需计算。"
                     : "每季度根据近 12 个月的聊天自动评估一次，仅供关系观察；证据较少时会标为可信程度低。")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3)
            } else {
                Text("还没有足够的季度维度数据；整理更多聊天后再来看。")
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

struct DimensionTrendChart: View {
    let points: [PersonDimensionPoint]
    let showLove: Bool

    var body: some View {
        Chart {
            ForEach(Array(points.enumerated()), id: \.offset) { idx, p in
                if let v = p.friendshipTotal {
                    LineMark(x: .value("季度", idx), y: .value("友情", v), series: .value("指标", "友情"))
                        .foregroundStyle(Palette.success)
                        .lineStyle(StrokeStyle(lineWidth: 2))
                        .interpolationMethod(.catmullRom)
                    PointMark(x: .value("季度", idx), y: .value("友情", v))
                        .foregroundStyle(Palette.success)
                        .symbolSize(14)
                }
                if showLove, let v = p.loveTotal {
                    LineMark(x: .value("季度", idx), y: .value("爱情", v), series: .value("指标", "爱情"))
                        .foregroundStyle(Palette.accentBrand)
                        .lineStyle(StrokeStyle(lineWidth: 1.8))
                        .interpolationMethod(.catmullRom)
                }
            }
        }
        .chartYScale(domain: 0...100)
        .chartXAxis {
            AxisMarks(values: .automatic(desiredCount: 5)) { value in
                AxisGridLine().foregroundStyle(Palette.border)
                AxisValueLabel {
                    if let idx = value.as(Int.self), points.indices.contains(idx) {
                        Text(String((points[idx].period ?? "").suffix(7)))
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
        .accessibilityLabel(showLove ? "友情与爱情季度变化曲线" : "友情季度变化曲线")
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
        ("friend", "朋友 / 死党"), ("work", "职场"), ("old", "旧部"), ("other", "还没标注"),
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

    @State private var scope = "curated"
    @State private var limitText = "50"
    @State private var force = false
    @State private var confirmStart = false
    @State private var starting = false
    @State private var errorText: String?

    private let scopes: [(String, String)] = [
        ("curated", "重点人物（有档案 / 关系分类）"),
        ("contacts", "全部私聊联系人"),
        ("all", "全部人物（会比较慢）"),
    ]

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("批量生成人物印象").font(TypeScale.section).foregroundStyle(Palette.ink)
                Spacer()
                Button("关闭") { isPresented = false }.buttonStyle(GhostButtonStyle(size: .small))
            }
            .padding(.horizontal, 18).frame(height: 52)
            .overlay(alignment: .bottom) { Rectangle().fill(Palette.border).frame(height: 1) }
            VStack(alignment: .leading, spacing: 12) {
                Text("使用「消息推送 → AI 模型」里设置的模型；只把所选人物的聊天摘录与统计发给你配置的 AI 服务，结果只保存在本机。生成关系定位、称呼和关于 TA 的故事。")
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
                HStack {
                    Button("刷新状态") {
                        Task { await model.loadAIJob(); if let job = model.aiJob { errorText = job.lastError } }
                    }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    Spacer()
                    Button(starting ? "提交中…" : "开始生成") { confirmStart = true }
                        .buttonStyle(PrimaryButtonStyle(size: .small))
                        .disabled(starting)
                }
            }
            .padding(18)
        }
        .frame(width: 560, height: 440)
        .background(Palette.bg)
        .onAppear { Task { await model.loadAIJob() } }
        .alert("开始批量生成人物印象？", isPresented: $confirmStart) {
            Button("取消", role: .cancel) {}
            Button("开始生成") { start() }
        } message: {
            Text("会把所选人物的聊天摘录与统计发给你配置的 AI 服务，可能需要较长时间；结果只保存在本机。")
        }
    }

    private func scopeLabel(_ scope: String?) -> String {
        scopes.first(where: { $0.0 == (scope ?? "") })?.1 ?? (scope ?? "—")
    }

    private func start() {
        let limit = Int(limitText.trimmingCharacters(in: .whitespacesAndNewlines))
        starting = true
        errorText = nil
        Task {
            do {
                let res = try await model.api.peopleAIBatch(scope: scope, limit: limit, force: force)
                model.aiJob = res.job
                if res.ok == true {
                    app.toast("已开始生成人物印象：共 \(res.total ?? 0) 人", style: .ok)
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
