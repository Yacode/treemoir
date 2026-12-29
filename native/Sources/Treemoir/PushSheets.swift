import SwiftUI

// MARK: - Task kind chooser

struct TaskKindChooserSheet: View {
    let onPick: (String) -> Void
    let onCancel: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                VStack(alignment: .leading, spacing: 3) {
                    Text("新建推送任务").font(TypeScale.section).foregroundStyle(Palette.ink)
                    Text("先选一种任务，再按向导填三页就好。").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                Spacer()
                Button("取消") { onCancel() }.buttonStyle(GhostButtonStyle(size: .small))
            }
            HStack(spacing: 12) {
                kindCard(kind: "session", icon: "bubble.left.and.bubble.right",
                         title: "群聊摘要",
                         detail: "选几个重要的群聊或单聊，在指定时间把这几天聊了什么整理成摘要。")
                kindCard(kind: "keyword", icon: "key.viewfinder",
                         title: "关键词发现",
                         detail: "留意你关心的关键词（比如项目名、你的名字），出现时记进摘要或立刻提醒。")
            }
            Text("任务只读取本机聊天记录，不会代你发送任何微信消息。")
                .font(TypeScale.xs).foregroundStyle(Palette.ink3)
        }
        .padding(18)
        .frame(width: 620)
        .background(Palette.bg)
    }

    private func kindCard(kind: String, icon: String, title: String, detail: String) -> some View {
        Button {
            onPick(kind)
        } label: {
            VStack(alignment: .leading, spacing: 8) {
                ZStack {
                    RoundedRectangle(cornerRadius: 10, style: .continuous).fill(Palette.accentSoft).frame(width: 38, height: 38)
                    Image(systemName: icon).font(.system(size: 16, weight: .medium)).foregroundStyle(Palette.accentInk)
                }
                Text(title).font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                Text(detail).font(TypeScale.small).foregroundStyle(Palette.ink2)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
                HStack(spacing: 4) {
                    Text("用这个模板").font(TypeScale.xs).foregroundStyle(Palette.accentInk)
                    Image(systemName: "arrow.right").font(.system(size: 9, weight: .semibold)).foregroundStyle(Palette.accentInk)
                }
            }
            .padding(14)
            .frame(maxWidth: .infinity, minHeight: 164, alignment: .topLeading)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).fill(Palette.surface))
            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous).stroke(Palette.border, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(title)，\(detail)")
    }
}

// MARK: - Task wizard (3 steps)

struct TaskWizardSheet: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: PushModel
    @ObservedObject private var dbg = DebugBus.shared
    let editing: PushTask?
    let copyAsNew: Bool
    let kind: String
    let aiProfiles: [LLMProfile]
    let barkProfiles: [BarkProfile]
    @Binding var isPresented: Bool

    @State private var step = 1
    @State private var name = ""
    @State private var enabled = true

    // session targets
    @State private var selectedChats: [PushTaskChat] = []
    @State private var chatQuery = ""
    @State private var chatCandidates: [PushChatCandidate] = []
    @State private var chatSearching = false
    @State private var chatSearchError: String?
    // keyword targets
    @State private var watchItems: [WizardWatch] = []
    @State private var newKeyword = ""
    @State private var newKeywordAction = "report"
    @State private var newKeywordCooldown = 30
    @State private var newKeywordDaily = 20
    @FocusState private var focusedField: WizardField?

    // schedule
    @State private var times: [String] = ["18:00"]
    @State private var weekdays: Set<Int> = []
    @State private var windowMode = "since_last"
    @State private var windowValue = 24.0
    @State private var llmId: Int?
    @State private var barkId: Int?
    @State private var sendEmpty = false

    // content
    @State private var prompt = ""
    @State private var maxMessages = 300
    @State private var maxChars = 16000
    @State private var includeOfficial = false
    @State private var includeSelf = true
    @State private var quietStart = ""
    @State private var quietEnd = ""

    @State private var saving = false
    @State private var errorText: String?
    @State private var showValidationAlert = false
    @State private var validationMessage = ""
    @State private var initialized = false

    private var isEditingExisting: Bool { editing != nil && !copyAsNew }
    private var isKeyword: Bool { (editing?.kind ?? kind) == "keyword" }

    private var stepTitles: [String] {
        isKeyword ? ["关注什么", "什么时候提醒", "内容与渠道"] : ["推什么", "什么时候推", "内容与渠道"]
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider().overlay(Palette.border)
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    stepIndicator
                    if let errorText, !errorText.isEmpty {
                        InfoBanner(kind: .danger, title: nil, message: errorText)
                    }
                    Group {
                        switch step {
                        case 1: stepOne
                        case 2: stepTwo
                        default: stepThree
                        }
                    }
                }
                .padding(18)
            }
            Divider().overlay(Palette.border)
            footer
        }
        .frame(width: 720, height: 690)
        .background(Palette.bg)
        .onAppear {
            if !initialized { initialize() }
            applyDebugHooks()
            applyDebugBus()
        }
        .onChange(of: dbg.revision) { _, _ in applyDebugBus() }
        .alert("还差一点", isPresented: $showValidationAlert) {
            Button("知道了", role: .cancel) {}
        } message: {
            Text(validationMessage)
        }
    }

    private var header: some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(isEditingExisting ? "编辑推送任务" : (copyAsNew ? "复制为新任务" : "新建推送任务"))
                    .font(TypeScale.section).foregroundStyle(Palette.ink)
                Text("\(isKeyword ? "关键词发现" : "群聊摘要") · 第 \(step) 步，共 3 步 · \(stepTitles[step - 1])")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3)
            }
            Spacer()
            Button("取消") { isPresented = false }
                .buttonStyle(GhostButtonStyle(size: .small))
                .accessibilityLabel("取消向导")
        }
        .padding(.horizontal, 18)
        .frame(height: 58)
    }

    private var stepIndicator: some View {
        HStack(spacing: 8) {
            ForEach(0..<3, id: \.self) { idx in
                let n = idx + 1
                let active = n == step
                let done = n < step
                Button {
                    if done { step = n; errorText = nil }
                } label: {
                    HStack(spacing: 6) {
                        ZStack {
                            Circle().fill(done ? Palette.success : (active ? Palette.accent : Palette.surface3)).frame(width: 22, height: 22)
                            if done {
                                Image(systemName: "checkmark").font(.system(size: 10, weight: .bold)).foregroundStyle(.white)
                            } else {
                                Text("\(n)").font(.system(size: 11, weight: .semibold)).foregroundStyle(active ? Palette.onAccent : Palette.ink3)
                            }
                        }
                        Text(stepTitles[idx])
                            .font(.system(size: 12, weight: active ? .semibold : .regular))
                            .foregroundStyle(active ? Palette.ink : Palette.ink3)
                    }
                    .padding(.horizontal, 10).frame(height: 32)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(active ? Palette.accentSoft : Color.clear))
                }
                .buttonStyle(.plain)
                .disabled(!done)
                if idx < 2 {
                    Rectangle().fill(Palette.border).frame(height: 1)
                }
            }
        }
    }

    private var footer: some View {
        HStack(spacing: 8) {
            if step > 1 {
                Button("上一步") {
                    errorText = nil
                    step -= 1
                }
                .buttonStyle(GhostButtonStyle(size: .regular))
                .accessibilityLabel("上一步")
            } else {
                Text("所有保存都要到第 3 步才会提交；中途关闭不会改动任何任务。")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3)
            }
            Spacer()
            if step < 3 {
                Button("下一步") { goNext() }
                    .buttonStyle(PrimaryButtonStyle(size: .regular))
                    .accessibilityLabel("下一步")
            } else {
                Button(saving ? "保存中…" : (isEditingExisting ? "保存修改" : "保存任务")) { save() }
                    .buttonStyle(PrimaryButtonStyle(size: .regular))
                    .disabled(saving)
                    .accessibilityLabel(isEditingExisting ? "保存修改" : "保存任务")
            }
        }
        .padding(.horizontal, 18)
        .frame(height: 58)
    }

    private func initialize() {
        guard !initialized else { return }
        initialized = true
        if let task = editing {
            name = copyAsNew ? "\(task.displayName) 副本" : (task.name ?? task.displayName)
            enabled = copyAsNew ? true : task.isEnabled
            times = task.times?.isEmpty == false ? (task.times ?? ["18:00"]) : ["18:00"]
            weekdays = Set(task.weekdays ?? [])
            let rawMode = task.windowMode ?? "since_last"
            windowMode = ["since_last", "hours", "days"].contains(rawMode) ? rawMode : "since_last"
            windowValue = task.windowValue ?? 24
            llmId = task.llmProfileId
            barkId = task.barkProfileId
            sendEmpty = task.sendEmpty ?? false
            prompt = task.prompt ?? ""
            maxMessages = task.maxMessagesPerChat ?? 300
            maxChars = task.maxCharsPerChat ?? 16000
            includeOfficial = task.includeOfficial ?? false
            includeSelf = task.includeSelf ?? true
            quietStart = task.quietStart ?? ""
            quietEnd = task.quietEnd ?? ""
            if task.isKeyword {
                watchItems = (task.watchKeywords ?? []).map { w in
                    WizardWatch(keyword: w.keyword ?? "", action: w.action ?? "report",
                                enabled: w.isEnabled, cooldownMin: w.cooldownMin ?? 30, dailyLimit: w.dailyLimit ?? 20)
                }
            } else {
                selectedChats = task.chats ?? []
            }
        } else {
            name = kind == "keyword" ? "关键词提醒" : ""
            llmId = aiProfiles.first?.id
            barkId = barkProfiles.first?.id
            enabled = true
        }
    }

    private func applyDebugHooks() {
        let env = ProcessInfo.processInfo.environment
        if let raw = env["TREEMOIR_TASK_WIZARD_STEP"], let v = Int(raw), (1...3).contains(v) {
            step = v
        }
        if env["TREEMOIR_TASK_WIZARD_VALIDATE"] == "1" {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.45) {
                goNext()
            }
        }
    }

    private func applyDebugBus() {
        guard dbg.pushWizard else { return }
        let target = min(3, max(1, dbg.wizardStep))
        if step != target {
            step = target
            errorText = nil
        }
        if dbg.wizardValidate {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { goNext() }
        }
    }

    // MARK: Step 1

    @ViewBuilder
    private var stepOne: some View {
        VStack(alignment: .leading, spacing: 12) {
            if isKeyword {
                keywordStep
            } else {
                sessionStep
            }
        }
    }

    private var sessionStep: some View {
        VStack(alignment: .leading, spacing: 10) {
            sectionTitle("要关注哪些群聊或单聊？", "已选 \(selectedChats.count) 个会话。搜索这台 Mac 上聊过的群或人，勾选后加入；不选任何会话不能下一步。")
            HStack(spacing: 8) {
                TextField("搜索群名或联系人", text: $chatQuery)
                    .textFieldStyle(.plain)
                    .font(TypeScale.small)
                    .padding(.horizontal, 10).frame(height: 32)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                    .focused($focusedField, equals: .chatQuery)
                    .onSubmit { searchChats() }
                    .accessibilityLabel("搜索会话")
                Button(chatSearching ? "搜索中…" : "搜索") { searchChats() }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    .disabled(chatSearching)
                    .accessibilityLabel("搜索会话")
            }
            if let e = chatSearchError, !e.isEmpty {
                Text(e).font(TypeScale.xs).foregroundStyle(Palette.danger)
            }
            if !selectedChats.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text("已选会话").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    FlowLayout(spacing: 5) {
                        ForEach(Array(selectedChats.enumerated()), id: \.offset) { idx, c in
                            HStack(spacing: 5) {
                                Text(c.displayName).font(TypeScale.xs).foregroundStyle(Palette.ink)
                                Button {
                                    selectedChats.remove(at: idx)
                                } label: {
                                    Image(systemName: "xmark").font(.system(size: 8.5, weight: .bold)).foregroundStyle(Palette.ink3)
                                }
                                .buttonStyle(.plain)
                                .accessibilityLabel("移除 \(c.displayName)")
                            }
                            .padding(.horizontal, 8).frame(height: 24)
                            .background(Capsule().fill(Palette.accentSoft))
                            .overlay(Capsule().stroke(Palette.accentLine, lineWidth: 1))
                        }
                    }
                }
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
            }
            if chatCandidates.isEmpty {
                Text("输入关键词搜索会话（不输入直接点搜索可看最近聊过的会话）。")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    .padding(.vertical, 8)
            } else {
                VStack(spacing: 0) {
                    ForEach(chatCandidates) { c in
                        let picked = selectedChats.contains(where: { $0.chatId == c.chatId })
                        Button {
                            toggleChat(c)
                        } label: {
                            HStack(spacing: 8) {
                                Image(systemName: picked ? "checkmark.circle.fill" : "circle")
                                    .foregroundStyle(picked ? Palette.accent : Palette.ink3)
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(c.displayName).font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                                    Text("\(c.kind == "group" || c.isGroup == true ? "群聊" : "单聊") · \(PushFormat.niceNumber(c.messageCount)) 条消息" + ((c.lastTimeText ?? "").isEmpty ? "" : " · 最近 \(c.lastTimeText ?? "")"))
                                        .font(.system(size: 10.5)).foregroundStyle(Palette.ink3)
                                }
                                Spacer()
                            }
                            .padding(.horizontal, 10).frame(height: 42)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("\(picked ? "取消选择" : "选择") \(c.displayName)")
                        if c.chatId != chatCandidates.last?.chatId {
                            Rectangle().fill(Palette.border).frame(height: 1)
                        }
                    }
                }
                .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
            }
        }
    }

    private var keywordStep: some View {
        VStack(alignment: .leading, spacing: 10) {
            sectionTitle("要留意哪些关键词？", "新消息里出现这些词时，可以写进摘要，或立刻给你发提醒。至少添加一个关键词。")
            HStack(spacing: 7) {
                TextField("输入关键词，例如：%，项目名", text: $newKeyword)
                    .textFieldStyle(.plain)
                    .font(TypeScale.small)
                    .padding(.horizontal, 9).frame(height: 30)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                    .focused($focusedField, equals: .keyword)
                    .onSubmit { addWatch() }
                    .accessibilityLabel("关键词")
                Picker("提醒方式", selection: $newKeywordAction) {
                    Text("只写进摘要").tag("report")
                    Text("只立刻提醒").tag("alert")
                    Text("写进摘要，也立刻提醒").tag("both")
                }
                .labelsHidden().pickerStyle(.menu).frame(width: 170)
                Button("添加") { addWatch() }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    .accessibilityLabel("添加关键词")
            }
            if watchItems.isEmpty {
                Text("还没有关键词。添加后会出现在下面。")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3).padding(.vertical, 12)
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(watchItems.enumerated()), id: \.offset) { idx, w in
                        HStack(spacing: 8) {
                            Image(systemName: "key.viewfinder").font(.system(size: 12)).foregroundStyle(Palette.accentInk)
                            Text(w.keyword).font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                            TagBadge(text: PushFormat.actionLabel(w.action), style: .honey)
                            Spacer()
                            Toggle("启用", isOn: Binding(get: { w.enabled }, set: { watchItems[idx].enabled = $0 }))
                                .labelsHidden().toggleStyle(.switch).controlSize(.mini)
                            Button {
                                watchItems.remove(at: idx)
                            } label: {
                                Image(systemName: "trash").font(.system(size: 12)).foregroundStyle(Palette.danger)
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("移除关键词 \(w.keyword)")
                        }
                        .padding(.horizontal, 10).frame(height: 40)
                        if idx < watchItems.count - 1 { Rectangle().fill(Palette.border).frame(height: 1) }
                    }
                }
                .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
            }
        }
    }

    private func addWatch() {
        let kw = newKeyword.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !kw.isEmpty else {
            errorText = "请先输入关键词，再点添加。"
            focusedField = .keyword
            return
        }
        guard !watchItems.contains(where: { $0.keyword == kw }) else {
            errorText = "关键词「\(kw)」已经添加过了。"
            return
        }
        errorText = nil
        watchItems.append(WizardWatch(keyword: kw, action: newKeywordAction, enabled: true, cooldownMin: 30, dailyLimit: 20))
        newKeyword = ""
        focusedField = .keyword
    }

    private func toggleChat(_ c: PushChatCandidate) {
        if let idx = selectedChats.firstIndex(where: { $0.chatId == c.chatId }) {
            selectedChats.remove(at: idx)
        } else {
            selectedChats.append(PushTaskChat(id: nil, taskId: nil, chatId: c.chatId, chatName: c.displayName,
                                              windowMode: "inherit", windowValue: 24, windowUnit: "hours",
                                              keywords: [], sort: selectedChats.count, isGroup: c.isGroup))
        }
        errorText = nil
    }

    private func searchChats() {
        chatSearching = true
        chatSearchError = nil
        let q = chatQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        Task {
            let items = await model.searchChats(q)
            chatCandidates = items
            chatSearching = false
            if items.isEmpty { chatSearchError = "没有找到匹配的会话。换个关键词，或直接搜索看最近会话。" }
        }
    }

    // MARK: Step 2

    private var stepTwo: some View {
        VStack(alignment: .leading, spacing: 14) {
            sectionTitle("任务名称与推送时间", "到点后会自动整理上一次推送之后的新消息（或你指定的时间范围）。")
            field("任务名称 *", text: $name, placeholder: "例如：周五群聊摘要", focus: .name)
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("每天什么时候推送 *").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                    Spacer()
                    Button("添加时间") { times.append("20:00") }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .accessibilityLabel("添加推送时间")
                }
                FlowLayout(spacing: 6) {
                    ForEach(Array(times.enumerated()), id: \.offset) { idx, t in
                        HStack(spacing: 4) {
                            DatePicker("", selection: Binding(get: {
                                parseHM(t) ?? Date()
                            }, set: { newDate in
                                if idx < times.count { times[idx] = formatHM(newDate) }
                            }), displayedComponents: .hourAndMinute)
                            .labelsHidden()
                            .datePickerStyle(.stepperField)
                            .frame(width: 78)
                            .accessibilityLabel("第 \(idx + 1) 个推送时间")
                            if times.count > 1 {
                                Button {
                                    times.remove(at: idx)
                                } label: {
                                    Image(systemName: "xmark").font(.system(size: 9, weight: .bold)).foregroundStyle(Palette.ink3)
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(.horizontal, 7).frame(height: 32)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                    }
                }
            }
            VStack(alignment: .leading, spacing: 6) {
                Text("哪些天推送（不选就是每天）").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                HStack(spacing: 6) {
                    ForEach(1...7, id: \.self) { d in
                        let labels = [1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "日"]
                        let on = weekdays.contains(d)
                        Button {
                            if on { weekdays.remove(d) } else { weekdays.insert(d) }
                        } label: {
                            Text("周\(labels[d] ?? "")")
                                .font(.system(size: 11.5, weight: on ? .semibold : .regular))
                                .foregroundStyle(on ? Palette.accentInk : Palette.ink2)
                                .padding(.horizontal, 10).frame(height: 28)
                                .background(Capsule().fill(on ? Palette.accentSoft : Palette.surface))
                                .overlay(Capsule().stroke(on ? Palette.accentLine : Palette.border, lineWidth: 1))
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("周\(labels[d] ?? "")")
                        .accessibilityAddTraits(on ? .isSelected : [])
                    }
                }
            }
            VStack(alignment: .leading, spacing: 6) {
                Text("每次看哪段时间的消息").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                Picker("时间范围", selection: $windowMode) {
                    Text("从上次推送之后算起（第一次看最近 24 小时）").tag("since_last")
                    Text("固定最近几小时").tag("hours")
                    Text("固定最近几天").tag("days")
                }
                .labelsHidden().pickerStyle(.radioGroup)
                if windowMode == "hours" || windowMode == "days" {
                    HStack(spacing: 8) {
                        TextField("数值", value: $windowValue, format: .number)
                            .textFieldStyle(.plain).font(TypeScale.small)
                            .padding(.horizontal, 8).frame(width: 70, height: 28)
                            .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                        Text(windowMode == "days" ? "天（1 到 366）" : "小时（1 到 8784）")
                            .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    }
                }
            }
            HStack(alignment: .top, spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("用哪个 AI 写摘要").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                    Picker("AI 模型", selection: $llmId) {
                        Text("还没设置 AI").tag(Optional<Int>.none)
                        ForEach(aiProfiles) { p in Text(p.displayName).tag(Optional(p.id)) }
                    }
                    .labelsHidden().pickerStyle(.menu)
                    if aiProfiles.isEmpty {
                        Text("还没有 AI 模型，可以先去 AI 模型页添加；没有 AI 时会只做简单转发。").font(.system(size: 10.5)).foregroundStyle(Palette.warning)
                    }
                }
                Spacer(minLength: 10)
                VStack(alignment: .leading, spacing: 4) {
                    Text("发到哪个手机通知").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                    Picker("手机通知", selection: $barkId) {
                        Text("还没设置手机通知").tag(Optional<Int>.none)
                        ForEach(barkProfiles) { b in Text(b.displayName).tag(Optional(b.id)) }
                    }
                    .labelsHidden().pickerStyle(.menu)
                    if barkProfiles.isEmpty {
                        Text("还没有手机通知，任务会先能保存但发不出去；去手机通知页粘贴 Bark 链接即可。").font(.system(size: 10.5)).foregroundStyle(Palette.warning)
                    }
                }
            }
            Toggle("这次没有新消息时，也发一条“没有新消息”的通知", isOn: $sendEmpty)
                .font(TypeScale.small).foregroundStyle(Palette.ink2)
                .toggleStyle(.checkbox)
        }
    }

    // MARK: Step 3

    private var stepThree: some View {
        VStack(alignment: .leading, spacing: 14) {
            sectionTitle("摘要要怎么写", "留空就用默认的整理方式；也可以写几句你自己的要求。")
            Toggle("保存后立即启用（到点会自动推送）", isOn: $enabled)
                .font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                .toggleStyle(.switch).controlSize(.small)
            VStack(alignment: .leading, spacing: 4) {
                Text("给 AI 的额外要求（可选）").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                TextEditor(text: $prompt)
                    .font(TypeScale.small).foregroundStyle(Palette.ink)
                    .frame(height: 110)
                    .padding(6)
                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                    .accessibilityLabel("给 AI 的额外要求")
                Text("例如：只挑出需要我回复的事，按联系人分组；不要提无关的闲聊。")
                    .font(.system(size: 10.5)).foregroundStyle(Palette.ink3)
            }
            HStack(spacing: 12) {
                numberField("每个会话最多看多少条", value: $maxMessages, range: 10...2000)
                numberField("每个会话最多取多少字", value: $maxChars, range: 2000...100000)
            }
            VStack(alignment: .leading, spacing: 6) {
                Text("免打扰时段（可选）").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                HStack(spacing: 8) {
                    TextField("开始，例如 23:00", text: $quietStart)
                        .textFieldStyle(.plain).font(TypeScale.small)
                        .padding(.horizontal, 9).frame(width: 150, height: 30)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                        .accessibilityLabel("免打扰开始时间")
                    Text("到").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                    TextField("结束，例如 08:00", text: $quietEnd)
                        .textFieldStyle(.plain).font(TypeScale.small)
                        .padding(.horizontal, 9).frame(width: 150, height: 30)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                        .accessibilityLabel("免打扰结束时间")
                }
                Text("免打扰期间不会发手机通知；留空表示不限制。").font(.system(size: 10.5)).foregroundStyle(Palette.ink3)
            }
            HStack(spacing: 18) {
                Toggle("包含公众号 / 服务号消息", isOn: $includeOfficial)
                    .font(TypeScale.small).foregroundStyle(Palette.ink2).toggleStyle(.checkbox)
                Toggle("包含我自己发的消息", isOn: $includeSelf)
                    .font(TypeScale.small).foregroundStyle(Palette.ink2).toggleStyle(.checkbox)
            }
            VStack(alignment: .leading, spacing: 4) {
                Text("任务小结").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                Text(summaryLine)
                    .font(TypeScale.small).foregroundStyle(Palette.ink2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
        }
    }

    private var summaryLine: String {
        let target = isKeyword ? "\(watchItems.count) 个关键词" : "\(selectedChats.count) 个会话"
        let when = "\((times.isEmpty ? ["—"] : times).joined(separator: "、")) · \(weekdays.isEmpty ? "每天" : PushFormat.weekdayText(Array(weekdays)))"
        let ai = aiProfiles.first(where: { $0.id == llmId })?.displayName ?? "没设置 AI"
        let bark = barkProfiles.first(where: { $0.id == barkId })?.displayName ?? "没设置手机通知"
        return "「\(name.isEmpty ? "未命名任务" : name)」· \(target) · \(when) · AI：\(ai) · 手机通知：\(bark)"
    }

    // MARK: Helpers

    private func sectionTitle(_ title: String, _ subtitle: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title).font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
            Text(subtitle).font(TypeScale.xs).foregroundStyle(Palette.ink3).fixedSize(horizontal: false, vertical: true)
        }
    }

    private func field(_ title: String, text: Binding<String>, placeholder: String, focus: WizardField) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(TypeScale.xs).foregroundStyle(Palette.ink2)
            TextField(placeholder, text: text)
                .textFieldStyle(.plain)
                .font(TypeScale.small)
                .foregroundStyle(Palette.ink)
                .padding(.horizontal, 9).frame(height: 32)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                .focused($focusedField, equals: focus)
                .accessibilityLabel(title.replacingOccurrences(of: " *", with: ""))
        }
    }

    private func numberField(_ title: String, value: Binding<Int>, range: ClosedRange<Int>) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(TypeScale.xs).foregroundStyle(Palette.ink2)
            TextField(title, value: value, format: .number)
                .textFieldStyle(.plain).font(TypeScale.small)
                .padding(.horizontal, 9).frame(height: 30)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                .accessibilityLabel(title)
        }
    }

    private func parseHM(_ s: String) -> Date? {
        let parts = s.split(separator: ":")
        guard parts.count == 2, let h = Int(parts[0]), let m = Int(parts[1]) else { return nil }
        var comps = Calendar.current.dateComponents([.year, .month, .day], from: Date())
        comps.hour = h; comps.minute = m
        return Calendar.current.date(from: comps)
    }

    private func formatHM(_ d: Date) -> String {
        let comps = Calendar.current.dateComponents([.hour, .minute], from: d)
        return String(format: "%02d:%02d", comps.hour ?? 0, comps.minute ?? 0)
    }

    // MARK: Validation / navigation

    private func validate(step n: Int) -> String? {
        if n == 1 {
            if isKeyword {
                if watchItems.isEmpty { return "先添加至少一个关键词，再点下一步。" }
            } else {
                if selectedChats.isEmpty { return "先选至少一个群聊或单聊，再点下一步。" }
                if selectedChats.count > 60 { return "一次最多关注 60 个会话，请少选一些。" }
            }
            return nil
        }
        if n == 2 {
            let nm = name.trimmingCharacters(in: .whitespacesAndNewlines)
            if nm.isEmpty {
                focusedField = .name
                return "先给这个推送任务起个名字，方便在列表里认出它。"
            }
            if times.isEmpty { return "至少要有一个推送时间。" }
            for t in times {
                if parseHM(t) == nil { return "推送时间格式不对，请重新选择。" }
            }
            if (windowMode == "hours" || windowMode == "days") {
                let maxV = windowMode == "days" ? 366.0 : 8784.0
                if windowValue <= 0 || windowValue > maxV { return "每次看多大的范围需要大于 0 且在允许范围内。" }
            }
            return nil
        }
        if maxMessages < 10 || maxMessages > 2000 { return "每个会话最多看的消息条数需要在 10 到 2000 之间。" }
        if maxChars < 2000 || maxChars > 100000 { return "每个会话最多取的字数需要在 2000 到 100000 之间。" }
        if !quietStart.isEmpty || !quietEnd.isEmpty {
            if parseHM(quietStart) == nil || parseHM(quietEnd) == nil {
                return "免打扰时段需要同时填写开始和结束时间，格式如 23:00 与 08:00。"
            }
        }
        return nil
    }

    private func goNext() {
        if let msg = validate(step: step) {
            validationMessage = msg
            errorText = msg
            showValidationAlert = true
            return
        }
        errorText = nil
        if step < 3 { step += 1 }
    }

    private func save() {
        for n in 1...3 {
            if let msg = validate(step: n) {
                step = n
                errorText = msg
                validationMessage = msg
                showValidationAlert = true
                return
            }
        }
        saving = true
        errorText = nil
        let chatsBody: [[String: Any]] = selectedChats.map { c in
            [
                "chat_id": c.chatId,
                "chat_name": c.displayName,
                "keywords": c.keywords ?? [String](),
                "window_mode": c.windowMode ?? "inherit",
                "window_value": c.windowValue ?? 24.0,
                "window_unit": c.windowUnit ?? "hours",
            ]
        }
        let watchBody: [[String: Any]] = watchItems.map { w in
            [
                "keyword": w.keyword,
                "action": w.action,
                "enabled": w.enabled,
                "cooldown_min": w.cooldownMin,
                "daily_limit": w.dailyLimit,
            ]
        }
        var body: [String: Any] = [
            "name": name.trimmingCharacters(in: .whitespacesAndNewlines),
            "enabled": enabled,
            "kind": isKeyword ? "keyword" : "session",
            "times": times,
            "weekdays": Array(weekdays).sorted(),
            "window_mode": windowMode,
            "window_value": windowMode == "since_last" ? 24.0 : windowValue,
            "window_unit": windowMode == "days" ? "days" : "hours",
            "llm_profile_id": llmId as Any,
            "bark_profile_id": barkId as Any,
            "prompt": prompt,
            "send_empty": sendEmpty,
            "max_messages_per_chat": maxMessages,
            "max_chars_per_chat": maxChars,
            "include_official": includeOfficial,
            "include_self": includeSelf,
            "quiet_start": quietStart.trimmingCharacters(in: .whitespacesAndNewlines),
            "quiet_end": quietEnd.trimmingCharacters(in: .whitespacesAndNewlines),
        ]
        if let llmId { body["llm_profile_id"] = llmId } else { body["llm_profile_id"] = NSNull() }
        if let barkId { body["bark_profile_id"] = barkId } else { body["bark_profile_id"] = NSNull() }
        if isEditingExisting, let task = editing {
            body["id"] = task.id
        }
        if isKeyword {
            body["watch_keywords"] = watchBody
        } else {
            body["chats"] = chatsBody
        }
        Task {
            let ok = await model.saveTask(body)
            saving = false
            if ok {
                isPresented = false
            } else {
                let msg = model.actionMessage ?? "保存没有成功，请稍后再试。"
                errorText = msg
                validationMessage = msg
                showValidationAlert = true
            }
        }
    }
}

private enum WizardField: Hashable {
    case chatQuery, keyword, name
}

private struct WizardWatch: Identifiable {
    let id = UUID()
    var keyword: String
    var action: String
    var enabled: Bool
    var cooldownMin: Int
    var dailyLimit: Int
}

// MARK: - Preview sheet

struct PushPreviewSheet: View {
    @EnvironmentObject private var app: AppState
    let task: PushTask?
    let response: PushPreviewResponse
    @Binding var isPresented: Bool

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("摘要预览").font(TypeScale.section).foregroundStyle(Palette.ink)
                    Text("\(task?.displayName ?? "推送任务") · 只在本机显示，没有发送到手机")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                Spacer()
                Button("关闭") { isPresented = false }.buttonStyle(GhostButtonStyle(size: .small))
            }
            .padding(.horizontal, 18).frame(height: 56)
            Divider().overlay(Palette.border)
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    if response.ok == false {
                        InfoBanner(kind: .warning, title: "预览没生成出来", message: response.message ?? response.error ?? "请稍后再试。")
                    } else {
                        let stats = response.report?.stats
                        HStack(spacing: 10) {
                            previewStat("会话", PushFormat.niceNumber(stats?.chats ?? 0))
                            previewStat("消息", PushFormat.niceNumber(stats?.includedMessages ?? 0))
                            previewStat("命中关键词", PushFormat.niceNumber(stats?.keywordHits ?? stats?.keywords ?? 0))
                        }
                        VStack(alignment: .leading, spacing: 6) {
                            HStack {
                                Text("摘要文本").font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                                Spacer()
                                Button("复制摘要") {
                                    NSPasteboard.general.clearContents()
                                    NSPasteboard.general.setString(response.reportText ?? "", forType: .string)
                                    app.toast("已复制摘要", style: .ok)
                                }
                                .buttonStyle(GhostButtonStyle(size: .small))
                            }
                            if let report = response.reportText, !report.isEmpty {
                                MarkdownDocumentView(text: report)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(10)
                                    .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                            } else {
                                Text("（没有摘要文本）")
                                    .font(TypeScale.small).foregroundStyle(Palette.ink3)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(10)
                                    .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface2))
                            }
                        }
                        if let card = response.barkCard {
                            VStack(alignment: .leading, spacing: 6) {
                                Text("手机通知预览").font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                                if let title = card.title, !title.isEmpty {
                                    Text(title).font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                                }
                                if let parts = card.parts, !parts.isEmpty {
                                    ForEach(Array(parts.enumerated()), id: \.offset) { idx, p in
                                        VStack(alignment: .leading, spacing: 2) {
                                            if let t = p.title, !t.isEmpty {
                                                Text(t).font(TypeScale.xs).foregroundStyle(Palette.accentInk)
                                            }
                                            Text(p.body ?? p.markdown ?? "")
                                                .font(TypeScale.small).foregroundStyle(Palette.ink2)
                                                .textSelection(.enabled)
                                        }
                                        if idx < parts.count - 1 { Divider().overlay(Palette.border) }
                                    }
                                }
                                FlowLayout(spacing: 5) {
                                    if let f = card.format { TagBadge(text: f == "plain" ? "纯文本" : "图文卡片", style: .neutral) }
                                    if let d = card.detailLevel { TagBadge(text: d, style: .neutral) }
                                    if card.allowSplit == true { TagBadge(text: "允许拆成多条", style: .warning) }
                                }
                            }
                            .padding(12)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface))
                            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
                        }
                    }
                }
                .padding(18)
            }
        }
        .frame(width: 660, height: 600)
        .background(Palette.bg)
    }

    private func previewStat(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label).font(TypeScale.xs).foregroundStyle(Palette.ink3)
            Text(value).font(.system(size: 17, weight: .semibold)).foregroundStyle(Palette.ink)
        }
        .padding(10).frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusMd).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusMd).stroke(Palette.border, lineWidth: 1))
    }
}

// MARK: - LLM editor

struct LLMEditorSheet: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: PushModel
    let profile: LLMProfile?
    @Binding var isPresented: Bool

    @State private var name = ""
    @State private var temperature = 0.3
    @State private var maxTokens = 1200
    @State private var timeoutSec = 90
    @State private var routes: [LLMRouteDraft] = [LLMRouteDraft()]
    @State private var saving = false
    @State private var errorText: String?
    @State private var fetchedModels: [String] = []
    @State private var fetchingModelsFor: Int?
    @State private var fetchError: String?
    @State private var testingRouteIndex: Int?
    @State private var testResults: [Int: PushTestResult] = [:]
    @State private var initialized = false
    @State private var showValidationAlert = false
    @State private var validationMessage = ""

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(profile == nil ? "添加 AI 模型" : "编辑 AI 模型").font(TypeScale.section).foregroundStyle(Palette.ink)
                    Text("密钥只写进这台 Mac 的系统钥匙串；读取后不会在界面里回显完整密钥。")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                Spacer()
                Button("取消") { isPresented = false }.buttonStyle(GhostButtonStyle(size: .small))
                Button(saving ? "保存中…" : "保存") { save() }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                    .disabled(saving)
                    .accessibilityLabel("保存 AI 模型")
            }
            .padding(.horizontal, 18).frame(height: 58)
            Divider().overlay(Palette.border)
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if let errorText, !errorText.isEmpty {
                        InfoBanner(kind: .danger, title: nil, message: errorText)
                    }
                    VStack(alignment: .leading, spacing: 4) {
                        Text("配置名称 *").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                        TextField("例如：DeepSeek / 本机 Ollama", text: $name)
                            .textFieldStyle(.plain).font(TypeScale.small).foregroundStyle(Palette.ink)
                            .padding(.horizontal, 9).frame(height: 32)
                            .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                            .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                            .accessibilityLabel("配置名称")
                    }
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("线路").font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                            Text("主线路失败时会按顺序自动换备用线路；备用线路可以沿用主线路密钥，也可以单独填。")
                                .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        }
                        Spacer()
                        Button {
                            routes.append(LLMRouteDraft(usePrimaryKey: true))
                        } label: {
                            Label("添加备用线路", systemImage: "plus")
                        }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .accessibilityLabel("添加备用线路")
                    }
                    ForEach(Array(routes.enumerated()), id: \.element.id) { idx, route in
                        routeEditor(index: idx, route: route)
                    }
                    VStack(alignment: .leading, spacing: 8) {
                        Text("生成参数").font(TypeScale.bodySemibold).foregroundStyle(Palette.ink)
                        HStack(spacing: 12) {
                            VStack(alignment: .leading, spacing: 3) {
                                Text("创造性（温度）：\(String(format: "%.1f", temperature))")
                                    .font(TypeScale.xs).foregroundStyle(Palette.ink2)
                                Slider(value: $temperature, in: 0...1, step: 0.1).frame(width: 180)
                            }
                            VStack(alignment: .leading, spacing: 3) {
                                Text("最长回复 tokens").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                                TextField("1200", value: $maxTokens, format: .number)
                                    .textFieldStyle(.plain).font(TypeScale.small)
                                    .padding(.horizontal, 8).frame(width: 90, height: 28)
                                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                            }
                            VStack(alignment: .leading, spacing: 3) {
                                Text("最多等（秒）").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                                TextField("90", value: $timeoutSec, format: .number)
                                    .textFieldStyle(.plain).font(TypeScale.small)
                                    .padding(.horizontal, 8).frame(width: 80, height: 28)
                                    .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                                    .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                            }
                        }
                    }
                }
                .padding(18)
            }
        }
        .frame(width: 700, height: 680)
        .background(Palette.bg)
        .onAppear {
            if !initialized { initialize() }
            applyDebugHooks()
        }
        .alert("还差一点", isPresented: $showValidationAlert) {
            Button("知道了", role: .cancel) {}
        } message: { Text(validationMessage) }
    }

    private func routeEditor(index idx: Int, route routeDraft: LLMRouteDraft) -> some View {
        let isPrimary = idx == 0
        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Text(isPrimary ? "主线路" : "备用线路 \(idx)")
                    .font(TypeScale.smallMedium).foregroundStyle(Palette.ink)
                if isPrimary { TagBadge(text: "先用这条", style: .success) }
                Spacer()
                if !isPrimary {
                    Button("移除") { if idx < routes.count { routes.remove(at: idx) } }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .accessibilityLabel("移除备用线路 \(idx)")
                }
            }
            HStack(spacing: 10) {
                labeledField("线路名称", text: $routes[idx].label, placeholder: isPrimary ? "主线路" : "备用 \(idx)")
                labeledField("服务地址", text: $routes[idx].baseUrl, placeholder: "https://api.example.com/v1")
            }
            HStack(spacing: 8) {
                if AIPrivacy.isLocalURL(routes[idx].baseUrl) {
                    TagBadge(text: "本机模型 · 数据不出本机", style: .success)
                } else if !routes[idx].baseUrl.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    TagBadge(text: "远程模型 · 会收到抽样聊天摘录", style: .info)
                }
                Button("填入本机 Ollama 默认地址") {
                    routes[idx].baseUrl = AIPrivacy.ollamaDefaultBaseURL
                    if name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { name = "本机 Ollama" }
                }
                .buttonStyle(GhostButtonStyle(size: .small))
                .accessibilityLabel("填入本机 Ollama 默认地址")
                Spacer()
            }
            Text("LM Studio 等任何 OpenAI 兼容本机服务亦可（本机模型密钥可留空/任意）。")
                .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 10) {
                labeledField("模型名", text: $routes[idx].model, placeholder: "例如：deepseek-chat")
                VStack(alignment: .leading, spacing: 4) {
                    Text("密钥").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                    SecureField(secretPlaceholder(idx: idx), text: $routes[idx].apiKey)
                        .textFieldStyle(.plain).font(TypeScale.small).foregroundStyle(Palette.ink)
                        .padding(.horizontal, 9).frame(height: 32)
                        .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                        .disabled(!isPrimary && routes[idx].usePrimaryKey)
                        .opacity(!isPrimary && routes[idx].usePrimaryKey ? 0.5 : 1)
                        .accessibilityLabel("线路 \(idx + 1) 密钥")
                }
            }
            if !isPrimary {
                Toggle("沿用主线路", isOn: $routes[idx].usePrimaryKey)
                    .font(TypeScale.xs).foregroundStyle(Palette.ink2)
                    .toggleStyle(.checkbox)
                    .accessibilityLabel("线路 \(idx + 1) 沿用主线路")
            }
            HStack(spacing: 8) {
                Button(fetchingModelsFor == idx ? "读取中…" : "读取可用模型") { fetchModels(idx: idx) }
                    .buttonStyle(GhostButtonStyle(size: .small))
                    .disabled(fetchingModelsFor != nil)
                    .accessibilityLabel("读取可用模型")
                if profile != nil {
                    Button(testingRouteIndex == idx ? "测试中…" : "测试此线路") { testRoute(idx: idx) }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .disabled(testingRouteIndex != nil)
                        .accessibilityLabel("测试线路 \(idx + 1)")
                } else {
                    Text("先保存后可以测试线路").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                if routes[idx].apiKey.isEmpty == false {
                    Button("清除已填密钥") { routes[idx].apiKey = ""; routes[idx].clearKey = !isPrimary }
                        .buttonStyle(GhostButtonStyle(size: .small))
                        .accessibilityLabel("清除线路 \(idx + 1) 已填密钥")
                }
                Spacer()
            }
            if fetchingModelsFor == idx {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.mini)
                    Text("正在读取可用模型…").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
            }
            if let fetchError, !fetchError.isEmpty, fetchingModelsFor == idx {
                Text(fetchError).font(TypeScale.xs).foregroundStyle(Palette.danger)
            }
            if !fetchedModels.isEmpty, fetchingModelsFor == idx {
                Text("读取到 \(fetchedModels.count) 个模型，点一个填到模型名：").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                FlowLayout(spacing: 5) {
                    ForEach(Array(fetchedModels.prefix(24).enumerated()), id: \.offset) { _, m in
                        Button {
                            if idx < routes.count { routes[idx].model = m }
                        } label: {
                            Text(m).font(.system(size: 10.5, weight: .medium))
                                .foregroundStyle(routes[idx].model == m ? Palette.accentInk : Palette.ink2)
                                .padding(.horizontal, 7).frame(height: 22)
                                .background(Capsule().fill(routes[idx].model == m ? Palette.accentSoft : Palette.surface2))
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("使用模型 \(m)")
                    }
                }
            }
            if let res = testResults[idx] {
                Text(res.ok == true ? "✓ 连接成功：\(res.message ?? "")" : "✗ 失败：\(res.error ?? "未知错误")")
                    .font(TypeScale.xs).foregroundStyle(res.ok == true ? Palette.success : Palette.danger)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: Metrics.radiusLg).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: Metrics.radiusLg).stroke(isPrimary ? Palette.accentLine : Palette.border, lineWidth: 1))
    }

    private func secretPlaceholder(idx: Int) -> String {
        if idx == 0 {
            return profile?.hasApiKey == true ? "已保存；留空表示不改" : "粘贴密钥（本地模型可留空）"
        }
        if routes[idx].usePrimaryKey { return "沿用主线路" }
        return routes[idx].hasSavedKey ? "已保存；留空表示不改" : "粘贴备用线路密钥"
    }

    private func labeledField(_ title: String, text: Binding<String>, placeholder: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(TypeScale.xs).foregroundStyle(Palette.ink2)
            TextField(placeholder, text: text)
                .textFieldStyle(.plain).font(TypeScale.small).foregroundStyle(Palette.ink)
                .padding(.horizontal, 9).frame(height: 32)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                .accessibilityLabel(title)
        }
    }

    private func initialize() {
        guard !initialized else { return }
        initialized = true
        guard let p = profile else { return }
        name = p.name ?? ""
        temperature = p.temperature ?? 0.3
        maxTokens = p.maxTokens ?? 1200
        timeoutSec = p.timeoutSec ?? 90
        let rs = p.routes ?? []
        if rs.isEmpty {
            routes = [LLMRouteDraft(label: "主线路", baseUrl: p.baseUrl ?? "", model: p.model ?? "")]
        } else {
            routes = rs.enumerated().map { idx, r in
                let raw = (r.label ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let label = raw.isEmpty || raw == "主线" ? (idx == 0 ? "主线路" : "备用 \(idx)") : raw
                return LLMRouteDraft(label: label,
                              baseUrl: r.baseUrl ?? "", model: r.model ?? "",
                              usePrimaryKey: r.usePrimaryKey ?? true,
                              hasSavedKey: r.hasApiKey == true || (idx == 0 && p.hasApiKey == true),
                              routerId: r.id)
            }
        }
    }

    private func applyDebugHooks() {
        let env = ProcessInfo.processInfo.environment
        if env["TREEMOIR_OPEN_LLM_ROUTE"] == "backup", routes.count < 2 {
            routes.append(LLMRouteDraft(label: "备用线路", usePrimaryKey: true))
        }
        if env["TREEMOIR_LLM_FETCH_MODELS"] == "1" {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { fetchModels(idx: 0) }
        }
    }

    private func fetchModels(idx: Int) {
        guard idx < routes.count else { return }
        fetchingModelsFor = idx
        fetchError = nil
        fetchedModels = []
        let r = routes[idx]
        var body: [String: Any] = [
            "base_url": r.baseUrl.trimmingCharacters(in: .whitespacesAndNewlines),
            "api_key": r.apiKey,
        ]
        if let pid = profile?.id {
            body["profile_id"] = pid
            if let rid = r.routerId, r.apiKey.isEmpty, idx > 0, !r.usePrimaryKey { body["route_id"] = rid }
        }
        Task {
            let res = await model.fetchModels(body)
            fetchingModelsFor = idx
            if let res, res.ok == true {
                fetchedModels = res.models ?? []
                if fetchedModels.isEmpty { fetchError = "服务返回了空模型列表。" }
            } else {
                fetchError = res?.error ?? "读取失败，请检查服务地址与密钥。"
            }
        }
    }

    private func testRoute(idx: Int) {
        guard let p = profile, idx < routes.count else { return }
        testingRouteIndex = idx
        let rid = routes[idx].routerId
        Task {
            let res = await model.testLLM(p, routeId: rid)
            testingRouteIndex = nil
            if let res { testResults[idx] = res }
        }
    }

    private func save() {
        let nm = name.trimmingCharacters(in: .whitespacesAndNewlines)
        if nm.isEmpty {
            validationMessage = "先给这个 AI 模型配置起个名字。"
            errorText = validationMessage
            showValidationAlert = true
            return
        }
        if routes.isEmpty {
            validationMessage = "至少需要一条主线路。"
            errorText = validationMessage
            showValidationAlert = true
            return
        }
        let b0 = routes[0].baseUrl.trimmingCharacters(in: .whitespacesAndNewlines)
        if !b0.hasPrefix("http://") && !b0.hasPrefix("https://") {
            validationMessage = "主线路服务地址需要以 http:// 或 https:// 开头。"
            errorText = validationMessage
            showValidationAlert = true
            return
        }
        if routes[0].model.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            validationMessage = "主线路模型名不能为空。"
            errorText = validationMessage
            showValidationAlert = true
            return
        }
        for (i, r) in routes.enumerated() where i > 0 {
            if !r.usePrimaryKey {
                let bu = r.baseUrl.trimmingCharacters(in: .whitespacesAndNewlines)
                if !bu.hasPrefix("http://") && !bu.hasPrefix("https://") {
                    validationMessage = "备用线路 \(i) 的服务地址需要以 http:// 或 https:// 开头。"
                    errorText = validationMessage
                    showValidationAlert = true
                    return
                }
            }
            if r.model.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                validationMessage = "备用线路 \(i) 的模型名不能为空。"
                errorText = validationMessage
                showValidationAlert = true
                return
            }
        }
        if maxTokens < 64 || maxTokens > 32000 {
            validationMessage = "最长回复 tokens 需要在 64 到 32000 之间。"
            errorText = validationMessage
            showValidationAlert = true
            return
        }
        if timeoutSec < 10 || timeoutSec > 600 {
            validationMessage = "超时秒数需要在 10 到 600 之间。"
            errorText = validationMessage
            showValidationAlert = true
            return
        }
        saving = true
        errorText = nil
        var body: [String: Any] = [
            "name": nm,
            "temperature": temperature,
            "max_tokens": maxTokens,
            "timeout_sec": timeoutSec,
        ]
        if let p = profile { body["id"] = p.id }
        let primaryBase = routes[0].baseUrl.trimmingCharacters(in: .whitespacesAndNewlines)
        let primaryModel = routes[0].model.trimmingCharacters(in: .whitespacesAndNewlines)
        body["base_url"] = primaryBase
        body["model"] = primaryModel
        if !routes[0].apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            body["api_key"] = routes[0].apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        if routes[0].clearKey { body["clear_key"] = true }
        var routeBodies: [[String: Any]] = []
        for (i, r) in routes.enumerated() {
            var rb: [String: Any] = [
                "label": r.label.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? (i == 0 ? "主线路" : "备用 \(i)") : r.label.trimmingCharacters(in: .whitespacesAndNewlines),
                "base_url": r.baseUrl.trimmingCharacters(in: .whitespacesAndNewlines),
                "model": r.model.trimmingCharacters(in: .whitespacesAndNewlines),
                "use_primary_key": i == 0 ? true : r.usePrimaryKey,
                "api_key": (i > 0 && r.usePrimaryKey) ? "" : r.apiKey.trimmingCharacters(in: .whitespacesAndNewlines),
            ]
            if i == 0 {
                rb["base_url"] = primaryBase
                rb["label"] = r.label.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "主线路" : r.label.trimmingCharacters(in: .whitespacesAndNewlines)
            } else if let rid = r.routerId {
                rb["id"] = rid
            }
            if r.clearKey && i > 0 { rb["clear_key"] = true }
            routeBodies.append(rb)
        }
        body["routes"] = routeBodies
        Task {
            let ok = await model.saveLLM(body)
            saving = false
            if ok {
                isPresented = false
                app.toast("AI 模型已保存", style: .ok)
            } else {
                let msg = model.actionMessage ?? "没有保存成功，请稍后再试。"
                errorText = msg
                validationMessage = msg
                showValidationAlert = true
            }
        }
    }
}

private struct LLMRouteDraft: Identifiable {
    let id = UUID()
    var label: String = ""
    var baseUrl: String = ""
    var model: String = ""
    var apiKey: String = ""
    var usePrimaryKey: Bool = true
    var hasSavedKey: Bool = false
    var clearKey: Bool = false
    var routerId: Int? = nil
}

// MARK: - Bark editor

struct BarkEditorSheet: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: PushModel
    let profile: BarkProfile?
    @Binding var isPresented: Bool

    @State private var name = ""
    @State private var serverUrl = "https://api.day.app"
    @State private var deviceKey = ""
    @State private var groupName = "Treemoir"
    @State private var sound = ""
    @State private var level = "active"
    @State private var icon = ""
    @State private var jumpUrl = ""
    @State private var isArchive = true
    @State private var renderFormat = "markdown"
    @State private var detailLevel = "compact"
    @State private var allowSplit = false
    @State private var useEmoji = false
    @State private var clearKey = false
    @State private var saving = false
    @State private var errorText: String?
    @State private var parseMessage: String?
    @State private var parsing = false
    @State private var initialized = false
    @State private var showValidationAlert = false
    @State private var validationMessage = ""

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(profile == nil ? "新建手机通知" : "编辑手机通知").font(TypeScale.section).foregroundStyle(Palette.ink)
                    Text("设备码只保存在这台 Mac 的系统钥匙串；保存后的卡片只显示掩码。")
                        .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                }
                Spacer()
                Button("取消") { isPresented = false }.buttonStyle(GhostButtonStyle(size: .small))
                Button(saving ? "保存中…" : "保存") { save() }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
                    .disabled(saving)
                    .accessibilityLabel("保存手机通知")
            }
            .padding(.horizontal, 18).frame(height: 58)
            Divider().overlay(Palette.border)
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if let errorText, !errorText.isEmpty {
                        InfoBanner(kind: .danger, title: nil, message: errorText)
                    }
                    LazyVGrid(columns: [GridItem(.flexible(), spacing: 12), GridItem(.flexible(), spacing: 12)], alignment: .leading, spacing: 10) {
                        labeledField("配置名称 *", text: $name, placeholder: "例如：我的 iPhone")
                        labeledField("服务地址 *", text: $serverUrl, placeholder: "https://api.day.app")
                    }
                    VStack(alignment: .leading, spacing: 4) {
                        Text(profile == nil ? "设备码 *" : "设备码（留空表示不改）").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                        HStack(spacing: 8) {
                            SecureField(profile?.hasDeviceKey == true ? "已保存；留空表示不改" : "粘贴设备码或完整 Bark 推送链接", text: $deviceKey)
                                .textFieldStyle(.plain).font(TypeScale.small).foregroundStyle(Palette.ink)
                                .padding(.horizontal, 9).frame(height: 32)
                                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                                .accessibilityLabel("设备码")
                            Button(parsing ? "解析中…" : "解析链接") { parseLink() }
                                .buttonStyle(GhostButtonStyle(size: .small))
                                .disabled(parsing)
                                .accessibilityLabel("解析 Bark 链接")
                        }
                        if let parseMessage, !parseMessage.isEmpty {
                            Text(parseMessage).font(TypeScale.xs).foregroundStyle(parseMessage.hasPrefix("已") ? Palette.success : Palette.danger)
                        }
                        if profile?.hasDeviceKey == true {
                            Button("清除已保存的设备码") { clearKey = true; deviceKey = "" }
                                .buttonStyle(GhostButtonStyle(size: .small))
                                .accessibilityLabel("清除设备码")
                            if clearKey {
                                Text("保存后会移除钥匙串中的设备码，这个手机通知将无法发送。").font(TypeScale.xs).foregroundStyle(Palette.warning)
                            }
                        }
                    }
                    LazyVGrid(columns: [GridItem(.flexible(), spacing: 12), GridItem(.flexible(), spacing: 12)], alignment: .leading, spacing: 10) {
                        labeledField("通知分组", text: $groupName, placeholder: "Treemoir")
                        labeledField("提示音（可选）", text: $sound, placeholder: "例如：bell")
                        labeledField("通知图标（可选）", text: $icon, placeholder: "图标链接")
                        labeledField("点击跳转链接（可选）", text: $jumpUrl, placeholder: "https://")
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        Text("通知级别").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                        Picker("通知级别", selection: $level) {
                            Text("普通提醒").tag("active")
                            Text("重要提醒（时效性通知）").tag("timeSensitive")
                            Text("静默").tag("passive")
                        }
                        .labelsHidden().pickerStyle(.segmented).frame(maxWidth: 380)
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        Text("内容排版").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                        Picker("内容排版", selection: $renderFormat) {
                            Text("图文卡片（Markdown）").tag("markdown")
                            Text("纯文本").tag("plain")
                        }
                        .labelsHidden().pickerStyle(.segmented).frame(maxWidth: 320)
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        Text("内容长度").font(TypeScale.xs).foregroundStyle(Palette.ink2)
                        Picker("内容长度", selection: $detailLevel) {
                            Text("精简").tag("compact")
                            Text("标准").tag("standard")
                            Text("详细").tag("detailed")
                        }
                        .labelsHidden().pickerStyle(.segmented).frame(maxWidth: 320)
                    }
                    VStack(alignment: .leading, spacing: 7) {
                        Toggle("在 Bark 推送历史里保留", isOn: $isArchive)
                            .font(TypeScale.small).foregroundStyle(Palette.ink2).toggleStyle(.checkbox)
                        Toggle("用 Emoji 作为小标题", isOn: $useEmoji)
                            .font(TypeScale.small).foregroundStyle(Palette.ink2).toggleStyle(.checkbox)
                        Toggle("内容太长时允许拆成多条发送", isOn: $allowSplit)
                            .font(TypeScale.small).foregroundStyle(Palette.ink2).toggleStyle(.checkbox)
                    }
                }
                .padding(18)
            }
        }
        .frame(width: 660, height: 640)
        .background(Palette.bg)
        .onAppear {
            if !initialized { initialize() }
        }
        .alert("还差一点", isPresented: $showValidationAlert) {
            Button("知道了", role: .cancel) {}
        } message: { Text(validationMessage) }
    }

    private func labeledField(_ title: String, text: Binding<String>, placeholder: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(TypeScale.xs).foregroundStyle(Palette.ink2)
            TextField(placeholder, text: text)
                .textFieldStyle(.plain).font(TypeScale.small).foregroundStyle(Palette.ink)
                .padding(.horizontal, 9).frame(height: 32)
                .background(RoundedRectangle(cornerRadius: Metrics.radiusSm).fill(Palette.surface))
                .overlay(RoundedRectangle(cornerRadius: Metrics.radiusSm).stroke(Palette.border, lineWidth: 1))
                .accessibilityLabel(title.replacingOccurrences(of: " *", with: ""))
        }
    }

    private func initialize() {
        guard !initialized else { return }
        initialized = true
        guard let p = profile else { return }
        name = p.name ?? ""
        serverUrl = p.serverUrl ?? "https://api.day.app"
        groupName = p.groupName ?? "Treemoir"
        sound = p.sound ?? ""
        level = p.level ?? "active"
        icon = p.icon ?? ""
        jumpUrl = p.url ?? ""
        isArchive = (p.isArchive ?? 1) != 0
        renderFormat = p.renderFormat ?? "markdown"
        detailLevel = p.detailLevel ?? "compact"
        allowSplit = (p.allowSplit ?? 0) != 0
        useEmoji = (p.useEmoji ?? 0) != 0
    }

    private func parseLink() {
        let raw = deviceKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else {
            parseMessage = "请先粘贴 Bark 推送链接或设备码。"
            return
        }
        parsing = true
        parseMessage = nil
        Task {
            let res = await model.parseBark(raw)
            parsing = false
            if let res, res.ok == true {
                if let s = res.serverUrl, !s.isEmpty { serverUrl = s }
                parseMessage = "已识别 \(res.isCustomServer == true ? "自建 Bark 服务" : "Bark 官方服务") · 设备码 \(res.maskedKey ?? "已识别")"
            } else {
                parseMessage = res?.error ?? "没能识别这个链接，请检查后重试。"
            }
        }
    }

    private func save() {
        let nm = name.trimmingCharacters(in: .whitespacesAndNewlines)
        if nm.isEmpty {
            validationMessage = "先给这个手机通知配置起个名字。"
            errorText = validationMessage; showValidationAlert = true; return
        }
        let su = serverUrl.trimmingCharacters(in: .whitespacesAndNewlines)
        if !su.hasPrefix("http://") && !su.hasPrefix("https://") {
            validationMessage = "服务地址需要以 http:// 或 https:// 开头。"
            errorText = validationMessage; showValidationAlert = true; return
        }
        let key = deviceKey.trimmingCharacters(in: .whitespacesAndNewlines)
        if profile == nil && key.isEmpty {
            validationMessage = "新配置需要填写设备码（或粘贴完整 Bark 推送链接）。"
            errorText = validationMessage; showValidationAlert = true; return
        }
        if !key.isEmpty && (key.contains(" ") || key.contains("\n") || key.contains("://") || key.contains("/")) {
            validationMessage = "设备码里不能有空格、斜杠或完整链接；如果粘贴的是完整链接，请先点“解析链接”。"
            errorText = validationMessage; showValidationAlert = true; return
        }
        saving = true
        errorText = nil
        var body: [String: Any] = [
            "name": nm,
            "server_url": su,
            "group_name": groupName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "Treemoir" : groupName.trimmingCharacters(in: .whitespacesAndNewlines),
            "sound": sound.trimmingCharacters(in: .whitespacesAndNewlines),
            "level": level,
            "icon": icon.trimmingCharacters(in: .whitespacesAndNewlines),
            "url": jumpUrl.trimmingCharacters(in: .whitespacesAndNewlines),
            "is_archive": isArchive,
            "render_format": renderFormat,
            "detail_level": detailLevel,
            "allow_split": allowSplit,
            "use_emoji": useEmoji,
        ]
        if let p = profile { body["id"] = p.id }
        if !key.isEmpty { body["device_key"] = key }
        if clearKey { body["clear_key"] = true }
        Task {
            let ok = await model.saveBark(body)
            saving = false
            if ok {
                isPresented = false
                app.toast("手机通知已保存", style: .ok)
            } else {
                let msg = model.actionMessage ?? "没有保存成功，请稍后再试。"
                errorText = msg
                validationMessage = msg
                showValidationAlert = true
            }
        }
    }
}
