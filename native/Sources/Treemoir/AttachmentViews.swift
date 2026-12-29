import AVKit
import AppKit
import PDFKit
import Quartz
import SwiftUI

// MARK: - Native preview bridges

struct QuickLookPreviewView: NSViewRepresentable {
    let url: URL

    func makeNSView(context: Context) -> QLPreviewView {
        let view = QLPreviewView(frame: NSRect(x: 0, y: 0, width: 640, height: 480), style: .normal)!
        view.autostarts = true
        view.shouldCloseWithWindow = false
        view.previewItem = url as NSURL
        return view
    }

    func updateNSView(_ nsView: QLPreviewView, context: Context) {
        let current = nsView.previewItem as? URL
        if current != url {
            nsView.previewItem = url as NSURL
            nsView.refreshPreviewItem()
        }
    }
}

struct PDFKitView: NSViewRepresentable {
    let url: URL

    func makeNSView(context: Context) -> PDFView {
        let view = PDFView()
        view.autoScales = true
        view.displayMode = .singlePageContinuous
        view.displayDirection = .vertical
        view.document = PDFDocument(url: url)
        return view
    }

    func updateNSView(_ nsView: PDFView, context: Context) {
        if nsView.document?.documentURL != url {
            nsView.document = PDFDocument(url: url)
        }
    }
}

struct VideoFileView: View {
    let url: URL
    @State private var player: AVPlayer?

    var body: some View {
        Group {
            if let player {
                VideoPlayer(player: player)
            } else {
                ProgressView().controlSize(.small)
            }
        }
        .onAppear {
            if player == nil { player = AVPlayer(url: url) }
        }
        .onDisappear {
            player?.pause()
            player = nil
        }
    }
}

struct AudioFileView: View {
    let url: URL
    @State private var player: AVPlayer?
    @State private var isPlaying = false

    var body: some View {
        VStack(spacing: 14) {
            ZStack {
                Circle().fill(Palette.accentSoft).frame(width: 74, height: 74)
                Image(systemName: "waveform")
                    .font(.system(size: 30, weight: .medium))
                    .foregroundStyle(Palette.accentInk)
            }
            Text(url.lastPathComponent)
                .font(TypeScale.small)
                .foregroundStyle(Palette.ink2)
                .lineLimit(1)
                .truncationMode(.middle)
            Button(isPlaying ? "暂停播放" : "播放语音") {
                toggle()
            }
            .buttonStyle(PrimaryButtonStyle(size: .regular))
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .onAppear {
            if player == nil { player = AVPlayer(url: url) }
        }
        .onDisappear {
            player?.pause()
            player = nil
            isPlaying = false
        }
    }

    private func toggle() {
        guard let player else { return }
        if isPlaying {
            player.pause()
            isPlaying = false
        } else {
            player.play()
            isPlaying = true
        }
    }
}

// MARK: - Full attachment preview / lightbox overlay

struct AttachmentPreviewOverlay: View {
    @EnvironmentObject private var app: AppState
    @ObservedObject var model: AttachmentPreviewModel

    var body: some View {
        ZStack {
            Palette.overlay
                .ignoresSafeArea()
                .onTapGesture { model.close() }
            if model.isOpen {
                VStack(spacing: 0) {
                    header
                    Divider().overlay(Palette.border)
                    if let att = model.item {
                        metaBar(att)
                        if !noteText(att).isEmpty {
                            Text(noteText(att))
                                .font(TypeScale.xs)
                                .foregroundStyle(Palette.warning)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(.horizontal, 20)
                                .padding(.bottom, 6)
                        }
                    }
                    Divider().overlay(Palette.border)
                    bodyArea
                    Divider().overlay(Palette.border)
                    footer
                }
                .frame(maxWidth: 980, maxHeight: 760)
                .background(
                    RoundedRectangle(cornerRadius: Metrics.radiusXl, style: .continuous)
                        .fill(Palette.surface)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: Metrics.radiusXl, style: .continuous)
                        .stroke(Palette.borderStrong, lineWidth: 1)
                )
                .shadow(color: Palette.shadowLg, radius: 34, x: 0, y: 16)
                .padding(30)
                .transition(.scale(scale: 0.97).combined(with: .opacity))
            }
        }
        .zIndex(40)
    }

    private var titleText: String {
        guard let att = model.item else {
            return model.loadingMeta ? "附件预览" : "附件预览"
        }
        switch att.kind {
        case "image", "thumb":
            return model.imageSiblings.count > 1 ? "图片（\(model.imageIndex + 1) / \(model.imageSiblings.count)）" : "图片"
        case "video": return "视频"
        case "voice": return "语音"
        case "emoji": return "表情"
        default: return att.fileName?.isEmpty == false ? att.fileName! : "附件预览"
        }
    }

    private var header: some View {
        HStack(spacing: 10) {
            Image(systemName: headerIcon)
                .font(.system(size: 14, weight: .medium))
                .foregroundStyle(Palette.accentInk)
            Text(titleText)
                .font(TypeScale.section)
                .foregroundStyle(Palette.ink)
                .lineLimit(1)
                .truncationMode(.middle)
            if let item = model.item, item.kind == "file", let name = item.fileName, titleText != name {
                Text(name).font(TypeScale.xs).foregroundStyle(Palette.ink3).lineLimit(1)
            }
            Spacer(minLength: 8)
            if let msg = model.actionMessage {
                Text(msg).font(TypeScale.xs).foregroundStyle(Palette.accentInk)
            }
            Button {
                model.close()
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 12, weight: .semibold))
            }
            .buttonStyle(IconButtonStyle(size: 30))
            .help("关闭（Esc）")
            .accessibilityLabel("关闭附件预览")
        }
        .padding(.horizontal, 18)
        .frame(height: 52)
    }

    private var headerIcon: String {
        switch model.item?.kind {
        case "image", "thumb": return "photo"
        case "video": return "video"
        case "voice": return "waveform"
        case "emoji": return "face.smiling"
        default: return "doc.richtext"
        }
    }

    private var metaBits: [(String, String, Bool)] {
        guard let att = model.item else { return [] }
        var bits: [(String, String, Bool)] = []
        bits.append(("类型", att.kindLabel, false))
        if let name = att.fileName, !name.isEmpty, name != titleText {
            bits.append(("文件", name, false))
        }
        if let ext = att.ext, !ext.isEmpty {
            bits.append(("格式", ext.uppercased(), false))
        }
        if let size = att.size, size > 0 {
            bits.append(("大小", Fmt.size(size), false))
        }
        if let t = att.timeValue {
            bits.append(("文件时间", Fmt.time(t), false))
        }
        if !att.mappingText.isEmpty {
            bits.append(("来源", att.mappingText, att.mapping == "approx" || att.mapping == "unknown"))
        }
        if let label = att.decryptLabel, !label.isEmpty, att.decryptState != "n/a" {
            bits.append(("状态", label, att.isLocked || att.isTruncated))
        }
        if att.textAvailable == true, let chars = att.textChars, chars > 0 {
            bits.append(("正文", "已读取 \(Fmt.number(chars)) 字", false))
        }
        if att.dupOf != nil {
            bits.append(("去重", "与另一个附件内容相同", false))
        }
        return bits
    }

    private func metaBar(_ att: AttachmentInfo) -> some View {
        FlowLayout(spacing: 6) {
            ForEach(Array(metaBits.enumerated()), id: \.offset) { _, bit in
                HStack(spacing: 4) {
                    Text(bit.0 + "：").foregroundStyle(Palette.ink3)
                    Text(bit.1).foregroundStyle(bit.2 ? Palette.warning : Palette.ink2)
                }
                .font(TypeScale.xs)
                .padding(.horizontal, 8)
                .frame(height: 24)
                .background(Capsule().fill(Palette.surface2))
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 9)
    }

    private func noteText(_ att: AttachmentInfo) -> String {
        switch att.mapping {
        case "approx": return "可能属于这个会话，但不一定对应这条消息。"
        case "dir": return "这份文件是会话里的附件，没有对应的某一条消息。"
        default: return ""
        }
    }

    @ViewBuilder
    private var bodyArea: some View {
        if model.loadingMeta {
            loadingView("正在打开附件…")
        } else if let err = model.metaError {
            metaErrorView(err)
        } else if let att = model.item {
            ZStack {
                if model.quickLookVisible {
                    quickLookArea(att)
                } else if att.isLocked {
                    lockedView(att)
                } else if att.isTruncated {
                    truncatedView
                } else if att.kind == "image" || att.kind == "thumb" {
                    imageArea(att)
                } else if att.kind == "video" {
                    videoArea(att)
                } else if att.kind == "voice" {
                    voiceArea(att)
                } else if model.text != nil {
                    docView
                } else if model.textLoading && att.textAvailable == true {
                    loadingView("正在读取正文…")
                } else if let url = model.tempFileURL, att.ext?.lowercased() == "pdf" {
                    PDFKitView(url: url)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    filePlaceholder(att)
                }
                if att.kind == "image" || att.kind == "thumb" {
                    if !att.isLocked && model.quickLookVisible == false && model.imageSiblings.count > 1 {
                        HStack {
                            navButton(systemName: "chevron.left", enabled: model.hasPrevImage, label: "上一张") { model.prevImage() }
                            Spacer()
                            navButton(systemName: "chevron.right", enabled: model.hasNextImage, label: "下一张") { model.nextImage() }
                        }
                        .padding(.horizontal, 14)
                    }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .onAppear {
                if att.kind == "voice" || att.kind == "video" {
                    model.ensureTempFile()
                }
                if att.kind == "file", att.ext?.lowercased() == "pdf", att.textAvailable != true {
                    model.ensureTempFile()
                }
            }
        } else {
            loadingView("正在打开附件…")
        }
    }

    private func navButton(systemName: String, enabled: Bool, label: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: systemName)
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(Palette.ink)
                .frame(width: 34, height: 34)
                .background(Circle().fill(Palette.surface.opacity(0.92)))
                .overlay(Circle().stroke(Palette.borderStrong, lineWidth: 1))
                .shadow(color: Palette.shadowMd, radius: 6, x: 0, y: 2)
        }
        .buttonStyle(.plain)
        .disabled(!enabled)
        .opacity(enabled ? 1 : 0.3)
        .accessibilityLabel(label)
    }

    private func loadingView(_ text: String) -> some View {
        VStack(spacing: 10) {
            ProgressView().controlSize(.small)
            Text(text).font(TypeScale.small).foregroundStyle(Palette.ink3)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func metaErrorView(_ message: String) -> some View {
        VStack(spacing: 12) {
            Image(systemName: "folder.badge.questionmark")
                .font(.system(size: 34))
                .foregroundStyle(Palette.ink3)
            Text("附件暂时打不开").font(TypeScale.section).foregroundStyle(Palette.ink)
            Text("文件可能还在整理，或者本机服务正忙。稍后再试一次。")
                .font(TypeScale.small).foregroundStyle(Palette.ink2)
            if let id = model.itemId {
                Button("重试") { model.open(id: id) }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
            }
            Text(message).font(TypeScale.xs).foregroundStyle(Palette.ink3).lineLimit(2)
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func lockedView(_ att: AttachmentInfo) -> some View {
        VStack(spacing: 12) {
            Image(systemName: "lock.fill")
                .font(.system(size: 38))
                .foregroundStyle(Palette.warning)
                .frame(width: 86, height: 86)
                .background(Circle().fill(Palette.warningSoft))
            Text(att.kind == "image" || att.kind == "thumb" ? "这张图片暂时看不了" : "这个附件暂时看不了")
                .font(TypeScale.section)
                .foregroundStyle(Palette.ink)
            Text("微信把它加密保存了，这台电脑还没拿到解锁它的钥匙。后台会继续尝试，也可以下载原文件用微信打开。")
                .font(TypeScale.small)
                .foregroundStyle(Palette.ink2)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 420)
            Button("下载原文件") { model.downloadWithSavePanel() }
                .buttonStyle(GhostButtonStyle(size: .small))
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var truncatedView: some View {
        VStack(spacing: 12) {
            Image(systemName: "scissors")
                .font(.system(size: 36))
                .foregroundStyle(Palette.ink3)
                .frame(width: 86, height: 86)
                .background(Circle().fill(Palette.surface2))
            Text("这个文件不完整").font(TypeScale.section).foregroundStyle(Palette.ink)
            Text("保存的时候只留下了一部分，暂时打不开。")
                .font(TypeScale.small).foregroundStyle(Palette.ink2)
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    @ViewBuilder
    private func imageArea(_ att: AttachmentInfo) -> some View {
        if model.imageLoading && model.image == nil {
            loadingView("正在加载图片…")
        } else if let err = model.imageError, model.image == nil {
            VStack(spacing: 12) {
                Image(systemName: "photo.badge.exclamationmark")
                    .font(.system(size: 34))
                    .foregroundStyle(Palette.ink3)
                Text("图片没加载出来").font(TypeScale.section).foregroundStyle(Palette.ink)
                Text("文件可能还在整理，或者本机服务正忙。")
                    .font(TypeScale.small).foregroundStyle(Palette.ink2)
                Button("重试") {
                    if let item = model.item { model.open(item, imageSiblings: model.imageSiblings) }
                }
                .buttonStyle(PrimaryButtonStyle(size: .small))
                Text(err).font(TypeScale.xs).foregroundStyle(Palette.ink3).lineLimit(2)
            }
            .padding(24)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if let image = model.image {
            Image(nsImage: image)
                .resizable()
                .interpolation(.high)
                .aspectRatio(contentMode: .fit)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .padding(16)
                .background(Palette.bgElevated.opacity(0.4))
                .accessibilityLabel((att.displayName) + " 大图预览")
        } else {
            loadingView("正在加载图片…")
        }
    }

    @ViewBuilder
    private func videoArea(_ att: AttachmentInfo) -> some View {
        if let url = model.tempFileURL {
            VStack(spacing: 8) {
                VideoFileView(url: url)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                Text("这个视频可能没有声音。用系统播放器打开就能听到。")
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
                    .padding(.bottom, 8)
            }
        } else if let err = model.fileError {
            fileLoadError(err)
        } else {
            loadingView("正在准备视频…")
        }
    }

    @ViewBuilder
    private func voiceArea(_ att: AttachmentInfo) -> some View {
        if let url = model.tempFileURL {
            AudioFileView(url: url)
        } else if let err = model.fileError {
            fileLoadError(err)
        } else {
            loadingView("正在准备语音…")
        }
    }

    @ViewBuilder
    private func quickLookArea(_ att: AttachmentInfo) -> some View {
        if let url = model.tempFileURL {
            QuickLookPreviewView(url: url)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if let err = model.fileError {
            fileLoadError(err)
        } else {
            loadingView("正在准备 Quick Look…")
        }
    }

    private func fileLoadError(_ message: String) -> some View {
        VStack(spacing: 12) {
            Image(systemName: "exclamationmark.triangle")
                .font(.system(size: 32))
                .foregroundStyle(Palette.warning)
            Text("这个文件暂时打不开").font(TypeScale.section).foregroundStyle(Palette.ink)
            Text(message).font(TypeScale.xs).foregroundStyle(Palette.ink3).lineLimit(3).multilineTextAlignment(.center)
            Button("重试") { model.ensureTempFile() }
                .buttonStyle(PrimaryButtonStyle(size: .small))
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var docView: some View {
        ScrollView {
            MarkdownDocumentView(text: model.text ?? "")
                .padding(.horizontal, 26)
                .padding(.vertical, 20)
                .frame(maxWidth: 860, alignment: .leading)
                .frame(maxWidth: .infinity)
        }
        .background(Palette.surface.opacity(0.55))
        .accessibilityLabel("附件正文")
    }

    private func filePlaceholder(_ att: AttachmentInfo) -> some View {
        let ext = (att.ext ?? "").lowercased()
        let tip: String = {
            if ["docx", "doc", "xlsx", "xls", "pptx", "ppt"].contains(ext) {
                return "这种文件暂时不能在应用里直接预览，可以下载后用其他应用打开，或点 Quick Look。"
            }
            if model.textError != nil {
                return "这份文件的正文暂时读不出来，可以下载后用其他应用打开，或点 Quick Look。"
            }
            return "这种格式暂时不能在应用里预览，可以下载原文件或用 Quick Look 打开。"
        }()
        return VStack(spacing: 12) {
            ZStack {
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(Palette.surface2)
                    .frame(width: 92, height: 108)
                VStack(spacing: 4) {
                    Image(systemName: "doc.fill")
                        .font(.system(size: 30))
                        .foregroundStyle(Palette.accentInk)
                    Text(String((ext.isEmpty ? "FILE" : ext.uppercased()).prefix(5)))
                        .font(.system(size: 10.5, weight: .bold, design: .monospaced))
                        .foregroundStyle(Palette.ink3)
                }
            }
            Text(att.fileName ?? "附件").font(TypeScale.bodySemibold).foregroundStyle(Palette.ink).lineLimit(2)
            Text(tip)
                .font(TypeScale.small)
                .foregroundStyle(Palette.ink2)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 400)
            if model.fileError != nil {
                Text(model.fileError ?? "").font(TypeScale.xs).foregroundStyle(Palette.danger).lineLimit(2)
            }
            HStack(spacing: 8) {
                Button("Quick Look（空格）") { model.toggleQuickLook() }
                    .buttonStyle(GhostButtonStyle(size: .small))
                Button("在新窗口打开") { model.openExternally() }
                    .buttonStyle(GhostButtonStyle(size: .small))
            }
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var footer: some View {
        HStack(spacing: 8) {
            if let att = model.item {
                let unlocked = !att.isLocked && !att.isTruncated
                if unlocked {
                    Button(model.quickLookVisible ? "返回预览" : "Quick Look（空格）") { model.toggleQuickLook() }
                        .buttonStyle(GhostButtonStyle(size: .small))
                }
                if att.kind == "image" || att.kind == "thumb" {
                    if model.image != nil, unlocked {
                        Button("复制图片") {
                            model.copyImage()
                            if let msg = model.actionMessage { app.toast(msg, style: .ok) }
                        }
                        .buttonStyle(GhostButtonStyle(size: .small))
                    }
                }
                if let _ = model.text, unlocked {
                    Button("复制正文") {
                        model.copyText()
                        if let msg = model.actionMessage { app.toast(msg, style: .ok) }
                    }
                    .buttonStyle(GhostButtonStyle(size: .small))
                }
                if unlocked {
                    Button("在新窗口打开") { model.openExternally() }
                        .buttonStyle(GhostButtonStyle(size: .small))
                }
                Button("下载") { model.downloadWithSavePanel() }
                    .buttonStyle(PrimaryButtonStyle(size: .small))
            }
            Spacer(minLength: 8)
            if model.item != nil {
                Text("Esc 关闭 · 空格 Quick Look")
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
            }
        }
        .padding(.horizontal, 18)
        .frame(height: 52)
    }
}
