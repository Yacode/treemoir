import SwiftUI

// MARK: - Main push page

struct PushView: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: PushModel
    @ObservedObject private var dbg = DebugBus.shared

    @State private var showKindChooser = false
    @State private var showTaskWizard = false
    @State private var wizardKind = "session"
    @State private var editingTask: PushTask?
    @State private var copyAsNew = false

    @State private var confirmRunTask: PushTask?
    @State private var confirmDeleteTask: PushTask?
    @State private var confirmPreviewTask: PushTask?

    @State private var previewTask: PushTask?
    @State private var previewResult: PushPreviewResponse?
    @State private var previewLoadingTaskId: Int?
    @State private var showPreviewSheet = false

    @State private var confirmResendRun: PushRun?

    @State private var showLLMEditor = false
    @State private var editingLLM: LLMProfile?
    @State private var deleteLLMTarget: LLMProfile?
    @State private var confirmTestLLM: LLMProfile?
    @State private var llmTestResults: [Int: PushTestAllResult] = [:]

    @State private var showBarkEditor = false
    @State private var editingBark: BarkProfile?
    @State private var deleteBarkTarget: BarkProfile?
    @State private var confirmTestBark: BarkProfile?
    @State private var barkImportText = ""
    @State private var barkParseResult: BarkParseResponse?
    @State private var barkImportResult: BarkImportResponse?
    @State private var confirmImportBark = false
    @State private var barkParsing = false
    @State private var barkImporting = false
    @FocusState private var barkImportFocused: Bool

    @State private var historyTaskFilter: Int = 0
    @State private var historyStatusFilter = ""
    @State private var expandedRuns: Set<Int> = []
    @State private var debugApplied = false

    private var tab: PushTab {
        get { app.pushTab }
        nonmutating set { app.pushTab = newValue }
    }

    var body: some View {
        alertsB
    }

    private var baseView: some View {
        VStack(spacing: 0) {
            header
            Divider().overlay(Palette.border)
            if model.loading && model.state == nil {
                VStack(spacing: 10) {
                    ProgressView().controlSize(.small)
                    Text("正在读取推送设置…").font(TypeScale.small).foregroundStyle(Palette.ink3)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let err = model.error, model.state == nil {
                VStack(spacing: 10) {
                    Image(systemName: "bell.slash")
                        .font(.system(size: 34))
                        .foregroundStyle(Palette.ink3)
                    Text("推送设置暂时没读出来").font(TypeScale.section).foregroundStyle(Palette.ink)
                    Text(err).font(TypeScale.small).foregroundStyle(Palette.ink2).multilineTextAlignment(.center).lineLimit(3)
                    Button("重试") { Task { await model.load() } }
                        .buttonStyle(PrimaryButtonStyle(size: .small))
                }
                .padding(30)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                payload
            }
        }
        .background(Palette.bg)
        .onAppear {
            handlePushAppear()
        }
        .onChange(of: model.loadedOnce) { _, loaded in
            if loaded {
                applyDebugBus()
                scheduleDebugHooks(after: 0.6)
            }
        }
        .onChange(of: dbg.revision) { _, _ in applyDebugBus() }
        .onChange(of: model.actionMessage) { _, newValue in
            guard let text = newValue, !text.isEmpty else { return }
            app.toast(text, style: model.actionStyle)
            model.actionMessage = nil
        }
    }

    private var taskSheets: some View {
        baseView
        .sheet(isPresented: $showKindChooser) {
            TaskKindChooserSheet { kind in
                showKindChooser = false
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                    openTaskEditor(task: nil, copy: false, kind: kind)
                }
            } onCancel: {
                showKindChooser = false
            }
            .environmentObject(app)
        }
        .sheet(isPresented: $showTaskWizard) {
            TaskWizardSheet(model: model, editing: editingTask, copyAsNew: copyAsNew,
                            kind: editingTask?.kind ?? wizardKind,
                            aiProfiles: model.llms, barkProfiles: model.barks,
                            isPresented: $showTaskWizard)
                .environmentObject(app)
        }
        .sheet(isPresented: $showPreviewSheet) {
            if let res = previewResult {
                PushPreviewSheet(task: previewTask, response: res, isPresented: $showPreviewSheet)
                    .environmentObject(app)
            }
        }
        .sheet(isPresented: $showLLMEditor) {
            LLMEditorSheet(model: model,
                           profile: editingLLM ?? (dbg.pushLLMEditor && !dbg.pushLLMNew ? model.llms.first : nil),
                           isPresented: $showLLMEditor)
                .environmentObject(app)
        }
        .sheet(isPresented: $showBarkEditor) {
            BarkEditorSheet(model: model,
                            profile: editingBark ?? (dbg.pushBarkEditor && !dbg.pushBarkNew ? model.barks.first : nil),
                            isPresented: $showBarkEditor)
                .environmentObject(app)
        }
    }

    private var confirmAlerts: some View {
        taskSheets
        .alert("现在推送一次？", isPresented: present($confirmRunTask)) {
            Button("取消", role: .cancel) { confirmRunTask = nil }
            Button("现在推送") {
                if let task = confirmRunTask {
                    confirmRunTask = nil
                    Task { await model.runTaskNow(task) }
                }
            }
        } message: {
            Text("会立刻读取「\(confirmRunTask?.displayName ?? "")」范围内的最新消息，用 AI 生成摘要并通过手机通知发送。")
        }
        .alert("删除这个推送任务？", isPresented: present($confirmDeleteTask)) {
            Button("取消", role: .cancel) { confirmDeleteTask = nil }
            Button("删除任务", role: .destructive) {
                if let task = confirmDeleteTask {
                    confirmDeleteTask = nil
                    Task { await model.deleteTask(task) }
                }
            }
        } message: {
            Text("「\(confirmDeleteTask?.displayName ?? "")」会被删除，无法恢复；历史运行记录会保留。")
        }
        .alert("生成摘要预览？", isPresented: present($confirmPreviewTask)) {
            Button("取消", role: .cancel) { confirmPreviewTask = nil }
            Button("生成预览") {
                if let task = confirmPreviewTask {
                    confirmPreviewTask = nil
                    previewLoadingTaskId = task.id
                    Task {
                        let res = await model.previewTask(task, from: nil, to: nil)
                        previewLoadingTaskId = nil
                        if let res {
                            previewTask = task
                            previewResult = res
                            showPreviewSheet = true
                        }
                    }
                }
            }
        } message: {
            Text("会读取任务范围内的消息，并用你配置的 AI 生成一份摘要预览；只在本机显示，不会发送到手机。")
        }
        .alert("再发送一次？", isPresented: present($confirmResendRun)) {
            Button("取消", role: .cancel) { confirmResendRun = nil }
            Button("再发送一次") {
                if let run = confirmResendRun {
                    confirmResendRun = nil
                    Task { await model.resendRun(run) }
                }
            }
        } message: {
            Text("会把这次摘要再次通过手机通知发到你的手机。")
        }
        .alert("测试全部线路？", isPresented: present($confirmTestLLM)) {
            Button("取消", role: .cancel) { confirmTestLLM = nil }
            Button("开始测试") {
                if let p = confirmTestLLM {
                    confirmTestLLM = nil
                    Task {
                        if let res = await model.testAllLLM(p) { llmTestResults[p.id] = res }
                    }
                }
            }
        } message: {
            Text("会按顺序向「\(confirmTestLLM?.displayName ?? "")」配置的 AI 服务发送最小测试请求，可能产生少量调用费用；不会发送任何聊天内容。")
        }
    }

    private var alertsB: some View {
        confirmAlerts
        .alert("删除这个 AI 模型？", isPresented: present($deleteLLMTarget)) {
            Button("取消", role: .cancel) { deleteLLMTarget = nil }
            Button("删除", role: .destructive) {
                if let p = deleteLLMTarget {
                    deleteLLMTarget = nil
                    Task { await model.deleteLLM(p) }
                }
            }
        } message: {
            Text("「\(deleteLLMTarget?.displayName ?? "")」的线路配置和保存在钥匙串里的密钥会被删除；使用它的推送任务需要重新选择 AI。")
        }
        .alert("发一条测试通知？", isPresented: present($confirmTestBark)) {
            Button("取消", role: .cancel) { confirmTestBark = nil }
            Button("发送测试通知") {
                if let b = confirmTestBark {
                    confirmTestBark = nil
                    Task { _ = await model.testBark(b) }
                }
            }
        } message: {
            Text("会通过「\(confirmTestBark?.displayName ?? "")」向你填写的 Bark 服务发送一条测试通知到手机。")
        }
        .alert("删除这个手机通知？", isPresented: present($deleteBarkTarget)) {
            Button("取消", role: .cancel) { deleteBarkTarget = nil }
            Button("删除", role: .destructive) {
                if let b = deleteBarkTarget {
                    deleteBarkTarget = nil
                    Task { await model.deleteBark(b) }
                }
            }
        } message: {
            Text("「\(deleteBarkTarget?.displayName ?? "")」的配置和保存在钥匙串里的设备码会被删除；使用它的推送任务需要重新选择手机通知。")
        }
        .alert("保存并发送测试？", isPresented: $confirmImportBark) {
            Button("取消", role: .cancel) {}
            Button("保存并发送测试") { importBark() }
        } message: {
            Text("会保存这个手机通知，并通过你填写的 Bark 服务发送一条测试通知到你的手机。")
        }
    }

    private func handlePushAppear() {
        if let rawTab = ProcessInfo.processInfo.environment["TREEMOIR_PUSH_TAB"],
           let parsedTab = PushTab(rawValue: rawTab) {
            app.pushTab = parsedTab
        }
        model.startIfNeeded()
        applyDebugBus()
        scheduleDebugHooks(after: 2.2)
    }

    private func scheduleDebugHooks(after seconds: Double) {
        let delayMs = Int(max(0.0, seconds) * 1000.0)
        let deadline: DispatchTime = .now() + .milliseconds(delayMs)
        DispatchQueue.main.asyncAfter(deadline: deadline) {
            applyDebugHooksIfNeeded()
        }
    }

    private func present<T>(_ binding: Binding<T?>) -> Binding<Bool> {
        Binding(get: { binding.wrappedValue != nil }, set: { if !$0 { binding.wrappedValue = nil } })
    }

    // MARK: Header / tabs

    private var header: some View {
        VStack(spacing: 0) {
            HStack(alignment: .center, spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("消息推送")
                        .font(.system(size: 26, weight: .semibold))
                        .foregroundStyle(Palette.ink)
                    Text("定时把重要的群聊和关键词，送到你手机上。")
                        .font(TypeScale.small)
                        .foregroundStyle(Palette.ink2)
                }
                Spacer()
                workerPill
                Button {
                    Task {
                        await model.reload()
                        app.toast("推送状态已刷新", style: .ok)
                    }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 12, weight: .semibold))
                }
                .buttonStyle(IconButtonStyle(size: 30))
                .help("刷新推送状态")
                .accessibilityLabel("刷新推送状态")
            }
            .padding(.horizontal, 24)
            .padding(.top, 16)
            .padding(.bottom, 10)
            tabsRow
        }
        .background(Palette.surface)
    }

    private var workerPill: some View {
        let w = model.worker
        let running = w?.running == true
        let text: String = {
            if running {
                if let next = w?.nextRunText, !next.isEmpty { return "定时推送正常 · 下次 \(PushFormat.friendlyTime(next))" }
                return "定时推送正常 · 暂无任务"
            }
            return "定时推送没有运行"
        }()
        return HStack(spacing: 6) {
            StatusDot(color: running ? Palette.success : Palette.danger)
            Text(text).font(TypeScale.xs).foregroundStyle(running ? Palette.ink2 : Palette.danger)
        }
        .padding(.horizontal, 10)
        .frame(height: 28)
        .background(Capsule().fill(Palette.surface2))
        .overlay(Capsule().stroke(Palette.border, lineWidth: 1))
        .help(w?.lastError ?? "")
        .accessibilityLabel(text)
    }

    private var tabsRow: some View {
        HStack(spacing: 4) {
            ForEach(PushTab.allCases) { t in
                let active = tab == t
                Button {
                    tab = t
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: t.icon).font(.system(size: 12, weight: .medium))
                        Text(t.title).font(.system(size: 13, weight: active ? .semibold : .regular))
                        Text(tabCount(t)).font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(active ? Palette.accentInk.opacity(0.8) : Palette.ink3)
                    }
                    .foregroundStyle(active ? Palette.accentInk : Palette.ink2)
                    .padding(.horizontal, 12)
                    .frame(height: 34)
                    .background(
                        RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                            .fill(active ? Palette.accentSoft : Color.clear)
                    )
                    .overlay(alignment: .bottom) {
                        if active { Rectangle().fill(Palette.accent).frame(height: 2).padding(.horizontal, 8) }
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("\(t.title)，\(tabCount(t)) 项")
                .accessibilityAddTraits(active ? .isSelected : [])
            }
            Spacer()
        }
        .padding(.horizontal, 20)
        .frame(height: 42)
    }

    private func tabCount(_ t: PushTab) -> String {
        switch t {
        case .tasks: return "\(model.tasks.count)"
        case .llm: return "\(model.llms.count)"
        case .bark: return "\(model.barks.count)"
        case .history: return "\(model.runs.count)"
        }
    }

    // MARK: Payload

    @ViewBuilder
    private var payload: some View {
        switch tab {
        case .tasks: tasksTab
        case .llm: llmTab
        case .bark: barkTab
        case .history: historyTab
        }
    }

    // MARK: Tasks tab

    private var tasksTab: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                if model.tasks.isEmpty {
                    setupStrip
                }
                HStack(alignment: .center, spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("推送任务").font(TypeScale.section).foregroundStyle(Palette.ink)
                        Text("选几个群聊或关键词，到点把摘要发到你手机上。").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    }
                    Spacer()
                    Button {
                        showKindChooser = true
                    } label: {
                        Label("新建推送任务", systemImage: "plus")
                    }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                    .accessibilityLabel("新建推送任务")
                }
                if model.tasks.isEmpty {
                    EmptyStateView(
                        illustration: "illust-firstrun",
                        title: "还没有推送任务",
                        message: "建一个任务，让重要的群聊摘要在固定时间发到你手机上。",
                        buttons: AnyView(
                            HStack(spacing: 8) {
                                Button {
                                    showKindChooser = true
                                } label: { Label("新建推送任务", systemImage: "plus") }
                                .buttonStyle(PrimaryButtonStyle(size: .small))
                                Button("先设置手机通知") { tab = .bark }
                                    .buttonStyle(GhostButtonStyle(size: .small))
                            }
                        )
                    )
                    .padding(.top, 10)
                } else {
                    ForEach(model.tasks) { task in
                        TaskCardView(task: task, model: model,
                                     previewLoading: previewLoadingTaskId == task.id,
                                     onPreview: { confirmPreviewTask = task },
                                     onEdit: {
                                         openTaskEditor(task: task, copy: false, kind: task.kind ?? "session")
                                     },
                                     onCopy: {
                                         openTaskEditor(task: task, copy: true, kind: task.kind ?? "session")
                                     },
                                     onRun: { confirmRunTask = task },
                                     onToggle: {
                                         Task { await model.toggleTask(task) }
                                     },
                                     onDelete: { confirmDeleteTask = task })
                    }
                }
            }
            .frame(maxWidth: 960, alignment: .leading)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 24)
            .padding(.top, 18)
            .padding(.bottom, 36)
        }
    }

    private var setupStrip: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("三步开始第一次推送").font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
            HStack(spacing: 8) {
                setupStep(index: 1, title: "设置 AI 模型",
                          desc: model.llms.isEmpty ? "让 AI 来写摘要" : "已设置 \(model.llms.count) 个",
                          done: !model.llms.isEmpty) { tab = .llm }
                setupStep(index: 2, title: "设置手机通知",
                          desc: model.barks.isEmpty ? "粘贴 Bark 链接即可" : "已设置 \(model.barks.count) 个",
                          done: !model.barks.isEmpty) { tab = .bark }
                setupStep(index: 3, title: "新建推送任务", desc: "选时间、会话或关键词", done: false) {
                    showKindChooser = true
                }
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusLg).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg).stroke(Palette.border, lineWidth: 1))
    }

    private func setupStep(index: Int, title: String, desc: String, done: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 7) {
                ZStack {
                    Circle().fill(done ? Palette.success : Palette.accentSoft).frame(width: 22, height: 22)
                    if done {
                        Image(systemName: "checkmark").font(.system(size: 10, weight: .bold)).foregroundStyle(.white)
                    } else {
                        Text("\(index)").font(.system(size: 11, weight: .semibold)).foregroundStyle(Palette.accentInk)
                    }
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text(title).font(TypeScale.xs).foregroundStyle(Palette.ink)
                    Text(desc).font(.system(size: 10.5)).foregroundStyle(Palette.ink3)
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 9)
            .frame(height: 44)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(title)，\(desc)")
    }

    // MARK: LLM tab

    private var llmTab: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                HStack(alignment: .center, spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("AI 模型").font(TypeScale.section).foregroundStyle(Palette.ink)
                        Text("人物故事/摘要会用这里配置的模型；远程模型只收到抽样聊天摘录（默认更保守上限并脱敏），本机模型不离开这台 Mac（速度/质量取决于你本机模型）。密钥只保存在这台 Mac 的钥匙串里。")
                            .font(TypeScale.xs).foregroundStyle(Palette.ink3).fixedSize(horizontal: false, vertical: true)
                    }
                    Spacer()
                    Button {
                        editingLLM = nil
                        showLLMEditor = true
                    } label: {
                        Label("添加 AI 模型", systemImage: "plus")
                    }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                    .accessibilityLabel("添加 AI 模型")
                }
                AIPrivacySettingsCard()
                AILocalGuideCard()
                if model.llms.isEmpty {
                    EmptyStateView(
                        illustration: "illust-firstrun",
                        title: "还没有设置 AI 模型",
                        message: "定时摘要和人物故事需要 AI 来写。填一个你常用的 AI 服务就可以开始。",
                        buttons: AnyView(
                            Button("添加 AI 模型") { editingLLM = nil; showLLMEditor = true }
                                .buttonStyle(PrimaryButtonStyle(size: .small))
                        )
                    )
                } else {
                    ForEach(model.llms) { p in
                        LLMCardView(profile: p,
                                    testResult: llmTestResults[p.id],
                                    onTestAll: { confirmTestLLM = p },
                                    onEdit: { editingLLM = p; showLLMEditor = true },
                                    onDelete: { deleteLLMTarget = p })
                    }
                }
            }
            .frame(maxWidth: 960, alignment: .leading)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 24)
            .padding(.top, 18)
            .padding(.bottom, 36)
        }
    }

    // MARK: Bark tab

    private var barkTab: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                HStack(alignment: .center, spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("手机通知").font(TypeScale.section).foregroundStyle(Palette.ink)
                        Text("在 iPhone 的 Bark App 首页复制推送链接，粘贴到这里就能自动识别。摘要会通过你填写的 Bark 服务发送。")
                            .font(TypeScale.xs).foregroundStyle(Palette.ink3).fixedSize(horizontal: false, vertical: true)
                    }
                    Spacer()
                    Button {
                        editingBark = nil
                        showBarkEditor = true
                    } label: {
                        Label("手动新建", systemImage: "plus")
                    }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                    .accessibilityLabel("手动新建手机通知")
                }
                barkImportBox
                if model.barks.isEmpty {
                    EmptyStateView(
                        illustration: "illust-firstrun",
                        title: "还没有设置手机通知",
                        message: "在手机上装好 Bark，把它的推送链接粘贴进来，就能收到摘要。"
                    )
                } else {
                    ForEach(model.barks) { p in
                        BarkCardView(profile: p,
                                     onTest: { confirmTestBark = p },
                                     onEdit: { editingBark = p; showBarkEditor = true },
                                     onDelete: { deleteBarkTarget = p })
                    }
                }
            }
            .frame(maxWidth: 960, alignment: .leading)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 24)
            .padding(.top, 18)
            .padding(.bottom, 36)
        }
    }

    private var barkImportBox: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("粘贴 Bark 推送链接").font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
            Text("在 Bark App 首页复制那条推送链接（形如 https://api.day.app/你的Key/测试），或者直接粘贴设备码。")
                .font(TypeScale.xs).foregroundStyle(Palette.ink3)
            HStack(spacing: 8) {
                TextField("粘贴 Bark 推送链接或设备码", text: $barkImportText)
                    .textFieldStyle(.plain)
                    .font(TypeScale.small)
                    .foregroundStyle(Palette.ink)
                    .focused($barkImportFocused)
                    .padding(.horizontal, 10)
                    .frame(height: 34)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                    .accessibilityLabel("Bark 推送链接或设备码")
                Button(barkParsing ? "识别中…" : "识别") { parseBark() }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    .disabled(barkParsing)
                    .accessibilityLabel("识别 Bark 链接")
                Button(barkImporting ? "识别并发送中…" : "保存并发送测试") {
                    let raw = barkImportText.trimmingCharacters(in: .whitespacesAndNewlines)
                    guard !raw.isEmpty else {
                        app.toast("请先粘贴 Bark 推送链接或设备码", style: .error)
                        barkImportFocused = true
                        return
                    }
                    confirmImportBark = true
                }
                .buttonStyle(PrimaryButtonStyle(size: .small))
                .disabled(barkImporting)
                .accessibilityLabel("保存并发送测试通知")
            }
            if let res = barkParseResult {
                if res.ok == true {
                    Text("已识别：\(res.isCustomServer == true ? "自建 Bark 服务" : "Bark 官方服务") · 设备码：\(res.maskedKey ?? "已识别")")
                        .font(TypeScale.xs).foregroundStyle(Palette.success)
                } else {
                    Text(res.error ?? "无法识别").font(TypeScale.xs).foregroundStyle(Palette.danger)
                }
            }
            if let res = barkImportResult {
                if res.ok == true {
                    Text("已识别并保存，测试通知已发出" + ((res.parsed?.maskedKey?.isEmpty == false) ? "（设备码 \(res.parsed?.maskedKey ?? "")）" : ""))
                        .font(TypeScale.xs).foregroundStyle(Palette.success)
                } else {
                    Text(res.message ?? res.error ?? "导入失败").font(TypeScale.xs).foregroundStyle(Palette.danger)
                }
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusLg).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg).stroke(Palette.border, lineWidth: 1))
    }

    private func parseBark() {
        let raw = barkImportText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else {
            barkParseResult = nil
            return
        }
        barkParsing = true
        barkParseResult = nil
        Task {
            let res = await model.parseBark(raw)
            barkParseResult = res ?? BarkParseResponse(ok: false, error: "没能识别这个链接，请检查后重试", serverUrl: nil, maskedKey: nil, isCustomServer: nil)
            barkParsing = false
        }
    }

    private func importBark() {
        let raw = barkImportText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return }
        barkImporting = true
        barkImportResult = nil
        Task {
            barkImportResult = await model.importBark(raw, test: true)
            barkImporting = false
            if barkImportResult?.ok == true { barkImportText = "" }
        }
    }

    // MARK: History tab

    private var filteredRuns: [PushRun] {
        model.runs.filter { r in
            if historyTaskFilter != 0, r.taskId != historyTaskFilter { return false }
            if !historyStatusFilter.isEmpty, (r.status ?? "") != historyStatusFilter { return false }
            return true
        }
    }

    private var historyTab: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                HStack(alignment: .center, spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("运行记录").font(TypeScale.section).foregroundStyle(Palette.ink)
                        Text("最近 30 次推送记录。能看到发了什么、有没有成功，以及出错原因。").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    }
                    Spacer()
                    Button("刷新") { Task { await model.reload(); app.toast("运行记录已刷新", style: .ok) } }
                        .buttonStyle(GhostButtonStyle(size: .small))
                }
                historyFilters
                if let err = model.error, model.state != nil {
                    InfoBanner(kind: .warning, title: nil, message: err)
                }
                if filteredRuns.isEmpty {
                    EmptyStateView(
                        illustration: "illust-allclear",
                        title: model.runs.isEmpty ? "还没有运行记录" : "当前筛选条件下没有记录",
                        message: model.runs.isEmpty ? "任务到点运行后，每次发送了什么、有没有成功，都会记在这里。" : "换一个任务或状态筛选看看。"
                    )
                    .padding(.top, 20)
                } else {
                    ForEach(filteredRuns) { run in
                        RunCardView(run: run,
                                    expanded: expandedRuns.contains(run.id),
                                    taskName: model.tasks.first(where: { $0.id == run.taskId })?.displayName ?? run.taskName ?? "任务 #\(run.taskId ?? 0)",
                                    onToggle: {
                                        if expandedRuns.contains(run.id) { expandedRuns.remove(run.id) } else { expandedRuns.insert(run.id) }
                                    },
                                    onResend: { confirmResendRun = run })
                    }
                }
            }
            .frame(maxWidth: 960, alignment: .leading)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 24)
            .padding(.top, 18)
            .padding(.bottom, 36)
        }
    }

    private var historyFilters: some View {
        HStack(spacing: 8) {
            Menu {
                Button("全部任务") { historyTaskFilter = 0 }
                ForEach(model.tasks) { t in
                    Button(t.displayName) { historyTaskFilter = t.id }
                }
            } label: {
                HStack(spacing: 5) {
                    Text(historyTaskFilter == 0 ? "全部任务" : (model.tasks.first(where: { $0.id == historyTaskFilter })?.displayName ?? "任务 #\(historyTaskFilter)"))
                    Image(systemName: "chevron.down").font(.system(size: 8.5, weight: .semibold))
                }
                .font(TypeScale.xs).foregroundStyle(Palette.ink2)
                .padding(.horizontal, 10).frame(height: 28)
                .background(Capsule().fill(historyTaskFilter == 0 ? Palette.surface : Palette.accentSoft))
                .overlay(Capsule().stroke(historyTaskFilter == 0 ? Palette.border : Palette.accentLine, lineWidth: 1))
            }
            .menuStyle(.borderlessButton)
            .fixedSize()
            .accessibilityLabel("按任务筛选运行记录")
            let statuses: [(String, String)] = [("", "全部状态"), ("sent", "已发送"), ("skipped", "没有新消息"), ("error", "发送失败"), ("running", "发送中")]
            ForEach(statuses, id: \.0) { key, label in
                Button {
                    historyStatusFilter = key
                } label: {
                    Text(label)
                        .font(.system(size: 11.5, weight: historyStatusFilter == key ? .semibold : .regular))
                        .foregroundStyle(historyStatusFilter == key ? Palette.accentInk : Palette.ink2)
                        .padding(.horizontal, 10).frame(height: 28)
                        .background(Capsule().fill(historyStatusFilter == key ? Palette.accentSoft : Palette.surface))
                        .overlay(Capsule().stroke(historyStatusFilter == key ? Palette.accentLine : Palette.border, lineWidth: 1))
                }
                .buttonStyle(.plain)
                .accessibilityLabel("按状态筛选：\(label)")
            }
            Spacer()
        }
    }

    // MARK: Debug hooks for reproducible screenshots / validation

    private func openTaskEditor(task: PushTask?, copy: Bool, kind: String) {
        editingTask = task
        copyAsNew = copy
        wizardKind = kind
        DispatchQueue.main.async { showTaskWizard = true }
    }

    private func applyDebugBus() {
        showKindChooser = dbg.pushKindChooser
        if !dbg.pushWizard && showTaskWizard { showTaskWizard = false }
        if dbg.pushWizard && !showTaskWizard {
            let task = dbg.wizardEditingFirst ? model.tasks.first : nil
            openTaskEditor(task: task, copy: dbg.wizardCopy, kind: dbg.wizardKind)
        }
        if dbg.pushLLMEditor {
            editingLLM = dbg.pushLLMNew ? nil : (editingLLM ?? model.llms.first)
        } else {
            editingLLM = nil
        }
        if showLLMEditor != dbg.pushLLMEditor {
            showLLMEditor = dbg.pushLLMEditor
        }
        if dbg.pushBarkEditor {
            editingBark = dbg.pushBarkNew ? nil : (editingBark ?? model.barks.first)
        } else {
            editingBark = nil
        }
        if showBarkEditor != dbg.pushBarkEditor {
            showBarkEditor = dbg.pushBarkEditor
        }
        if dbg.historyExpandFirst {
            if let first = filteredRuns.first { expandedRuns.insert(first.id) }
        } else {
            expandedRuns.removeAll()
        }
    }

    private func applyDebugHooksIfNeeded() {
        guard !debugApplied, model.loadedOnce else { return }
        let env = ProcessInfo.processInfo.environment
        debugApplied = true
        if env["TREEMOIR_OPEN_KIND_CHOOSER"] == "1" {
            showKindChooser = true
        }
        if env["TREEMOIR_OPEN_TASK_WIZARD"] == "1" {
            openTaskEditor(task: nil, copy: false, kind: env["TREEMOIR_TASK_WIZARD_KIND"] ?? "session")
        }
        if env["TREEMOIR_OPEN_TASK_EDIT"] == "1", let first = model.tasks.first {
            openTaskEditor(task: first, copy: false, kind: first.kind ?? "session")
        }
        if env["TREEMOIR_OPEN_LLM_EDITOR"] == "1" {
            if env["TREEMOIR_LLM_EDITOR_NEW"] == "1" {
                editingLLM = nil
            } else {
                editingLLM = model.llms.first
            }
            showLLMEditor = true
        }
        if env["TREEMOIR_OPEN_BARK_EDITOR"] == "1" {
            if env["TREEMOIR_BARK_EDITOR_NEW"] == "1" {
                editingBark = nil
            } else {
                editingBark = model.barks.first
            }
            showBarkEditor = true
        }
        if env["TREEMOIR_PUSH_HISTORY_EXPAND"] == "1", let first = filteredRuns.first {
            expandedRuns.insert(first.id)
        }
    }
}

// MARK: - Task card

struct TaskCardView: View {
    let task: PushTask
    @ObservedObject var model: PushModel
    @ObservedObject private var dbg = DebugBus.shared
    let previewLoading: Bool
    let onPreview: () -> Void
    let onEdit: () -> Void
    let onCopy: () -> Void
    let onRun: () -> Void
    let onToggle: () -> Void
    let onDelete: () -> Void
    @State private var showMore = false

    var body: some View {
        let chats = task.chats ?? []
        let watch = task.watchKeywords ?? []
        VStack(alignment: .leading, spacing: 9) {
            HStack(alignment: .top, spacing: 10) {
                VStack(alignment: .leading, spacing: 4) {
                    FlowLayout(spacing: 6) {
                        Text(task.displayName).font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                        TagBadge(text: PushFormat.taskTypeLabel(task), style: task.isKeyword ? .info : .neutral)
                        TagBadge(text: task.isEnabled ? "运行中" : "已暂停", style: task.isEnabled ? .success : .neutral)
                        if task.barkProfileId == nil {
                            TagBadge(text: "还没设置手机通知", style: .warning)
                        }
                        if task.lastStatus == "error" {
                            TagBadge(text: "上次发送失败", style: .danger)
                        }
                    }
                    Text("\((task.times ?? []).joined(separator: "、")) · \(PushFormat.weekdayText(task.weekdays)) 推送 · \(task.isKeyword ? "留意 \(watch.count) 个关键词" : "关注 \(chats.count) 个群聊")")
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink2)
                    FlowLayout(spacing: 4) {
                        Text(task.isEnabled && !(task.nextRunText ?? "").isEmpty ? "下次推送：\(PushFormat.friendlyTime(task.nextRunText))" : "已暂停，不会定时推送")
                            .font(TypeScale.xs).foregroundStyle(task.isEnabled ? Palette.ink2 : Palette.ink3)
                        if let last = task.lastStatus, !last.isEmpty {
                            Text("· 上次：\(PushFormat.statusLabel(last))").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        }
                        Text("· AI 摘要：\(model.llmSummary(task.llmProfileId))").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        Text("· 手机通知：\(model.barkName(task.barkProfileId))").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    }
                }
                Spacer(minLength: 6)
            }
            if !chats.isEmpty || !watch.isEmpty || task.isKeyword {
                FlowLayout(spacing: 5) {
                    if task.isKeyword {
                        ForEach(Array(watch.prefix(8).enumerated()), id: \.offset) { _, w in
                            TagBadge(text: "\(w.keyword ?? "") · \(PushFormat.actionLabel(w.action))" + (w.isEnabled ? "" : "（停用）"), style: .honey)
                        }
                        if watch.count > 8 { TagBadge(text: "+\(watch.count - 8) 个关键词", style: .neutral) }
                    } else {
                        ForEach(Array(chats.prefix(6).enumerated()), id: \.offset) { _, c in
                            let kws = c.keywords ?? []
                            TagBadge(text: c.displayName + (kws.isEmpty ? "" : " · 关键词 \(kws.joined(separator: "/"))"), style: .neutral)
                        }
                        if chats.count > 6 { TagBadge(text: "+\(chats.count - 6) 个会话", style: .neutral) }
                    }
                }
            }
            Divider().overlay(Palette.border)
            HStack(spacing: 7) {
                Button(previewLoading ? "生成中…" : "预览") { onPreview() }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    .disabled(previewLoading)
                    .accessibilityLabel("预览 \(task.displayName) 的摘要")
                Button("编辑") { onEdit() }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    .accessibilityLabel("编辑 \(task.displayName)")
                Button {
                    showMore.toggle()
                } label: {
                    HStack(spacing: 4) {
                        Text("更多")
                        Image(systemName: showMore ? "chevron.up" : "chevron.down").font(.system(size: 8.5, weight: .semibold))
                    }
                    .font(TypeScale.smallMedium)
                    .foregroundStyle(Palette.ink2)
                    .padding(.horizontal, 10)
                    .frame(height: 30)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.borderStrong, lineWidth: 1))
                }
                .buttonStyle(.plain)
                .accessibilityLabel("\(task.displayName) 的更多操作")
                .accessibilityAddTraits(showMore ? .isSelected : [])
                Spacer()
            }
            if showMore {
                Divider().overlay(Palette.border)
                VStack(alignment: .leading, spacing: 2) {
                    moreMenuRow("现在推送一次…", icon: "play.fill", destructive: false) {
                        showMore = false
                        onRun()
                    }
                    moreMenuRow(task.isEnabled ? "暂停" : "恢复", icon: task.isEnabled ? "pause.fill" : "play.circle.fill", destructive: false) {
                        showMore = false
                        onToggle()
                    }
                    moreMenuRow("复制为新任务", icon: "doc.on.doc", destructive: false) {
                        showMore = false
                        onCopy()
                    }
                    moreMenuRow("删除…", icon: "trash", destructive: true) {
                        showMore = false
                        onDelete()
                    }
                }
                .padding(6)
                .frame(maxWidth: 240, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
                .accessibilityElement(children: .contain)
                .accessibilityLabel("\(task.displayName) 的更多操作菜单")
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).stroke(Palette.border, lineWidth: 1))
        .shadow(color: Palette.shadowSm, radius: 3, x: 0, y: 1)
        .opacity(task.isEnabled ? 1 : 0.82)
        .onAppear { showMore = dbg.taskMoreTaskId == task.id }
        .onChange(of: dbg.revision) { _, _ in showMore = dbg.taskMoreTaskId == task.id }
    }

    private func moreMenuRow(_ title: String, icon: String, destructive: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: icon).font(.system(size: 10.5, weight: .medium)).frame(width: 14)
                Text(title).font(TypeScale.xs)
                Spacer(minLength: 0)
            }
            .foregroundStyle(destructive ? Palette.danger : Palette.ink)
            .padding(.horizontal, 8)
            .frame(height: 28)
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
    }
}

// MARK: - LLM card

struct LLMCardView: View {
    let profile: LLMProfile
    let testResult: PushTestAllResult?
    let onTestAll: () -> Void
    let onEdit: () -> Void
    let onDelete: () -> Void

    var body: some View {
        let routes = profile.routes ?? []
        VStack(alignment: .leading, spacing: 8) {
            FlowLayout(spacing: 6) {
                Text(profile.displayName).font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                TagBadge(text: profile.privacyLabel, style: profile.isLocalEndpoint ? .success : .info)
                TagBadge(text: profile.hasApiKey == true ? "密钥已保存" : "还没填密钥（本地模型可以不填）",
                         style: profile.hasApiKey == true ? .success : .warning)
            }
            Text("\(profile.cleanModel) · 服务主机 \(profile.primaryHost)\(routes.count > 1 ? " · 另有 \(routes.count - 1) 条备用线路" : " · 仅主线路")")
                .font(TypeScale.xs).foregroundStyle(Palette.ink2)
            FlowLayout(spacing: 5) {
                ForEach(Array(routes.enumerated()), id: \.offset) { idx, r in
                    let rawLabel = r.label?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                    let label = rawLabel.isEmpty || rawLabel == "主线" ? (idx == 0 ? "主线路" : "备用线路 \(idx)") : rawLabel
                    TagBadge(text: "\(label) · \(PushFormat.cleanModelName(r.model))" + (idx > 0 && r.usePrimaryKey != false ? " · 沿用主线路密钥" : ""),
                             style: idx == 0 ? .success : .neutral)
                }
            }
            DisclosureGroup {
                Text("创造性 \(fmtNum(profile.temperature)) · 最长回复 \(profile.maxTokens ?? 1200) tokens · 最多等 \(profile.timeoutSec ?? 90) 秒 · 服务地址 \(profile.baseUrl ?? "—")")
                    .font(TypeScale.monoSmall)
                    .foregroundStyle(Palette.ink2)
                    .textSelection(.enabled)
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
                    .padding(.top, 4)
            } label: {
                Text("高级设置").font(TypeScale.xs).foregroundStyle(Palette.accentInk)
            }
            if let res = testResult {
                VStack(alignment: .leading, spacing: 3) {
                    if let results = res.results, !results.isEmpty {
                        ForEach(Array(results.enumerated()), id: \.offset) { _, r in
                            Text((r.ok == true ? "✓ " : "✗ ") + "\(r.route?.label ?? "线路") · \(r.route?.model ?? "")" + (r.ok == true ? " · 连接成功" : " · \(r.error ?? "失败")"))
                                .font(TypeScale.xs)
                                .foregroundStyle(r.ok == true ? Palette.success : Palette.danger)
                        }
                    } else {
                        Text(res.error ?? (res.ok == true ? "全部线路连接成功" : "测试完成"))
                            .font(TypeScale.xs)
                            .foregroundStyle(res.ok == true ? Palette.success : Palette.danger)
                    }
                }
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
            }
            Divider().overlay(Palette.border)
            HStack(spacing: 7) {
                Button("测试全部线路") { onTestAll() }.buttonStyle(GhostButtonStyle(size: .small))
                    .accessibilityLabel("测试 \(profile.displayName) 的全部线路")
                Button("编辑") { onEdit() }.buttonStyle(GhostButtonStyle(size: .small))
                    .accessibilityLabel("编辑 \(profile.displayName)")
                Button("删除") { onDelete() }.buttonStyle(GhostButtonStyle(size: .small))
                    .foregroundStyle(Palette.danger)
                    .accessibilityLabel("删除 \(profile.displayName)")
                Spacer()
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).stroke(Palette.border, lineWidth: 1))
        .shadow(color: Palette.shadowSm, radius: 3, x: 0, y: 1)
    }

    private func fmtNum(_ v: Double?) -> String {
        guard let v else { return "0.3" }
        return v == v.rounded() ? String(format: "%.1f", v) : String(format: "%g", v)
    }
}

// MARK: - AI privacy settings / local model optional guide

struct AIPrivacySettingsCard: View {
    @AppStorage(AIPrivacy.redactKey) private var redactSensitive = true
    @AppStorage(AIPrivacy.confirmKey) private var confirmRemote = true
    @AppStorage(AIPrivacy.remoteLimitKey) private var remoteLimit = AIPrivacy.defaultRemoteLimit
    @AppStorage(AIPrivacy.egressKey) private var egressRedact = true

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            Text("发送前隐私设置").font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
            Toggle(isOn: $egressRedact) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("出境数据脱敏（默认开启，强烈建议保持）").font(TypeScale.small).foregroundStyle(Palette.ink)
                    Text("所有离开本机发往公网/远程服务的内容（远程 AI 提示词、Bark 推送等）都会先经过全局脱敏过滤器，替换手机号/证件号/卡号/邮箱/微信号；本机与内网地址不受影响可跳过。关闭会降低隐私保护。")
                        .font(TypeScale.xs).foregroundStyle(egressRedact ? Palette.ink3 : Palette.warning).fixedSize(horizontal: false, vertical: true)
                }
            }
            .toggleStyle(.switch).controlSize(.small).tint(Palette.accent)
            .accessibilityLabel("出境数据脱敏")
            Toggle(isOn: $redactSensitive) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("发送给 AI 前脱敏敏感数字（默认开）").font(TypeScale.small).foregroundStyle(Palette.ink)
                    Text("把手机号、证件号、银行卡号、邮箱、wxid/长账号替换为 [手机号]/[证件号]/[卡号]/[邮箱]/[微信号] 占位符；保留人名、日期、金额与日常语义。姓名、地址和聊天语义无法自动完全脱敏。")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3).fixedSize(horizontal: false, vertical: true)
                }
            }
            .toggleStyle(.switch).controlSize(.small).tint(Palette.accent)
            .accessibilityLabel("发送给 AI 前脱敏敏感数字")
            Toggle(isOn: $confirmRemote) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("发送给远程模型前必须确认（默认开）").font(TypeScale.small).foregroundStyle(Palette.ink)
                    Text("每次生成或批量生成前都会先展示模型/主机、将发送字数与可查看摘录；即使关闭此开关，仍需在确认页手动确认，不会后台自动发送。")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3).fixedSize(horizontal: false, vertical: true)
                }
            }
            .toggleStyle(.switch).controlSize(.small).tint(Palette.accent)
            .accessibilityLabel("发送给远程模型前必须确认")
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 1) {
                    Text("远程模型摘录上限").font(TypeScale.small).foregroundStyle(Palette.ink)
                    Text("默认更保守（约 6,000 字）；可调回约 9,000 字。本机模型始终最多约 9,000 字。")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3).fixedSize(horizontal: false, vertical: true)
                }
                Spacer()
                Picker("远程模型摘录上限", selection: $remoteLimit) {
                    Text("6,000 字").tag(6000)
                    Text("9,000 字").tag(9000)
                }
                .labelsHidden().pickerStyle(.segmented).frame(width: 190)
                .accessibilityLabel("远程模型摘录上限")
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusLg).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg).stroke(Palette.border, lineWidth: 1))
    }
}

struct AILocalGuideCard: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            Text("以后想让数据完全不出本机？").font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
            Text("本机模型是可选的更强隐私方案，不是使用前提；当前没有本地模型时，继续用远程模型即可——只会发送抽样摘录与少量统计，并默认脱敏，风险取决于你对服务商的信任。")
                .font(TypeScale.xs).foregroundStyle(Palette.ink2).fixedSize(horizontal: false, vertical: true)
            VStack(alignment: .leading, spacing: 3) {
                Text("1. 安装 Ollama：官网 ollama.com，或终端运行 `brew install ollama`").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                Text("2. 下载一个本机模型（需几 GB 磁盘）：`ollama pull qwen2.5:7b`（或其它模型）").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                Text("3. 点下方 AI 模型编辑里的「填入本机 Ollama 默认地址」（http://127.0.0.1:11434/v1），再点「读取可用模型」").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                Text("4. 保存后，人物故事/摘要将由本机模型分析，数据不出这台 Mac；速度与质量取决于你本机模型。LM Studio 等任何 OpenAI 兼容本机服务亦可。").font(TypeScale.xs).foregroundStyle(Palette.ink3)
            }
            .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                Link("打开 ollama.com", destination: URL(string: "https://ollama.com")!)
                    .font(TypeScale.xs).foregroundStyle(Palette.accentInk)
                Text("· 安装与下载可能需要数分钟到数十分钟，取决于网络与本机硬件。").font(TypeScale.xs).foregroundStyle(Palette.ink3)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusLg).fill(Palette.surface2.opacity(0.65)))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg).stroke(Palette.border, lineWidth: 1))
    }
}

// MARK: - Bark card

struct BarkCardView: View {
    let profile: BarkProfile
    let onTest: () -> Void
    let onEdit: () -> Void
    let onDelete: () -> Void

    private var levelLabel: String {
        switch profile.level {
        case "timeSensitive": return "重要提醒"
        case "passive": return "静默"
        default: return "普通提醒"
        }
    }

    private var detailLabel: String {
        switch profile.detailLevel {
        case "standard": return "标准"
        case "detailed": return "详细"
        default: return "精简"
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            FlowLayout(spacing: 6) {
                Text(profile.displayName).font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                TagBadge(text: profile.hasDeviceKey == true ? "设备码已保存" : "还没填设备码",
                         style: profile.hasDeviceKey == true ? .success : .warning)
            }
            Text("\(profile.displayGroup) · \(levelLabel)")
                .font(TypeScale.xs).foregroundStyle(Palette.ink2)
            FlowLayout(spacing: 5) {
                TagBadge(text: (profile.renderFormat ?? "markdown") == "plain" ? "纯文本" : "图文卡片",
                         style: (profile.renderFormat ?? "markdown") == "markdown" ? .success : .neutral)
                TagBadge(text: detailLabel, style: .neutral)
                if (profile.useEmoji ?? 0) != 0 { TagBadge(text: "Emoji 小标题", style: .neutral) }
                if (profile.allowSplit ?? 0) != 0 { TagBadge(text: "允许拆分多条", style: .warning) }
                else { TagBadge(text: "单条通知", style: .neutral) }
            }
            FlowLayout(spacing: 8) {
                if let sound = profile.sound, !sound.isEmpty { Text("提示音：\(sound)") }
                if (profile.isArchive ?? 0) != 0 { Text("在 Bark 里保留") }
                if let url = profile.url, !url.isEmpty { Text("已设置跳转链接") }
            }
            .font(TypeScale.xs).foregroundStyle(Palette.ink3)
            DisclosureGroup {
                Text("设备码：••••••（仅掩码显示，密钥保存在系统钥匙串）\n服务地址：已隐藏")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink2)
                    .padding(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
                    .padding(.top, 4)
            } label: {
                Text("技术详情").font(TypeScale.xs).foregroundStyle(Palette.accentInk)
            }
            Divider().overlay(Palette.border)
            HStack(spacing: 7) {
                Button("发一条测试通知") { onTest() }.buttonStyle(GhostButtonStyle(size: .small))
                    .accessibilityLabel("向 \(profile.displayName) 发送测试通知")
                Button("编辑") { onEdit() }.buttonStyle(GhostButtonStyle(size: .small))
                    .accessibilityLabel("编辑 \(profile.displayName)")
                Button("删除") { onDelete() }.buttonStyle(GhostButtonStyle(size: .small))
                    .foregroundStyle(Palette.danger)
                    .accessibilityLabel("删除 \(profile.displayName)")
                Spacer()
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).stroke(Palette.border, lineWidth: 1))
        .shadow(color: Palette.shadowSm, radius: 3, x: 0, y: 1)
    }
}

// MARK: - Run card

struct RunCardView: View {
    @EnvironmentObject private var app: AppState
    let run: PushRun
    let expanded: Bool
    let taskName: String
    let onToggle: () -> Void
    let onResend: () -> Void

    private var statusColor: Color {
        switch run.status {
        case "sent": return Palette.success
        case "error": return Palette.danger
        case "running": return Palette.info
        default: return Palette.ink3
        }
    }

    private var routeUsed: PushRunRouteUsed? { run.report?.llmRoute?.used }
    private var routeFallback: Bool { run.report?.llmRoute?.fallback ?? false }

    private var routeLine: String? {
        if run.isSkipped { return nil }
        if let used = routeUsed {
            let model = used.model ?? ""
            return "由 \(PushFormat.modelBrand(model)) 生成\(routeFallback ? "（已切换备用线路）" : "（主线路）")"
        }
        if let llm = run.llmStatus, !llm.isEmpty, llm != "ok", llm != "disabled", llm != "skipped" {
            return "AI 处理：未完成"
        }
        return nil
    }

    private var canResend: Bool {
        !(run.report?.title ?? "").isEmpty && run.status != "skipped"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top, spacing: 10) {
                VStack(alignment: .leading, spacing: 4) {
                    FlowLayout(spacing: 6) {
                        Text(taskName).font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                        TagBadge(text: PushFormat.statusLabel(run.status), style: run.status == "sent" ? .success : (run.status == "error" ? .danger : (run.status == "running" ? .info : .neutral)))
                        TagBadge(text: PushFormat.triggerLabel(run.trigger), style: .neutral)
                    }
                    Text(PushFormat.formatRange(run.startedAt, run.finishedAt))
                        .font(TypeScale.xs).foregroundStyle(Palette.ink2)
                    FlowLayout(spacing: 4) {
                        Text("看了 \(run.messageCount ?? 0) 条消息").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        if run.isSkipped {
                            Text("· 没有新消息，没有调用 AI").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        } else {
                            Text("· 提到关键词 \(run.keywordHitCount ?? 0) 条").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                            Text("· 其他会话发现 \(run.crossHitCount ?? 0) 条").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        }
                        if let line = routeLine {
                            Text("· \(line)").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        }
                    }
                    if let overview = run.report?.overview, !overview.isEmpty {
                        Text(String(overview.prefix(120)))
                            .font(TypeScale.xs).foregroundStyle(Palette.ink2)
                            .lineLimit(2)
                    }
                    if run.error != nil, !(run.error ?? "").isEmpty {
                        Text("这次推送没发出去，可能手机通知没连上或网络不通。任务还在，下次到点会继续尝试。")
                            .font(TypeScale.xs).foregroundStyle(Palette.danger)
                    }
                }
                Spacer(minLength: 6)
                HStack(spacing: 6) {
                    Button(expanded ? "收起摘要" : "展开摘要") { onToggle() }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .accessibilityLabel(expanded ? "收起摘要" : "展开摘要")
                    if canResend {
                        Button("再发送一次…") { onResend() }
                            .buttonStyle(GhostButtonStyle(size: .small))
                            .accessibilityLabel("再发送一次这次摘要")
                    }
                }
            }
            if expanded {
                Divider().overlay(Palette.border)
                HStack {
                    Text("完整摘要").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    Spacer()
                    Button("复制摘要") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(run.reportText ?? "", forType: .string)
                        app.toast("已复制摘要", style: .ok)
                    }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    .accessibilityLabel("复制这次运行记录的摘要")
                }
                if let report = run.reportText, !report.isEmpty {
                    MarkdownDocumentView(text: report)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(10)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
                } else {
                    Text("（没有摘要文本）")
                        .font(TypeScale.small)
                        .foregroundStyle(Palette.ink3)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(10)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
                }
                FlowLayout(spacing: 8) {
                    if let used = routeUsed {
                        Text("线路：\(used.label ?? "—") · 模型：\(used.model ?? "—")")
                    }
                    Text("AI 状态：\(run.llmStatus ?? "—")")
                    if let bark = run.barkStatus {
                        Text("手机通知：\(barkHuman(bark))")
                    }
                }
                .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                if let routes = run.report?.llmRoute?.routes, !routes.isEmpty {
                    DisclosureGroup {
                        VStack(alignment: .leading, spacing: 3) {
                            ForEach(Array(routes.enumerated()), id: \.offset) { _, r in
                                Text((r.ok == true && r.used == true ? "✓ 使用 " : (r.ok == true ? "○ 可用 " : "✗ 失败 ")) + "\(r.label ?? "线路") · \(r.model ?? "")" + (r.ok == true ? " · \(r.latencyMs ?? 0)ms" : " · \(r.error ?? "")"))
                                    .font(TypeScale.xs)
                                    .foregroundStyle(r.ok == true ? Palette.ink2 : Palette.danger)
                            }
                        }
                        .padding(8)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface2))
                        .padding(.top, 4)
                    } label: {
                        Text("线路详情").font(TypeScale.xs).foregroundStyle(Palette.accentInk)
                    }
                }
                if let err = run.error, !err.isEmpty {
                    Text("错误详情：\(err)").font(TypeScale.xs).foregroundStyle(Palette.danger).textSelection(.enabled)
                }
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).stroke(Palette.border, lineWidth: 1))
        .shadow(color: Palette.shadowSm, radius: 3, x: 0, y: 1)
    }

    private func barkHuman(_ status: String) -> String {
        switch status {
        case "sent", "resent": return "已送达"
        case "skipped": return "没有发送"
        case "empty": return "没有内容"
        default: return "没发出去"
        }
    }
}
