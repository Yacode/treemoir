import SwiftUI

struct GalleryView: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var gallery: GalleryModel
    @ObservedObject var search: SearchModel

    private let kindLabels: [(key: String, label: String)] = [
        ("all", "全部"), ("image", "图片"), ("video", "视频"), ("file", "文件"), ("voice", "语音"),
    ]

    var body: some View {
        VStack(spacing: 0) {
            topBar
            Divider().overlay(Palette.border)
            filterArea
            Divider().overlay(Palette.border)
            content
        }
        .background(Palette.bg)
    }

    private var backTitle: String {
        search.submittedQuery.isEmpty && search.items.isEmpty ? "返回首页" : "返回搜索结果"
    }

    private var topBar: some View {
        HStack(spacing: 10) {
            Button {
                search.viewMode = search.submittedQuery.isEmpty ? .home : .results
            } label: {
                HStack(spacing: 5) {
                    Image(systemName: "chevron.left").font(.system(size: 10, weight: .semibold))
                    Text(backTitle)
                }
            }
            .buttonStyle(GhostButtonStyle(size: .small))
            .accessibilityLabel(backTitle)
            Spacer(minLength: 8)
            VStack(alignment: .trailing, spacing: 1) {
                Text(gallery.title)
                    .font(TypeScale.section)
                    .foregroundStyle(Palette.ink)
                    .lineLimit(1)
                if gallery.loadedOnce && !gallery.loading {
                    Text("找到 \(Fmt.number(gallery.total)) 个附件")
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                }
            }
            Button {
                gallery.retry()
            } label: {
                Image(systemName: "arrow.clockwise")
                    .font(.system(size: 12, weight: .semibold))
            }
            .buttonStyle(IconButtonStyle(size: 30))
            .help("刷新附件")
            .accessibilityLabel("刷新附件")
        }
        .padding(.horizontal, 24)
        .frame(height: 52)
        .background(Palette.surface)
    }

    private var filterArea: some View {
        VStack(alignment: .leading, spacing: 6) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 7) {
                    ForEach(kindLabels, id: \.key) { item in
                        let n = gallery.counts?.count(for: item.key) ?? 0
                        let show = item.key == "all" || item.key == gallery.kind || gallery.counts == nil || n > 0
                        if show {
                            ChipButton(title: chipTitle(item.label, count: n, pending: gallery.counts == nil),
                                       active: gallery.kind == item.key) {
                                gallery.selectKind(item.key)
                            }
                            .accessibilityLabel("附件类型：\(item.label)")
                        }
                    }
                }
                .padding(.horizontal, 24)
            }
            if let locked = gallery.counts?.locked, locked > 0 {
                HStack(spacing: 6) {
                    Image(systemName: "lock.fill").font(.system(size: 10))
                    Text("其中 \(Fmt.number(locked)) 张为微信加密的图片，暂时看不了，只能看文件信息与下载。")
                }
                .font(TypeScale.xs)
                .foregroundStyle(Palette.warning)
                .padding(.horizontal, 24)
            }
            if !gallery.months.isEmpty && (gallery.kind == "all" || gallery.kind == "image") {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 7) {
                        ChipButton(title: "全部月份", active: gallery.month == nil) {
                            gallery.selectMonth(nil)
                        }
                        ForEach(gallery.months) { m in
                            let title = "\(m.month) \(Fmt.number(m.count ?? 0))" + ((m.locked ?? 0) > 0 ? " · 加密 \(m.locked ?? 0)" : "")
                            ChipButton(title: title, active: gallery.month == m.month) {
                                gallery.selectMonth(m.month)
                            }
                            .accessibilityLabel("月份：\(m.month)，\(m.count ?? 0) 个附件")
                        }
                    }
                    .padding(.horizontal, 24)
                }
            }
        }
        .padding(.vertical, 9)
        .background(Palette.bg)
    }

    private func chipTitle(_ label: String, count: Int, pending: Bool) -> String {
        pending ? label : "\(label) \(Fmt.number(count))"
    }

    @ViewBuilder
    private var content: some View {
        if gallery.loading && gallery.items.isEmpty {
            ScrollView {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 156), spacing: 12)], spacing: 12) {
                    ForEach(0..<8, id: \.self) { _ in
                        RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous)
                            .fill(Palette.surface)
                            .frame(height: 156)
                            .overlay(SkeletonBlock(height: 14, width: 72))
                    }
                }
                .padding(24)
            }
        } else if let err = gallery.error, gallery.items.isEmpty {
            VStack(spacing: 12) {
                Image(systemName: "folder.badge.questionmark")
                    .font(.system(size: 36))
                    .foregroundStyle(Palette.ink3)
                Text("附件暂时打不开").font(TypeScale.section).foregroundStyle(Palette.ink)
                Text("文件可能还在整理，或者本机服务正忙。稍后再试一次。")
                    .font(TypeScale.small).foregroundStyle(Palette.ink2)
                HStack(spacing: 8) {
                    Button("重试") { gallery.retry() }
                        .buttonStyle(PrimaryButtonStyle(size: .small))
                    Button(backTitle) { search.viewMode = search.submittedQuery.isEmpty ? .home : .results }
                        .buttonStyle(GhostButtonStyle(size: .small))
                }
                Text(err.detail).font(TypeScale.xs).foregroundStyle(Palette.ink3).lineLimit(2)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if gallery.items.isEmpty {
            EmptyStateView(
                illustration: "illust-empty-noresult",
                title: gallery.chatId != nil ? "这个会话里没有找到附件" : "还没有附件",
                message: gallery.kind == "image" ? "没有符合这个条件的图片，换个类型或月份试试。" : "换个类型或月份试试。"
            )
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    imageSections
                    otherSection
                    loadMoreBar
                }
                .frame(maxWidth: 1040, alignment: .leading)
                .frame(maxWidth: .infinity)
                .padding(.horizontal, 24)
                .padding(.top, 16)
                .padding(.bottom, 36)
            }
        }
    }

    private var images: [AttachmentInfo] {
        gallery.items.filter { $0.kind == "image" || $0.kind == "thumb" }
    }

    private var imageGroups: [(month: String, items: [AttachmentInfo])] {
        var order: [String] = []
        var buckets: [String: [AttachmentInfo]] = [:]
        for item in images {
            let key = (item.month?.isEmpty == false) ? item.month! : "未知月份"
            if buckets[key] == nil {
                order.append(key)
                buckets[key] = []
            }
            buckets[key]?.append(item)
        }
        return order.map { ($0, buckets[$0] ?? []) }
    }

    private var others: [AttachmentInfo] {
        gallery.items.filter { $0.kind != "image" && $0.kind != "thumb" }
    }

    @ViewBuilder
    private var imageSections: some View {
        ForEach(Array(imageGroups.enumerated()), id: \.offset) { _, group in
            VStack(alignment: .leading, spacing: 9) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(group.month)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(Palette.ink)
                    Text("按文件时间所在月份归组")
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                }
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 150, maximum: 210), spacing: 12, alignment: .top)], spacing: 12) {
                    ForEach(group.items) { att in
                        GalleryImageCard(att: att, api: app.api) {
                            app.attachments.open(att, imageSiblings: gallery.imageItems)
                        }
                    }
                }
            }
        }
    }

    @ViewBuilder
    private var otherSection: some View {
        if !others.isEmpty {
            VStack(alignment: .leading, spacing: 9) {
                if !images.isEmpty {
                    Text("文件 · 视频 · 语音")
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(Palette.ink)
                }
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 280), spacing: 12, alignment: .top)], spacing: 10) {
                    ForEach(others) { att in
                        GalleryOtherCard(att: att, api: app.api) {
                            app.attachments.open(att)
                        }
                    }
                }
            }
        }
    }

    private var loadMoreBar: some View {
        VStack(spacing: 8) {
            if gallery.items.count < gallery.total {
                Text("已显示 \(Fmt.number(gallery.items.count)) / \(Fmt.number(gallery.total)) 个附件")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3)
                Button(gallery.loadingMore ? "正在加载…" : "加载更多") { gallery.loadMore() }
                    .buttonStyle(GhostButtonStyle(size: .regular))
                    .disabled(gallery.loadingMore)
            } else {
                Text("已显示全部 \(Fmt.number(gallery.items.count)) 个附件")
                    .font(TypeScale.xs).foregroundStyle(Palette.ink3)
            }
            if let err = gallery.error, !gallery.items.isEmpty {
                Text("加载更多没成功：\(err.title)").font(TypeScale.xs).foregroundStyle(Palette.danger)
                Button("重试") { gallery.retry() }.buttonStyle(GhostButtonStyle(size: .small))
            }
            if gallery.loadedOnce && !gallery.loading {
                DisclosureGroup {
                    Text("加载耗时 \(gallery.tookMs) 毫秒 · 已显示 \(gallery.items.count) / \(gallery.total) 个附件")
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
                .padding(.top, 4)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.top, 8)
    }
}

// MARK: - Gallery cards

struct GalleryImageCard: View {
    let att: AttachmentInfo
    let api: APIClient
    let action: () -> Void

    private var metaText: String {
        var bits: [String] = []
        if let t = att.timeValue { bits.append(Fmt.day(t)) }
        if let size = att.size, size > 0 { bits.append(Fmt.size(size)) }
        if att.isLocked { bits.append("未解锁") }
        else if att.decryptState == "v2_locked" && att.decoded == true { bits.append("已解锁") }
        if att.mapping == "approx" { bits.append("可能属于这个会话") }
        else if att.mapping == "unknown" { bits.append("不确定属于哪条消息") }
        return bits.joined(separator: " · ")
    }

    var body: some View {
        FocusableCardButton(action: action,
                            accessibilityLabel: (att.isLocked ? "未解锁的图片" : "图片") + "，\(metaText)",
                            accessibilityHint: "打开图片预览") { hovering, focused in
            VStack(alignment: .leading, spacing: 6) {
                ZStack {
                    RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                        .fill(Palette.surface2)
                    if att.isLocked {
                        VStack(spacing: 6) {
                            Image(systemName: "lock.fill")
                                .font(.system(size: 22))
                                .foregroundStyle(Palette.warning)
                            Text("未解锁").font(TypeScale.xs).foregroundStyle(Palette.ink3)
                        }
                    } else {
                        RemoteImageView(api: api, attachment: att, useThumb: att.thumbReady == true)
                    }
                }
                .frame(maxWidth: .infinity)
                .frame(height: 146)
                .clipShape(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                        .stroke(hovering ? Palette.accentLine : Palette.border, lineWidth: 1)
                )
                Text(att.isLocked ? "这张图片暂时看不了" : "图片")
                    .font(TypeScale.smallMedium)
                    .foregroundStyle(Palette.ink)
                    .lineLimit(1)
                Text(metaText)
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }
            .padding(7)
            .background(
                RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous)
                    .fill(hovering ? Palette.surface2 : Palette.surface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous)
                    .stroke(focused ? Palette.accent : Palette.border, lineWidth: focused ? 2.2 : 1)
            )
            .shadow(color: Palette.shadowSm, radius: hovering ? 7 : 2, x: 0, y: hovering ? 3 : 1)
        }
    }
}

struct GalleryOtherCard: View {
    let att: AttachmentInfo
    let api: APIClient
    let action: () -> Void

    private var metaText: String {
        var bits: [String] = []
        if let t = att.timeValue { bits.append(Fmt.day(t)) }
        if let size = att.size, size > 0 { bits.append(Fmt.size(size)) }
        if att.isLocked { bits.append("未解锁") }
        if att.mapping == "approx" { bits.append("可能属于这个会话") }
        else if att.mapping == "unknown" { bits.append("不确定属于哪条消息") }
        return bits.joined(separator: " · ")
    }

    private var title: String {
        switch att.kind {
        case "video": return "视频"
        case "voice": return "语音"
        case "emoji": return "表情"
        default: return att.fileName?.isEmpty == false ? att.fileName! : "附件"
        }
    }

    private var iconName: String {
        switch att.kind {
        case "video": return att.thumbReady == true && !att.isLocked ? "video" : "video.fill"
        case "voice": return "waveform"
        case "emoji": return "face.smiling"
        default: return "doc.fill"
        }
    }

    var body: some View {
        FocusableCardButton(action: action,
                            accessibilityLabel: "\(att.kindLabel)，\(title)，\(metaText)",
                            accessibilityHint: "打开附件预览") { hovering, focused in
            HStack(spacing: 11) {
                ZStack {
                    RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous)
                        .fill(Palette.surface2)
                    if att.isLocked {
                        Image(systemName: "lock.fill").font(.system(size: 18)).foregroundStyle(Palette.warning)
                    } else if att.isLocked == false, att.kind == "video" || att.kind == "image" || att.kind == "thumb",
                              att.thumbReady == true {
                        RemoteImageView(api: api, attachment: att, useThumb: true)
                            .frame(width: 62, height: 62)
                            .clipShape(RoundedRectangle(cornerRadius: Metrics.radiusMd, style: .continuous))
                    } else {
                        VStack(spacing: 3) {
                            Image(systemName: iconName)
                                .font(.system(size: 20))
                                .foregroundStyle(Palette.accentInk)
                            if att.kind == "file", let ext = att.ext, !ext.isEmpty {
                                Text(ext.uppercased().prefix(5))
                                    .font(.system(size: 9, weight: .bold, design: .monospaced))
                                    .foregroundStyle(Palette.ink3)
                            }
                        }
                    }
                    if att.kind == "video" && !att.isLocked && att.thumbReady == true {
                        Image(systemName: "play.fill")
                            .font(.system(size: 14))
                            .foregroundStyle(.white)
                            .padding(8)
                            .background(Circle().fill(Color.black.opacity(0.5)))
                    }
                }
                .frame(width: 62, height: 62)

                VStack(alignment: .leading, spacing: 3) {
                    Text(title)
                        .font(TypeScale.smallMedium)
                        .foregroundStyle(Palette.ink)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    Text(metaText.isEmpty ? att.kindLabel : metaText)
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                        .lineLimit(1)
                    if att.textAvailable == true, let chars = att.textChars, chars > 0 {
                        Text("正文 \(Fmt.number(chars)) 字")
                            .font(TypeScale.xs)
                            .foregroundStyle(Palette.accentInk)
                    }
                }
                Spacer(minLength: 4)
                Image(systemName: "chevron.right")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(Palette.ink3)
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous)
                    .fill(hovering ? Palette.surface2 : Palette.surface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: Metrics.radiusLg, style: .continuous)
                    .stroke(focused ? Palette.accent : Palette.border, lineWidth: focused ? 2.2 : 1)
            )
            .shadow(color: Palette.shadowSm, radius: hovering ? 7 : 2, x: 0, y: hovering ? 3 : 1)
        }
    }
}
