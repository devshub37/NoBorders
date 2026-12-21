import AVFoundation
import AVKit
import CoreMedia
import MediaPlayer
import SwiftUI
import UIKit
import UniformTypeIdentifiers

// MARK: - Shared Pure Player Logic (aligned with Android VlcPlayerCore.kt)

enum NBiOSMediaCore {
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

    static func fileExtension(of name: String) -> String {
        (name as NSString).pathExtension.lowercased()
    }

    static func isAudioFile(_ name: String, mime: String = "") -> Bool {
        mime.lowercased().hasPrefix("audio/") || audioExtensions.contains(fileExtension(of: name))
    }

    static func isVideoFile(_ name: String, mime: String = "") -> Bool {
        mime.lowercased().hasPrefix("video/") || videoExtensions.contains(fileExtension(of: name))
    }

    static func isMediaFile(_ name: String, mime: String = "") -> Bool {
        isVideoFile(name, mime: mime) || isAudioFile(name, mime: mime)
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
            return "-\(millisToString(max(0, lengthMs - timeMs)))"
        }
        return millisToString(lengthMs)
    }

    /// Exact VLC bi-cubic swipe seek formula (VideoTouchDelegate.doSeekTouch).
    static func computeSwipeSeekJumpMs(
        gestureSizeCm: Float,
        currentTimeMs: Int64,
        lengthMs: Int64
    ) -> Int64 {
        guard lengthMs > 0, abs(gestureSizeCm) >= 0.4 else { return 0 }
        let signVal: Double = gestureSizeCm >= 0 ? 1.0 : -1.0
        let raw = Int64(signVal * (600_000.0 * pow(Double(gestureSizeCm) / 8.0, 4.0) + 3_000.0))
        if raw > 0 && currentTimeMs + raw > lengthMs {
            return max(0, lengthMs - currentTimeMs)
        }
        if raw < 0 && currentTimeMs + raw < 0 {
            return -currentTimeMs
        }
        return raw
    }

    static func speedProgressToRate(_ progress: Int) -> Float {
        let p = max(0, min(200, progress))
        let coef = p < 100 ? 4.0 : 8.0
        let raw = Float(pow(coef, Double(p) / 100.0 - 1.0))
        return max(minSpeed, min(maxSpeed, raw))
    }

    static func rateToSpeedProgress(_ rate: Float) -> Int {
        let clamped = Double(max(minSpeed, min(maxSpeed, rate)))
        let coef = clamped < 1.0 ? 4.0 : 8.0
        let progress = 100.0 * (1.0 + log(clamped) / log(coef))
        return max(0, min(200, Int(progress.rounded())))
    }

    static func formatRateString(_ rate: Float) -> String {
        var formatted = String(format: "%.2f", rate)
        while formatted.contains(".") && (formatted.hasSuffix("0") || formatted.hasSuffix(".")) {
            formatted.removeLast()
        }
        return "\(formatted)x"
    }

    static func shouldResume(savedMs: Int64, durationMs: Int64) -> Bool {
        if savedMs < resumeMinMs { return false }
        if durationMs > 0 && savedMs >= durationMs - resumeEndMarginMs { return false }
        return true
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

    static func formatBitrate(bps: Double) -> String {
        let safe = max(0, bps)
        if safe >= 1_000_000 { return String(format: "%.2f Mbps", safe / 1_000_000) }
        if safe >= 1_000 { return String(format: "%.0f kbps", safe / 1_000) }
        return String(format: "%.0f bps", safe)
    }

    static func parseSubtitles(_ raw: String) -> [NBiOSSubtitleCue] {
        let normalized = raw
            .replacingOccurrences(of: "\u{FEFF}", with: "")
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
        var cues: [NBiOSSubtitleCue] = []
        for block in normalized.components(separatedBy: "\n\n") {
            let lines = block
                .split(separator: "\n", omittingEmptySubsequences: false)
                .map { String($0).trimmingCharacters(in: .whitespaces) }
            guard let tIdx = lines.firstIndex(where: { $0.contains("-->") }) else { continue }
            let parts = lines[tIdx].components(separatedBy: "-->")
            guard parts.count >= 2,
                  let startMs = parseTimestampMs(parts[0]),
                  let endMs = parseTimestampMs(parts[1].trimmingCharacters(in: .whitespaces).components(separatedBy: " ").first ?? parts[1]),
                  endMs > startMs else { continue }
            let txt = lines[(tIdx + 1)...]
                .filter { !$0.isEmpty }
                .joined(separator: "\n")
                .replacingOccurrences(of: "<[^>]+>", with: "", options: .regularExpression)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if !txt.isEmpty {
                cues.append(NBiOSSubtitleCue(startMs: startMs, endMs: endMs, text: txt))
            }
        }
        return cues.sorted { $0.startMs < $1.startMs }
    }

    private static func parseTimestampMs(_ raw: String) -> Int64? {
        let clean = raw.trimmingCharacters(in: .whitespacesAndNewlines).replacingOccurrences(of: ",", with: ".")
        let pieces = clean.components(separatedBy: ":")
        guard pieces.count == 2 || pieces.count == 3 else { return nil }
        let secSplit = pieces.last!.components(separatedBy: ".")
        guard let sec = Int64(secSplit[0]) else { return nil }
        let msRaw = secSplit.count > 1 ? secSplit[1].padding(toLength: 3, withPad: "0", startingAt: 0) : "0"
        let ms = Int64(msRaw.prefix(3)) ?? 0
        if pieces.count == 3 {
            guard let hr = Int64(pieces[0]), let min = Int64(pieces[1]) else { return nil }
            return (hr * 3600 + min * 60 + sec) * 1000 + ms
        }
        guard let min = Int64(pieces[0]) else { return nil }
        return (min * 60 + sec) * 1000 + ms
    }

    static func activeCue(in cues: [NBiOSSubtitleCue], atMs positionMs: Int64, delayUs: Int64) -> NBiOSSubtitleCue? {
        let shifted = positionMs - (delayUs / 1000)
        for cue in cues {
            if shifted >= cue.startMs && shifted <= cue.endMs { return cue }
            if cue.startMs > shifted { break }
        }
        return nil
    }
}

struct NBiOSSubtitleCue: Equatable {
    let startMs: Int64
    let endMs: Int64
    let text: String
}

struct NBiOSMediaEntry: Identifiable, Equatable {
    let id: String
    let url: URL
    let title: String
    let fileExtension: String
    let isAudio: Bool
    let tlsCertSha256: String

    init(url: URL, title: String, fileExtension: String, isAudio: Bool, tlsCertSha256: String) {
        self.id = url.absoluteString + "::" + title
        self.url = url
        self.title = title
        self.fileExtension = fileExtension
        self.isAudio = isAudio
        self.tlsCertSha256 = tlsCertSha256
    }
}

private struct NBiOSAbRepeat: Equatable {
    var active = false
    var startMs: Int64 = -1
    var stopMs: Int64 = -1

    mutating func step(currentMs: Int64) {
        let t = max(0, currentMs)
        if !active {
            active = true; startMs = t; stopMs = -1
        } else if stopMs < 0 {
            if t > startMs { stopMs = t } else { stopMs = startMs; startMs = t }
        } else {
            active = false; startMs = -1; stopMs = -1
        }
    }

    func shouldLoop(at posMs: Int64) -> Bool {
        active && startMs >= 0 && stopMs > startMs && posMs >= stopMs
    }
}

private enum NBiOSAspectMode: String, CaseIterable, Identifiable {
    case fit = "Fit"
    case fill = "Fill"
    case stretch = "Stretch"
    case ratio16x9 = "16:9"
    case ratio4x3 = "4:3"
    case ratio239x1 = "2.39:1"

    var id: String { rawValue }

    var gravity: AVLayerVideoGravity {
        switch self {
        case .fit, .ratio16x9, .ratio4x3, .ratio239x1: return .resizeAspect
        case .fill: return .resizeAspectFill
        case .stretch: return .resize
        }
    }

    var fixedRatio: CGFloat? {
        switch self {
        case .ratio16x9: return 16.0 / 9.0
        case .ratio4x3: return 4.0 / 3.0
        case .ratio239x1: return 2.39
        default: return nil
        }
    }

    func next() -> NBiOSAspectMode {
        let all = Self.allCases
        guard let idx = all.firstIndex(of: self) else { return .fit }
        return all[(idx + 1) % all.count]
    }
}

private enum NBiOSOverlaySheet: Equatable {
    case none, options, speed, resize, tracks, jump, sleep, chapters, stats, queue
}

private struct NBiOSTrackItem: Identifiable, Equatable {
    let id: String
    let title: String
    let option: AVMediaSelectionOption?
}

private struct NBiOSChapterItem: Identifiable, Equatable {
    let id: Int
    let title: String
    let startMs: Int64
}

// MARK: - View Model

@MainActor
private final class NBiOSMediaPlayerViewModel: ObservableObject {
    @Published var queue: [NBiOSMediaEntry]
    @Published var currentIndex: Int
    @Published var player: AVPlayer? = nil
    @Published var isPlaying = false
    @Published var isBuffering = true
    @Published var isLocked = false
    @Published var hudVisible = true
    @Published var showRemaining = false
    @Published var repeatOne = false
    @Published var playbackRate: Float = 1.0
    @Published var aspectMode: NBiOSAspectMode = .fit
    @Published var abRepeat = NBiOSAbRepeat()
    @Published var positionMs: Int64 = 0
    @Published var durationMs: Int64 = 0
    @Published var bufferedMs: Int64 = 0
    @Published var activeSheet: NBiOSOverlaySheet = .none
    @Published var bannerText: String? = nil
    @Published var gestureText: String? = nil
    @Published var errorText: String? = nil
    @Published var useSystemPlayer = false

    @Published var audioTracks: [NBiOSTrackItem] = []
    @Published var selectedAudioId = "default"
    @Published var subtitleTracks: [NBiOSTrackItem] = []
    @Published var selectedSubId = "off"
    @Published var externalCues: [NBiOSSubtitleCue] = []
    @Published var externalSubName: String? = nil
    @Published var activeSubText: String? = nil
    @Published var subDelayUs: Int64 = 0

    @Published var chapters: [NBiOSChapterItem] = []
    @Published var statsResolution = "—"
    @Published var statsFps = "—"
    @Published var statsVideoCodec = "—"
    @Published var statsAudioCodec = "—"
    @Published var statsBitrate = "—"
    @Published var statsDropped = 0

    @Published var sleepEndAt: Date? = nil
    @Published var sleepStopAtEnd = false
    @Published var sleepText: String? = nil

    private var assetLoader: PinnedTLSAssetLoader? = nil
    private var timeObserver: Any? = nil
    private var statusObservation: NSKeyValueObservation? = nil
    private var endObserver: NSObjectProtocol? = nil
    private var hudTask: Task<Void, Never>? = nil
    private var bannerTask: Task<Void, Never>? = nil
    private var sleepTask: Task<Void, Never>? = nil
    private var lastSavedSec: Int64 = -1
    private var isScrubbing = false
    private let volumeView = MPVolumeView(frame: .zero)

    var currentEntry: NBiOSMediaEntry {
        queue[max(0, min(currentIndex, queue.count - 1))]
    }

    init(queue: [NBiOSMediaEntry], startIndex: Int) {
        self.queue = queue
        self.currentIndex = max(0, min(startIndex, max(0, queue.count - 1)))
        self.showRemaining = UserDefaults.standard.bool(forKey: "nb.ios.player.show_remaining")
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .moviePlayback, options: [])
        try? AVAudioSession.sharedInstance().setActive(true)
        loadCurrent()
    }

    func teardown() {
        saveResume(force: true)
        hudTask?.cancel()
        bannerTask?.cancel()
        sleepTask?.cancel()
        if let endObserver {
            NotificationCenter.default.removeObserver(endObserver)
            self.endObserver = nil
        }
        statusObservation?.invalidate()
        statusObservation = nil
        if let timeObserver, let p = player {
            p.removeTimeObserver(timeObserver)
            self.timeObserver = nil
        }
        player?.pause()
        player = nil
        assetLoader?.invalidate()
        assetLoader = nil
    }

    func loadCurrent() {
        let entry = currentEntry
        saveResume(force: true)
        if let endObserver { NotificationCenter.default.removeObserver(endObserver); self.endObserver = nil }
        statusObservation?.invalidate(); statusObservation = nil
        if let timeObserver, let old = player { old.removeTimeObserver(timeObserver); self.timeObserver = nil }
        player?.pause()
        assetLoader?.invalidate()

        isBuffering = true
        errorText = nil
        positionMs = 0
        durationMs = 0
        bufferedMs = 0
        abRepeat = NBiOSAbRepeat()
        externalCues = []
        externalSubName = nil
        activeSubText = nil
        subDelayUs = 0
        audioTracks = []
        subtitleTracks = []
        selectedAudioId = "default"
        selectedSubId = "off"
        chapters = []
        lastSavedSec = -1
        statsResolution = "—"
        statsFps = "—"
        statsVideoCodec = "—"
        statsAudioCodec = "—"
        statsBitrate = "—"
        statsDropped = 0

        let built = HybridConnectionManager.makeAVPlayer(
            for: entry.url,
            fileExtension: entry.fileExtension,
            tlsCertSha256: entry.tlsCertSha256
        )
        assetLoader = built.loader
        let p = built.player
        p.automaticallyWaitsToMinimizeStalling = true
        if let item = p.currentItem {
            item.audioTimePitchAlgorithm = .timeDomain
            statusObservation = item.observe(\.status, options: [.initial, .new]) { [weak self] avItem, _ in
                Task { @MainActor in
                    guard let self else { return }
                    switch avItem.status {
                    case .readyToPlay:
                        self.isBuffering = false
                        let dur = avItem.duration.seconds
                        if dur.isFinite && dur > 0 {
                            self.durationMs = Int64(dur * 1000)
                        }
                        self.applyResumeIfAvailable(for: entry)
                        p.play()
                        p.rate = self.playbackRate
                        self.isPlaying = true
                        self.scheduleHudHide()
                        Task { await self.loadMetadata(asset: avItem.asset) }
                    case .failed:
                        self.isBuffering = false
                        self.isPlaying = false
                        self.errorText = avItem.error?.localizedDescription ?? "This format cannot be played natively on iOS."
                        self.hudVisible = true
                    default:
                        break
                    }
                }
            }
            endObserver = NotificationCenter.default.addObserver(
                forName: .AVPlayerItemDidPlayToEndTime,
                object: item,
                queue: .main
            ) { [weak self] _ in
                Task { @MainActor in self?.handleEnded() }
            }
        }

        player = p
        timeObserver = p.addPeriodicTimeObserver(
            forInterval: CMTime(seconds: 0.1, preferredTimescale: 600),
            queue: .main
        ) { [weak self] time in
            Task { @MainActor in
                guard let self else { return }
                if !self.isScrubbing && time.seconds.isFinite {
                    self.positionMs = max(0, Int64(time.seconds * 1000))
                }
                if let avItem = self.player?.currentItem {
                    let dur = avItem.duration.seconds
                    if dur.isFinite && dur > 0 { self.durationMs = Int64(dur * 1000) }
                    if let first = avItem.loadedTimeRanges.first?.timeRangeValue {
                        let end = CMTimeGetSeconds(first.start) + CMTimeGetSeconds(first.duration)
                        if end.isFinite { self.bufferedMs = max(0, Int64(end * 1000)) }
                    }
                    self.isBuffering = (self.player?.timeControlStatus == .waitingToPlayAtSpecifiedRate)
                    if let acc = avItem.accessLog()?.events.last {
                        if acc.indicatedBitrate > 0 {
                            self.statsBitrate = NBiOSMediaCore.formatBitrate(bps: acc.indicatedBitrate)
                        }
                        self.statsDropped = acc.numberOfDroppedVideoFrames
                    }
                }
                if self.abRepeat.shouldLoop(at: self.positionMs) {
                    self.seekTo(ms: self.abRepeat.startMs)
                }
                self.updateExternalSub()
                self.saveResume(force: false)
            }
        }
    }

    private func handleEnded() {
        clearResume()
        if sleepStopAtEnd {
            sleepStopAtEnd = false
            sleepText = nil
            isPlaying = false
            hudVisible = true
            showBanner("Sleep timer paused playback")
            return
        }
        if repeatOne {
            seekTo(ms: 0)
            player?.play()
            player?.rate = playbackRate
            isPlaying = true
            return
        }
        if currentIndex + 1 < queue.count {
            currentIndex += 1
            loadCurrent()
            return
        }
        isPlaying = false
        hudVisible = true
    }

    func togglePlay() {
        guard let p = player else { return }
        if isPlaying {
            p.pause()
            isPlaying = false
            hudVisible = true
            hudTask?.cancel()
            saveResume(force: true)
        } else {
            p.play()
            p.rate = playbackRate
            isPlaying = true
            scheduleHudHide()
        }
    }

    func seekRelative(ms delta: Int64) {
        let target = max(0, durationMs > 0 ? min(durationMs, positionMs + delta) : positionMs + delta)
        seekTo(ms: target)
        let s = delta / 1000
        showBanner(s >= 0 ? "+\(s)s" : "\(s)s")
        revealHud()
    }

    func seekTo(ms: Int64) {
        let clamped = max(0, durationMs > 0 ? min(durationMs, ms) : ms)
        positionMs = clamped
        player?.seek(to: CMTime(seconds: Double(clamped) / 1000.0, preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: .zero)
        updateExternalSub()
    }

    func beginScrub() { isScrubbing = true; hudTask?.cancel() }
    func endScrub(ms: Int64) { isScrubbing = false; seekTo(ms: ms); scheduleHudHide() }

    func playNext() {
        guard currentIndex + 1 < queue.count else { return }
        currentIndex += 1
        loadCurrent()
    }

    func playPrev() {
        if positionMs > 3000 { seekTo(ms: 0) }
        else if currentIndex > 0 { currentIndex -= 1; loadCurrent() }
    }

    func setRate(_ rate: Float, announce: Bool = true) {
        let target = max(NBiOSMediaCore.minSpeed, min(NBiOSMediaCore.maxSpeed, rate))
        playbackRate = target
        if isPlaying { player?.rate = target }
        if announce { showBanner("Speed \(NBiOSMediaCore.formatRateString(target))") }
    }

    func cycleAspect() {
        aspectMode = aspectMode.next()
        showBanner("Aspect: \(aspectMode.rawValue)")
    }

    func toggleRemaining() {
        showRemaining.toggle()
        UserDefaults.standard.set(showRemaining, forKey: "nb.ios.player.show_remaining")
    }

    func toggleAb() {
        abRepeat.step(currentMs: positionMs)
        if !abRepeat.active {
            showBanner("A–B repeat cleared")
        } else if abRepeat.stopMs < 0 {
            showBanner("A set at \(NBiOSMediaCore.millisToString(abRepeat.startMs))")
        } else {
            showBanner("Loop \(NBiOSMediaCore.millisToString(abRepeat.startMs))–\(NBiOSMediaCore.millisToString(abRepeat.stopMs))")
        }
    }

    func currentBrightness() -> CGFloat {
        let screen = UIApplication.shared.connectedScenes
            .compactMap { ($0 as? UIWindowScene)?.screen }
            .first ?? UIScreen.main
        return screen.brightness
    }

    func setBrightness(_ value: CGFloat) {
        let screen = UIApplication.shared.connectedScenes
            .compactMap { ($0 as? UIWindowScene)?.screen }
            .first ?? UIScreen.main
        let next = max(0.02, min(1.0, value))
        screen.brightness = next
        gestureText = "Brightness \(Int((next * 100).rounded()))%"
    }

    func currentVolume() -> Float {
        if let slider = volumeView.subviews.first(where: { $0 is UISlider }) as? UISlider {
            return slider.value
        }
        return player?.volume ?? 1.0
    }

    func setVolume(_ value: Float) {
        let next = max(0, min(1, value))
        if let slider = volumeView.subviews.first(where: { $0 is UISlider }) as? UISlider {
            slider.value = next
        } else if let p = player {
            p.volume = next
        }
        gestureText = "Volume \(Int((next * 100).rounded()))%"
    }

    func revealHud() {
        hudVisible = true
        scheduleHudHide()
    }

    func scheduleHudHide() {
        hudTask?.cancel()
        guard isPlaying && !isScrubbing && activeSheet == .none else { return }
        hudTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            guard let self, !Task.isCancelled else { return }
            if self.isPlaying && !self.isScrubbing && self.activeSheet == .none {
                self.hudVisible = false
            }
        }
    }

    func showBanner(_ text: String) {
        bannerText = text
        bannerTask?.cancel()
        bannerTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 1_700_000_000)
            guard let self, !Task.isCancelled else { return }
            self.bannerText = nil
        }
    }

    func setSleepMinutes(_ mins: Int) {
        sleepTask?.cancel()
        sleepStopAtEnd = false
        if mins <= 0 {
            sleepEndAt = nil
            sleepText = nil
            showBanner("Sleep timer off")
            return
        }
        sleepEndAt = Date().addingTimeInterval(TimeInterval(mins * 60))
        updateSleepText()
        showBanner("Sleep timer: \(mins)m")
        sleepTask = Task { [weak self] in
            while let self, !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                guard !Task.isCancelled, let end = self.sleepEndAt else { break }
                if end.timeIntervalSinceNow <= 0 {
                    self.sleepEndAt = nil
                    self.sleepText = nil
                    self.player?.pause()
                    self.isPlaying = false
                    self.hudVisible = true
                    self.showBanner("Sleep timer paused playback")
                    break
                }
                self.updateSleepText()
            }
        }
    }

    func setSleepAtEnd() {
        sleepTask?.cancel()
        sleepEndAt = nil
        sleepStopAtEnd = true
        sleepText = "End"
        showBanner("Will stop at end of media")
    }

    private func updateSleepText() {
        guard let end = sleepEndAt else { sleepText = sleepStopAtEnd ? "End" : nil; return }
        sleepText = NBiOSMediaCore.millisToString(Int64(max(0, end.timeIntervalSinceNow.rounded())) * 1000)
    }

    func selectAudio(_ track: NBiOSTrackItem) {
        selectedAudioId = track.id
        if let item = player?.currentItem,
           let group = item.asset.mediaSelectionGroup(forMediaCharacteristic: .audible) {
            item.select(track.option, in: group)
        }
        showBanner("Audio: \(track.title)")
    }

    func selectSubtitle(_ track: NBiOSTrackItem) {
        selectedSubId = track.id
        if track.id == "external" {
            if let item = player?.currentItem,
               let group = item.asset.mediaSelectionGroup(forMediaCharacteristic: .legible) {
                item.select(nil, in: group)
            }
            updateExternalSub()
            return
        }
        activeSubText = nil
        if let item = player?.currentItem,
           let group = item.asset.mediaSelectionGroup(forMediaCharacteristic: .legible) {
            item.select(track.option, in: group)
        }
        showBanner("Subtitles: \(track.title)")
    }

    func loadSubtitleURL(_ url: URL) {
        let didAccess = url.startAccessingSecurityScopedResource()
        defer { if didAccess { url.stopAccessingSecurityScopedResource() } }
        guard let data = try? Data(contentsOf: url),
              let raw = String(data: data, encoding: .utf8) ?? String(data: data, encoding: .isoLatin1) else {
            showBanner("Could not read subtitle")
            return
        }
        let cues = NBiOSMediaCore.parseSubtitles(raw)
        if cues.isEmpty { showBanner("No cues in \(url.lastPathComponent)"); return }
        externalCues = cues
        externalSubName = url.lastPathComponent
        selectedSubId = "external"
        updateExternalSub()
        showBanner("Loaded \(cues.count) cues")
    }

    func stepSubDelay(_ deltaUs: Int64) {
        subDelayUs += deltaUs
        updateExternalSub()
        showBanner(String(format: "Subtitle delay %+dms", subDelayUs / 1000))
    }

    private func updateExternalSub() {
        guard selectedSubId == "external", !externalCues.isEmpty else {
            if activeSubText != nil { activeSubText = nil }
            return
        }
        activeSubText = NBiOSMediaCore.activeCue(in: externalCues, atMs: positionMs, delayUs: subDelayUs)?.text
    }

    private func resumeKey(for entry: NBiOSMediaEntry) -> String {
        "nb.ios.resume.\(entry.title.hashValue)"
    }

    private func applyResumeIfAvailable(for entry: NBiOSMediaEntry) {
        let saved = Int64(UserDefaults.standard.integer(forKey: resumeKey(for: entry)))
        if NBiOSMediaCore.shouldResume(savedMs: saved, durationMs: durationMs) {
            seekTo(ms: saved)
            showBanner("Resumed at \(NBiOSMediaCore.millisToString(saved))")
        }
    }

    private func saveResume(force: Bool) {
        let sec = positionMs / 1000
        if !force && (sec == lastSavedSec || sec % 5 != 0) { return }
        lastSavedSec = sec
        if NBiOSMediaCore.shouldResume(savedMs: positionMs, durationMs: durationMs) {
            UserDefaults.standard.set(Int(positionMs), forKey: resumeKey(for: currentEntry))
        }
    }

    private func clearResume() {
        UserDefaults.standard.removeObject(forKey: resumeKey(for: currentEntry))
    }

    private func fourCC(_ code: FourCharCode) -> String {
        let bytes: [UInt8] = [
            UInt8((code >> 24) & 0xFF),
            UInt8((code >> 16) & 0xFF),
            UInt8((code >> 8) & 0xFF),
            UInt8(code & 0xFF)
        ]
        return String(bytes: bytes, encoding: .ascii)?.trimmingCharacters(in: .whitespaces) ?? "—"
    }

    private func loadMetadata(asset: AVAsset) async {
        if let vTrack = (try? await asset.loadTracks(withMediaType: .video))?.first {
            if let sz = try? await vTrack.load(.naturalSize),
               let tx = try? await vTrack.load(.preferredTransform) {
                let rect = CGRect(origin: .zero, size: sz).applying(tx)
                statsResolution = "\(Int(abs(rect.width))) × \(Int(abs(rect.height)))"
            }
            if let fps = try? await vTrack.load(.nominalFrameRate), fps > 0 {
                statsFps = String(format: "%.2f fps", fps)
            }
            if let bps = try? await vTrack.load(.estimatedDataRate), bps > 0 {
                statsBitrate = NBiOSMediaCore.formatBitrate(bps: Double(bps))
            }
            if let descs = try? await vTrack.load(.formatDescriptions), let first = descs.first {
                statsVideoCodec = fourCC(CMFormatDescriptionGetMediaSubType(first))
            }
        }
        if let aTrack = (try? await asset.loadTracks(withMediaType: .audio))?.first {
            if let descs = try? await aTrack.load(.formatDescriptions), let first = descs.first {
                statsAudioCodec = fourCC(CMFormatDescriptionGetMediaSubType(first))
            }
            if statsBitrate == "—", let bps = try? await aTrack.load(.estimatedDataRate), bps > 0 {
                statsBitrate = NBiOSMediaCore.formatBitrate(bps: Double(bps))
            }
        }
        if let audible = try? await asset.loadMediaSelectionGroup(for: .audible) {
            audioTracks = audible.options.enumerated().map { idx, opt in
                NBiOSTrackItem(id: "a_\(idx)", title: opt.displayName, option: opt)
            }
            if let def = audible.defaultOption, let m = audioTracks.first(where: { $0.option == def }) {
                selectedAudioId = m.id
            }
        }
        if let legible = try? await asset.loadMediaSelectionGroup(for: .legible) {
            var list: [NBiOSTrackItem] = [NBiOSTrackItem(id: "off", title: "Off", option: nil)]
            for (idx, opt) in legible.options.enumerated() {
                list.append(NBiOSTrackItem(id: "s_\(idx)", title: opt.displayName, option: opt))
            }
            subtitleTracks = list
        }
        if let locales = try? await asset.load(.availableChapterLocales), let loc = locales.first,
           let groups = try? await asset.loadChapterMetadataGroups(withTitleLocale: loc, containingItemsWithCommonKeys: [.commonKeyTitle]) {
            var chs: [NBiOSChapterItem] = []
            for (idx, grp) in groups.enumerated() {
                let titleItem = AVMetadataItem.metadataItems(from: grp.items, withKey: AVMetadataKey.commonKeyTitle, keySpace: .common).first
                let title = (try? await titleItem?.load(.stringValue)) ?? "Chapter \(idx + 1)"
                chs.append(NBiOSChapterItem(id: idx, title: title, startMs: Int64(max(0, grp.timeRange.start.seconds) * 1000)))
            }
            chapters = chs
        }
    }
}

// MARK: - AVPlayerLayer UIViewRepresentable

private final class NBiOSPlayerUIView: UIView {
    let playerLayer = AVPlayerLayer()
    var aspectMode: NBiOSAspectMode = .fit {
        didSet { setNeedsLayout() }
    }

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = UIColor(red: 17 / 255, green: 15 / 255, blue: 13 / 255, alpha: 1)
        playerLayer.videoGravity = .resizeAspect
        layer.addSublayer(playerLayer)
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    override func layoutSubviews() {
        super.layoutSubviews()
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        if let ratio = aspectMode.fixedRatio, bounds.width > 0, bounds.height > 0 {
            let cur = bounds.width / bounds.height
            if cur > ratio {
                let w = bounds.height * ratio
                playerLayer.frame = CGRect(x: (bounds.width - w) / 2, y: 0, width: w, height: bounds.height)
            } else {
                let h = bounds.width / ratio
                playerLayer.frame = CGRect(x: 0, y: (bounds.height - h) / 2, width: bounds.width, height: h)
            }
            playerLayer.videoGravity = .resize
        } else {
            playerLayer.frame = bounds
            playerLayer.videoGravity = aspectMode.gravity
        }
        CATransaction.commit()
    }
}

private struct NBiOSAVPlayerLayerView: UIViewRepresentable {
    let player: AVPlayer?
    let aspectMode: NBiOSAspectMode

    func makeUIView(context: Context) -> NBiOSPlayerUIView {
        let v = NBiOSPlayerUIView()
        v.playerLayer.player = player
        v.aspectMode = aspectMode
        return v
    }

    func updateUIView(_ uiView: NBiOSPlayerUIView, context: Context) {
        if uiView.playerLayer.player !== player { uiView.playerLayer.player = player }
        if uiView.aspectMode != aspectMode { uiView.aspectMode = aspectMode }
    }
}

private struct NBiOSSystemPlayerWrapper: UIViewControllerRepresentable {
    let player: AVPlayer?

    func makeUIViewController(context: Context) -> AVPlayerViewController {
        let vc = AVPlayerViewController()
        vc.player = player
        vc.allowsPictureInPicturePlayback = true
        return vc
    }

    func updateUIViewController(_ uiViewController: AVPlayerViewController, context: Context) {
        if uiViewController.player !== player { uiViewController.player = player }
    }
}

// MARK: - Fullscreen Media Player View

struct NoBordersMediaPlayerView: View {
    @Environment(\.dismiss) private var dismiss
    @StateObject private var vm: NBiOSMediaPlayerViewModel
    @State private var showingSubPicker = false
    @State private var scrubFraction: Double = 0
    @State private var isDraggingScrubber = false
    @State private var dragStartMs: Int64 = 0
    @State private var dragStartBrightness: CGFloat = 0.5
    @State private var dragStartVolume: Float = 1.0
    @State private var dragAxis: Int = 0 // 0 none, 1 horizontal, 2 vertical
    @State private var fastPlaying = false
    @State private var prevRateBeforeFast: Float = 1.0
    @State private var jumpH = "0"
    @State private var jumpM = "0"
    @State private var jumpS = "0"
    @State private var customSleepMins = "20"

    private let obsidian = Color(red: 17 / 255, green: 15 / 255, blue: 13 / 255)
    private let charcoal = Color(red: 30 / 255, green: 26 / 255, blue: 22 / 255)
    private let brown = Color(red: 125 / 255, green: 78 / 255, blue: 45 / 255)
    private let brownLight = Color(red: 198 / 255, green: 154 / 255, blue: 114 / 255)

    init(playlist: [NBiOSMediaEntry], startIndex: Int) {
        _vm = StateObject(wrappedValue: NBiOSMediaPlayerViewModel(queue: playlist, startIndex: startIndex))
    }

    var body: some View {
        ZStack {
            obsidian.ignoresSafeArea()

            if vm.useSystemPlayer {
                NBiOSSystemPlayerWrapper(player: vm.player)
                    .ignoresSafeArea()
                    .overlay(alignment: .topLeading) {
                        Button {
                            vm.useSystemPlayer = false
                        } label: {
                            Label("Custom Controls", systemImage: "slider.horizontal.3")
                                .font(.caption.weight(.semibold))
                                .padding(.horizontal, 12)
                                .padding(.vertical, 7)
                                .background(charcoal.opacity(0.9), in: Capsule())
                                .foregroundStyle(.white)
                        }
                        .padding(14)
                    }
            } else {
                stageAndGestures

                if let sub = vm.activeSubText, !sub.isEmpty {
                    VStack {
                        Spacer()
                        Text(sub)
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(.white)
                            .multilineTextAlignment(.center)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 6)
                            .background(Color.black.opacity(0.72), in: RoundedRectangle(cornerRadius: 8))
                            .padding(.horizontal, 20)
                            .padding(.bottom, vm.hudVisible ? 124 : 36)
                    }
                    .allowsHitTesting(false)
                }

                if vm.isBuffering && vm.errorText == nil {
                    ProgressView()
                        .tint(brownLight)
                        .scaleEffect(1.25)
                        .padding(16)
                        .background(Color.black.opacity(0.5), in: RoundedRectangle(cornerRadius: 12))
                }

                if let err = vm.errorText {
                    VStack(spacing: 12) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.title)
                            .foregroundStyle(brownLight)
                        Text("Cannot Play Media")
                            .font(.headline)
                            .foregroundStyle(.white)
                        Text(err)
                            .font(.caption)
                            .foregroundStyle(.white.opacity(0.72))
                            .multilineTextAlignment(.center)
                        Button("Close") { dismiss() }
                            .buttonStyle(.borderedProminent)
                            .tint(brown)
                    }
                    .padding(20)
                    .background(charcoal, in: RoundedRectangle(cornerRadius: 14))
                    .padding(.horizontal, 28)
                }

                if let toast = vm.gestureText ?? vm.bannerText {
                    VStack {
                        Text(toast)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 7)
                            .background(Color.black.opacity(0.78), in: Capsule())
                            .overlay(Capsule().stroke(brownLight.opacity(0.45), lineWidth: 1))
                            .padding(.top, 68)
                        Spacer()
                    }
                    .allowsHitTesting(false)
                }

                if vm.hudVisible {
                    hudLayer
                }

                if vm.activeSheet != .none {
                    overlaySheet
                }
            }
        }
        .statusBarHidden(!vm.hudVisible)
        .onDisappear { vm.teardown() }
        .fileImporter(
            isPresented: $showingSubPicker,
            allowedContentTypes: [UTType(filenameExtension: "srt"), UTType(filenameExtension: "vtt")].compactMap { $0 } + [.plainText],
            allowsMultipleSelection: false
        ) { result in
            if case .success(let urls) = result, let first = urls.first {
                vm.loadSubtitleURL(first)
            }
        }
    }

    private var stageAndGestures: some View {
        GeometryReader { geo in
            ZStack {
                if vm.currentEntry.isAudio {
                    VStack(spacing: 16) {
                        ZStack {
                            Circle()
                                .fill(brown.opacity(vm.isPlaying ? 0.28 : 0.14))
                                .frame(width: 144, height: 144)
                            Circle()
                                .stroke(brownLight.opacity(vm.isPlaying ? 0.7 : 0.3), lineWidth: 2)
                                .frame(width: 120, height: 120)
                            Image(systemName: "music.note")
                                .font(.system(size: 46, weight: .semibold))
                                .foregroundStyle(brownLight)
                        }
                        Text(vm.currentEntry.title)
                            .font(.title3.weight(.bold))
                            .foregroundStyle(.white)
                            .multilineTextAlignment(.center)
                            .padding(.horizontal, 28)
                        HStack(spacing: 8) {
                            Text(vm.currentEntry.fileExtension.uppercased())
                                .font(.caption2.weight(.bold))
                                .padding(.horizontal, 8).padding(.vertical, 3)
                                .background(charcoal, in: Capsule())
                                .foregroundStyle(brownLight)
                            if vm.queue.count > 1 {
                                Text("\(vm.currentIndex + 1) / \(vm.queue.count)")
                                    .font(.caption2.weight(.semibold))
                                    .padding(.horizontal, 8).padding(.vertical, 3)
                                    .background(Color.white.opacity(0.1), in: Capsule())
                                    .foregroundStyle(.white.opacity(0.8))
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(
                        RadialGradient(colors: [Color(red: 58 / 255, green: 36 / 255, blue: 22 / 255), obsidian], center: .center, startRadius: 30, endRadius: 420)
                    )
                } else {
                    NBiOSAVPlayerLayerView(player: vm.player, aspectMode: vm.aspectMode)
                        .ignoresSafeArea()
                }
            }
            .contentShape(Rectangle())
            .onTapGesture(count: 2) {
                if !vm.isLocked { vm.togglePlay() }
            }
            .onTapGesture(count: 1) {
                if vm.isLocked { vm.revealHud() }
                else {
                    vm.hudVisible.toggle()
                    if vm.hudVisible { vm.revealHud() }
                }
            }
            .onLongPressGesture(minimumDuration: 0.45, pressing: { pressing in
                guard !vm.isLocked else { return }
                if pressing && vm.isPlaying && !fastPlaying {
                    fastPlaying = true
                    prevRateBeforeFast = vm.playbackRate
                    vm.setRate(2.0, announce: false)
                    vm.gestureText = "2x Fast Play"
                } else if !pressing && fastPlaying {
                    fastPlaying = false
                    vm.setRate(prevRateBeforeFast, announce: false)
                    vm.gestureText = nil
                }
            }, perform: {})
            .gesture(
                DragGesture(minimumDistance: 16)
                    .onChanged { val in
                        guard !vm.isLocked else { return }
                        if dragAxis == 0 {
                            dragAxis = abs(val.translation.width) > abs(val.translation.height) ? 1 : 2
                            dragStartMs = vm.positionMs
                            dragStartBrightness = vm.currentBrightness()
                            dragStartVolume = vm.currentVolume()
                        }
                        if dragAxis == 1 && vm.durationMs > 0 {
                            let cm = Float(val.translation.width / 38.0)
                            let jump = NBiOSMediaCore.computeSwipeSeekJumpMs(gestureSizeCm: cm, currentTimeMs: dragStartMs, lengthMs: vm.durationMs)
                            let target = max(0, min(vm.durationMs, dragStartMs + jump))
                            vm.gestureText = "\(NBiOSMediaCore.millisToString(target)) (\(jump >= 0 ? "+" : "")\(jump / 1000)s)"
                        } else if dragAxis == 2 {
                            let delta = Float(-val.translation.height / max(220, geo.size.height * 0.7))
                            if val.startLocation.x < geo.size.width / 2 {
                                vm.setBrightness(dragStartBrightness + CGFloat(delta))
                            } else {
                                vm.setVolume(dragStartVolume + delta)
                            }
                        }
                    }
                    .onEnded { val in
                        guard !vm.isLocked else { return }
                        if dragAxis == 1 && vm.durationMs > 0 {
                            let cm = Float(val.translation.width / 38.0)
                            let jump = NBiOSMediaCore.computeSwipeSeekJumpMs(gestureSizeCm: cm, currentTimeMs: dragStartMs, lengthMs: vm.durationMs)
                            vm.seekTo(ms: dragStartMs + jump)
                        }
                        dragAxis = 0
                        vm.gestureText = nil
                    }
            )
            // Left / right double-tap edge overlays for ±10s skip
            .overlay {
                if !vm.isLocked {
                    HStack(spacing: 0) {
                        Color.clear
                            .contentShape(Rectangle())
                            .onTapGesture(count: 2) { vm.seekRelative(ms: -10_000) }
                            .onTapGesture(count: 1) { vm.hudVisible.toggle(); if vm.hudVisible { vm.revealHud() } }
                            .frame(width: geo.size.width * 0.28)
                        Spacer()
                        Color.clear
                            .contentShape(Rectangle())
                            .onTapGesture(count: 2) { vm.seekRelative(ms: 10_000) }
                            .onTapGesture(count: 1) { vm.hudVisible.toggle(); if vm.hudVisible { vm.revealHud() } }
                            .frame(width: geo.size.width * 0.28)
                    }
                }
            }
        }
    }

    private var hudLayer: some View {
        VStack {
            // Top bar
            HStack(spacing: 10) {
                Button { dismiss() } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 14, weight: .bold))
                        .foregroundStyle(.white)
                        .frame(width: 34, height: 34)
                        .background(charcoal.opacity(0.82), in: Circle())
                }

                VStack(alignment: .leading, spacing: 1) {
                    Text(vm.currentEntry.title)
                        .font(.subheadline.weight(.bold))
                        .foregroundStyle(.white)
                        .lineLimit(1)
                    HStack(spacing: 6) {
                        Text(vm.currentEntry.isAudio ? "Audio" : "Video")
                        if let s = vm.sleepText { Text("· Sleep \(s)").foregroundStyle(brownLight) }
                        if vm.abRepeat.active { Text("· A–B").foregroundStyle(brownLight) }
                    }
                    .font(.caption2)
                    .foregroundStyle(.white.opacity(0.68))
                }
                Spacer()

                if vm.isLocked {
                    Button {
                        vm.isLocked = false
                        vm.revealHud()
                    } label: {
                        Label("Unlock", systemImage: "lock.open.fill")
                            .font(.caption.weight(.bold))
                            .padding(.horizontal, 12).padding(.vertical, 7)
                            .background(brown, in: Capsule())
                            .foregroundStyle(.white)
                    }
                } else {
                    Button { vm.activeSheet = .queue } label: { hudIcon("list.bullet") }
                    Button { vm.useSystemPlayer = true } label: { hudIcon("pip.enter") }
                    Button { vm.activeSheet = .stats } label: { hudIcon("info.circle") }
                    Button { vm.activeSheet = .options } label: { hudIcon("ellipsis.circle") }
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .background(LinearGradient(colors: [Color.black.opacity(0.85), Color.black.opacity(0)], startPoint: .top, endPoint: .bottom))

            Spacer()

            if !vm.isLocked {
                VStack(spacing: 10) {
                    HStack(spacing: 10) {
                        Text(NBiOSMediaCore.millisToString(vm.positionMs))
                            .font(.caption.monospacedDigit().weight(.semibold))
                            .foregroundStyle(.white)
                            .frame(minWidth: 46, alignment: .trailing)

                        scrubber

                        Button { vm.toggleRemaining() } label: {
                            Text(NBiOSMediaCore.formatLengthDisplay(timeMs: vm.positionMs, lengthMs: vm.durationMs, showRemaining: vm.showRemaining))
                                .font(.caption.monospacedDigit().weight(.semibold))
                                .foregroundStyle(.white.opacity(0.85))
                                .frame(minWidth: 50, alignment: .leading)
                        }
                    }

                    HStack(spacing: 16) {
                        Button { vm.isLocked = true; vm.activeSheet = .none; vm.scheduleHudHide() } label: {
                            Image(systemName: "lock.fill").foregroundStyle(.white)
                        }
                        Spacer()
                        Button { vm.playPrev() } label: { Image(systemName: "backward.end.fill").foregroundStyle(vm.currentIndex > 0 ? .white : .white.opacity(0.35)) }
                        Button { vm.seekRelative(ms: -10_000) } label: { Image(systemName: "gobackward.10").font(.title3).foregroundStyle(.white) }
                        Button { vm.togglePlay() } label: {
                            Image(systemName: vm.isPlaying ? "pause.fill" : "play.fill")
                                .font(.title2.weight(.bold))
                                .foregroundStyle(.white)
                                .frame(width: 52, height: 52)
                                .background(brown, in: Circle())
                        }
                        Button { vm.seekRelative(ms: 10_000) } label: { Image(systemName: "goforward.10").font(.title3).foregroundStyle(.white) }
                        Button { vm.playNext() } label: { Image(systemName: "forward.end.fill").foregroundStyle(vm.currentIndex + 1 < vm.queue.count ? .white : .white.opacity(0.35)) }
                        Spacer()
                        Button { vm.cycleAspect() } label: {
                            Text(vm.aspectMode.rawValue)
                                .font(.caption2.weight(.bold))
                                .padding(.horizontal, 8).padding(.vertical, 5)
                                .background(vm.aspectMode == .fit ? charcoal : brown, in: Capsule())
                                .foregroundStyle(.white)
                        }
                    }

                    HStack(spacing: 8) {
                        chip(NBiOSMediaCore.formatRateString(vm.playbackRate), active: vm.playbackRate != 1.0) { vm.activeSheet = .speed }
                        chip("Subtitles", active: vm.selectedSubId != "off") { vm.activeSheet = .tracks }
                        chip("A–B", active: vm.abRepeat.active) { vm.toggleAb() }
                        chip("Sleep", active: vm.sleepText != nil) { vm.activeSheet = .sleep }
                    }
                }
                .padding(.horizontal, 16)
                .padding(.top, 22)
                .padding(.bottom, 16)
                .background(LinearGradient(colors: [Color.black.opacity(0), Color.black.opacity(0.9)], startPoint: .top, endPoint: .bottom))
            }
        }
    }

    private func hudIcon(_ system: String) -> some View {
        Image(systemName: system)
            .font(.system(size: 16, weight: .semibold))
            .foregroundStyle(.white)
            .frame(width: 34, height: 34)
            .background(charcoal.opacity(0.75), in: Circle())
    }

    private func chip(_ label: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(label)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.white)
                .padding(.horizontal, 11)
                .padding(.vertical, 5)
                .background(active ? brown : charcoal.opacity(0.88), in: Capsule())
                .overlay(Capsule().stroke(brownLight.opacity(active ? 0.8 : 0.3), lineWidth: 1))
        }
    }

    private var scrubber: some View {
        GeometryReader { geo in
            let w = max(1, geo.size.width)
            let p = vm.durationMs > 0 ? (isDraggingScrubber ? scrubFraction : Double(vm.positionMs) / Double(vm.durationMs)) : 0
            let b = vm.durationMs > 0 ? min(1, Double(vm.bufferedMs) / Double(vm.durationMs)) : 0
            let aFrac = vm.abRepeat.active && vm.abRepeat.startMs >= 0 && vm.durationMs > 0 ? min(1, Double(vm.abRepeat.startMs) / Double(vm.durationMs)) : -1
            let bFrac = vm.abRepeat.active && vm.abRepeat.stopMs >= 0 && vm.durationMs > 0 ? min(1, Double(vm.abRepeat.stopMs) / Double(vm.durationMs)) : -1
            ZStack(alignment: .leading) {
                Capsule().fill(Color.white.opacity(0.24)).frame(height: 5)
                Capsule().fill(Color.white.opacity(0.38)).frame(width: w * b, height: 5)
                if aFrac >= 0 && bFrac > aFrac {
                    Rectangle().fill(brownLight.opacity(0.55)).frame(width: max(2, w * (bFrac - aFrac)), height: 7).offset(x: w * aFrac)
                }
                Capsule().fill(brownLight).frame(width: max(0, min(w, w * p)), height: 5)
                if aFrac >= 0 { Rectangle().fill(Color.green).frame(width: 2.5, height: 13).offset(x: w * aFrac) }
                if bFrac >= 0 { Rectangle().fill(Color.orange).frame(width: 2.5, height: 13).offset(x: w * bFrac) }
                Circle().fill(.white).frame(width: 14, height: 14).offset(x: max(0, min(w - 14, w * p - 7)))
            }
            .frame(maxHeight: .infinity)
            .contentShape(Rectangle())
            .gesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { v in
                        guard vm.durationMs > 0 else { return }
                        if !isDraggingScrubber { isDraggingScrubber = true; vm.beginScrub() }
                        let f = max(0, min(1, v.location.x / w))
                        scrubFraction = f
                        vm.positionMs = Int64(f * Double(vm.durationMs))
                    }
                    .onEnded { v in
                        guard vm.durationMs > 0 else { return }
                        let f = max(0, min(1, v.location.x / w))
                        isDraggingScrubber = false
                        vm.endScrub(ms: Int64(f * Double(vm.durationMs)))
                    }
            )
        }
        .frame(height: 26)
    }

    private var overlaySheet: some View {
        ZStack {
            Color.black.opacity(0.45).ignoresSafeArea().onTapGesture { vm.activeSheet = .none }
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Text(sheetTitle).font(.headline).foregroundStyle(.white)
                    Spacer()
                    Button("Done") { vm.activeSheet = .none }
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(brownLight)
                }
                sheetBody
            }
            .padding(18)
            .frame(maxWidth: 380)
            .background(charcoal, in: RoundedRectangle(cornerRadius: 16))
            .overlay(RoundedRectangle(cornerRadius: 16).stroke(brownLight.opacity(0.35), lineWidth: 1))
            .padding(.horizontal, 20)
        }
    }

    private var sheetTitle: String {
        switch vm.activeSheet {
        case .options: return "Player Options"
        case .speed: return "Playback Speed"
        case .resize: return "Aspect Ratio"
        case .tracks: return "Audio & Subtitles"
        case .jump: return "Jump to Time"
        case .sleep: return "Sleep Timer"
        case .chapters: return "Chapters"
        case .stats: return "Media Info"
        case .queue: return "Playlist (\(vm.queue.count))"
        case .none: return ""
        }
    }

    @ViewBuilder
    private var sheetBody: some View {
        switch vm.activeSheet {
        case .options:
            VStack(spacing: 8) {
                optRow("Playback Speed", NBiOSMediaCore.formatRateString(vm.playbackRate)) { vm.activeSheet = .speed }
                optRow("Aspect Ratio", vm.aspectMode.rawValue) { vm.activeSheet = .resize }
                optRow("Audio & Subtitles", vm.externalSubName ?? (vm.selectedSubId == "off" ? "Off" : "On")) { vm.activeSheet = .tracks }
                optRow("Jump to Time", NBiOSMediaCore.millisToString(vm.positionMs)) { vm.activeSheet = .jump }
                optRow("Sleep Timer", vm.sleepText ?? "Off") { vm.activeSheet = .sleep }
                optRow("A–B Repeat", vm.abRepeat.active ? "Active" : "Off") { vm.toggleAb(); vm.activeSheet = .none }
                optRow("Repeat Current", vm.repeatOne ? "On" : "Off") { vm.repeatOne.toggle(); vm.activeSheet = .none }
                if !vm.chapters.isEmpty { optRow("Chapters", "\(vm.chapters.count)") { vm.activeSheet = .chapters } }
                optRow("Media Info", vm.statsResolution) { vm.activeSheet = .stats }
            }
        case .speed:
            VStack(spacing: 12) {
                Text(NBiOSMediaCore.formatRateString(vm.playbackRate))
                    .font(.title.monospacedDigit().weight(.bold))
                    .foregroundStyle(brownLight)
                Slider(
                    value: Binding(
                        get: { Double(NBiOSMediaCore.rateToSpeedProgress(vm.playbackRate)) },
                        set: { vm.setRate(NBiOSMediaCore.speedProgressToRate(Int($0.rounded())), announce: false) }
                    ),
                    in: 0...200
                )
                .tint(brownLight)
                LazyVGrid(columns: Array(repeating: GridItem(.flexible()), count: 4), spacing: 8) {
                    ForEach([Float(0.25), 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 4.0], id: \.self) { r in
                        Button(NBiOSMediaCore.formatRateString(r)) { vm.setRate(r) }
                            .font(.caption.weight(.bold))
                            .frame(maxWidth: .infinity).padding(.vertical, 8)
                            .background(abs(vm.playbackRate - r) < 0.02 ? brown : obsidian, in: RoundedRectangle(cornerRadius: 8))
                            .foregroundStyle(.white)
                    }
                }
            }
        case .resize:
            LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 8) {
                ForEach(NBiOSAspectMode.allCases) { m in
                    Button(m.rawValue) { vm.aspectMode = m; vm.activeSheet = .none }
                        .font(.subheadline.weight(.semibold))
                        .frame(maxWidth: .infinity).padding(.vertical, 10)
                        .background(vm.aspectMode == m ? brown : obsidian, in: RoundedRectangle(cornerRadius: 8))
                        .foregroundStyle(.white)
                }
            }
        case .tracks:
            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    if !vm.audioTracks.isEmpty {
                        Text("Audio").font(.caption.weight(.bold)).foregroundStyle(.white.opacity(0.6))
                        ForEach(vm.audioTracks) { t in
                            optRow(t.title, vm.selectedAudioId == t.id ? "✓" : "") { vm.selectAudio(t) }
                        }
                    }
                    HStack {
                        Text("Subtitles").font(.caption.weight(.bold)).foregroundStyle(.white.opacity(0.6))
                        Spacer()
                        Button("Load .srt / .vtt") { showingSubPicker = true }
                            .font(.caption.weight(.bold))
                            .foregroundStyle(brownLight)
                    }
                    if let name = vm.externalSubName {
                        optRow(name, vm.selectedSubId == "external" ? "✓" : "") {
                            vm.selectSubtitle(NBiOSTrackItem(id: "external", title: name, option: nil))
                        }
                        HStack {
                            Text("Delay").font(.caption).foregroundStyle(.white.opacity(0.75))
                            Spacer()
                            Button("−50ms") { vm.stepSubDelay(-50_000) }.font(.caption.weight(.bold)).foregroundStyle(.white)
                            Text(String(format: "%+dms", vm.subDelayUs / 1000)).font(.caption.monospacedDigit()).foregroundStyle(brownLight)
                            Button("+50ms") { vm.stepSubDelay(50_000) }.font(.caption.weight(.bold)).foregroundStyle(.white)
                        }
                    }
                    ForEach(vm.subtitleTracks) { t in
                        optRow(t.title, vm.selectedSubId == t.id ? "✓" : "") { vm.selectSubtitle(t) }
                    }
                }
            }
            .frame(maxHeight: 260)
        case .jump:
            VStack(spacing: 12) {
                HStack(spacing: 8) {
                    TextField("H", text: $jumpH).keyboardType(.numberPad).textFieldStyle(.roundedBorder)
                    TextField("M", text: $jumpM).keyboardType(.numberPad).textFieldStyle(.roundedBorder)
                    TextField("S", text: $jumpS).keyboardType(.numberPad).textFieldStyle(.roundedBorder)
                }
                Button("Jump") {
                    if let ms = NBiOSMediaCore.parseJumpToTimeMs(hours: jumpH, minutes: jumpM, seconds: jumpS) {
                        vm.seekTo(ms: ms)
                        vm.activeSheet = .none
                    }
                }
                .buttonStyle(.borderedProminent)
                .tint(brown)
            }
        case .sleep:
            VStack(spacing: 10) {
                LazyVGrid(columns: Array(repeating: GridItem(.flexible()), count: 4), spacing: 8) {
                    ForEach([15, 30, 45, 60], id: \.self) { m in
                        Button("\(m)m") { vm.setSleepMinutes(m); vm.activeSheet = .none }
                            .font(.subheadline.weight(.bold))
                            .frame(maxWidth: .infinity).padding(.vertical, 8)
                            .background(obsidian, in: RoundedRectangle(cornerRadius: 8))
                            .foregroundStyle(.white)
                    }
                }
                HStack {
                    TextField("Minutes", text: $customSleepMins).keyboardType(.numberPad).textFieldStyle(.roundedBorder)
                    Button("Set") {
                        if let m = Int(customSleepMins), m > 0 { vm.setSleepMinutes(m); vm.activeSheet = .none }
                    }
                    .buttonStyle(.borderedProminent).tint(brown)
                }
                HStack {
                    Button("Stop at End") { vm.setSleepAtEnd(); vm.activeSheet = .none }.foregroundStyle(brownLight)
                    Spacer()
                    Button("Turn Off") { vm.setSleepMinutes(0); vm.activeSheet = .none }.foregroundStyle(.red)
                }
                .font(.caption.weight(.semibold))
            }
        case .chapters:
            ScrollView {
                VStack(spacing: 6) {
                    ForEach(vm.chapters) { ch in
                        optRow(ch.title, NBiOSMediaCore.millisToString(ch.startMs)) {
                            vm.seekTo(ms: ch.startMs)
                            vm.activeSheet = .none
                        }
                    }
                }
            }.frame(maxHeight: 240)
        case .stats:
            VStack(spacing: 6) {
                statRow("Resolution", vm.statsResolution)
                statRow("Frame Rate", vm.statsFps)
                statRow("Video Codec", vm.statsVideoCodec)
                statRow("Audio Codec", vm.statsAudioCodec)
                statRow("Bitrate", vm.statsBitrate)
                statRow("Dropped Frames", "\(vm.statsDropped)")
            }
        case .queue:
            ScrollView {
                VStack(spacing: 6) {
                    ForEach(Array(vm.queue.enumerated()), id: \.element.id) { idx, q in
                        optRow(q.title, idx == vm.currentIndex ? "Playing" : (q.isAudio ? "Audio" : "Video")) {
                            vm.currentIndex = idx
                            vm.loadCurrent()
                            vm.activeSheet = .none
                        }
                    }
                }
            }.frame(maxHeight: 260)
        case .none:
            EmptyView()
        }
    }

    private func optRow(_ title: String, _ value: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack {
                Text(title).font(.subheadline.weight(.medium)).foregroundStyle(.white).lineLimit(1)
                Spacer()
                Text(value).font(.caption).foregroundStyle(brownLight)
            }
            .padding(.horizontal, 12).padding(.vertical, 9)
            .background(obsidian, in: RoundedRectangle(cornerRadius: 8))
        }
    }

    private func statRow(_ label: String, _ value: String) -> some View {
        HStack {
            Text(label).font(.caption).foregroundStyle(.white.opacity(0.65))
            Spacer()
            Text(value).font(.caption.monospacedDigit().weight(.semibold)).foregroundStyle(.white)
        }
    }
}
