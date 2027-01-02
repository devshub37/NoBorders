import AppKit
import AVFoundation
import Combine
import CoreMedia
import CryptoKit
import Foundation
import UniformTypeIdentifiers

// MARK: - Pure Media Logic (shared VLC-aligned formulas)

enum NBMediaPlayerCore {
    static let minSpeed: Float = 0.25
    static let maxSpeed: Float = 8.0
    static let delayStepUs: Int64 = 50_000
    static let resumeMinMs: Int64 = 5_000
    static let resumeEndMarginMs: Int64 = 5_000

    static let videoExtensions: Set<String> = [
        "mp4", "mov", "m4v", "webm", "mkv", "avi", "3gp", "wmv", "flv", "ts", "mts", "m2ts", "ogv"
    ]
    static let audioExtensions: Set<String> = [
        "mp3", "m4a", "aac", "wav", "flac", "ogg", "opus", "amr", "3ga", "wma", "aiff", "caf", "alac"
    ]
    static let subtitleExtensions: Set<String> = ["srt", "vtt"]

    static func fileExtension(of name: String) -> String {
        (name as NSString).pathExtension.lowercased()
    }

    static func isAudioFile(_ name: String, mime: String = "") -> Bool {
        if mime.lowercased().hasPrefix("audio/") { return true }
        return audioExtensions.contains(fileExtension(of: name))
    }

    static func isVideoFile(_ name: String, mime: String = "") -> Bool {
        if mime.lowercased().hasPrefix("video/") { return true }
        return videoExtensions.contains(fileExtension(of: name))
    }

    static func isMediaFile(_ name: String, mime: String = "") -> Bool {
        isVideoFile(name, mime: mime) || isAudioFile(name, mime: mime)
    }

    static func isSubtitleFile(_ name: String) -> Bool {
        subtitleExtensions.contains(fileExtension(of: name))
    }

    static func millisToString(_ millis: Int64, text: Bool = false) -> String {
        let negative = millis < 0
        var value = abs(millis) / 1000
        let sec = Int(value % 60)
        value /= 60
        let min = Int(value % 60)
        value /= 60
        let hours = Int(value)
        let prefix = negative ? "-" : ""
        if text {
            if hours > 0 { return "\(prefix)\(hours)h\(min)min" }
            if min > 0 { return "\(prefix)\(min)min" }
            return "\(prefix)\(sec)s"
        }
        if hours > 0 {
            return String(format: "%@%d:%02d:%02d", prefix, hours, min, sec)
        }
        return String(format: "%@%02d:%02d", prefix, min, sec)
    }

    static func formatLengthDisplay(timeMs: Int64, lengthMs: Int64, showRemaining: Bool) -> String {
        guard lengthMs > 0 else { return "--:--" }
        if showRemaining {
            let rem = max(0, lengthMs - timeMs)
            return "-\(millisToString(rem))"
        }
        return millisToString(lengthMs)
    }

    static func speedProgressToRate(_ progress: Int) -> Float {
        let p = Swift.max(0, Swift.min(200, progress))
        let coef = p < 100 ? 4.0 : 8.0
        let raw = Float(pow(coef, Double(p) / 100.0 - 1.0))
        return Swift.max(minSpeed, Swift.min(maxSpeed, raw))
    }

    static func rateToSpeedProgress(_ rate: Float) -> Int {
        let clamped = Double(Swift.max(minSpeed, Swift.min(maxSpeed, rate)))
        let coef = clamped < 1.0 ? 4.0 : 8.0
        let progress = 100.0 * (1.0 + log(clamped) / log(coef))
        return Swift.max(0, Swift.min(200, Int(progress.rounded())))
    }

    static func formatRateString(_ rate: Float) -> String {
        var formatted = String(format: "%.2f", rate)
        while formatted.contains(".") && (formatted.hasSuffix("0") || formatted.hasSuffix(".")) {
            formatted.removeLast()
        }
        return "\(formatted)x"
    }

    static func computeDelayStepUs(currentDelayUs: Int64, deltaUs: Int64) -> Int64 {
        guard deltaUs != 0 else { return currentDelayUs }
        if deltaUs == -1 {
            let res = currentDelayUs.addingReportingOverflow(-1)
            return res.overflow ? Int64.min : res.partialValue
        }
        let rem = currentDelayUs % deltaUs
        let step: Int64
        if rem == 0 {
            step = deltaUs
        } else if (rem > 0) == (deltaUs > 0) {
            step = deltaUs - rem
        } else {
            let res = currentDelayUs.subtractingReportingOverflow(rem)
            return res.overflow ? (currentDelayUs < 0 ? Int64.min : Int64.max) : res.partialValue
        }
        let res = currentDelayUs.addingReportingOverflow(step)
        if res.overflow {
            return step < 0 ? Int64.min : Int64.max
        }
        return res.partialValue
    }

    static func resumeKey(for keySource: String) -> String {
        let digest = SHA256.hash(data: Data(keySource.utf8))
        let hex = digest.map { String(format: "%02x", $0) }.joined()
        return "nb.player.resume." + hex
    }

    static func shouldResumeFromPosition(savedMs: Int64, durationMs: Int64) -> Bool {
        if savedMs < resumeMinMs { return false }
        if durationMs > 0 && savedMs >= durationMs - resumeEndMarginMs { return false }
        return true
    }

    static func formatBytes(_ bytes: Int64) -> String {
        guard bytes > 0 else { return "0 B" }
        let units = ["B", "KB", "MB", "GB", "TB"]
        var v = Double(bytes)
        var idx = 0
        while v >= 1024.0 && idx < units.count - 1 {
            v /= 1024.0
            idx += 1
        }
        if idx == 0 { return "\(bytes) B" }
        return String(format: "%.1f %@", v, units[idx])
    }

    static func formatBitrate(bps: Double) -> String {
        let safe = Swift.max(0, bps)
        if safe >= 1_000_000 {
            return String(format: "%.2f Mbps", safe / 1_000_000)
        }
        if safe >= 1_000 {
            return String(format: "%.0f kbps", safe / 1_000)
        }
        return String(format: "%.0f bps", safe)
    }

    static func parseJumpToTimeMs(hours: String, minutes: String, seconds: String) -> Int64? {
        let hStr = hours.trimmingCharacters(in: .whitespacesAndNewlines)
        let mStr = minutes.trimmingCharacters(in: .whitespacesAndNewlines)
        let sStr = seconds.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let h = Int64(hStr.isEmpty ? "0" : hStr),
              let m = Int64(mStr.isEmpty ? "0" : mStr),
              let s = Int64(sStr.isEmpty ? "0" : sStr),
              h >= 0, m >= 0, s >= 0 else {
            return nil
        }
        return (h * 3600 + m * 60 + s) * 1000
    }

    static func parseSubtitles(_ raw: String) -> [NBSubtitleCue] {
        let normalized = raw
            .replacingOccurrences(of: "\u{FEFF}", with: "")
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
        let blocks = normalized.components(separatedBy: "\n\n")
        var cues: [NBSubtitleCue] = []
        for block in blocks {
            let lines = block
                .split(separator: "\n", omittingEmptySubsequences: false)
                .map { String($0).trimmingCharacters(in: .whitespaces) }
            guard let timingIdx = lines.firstIndex(where: { $0.contains("-->") }) else { continue }
            let timingParts = lines[timingIdx].components(separatedBy: "-->")
            guard timingParts.count >= 2,
                  let startMs = parseTimestampMs(timingParts[0]),
                  let endMs = parseTimestampMs(timingParts[1].trimmingCharacters(in: .whitespaces).components(separatedBy: " ").first ?? timingParts[1]) else {
                continue
            }
            let textLines = lines[(timingIdx + 1)...].filter { !$0.isEmpty }
            guard !textLines.isEmpty else { continue }
            let cleaned = stripBasicTags(textLines.joined(separator: "\n"))
            if !cleaned.isEmpty && endMs > startMs {
                cues.append(NBSubtitleCue(startMs: startMs, endMs: endMs, text: cleaned))
            }
        }
        return cues.sorted { $0.startMs < $1.startMs }
    }

    private static func parseTimestampMs(_ raw: String) -> Int64? {
        let cleaned = raw
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .replacingOccurrences(of: ",", with: ".")
        let pieces = cleaned.components(separatedBy: ":")
        guard pieces.count == 2 || pieces.count == 3 else { return nil }
        let secPart = pieces.last!.components(separatedBy: ".")
        guard let sec = Int64(secPart[0]) else { return nil }
        let msRaw = secPart.count > 1 ? secPart[1].padding(toLength: 3, withPad: "0", startingAt: 0) : "0"
        let ms = Int64(msRaw.prefix(3)) ?? 0
        if pieces.count == 3 {
            guard let hr = Int64(pieces[0]), let min = Int64(pieces[1]) else { return nil }
            return (hr * 3600 + min * 60 + sec) * 1000 + ms
        } else {
            guard let min = Int64(pieces[0]) else { return nil }
            return (min * 60 + sec) * 1000 + ms
        }
    }

    private static func stripBasicTags(_ text: String) -> String {
        text.replacingOccurrences(of: "<[^>]+>", with: "", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func activeCue(in cues: [NBSubtitleCue], atMs positionMs: Int64, delayUs: Int64) -> NBSubtitleCue? {
        let shifted = positionMs - (delayUs / 1000)
        for cue in cues {
            if shifted >= cue.startMs && shifted <= cue.endMs {
                return cue
            }
            if cue.startMs > shifted {
                break
            }
        }
        return nil
    }
}

struct NBSubtitleCue: Equatable {
    let startMs: Int64
    let endMs: Int64
    let text: String
}

struct NBAbRepeatState: Equatable {
    var active: Bool = false
    var startMs: Int64 = -1
    var stopMs: Int64 = -1

    mutating func setNextMarker(currentTimeMs: Int64) {
        let t = max(0, currentTimeMs)
        if !active {
            active = true
            startMs = t
            stopMs = -1
        } else if startMs < 0 {
            startMs = t
            stopMs = -1
        } else if stopMs < 0 {
            if t > startMs {
                stopMs = t
            } else {
                stopMs = startMs
                startMs = t
            }
        } else {
            active = false
            startMs = -1
            stopMs = -1
        }
    }

    mutating func reset() {
        active = false
        startMs = -1
        stopMs = -1
    }

    func shouldLoopToStart(positionMs: Int64) -> Bool {
        active && startMs >= 0 && stopMs > startMs && positionMs >= stopMs
    }
}

enum NBMediaAspectMode: String, CaseIterable, Identifiable {
    case fit = "Fit"
    case fill = "Fill"
    case stretch = "Stretch"
    case ratio16x9 = "16:9"
    case ratio4x3 = "4:3"
    case ratio239x1 = "2.39:1"

    var id: String { rawValue }

    var videoGravity: AVLayerVideoGravity {
        switch self {
        case .fit, .ratio16x9, .ratio4x3, .ratio239x1: return .resizeAspect
        case .fill: return .resizeAspectFill
        case .stretch: return .resize
        }
    }

    var fixedAspectRatio: CGFloat? {
        switch self {
        case .ratio16x9: return 16.0 / 9.0
        case .ratio4x3: return 4.0 / 3.0
        case .ratio239x1: return 2.39
        default: return nil
        }
    }

    func next() -> NBMediaAspectMode {
        let all = Self.allCases
        guard let idx = all.firstIndex(of: self) else { return .fit }
        return all[(idx + 1) % all.count]
    }
}

enum NBMediaOverlaySheet: Equatable {
    case none
    case options
    case tracks
    case speed
    case resize
    case jumpToTime
    case sleepTimer
    case chapters
    case stats
}

struct NBMediaItem: Identifiable, Equatable {
    let id: String
    let title: String
    let url: URL
    let directURL: URL?
    let fallbackURL: URL?
    let isAudio: Bool
    let sourceLabel: String
    let fileSizeBytes: Int64?
    let remoteSide: String?
    let remotePeerId: String?
    let remotePath: String?
    let isMkv: Bool

    var isRemote: Bool {
        remoteSide != nil && remotePath != nil
    }

    init(
        id: String? = nil,
        title: String,
        url: URL,
        directURL: URL? = nil,
        fallbackURL: URL? = nil,
        isAudio: Bool? = nil,
        sourceLabel: String = "Local",
        fileSizeBytes: Int64? = nil,
        remoteSide: String? = nil,
        remotePeerId: String? = nil,
        remotePath: String? = nil,
        isMkv: Bool = false
    ) {
        self.id = id ?? url.absoluteString
        self.title = title
        self.url = url
        self.directURL = directURL
        self.fallbackURL = fallbackURL
        self.isAudio = isAudio ?? NBMediaPlayerCore.isAudioFile(title)
        self.sourceLabel = sourceLabel
        self.fileSizeBytes = fileSizeBytes
        self.remoteSide = remoteSide
        self.remotePeerId = remotePeerId
        self.remotePath = remotePath
        self.isMkv = isMkv
    }
}

struct NBMediaTrackOption: Identifiable, Equatable {
    let id: String
    let title: String
    let option: AVMediaSelectionOption?
}

struct NBMediaChapter: Identifiable, Equatable {
    let id: Int
    let title: String
    let startMs: Int64
}

struct NBMediaStats: Equatable {
    var resolution: String = "—"
    var frameRate: String = "—"
    var videoCodec: String = "—"
    var audioCodec: String = "—"
    var bitrate: String = "—"
    var buffered: String = "0s"
    var droppedFrames: Int = 0
    var fileSize: String = "—"
    var source: String = "—"
}

struct NBRemoteEntryItem: Identifiable, Equatable {
    var id: String { "\(side):\(peerId ?? ""):\(path)" }
    let side: String
    let peerId: String?
    let name: String
    let path: String
    let isDir: Bool
    let mime: String
    let size: Int64
}

// MARK: - View Model

@MainActor
final class NBMediaPlayerViewModel: ObservableObject {
    @Published var queue: [NBMediaItem] = []
    @Published var currentIndex: Int = -1
    @Published var isPlaying: Bool = false
    @Published var isBuffering: Bool = false
    @Published var isEnded: Bool = false
    @Published var positionMs: Int64 = 0
    @Published var durationMs: Int64 = 0
    @Published var bufferedMs: Int64 = 0
    @Published var volume: Float = 1.0
    @Published var isMuted: Bool = false
    @Published var playbackRate: Float = 1.0
    @Published var showRemaining: Bool = false
    @Published var repeatOne: Bool = false
    @Published var aspectMode: NBMediaAspectMode = .fit
    @Published var abRepeat: NBAbRepeatState = NBAbRepeatState()
    @Published var isLocked: Bool = false
    @Published var hudVisible: Bool = true
    @Published var activeSheet: NBMediaOverlaySheet = .none
    @Published var showLibraryDrawer: Bool = false
    @Published var alwaysOnTop: Bool = false
    @Published var errorMessage: String? = nil
    @Published var infoBanner: String? = nil

    @Published var audioTracks: [NBMediaTrackOption] = []
    @Published var selectedAudioTrackId: String = "default"
    @Published var subtitleTracks: [NBMediaTrackOption] = []
    @Published var selectedSubtitleTrackId: String = "off"
    @Published var externalSubtitleCues: [NBSubtitleCue] = []
    @Published var externalSubtitleName: String? = nil
    @Published var activeSubtitleText: String? = nil
    @Published var subDelayUs: Int64 = 0

    @Published var chapters: [NBMediaChapter] = []
    @Published var stats: NBMediaStats = NBMediaStats()

    @Published var sleepEndAt: Date? = nil
    @Published var sleepStopAtEnd: Bool = false
    @Published var sleepRemainingText: String? = nil

    // UI state (stored in ObservableObject to avoid @State macro plugin dependency on CommandLineTools)
    @Published var scrubFraction: Double = 0
    @Published var isScrubbing: Bool = false
    @Published var isDropTarget: Bool = false
    @Published var librarySource: String = "mac"
    @Published var libraryPath: String = ""
    @Published var libraryEntries: [NBRemoteEntryItem] = []
    @Published var libraryLoading: Bool = false
    @Published var jumpHours: String = "0"
    @Published var jumpMinutes: String = "0"
    @Published var jumpSeconds: String = "0"
    @Published var customSleepMins: String = "20"

    let player = AVPlayer()
    weak var window: NSWindow?
    weak var hubClient: NoBordersHubClient?
    var onOpenFileRequested: (() -> Void)?
    var keyMonitor: Any?
    var mouseMonitor: Any?
    private var audibleGroup: AVMediaSelectionGroup?
    private var legibleGroup: AVMediaSelectionGroup?
    private var timeObserver: Any?
    private var itemStatusCancellable: AnyCancellable?
    private var endObserver: NSObjectProtocol?
    private var hudHideTask: Task<Void, Never>?
    private var bannerHideTask: Task<Void, Never>?
    private var sleepTimerTask: Task<Void, Never>?
    private var playbackPrepTask: Task<Void, Never>?
    private var metadataLoadTask: Task<Void, Never>?
    private var loadGeneration: UInt64 = 0
    private var lastSavedPosSec: Int64 = -1
    private var usedFallbackURL: Bool = false
    private var didRefreshTokenForCurrentItem: Bool = false

    static func installedExternalPlayer() -> (name: String, appURL: URL)? {
        let candidates: [(String, String)] = [
            ("VLC", "/Applications/VLC.app"),
            ("IINA", "/Applications/IINA.app"),
            ("Elmedia", "/Applications/Elmedia Video Player.app"),
        ]
        for (name, path) in candidates {
            if FileManager.default.fileExists(atPath: path) {
                return (name, URL(fileURLWithPath: path))
            }
        }
        return nil
    }

    func openCurrentInExternalPlayer() {
        guard let item = currentItem else { return }
        if item.isRemote {
            Task { @MainActor [weak self] in
                guard let self else { return }
                if let resolved = await self.resolveRemoteItemURLs(for: item) {
                    self.launchExternalPlayer(with: resolved.directURL ?? resolved.url)
                } else if item.url.scheme == "http" || item.url.scheme == "https" {
                    self.launchExternalPlayer(with: item.directURL ?? item.url)
                } else {
                    self.showBanner("Could not authorize remote stream")
                }
            }
            return
        }
        launchExternalPlayer(with: item.directURL ?? item.url)
    }

    private func launchExternalPlayer(with targetURL: URL) {
        if let ext = Self.installedExternalPlayer() {
            let cfg = NSWorkspace.OpenConfiguration()
            cfg.activates = true
            NSWorkspace.shared.open([targetURL], withApplicationAt: ext.appURL, configuration: cfg) { [weak self] _, err in
                if let err {
                    Task { @MainActor in
                        self?.showBanner("Could not launch \(ext.name): \(err.localizedDescription)")
                    }
                }
            }
            showBanner("Opening in \(ext.name)…")
        } else {
            NSWorkspace.shared.open(targetURL)
        }
    }

    private let resumeDefaultsPrefix = "nb.player.resume."
    private let showRemainingKey = "nb.player.show_remaining"

    var currentItem: NBMediaItem? {
        guard currentIndex >= 0 && currentIndex < queue.count else { return nil }
        return queue[currentIndex]
    }

    init() {
        player.automaticallyWaitsToMinimizeStalling = true
        showRemaining = UserDefaults.standard.bool(forKey: showRemainingKey)
        setupTimeObserver()
    }

    deinit {
        playbackPrepTask?.cancel()
        metadataLoadTask?.cancel()
        hudHideTask?.cancel()
        bannerHideTask?.cancel()
        sleepTimerTask?.cancel()
        itemStatusCancellable?.cancel()
        if let obs = timeObserver {
            player.removeTimeObserver(obs)
        }
        if let endObserver {
            NotificationCenter.default.removeObserver(endObserver)
        }
        if let km = keyMonitor {
            NSEvent.removeMonitor(km)
        }
        if let mm = mouseMonitor {
            NSEvent.removeMonitor(mm)
        }
    }

    func installEventMonitors(onOpenFile: (() -> Void)? = nil) {
        if let onOpenFile {
            onOpenFileRequested = onOpenFile
        }
        removeEventMonitors()
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self, let playerWin = self.window, event.window === playerWin else { return event }
            if let responder = playerWin.firstResponder, responder is NSTextView {
                return event
            }
            let mods = event.modifierFlags.intersection([.command, .control, .option])
            if mods == .command && event.charactersIgnoringModifiers?.lowercased() == "o" {
                self.onOpenFileRequested?()
                return nil
            }
            if !mods.isEmpty {
                return event
            }
            let shift = event.modifierFlags.contains(.shift)
            switch event.keyCode {
            case 49: // Space
                if !self.isLocked { self.togglePlayPause() }
                return nil
            case 123: // Left arrow
                if !self.isLocked { self.seekRelative(deltaMs: shift ? -30_000 : -10_000) }
                return nil
            case 124: // Right arrow
                if !self.isLocked { self.seekRelative(deltaMs: shift ? 30_000 : 10_000) }
                return nil
            case 126: // Up arrow
                if !self.isLocked { self.adjustVolume(delta: 0.05) }
                return nil
            case 125: // Down arrow
                if !self.isLocked { self.adjustVolume(delta: -0.05) }
                return nil
            case 53: // Esc
                if self.activeSheet != .none { self.activeSheet = .none; return nil }
                if self.showLibraryDrawer { self.showLibraryDrawer = false; return nil }
                return event
            default:
                break
            }
            switch event.charactersIgnoringModifiers?.lowercased() {
            case "m": if !self.isLocked { self.toggleMute(); return nil }
            case "f": if !self.isLocked { self.toggleFullscreen(); return nil }
            case "l": self.toggleLock(); return nil
            case "a": if !self.isLocked { self.cycleAspectMode(); return nil }
            case "i": if !self.isLocked { self.activeSheet = self.activeSheet == .stats ? .none : .stats; return nil }
            case "[": if !self.isLocked { self.stepPlaybackRate(delta: -0.25); return nil }
            case "]": if !self.isLocked { self.stepPlaybackRate(delta: 0.25); return nil }
            default: break
            }
            return event
        }
        mouseMonitor = NSEvent.addLocalMonitorForEvents(matching: .mouseMoved) { [weak self] event in
            if let self, let playerWin = self.window, event.window === playerWin {
                self.revealHudTemporarily()
            }
            return event
        }
    }

    func removeEventMonitors() {
        if let km = keyMonitor {
            NSEvent.removeMonitor(km)
            keyMonitor = nil
        }
        if let mm = mouseMonitor {
            NSEvent.removeMonitor(mm)
            mouseMonitor = nil
        }
    }

    func cleanup() {
        saveResumePosition(force: true)
        player.pause()
        isPlaying = false
        playbackPrepTask?.cancel()
        metadataLoadTask?.cancel()
        hudHideTask?.cancel()
        bannerHideTask?.cancel()
        sleepTimerTask?.cancel()
        itemStatusCancellable?.cancel()
        itemStatusCancellable = nil
        removeEventMonitors()
    }

    func openLocalFiles(_ urls: [URL], append: Bool = false) {
        var subFiles: [URL] = []
        var items: [NBMediaItem] = []
        for url in urls {
            if NBMediaPlayerCore.isSubtitleFile(url.lastPathComponent) {
                subFiles.append(url)
            } else if NBMediaPlayerCore.isMediaFile(url.lastPathComponent) {
                let sz = (try? FileManager.default.attributesOfItem(atPath: url.path)[.size] as? NSNumber)?.int64Value
                items.append(NBMediaItem(title: url.lastPathComponent, url: url, sourceLabel: "Local", fileSizeBytes: sz))
            }
        }
        if !items.isEmpty {
            if append && !queue.isEmpty {
                queue.append(contentsOf: items)
                showBanner("Added \(items.count) item\(items.count == 1 ? "" : "s") to queue")
            } else {
                loadQueue(items, startIndex: 0)
            }
        }
        if let sub = subFiles.first {
            loadExternalSubtitle(from: sub)
        }
    }

    func loadQueue(_ items: [NBMediaItem], startIndex: Int) {
        guard !items.isEmpty else { return }
        queue = items
        playIndex(max(0, min(startIndex, items.count - 1)))
    }

    func playIndex(_ idx: Int) {
        guard idx >= 0 && idx < queue.count else { return }
        saveResumePosition(force: true)
        currentIndex = idx
        let item = queue[idx]

        errorMessage = nil
        isEnded = false
        isBuffering = true
        positionMs = 0
        durationMs = 0
        bufferedMs = 0
        abRepeat.reset()
        externalSubtitleCues = []
        externalSubtitleName = nil
        activeSubtitleText = nil
        subDelayUs = 0
        audioTracks = []
        subtitleTracks = []
        audibleGroup = nil
        legibleGroup = nil
        selectedAudioTrackId = "default"
        selectedSubtitleTrackId = "off"
        chapters = []
        stats = NBMediaStats(
            fileSize: item.fileSizeBytes.map { NBMediaPlayerCore.formatBytes($0) } ?? "—",
            source: item.sourceLabel
        )
        lastSavedPosSec = -1
        usedFallbackURL = false
        didRefreshTokenForCurrentItem = false
        loadGeneration &+= 1
        playbackPrepTask?.cancel()
        metadataLoadTask?.cancel()

        if let endObserver {
            NotificationCenter.default.removeObserver(endObserver)
            self.endObserver = nil
        }

        if item.isRemote {
            playbackPrepTask = Task { @MainActor [weak self] in
                guard let self, !Task.isCancelled else { return }
                guard let resolved = await self.resolveRemoteItemURLs(for: item) else {
                    if !Task.isCancelled && self.currentIndex == idx {
                        self.isBuffering = false
                        self.isPlaying = false
                        self.errorMessage = "Could not authorize media stream. Make sure the Hub is online."
                        self.hudVisible = true
                    }
                    return
                }
                guard !Task.isCancelled, self.currentIndex == idx else { return }
                self.queue[idx] = resolved
                self.startAVPlayback(url: resolved.url, item: resolved)
            }
            return
        }

        startAVPlayback(url: item.url, item: item)
    }

    private func resolveRemoteItemURLs(for item: NBMediaItem) async -> NBMediaItem? {
        guard let client = hubClient,
              let side = item.remoteSide,
              let path = item.remotePath,
              let mediaToken = await client.mintMediaToken(side: side, peerId: item.remotePeerId, path: path),
              let directUrl = client.mediaStreamURL(side: side, peerId: item.remotePeerId, vpath: path, mediaToken: mediaToken) else {
            return nil
        }
        let hlsUrl = item.isMkv ? client.mediaHlsURL(side: side, peerId: item.remotePeerId, vpath: path, mediaToken: mediaToken) : nil
        let primaryUrl = hlsUrl ?? directUrl
        let fallbackUrl = hlsUrl != nil ? directUrl : nil
        return NBMediaItem(
            id: item.id,
            title: item.title,
            url: primaryUrl,
            directURL: directUrl,
            fallbackURL: fallbackUrl,
            isAudio: item.isAudio,
            sourceLabel: item.sourceLabel,
            fileSizeBytes: item.fileSizeBytes,
            remoteSide: side,
            remotePeerId: item.remotePeerId,
            remotePath: path,
            isMkv: item.isMkv
        )
    }

    private func startAVPlayback(url: URL, item: NBMediaItem) {
        let asset = AVURLAsset(url: url)
        let avItem = AVPlayerItem(asset: asset)
        avItem.audioTimePitchAlgorithm = .timeDomain
        let expectedGen = loadGeneration
        metadataLoadTask?.cancel()
        player.replaceCurrentItem(with: avItem)
        player.volume = isMuted ? 0 : volume

        itemStatusCancellable = avItem.publisher(for: \.status)
            .receive(on: DispatchQueue.main)
            .sink { [weak self] status in
                guard let self, self.player.currentItem === avItem, self.loadGeneration == expectedGen else { return }
                switch status {
                case .readyToPlay:
                    self.isBuffering = false
                    let durSec = avItem.duration.seconds
                    if durSec.isFinite && durSec > 0 {
                        self.durationMs = Int64(durSec * 1000)
                    }
                    self.applyResumeIfAvailable(for: item)
                    self.player.play()
                    self.applyPlaybackRate(self.playbackRate, announce: false)
                    self.isPlaying = true
                    self.scheduleHudAutoHide()
                    self.metadataLoadTask?.cancel()
                    self.metadataLoadTask = Task { [weak self] in
                        await self?.loadAssetMetadata(asset: asset, item: item, expectedGeneration: expectedGen)
                    }
                case .failed:
                    if item.isRemote && !self.didRefreshTokenForCurrentItem {
                        self.didRefreshTokenForCurrentItem = true
                        let targetIdx = self.currentIndex
                        let useFallback = self.usedFallbackURL
                        let origErrorDesc = avItem.error?.localizedDescription
                        Task { @MainActor [weak self] in
                            guard let self, self.currentIndex == targetIdx, self.loadGeneration == expectedGen else { return }
                            guard let refreshed = await self.resolveRemoteItemURLs(for: item) else {
                                self.isBuffering = false
                                self.isPlaying = false
                                self.errorMessage = origErrorDesc ?? "Could not refresh media authorization."
                                self.hudVisible = true
                                return
                            }
                            self.queue[targetIdx] = refreshed
                            let retryUrl = (useFallback ? refreshed.fallbackURL : nil) ?? refreshed.url
                            self.startAVPlayback(url: retryUrl, item: refreshed)
                        }
                        return
                    }
                    if !self.usedFallbackURL, let fb = item.fallbackURL, fb != url {
                        self.usedFallbackURL = true
                        self.showBanner("Switching to compatibility stream…")
                        self.startAVPlayback(url: fb, item: item)
                        return
                    }
                    self.isBuffering = false
                    self.isPlaying = false
                    let extHint = Self.installedExternalPlayer().map { " Try \"Open in \($0.name)\" for DTS/AC3/AV1/AVI codecs." } ?? " (Tip: H.264/HEVC+AAC MKV & MP4/MOV/M4V/MP3/M4A/WAV/FLAC play natively.)"
                    let desc = avItem.error?.localizedDescription ?? "This media format could not be decoded by AVFoundation."
                    self.errorMessage = "\(desc)\(extHint)"
                    self.hudVisible = true
                default:
                    break
                }
            }

        if let endObserver {
            NotificationCenter.default.removeObserver(endObserver)
            self.endObserver = nil
        }
        endObserver = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemDidPlayToEndTime,
            object: avItem,
            queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.player.currentItem === avItem else { return }
                self.handlePlaybackEnded()
            }
        }

        if item.url.isFileURL {
            let base = item.url.deletingPathExtension()
            for ext in ["srt", "vtt"] {
                let candidate = base.appendingPathExtension(ext)
                if FileManager.default.fileExists(atPath: candidate.path) {
                    loadExternalSubtitle(from: candidate)
                    break
                }
            }
        }
    }

    private func handlePlaybackEnded() {
        clearResumePosition()
        if sleepStopAtEnd {
            sleepStopAtEnd = false
            sleepRemainingText = nil
            isPlaying = false
            isEnded = true
            hudVisible = true
            showBanner("Sleep timer paused playback")
            return
        }
        if repeatOne {
            seekTo(ms: 0)
            player.play()
            applyPlaybackRate(playbackRate, announce: false)
            isPlaying = true
            return
        }
        if currentIndex + 1 < queue.count {
            playIndex(currentIndex + 1)
            return
        }
        isPlaying = false
        isEnded = true
        hudVisible = true
    }

    func playNext() {
        if currentIndex + 1 < queue.count {
            playIndex(currentIndex + 1)
        }
    }

    func playPrevious() {
        if positionMs > 3000 {
            seekTo(ms: 0)
        } else if currentIndex > 0 {
            playIndex(currentIndex - 1)
        }
    }

    func togglePlayPause() {
        guard currentItem != nil else { return }
        if isEnded {
            seekTo(ms: 0)
            isEnded = false
        }
        if isPlaying {
            player.pause()
            isPlaying = false
            hudVisible = true
            hudHideTask?.cancel()
            saveResumePosition(force: true)
        } else {
            player.play()
            applyPlaybackRate(playbackRate, announce: false)
            isPlaying = true
            scheduleHudAutoHide()
        }
    }

    func seekRelative(deltaMs: Int64) {
        let target = max(0, durationMs > 0 ? min(durationMs, positionMs + deltaMs) : positionMs + deltaMs)
        seekTo(ms: target)
        let sec = deltaMs / 1000
        showBanner(sec >= 0 ? "+\(sec)s" : "\(sec)s")
        revealHudTemporarily()
    }

    func beginScrubbing() {
        isScrubbing = true
        hudHideTask?.cancel()
    }

    func endScrubbing(targetMs: Int64) {
        isScrubbing = false
        seekTo(ms: targetMs)
        scheduleHudAutoHide()
    }

    func seekTo(ms: Int64) {
        let clamped = max(0, durationMs > 0 ? min(durationMs, ms) : ms)
        positionMs = clamped
        let cmTime = CMTime(seconds: Double(clamped) / 1000.0, preferredTimescale: 600)
        player.seek(to: cmTime, toleranceBefore: .zero, toleranceAfter: .zero)
        isEnded = false
        updateExternalSubtitleText()
    }

    func setVolume(_ val: Float) {
        volume = max(0, min(1, val))
        isMuted = volume == 0
        player.volume = isMuted ? 0 : volume
        revealHudTemporarily()
    }

    func adjustVolume(delta: Float) {
        setVolume(volume + delta)
        showBanner("Volume \(Int((volume * 100).rounded()))%")
    }

    func toggleMute() {
        isMuted.toggle()
        player.volume = isMuted ? 0 : volume
        showBanner(isMuted ? "Muted" : "Unmuted")
        revealHudTemporarily()
    }

    func applyPlaybackRate(_ rate: Float, announce: Bool = true) {
        let target = max(NBMediaPlayerCore.minSpeed, min(NBMediaPlayerCore.maxSpeed, rate))
        playbackRate = target
        if isPlaying || player.timeControlStatus == .playing {
            player.rate = target
        }
        if announce {
            showBanner("Speed \(NBMediaPlayerCore.formatRateString(target))")
        }
    }

    func stepPlaybackRate(delta: Float) {
        applyPlaybackRate(playbackRate + delta, announce: true)
    }

    func toggleShowRemaining() {
        showRemaining.toggle()
        UserDefaults.standard.set(showRemaining, forKey: showRemainingKey)
    }

    func cycleAspectMode() {
        aspectMode = aspectMode.next()
        showBanner("Aspect: \(aspectMode.rawValue)")
    }

    func toggleAbRepeatStep() {
        abRepeat.setNextMarker(currentTimeMs: positionMs)
        if !abRepeat.active {
            showBanner("A–B repeat cleared")
        } else if abRepeat.stopMs < 0 {
            showBanner("A–B start set at \(NBMediaPlayerCore.millisToString(abRepeat.startMs))")
        } else {
            showBanner("Looping \(NBMediaPlayerCore.millisToString(abRepeat.startMs)) – \(NBMediaPlayerCore.millisToString(abRepeat.stopMs))")
        }
    }

    func toggleLock() {
        isLocked.toggle()
        if isLocked {
            activeSheet = .none
            hudVisible = true
            scheduleHudAutoHide()
        } else {
            revealHudTemporarily()
        }
    }

    func toggleAlwaysOnTop() {
        alwaysOnTop.toggle()
        window?.level = alwaysOnTop ? .floating : .normal
        showBanner(alwaysOnTop ? "Pinned on top" : "Unpinned")
    }

    func toggleFullscreen() {
        window?.toggleFullScreen(nil)
    }

    func revealHudTemporarily() {
        hudVisible = true
        scheduleHudAutoHide()
    }

    private func scheduleHudAutoHide() {
        hudHideTask?.cancel()
        guard isPlaying && !isScrubbing && activeSheet == .none && !showLibraryDrawer else { return }
        hudHideTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            guard let self, !Task.isCancelled else { return }
            if self.isPlaying && !self.isScrubbing && self.activeSheet == .none && !self.showLibraryDrawer {
                self.hudVisible = false
            }
        }
    }

    func showBanner(_ text: String) {
        infoBanner = text
        bannerHideTask?.cancel()
        bannerHideTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 1_800_000_000)
            guard let self, !Task.isCancelled else { return }
            self.infoBanner = nil
        }
    }

    func setSleepTimer(minutes: Int) {
        sleepTimerTask?.cancel()
        sleepStopAtEnd = false
        if minutes <= 0 {
            sleepEndAt = nil
            sleepRemainingText = nil
            showBanner("Sleep timer off")
            return
        }
        let end = Date().addingTimeInterval(TimeInterval(minutes * 60))
        sleepEndAt = end
        updateSleepText()
        showBanner("Sleep timer set for \(minutes)m")
        sleepTimerTask = Task { [weak self] in
            while let self, !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                guard !Task.isCancelled, let endDate = self.sleepEndAt else { break }
                let rem = endDate.timeIntervalSinceNow
                if rem <= 0 {
                    self.sleepEndAt = nil
                    self.sleepRemainingText = nil
                    self.player.pause()
                    self.isPlaying = false
                    self.hudVisible = true
                    self.showBanner("Sleep timer paused playback")
                    break
                }
                self.updateSleepText()
            }
        }
    }

    func setSleepStopAtEnd(_ enabled: Bool) {
        sleepTimerTask?.cancel()
        sleepEndAt = nil
        sleepStopAtEnd = enabled
        sleepRemainingText = enabled ? "End" : nil
        showBanner(enabled ? "Will pause at end of track" : "Sleep timer off")
    }

    private func updateSleepText() {
        guard let end = sleepEndAt else {
            sleepRemainingText = sleepStopAtEnd ? "End" : nil
            return
        }
        let sec = max(0, Int(end.timeIntervalSinceNow.rounded()))
        sleepRemainingText = NBMediaPlayerCore.millisToString(Int64(sec) * 1000)
    }

    func selectAudioTrack(_ option: NBMediaTrackOption) {
        selectedAudioTrackId = option.id
        if let avItem = player.currentItem, let group = audibleGroup {
            avItem.select(option.option, in: group)
        }
        showBanner("Audio: \(option.title)")
    }

    func selectSubtitleTrack(_ option: NBMediaTrackOption) {
        selectedSubtitleTrackId = option.id
        if option.id == "external" {
            if let avItem = player.currentItem, let group = legibleGroup {
                avItem.select(nil, in: group)
            }
            updateExternalSubtitleText()
            return
        }
        activeSubtitleText = nil
        if let avItem = player.currentItem, let group = legibleGroup {
            avItem.select(option.option, in: group)
        }
        showBanner("Subtitles: \(option.title)")
    }

    func pickExternalSubtitle() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = false
        panel.allowedContentTypes = [UTType(filenameExtension: "srt"), UTType(filenameExtension: "vtt")].compactMap { $0 }
        panel.prompt = "Load Subtitle"
        if panel.runModal() == .OK, let url = panel.url {
            loadExternalSubtitle(from: url)
        }
    }

    func loadExternalSubtitle(from url: URL) {
        guard let data = try? Data(contentsOf: url),
              let raw = String(data: data, encoding: .utf8) ?? String(data: data, encoding: .isoLatin1) else {
            showBanner("Could not read subtitle file")
            return
        }
        let cues = NBMediaPlayerCore.parseSubtitles(raw)
        if cues.isEmpty {
            showBanner("No cues found in \(url.lastPathComponent)")
            return
        }
        externalSubtitleCues = cues
        externalSubtitleName = url.lastPathComponent
        selectedSubtitleTrackId = "external"
        if let avItem = player.currentItem, let group = legibleGroup {
            avItem.select(nil, in: group)
        }
        updateExternalSubtitleText()
        showBanner("Loaded \(cues.count) subtitle cues")
    }

    func stepSubDelay(deltaUs: Int64) {
        subDelayUs = NBMediaPlayerCore.computeDelayStepUs(currentDelayUs: subDelayUs, deltaUs: deltaUs)
        updateExternalSubtitleText()
        let ms = subDelayUs / 1000
        showBanner(String(format: "Subtitle delay %+dms", ms))
    }

    private func updateExternalSubtitleText() {
        guard selectedSubtitleTrackId == "external", !externalSubtitleCues.isEmpty else {
            if activeSubtitleText != nil { activeSubtitleText = nil }
            return
        }
        let next = NBMediaPlayerCore.activeCue(in: externalSubtitleCues, atMs: positionMs, delayUs: subDelayUs)?.text
        if activeSubtitleText != next {
            activeSubtitleText = next
        }
    }

    private func setupTimeObserver() {
        let interval = CMTime(seconds: 0.1, preferredTimescale: 600)
        timeObserver = player.addPeriodicTimeObserver(forInterval: interval, queue: .main) { [weak self] time in
            MainActor.assumeIsolated {
                guard let self else { return }
                if !self.isScrubbing && time.seconds.isFinite {
                    self.positionMs = max(0, Int64(time.seconds * 1000))
                }
                if let avItem = self.player.currentItem {
                    let dur = avItem.duration.seconds
                    if dur.isFinite && dur > 0 {
                        self.durationMs = Int64(dur * 1000)
                    }
                    if let firstRange = avItem.loadedTimeRanges.first?.timeRangeValue {
                        let endSec = CMTimeGetSeconds(firstRange.start) + CMTimeGetSeconds(firstRange.duration)
                        if endSec.isFinite {
                            self.bufferedMs = max(0, Int64(endSec * 1000))
                        }
                    }
                    self.isBuffering = self.player.timeControlStatus == .waitingToPlayAtSpecifiedRate
                    if let access = avItem.accessLog()?.events.last {
                        if access.indicatedBitrate > 0 {
                            self.stats.bitrate = NBMediaPlayerCore.formatBitrate(bps: access.indicatedBitrate)
                        }
                        self.stats.droppedFrames = access.numberOfDroppedVideoFrames
                    }
                    self.stats.buffered = NBMediaPlayerCore.millisToString(max(0, self.bufferedMs - self.positionMs), text: true)
                }

                if self.abRepeat.shouldLoopToStart(positionMs: self.positionMs) {
                    self.seekTo(ms: self.abRepeat.startMs)
                }
                self.updateExternalSubtitleText()
                self.saveResumePosition(force: false)
            }
        }
    }

    private func resumeKey(for item: NBMediaItem) -> String {
        let keySource = item.url.isFileURL ? item.url.absoluteString : item.id
        return NBMediaPlayerCore.resumeKey(for: keySource)
    }

    private func applyResumeIfAvailable(for item: NBMediaItem) {
        let savedMs = Int64(UserDefaults.standard.integer(forKey: resumeKey(for: item)))
        if NBMediaPlayerCore.shouldResumeFromPosition(savedMs: savedMs, durationMs: durationMs) {
            seekTo(ms: savedMs)
            showBanner("Resumed at \(NBMediaPlayerCore.millisToString(savedMs))")
        }
    }

    private func saveResumePosition(force: Bool) {
        guard let item = currentItem else { return }
        let sec = positionMs / 1000
        if !force && sec == lastSavedPosSec { return }
        if !force && sec % 5 != 0 { return }
        lastSavedPosSec = sec
        if NBMediaPlayerCore.shouldResumeFromPosition(savedMs: positionMs, durationMs: durationMs) {
            UserDefaults.standard.set(Int(positionMs), forKey: resumeKey(for: item))
        }
    }

    private func clearResumePosition() {
        guard let item = currentItem else { return }
        UserDefaults.standard.removeObject(forKey: resumeKey(for: item))
    }

    private func fourCCString(_ code: FourCharCode) -> String {
        let bytes: [UInt8] = [
            UInt8((code >> 24) & 0xFF),
            UInt8((code >> 16) & 0xFF),
            UInt8((code >> 8) & 0xFF),
            UInt8(code & 0xFF)
        ]
        return String(bytes: bytes, encoding: .ascii)?.trimmingCharacters(in: .whitespaces) ?? "—"
    }

    private func loadAssetMetadata(asset: AVURLAsset, item: NBMediaItem, expectedGeneration: UInt64) async {
        guard !Task.isCancelled, loadGeneration == expectedGeneration, currentItem?.id == item.id else { return }
        var newStats = stats
        newStats.source = item.sourceLabel
        if let sz = item.fileSizeBytes {
            newStats.fileSize = NBMediaPlayerCore.formatBytes(sz)
        }

        if let vTrack = (try? await asset.loadTracks(withMediaType: .video))?.first {
            if let size = try? await vTrack.load(.naturalSize),
               let tx = try? await vTrack.load(.preferredTransform) {
                let rect = CGRect(origin: .zero, size: size).applying(tx)
                newStats.resolution = "\(Int(abs(rect.width))) × \(Int(abs(rect.height)))"
            }
            if let fps = try? await vTrack.load(.nominalFrameRate), fps > 0 {
                newStats.frameRate = String(format: "%.2f fps", fps)
            }
            if let bps = try? await vTrack.load(.estimatedDataRate), bps > 0 {
                newStats.bitrate = NBMediaPlayerCore.formatBitrate(bps: Double(bps))
            }
            if let descs = try? await vTrack.load(.formatDescriptions), let first = descs.first {
                newStats.videoCodec = fourCCString(CMFormatDescriptionGetMediaSubType(first))
            }
        }
        if let aTrack = (try? await asset.loadTracks(withMediaType: .audio))?.first {
            if let descs = try? await aTrack.load(.formatDescriptions), let first = descs.first {
                newStats.audioCodec = fourCCString(CMFormatDescriptionGetMediaSubType(first))
            }
            if newStats.bitrate == "—", let bps = try? await aTrack.load(.estimatedDataRate), bps > 0 {
                newStats.bitrate = NBMediaPlayerCore.formatBitrate(bps: Double(bps))
            }
        }

        guard !Task.isCancelled, loadGeneration == expectedGeneration, currentItem?.id == item.id else { return }
        stats = newStats

        if let audible = try? await asset.loadMediaSelectionGroup(for: .audible) {
            guard !Task.isCancelled, loadGeneration == expectedGeneration, currentItem?.id == item.id else { return }
            let tracks = audible.options.enumerated().map { idx, opt in
                NBMediaTrackOption(id: "a_\(idx)", title: opt.displayName, option: opt)
            }
            audibleGroup = audible
            audioTracks = tracks
            if let def = audible.defaultOption,
               let match = tracks.first(where: { $0.option == def }) {
                selectedAudioTrackId = match.id
            }
        }
        if let legible = try? await asset.loadMediaSelectionGroup(for: .legible) {
            guard !Task.isCancelled, loadGeneration == expectedGeneration, currentItem?.id == item.id else { return }
            legibleGroup = legible
            var tracks: [NBMediaTrackOption] = [NBMediaTrackOption(id: "off", title: "Off", option: nil)]
            for (idx, opt) in legible.options.enumerated() {
                tracks.append(NBMediaTrackOption(id: "s_\(idx)", title: opt.displayName, option: opt))
            }
            subtitleTracks = tracks
        }
        if let locales = try? await asset.load(.availableChapterLocales), let firstLoc = locales.first,
           let groups = try? await asset.loadChapterMetadataGroups(withTitleLocale: firstLoc, containingItemsWithCommonKeys: [.commonKeyTitle]) {
            var list: [NBMediaChapter] = []
            for (idx, grp) in groups.enumerated() {
                if Task.isCancelled || loadGeneration != expectedGeneration { return }
                let startSec = grp.timeRange.start.seconds
                let titleItem = AVMetadataItem.metadataItems(from: grp.items, withKey: AVMetadataKey.commonKeyTitle, keySpace: .common).first
                let title = (try? await titleItem?.load(.stringValue)) ?? "Chapter \(idx + 1)"
                list.append(NBMediaChapter(id: idx, title: title, startMs: Int64(max(0, startSec) * 1000)))
            }
            guard !Task.isCancelled, loadGeneration == expectedGeneration, currentItem?.id == item.id else { return }
            chapters = list
        }
    }
}
