import AVKit
import PhotosUI
import QuickLook
import SwiftUI
import UniformTypeIdentifiers

private extension Color {
    static let nbObsidian = Color(red: 17 / 255, green: 15 / 255, blue: 13 / 255)
    static let nbIvory = Color(red: 248 / 255, green: 245 / 255, blue: 240 / 255)
    static let nbLinen = Color(red: 239 / 255, green: 234 / 255, blue: 226 / 255)
    static let nbBrown = Color(red: 125 / 255, green: 78 / 255, blue: 45 / 255)
    static let nbInk = Color(red: 20 / 255, green: 17 / 255, blue: 14 / 255)
    static let nbMuted = Color(red: 111 / 255, green: 98 / 255, blue: 86 / 255)
    static let nbGreen = Color(red: 31 / 255, green: 110 / 255, blue: 67 / 255)
}

private struct PreviewFileItem: Identifiable {
    let id = UUID()
    let url: URL
}

private struct VideoPlayerItem: Identifiable {
    let id = UUID()
    let url: URL
    let title: String
}

private struct ShareFileItem: Identifiable {
    let id = UUID()
    let url: URL
}

private struct TextEditItem: Identifiable {
    let id = UUID()
    let path: String
    let name: String
    var text: String
}

private struct RemoteEntryTarget: Identifiable {
    let id = UUID()
    let path: String
    let name: String
}

struct ContentView: View {
    @EnvironmentObject var manager: HybridConnectionManager

    @State private var macPath = ""
    @State private var macEntries: [[String: Any]] = []
    @State private var searchQuery = ""
    @State private var searchResults: [[String: Any]] = []
    @State private var isSearching = false

    @State private var previewItem: PreviewFileItem? = nil
    @State private var videoItem: VideoPlayerItem? = nil
    @State private var shareItem: ShareFileItem? = nil
    @State private var textEditItem: TextEditItem? = nil
    @State private var isBusy = false
    @State private var busyLabel = ""

    @State private var showingFolderPicker = false
    @State private var showingFileImporter = false
    @State private var showingPhotosPicker = false
    @State private var selectedPhotoItems: [PhotosPickerItem] = []

    @State private var showingMkdirAlert = false
    @State private var mkdirName = ""
    @State private var renameTarget: RemoteEntryTarget? = nil
    @State private var renameDraft = ""
    @State private var deleteTarget: RemoteEntryTarget? = nil
    @State private var actionError: String? = nil

    @State private var clipDraft = ""
    @State private var pin = ""
    @State private var macUrl = ""
    @State private var relayUrl = ""
    @State private var macId = ""
    @State private var showManual = false
    @State private var showingScanner = false
    @State private var pairMessage = ""

    private var displayedEntries: [[String: Any]] {
        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        return q.isEmpty ? macEntries : searchResults
    }

    var body: some View {
        TabView {
            hostFilesTab
                .tabItem { Label("Device", systemImage: "laptopcomputer") }

            phoneStorageTab
                .tabItem { Label("Phone", systemImage: "folder.badge.plus") }

            clipboardTab
                .tabItem { Label("Clipboard", systemImage: "doc.on.clipboard") }

            connectTab
                .tabItem { Label("Connect", systemImage: "qrcode.viewfinder") }
        }
        .tint(Color.nbBrown)
        .alert("Error", isPresented: Binding(get: { actionError != nil }, set: { if !$0 { actionError = nil } })) {
            Button("OK", role: .cancel) { actionError = nil }
        } message: {
            Text(actionError ?? "")
        }
    }

    // MARK: - Tab 1: Host Browser

    private var hostFilesTab: some View {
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
                                Circle()
                                    .fill(manager.isConnected ? Color.nbGreen : Color.nbBrown)
                                    .frame(width: 8, height: 8)
                                Text(manager.isConnected ? "\(manager.macName) · \(manager.transportMode.uppercased())" : manager.statusText)
                                    .font(.caption.weight(.semibold))
                                    .foregroundStyle(Color.nbInk)
                                Spacer()
                                if isBusy {
                                    ProgressView().controlSize(.small)
                                    Text(busyLabel).font(.caption2).foregroundStyle(Color.nbMuted)
                                }
                            }
                        }
                        .listRowBackground(Color.nbLinen)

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
                            ForEach(Array(displayedEntries.enumerated()), id: \.offset) { _, entry in
                                let name = (entry["name"] as? String) ?? ""
                                let isDir = (entry["is_dir"] as? Bool) ?? false
                                let path = (entry["path"] as? String) ?? ""
                                let mime = (entry["mime"] as? String) ?? ""
                                let hasThumb = (entry["has_thumb"] as? Bool) ?? false
                                let editable = (entry["editable"] as? Bool) ?? false
                                let size = (entry["size"] as? NSNumber)?.intValue ?? 0

                                Button {
                                    if isDir {
                                        searchQuery = ""
                                        macPath = path
                                        Task { await reloadMac() }
                                    } else {
                                        Task { await openRemoteEntry(path: path, name: name, mime: mime, editable: editable) }
                                    }
                                } label: {
                                    HStack(spacing: 12) {
                                        if hasThumb {
                                            RemoteThumbnailView(vpath: path, manager: manager)
                                        } else {
                                            Image(systemName: iconForEntry(isDir: isDir, mime: mime, name: name))
                                                .font(.title3)
                                                .foregroundStyle(isDir ? Color.nbBrown : Color.nbInk)
                                                .frame(width: 36, height: 36)
                                        }

                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(name)
                                                .foregroundStyle(Color.nbInk)
                                                .lineLimit(1)
                                            if !isDir {
                                                Text(ByteCountFormatter.string(fromByteCount: Int64(size), countStyle: .file))
                                                    .font(.caption)
                                                    .foregroundStyle(Color.nbMuted)
                                            }
                                        }
                                        Spacer()
                                        if isDir {
                                            Image(systemName: "chevron.right")
                                                .font(.caption.weight(.semibold))
                                                .foregroundStyle(Color.nbMuted)
                                        }
                                    }
                                }
                                .contextMenu {
                                    if !isDir {
                                        Button {
                                            Task { await openRemoteEntry(path: path, name: name, mime: mime, editable: editable) }
                                        } label: {
                                            Label("Open / Preview", systemImage: "eye")
                                        }
                                        Button {
                                            Task { await downloadAndShareEntry(path: path, name: name) }
                                        } label: {
                                            Label("Share / Save", systemImage: "square.and.arrow.up")
                                        }
                                        if editable {
                                            Button {
                                                Task { await openTextEditor(path: path, name: name) }
                                            } label: {
                                                Label("Edit Text", systemImage: "pencil")
                                            }
                                        }
                                    }
                                    if !(entry["is_root"] as? Bool ?? false) {
                                        Button {
                                            renameDraft = name
                                            renameTarget = RemoteEntryTarget(path: path, name: name)
                                        } label: {
                                            Label("Rename", systemImage: "pencil.line")
                                        }
                                        Button(role: .destructive) {
                                            deleteTarget = RemoteEntryTarget(path: path, name: name)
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
                    .searchable(text: $searchQuery, prompt: "Search device files…")
                    .onChange(of: searchQuery) { newValue in
                        let q = newValue.trimmingCharacters(in: .whitespacesAndNewlines)
                        if q.isEmpty {
                            searchResults = []
                            return
                        }
                        Task { await runSearch(query: q) }
                    }
                }
            }
            .navigationTitle(macPath.isEmpty ? (manager.isConnected && !manager.macName.isEmpty ? manager.macName : "Device") : (macPath as NSString).lastPathComponent)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    HStack(spacing: 12) {
                        if !macPath.isEmpty && manager.isConnected {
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
                        }
                        Button {
                            Task { await reloadMac() }
                        } label: {
                            Image(systemName: "arrow.clockwise")
                                .foregroundStyle(Color.nbBrown)
                        }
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
            .sheet(item: $videoItem) { item in
                VideoPlayerSheet(url: item.url, title: item.title)
            }
            .sheet(item: $shareItem) { item in
                ShareSheet(items: [item.url])
            }
            .sheet(item: $textEditItem) { item in
                RemoteTextEditorSheet(item: item) { updated in
                    try await manager.callMac(method: "fs.write_text", params: ["path": item.path, "text": updated])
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
        .task(id: "\(manager.isPaired)-\(manager.isConnected)") {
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
    }

    // MARK: - Tab 2: Phone Storage

    private var phoneStorageTab: some View {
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
                } footer: {
                    Text("All files inside shared folders are accessible over end-to-end encrypted NoBorders from your paired Mac or Windows PC.")
                }
            }
            .scrollContentBackground(.hidden)
            .background(Color.nbIvory)
            .navigationTitle("Phone Storage")
            .sheet(isPresented: $showingFolderPicker) {
                FolderPicker { url in
                    try? manager.storageHandler.addSharedFolder(url: url)
                }
            }
        }
    }

    // MARK: - Tab 3: Shared Clipboard

    private var clipboardTab: some View {
        NavigationStack {
            VStack(spacing: 12) {
                TextEditor(text: $clipDraft)
                    .frame(height: 92)
                    .padding(6)
                    .background(Color.white, in: RoundedRectangle(cornerRadius: 10))
                    .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.nbLinen, lineWidth: 1))

                HStack {
                    Button("Paste from iPhone") {
                        clipDraft = UIPasteboard.general.string ?? ""
                    }
                    .foregroundStyle(Color.nbInk)
                    Spacer()
                    Button("Send to Device") {
                        let val = clipDraft
                        clipDraft = ""
                        Task { await manager.pushClipboard(val) }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(Color.nbBrown)
                    .disabled(clipDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }

                List(manager.clipboardHistory, id: \.self) { item in
                    HStack {
                        Text(item)
                            .foregroundStyle(Color.nbInk)
                            .lineLimit(3)
                        Spacer()
                        Image(systemName: "doc.on.doc")
                            .foregroundStyle(Color.nbBrown)
                    }
                    .contentShape(Rectangle())
                    .onTapGesture {
                        UIPasteboard.general.string = item
                    }
                }
                .scrollContentBackground(.hidden)
            }
            .padding()
            .background(Color.nbIvory)
            .navigationTitle("Clipboard")
        }
    }

    // MARK: - Tab 4: Connect

    private var connectTab: some View {
        NavigationStack {
            Form {
                Section("Connection") {
                    HStack {
                        Circle()
                            .fill(manager.isConnected ? Color.nbGreen : Color.nbBrown)
                            .frame(width: 9, height: 9)
                        Text(manager.statusText)
                            .foregroundStyle(Color.nbInk)
                    }
                    if manager.isPaired {
                        Text("Linked Device: \(manager.macName)")
                            .font(.subheadline)
                            .foregroundStyle(Color.nbMuted)
                        Button("Reconnect Now") {
                            manager.reconnectNow()
                        }
                        .foregroundStyle(Color.nbBrown)
                        Button("Unlink Device", role: .destructive) {
                            manager.unpair()
                            pairMessage = ""
                        }
                    }
                }

                Section("Scan QR Code") {
                    Button {
                        showingScanner = true
                    } label: {
                        HStack {
                            Image(systemName: "qrcode.viewfinder")
                            Text("Scan Device QR Code")
                                .fontWeight(.semibold)
                        }
                        .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(Color.nbBrown)
                }

                Section("Pair with 6-Digit PIN") {
                    TextField("6-Digit PIN", text: $pin)
                        .keyboardType(.numberPad)

                    DisclosureGroup("Manual Device URL / Relay", isExpanded: $showManual) {
                        TextField("Device LAN URL (e.g. http://192.168.1.10:8765)", text: $macUrl)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                        TextField("Relay URL (optional)", text: $relayUrl)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                        TextField("Device ID (optional)", text: $macId)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                    }

                    Button("Connect") {
                        pairMessage = "Pairing…"
                        Task {
                            do {
                                try await manager.pairWithPin(pin: pin, macUrl: macUrl, relayUrl: relayUrl, macId: macId)
                                pairMessage = "Paired successfully"
                            } catch {
                                pairMessage = error.localizedDescription
                            }
                        }
                    }
                    .frame(maxWidth: .infinity)
                    .buttonStyle(.borderedProminent)
                    .tint(Color.nbObsidian)
                    .disabled(pin.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                    if !pairMessage.isEmpty {
                        Text(pairMessage)
                            .font(.caption)
                            .foregroundStyle(Color.nbMuted)
                    }
                }

                Section {
                    Button {
                        Task { _ = await manager.discoverLanHosts(timeout: 0.9) }
                    } label: {
                        HStack {
                            Text("Scan Wi-Fi / Hotspot")
                            Spacer()
                            if manager.isDiscovering {
                                ProgressView().controlSize(.small)
                            }
                        }
                    }
                    ForEach(Array(manager.discoveredHosts.enumerated()), id: \.offset) { _, host in
                        let name = (host["device_name"] as? String) ?? "Host"
                        let httpUrl = (host["http_url"] as? String) ?? ((host["lan_urls"] as? [String])?.first ?? "")
                        Button {
                            macUrl = httpUrl
                            showManual = true
                        } label: {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(name).foregroundStyle(Color.nbInk).fontWeight(.medium)
                                Text(httpUrl).font(.caption).foregroundStyle(Color.nbMuted)
                            }
                        }
                    }
                } header: {
                    Text("Nearby Hosts on LAN")
                }
            }
            .scrollContentBackground(.hidden)
            .background(Color.nbIvory)
            .navigationTitle("Connect")
            .sheet(isPresented: $showingScanner) {
                QRScannerView { scanned in
                    pairMessage = "Connecting via QR…"
                    Task {
                        do {
                            try await manager.pairWithQrText(scanned)
                            pairMessage = "Paired successfully"
                        } catch {
                            pairMessage = error.localizedDescription
                        }
                    }
                }
            }
        }
    }

    // MARK: - Helpers & Actions

    private func reloadMac() async {
        guard manager.isConnected else { return }
        if let res = try? await manager.callMac(method: "fs.list", params: ["path": macPath]),
           let list = res["entries"] as? [[String: Any]] {
            macEntries = list
        }
    }

    private func runSearch(query: String) async {
        isSearching = true
        defer { isSearching = false }
        if let res = try? await manager.callMac(method: "fs.search", params: ["query": query, "root": macPath, "limit": 80]),
           let list = res["entries"] as? [[String: Any]] {
            searchResults = list
        }
    }

    private func openRemoteEntry(path: String, name: String, mime: String, editable: Bool) async {
        let low = name.lowercased()
        let isVideo = mime.hasPrefix("video/") || [".mp4", ".mov", ".m4v", ".webm"].contains { low.hasSuffix($0) }
        if isVideo {
            if let streamUrl = manager.lanFileDownloadURL(vpath: path, download: false) {
                videoItem = VideoPlayerItem(url: streamUrl, title: name)
                return
            }
            isBusy = true
            busyLabel = "Buffering video…"
            defer { isBusy = false }
            do {
                let localUrl = try await manager.downloadMacFileToTemp(vpath: path, fileName: name)
                videoItem = VideoPlayerItem(url: localUrl, title: name)
            } catch {
                actionError = error.localizedDescription
            }
            return
        }

        if editable {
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
                guard let data = try await item.loadTransferable(type: Data.self) else { continue }
                let ext = item.supportedContentTypes.first?.preferredFilenameExtension ?? "jpg"
                let fname = "iPhone_\(stamp)_\(idx + 1).\(ext)"
                try await manager.uploadDataToMac(data: data, destDirVpath: macPath, fileName: fname)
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

private struct RemoteThumbnailView: View {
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

private struct VideoPlayerSheet: UIViewControllerRepresentable {
    let url: URL
    let title: String

    func makeUIViewController(context: Context) -> AVPlayerViewController {
        let vc = AVPlayerViewController()
        let player = AVPlayer(url: url)
        vc.player = player
        vc.allowsPictureInPicturePlayback = true
        player.play()
        return vc
    }

    func updateUIViewController(_ uiViewController: AVPlayerViewController, context: Context) {}

    static func dismantleUIViewController(_ uiViewController: AVPlayerViewController, coordinator: ()) {
        uiViewController.player?.pause()
        uiViewController.player = nil
    }
}

private struct RemoteTextEditorSheet: View {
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

private struct ShareSheet: UIViewControllerRepresentable {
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
