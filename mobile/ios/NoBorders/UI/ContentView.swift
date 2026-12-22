import AVKit
import PhotosUI
import QuickLook
import SwiftUI
import UIKit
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
    let playlist: [NBiOSMediaEntry]
    let startIndex: Int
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
    @Environment(\.openURL) private var openURL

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
    @State private var clipDraftImage: UIImage? = nil
    @State private var clipPhotoItem: PhotosPickerItem? = nil
    @State private var clipFeedback: String? = nil
    @State private var clipFeedbackTask: Task<Void, Never>? = nil
    @State private var pin = ""
    @State private var macUrl = ""
    @State private var relayUrl = ""
    @State private var macId = ""
    @State private var showManual = false
    @State private var showingScanner = false
    @State private var pairMessage = ""
    @State private var altStoreFallbackNotice: String? = nil
    @State private var accessTarget: (macId: String?, title: String)? = nil
    @State private var showingAccessSheet = false
    @State private var deviceNameDraft = ""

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

            settingsTab
                .tabItem { Label("Settings", systemImage: "gearshape.fill") }
        }
        .sheet(isPresented: $showingAccessSheet) {
            let target = accessTarget
            IOSAccessControlSheet(
                title: target?.title ?? "Shared Folders & Files",
                initialPolicy: target?.macId.map { manager.storageHandler.getHostPolicy(macId: $0) } ?? manager.storageHandler.getDefaultPolicy(),
                loadChildren: { path in manager.storageHandler.listDirUnfiltered(vpath: path) },
                onSave: { nextPol in
                    if let id = target?.macId {
                        manager.storageHandler.setHostPolicy(macId: id, policy: nextPol)
                        manager.recordRecentOption("Device File Access")
                    } else {
                        manager.storageHandler.setDefaultPolicy(nextPol)
                        manager.recordRecentOption("Default File Access")
                    }
                    showingAccessSheet = false
                },
                onCancel: { showingAccessSheet = false }
            )
        }
        .tint(Color.nbBrown)
        .alert("Error", isPresented: Binding(get: { actionError != nil }, set: { if !$0 { actionError = nil } })) {
            Button("OK", role: .cancel) { actionError = nil }
        } message: {
            Text(actionError ?? "")
        }
        .alert(
            "Update Available · v\(manager.availableUpdate?.latestVersion ?? "")",
            isPresented: $manager.updatePromptPending
        ) {
            Button("Update via SideStore / AltStore") {
                manager.dismissUpdatePrompt(skipVersion: false)
                openSideStoreOrAltStore()
            }
            if let notesStr = manager.availableUpdate?.releaseNotesUrl, let notesUrl = URL(string: notesStr) {
                Button("Open Release Page") {
                    manager.dismissUpdatePrompt(skipVersion: false)
                    openURL(notesUrl)
                }
            }
            if let latest = manager.availableUpdate?.latestVersion {
                Button("Skip v\(latest)") {
                    manager.dismissUpdatePrompt(skipVersion: true)
                }
            }
            Button("Not Now", role: .cancel) {
                manager.dismissUpdatePrompt(skipVersion: false)
            }
        } message: {
            Text("Installed: v\(manager.currentAppVersion)\nNew release: v\(manager.availableUpdate?.latestVersion ?? "")\n\nWould you like to update now or stay on your current version?")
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
                                if manager.isReadOnly {
                                    ViewOnlyPill()
                                }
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
                                    let entryReadOnly = (entry["readonly"] as? Bool) ?? false
                                    let canWriteEntry = !manager.isReadOnly && !entryReadOnly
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
                                        if editable && canWriteEntry {
                                            Button {
                                                Task { await openTextEditor(path: path, name: name) }
                                            } label: {
                                                Label("Edit Text", systemImage: "pencil")
                                            }
                                        }
                                    }
                                    if canWriteEntry && !(entry["is_root"] as? Bool ?? false) {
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
            .fullScreenCover(item: $videoItem) { item in
                NoBordersMediaPlayerView(playlist: item.playlist, startIndex: item.startIndex)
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
                    Button {
                        accessTarget = (nil, "Default Shared Folders & Files")
                        showingAccessSheet = true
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
                if let draftImg = clipDraftImage {
                    ZStack(alignment: .topTrailing) {
                        Image(uiImage: draftImg)
                            .resizable()
                            .scaledToFit()
                            .frame(maxWidth: .infinity, maxHeight: 140)
                            .padding(8)
                            .background(Color.white, in: RoundedRectangle(cornerRadius: 10))
                            .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.nbLinen, lineWidth: 1))
                        Button {
                            clipDraftImage = nil
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(.title3)
                                .foregroundStyle(Color.nbObsidian, Color.nbIvory)
                                .padding(8)
                        }
                    }
                } else {
                    TextEditor(text: $clipDraft)
                        .frame(height: 92)
                        .padding(6)
                        .background(Color.white, in: RoundedRectangle(cornerRadius: 10))
                        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.nbLinen, lineWidth: 1))
                }

                HStack(spacing: 12) {
                    Button("Paste from iPhone") {
                        if UIPasteboard.general.hasImages, let img = UIPasteboard.general.image {
                            clipDraftImage = img
                            clipDraft = ""
                        } else {
                            let str = (UIPasteboard.general.string ?? "").replacingOccurrences(of: "\u{fffc}", with: "")
                            clipDraft = str
                            clipDraftImage = nil
                        }
                    }
                    .foregroundStyle(Color.nbInk)

                    PhotosPicker(selection: $clipPhotoItem, matching: .images, photoLibrary: .shared()) {
                        Image(systemName: "photo")
                            .foregroundStyle(Color.nbBrown)
                    }
                    .onChange(of: clipPhotoItem) { newItem in
                        guard let newItem else { return }
                        clipPhotoItem = nil
                        Task {
                            if let data = try? await newItem.loadTransferable(type: Data.self),
                               let img = UIImage(data: data) {
                                clipDraftImage = img
                                clipDraft = ""
                            }
                        }
                    }

                    Spacer()

                    Button("Send to Device") {
                        if let img = clipDraftImage {
                            clipDraftImage = nil
                            Task {
                                await manager.pushClipboardImage(img)
                                showClipFeedback("Image sent")
                            }
                        } else {
                            let val = clipDraft
                            clipDraft = ""
                            Task {
                                await manager.pushClipboard(val)
                                showClipFeedback("Sent")
                            }
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(Color.nbBrown)
                    .disabled(clipDraftImage == nil && clipDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }

                if let fb = clipFeedback {
                    Text(fb)
                        .font(.caption.weight(.medium))
                        .foregroundStyle(Color.nbBrown)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }

                List(manager.clipboardHistory) { item in
                    if item.isImage {
                        if let data = item.imageData, let img = UIImage(data: data) {
                            VStack(alignment: .leading, spacing: 8) {
                                Image(uiImage: img)
                                    .resizable()
                                    .scaledToFit()
                                    .frame(maxWidth: .infinity, maxHeight: 180)
                                    .clipShape(RoundedRectangle(cornerRadius: 8))
                                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.nbLinen, lineWidth: 1))

                                HStack(spacing: 10) {
                                    Button {
                                        manager.copyImageToPasteboard(img)
                                        showClipFeedback("Image copied to clipboard")
                                    } label: {
                                        Label("Copy", systemImage: "doc.on.doc")
                                            .font(.caption.weight(.medium))
                                    }
                                    .buttonStyle(.bordered)
                                    .tint(Color.nbBrown)

                                    Button {
                                        saveClipboardImageToPhotos(img)
                                    } label: {
                                        Label("Save Image", systemImage: "square.and.arrow.down")
                                            .font(.caption.weight(.medium))
                                    }
                                    .buttonStyle(.bordered)
                                    .tint(Color.nbObsidian)

                                    Spacer()
                                }
                            }
                            .padding(.vertical, 4)
                        } else {
                            HStack(spacing: 8) {
                                Image(systemName: "photo")
                                    .foregroundStyle(Color.nbMuted)
                                Text(item.text.isEmpty ? "[Image]" : item.text)
                                    .foregroundStyle(Color.nbMuted)
                            }
                        }
                    } else {
                        HStack {
                            Text(item.text)
                                .foregroundStyle(Color.nbInk)
                                .lineLimit(3)
                            Spacer()
                            Image(systemName: "doc.on.doc")
                                .foregroundStyle(Color.nbBrown)
                        }
                        .contentShape(Rectangle())
                        .onTapGesture {
                            manager.copyTextToPasteboard(item.text)
                            showClipFeedback("Copied to clipboard")
                        }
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
                    HStack(spacing: 8) {
                        Circle()
                            .fill(manager.isConnected ? Color.nbGreen : Color.nbBrown)
                            .frame(width: 9, height: 9)
                        Text(manager.statusText)
                            .foregroundStyle(Color.nbInk)
                        Spacer()
                        if manager.isPaired && manager.isReadOnly {
                            ViewOnlyPill()
                        }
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

                if !manager.savedHosts.isEmpty {
                    Section("Saved Computers") {
                        ForEach(manager.savedHosts) { host in
                            let isActive = (host.macId == manager.activeMacId && manager.isPaired)
                            HStack(spacing: 10) {
                                Button {
                                    manager.switchHost(macId: host.macId)
                                } label: {
                                    HStack(spacing: 10) {
                                        Image(systemName: isActive ? "laptopcomputer.and.arrow.down" : "laptopcomputer")
                                            .foregroundStyle(isActive ? Color.nbBrown : Color.nbInk)
                                        VStack(alignment: .leading, spacing: 2) {
                                            HStack(spacing: 6) {
                                                Text(host.macName)
                                                    .foregroundStyle(Color.nbInk)
                                                    .fontWeight(isActive ? .semibold : .regular)
                                                if host.readonly {
                                                    ViewOnlyPill()
                                                }
                                            }
                                            Text(savedHostSubtitle(host: host, isActive: isActive))
                                                .font(.caption)
                                                .foregroundStyle(Color.nbMuted)
                                        }
                                        Spacer()
                                        if isActive {
                                            Image(systemName: "checkmark.circle.fill")
                                                .foregroundStyle(manager.isConnected ? Color.nbGreen : Color.nbBrown)
                                        }
                                    }
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)

                                Button("Access ▾") {
                                    accessTarget = (host.macId, "Access for \(host.macName)")
                                    showingAccessSheet = true
                                }
                                .buttonStyle(.borderless)
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(Color.nbBrown)

                                Button("Unlink", role: .destructive) {
                                    let wasActive = (host.macId == manager.activeMacId)
                                    manager.unpair(macId: host.macId)
                                    if wasActive {
                                        pairMessage = ""
                                    }
                                }
                                .buttonStyle(.borderless)
                                .font(.caption.weight(.semibold))
                            }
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

                    DisclosureGroup("Enter address manually", isExpanded: $showManual) {
                        TextField("Wi-Fi Address (e.g. http://192.168.1.10:8765)", text: $macUrl)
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
                                pin = ""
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
                    Text("Computers on Same Wi-Fi")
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

    // MARK: - Tab 5: Settings

    private var settingsTab: some View {
        NavigationStack {
            Form {
                if !manager.recentOptions.isEmpty {
                    Section("Recently Used") {
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 8) {
                                ForEach(manager.recentOptions.prefix(6), id: \.self) { label in
                                    Button(label) {
                                        switch label {
                                        case "Default File Access":
                                            accessTarget = (nil, "Default Shared Folders & Files")
                                            showingAccessSheet = true
                                        case "Grant All Permissions":
                                            Task { await manager.requestAllPermissionsUpfrontIfNeeded(force: true) }
                                        case "Check for Updates":
                                            Task { await manager.checkForAppUpdate(userInitiated: true) }
                                        default:
                                            break
                                        }
                                    }
                                    .buttonStyle(.bordered)
                                    .tint(Color.nbBrown)
                                    .font(.caption.weight(.semibold))
                                }
                            }
                            .padding(.vertical, 2)
                        }
                    }
                }

                Section("iPhone Setup & Permissions") {
                    ForEach(["Photos", "Camera", "Notifications", "Files"], id: \.self) { key in
                        HStack {
                            Text(key).foregroundStyle(Color.nbInk)
                            Spacer()
                            Text(manager.permissionStatuses[key] ?? "Unknown")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle((manager.permissionStatuses[key] == "Allowed") ? Color.nbGreen : Color.nbMuted)
                        }
                    }
                    Button {
                        Task { await manager.requestAllPermissionsUpfrontIfNeeded(force: true) }
                    } label: {
                        Label("Grant All Permissions", systemImage: "checkmark.shield")
                            .foregroundStyle(Color.nbBrown)
                    }
                    Button {
                        showingFolderPicker = true
                    } label: {
                        Label("Add Shared Folder (Files App)", systemImage: "folder.badge.plus")
                            .foregroundStyle(Color.nbInk)
                    }
                    Button {
                        accessTarget = (nil, "Default Shared Folders & Files")
                        showingAccessSheet = true
                    } label: {
                        HStack {
                            Label("Default Shared Access ▾", systemImage: "checklist")
                                .foregroundStyle(Color.nbInk)
                            Spacer()
                            Text(manager.storageHandler.getDefaultPolicy().summaryText)
                                .font(.caption)
                                .foregroundStyle(Color.nbMuted)
                        }
                    }
                }

                Section("Device Identity") {
                    TextField("iPhone Display Name", text: $deviceNameDraft)
                        .onAppear { deviceNameDraft = manager.effectiveDeviceName }
                    Button("Save Device Name") {
                        manager.saveCustomDeviceName(deviceNameDraft)
                    }
                    .foregroundStyle(Color.nbBrown)
                    if manager.isPaired {
                        Button("Reconnect Now") {
                            manager.reconnectNow()
                        }
                        .foregroundStyle(Color.nbInk)
                    }
                }

                Section {
                    HStack {
                        Text("Current Version")
                            .foregroundStyle(Color.nbInk)
                        Spacer()
                        Text("v\(manager.currentAppVersion)")
                            .font(.subheadline.monospacedDigit())
                            .foregroundStyle(Color.nbMuted)
                    }

                    if let update = manager.availableUpdate {
                        let isSkipped = manager.skippedUpdateVersion?.caseInsensitiveCompare(update.latestVersion) == .orderedSame
                        VStack(alignment: .leading, spacing: 10) {
                            HStack(spacing: 8) {
                                Image(systemName: "arrow.down.circle.fill")
                                    .foregroundStyle(Color.nbBrown)
                                Text(isSkipped ? "v\(update.latestVersion) Available (Skipped)" : "v\(update.latestVersion) Available")
                                    .font(.subheadline.weight(.semibold))
                                    .foregroundStyle(Color.nbIvory)
                                Spacer()
                            }

                            Text("Install via SideStore / AltStore or view the release page on GitHub.")
                                .font(.caption)
                                .foregroundStyle(Color.nbLinen.opacity(0.85))

                            Button {
                                openSideStoreOrAltStore()
                            } label: {
                                Label("Update via SideStore / AltStore", systemImage: "arrow.triangle.2.circlepath.circle.fill")
                                    .font(.subheadline.weight(.semibold))
                                    .frame(maxWidth: .infinity)
                            }
                            .buttonStyle(.borderedProminent)
                            .tint(Color.nbBrown)

                            if let notesUrl = URL(string: update.releaseNotesUrl) {
                                Button {
                                    openURL(notesUrl)
                                } label: {
                                    Label("Open Release Page", systemImage: "safari")
                                        .font(.subheadline.weight(.medium))
                                        .frame(maxWidth: .infinity)
                                }
                                .buttonStyle(.bordered)
                                .tint(Color.nbIvory)
                            }
                        }
                        .padding(12)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(Color.nbObsidian, in: RoundedRectangle(cornerRadius: 10))
                        .listRowInsets(EdgeInsets(top: 8, leading: 12, bottom: 8, trailing: 12))
                    }

                    Button {
                        altStoreFallbackNotice = nil
                        manager.recordRecentOption("Check for Updates")
                        Task { await manager.checkForAppUpdate(userInitiated: true) }
                    } label: {
                        HStack {
                            Text(manager.checkingUpdate ? "Checking for Updates…" : "Check for Updates")
                                .foregroundStyle(Color.nbBrown)
                            Spacer()
                            if manager.checkingUpdate {
                                ProgressView().controlSize(.small)
                            }
                        }
                    }
                    .disabled(manager.checkingUpdate)

                    if let notice = displayedUpdateNotice {
                        Text(notice)
                            .font(.caption)
                            .foregroundStyle(Color.nbMuted)
                    }
                } header: {
                    Text("App Version & Updates")
                } footer: {
                    Text("SideStore / AltStore source: \(HybridConnectionManager.altStoreSourceUrl)")
                }
            }
            .scrollContentBackground(.hidden)
            .background(Color.nbIvory)
            .navigationTitle("Settings")
            .onAppear { manager.refreshPermissionStatuses() }
        }
    }

    // MARK: - Helpers & Actions

    private var displayedUpdateNotice: String? {
        if let fallback = altStoreFallbackNotice, !fallback.isEmpty {
            return fallback
        }
        guard let msg = manager.updateStatusMessage, !msg.isEmpty else {
            return nil
        }
        if let update = manager.availableUpdate, msg == "Version \(update.latestVersion) is available." {
            return nil
        }
        return msg
    }

    private func openSideStoreOrAltStore() {
        altStoreFallbackNotice = nil
        let sourceUrl = HybridConnectionManager.altStoreSourceUrl
        let encoded = sourceUrl.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? sourceUrl
        guard let altStoreUrl = URL(string: "altstore://source?url=\(encoded)") else {
            manager.copyTextToPasteboard(sourceUrl)
            altStoreFallbackNotice = "SideStore / AltStore source URL copied to clipboard."
            return
        }
        UIApplication.shared.open(altStoreUrl, options: [:]) { opened in
            Task { @MainActor in
                if !opened {
                    manager.copyTextToPasteboard(sourceUrl)
                    altStoreFallbackNotice = "SideStore / AltStore not detected — source URL copied to clipboard."
                }
            }
        }
    }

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
        let ext = (name as NSString).pathExtension.lowercased()
        let isPlayableMedia = NBiOSMediaCore.isMediaFile(name, mime: mime)
        if isPlayableMedia {
            let sha = manager.activeTlsCertSha256
            if let streamUrl = manager.lanFileDownloadURL(vpath: path, download: false) {
                var playlist: [NBiOSMediaEntry] = []
                var startIdx = 0
                for entry in displayedEntries {
                    let eIsDir = (entry["is_dir"] as? Bool) ?? false
                    let eName = (entry["name"] as? String) ?? ""
                    let ePath = (entry["path"] as? String) ?? ""
                    let eMime = (entry["mime"] as? String) ?? ""
                    if eIsDir || !NBiOSMediaCore.isMediaFile(eName, mime: eMime) { continue }
                    guard let eUrl = manager.lanFileDownloadURL(vpath: ePath, download: false) else { continue }
                    if ePath == path { startIdx = playlist.count }
                    let eExt = (eName as NSString).pathExtension.lowercased()
                    playlist.append(NBiOSMediaEntry(
                        url: eUrl,
                        title: eName,
                        fileExtension: eExt,
                        isAudio: NBiOSMediaCore.isAudioFile(eName, mime: eMime),
                        tlsCertSha256: sha
                    ))
                }
                if playlist.isEmpty {
                    playlist = [NBiOSMediaEntry(
                        url: streamUrl,
                        title: name,
                        fileExtension: ext,
                        isAudio: NBiOSMediaCore.isAudioFile(name, mime: mime),
                        tlsCertSha256: sha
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

    private func savedHostSubtitle(host: SavedHost, isActive: Bool) -> String {
        if isActive {
            return manager.isConnected ? "Active · \(manager.transportMode.uppercased())" : "Active · Connecting…"
        }
        if let sha = host.tlsCertSha256, !sha.isEmpty {
            return "Saved · TLS Pinned · Tap to connect"
        }
        return "Saved · Tap to connect"
    }

    private func showClipFeedback(_ message: String) {
        clipFeedback = message
        clipFeedbackTask?.cancel()
        clipFeedbackTask = Task {
            try? await Task.sleep(nanoseconds: 1_800_000_000)
            if !Task.isCancelled {
                clipFeedback = nil
            }
        }
    }

    private func saveClipboardImageToPhotos(_ image: UIImage) {
        PhotoSaveHelper.save(image) { err in
            if let err = err {
                actionError = err.localizedDescription
            } else {
                showClipFeedback("Saved image to Photos")
            }
        }
    }
}

private struct ViewOnlyPill: View {
    var body: some View {
        Text("View Only")
            .font(.caption2.weight(.semibold))
            .foregroundStyle(Color.nbMuted)
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .background(Color.nbIvory, in: Capsule())
            .overlay(Capsule().stroke(Color.nbMuted.opacity(0.35), lineWidth: 1))
    }
}

private final class PhotoSaveHelper: NSObject {
    private static var active: [ObjectIdentifier: PhotoSaveHelper] = [:]
    private let completion: (Error?) -> Void

    private init(completion: @escaping (Error?) -> Void) {
        self.completion = completion
    }

    static func save(_ image: UIImage, completion: @escaping (Error?) -> Void) {
        let helper = PhotoSaveHelper(completion: completion)
        let key = ObjectIdentifier(helper)
        DispatchQueue.main.async {
            active[key] = helper
            UIImageWriteToSavedPhotosAlbum(
                image,
                helper,
                #selector(PhotoSaveHelper.image(_:didFinishSavingWithError:contextInfo:)),
                nil
            )
        }
    }

    @objc func image(_ image: UIImage, didFinishSavingWithError error: Error?, contextInfo: UnsafeRawPointer?) {
        let key = ObjectIdentifier(self)
        DispatchQueue.main.async {
            Self.active.removeValue(forKey: key)
            self.completion(error)
        }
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

private struct IOSAccessControlSheet: View {
    let title: String
    let initialPolicy: IOSAccessPolicy
    let loadChildren: (String) -> [(name: String, path: String, isDir: Bool)]
    let onSave: (IOSAccessPolicy) -> Void
    let onCancel: () -> Void

    @State private var draft: IOSAccessPolicy
    @State private var expanded: Set<String> = []
    @State private var childrenByPath: [String: [(name: String, path: String, isDir: Bool)]] = [:]

    init(
        title: String,
        initialPolicy: IOSAccessPolicy,
        loadChildren: @escaping (String) -> [(name: String, path: String, isDir: Bool)],
        onSave: @escaping (IOSAccessPolicy) -> Void,
        onCancel: @escaping () -> Void
    ) {
        self.title = title
        self.initialPolicy = initialPolicy
        self.loadChildren = loadChildren
        self.onSave = onSave
        self.onCancel = onCancel
        _draft = State(initialValue: initialPolicy)
    }

    private var rootEntries: [(name: String, path: String, isDir: Bool)] {
        loadChildren("")
    }

    private var flatRows: [(item: (name: String, path: String, isDir: Bool), depth: Int, isRoot: Bool)] {
        var rows: [((name: String, path: String, isDir: Bool), Int, Bool)] = []
        func appendKids(_ parent: String, depth: Int) {
            for kid in (childrenByPath[parent] ?? []) {
                rows.append((kid, depth, false))
                if kid.isDir && expanded.contains(kid.path) {
                    appendKids(kid.path, depth: depth + 1)
                }
            }
        }
        for r in rootEntries {
            rows.append((r, 0, true))
            if r.isDir && expanded.contains(r.path) {
                appendKids(r.path, depth: 1)
            }
        }
        return rows
    }

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Picker("Permission", selection: $draft.readonly) {
                        Text("View Only").tag(true)
                        Text("Full Access").tag(false)
                    }
                    .pickerStyle(.segmented)
                    HStack(spacing: 12) {
                        Button("Allow All") {
                            draft = IOSAccessPolicy(allowedRoots: nil, allowedPaths: nil, deniedPaths: [], readonly: draft.readonly)
                        }
                        .buttonStyle(.bordered)
                        .tint(Color.nbInk)
                        Button("Block All") {
                            draft = IOSAccessPolicy(allowedRoots: [], allowedPaths: [], deniedPaths: [], readonly: draft.readonly)
                        }
                        .buttonStyle(.bordered)
                        .tint(.red)
                    }
                }
                Section("Folders & Files") {
                    let allRootIds = rootEntries.map { $0.path }
                    ForEach(Array(flatRows.enumerated()), id: \.offset) { _, row in
                        let allowed = draft.isPathAllowed(row.item.path)
                        let partial = row.item.isDir && allowed && draft.hasDeniedDescendant(under: row.item.path)
                        HStack(spacing: 8) {
                            Spacer().frame(width: CGFloat(row.depth) * 14)
                            if row.item.isDir {
                                Button {
                                    if expanded.contains(row.item.path) {
                                        expanded.remove(row.item.path)
                                    } else {
                                        if childrenByPath[row.item.path] == nil {
                                            childrenByPath[row.item.path] = loadChildren(row.item.path)
                                        }
                                        expanded.insert(row.item.path)
                                    }
                                } label: {
                                    Image(systemName: expanded.contains(row.item.path) ? "chevron.down" : "chevron.right")
                                        .font(.caption.weight(.bold))
                                        .foregroundStyle(Color.nbMuted)
                                        .frame(width: 18)
                                }
                                .buttonStyle(.plain)
                            } else {
                                Spacer().frame(width: 18)
                            }
                            Button {
                                draft = draft.toggle(vpath: row.item.path, isRoot: row.isRoot, allRootIds: allRootIds)
                            } label: {
                                Image(systemName: partial ? "minus.square.fill" : (allowed ? "checkmark.square.fill" : "square"))
                                    .foregroundStyle(partial || allowed ? Color.nbBrown : Color.nbMuted)
                            }
                            .buttonStyle(.plain)
                            Text(row.item.name)
                                .font(row.isRoot ? .body.weight(.semibold) : .body)
                                .foregroundStyle(allowed ? Color.nbInk : Color.nbMuted)
                                .lineLimit(1)
                        }
                    }
                }
            }
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { onCancel() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") { onSave(draft) }
                        .fontWeight(.semibold)
                }
            }
        }
    }
}
