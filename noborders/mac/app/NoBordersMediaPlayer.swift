import AppKit
import SwiftUI
import UniformTypeIdentifiers

// MARK: - SwiftUI Media Player View

struct NoBordersMediaPlayerView: View {
    @ObservedObject var vm: NBMediaPlayerViewModel
    @ObservedObject var client: NoBordersHubClient
    let onOpenFile: () -> Void

    var body: some View {
        ZStack {
            NBTheme.obsidian.ignoresSafeArea()

            if let item = vm.currentItem {
                if item.isAudio {
                    audioStage(item)
                } else {
                    NBAVPlayerLayerView(player: vm.player, aspectMode: vm.aspectMode)
                        .ignoresSafeArea()
                        .contentShape(Rectangle())
                        .onTapGesture(count: 2) {
                            vm.toggleFullscreen()
                        }
                        .onTapGesture(count: 1) {
                            if vm.isLocked {
                                vm.revealHudTemporarily()
                            } else {
                                vm.hudVisible.toggle()
                                if vm.hudVisible { vm.revealHudTemporarily() }
                            }
                        }
                }
            } else {
                emptyStage
            }

            if let subText = vm.activeSubtitleText, !subText.isEmpty {
                VStack {
                    Spacer()
                    Text(subText)
                        .font(.system(size: 18, weight: .semibold))
                        .foregroundStyle(Color.white)
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 6)
                        .background(Color.black.opacity(0.68))
                        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                        .padding(.horizontal, 40)
                        .padding(.bottom, vm.hudVisible ? 116 : 36)
                }
                .allowsHitTesting(false)
            }

            if vm.isBuffering && vm.currentItem != nil && vm.errorMessage == nil {
                ProgressView()
                    .controlSize(.large)
                    .tint(NBTheme.brownLight)
                    .padding(18)
                    .background(Color.black.opacity(0.5))
                    .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
            }

            if let err = vm.errorMessage {
                VStack(spacing: 12) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.system(size: 30))
                        .foregroundStyle(NBTheme.brownLight)
                    Text("Cannot Play Media")
                        .font(.system(size: 15, weight: .bold))
                        .foregroundStyle(Color.white)
                    Text(err)
                        .font(.system(size: 12.5))
                        .foregroundStyle(Color.white.opacity(0.75))
                        .multilineTextAlignment(.center)
                        .frame(maxWidth: 420)
                    HStack(spacing: 10) {
                        CompactActionButton("Open Another File…", variant: .brown, compact: true, action: onOpenFile)
                        if let ext = NBMediaPlayerViewModel.installedExternalPlayer(), vm.currentItem != nil {
                            CompactActionButton("Open in \(ext.name)", variant: .subtleDark, compact: true) {
                                vm.openCurrentInExternalPlayer()
                            }
                        } else if let item = vm.currentItem, item.url.isFileURL {
                            CompactActionButton("Open Externally", variant: .subtleDark, compact: true) {
                                NSWorkspace.shared.open(item.url)
                            }
                        }
                    }
                }
                .padding(22)
                .background(NBTheme.charcoal.opacity(0.95))
                .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).stroke(NBTheme.brown.opacity(0.6), lineWidth: 1))
            }

            if let banner = vm.infoBanner {
                VStack {
                    Text(banner)
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(Color.white)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 7)
                        .background(Color.black.opacity(0.72))
                        .clipShape(Capsule())
                        .overlay(Capsule().stroke(NBTheme.brownLight.opacity(0.45), lineWidth: 1))
                        .padding(.top, 64)
                    Spacer()
                }
                .allowsHitTesting(false)
            }

            if vm.hudVisible || vm.currentItem == nil {
                NBMediaHudOverlay(
                    vm: vm,
                    onOpenFile: onOpenFile,
                    onReloadLibrary: { path in
                        Task { await reloadLibrary(path: path) }
                    }
                )
            }

            if vm.activeSheet != .none {
                NBMediaOverlaySheetCard(vm: vm)
            }

            if vm.showLibraryDrawer {
                HStack {
                    Spacer()
                    NBMediaLibraryDrawer(
                        vm: vm,
                        client: client,
                        onReloadLibrary: { path in
                            Task { await reloadLibrary(path: path) }
                        },
                        onPlayRemoteEntry: { entry in
                            playRemoteEntry(entry)
                        }
                    )
                    .frame(width: 310)
                    .transition(.move(edge: .trailing))
                }
            }

            if vm.isDropTarget {
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .stroke(NBTheme.brownLight, style: StrokeStyle(lineWidth: 3, dash: [8, 6]))
                    .background(NBTheme.brown.opacity(0.18))
                    .overlay(
                        VStack(spacing: 8) {
                            Image(systemName: "play.rectangle.on.rectangle.fill")
                                .font(.system(size: 36))
                                .foregroundStyle(NBTheme.brownLight)
                            Text("Drop video, audio, or subtitle (.srt/.vtt)")
                                .font(.system(size: 15, weight: .bold))
                                .foregroundStyle(Color.white)
                        }
                    )
                    .padding(16)
                    .allowsHitTesting(false)
            }
        }
        .frame(minWidth: 720, minHeight: 460)
        .onDrop(of: [.fileURL], isTargeted: $vm.isDropTarget) { providers in
            handleDrop(providers)
        }
        .onAppear {
            vm.hubClient = client
            installEventMonitors()
        }
        .onDisappear {
            removeEventMonitors()
        }
    }

    private var emptyStage: some View {
        VStack(spacing: 16) {
            ZStack {
                Circle()
                    .fill(NBTheme.brown.opacity(0.18))
                    .frame(width: 84, height: 84)
                Image(systemName: "play.fill")
                    .font(.system(size: 32, weight: .bold))
                    .foregroundStyle(NBTheme.brownLight)
                    .offset(x: 3)
            }
            Text("NoBorders Media Player")
                .font(.system(size: 20, weight: .bold))
                .foregroundStyle(Color.white)
            Text("Drop any video, audio, or subtitle file here — or stream straight from your connected phone or shared Mac folders.")
                .font(.system(size: 13))
                .foregroundStyle(Color.white.opacity(0.65))
                .multilineTextAlignment(.center)
                .frame(maxWidth: 420)
            HStack(spacing: 10) {
                CompactActionButton(variant: .brown, compact: false, action: onOpenFile) {
                    Label("Open File…", systemImage: "folder.fill")
                }

                CompactActionButton(variant: .subtleDark, compact: false) {
                    vm.showLibraryDrawer = true
                    Task { await reloadLibrary(path: "") }
                } label: {
                    Label("Browse Phone / Mac", systemImage: "iphone.gen3")
                }
            }
        }
        .padding(32)
    }

    private func audioStage(_ item: NBMediaItem) -> some View {
        let ext = NBMediaPlayerCore.fileExtension(of: item.title).uppercased()
        return VStack(spacing: 18) {
            ZStack {
                Circle()
                    .fill(NBTheme.brown.opacity(vm.isPlaying ? 0.24 : 0.14))
                    .frame(width: 146, height: 146)
                Circle()
                    .stroke(NBTheme.brownLight.opacity(vm.isPlaying ? 0.65 : 0.25), lineWidth: 2)
                    .frame(width: 122, height: 122)
                Image(systemName: "music.note")
                    .font(.system(size: 46, weight: .semibold))
                    .foregroundStyle(NBTheme.brownLight)
            }
            VStack(spacing: 6) {
                Text(item.title)
                    .font(.system(size: 20, weight: .bold))
                    .foregroundStyle(Color.white)
                    .lineLimit(2)
                    .multilineTextAlignment(.center)
                    .frame(maxWidth: 480)
                HStack(spacing: 8) {
                    if !ext.isEmpty {
                        NBBadgePill(ext, fg: NBTheme.brownLight, bg: NBTheme.charcoal, border: NBTheme.brown.opacity(0.6))
                    }
                    NBBadgePill(item.sourceLabel, fg: Color.white.opacity(0.8), bg: Color.white.opacity(0.1))
                    if vm.queue.count > 1 {
                        NBBadgePill("\(vm.currentIndex + 1) / \(vm.queue.count)", fg: Color.white.opacity(0.8), bg: Color.white.opacity(0.1))
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(
            RadialGradient(
                colors: [Color(red: 62 / 255, green: 38 / 255, blue: 22 / 255), NBTheme.obsidian],
                center: .center,
                startRadius: 40,
                endRadius: 440
            )
        )
        .contentShape(Rectangle())
        .onTapGesture { vm.hudVisible.toggle(); if vm.hudVisible { vm.revealHudTemporarily() } }
    }

    private func reloadLibrary(path: String) async {
        vm.libraryLoading = true
        defer { vm.libraryLoading = false }
        let isPeer = vm.librarySource.hasPrefix("peer:")
        let peerId = isPeer ? String(vm.librarySource.dropFirst(5)) : nil
        let side = isPeer ? "peer" : "mac"
        let raw = await client.listRemoteEntries(side: side, peerId: peerId, path: path)
        let mapped: [NBRemoteEntryItem] = raw.compactMap { dict in
            guard let name = dict["name"] as? String,
                  let ePath = dict["path"] as? String else { return nil }
            let isDir = (dict["is_dir"] as? Bool) ?? false
            let mime = (dict["mime"] as? String) ?? ""
            let size = (dict["size"] as? NSNumber)?.int64Value ?? 0
            if !isDir && !NBMediaPlayerCore.isMediaFile(name, mime: mime) {
                return nil
            }
            return NBRemoteEntryItem(side: side, peerId: peerId, name: name, path: ePath, isDir: isDir, mime: mime, size: size)
        }
        vm.libraryEntries = mapped
    }

    private func playRemoteEntry(_ entry: NBRemoteEntryItem) {
        let playable = vm.libraryEntries.filter { !$0.isDir }
        let label = entry.side == "peer" ? (client.peers.first(where: { $0.peerId == entry.peerId })?.name ?? "Phone") : client.macName
        var items: [NBMediaItem] = []
        var targetIdx = 0
        for p in playable {
            let isMkv = NBMediaPlayerCore.fileExtension(of: p.name) == "mkv"
            let encoded = p.path.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? p.path
            let placeholderURL = URL(string: "noborders://remote/\(p.side)/\(encoded)") ?? URL(fileURLWithPath: "/")
            if p.id == entry.id { targetIdx = items.count }
            items.append(NBMediaItem(
                id: p.id,
                title: p.name,
                url: placeholderURL,
                directURL: nil,
                fallbackURL: nil,
                isAudio: NBMediaPlayerCore.isAudioFile(p.name, mime: p.mime),
                sourceLabel: label,
                fileSizeBytes: p.size > 0 ? p.size : nil,
                remoteSide: p.side,
                remotePeerId: p.peerId,
                remotePath: p.path,
                isMkv: isMkv
            ))
        }
        if !items.isEmpty {
            vm.hubClient = client
            vm.loadQueue(items, startIndex: targetIdx)
        }
    }

    private func handleDrop(_ providers: [NSItemProvider]) -> Bool {
        let group = DispatchGroup()
        var urls: [URL] = []
        let lock = NSLock()
        for p in providers {
            group.enter()
            p.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                defer { group.leave() }
                if let data = item as? Data, let url = URL(dataRepresentation: data, relativeTo: nil) {
                    lock.lock(); urls.append(url); lock.unlock()
                } else if let url = item as? URL {
                    lock.lock(); urls.append(url); lock.unlock()
                }
            }
        }
        group.notify(queue: .main) {
            if !urls.isEmpty {
                vm.openLocalFiles(urls)
            }
        }
        return true
    }

    private func installEventMonitors() {
        vm.keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            guard let playerWin = vm.window, event.window === playerWin else { return event }
            if let responder = playerWin.firstResponder, responder is NSTextView {
                return event
            }
            let shift = event.modifierFlags.contains(.shift)
            let cmd = event.modifierFlags.contains(.command)
            if cmd && event.charactersIgnoringModifiers?.lowercased() == "o" {
                onOpenFile()
                return nil
            }
            switch event.keyCode {
            case 49: // Space
                if !vm.isLocked { vm.togglePlayPause() }
                return nil
            case 123: // Left arrow
                if !vm.isLocked { vm.seekRelative(deltaMs: shift ? -30_000 : -10_000) }
                return nil
            case 124: // Right arrow
                if !vm.isLocked { vm.seekRelative(deltaMs: shift ? 30_000 : 10_000) }
                return nil
            case 126: // Up arrow
                if !vm.isLocked { vm.adjustVolume(delta: 0.05) }
                return nil
            case 125: // Down arrow
                if !vm.isLocked { vm.adjustVolume(delta: -0.05) }
                return nil
            case 53: // Esc
                if vm.activeSheet != .none { vm.activeSheet = .none; return nil }
                if vm.showLibraryDrawer { vm.showLibraryDrawer = false; return nil }
                return event
            default:
                break
            }
            switch event.charactersIgnoringModifiers?.lowercased() {
            case "m": if !vm.isLocked { vm.toggleMute(); return nil }
            case "f": if !vm.isLocked { vm.toggleFullscreen(); return nil }
            case "l": vm.toggleLock(); return nil
            case "a": if !vm.isLocked { vm.cycleAspectMode(); return nil }
            case "i": if !vm.isLocked { vm.activeSheet = vm.activeSheet == .stats ? .none : .stats; return nil }
            case "[": if !vm.isLocked { vm.stepPlaybackRate(delta: -0.25); return nil }
            case "]": if !vm.isLocked { vm.stepPlaybackRate(delta: 0.25); return nil }
            default: break
            }
            return event
        }
        vm.mouseMonitor = NSEvent.addLocalMonitorForEvents(matching: .mouseMoved) { event in
            if let playerWin = vm.window, event.window === playerWin {
                vm.revealHudTemporarily()
            }
            return event
        }
    }

    private func removeEventMonitors() {
        if let keyMonitor = vm.keyMonitor { NSEvent.removeMonitor(keyMonitor); vm.keyMonitor = nil }
        if let mouseMonitor = vm.mouseMonitor { NSEvent.removeMonitor(mouseMonitor); vm.mouseMonitor = nil }
    }
}

// MARK: - Window Controller

@MainActor
final class NoBordersMediaPlayerWindowController: NSObject, NSWindowDelegate {
    private let vm = NBMediaPlayerViewModel()
    private unowned let client: NoBordersHubClient
    private var window: NSWindow?

    init(client: NoBordersHubClient) {
        self.client = client
        super.init()
        self.vm.hubClient = client
    }

    func show() {
        if window == nil {
            let root = NoBordersMediaPlayerView(vm: vm, client: client) { [weak self] in
                self?.promptOpenFiles()
            }
            let win = NSWindow(
                contentRect: NSRect(x: 0, y: 0, width: 920, height: 560),
                styleMask: [.titled, .closable, .miniaturizable, .resizable],
                backing: .buffered,
                defer: false
            )
            win.title = "NoBorders Media Player"
            win.minSize = NSSize(width: 720, height: 460)
            win.backgroundColor = NSColor(red: 17 / 255, green: 15 / 255, blue: 13 / 255, alpha: 1)
            win.isReleasedWhenClosed = false
            win.acceptsMouseMovedEvents = true
            win.delegate = self
            win.contentView = NSHostingView(rootView: root)
            win.center()
            vm.window = win
            window = win
        }
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func promptOpenFiles() {
        show()
        let panel = NSOpenPanel()
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = true
        panel.prompt = "Play"
        var types: [UTType] = [.movie, .video, .audio, .mpeg4Movie, .quickTimeMovie, .mp3]
        for ext in ["mkv", "webm", "flac", "ogg", "opus", "srt", "vtt"] {
            if let ut = UTType(filenameExtension: ext) { types.append(ut) }
        }
        panel.allowedContentTypes = types
        if panel.runModal() == .OK && !panel.urls.isEmpty {
            vm.openLocalFiles(panel.urls)
        }
    }

    func windowWillClose(_ notification: Notification) {
        vm.cleanup()
    }
}
