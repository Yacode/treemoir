import AppKit
import Foundation
import SwiftUI

// MARK: - Authenticated image loading (thumbnails / previews)

@MainActor
final class RemoteImageLoader: ObservableObject {
    @Published var image: NSImage?
    @Published var loading = false
    @Published var failed = false
    private var loadedKey: String?

    func load(api: APIClient, id: Int, useThumb: Bool, cacheKey: String) async {
        if loadedKey == cacheKey, image != nil { return }
        if let cached = ImageCache.shared.object(forKey: cacheKey as NSString) {
            image = cached
            loadedKey = cacheKey
            failed = false
            return
        }
        loading = true
        failed = false
        do {
            var data: Data
            if useThumb {
                do {
                    data = try await api.attachmentData(id: id, asMode: "thumb")
                } catch {
                    data = try await api.attachmentData(id: id, asMode: "inline")
                }
            } else {
                data = try await api.attachmentData(id: id, asMode: "inline")
            }
            guard let img = NSImage(data: data), img.isValid else {
                throw APIError.decoding("图片解码失败")
            }
            ImageCache.shared.setObject(img, forKey: cacheKey as NSString)
            image = img
            loadedKey = cacheKey
        } catch is CancellationError {
            loading = false
            return
        } catch {
            failed = true
        }
        loading = false
    }
}

final class ImageCache {
    static let shared = NSCache<NSString, NSImage>()
    private init() { ImageCache.shared.countLimit = 180 }
}

struct RemoteImageView: View {
    let api: APIClient
    let attachment: AttachmentInfo
    var useThumb: Bool = true
    var contentMode: ContentMode = .fill
    @StateObject private var loader = RemoteImageLoader()

    private var cacheKey: String {
        "\(attachment.attachmentId ?? 0)-\(useThumb ? "thumb" : "full")"
    }

    var body: some View {
        GeometryReader { geo in
            ZStack {
                if let image = loader.image {
                    Image(nsImage: image)
                        .resizable()
                        .interpolation(.high)
                        .aspectRatio(contentMode: .fill)
                        .frame(width: geo.size.width, height: geo.size.height)
                        .clipped()
                } else if loader.failed {
                    VStack(spacing: 5) {
                        Image(systemName: "photo.badge.exclamationmark")
                            .font(.system(size: 20))
                        Text("无法显示").font(TypeScale.xs)
                    }
                    .foregroundStyle(Palette.ink3)
                    .frame(width: geo.size.width, height: geo.size.height)
                } else {
                    Palette.surface2
                        .frame(width: geo.size.width, height: geo.size.height)
                        .overlay(SkeletonBlock(height: 12, width: 44))
                }
            }
        }
        .clipped()
        .task(id: cacheKey) {
            guard let id = attachment.attachmentId else { return }
            await loader.load(api: api, id: id, useThumb: useThumb, cacheKey: cacheKey)
        }
    }
}

// MARK: - Gallery model

@MainActor
final class GalleryModel: ObservableObject {
    let api: APIClient
    let limit = 60

    @Published var chatId: String?
    @Published var chatName: String?
    @Published var kind = "all"
    @Published var month: String?
    @Published var items: [AttachmentInfo] = []
    @Published var total = 0
    @Published var page = 1
    @Published var pages = 1
    @Published var tookMs = 0
    @Published var counts: AttachmentsCounts?
    @Published var months: [AttachmentMonth] = []
    @Published var loading = false
    @Published var loadingMore = false
    @Published var error: APIError?
    @Published var loadedOnce = false

    private var generation = 0

    init(api: APIClient) { self.api = api }

    var title: String {
        if let name = chatName, !name.isEmpty { return "\(name)的附件" }
        return "全部会话的附件"
    }

    var imageItems: [AttachmentInfo] {
        items.filter { ($0.kind == "image" || $0.kind == "thumb") && !$0.isLocked }
    }

    func open(chatId: String?, chatName: String?) {
        let scopeChanged = self.chatId != chatId
        self.chatId = chatId
        self.chatName = chatName
        if scopeChanged {
            kind = "all"
            month = nil
        }
        load()
    }

    func selectKind(_ newKind: String) {
        guard kind != newKind else { return }
        kind = newKind
        load()
    }

    func selectMonth(_ newMonth: String?) {
        guard month != newMonth else { return }
        month = newMonth
        load()
    }

    func retry() { load() }

    func load() {
        generation += 1
        let gen = generation
        loading = true
        loadingMore = false
        error = nil
        items = []
        total = 0
        page = 1
        pages = 1
        tookMs = 0
        Task { [weak self] in
            guard let self else { return }
            do {
                let res = try await self.api.attachments(chat: self.chatId, kind: self.kind, month: self.month,
                                                         page: 1, limit: self.limit, stats: true)
                guard gen == self.generation else { return }
                self.items = res.items ?? []
                self.total = res.total ?? self.items.count
                self.page = res.page ?? 1
                self.pages = res.pages ?? 1
                self.tookMs = res.tookMs ?? 0
                self.counts = res.counts
                self.months = res.months ?? []
                self.loading = false
                self.loadedOnce = true
            } catch is CancellationError {
                return
            } catch {
                guard gen == self.generation else { return }
                self.loading = false
                self.loadedOnce = true
                self.error = (error as? APIError) ?? APIError.network(error.localizedDescription)
            }
        }
    }

    func loadMore() {
        guard !loading, !loadingMore, items.count < total, page < pages else { return }
        let next = page + 1
        let gen = generation
        loadingMore = true
        Task { [weak self] in
            guard let self else { return }
            do {
                let res = try await self.api.attachments(chat: self.chatId, kind: self.kind, month: self.month,
                                                         page: next, limit: self.limit, stats: false)
                guard gen == self.generation else { return }
                let seen = Set(self.items.map { $0.id })
                let fresh = (res.items ?? []).filter { !seen.contains($0.id) }
                self.items.append(contentsOf: fresh)
                self.page = res.page ?? next
                self.pages = res.pages ?? self.pages
                self.total = res.total ?? self.total
                self.tookMs = res.tookMs ?? self.tookMs
                self.loadingMore = false
            } catch is CancellationError {
                self.loadingMore = false
            } catch {
                guard gen == self.generation else { return }
                self.loadingMore = false
                self.error = (error as? APIError) ?? APIError.network(error.localizedDescription)
            }
        }
    }
}

// MARK: - Attachment preview / lightbox model

@MainActor
final class AttachmentPreviewModel: ObservableObject {
    let api: APIClient

    @Published var itemId: Int?
    @Published var item: AttachmentInfo?
    @Published var imageSiblings: [AttachmentInfo] = []
    @Published var imageIndex = 0

    @Published var loadingMeta = false
    @Published var metaError: String?

    @Published var image: NSImage?
    @Published var imageLoading = false
    @Published var imageError: String?

    @Published var text: String?
    @Published var textLoading = false
    @Published var textError: String?

    @Published var tempFileURL: URL?
    @Published var fileLoading = false
    @Published var fileError: String?

    @Published var quickLookVisible = false
    @Published var actionMessage: String?

    private var generation = 0

    init(api: APIClient) { self.api = api }

    var isOpen: Bool { itemId != nil }

    var hasPrevImage: Bool { imageSiblings.count > 1 && imageIndex > 0 }
    var hasNextImage: Bool { imageSiblings.count > 1 && imageIndex < imageSiblings.count - 1 }

    func open(_ att: AttachmentInfo, imageSiblings: [AttachmentInfo] = []) {
        var list = imageSiblings.filter {
            $0.attachmentId != nil && ($0.kind == "image" || $0.kind == "thumb") && !$0.isLocked
        }
        if (att.kind == "image" || att.kind == "thumb") && !att.isLocked {
            if !list.contains(where: { $0.attachmentId == att.attachmentId }) {
                list.insert(att, at: 0)
            }
        } else {
            list = []
        }
        self.imageSiblings = list
        self.imageIndex = max(0, list.firstIndex(where: { $0.attachmentId == att.attachmentId }) ?? 0)
        self.itemId = att.attachmentId
        if att.attachmentId != nil {
            begin(with: att)
        } else {
            metaError = "附件缺少 attachment_id，无法打开"
        }
    }

    func open(id: Int) {
        resetState()
        itemId = id
        loadingMeta = true
        let gen = generation
        Task { [weak self] in
            guard let self else { return }
            do {
                let meta = try await self.api.attachmentMeta(id: id)
                guard gen == self.generation else { return }
                self.loadingMeta = false
                self.begin(with: meta)
            } catch {
                guard gen == self.generation else { return }
                self.loadingMeta = false
                let apiError = (error as? APIError) ?? APIError.network(error.localizedDescription)
                self.metaError = apiError.detail
            }
        }
    }

    func close() {
        generation += 1
        itemId = nil
        item = nil
        imageSiblings = []
        imageIndex = 0
        resetState()
    }

    private func resetState() {
        generation += 1
        loadingMeta = false
        metaError = nil
        image = nil
        imageLoading = false
        imageError = nil
        text = nil
        textLoading = false
        textError = nil
        tempFileURL = nil
        fileLoading = false
        fileError = nil
        quickLookVisible = false
        actionMessage = nil
    }

    private func begin(with att: AttachmentInfo) {
        generation += 1
        let gen = generation
        item = att
        itemId = att.attachmentId
        loadingMeta = false
        metaError = nil
        image = nil
        imageLoading = false
        imageError = nil
        text = nil
        textLoading = false
        textError = nil
        tempFileURL = nil
        fileLoading = false
        fileError = nil
        quickLookVisible = false
        actionMessage = nil

        guard let id = att.attachmentId else { return }
        if att.isLocked || att.isTruncated { return }
        let kind = att.kind ?? "other"
        if kind == "image" || kind == "thumb" {
            loadImage(id: id, gen: gen)
        }
        if att.textAvailable == true && kind != "image" && kind != "thumb" && kind != "video" {
            loadText(id: id, gen: gen)
        }
        if kind == "video" || kind == "voice" || (kind == "file" && (att.ext?.lowercased() == "pdf") && att.textAvailable != true) {
            ensureTempFile()
        }
    }

    private func loadImage(id: Int, gen: Int) {
        if let cached = ImageCache.shared.object(forKey: "\(id)-full" as NSString) {
            image = cached
            return
        }
        imageLoading = true
        imageError = nil
        Task { [weak self] in
            guard let self else { return }
            do {
                let data = try await self.api.attachmentData(id: id, asMode: "inline")
                guard gen == self.generation else { return }
                guard let img = NSImage(data: data), img.isValid else {
                    throw APIError.decoding("图片解码失败")
                }
                ImageCache.shared.setObject(img, forKey: "\(id)-full" as NSString)
                self.image = img
                self.imageLoading = false
            } catch is CancellationError {
                return
            } catch {
                guard gen == self.generation else { return }
                self.imageLoading = false
                let apiError = (error as? APIError) ?? APIError.network(error.localizedDescription)
                self.imageError = apiError.detail
            }
        }
    }

    func loadText(id: Int, gen: Int) {
        textLoading = true
        textError = nil
        Task { [weak self] in
            guard let self else { return }
            do {
                let value = try await self.api.attachmentText(id: id)
                guard gen == self.generation else { return }
                self.text = value
                self.textLoading = false
            } catch is CancellationError {
                return
            } catch {
                guard gen == self.generation else { return }
                self.textLoading = false
                self.textError = "这份文件的正文暂时读不出来"
            }
        }
    }

    private func previewTempFilename(_ att: AttachmentInfo) -> String {
        let raw = (att.fileName?.isEmpty == false) ? att.fileName! : "attachment-\(att.attachmentId ?? 0)"
        let ext = (att.ext ?? "").lowercased()
        let known: Set<String> = ["jpg", "jpeg", "png", "gif", "webp", "heic", "bmp", "mp4", "mov", "m4v",
                                  "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "md", "csv",
                                  "json", "mp3", "m4a", "wav", "amr", "aac", "rtf", "zip"]
        if known.contains(ext) { return raw }
        switch att.kind {
        case "image", "thumb":
            let mime = (att.mime ?? "").lowercased()
            if mime.contains("png") { return raw + ".png" }
            if mime.contains("webp") { return raw + ".webp" }
            if mime.contains("gif") { return raw + ".gif" }
            if mime.contains("heic") { return raw + ".heic" }
            return raw + ".jpg"
        case "video":
            return raw + ".mp4"
        case "voice":
            let mime = (att.mime ?? "").lowercased()
            if mime.contains("mpeg") || mime.contains("mp3") { return raw + ".mp3" }
            if mime.contains("wav") { return raw + ".wav" }
            return raw + ".m4a"
        default:
            return raw
        }
    }

    func ensureTempFile() {
        guard let att = item, let id = att.attachmentId else { return }
        if tempFileURL != nil { return }
        if fileLoading { return }
        fileLoading = true
        fileError = nil
        let gen = generation
        Task { [weak self] in
            guard let self else { return }
            do {
                let url = try await self.api.cacheAttachment(id: id, filename: self.previewTempFilename(att))
                guard gen == self.generation else { return }
                self.tempFileURL = url
                self.fileLoading = false
            } catch is CancellationError {
                return
            } catch {
                guard gen == self.generation else { return }
                self.fileLoading = false
                self.fileError = ((error as? APIError) ?? APIError.network(error.localizedDescription)).detail
            }
        }
    }

    func toggleQuickLook() {
        guard let att = item else { return }
        guard !att.isLocked, !att.isTruncated else { return }
        if quickLookVisible {
            quickLookVisible = false
            return
        }
        quickLookVisible = true
        ensureTempFile()
    }

    func toggleText() {
        guard let att = item, let id = att.attachmentId, text == nil, !textLoading else { return }
        loadText(id: id, gen: generation)
    }

    func prevImage() {
        guard hasPrevImage else { return }
        imageIndex -= 1
        switchToSibling()
    }

    func nextImage() {
        guard hasNextImage else { return }
        imageIndex += 1
        switchToSibling()
    }

    private func switchToSibling() {
        guard imageSiblings.indices.contains(imageIndex) else { return }
        let att = imageSiblings[imageIndex]
        itemId = att.attachmentId
        begin(with: att)
    }

    func copyText() {
        guard let text, !text.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        actionMessage = "已复制正文"
    }

    func copyImage() {
        guard let image else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.writeObjects([image])
        actionMessage = "已复制图片"
    }

    func openExternally() {
        guard let att = item, let id = att.attachmentId else { return }
        if let url = tempFileURL {
            NSWorkspace.shared.open(url)
            return
        }
        let gen = generation
        Task { [weak self] in
            guard let self else { return }
            do {
                let url = try await self.api.cacheAttachment(id: id, filename: self.previewTempFilename(att))
                guard gen == self.generation else { return }
                self.tempFileURL = url
                NSWorkspace.shared.open(url)
            } catch {
                guard gen == self.generation else { return }
                self.fileError = ((error as? APIError) ?? APIError.network(error.localizedDescription)).detail
            }
        }
    }

    func downloadWithSavePanel() {
        guard let att = item, let id = att.attachmentId else { return }
        let panel = NSSavePanel()
        panel.nameFieldStringValue = APIClient.sanitizeFilename(att.fileName ?? "attachment-\(id)")
        panel.canCreateDirectories = true
        panel.title = "下载附件"
        guard panel.runModal() == .OK, let dest = panel.url else { return }
        let gen = generation
        Task { [weak self] in
            guard let self else { return }
            do {
                try await self.api.saveAttachment(id: id, to: dest)
                guard gen == self.generation else { return }
                self.actionMessage = "已保存到 \(dest.lastPathComponent)"
            } catch {
                guard gen == self.generation else { return }
                let detail = ((error as? APIError) ?? APIError.network(error.localizedDescription)).detail
                self.actionMessage = "保存失败：\(detail.prefix(80))"
            }
        }
    }
}
