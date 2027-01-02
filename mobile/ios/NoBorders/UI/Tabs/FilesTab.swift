import AVKit
import PhotosUI
import QuickLook
import SwiftUI
import UIKit
import UniformTypeIdentifiers

struct PreviewFileItem: Identifiable {
    let id = UUID()
    let url: URL
}

struct VideoPlayerItem: Identifiable {
    let id = UUID()
    let playlist: [NBiOSMediaEntry]
    let startIndex: Int
}

struct ShareFileItem: Identifiable {
    let id = UUID()
    let url: URL
}

struct TextEditItem: Identifiable {
    let id = UUID()
    let path: String
    let name: String
    var text: String
}

struct RemoteEntryTarget: Identifiable {
    let id = UUID()
    let path: String
    let name: String
}

private struct PickedMediaFile: Transferable {
    let url: URL

    static var transferRepresentation: some TransferRepresentation {
        FileRepresentation(contentType: .data) { item in
            SentTransferredFile(item.url)
        } importing: { received in
            let ext = received.file.pathExtension
            let dest = FileManager.default.temporaryDirectory
                .appendingPathComponent("nb-pick-\(UUID().uuidString)\(ext.isEmpty ? "" : ".\(ext)")")
            try FileManager.default.copyItem(at: received.file, to: dest)
            return Self(url: dest)
        }
    }
}

struct FilesTab: View {
    @EnvironmentObject var manager: HybridConnectionManager
    @Binding var actionError: String?

    @State private var macPath = ""
    @State private var macEntries: [RemoteFileEntry] = []
    @State private var searchQuery = ""
    @State private var searchResults: [RemoteFileEntry] = []
    @State private var isSearching = false
    @State private var loadError: String? = nil

    @State private var previewItem: PreviewFileItem? = nil
    @State private var videoItem: VideoPlayerItem? = nil
    @State private var shareItem: ShareFileItem? = nil
    @State private var textEditItem: TextEditItem? = nil
    @State private var isBusy = false
    @State private var busyLabel = ""

    @State private var showingFileImporter = false
    @State private var showingPhotosPicker = false
    @State private var selectedPhotoItems: [PhotosPickerItem] = []

    @State private var showingMkdirAlert = false
    @State private var mkdirName = ""
    @State private var renameTarget: RemoteEntryTarget? = nil
    @State private var renameDraft = ""
    @State private var deleteTarget: RemoteEntryTarget? = nil

    private var displayedEntries: [RemoteFileEntry] {
        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        return q.isEmpty ? macEntries : searchResults
    }

    var body: some View {
        NavigationStack {
            Group {
                if !manager.isPaired || !manager.isConnected {
                    VStack(spacing: 14) {
                        Image(systemName: manager.isPaired ? "wifi.exclamationmark" : "qrcode.viewfinder")
                            .font(.system(size: 46))
                            .foregroundStyle(Color.nbBrown)
                        Text(manager.isPaired ? "Disconnected — reconnecting…" : (manager.statusText.hasPrefix("Disconnected") ? "Disconnected" : "Link a Device"))
                            .font(.headline)
                            .foregroundStyle(Color.nbInk)
                        Text(manager.isPaired ? "Waiting for \(manager.macName.isEmpty ? "device" : manager.macName)…" : "Open the Connect tab to scan your device QR code or enter the 6-digit PIN.")
                            .font(.subheadline)
                            .foregroundStyle(Color.nbMuted)
                            .multilineTextAlignment(.center)
                            .padding(.horizontal, 28)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(Color.nbIvory)
                } else {
                    List {
                        Section {
                            HStack(spacing: 8) {
                                LivePulseDot(
                                    color: manager.isConnected ? Color.nbGreen : Color.nbBrown,
                                    isPulsing: manager.isConnected,
                                    size: 8
                                )
                                Text(manager.isConnected ? "\(manager.macName) · \(manager.transportMode.uppercased())" : manager.statusText)
                                    .font(.caption.weight(.semibold))
                                    .foregroundStyle(Color.nbInk)
                                if manager.isReadOnly {
                                    ViewOnlyBadge()
                                }
                                Spacer()
                                if isBusy {
                                    ProgressView().controlSize(.small)
                                    Text(busyLabel).font(.caption2).foregroundStyle(Color.nbMuted)
                                }
                            }
                        }
                        .listRowBackground(Color.nbLinen)

                        if let err = loadError {
                            Section {
                                HStack(spacing: 10) {
                                    Image(systemName: "exclamationmark.triangle.fill")
                                        .foregroundStyle(Color.nbDanger)
                                    Text(err)
                                        .font(.caption)
                                        .foregroundStyle(Color.nbDanger)
                                    Spacer()
                                    Button("Retry") {
                                        Task { await reloadMac() }
                                    }
                                    .font(.caption.weight(.semibold))
                                    .foregroundStyle(Color.nbBrown)
                                }
                            }
                            .listRowBackground(Color.nbDangerBg)
                        }

                        if !macPath.isEmpty && searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                            Button {
                                macPath = (macPath as NSString).deletingLastPathComponent
                                Task { await reloadMac() }
                            } label: {
                                Label("Up One Level", systemImage: "arrow.uturn.backward")
                                    .foregroundStyle(Color.nbBrown)
                            }
                        }

                        if isSearching {
                            HStack {
                                Spacer()
                                ProgressView("Searching…")
                                Spacer()
                            }
                        } else {
                            ForEach(displayedEntries) { entry in
                                Button {
                                    if entry.isDir {
                                        searchQuery = ""
                                        macPath = entry.path
                                        Task { await reloadMac() }
                                    } else {
                                        Task { await openRemoteEntry(path: entry.path, name: entry.name, mime: entry.mime, editable: entry.editable) }
                                    }
                                } label: {
                                    HStack(spacing: 12) {
                                        if entry.hasThumb {
                                            RemoteThumbnailView(vpath: entry.path, manager: manager)
                                        } else {
                                            Image(systemName: iconForEntry(isDir: entry.isDir, mime: entry.mime, name: entry.name))
                                                .font(.title3)
                                                .foregroundStyle(entry.isDir ? Color.nbBrown : Color.nbInk)
                                                .frame(width: 36, height: 36)
                                        }

                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(entry.name)
                                                .foregroundStyle(Color.nbInk)
                                                .lineLimit(1)
                                            if !entry.isDir {
                                                Text(ByteCountFormatter.string(fromByteCount: entry.size, countStyle: .file))
                                                    .font(.caption)
                                                    .foregroundStyle(Color.nbMuted)
                                            }
                                        }
                                        Spacer()
                                        if entry.isDir {
                                            Image(systemName: "chevron.right")
                                                .font(.caption.weight(.semibold))
                                                .foregroundStyle(Color.nbMuted)
                                        }
                                    }
                                }
                                .contextMenu {
                                    let canWriteEntry = !manager.isReadOnly && !entry.readonly
                                    if !entry.isDir {
                                        Button {
                                            Task { await openRemoteEntry(path: entry.path, name: entry.name, mime: entry.mime, editable: entry.editable) }
                                        } label: {
                                            Label("Open / Preview", systemImage: "eye")
                                        }
                                        Button {
                                            Task { await downloadAndShareEntry(path: entry.path, name: entry.name) }
                                        } label: {
                                            Label("Share / Save", systemImage: "square.and.arrow.up")
                                        }
                                        if entry.editable && canWriteEntry {
                                            Button {
                                                Task { await openTextEditor(path: entry.path, name: entry.name) }
                                            } label: {
                                                Label("Edit Text", systemImage: "pencil")
                                            }
                                        }
                                    }
                                    if canWriteEntry && !entry.isRoot {
                                        Button {
                                            renameDraft = entry.name
                                            renameTarget = RemoteEntryTarget(path: entry.path, name: entry.name)
                                        } label: {
                                            Label("Rename", systemImage: "pencil.line")
                                        }
                                        Button(role: .destructive) {
                                            deleteTarget = RemoteEntryTarget(path: entry.path, name: entry.name)
                                        } label: {
                                            Label("Delete", systemImage: "trash")
                                        }
                                    }
                                }
                            }
                        }
                    }
                    .scrollContentBackground(.hidden)
                    .background(Color.nbIvory)
                    .refreshable {
                        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
                        if q.isEmpty {
                            await reloadMac()
                        } else {
                            await runSearch(query: q)
                        }
                    }
                    .searchable(text: $searchQuery, prompt: "Search device files…")
                    .task(id: searchQuery) {
                        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
                        if q.isEmpty {
                            searchResults = []
                            return
                        }
                        try? await Task.sleep(nanoseconds: 280_000_000)
                        if Task.isCancelled { return }
                        await runSearch(query: q)
                    }
                }
            }
            .navigationTitle(macPath.isEmpty ? (manager.isConnected && !manager.macName.isEmpty ? manager.macName : "Device") : (macPath as NSString).lastPathComponent)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    if macPath.isEmpty {
                        Button {
                            if manager.availableUpdate != nil {
                                manager.openUpdatePrompt()
                            } else {
                                Task { await manager.checkForAppUpdate(userInitiated: true) }
                            }
                        } label: {
                            HStack(spacing: 5) {
                                Text("v\(manager.currentAppVersion)")
                                    .font(.caption.weight(.semibold).monospacedDigit())
                                if let update = manager.availableUpdate {
                                    Text("· Update v\(update.latestVersion)")
                                        .font(.caption.weight(.bold))
                                }
                            }
                            .foregroundStyle(manager.availableUpdate != nil ? Color.white : Color.nbBrown)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(
                                manager.availableUpdate != nil ? Color.nbBrown : Color.nbBrown.opacity(0.12),
                                in: Capsule()
                            )
                        }
                    }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    HStack(spacing: 12) {
                        if !macPath.isEmpty && manager.isConnected && !manager.isReadOnly {
                            Menu {
                                Button {
                                    showingPhotosPicker = true
                                } label: {
                                    Label("Upload Photos / Videos", systemImage: "photo.on.rectangle")
                                }
                                Button {
                                    showingFileImporter = true
                                } label: {
                                    Label("Upload Files", systemImage: "doc.badge.plus")
                                }
                                Divider()
                                Button {
                                    mkdirName = ""
                                    showingMkdirAlert = true
                                } label: {
                                    Label("New Folder", systemImage: "folder.badge.plus")
                                }
                            } label: {
                                Image(systemName: "plus.circle.fill")
                                    .foregroundStyle(Color.nbBrown)
                            }
                            .accessibilityLabel("Upload or create folder")
                        }
                        Button {
                            Task { await reloadMac() }
                        } label: {
                            Image(systemName: "arrow.clockwise")
                                .foregroundStyle(Color.nbBrown)
                        }
                        .accessibilityLabel("Refresh folder")
                    }
                }
            }
            .photosPicker(
                isPresented: $showingPhotosPicker,
                selection: $selectedPhotoItems,
                maxSelectionCount: 20,
                matching: .any(of: [.images, .videos]),
                photoLibrary: .shared()
            )
            .onChange(of: selectedPhotoItems) { items in
                guard !items.isEmpty else { return }
                let captured = items
                selectedPhotoItems = []
                Task { await uploadPhotosToHost(captured) }
            }
            .fileImporter(
                isPresented: $showingFileImporter,
                allowedContentTypes: [.item],
                allowsMultipleSelection: true
            ) { result in
                if case .success(let urls) = result {
                    Task { await uploadPickedFilesToHost(urls) }
                }
            }
            .sheet(item: $previewItem) { item in
                QuickLookPreview(url: item.url)
            }
            .fullScreenCover(item: $videoItem) { item in
                NoBordersMediaPlayerView(playlist: item.playlist, startIndex: item.startIndex) { entry in
                    if let vpath = entry.vpath, !vpath.isEmpty {
                        if let minted = try? await manager.resolveMediaStreamURL(vpath: vpath) {
                            return minted
                        }
                        return try await manager.downloadMacFileToTemp(vpath: vpath, fileName: entry.title)
                    }
                    return entry.url
                }
            }
            .sheet(item: $shareItem) { item in
                ShareSheet(items: [item.url])
            }
            .sheet(item: $textEditItem) { item in
                RemoteTextEditorSheet(item: item) { updated in
                    _ = try await manager.callMac(method: "fs.write_text", params: ["path": item.path, "text": updated])
                    await reloadMac()
                }
            }
            .alert("New Folder", isPresented: $showingMkdirAlert) {
                TextField("Folder Name", text: $mkdirName)
                Button("Create") {
                    let trimmed = mkdirName.trimmingCharacters(in: .whitespacesAndNewlines)
                    guard !trimmed.isEmpty, !macPath.isEmpty else { return }
                    Task {
                        do {
                            _ = try await manager.callMac(method: "fs.mkdir", params: ["path": "\(macPath)/\(trimmed)", "exist_ok": true])
                            await reloadMac()
                        } catch {
                            actionError = error.localizedDescription
                        }
                    }
                }
                Button("Cancel", role: .cancel) {}
            }
            .alert("Rename Item", isPresented: Binding(get: { renameTarget != nil }, set: { if !$0 { renameTarget = nil } })) {
                TextField("New Name", text: $renameDraft)
                Button("Rename") {
                    guard let target = renameTarget else { return }
                    let trimmed = renameDraft.trimmingCharacters(in: .whitespacesAndNewlines)
                    renameTarget = nil
                    guard !trimmed.isEmpty else { return }
                    Task {
                        do {
                            _ = try await manager.callMac(method: "fs.rename", params: ["path": target.path, "new_name": trimmed])
                            await reloadMac()
                        } catch {
                            actionError = error.localizedDescription
                        }
                    }
                }
                Button("Cancel", role: .cancel) { renameTarget = nil }
            }
            .alert("Move to Trash / Delete?", isPresented: Binding(get: { deleteTarget != nil }, set: { if !$0 { deleteTarget = nil } })) {
                Button("Delete", role: .destructive) {
                    guard let target = deleteTarget else { return }
                    deleteTarget = nil
                    Task {
                        do {
                            _ = try await manager.callMac(method: "fs.delete", params: ["path": target.path, "to_trash": true])
                            await reloadMac()
                        } catch {
                            actionError = error.localizedDescription
                        }
                    }
                }
                Button("Cancel", role: .cancel) { deleteTarget = nil }
            } message: {
                Text(deleteTarget?.name ?? "")
            }
        }
        .task(id: "\(manager.activeMacId)-\(manager.isPaired)-\(manager.isConnected)") {
            if manager.isConnected && manager.isPaired {
                await reloadMac()
            } else {
                macEntries = []
                macPath = ""
                searchQuery = ""
                searchResults = []
                previewItem = nil
                videoItem = nil
                textEditItem = nil
            }
        }
        .onChange(of: manager.isReadOnly) { ro in
            if ro {
                textEditItem = nil
                showingMkdirAlert = false
                renameTarget = nil
                deleteTarget = nil
            }
        }
    }

    private func reloadMac() async {
        guard manager.isConnected else { return }
        do {
            let res = try await manager.callMac(method: "fs.list", params: ["path": macPath])
            let raw = (res["entries"] as? [[String: Any]]) ?? []
            macEntries = raw.compactMap { RemoteFileEntry(dict: $0) }
            loadError = nil
        } catch {
            loadError = error.localizedDescription
        }
    }

    private func runSearch(query: String) async {
        isSearching = true
        defer { isSearching = false }
        do {
            let res = try await manager.callMac(method: "fs.search", params: ["query": query, "root": macPath, "limit": 80])
            let raw = (res["entries"] as? [[String: Any]]) ?? []
            searchResults = raw.compactMap { RemoteFileEntry(dict: $0) }
            loadError = nil
        } catch {
            loadError = error.localizedDescription
        }
    }

    private func openRemoteEntry(path: String, name: String, mime: String, editable: Bool) async {
        let ext = (name as NSString).pathExtension.lowercased()
        let isPlayableMedia = NBiOSMediaCore.isMediaFile(name, mime: mime)
        if isPlayableMedia {
            let sha = manager.activeTlsCertSha256
            if let streamUrl = manager.lanFileDownloadURL(vpath: path, download: false) {
                var playlist: [NBiOSMediaEntry] = []
                var startIdx = 0
                for entry in displayedEntries {
                    if entry.isDir || !NBiOSMediaCore.isMediaFile(entry.name, mime: entry.mime) { continue }
                    guard let eUrl = manager.lanFileDownloadURL(vpath: entry.path, download: false) else { continue }
                    if entry.path == path { startIdx = playlist.count }
                    let eExt = (entry.name as NSString).pathExtension.lowercased()
                    playlist.append(NBiOSMediaEntry(
                        url: eUrl,
                        title: entry.name,
                        fileExtension: eExt,
                        isAudio: NBiOSMediaCore.isAudioFile(entry.name, mime: entry.mime),
                        tlsCertSha256: sha,
                        vpath: entry.path
                    ))
                }
                if playlist.isEmpty {
                    playlist = [NBiOSMediaEntry(
                        url: streamUrl,
                        title: name,
                        fileExtension: ext,
                        isAudio: NBiOSMediaCore.isAudioFile(name, mime: mime),
                        tlsCertSha256: sha,
                        vpath: path
                    )]
                    startIdx = 0
                }
                videoItem = VideoPlayerItem(playlist: playlist, startIndex: startIdx)
                return
            }
            isBusy = true
            busyLabel = "Buffering media…"
            defer { isBusy = false }
            do {
                let localUrl = try await manager.downloadMacFileToTemp(vpath: path, fileName: name)
                let single = NBiOSMediaEntry(
                    url: localUrl,
                    title: name,
                    fileExtension: ext,
                    isAudio: NBiOSMediaCore.isAudioFile(name, mime: mime),
                    tlsCertSha256: ""
                )
                videoItem = VideoPlayerItem(playlist: [single], startIndex: 0)
            } catch {
                actionError = error.localizedDescription
            }
            return
        }

        if editable && !manager.isReadOnly {
            await openTextEditor(path: path, name: name)
            return
        }

        isBusy = true
        busyLabel = "Downloading…"
        defer { isBusy = false }
        do {
            let localUrl = try await manager.downloadMacFileToTemp(vpath: path, fileName: name)
            previewItem = PreviewFileItem(url: localUrl)
        } catch {
            actionError = error.localizedDescription
        }
    }

    private func downloadAndShareEntry(path: String, name: String) async {
        isBusy = true
        busyLabel = "Preparing…"
        defer { isBusy = false }
        do {
            let localUrl = try await manager.downloadMacFileToTemp(vpath: path, fileName: name)
            shareItem = ShareFileItem(url: localUrl)
        } catch {
            actionError = error.localizedDescription
        }
    }

    private func openTextEditor(path: String, name: String) async {
        isBusy = true
        busyLabel = "Loading…"
        defer { isBusy = false }
        do {
            let res = try await manager.callMac(method: "fs.read_text", params: ["path": path])
            let text = (res["text"] as? String) ?? ""
            textEditItem = TextEditItem(path: path, name: name, text: text)
        } catch {
            actionError = error.localizedDescription
        }
    }

    private func uploadPhotosToHost(_ items: [PhotosPickerItem]) async {
        guard !macPath.isEmpty else { return }
        isBusy = true
        defer { isBusy = false }
        let stamp = Int(Date().timeIntervalSince1970)
        for (idx, item) in items.enumerated() {
            busyLabel = "Uploading \(idx + 1)/\(items.count)…"
            do {
                if let picked = try await item.loadTransferable(type: PickedMediaFile.self) {
                    defer { try? FileManager.default.removeItem(at: picked.url) }
                    let ext = picked.url.pathExtension.isEmpty
                        ? (item.supportedContentTypes.first?.preferredFilenameExtension ?? "jpg")
                        : picked.url.pathExtension
                    let fname = "iPhone_\(stamp)_\(idx + 1).\(ext)"
                    try await manager.uploadFileToMac(localURL: picked.url, destDirVpath: macPath, fileName: fname)
                } else if let data = try await item.loadTransferable(type: Data.self) {
                    let ext = item.supportedContentTypes.first?.preferredFilenameExtension ?? "jpg"
                    let fname = "iPhone_\(stamp)_\(idx + 1).\(ext)"
                    try await manager.uploadDataToMac(data: data, destDirVpath: macPath, fileName: fname)
                }
            } catch {
                actionError = error.localizedDescription
                break
            }
        }
        await reloadMac()
    }

    private func uploadPickedFilesToHost(_ urls: [URL]) async {
        guard !macPath.isEmpty else { return }
        isBusy = true
        defer { isBusy = false }
        for (idx, url) in urls.enumerated() {
            busyLabel = "Uploading \(idx + 1)/\(urls.count)…"
            let didAccess = url.startAccessingSecurityScopedResource()
            defer {
                if didAccess { url.stopAccessingSecurityScopedResource() }
            }
            do {
                try await manager.uploadFileToMac(localURL: url, destDirVpath: macPath, fileName: url.lastPathComponent)
            } catch {
                actionError = error.localizedDescription
                break
            }
        }
        await reloadMac()
    }

    private func iconForEntry(isDir: Bool, mime: String, name: String) -> String {
        if isDir { return "folder.fill" }
        if mime.hasPrefix("video/") { return "film" }
        if mime.hasPrefix("audio/") { return "music.note" }
        if mime.hasPrefix("image/") { return "photo" }
        if name.lowercased().hasSuffix(".pdf") { return "doc.richtext" }
        return "doc"
    }
}

struct PhoneStorageTab: View {
    @EnvironmentObject var manager: HybridConnectionManager
    @Binding var showingFolderPicker: Bool
    let onOpenAccess: (_ macId: String?, _ title: String) -> Void

    var body: some View {
        NavigationStack {
            List {
                Section("Shared iPhone Roots") {
                    Label("iPhone NoBorders Folder", systemImage: "folder.fill")
                        .foregroundStyle(Color.nbInk)
                    ForEach(manager.storageHandler.sharedFolders) { folder in
                        Label(folder.name, systemImage: "folder")
                            .foregroundStyle(Color.nbInk)
                    }
                    .onDelete { offsets in
                        for idx in offsets {
                            let id = manager.storageHandler.sharedFolders[idx].id
                            manager.storageHandler.removeSharedFolder(id: id)
                        }
                    }
                }
                Section {
                    Button {
                        showingFolderPicker = true
                    } label: {
                        Label("Add iPhone Folder (Files App)", systemImage: "folder.badge.plus")
                            .foregroundStyle(Color.nbBrown)
                    }
                    Button {
                        onOpenAccess(nil, "Default Shared Folders & Files")
                    } label: {
                        Label("Control Folder & File Access ▾", systemImage: "checklist")
                            .foregroundStyle(Color.nbInk)
                    }
                } footer: {
                    Text("Choose which folders and individual files paired computers can access over end-to-end encrypted NoBorders.")
                }
            }
            .scrollContentBackground(.hidden)
            .background(Color.nbIvory)
            .navigationTitle("Phone Storage")
        }
    }
}

struct RemoteThumbnailView: View {
    let vpath: String
    let manager: HybridConnectionManager
    @State private var thumbImage: UIImage? = nil

    var body: some View {
        Group {
            if let img = thumbImage {
                Image(uiImage: img)
                    .resizable()
                    .scaledToFill()
            } else {
                Image(systemName: "photo")
                    .foregroundStyle(Color.nbMuted)
            }
        }
        .frame(width: 38, height: 38)
        .background(Color.nbLinen)
        .clipShape(RoundedRectangle(cornerRadius: 6))
        .task(id: vpath) {
            if thumbImage == nil, let data = await manager.fetchThumbnailData(vpath: vpath) {
                thumbImage = UIImage(data: data)
            }
        }
    }
}

struct RemoteTextEditorSheet: View {
    @State var item: TextEditItem
    let onSave: (String) async throws -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var isSaving = false
    @State private var saveError: String? = nil

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                if let err = saveError {
                    Text(err)
                        .font(.caption)
                        .foregroundStyle(.red)
                        .padding(8)
                }
                TextEditor(text: $item.text)
                    .font(.system(.body, design: .monospaced))
                    .padding(10)
            }
            .navigationTitle(item.name)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button("Close") { dismiss() }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button(isSaving ? "Saving…" : "Save") {
                        isSaving = true
                        saveError = nil
                        Task {
                            do {
                                try await onSave(item.text)
                                dismiss()
                            } catch {
                                saveError = error.localizedDescription
                            }
                            isSaving = false
                        }
                    }
                    .fontWeight(.semibold)
                    .disabled(isSaving)
                }
            }
        }
    }
}

struct ShareSheet: UIViewControllerRepresentable {
    let items: [Any]

    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: items, applicationActivities: nil)
    }

    func updateUIViewController(_ uiViewController: UIActivityViewController, context: Context) {}
}

struct QuickLookPreview: UIViewControllerRepresentable {
    let url: URL

    func makeCoordinator() -> Coordinator { Coordinator(url: url) }

    func makeUIViewController(context: Context) -> UINavigationController {
        let controller = QLPreviewController()
        controller.dataSource = context.coordinator
        return UINavigationController(rootViewController: controller)
    }

    func updateUIViewController(_ uiViewController: UINavigationController, context: Context) {}

    final class Coordinator: NSObject, QLPreviewControllerDataSource {
        let url: URL
        init(url: URL) { self.url = url }
        func numberOfPreviewItems(in controller: QLPreviewController) -> Int { 1 }
        func previewController(_ controller: QLPreviewController, previewItemAt index: Int) -> QLPreviewItem {
            url as NSURL
        }
    }
}

struct FolderPicker: UIViewControllerRepresentable {
    let onPick: (URL) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(onPick: onPick) }

    func makeUIViewController(context: Context) -> UIDocumentPickerViewController {
        let vc = UIDocumentPickerViewController(forOpeningContentTypes: [.folder])
        vc.delegate = context.coordinator
        return vc
    }

    func updateUIViewController(_ uiViewController: UIDocumentPickerViewController, context: Context) {}

    final class Coordinator: NSObject, UIDocumentPickerDelegate {
        let onPick: (URL) -> Void
        init(onPick: @escaping (URL) -> Void) { self.onPick = onPick }
        func documentPicker(_ controller: UIDocumentPickerViewController, didPickDocumentsAt urls: [URL]) {
            if let first = urls.first { onPick(first) }
        }
    }
}
