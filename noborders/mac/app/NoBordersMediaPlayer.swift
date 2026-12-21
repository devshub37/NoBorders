import AppKit
import AVFoundation
import Combine
import CoreMedia
import SwiftUI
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
        let rem = currentDelayUs % deltaUs
        if rem != 0 {
            return currentDelayUs + (deltaUs - rem)
        }
        return currentDelayUs + deltaUs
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

    init(
        id: String? = nil,
        title: String,
        url: URL,
        directURL: URL? = nil,
        fallbackURL: URL? = nil,
        isAudio: Bool? = nil,
        sourceLabel: String = "Local",
        fileSizeBytes: Int64? = nil
    ) {
        self.id = id ?? url.absoluteString
        self.title = title
        self.url = url
        self.directURL = directURL
        self.fallbackURL = fallbackURL
        self.isAudio = isAudio ?? NBMediaPlayerCore.isAudioFile(title)
        self.sourceLabel = sourceLabel
        self.fileSizeBytes = fileSizeBytes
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
    @Published var isDraggingScrubber: Bool = false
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
    private var lastSavedPosSec: Int64 = -1
    private var isScrubbing: Bool = false
    private var usedFallbackURL: Bool = false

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
        let targetURL = item.directURL ?? item.url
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
        if let obs = timeObserver {
            player.removeTimeObserver(obs)
        }
        if let endObserver {
            NotificationCenter.default.removeObserver(endObserver)
        }
    }

    func cleanup() {
        saveResumePosition(force: true)
        player.pause()
        isPlaying = false
        hudHideTask?.cancel()
        bannerHideTask?.cancel()
        sleepTimerTask?.cancel()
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

        if let endObserver {
            NotificationCenter.default.removeObserver(endObserver)
            self.endObserver = nil
        }

        startAVPlayback(url: item.url, item: item)
    }

    private func startAVPlayback(url: URL, item: NBMediaItem) {
        let asset = AVURLAsset(url: url)
        let avItem = AVPlayerItem(asset: asset)
        avItem.audioTimePitchAlgorithm = .timeDomain
        player.replaceCurrentItem(with: avItem)
        player.volume = isMuted ? 0 : volume

        itemStatusCancellable = avItem.publisher(for: \.status)
            .receive(on: DispatchQueue.main)
            .sink { [weak self] status in
                guard let self else { return }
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
                    Task { await self.loadAssetMetadata(asset: asset, item: item) }
                case .failed:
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
            Task { @MainActor in
                self?.handlePlaybackEnded()
            }
        }

        // Auto-load matching sidecar .srt/.vtt for local files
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
            Task { @MainActor in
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
        resumeDefaultsPrefix + String(item.url.absoluteString.hashValue)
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

    private func loadAssetMetadata(asset: AVURLAsset, item: NBMediaItem) async {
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
        stats = newStats

        if let audible = try? await asset.loadMediaSelectionGroup(for: .audible) {
            audibleGroup = audible
            audioTracks = audible.options.enumerated().map { idx, opt in
                NBMediaTrackOption(id: "a_\(idx)", title: opt.displayName, option: opt)
            }
            if let def = audible.defaultOption,
               let match = audioTracks.first(where: { $0.option == def }) {
                selectedAudioTrackId = match.id
            }
        }
        if let legible = try? await asset.loadMediaSelectionGroup(for: .legible) {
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
                let startSec = grp.timeRange.start.seconds
                let titleItem = AVMetadataItem.metadataItems(from: grp.items, withKey: AVMetadataKey.commonKeyTitle, keySpace: .common).first
                let title = (try? await titleItem?.load(.stringValue)) ?? "Chapter \(idx + 1)"
                list.append(NBMediaChapter(id: idx, title: title, startMs: Int64(max(0, startSec) * 1000)))
            }
            chapters = list
        }
    }
}

// MARK: - AVPlayerLayer NSViewRepresentable

private final class NBPlayerHostView: NSView {
    let playerLayer = AVPlayerLayer()
    var aspectMode: NBMediaAspectMode = .fit {
        didSet {
            playerLayer.videoGravity = aspectMode.videoGravity
            needsLayout = true
        }
    }

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = NSColor(red: 17 / 255, green: 15 / 255, blue: 13 / 255, alpha: 1).cgColor
        playerLayer.videoGravity = .resizeAspect
        layer?.addSublayer(playerLayer)
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func layout() {
        super.layout()
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        if let ratio = aspectMode.fixedAspectRatio, bounds.width > 0, bounds.height > 0 {
            let currentRatio = bounds.width / bounds.height
            let targetRect: CGRect
            if currentRatio > ratio {
                let w = bounds.height * ratio
                targetRect = CGRect(x: (bounds.width - w) / 2, y: 0, width: w, height: bounds.height)
            } else {
                let h = bounds.width / ratio
                targetRect = CGRect(x: 0, y: (bounds.height - h) / 2, width: bounds.width, height: h)
            }
            playerLayer.frame = targetRect
            playerLayer.videoGravity = .resize
        } else {
            playerLayer.frame = bounds
            playerLayer.videoGravity = aspectMode.videoGravity
        }
        CATransaction.commit()
    }
}

private struct NBAVPlayerLayerView: NSViewRepresentable {
    let player: AVPlayer
    let aspectMode: NBMediaAspectMode

    func makeNSView(context: Context) -> NBPlayerHostView {
        let view = NBPlayerHostView()
        view.playerLayer.player = player
        view.aspectMode = aspectMode
        return view
    }

    func updateNSView(_ nsView: NBPlayerHostView, context: Context) {
        if nsView.playerLayer.player !== player {
            nsView.playerLayer.player = player
        }
        if nsView.aspectMode != aspectMode {
            nsView.aspectMode = aspectMode
        }
    }
}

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
                        Button("Open Another File…", action: onOpenFile)
                            .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
                        if let ext = NBMediaPlayerViewModel.installedExternalPlayer(), vm.currentItem != nil {
                            Button("Open in \(ext.name)") {
                                vm.openCurrentInExternalPlayer()
                            }
                            .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))
                        } else if let item = vm.currentItem, item.url.isFileURL {
                            Button("Open Externally") {
                                NSWorkspace.shared.open(item.url)
                            }
                            .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))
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
                hudOverlay
            }

            if vm.activeSheet != .none {
                overlaySheetCard
            }

            if vm.showLibraryDrawer {
                HStack {
                    Spacer()
                    libraryDrawer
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
                Button {
                    onOpenFile()
                } label: {
                    Label("Open File…", systemImage: "folder.fill")
                }
                .buttonStyle(NBActionButtonStyle(variant: .brown))

                Button {
                    vm.showLibraryDrawer = true
                    Task { await reloadLibrary(path: "") }
                } label: {
                    Label("Browse Phone / Mac", systemImage: "iphone.gen3")
                }
                .buttonStyle(NBActionButtonStyle(variant: .subtleDark))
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

    private var hudOverlay: some View {
        VStack(spacing: 0) {
            // Top Bar
            HStack(spacing: 10) {
                Button(action: onOpenFile) {
                    Image(systemName: "folder.fill")
                        .font(.system(size: 13, weight: .semibold))
                }
                .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))
                .help("Open media file (⌘O)")

                VStack(alignment: .leading, spacing: 1) {
                    Text(vm.currentItem?.title ?? "Media Player")
                        .font(.system(size: 13.5, weight: .bold))
                        .foregroundStyle(Color.white)
                        .lineLimit(1)
                    if vm.currentItem != nil {
                        HStack(spacing: 6) {
                            Text(vm.currentItem?.sourceLabel ?? "Local")
                                .font(.system(size: 11))
                                .foregroundStyle(Color.white.opacity(0.65))
                            if let sleep = vm.sleepRemainingText {
                                Text("· Sleep \(sleep)")
                                    .font(.system(size: 11, weight: .semibold))
                                    .foregroundStyle(NBTheme.brownLight)
                            }
                            if vm.abRepeat.active {
                                let a = NBMediaPlayerCore.millisToString(max(0, vm.abRepeat.startMs))
                                let b = vm.abRepeat.stopMs >= 0 ? NBMediaPlayerCore.millisToString(vm.abRepeat.stopMs) : "…"
                                Text("· A–B \(a)–\(b)")
                                    .font(.system(size: 11, weight: .semibold))
                                    .foregroundStyle(NBTheme.brownLight)
                            }
                        }
                    }
                }
                .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)

                if vm.isLocked {
                    Button {
                        vm.toggleLock()
                    } label: {
                        Label("Unlock", systemImage: "lock.open.fill")
                    }
                    .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
                } else {
                    Button {
                        vm.showLibraryDrawer.toggle()
                        if vm.showLibraryDrawer {
                            Task { await reloadLibrary(path: vm.libraryPath) }
                        }
                    } label: {
                        Label("Library", systemImage: "list.bullet")
                    }
                    .buttonStyle(NBActionButtonStyle(variant: vm.showLibraryDrawer ? .brown : .subtleDark, compact: true))

                    Button {
                        vm.toggleAlwaysOnTop()
                    } label: {
                        Image(systemName: vm.alwaysOnTop ? "pin.fill" : "pin")
                    }
                    .buttonStyle(NBActionButtonStyle(variant: vm.alwaysOnTop ? .brown : .subtleDark, compact: true))
                    .help("Float player above other windows")

                    Button {
                        vm.activeSheet = vm.activeSheet == .stats ? .none : .stats
                    } label: {
                        Image(systemName: "info.circle")
                    }
                    .buttonStyle(NBActionButtonStyle(variant: vm.activeSheet == .stats ? .brown : .subtleDark, compact: true))
                    .help("Media info & stats (I)")

                    Button {
                        vm.activeSheet = vm.activeSheet == .options ? .none : .options
                    } label: {
                        Image(systemName: "ellipsis.circle")
                    }
                    .buttonStyle(NBActionButtonStyle(variant: vm.activeSheet == .options ? .brown : .subtleDark, compact: true))
                    .help("Player options")
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 11)
            .background(
                LinearGradient(
                    colors: [Color.black.opacity(0.82), Color.black.opacity(0.0)],
                    startPoint: .top,
                    endPoint: .bottom
                )
            )

            Spacer()

            if vm.currentItem != nil && !vm.isLocked {
                VStack(spacing: 10) {
                    // Scrubber row
                    HStack(spacing: 10) {
                        Text(NBMediaPlayerCore.millisToString(vm.positionMs))
                            .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                            .foregroundStyle(Color.white)
                            .frame(minWidth: 52, alignment: .trailing)

                        scrubberBar

                        Button {
                            vm.toggleShowRemaining()
                        } label: {
                            Text(NBMediaPlayerCore.formatLengthDisplay(timeMs: vm.positionMs, lengthMs: vm.durationMs, showRemaining: vm.showRemaining))
                                .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                                .foregroundStyle(Color.white.opacity(0.85))
                                .frame(minWidth: 56, alignment: .leading)
                        }
                        .buttonStyle(.plain)
                        .help("Click to toggle remaining / total time")
                    }

                    // Controls row
                    HStack(spacing: 8) {
                        hudIconBtn("lock.fill", help: "Lock controls (L)") { vm.toggleLock() }

                        Spacer(minLength: 4)

                        hudIconBtn("backward.end.fill", disabled: vm.currentIndex <= 0, help: "Previous") { vm.playPrevious() }
                        hudIconBtn("gobackward.10", help: "Back 10s (←)") { vm.seekRelative(deltaMs: -10_000) }

                        Button {
                            vm.togglePlayPause()
                        } label: {
                            Image(systemName: vm.isPlaying ? "pause.fill" : "play.fill")
                                .font(.system(size: 18, weight: .bold))
                                .foregroundStyle(Color.white)
                                .frame(width: 44, height: 44)
                                .background(NBTheme.brown)
                                .clipShape(Circle())
                        }
                        .buttonStyle(.plain)
                        .help("Play / Pause (Space)")

                        hudIconBtn("goforward.10", help: "Forward 10s (→)") { vm.seekRelative(deltaMs: 10_000) }
                        hudIconBtn("forward.end.fill", disabled: vm.currentIndex + 1 >= vm.queue.count, help: "Next") { vm.playNext() }

                        Spacer(minLength: 4)

                        Button(NBMediaPlayerCore.formatRateString(vm.playbackRate)) {
                            vm.activeSheet = vm.activeSheet == .speed ? .none : .speed
                        }
                        .buttonStyle(NBActionButtonStyle(variant: vm.playbackRate == 1.0 ? .subtleDark : .brown, compact: true))
                        .help("Playback speed ([ / ])")

                        Button(vm.aspectMode.rawValue) {
                            vm.cycleAspectMode()
                        }
                        .buttonStyle(NBActionButtonStyle(variant: vm.aspectMode == .fit ? .subtleDark : .brown, compact: true))
                        .help("Aspect ratio (A)")

                        Button {
                            vm.activeSheet = vm.activeSheet == .tracks ? .none : .tracks
                        } label: {
                            Image(systemName: "captions.bubble")
                        }
                        .buttonStyle(NBActionButtonStyle(variant: vm.selectedSubtitleTrackId != "off" ? .brown : .subtleDark, compact: true))
                        .help("Audio & subtitles")

                        Button {
                            vm.toggleMute()
                        } label: {
                            Image(systemName: vm.isMuted || vm.volume == 0 ? "speaker.slash.fill" : (vm.volume < 0.5 ? "speaker.wave.1.fill" : "speaker.wave.2.fill"))
                        }
                        .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))
                        .help("Mute (M)")

                        Slider(
                            value: Binding(
                                get: { Double(vm.isMuted ? 0 : vm.volume) },
                                set: { vm.setVolume(Float($0)) }
                            ),
                            in: 0...1
                        )
                        .tint(NBTheme.brownLight)
                        .frame(width: 74)

                        hudIconBtn("arrow.up.left.and.arrow.down.right", help: "Fullscreen (F)") { vm.toggleFullscreen() }
                    }
                }
                .padding(.horizontal, 16)
                .padding(.top, 26)
                .padding(.bottom, 14)
                .background(
                    LinearGradient(
                        colors: [Color.black.opacity(0.0), Color.black.opacity(0.88)],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                )
            }
        }
    }

    private func hudIconBtn(_ systemName: String, disabled: Bool = false, help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: systemName)
                .font(.system(size: 13.5, weight: .semibold))
                .foregroundStyle(disabled ? Color.white.opacity(0.32) : Color.white)
                .frame(width: 30, height: 30)
        }
        .buttonStyle(.plain)
        .disabled(disabled)
        .help(help)
    }

    private var scrubberBar: some View {
        GeometryReader { geo in
            let w = max(1, geo.size.width)
            let progress = vm.durationMs > 0
                ? (vm.isDraggingScrubber ? vm.scrubFraction : Double(vm.positionMs) / Double(vm.durationMs))
                : 0
            let buf = vm.durationMs > 0 ? min(1, Double(vm.bufferedMs) / Double(vm.durationMs)) : 0
            let aFrac = vm.abRepeat.active && vm.abRepeat.startMs >= 0 && vm.durationMs > 0
                ? min(1, Double(vm.abRepeat.startMs) / Double(vm.durationMs)) : -1
            let bFrac = vm.abRepeat.active && vm.abRepeat.stopMs >= 0 && vm.durationMs > 0
                ? min(1, Double(vm.abRepeat.stopMs) / Double(vm.durationMs)) : -1

            ZStack(alignment: .leading) {
                Capsule()
                    .fill(Color.white.opacity(0.22))
                    .frame(height: 5)
                Capsule()
                    .fill(Color.white.opacity(0.36))
                    .frame(width: w * buf, height: 5)
                if aFrac >= 0 && bFrac > aFrac {
                    Rectangle()
                        .fill(NBTheme.brownLight.opacity(0.55))
                        .frame(width: max(2, w * (bFrac - aFrac)), height: 7)
                        .offset(x: w * aFrac)
                }
                Capsule()
                    .fill(NBTheme.brownLight)
                    .frame(width: max(0, min(w, w * progress)), height: 5)
                if aFrac >= 0 {
                    Rectangle().fill(Color.green).frame(width: 2.5, height: 13).offset(x: w * aFrac)
                }
                if bFrac >= 0 {
                    Rectangle().fill(Color.orange).frame(width: 2.5, height: 13).offset(x: w * bFrac)
                }
                Circle()
                    .fill(Color.white)
                    .frame(width: 13, height: 13)
                    .shadow(color: Color.black.opacity(0.4), radius: 3)
                    .offset(x: max(0, min(w - 13, w * progress - 6.5)))
            }
            .frame(maxHeight: .infinity)
            .contentShape(Rectangle())
            .gesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { value in
                        guard vm.durationMs > 0 else { return }
                        if !vm.isDraggingScrubber {
                            vm.isDraggingScrubber = true
                            vm.beginScrubbing()
                        }
                        let frac = max(0, min(1, value.location.x / w))
                        vm.scrubFraction = frac
                        vm.positionMs = Int64(frac * Double(vm.durationMs))
                    }
                    .onEnded { value in
                        guard vm.durationMs > 0 else { return }
                        let frac = max(0, min(1, value.location.x / w))
                        vm.isDraggingScrubber = false
                        vm.endScrubbing(targetMs: Int64(frac * Double(vm.durationMs)))
                    }
            )
        }
        .frame(height: 24)
    }

    @ViewBuilder
    private var overlaySheetCard: some View {
        ZStack {
            Color.black.opacity(0.35)
                .ignoresSafeArea()
                .onTapGesture { vm.activeSheet = .none }

            VStack(alignment: .leading, spacing: 14) {
                HStack {
                    Text(sheetTitle)
                        .font(.system(size: 15, weight: .bold))
                        .foregroundStyle(Color.white)
                    Spacer()
                    Button("Close") { vm.activeSheet = .none }
                        .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))
                }

                switch vm.activeSheet {
                case .options: optionsSheetBody
                case .speed: speedSheetBody
                case .resize: resizeSheetBody
                case .tracks: tracksSheetBody
                case .jumpToTime: jumpSheetBody
                case .sleepTimer: sleepSheetBody
                case .chapters: chaptersSheetBody
                case .stats: statsSheetBody
                case .none: EmptyView()
                }
            }
            .padding(18)
            .frame(width: 390)
            .background(NBTheme.charcoal)
            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).stroke(NBTheme.brown.opacity(0.55), lineWidth: 1))
            .shadow(color: Color.black.opacity(0.45), radius: 22, y: 8)
        }
    }

    private var sheetTitle: String {
        switch vm.activeSheet {
        case .options: return "Player Options"
        case .speed: return "Playback Speed"
        case .resize: return "Aspect Ratio / Resize"
        case .tracks: return "Audio & Subtitles"
        case .jumpToTime: return "Jump to Time"
        case .sleepTimer: return "Sleep Timer"
        case .chapters: return "Chapters"
        case .stats: return "Media Info & Stats"
        case .none: return ""
        }
    }

    private var optionsSheetBody: some View {
        VStack(spacing: 8) {
            optionRow("Playback Speed", value: NBMediaPlayerCore.formatRateString(vm.playbackRate), icon: "speedometer") { vm.activeSheet = .speed }
            optionRow("Aspect Ratio", value: vm.aspectMode.rawValue, icon: "aspectratio") { vm.activeSheet = .resize }
            optionRow("Audio & Subtitles", value: vm.externalSubtitleName ?? (vm.selectedSubtitleTrackId == "off" ? "Off" : "On"), icon: "captions.bubble") { vm.activeSheet = .tracks }
            optionRow("Jump to Time", value: NBMediaPlayerCore.millisToString(vm.positionMs), icon: "clock.arrow.circlepath") {
                let totalSec = vm.positionMs / 1000
                vm.jumpHours = String(totalSec / 3600)
                vm.jumpMinutes = String((totalSec % 3600) / 60)
                vm.jumpSeconds = String(totalSec % 60)
                vm.activeSheet = .jumpToTime
            }
            optionRow("Sleep Timer", value: vm.sleepRemainingText ?? "Off", icon: "moon.zzz") { vm.activeSheet = .sleepTimer }
            optionRow("A–B Repeat", value: vm.abRepeat.active ? "Active" : "Off", icon: "repeat.1") {
                vm.toggleAbRepeatStep()
            }
            optionRow("Repeat Current", value: vm.repeatOne ? "On" : "Off", icon: "repeat") {
                vm.repeatOne.toggle()
                vm.showBanner(vm.repeatOne ? "Repeat one enabled" : "Repeat one off")
            }
            if !vm.chapters.isEmpty {
                optionRow("Chapters", value: "\(vm.chapters.count)", icon: "bookmark") { vm.activeSheet = .chapters }
            }
            optionRow("Media Info", value: vm.stats.resolution, icon: "info.circle") { vm.activeSheet = .stats }
        }
    }

    private func optionRow(_ title: String, value: String, icon: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 10) {
                Image(systemName: icon)
                    .foregroundStyle(NBTheme.brownLight)
                    .frame(width: 20)
                Text(title)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(Color.white)
                Spacer()
                Text(value)
                    .font(.system(size: 12))
                    .foregroundStyle(Color.white.opacity(0.65))
                    .lineLimit(1)
                Image(systemName: "chevron.right")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(Color.white.opacity(0.4))
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(NBTheme.obsidian.opacity(0.65))
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
        }
        .buttonStyle(.plain)
    }

    private var speedSheetBody: some View {
        let presets: [Float] = [0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0]
        return VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text(NBMediaPlayerCore.formatRateString(vm.playbackRate))
                    .font(.system(size: 24, weight: .bold, design: .monospaced))
                    .foregroundStyle(NBTheme.brownLight)
                Spacer()
                Button("Reset 1x") { vm.applyPlaybackRate(1.0) }
                    .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
            }
            Slider(
                value: Binding(
                    get: { Double(NBMediaPlayerCore.rateToSpeedProgress(vm.playbackRate)) },
                    set: { vm.applyPlaybackRate(NBMediaPlayerCore.speedProgressToRate(Int($0.rounded())), announce: false) }
                ),
                in: 0...200
            )
            .tint(NBTheme.brownLight)
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 6), count: 5), spacing: 6) {
                ForEach(presets, id: \.self) { rate in
                    Button(NBMediaPlayerCore.formatRateString(rate)) {
                        vm.applyPlaybackRate(rate)
                    }
                    .buttonStyle(NBActionButtonStyle(variant: abs(vm.playbackRate - rate) < 0.02 ? .brown : .subtleDark, compact: true))
                }
            }
        }
    }

    private var resizeSheetBody: some View {
        LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 8) {
            ForEach(NBMediaAspectMode.allCases) { mode in
                Button(mode.rawValue) {
                    vm.aspectMode = mode
                    vm.showBanner("Aspect: \(mode.rawValue)")
                    vm.activeSheet = .none
                }
                .buttonStyle(NBActionButtonStyle(variant: vm.aspectMode == mode ? .brown : .subtleDark, compact: true))
            }
        }
    }

    private var tracksSheetBody: some View {
        VStack(alignment: .leading, spacing: 12) {
            if !vm.audioTracks.isEmpty {
                Text("AUDIO TRACKS")
                    .font(.system(size: 10.5, weight: .bold))
                    .foregroundStyle(Color.white.opacity(0.55))
                ForEach(vm.audioTracks) { t in
                    Button {
                        vm.selectAudioTrack(t)
                    } label: {
                        HStack {
                            Text(t.title).foregroundStyle(Color.white)
                            Spacer()
                            if vm.selectedAudioTrackId == t.id {
                                Image(systemName: "checkmark").foregroundStyle(NBTheme.brownLight)
                            }
                        }
                        .padding(8)
                        .background(NBTheme.obsidian.opacity(0.7))
                        .clipShape(RoundedRectangle(cornerRadius: 7))
                    }
                    .buttonStyle(.plain)
                }
            }

            HStack {
                Text("SUBTITLES")
                    .font(.system(size: 10.5, weight: .bold))
                    .foregroundStyle(Color.white.opacity(0.55))
                Spacer()
                Button("Load .srt / .vtt…") {
                    vm.pickExternalSubtitle()
                }
                .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
            }

            if let extName = vm.externalSubtitleName {
                Button {
                    vm.selectSubtitleTrack(NBMediaTrackOption(id: "external", title: extName, option: nil))
                } label: {
                    HStack {
                        Text(extName).foregroundStyle(Color.white).lineLimit(1)
                        Spacer()
                        if vm.selectedSubtitleTrackId == "external" {
                            Image(systemName: "checkmark").foregroundStyle(NBTheme.brownLight)
                        }
                    }
                    .padding(8)
                    .background(NBTheme.obsidian.opacity(0.7))
                    .clipShape(RoundedRectangle(cornerRadius: 7))
                }
                .buttonStyle(.plain)

                HStack {
                    Text("Subtitle Delay")
                        .font(.system(size: 12))
                        .foregroundStyle(Color.white.opacity(0.75))
                    Spacer()
                    Button("-50ms") { vm.stepSubDelay(deltaUs: -50_000) }
                        .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))
                    Text(String(format: "%+dms", vm.subDelayUs / 1000))
                        .font(.system(size: 12, weight: .semibold, design: .monospaced))
                        .foregroundStyle(NBTheme.brownLight)
                        .frame(minWidth: 56)
                    Button("+50ms") { vm.stepSubDelay(deltaUs: 50_000) }
                        .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))
                }
            }

            ForEach(vm.subtitleTracks) { t in
                Button {
                    vm.selectSubtitleTrack(t)
                } label: {
                    HStack {
                        Text(t.title).foregroundStyle(Color.white)
                        Spacer()
                        if vm.selectedSubtitleTrackId == t.id {
                            Image(systemName: "checkmark").foregroundStyle(NBTheme.brownLight)
                        }
                    }
                    .padding(8)
                    .background(NBTheme.obsidian.opacity(0.7))
                    .clipShape(RoundedRectangle(cornerRadius: 7))
                }
                .buttonStyle(.plain)
            }
        }
    }

    private var jumpSheetBody: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                timeField("HH", text: $vm.jumpHours)
                Text(":").foregroundStyle(Color.white)
                timeField("MM", text: $vm.jumpMinutes)
                Text(":").foregroundStyle(Color.white)
                timeField("SS", text: $vm.jumpSeconds)
            }
            HStack {
                Spacer()
                Button("Jump") {
                    if let ms = NBMediaPlayerCore.parseJumpToTimeMs(hours: vm.jumpHours, minutes: vm.jumpMinutes, seconds: vm.jumpSeconds) {
                        vm.seekTo(ms: ms)
                        vm.activeSheet = .none
                    }
                }
                .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
            }
        }
    }

    private func timeField(_ label: String, text: Binding<String>) -> some View {
        VStack(spacing: 3) {
            Text(label).font(.system(size: 10, weight: .bold)).foregroundStyle(Color.white.opacity(0.55))
            TextField("0", text: text)
                .textFieldStyle(.roundedBorder)
                .multilineTextAlignment(.center)
                .font(.system(size: 15, weight: .bold, design: .monospaced))
        }
    }

    private var sleepSheetBody: some View {
        VStack(alignment: .leading, spacing: 10) {
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 6), count: 4), spacing: 6) {
                ForEach([15, 30, 45, 60], id: \.self) { m in
                    Button("\(m)m") {
                        vm.setSleepTimer(minutes: m)
                        vm.activeSheet = .none
                    }
                    .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))
                }
            }
            HStack(spacing: 8) {
                TextField("Minutes", text: $vm.customSleepMins)
                    .textFieldStyle(.roundedBorder)
                Button("Set") {
                    if let m = Int(vm.customSleepMins), m > 0 {
                        vm.setSleepTimer(minutes: m)
                        vm.activeSheet = .none
                    }
                }
                .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
            }
            HStack(spacing: 8) {
                Button("Stop at End") {
                    vm.setSleepStopAtEnd(true)
                    vm.activeSheet = .none
                }
                .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))
                Spacer()
                Button("Turn Off") {
                    vm.setSleepTimer(minutes: 0)
                    vm.activeSheet = .none
                }
                .buttonStyle(NBActionButtonStyle(variant: .danger, compact: true))
            }
        }
    }

    private var chaptersSheetBody: some View {
        ScrollView {
            VStack(spacing: 6) {
                ForEach(vm.chapters) { ch in
                    Button {
                        vm.seekTo(ms: ch.startMs)
                        vm.activeSheet = .none
                    } label: {
                        HStack {
                            Text(ch.title).foregroundStyle(Color.white).lineLimit(1)
                            Spacer()
                            Text(NBMediaPlayerCore.millisToString(ch.startMs))
                                .font(.system(size: 11.5, design: .monospaced))
                                .foregroundStyle(NBTheme.brownLight)
                        }
                        .padding(8)
                        .background(NBTheme.obsidian.opacity(0.7))
                        .clipShape(RoundedRectangle(cornerRadius: 7))
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .frame(maxHeight: 240)
    }

    private var statsSheetBody: some View {
        VStack(spacing: 6) {
            statLine("Resolution", vm.stats.resolution)
            statLine("Frame Rate", vm.stats.frameRate)
            statLine("Video Codec", vm.stats.videoCodec)
            statLine("Audio Codec", vm.stats.audioCodec)
            statLine("Bitrate", vm.stats.bitrate)
            statLine("Buffered", vm.stats.buffered)
            statLine("Dropped Frames", "\(vm.stats.droppedFrames)")
            statLine("File Size", vm.stats.fileSize)
            statLine("Source", vm.stats.source)
        }
    }

    private func statLine(_ label: String, _ value: String) -> some View {
        HStack {
            Text(label)
                .font(.system(size: 12))
                .foregroundStyle(Color.white.opacity(0.62))
            Spacer()
            Text(value)
                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                .foregroundStyle(Color.white)
        }
        .padding(.vertical, 2)
    }

    private var libraryDrawer: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("Queue & Devices")
                    .font(.system(size: 14, weight: .bold))
                    .foregroundStyle(Color.white)
                Spacer()
                Button {
                    vm.showLibraryDrawer = false
                } label: {
                    Image(systemName: "xmark")
                }
                .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))
            }

            if !vm.queue.isEmpty {
                Text("PLAYLIST (\(vm.queue.count))")
                    .font(.system(size: 10, weight: .bold))
                    .foregroundStyle(Color.white.opacity(0.5))
                ScrollView {
                    VStack(spacing: 4) {
                        ForEach(Array(vm.queue.enumerated()), id: \.element.id) { idx, q in
                            Button {
                                vm.playIndex(idx)
                            } label: {
                                HStack(spacing: 8) {
                                    Image(systemName: q.isAudio ? "music.note" : "film")
                                        .foregroundStyle(idx == vm.currentIndex ? NBTheme.brownLight : Color.white.opacity(0.55))
                                    Text(q.title)
                                        .font(.system(size: 12, weight: idx == vm.currentIndex ? .bold : .regular))
                                        .foregroundStyle(Color.white)
                                        .lineLimit(1)
                                    Spacer()
                                }
                                .padding(.horizontal, 8)
                                .padding(.vertical, 6)
                                .background(idx == vm.currentIndex ? NBTheme.brown.opacity(0.35) : NBTheme.obsidian.opacity(0.55))
                                .clipShape(RoundedRectangle(cornerRadius: 7))
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                .frame(maxHeight: 150)
            }

            Divider().overlay(NBTheme.border.opacity(0.2))

            HStack(spacing: 6) {
                Button("Mac") {
                    vm.librarySource = "mac"
                    vm.libraryPath = ""
                    Task { await reloadLibrary(path: "") }
                }
                .buttonStyle(NBActionButtonStyle(variant: vm.librarySource == "mac" ? .brown : .subtleDark, compact: true))

                ForEach(client.peers.filter { $0.connected }) { p in
                    Button(p.name) {
                        vm.librarySource = "peer:\(p.peerId)"
                        vm.libraryPath = ""
                        Task { await reloadLibrary(path: "") }
                    }
                    .buttonStyle(NBActionButtonStyle(variant: vm.librarySource == "peer:\(p.peerId)" ? .brown : .subtleDark, compact: true))
                }
            }

            if !vm.libraryPath.isEmpty {
                Button {
                    let parent = (vm.libraryPath as NSString).deletingLastPathComponent
                    vm.libraryPath = parent == "/" ? "" : parent
                    Task { await reloadLibrary(path: vm.libraryPath) }
                } label: {
                    Label("Up One Level", systemImage: "arrow.uturn.backward")
                }
                .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))
            }

            if vm.libraryLoading {
                ProgressView().tint(NBTheme.brownLight).frame(maxWidth: .infinity, alignment: .center)
            } else {
                ScrollView {
                    VStack(spacing: 4) {
                        ForEach(vm.libraryEntries) { entry in
                            Button {
                                if entry.isDir {
                                    vm.libraryPath = entry.path
                                    Task { await reloadLibrary(path: entry.path) }
                                } else {
                                    playRemoteEntry(entry)
                                }
                            } label: {
                                HStack(spacing: 8) {
                                    Image(systemName: entry.isDir ? "folder.fill" : (NBMediaPlayerCore.isAudioFile(entry.name, mime: entry.mime) ? "music.note" : "film"))
                                        .foregroundStyle(entry.isDir ? NBTheme.brownLight : Color.white.opacity(0.8))
                                    VStack(alignment: .leading, spacing: 1) {
                                        Text(entry.name)
                                            .font(.system(size: 12, weight: .medium))
                                            .foregroundStyle(Color.white)
                                            .lineLimit(1)
                                        if !entry.isDir && entry.size > 0 {
                                            Text(NBMediaPlayerCore.formatBytes(entry.size))
                                                .font(.system(size: 10))
                                                .foregroundStyle(Color.white.opacity(0.5))
                                        }
                                    }
                                    Spacer()
                                }
                                .padding(.horizontal, 8)
                                .padding(.vertical, 6)
                                .background(NBTheme.obsidian.opacity(0.6))
                                .clipShape(RoundedRectangle(cornerRadius: 7))
                            }
                            .buttonStyle(.plain)
                        }
                        if vm.libraryEntries.isEmpty {
                            Text(client.hubOnline ? "No folders or playable media here." : "Start the NoBorders hub to browse shared devices.")
                                .font(.system(size: 11.5))
                                .foregroundStyle(Color.white.opacity(0.55))
                                .padding(.top, 12)
                        }
                    }
                }
            }
            Spacer(minLength: 0)
        }
        .padding(14)
        .background(NBTheme.charcoal.opacity(0.97))
        .overlay(Rectangle().frame(width: 1).foregroundStyle(NBTheme.brown.opacity(0.4)), alignment: .leading)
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
        for (idx, p) in playable.enumerated() {
            if let directUrl = client.mediaStreamURL(side: p.side, peerId: p.peerId, vpath: p.path) {
                let isMkv = NBMediaPlayerCore.fileExtension(of: p.name) == "mkv"
                let hlsUrl = isMkv ? client.mediaHlsURL(side: p.side, peerId: p.peerId, vpath: p.path) : nil
                let primaryUrl = hlsUrl ?? directUrl
                if p.id == entry.id { targetIdx = items.count }
                items.append(NBMediaItem(
                    id: p.id,
                    title: p.name,
                    url: primaryUrl,
                    directURL: directUrl,
                    fallbackURL: nil,
                    isAudio: NBMediaPlayerCore.isAudioFile(p.name, mime: p.mime),
                    sourceLabel: label,
                    fileSizeBytes: p.size > 0 ? p.size : nil
                ))
            }
            _ = idx
        }
        if !items.isEmpty {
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
