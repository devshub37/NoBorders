import AVFoundation
import CoreMedia
import UIKit

@MainActor
final class NBiOSMediaPlayerViewModel: ObservableObject {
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

    private let resolveMediaURL: ((NBiOSMediaEntry) async throws -> URL)?
    private var assetLoader: PinnedTLSAssetLoader? = nil
    private var timeObserver: Any? = nil
    private var statusObservation: NSKeyValueObservation? = nil
    private var endObserver: NSObjectProtocol? = nil
    private var hudTask: Task<Void, Never>? = nil
    private var bannerTask: Task<Void, Never>? = nil
    private var sleepTask: Task<Void, Never>? = nil
    private var loadTask: Task<Void, Never>? = nil
    private var metadataTask: Task<Void, Never>? = nil
    private var audioSelectionTask: Task<Void, Never>? = nil
    private var subtitleSelectionTask: Task<Void, Never>? = nil
    private var lastSavedSec: Int64 = -1
    private var isScrubbing = false
    private var loadGeneration: Int = 0
    private var tokenRefreshAttempted = false
    private var pendingResumeAfterRefreshMs: Int64? = nil
    private var audioSelectionGroup: AVMediaSelectionGroup? = nil
    private var legibleSelectionGroup: AVMediaSelectionGroup? = nil

    var currentEntry: NBiOSMediaEntry {
        queue[max(0, min(currentIndex, queue.count - 1))]
    }

    init(
        queue: [NBiOSMediaEntry],
        startIndex: Int,
        resolveMediaURL: ((NBiOSMediaEntry) async throws -> URL)? = nil
    ) {
        self.queue = queue
        self.currentIndex = max(0, min(startIndex, max(0, queue.count - 1)))
        self.resolveMediaURL = resolveMediaURL
        self.showRemaining = UserDefaults.standard.bool(forKey: "nb.ios.player.show_remaining")
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .moviePlayback, options: [])
        try? AVAudioSession.sharedInstance().setActive(true)
        loadCurrent()
    }

    deinit {
        assetLoader?.invalidate()
    }

    func teardown() {
        loadGeneration += 1
        saveResume(force: true)
        loadTask?.cancel()
        loadTask = nil
        metadataTask?.cancel()
        metadataTask = nil
        audioSelectionTask?.cancel()
        audioSelectionTask = nil
        subtitleSelectionTask?.cancel()
        subtitleSelectionTask = nil
        hudTask?.cancel()
        bannerTask?.cancel()
        sleepTask?.cancel()
        cleanupPlayerObservers()
        player?.pause()
        player = nil
        assetLoader?.invalidate()
        assetLoader = nil
    }

    private func cleanupPlayerObservers() {
        if let endObserver {
            NotificationCenter.default.removeObserver(endObserver)
            self.endObserver = nil
        }
        statusObservation?.invalidate()
        statusObservation = nil
        if let timeObserver, let old = player {
            old.removeTimeObserver(timeObserver)
            self.timeObserver = nil
        }
    }

    func loadCurrent(isTokenRefresh: Bool = false) {
        loadGeneration += 1
        let expectedGen = loadGeneration
        let entry = currentEntry
        let expectedIndex = currentIndex
        if !isTokenRefresh {
            saveResume(force: true)
            tokenRefreshAttempted = false
            pendingResumeAfterRefreshMs = nil
        }
        loadTask?.cancel()
        loadTask = nil
        metadataTask?.cancel()
        metadataTask = nil
        audioSelectionTask?.cancel()
        audioSelectionTask = nil
        subtitleSelectionTask?.cancel()
        subtitleSelectionTask = nil
        cleanupPlayerObservers()
        player?.pause()
        assetLoader?.invalidate()
        assetLoader = nil
        audioSelectionGroup = nil
        legibleSelectionGroup = nil

        isBuffering = true
        errorText = nil
        if !isTokenRefresh {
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
        }

        if let resolver = resolveMediaURL, entry.vpath != nil {
            loadTask = Task { @MainActor [weak self] in
                guard let self else { return }
                do {
                    let resolvedUrl = try await resolver(entry)
                    guard !Task.isCancelled, self.loadGeneration == expectedGen, self.currentIndex == expectedIndex else { return }
                    self.startPlayback(entry: entry, playbackUrl: resolvedUrl, generation: expectedGen)
                } catch {
                    guard !Task.isCancelled, self.loadGeneration == expectedGen, self.currentIndex == expectedIndex else { return }
                    self.isBuffering = false
                    self.isPlaying = false
                    self.errorText = error.localizedDescription
                    self.hudVisible = true
                }
            }
        } else {
            startPlayback(entry: entry, playbackUrl: entry.url, generation: expectedGen)
        }
    }

    private func startPlayback(entry: NBiOSMediaEntry, playbackUrl: URL, generation: Int) {
        guard generation == loadGeneration else { return }
        let effectiveSha = playbackUrl.isFileURL ? "" : entry.tlsCertSha256
        let built = HybridConnectionManager.makeAVPlayer(
            for: playbackUrl,
            fileExtension: entry.fileExtension,
            tlsCertSha256: effectiveSha
        )
        assetLoader = built.loader
        let p = built.player
        p.automaticallyWaitsToMinimizeStalling = true
        if let item = p.currentItem {
            item.audioTimePitchAlgorithm = .timeDomain
            statusObservation = item.observe(\.status, options: [.initial, .new]) { [weak self] avItem, _ in
                Task { @MainActor in
                    guard let self, self.loadGeneration == generation, self.player === p else { return }
                    switch avItem.status {
                    case .readyToPlay:
                        self.isBuffering = false
                        let dur = avItem.duration.seconds
                        if dur.isFinite && dur > 0 {
                            self.durationMs = Int64(dur * 1000)
                        }
                        if let resumeMs = self.pendingResumeAfterRefreshMs, resumeMs > 0 {
                            self.pendingResumeAfterRefreshMs = nil
                            self.seekTo(ms: resumeMs)
                        } else {
                            self.applyResumeIfAvailable(for: entry)
                        }
                        p.play()
                        p.rate = self.playbackRate
                        self.isPlaying = true
                        self.scheduleHudHide()
                        self.metadataTask?.cancel()
                        self.metadataTask = Task { @MainActor [weak self] in
                            await self?.loadMetadata(asset: avItem.asset, generation: generation)
                        }
                    case .failed:
                        if self.resolveMediaURL != nil,
                           entry.vpath != nil,
                           !self.tokenRefreshAttempted,
                           Self.isAuthOrExpiredError(avItem) {
                            self.tokenRefreshAttempted = true
                            self.pendingResumeAfterRefreshMs = self.positionMs
                            self.loadCurrent(isTokenRefresh: true)
                            return
                        }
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
                Task { @MainActor in
                    guard let self, self.loadGeneration == generation else { return }
                    self.handleEnded()
                }
            }
        }

        player = p
        timeObserver = p.addPeriodicTimeObserver(
            forInterval: CMTime(seconds: 0.1, preferredTimescale: 600),
            queue: .main
        ) { [weak self] time in
            Task { @MainActor in
                guard let self, self.loadGeneration == generation, self.player === p else { return }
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

    private static func isAuthOrExpiredError(_ item: AVPlayerItem) -> Bool {
        if let nsErr = item.error as? NSError {
            if nsErr.code == 401 || nsErr.code == 403 || nsErr.code == -12938 {
                return true
            }
        }
        if let events = item.errorLog()?.events {
            for ev in events where ev.errorStatusCode == 401 || ev.errorStatusCode == 403 || ev.errorStatusCode == -12938 {
                return true
            }
        }
        return false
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

    private func activeWindowScreen() -> UIScreen? {
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        return (scenes.first(where: { $0.activationState == .foregroundActive }) ?? scenes.first)?.screen
    }

    func currentBrightness() -> CGFloat {
        activeWindowScreen()?.brightness ?? 0.5
    }

    func setBrightness(_ value: CGFloat) {
        let next = max(0.02, min(1.0, value))
        if let screen = activeWindowScreen() {
            screen.brightness = next
        }
        gestureText = "Brightness \(Int((next * 100).rounded()))%"
    }

    func currentVolume() -> Float {
        player?.volume ?? 1.0
    }

    func setVolume(_ value: Float) {
        let next = max(0, min(1, value))
        player?.volume = next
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
        audioSelectionTask?.cancel()
        audioSelectionTask = nil
        selectedAudioId = track.id
        if let item = player?.currentItem {
            if let group = audioSelectionGroup {
                item.select(track.option, in: group)
            } else {
                audioSelectionTask = Task { @MainActor [weak self] in
                    guard let self,
                          !Task.isCancelled,
                          self.player?.currentItem === item else { return }
                    let group = try? await item.asset.loadMediaSelectionGroup(for: .audible)
                    guard !Task.isCancelled,
                          self.player?.currentItem === item,
                          let group else { return }
                    self.audioSelectionGroup = group
                    if self.selectedAudioId == track.id {
                        item.select(track.option, in: group)
                    }
                }
            }
        }
        showBanner("Audio: \(track.title)")
    }

    func selectSubtitle(_ track: NBiOSTrackItem) {
        subtitleSelectionTask?.cancel()
        subtitleSelectionTask = nil
        selectedSubId = track.id
        let selectedOption = track.id == "external" ? nil : track.option
        if let item = player?.currentItem {
            if let group = legibleSelectionGroup {
                item.select(selectedOption, in: group)
            } else {
                subtitleSelectionTask = Task { @MainActor [weak self] in
                    guard let self,
                          !Task.isCancelled,
                          self.player?.currentItem === item else { return }
                    let group = try? await item.asset.loadMediaSelectionGroup(for: .legible)
                    guard !Task.isCancelled,
                          self.player?.currentItem === item,
                          let group else { return }
                    self.legibleSelectionGroup = group
                    if self.selectedSubId == track.id {
                        item.select(selectedOption, in: group)
                    }
                }
            }
        }
        if track.id == "external" {
            updateExternalSub()
            return
        }
        activeSubText = nil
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
        NBiOSMediaCore.resumeKey(for: entry)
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

    private func isCurrentAsset(_ asset: AVAsset, generation: Int) -> Bool {
        !Task.isCancelled && loadGeneration == generation && player?.currentItem?.asset === asset
    }

    private func loadMetadata(asset: AVAsset, generation: Int) async {
        guard isCurrentAsset(asset, generation: generation) else { return }
        if let vTrack = (try? await asset.loadTracks(withMediaType: .video))?.first {
            guard isCurrentAsset(asset, generation: generation) else { return }
            if let sz = try? await vTrack.load(.naturalSize),
               let tx = try? await vTrack.load(.preferredTransform) {
                guard isCurrentAsset(asset, generation: generation) else { return }
                let rect = CGRect(origin: .zero, size: sz).applying(tx)
                statsResolution = "\(Int(abs(rect.width))) × \(Int(abs(rect.height)))"
            }
            guard isCurrentAsset(asset, generation: generation) else { return }
            if let fps = try? await vTrack.load(.nominalFrameRate), fps > 0 {
                guard isCurrentAsset(asset, generation: generation) else { return }
                statsFps = String(format: "%.2f fps", fps)
            }
            guard isCurrentAsset(asset, generation: generation) else { return }
            if let bps = try? await vTrack.load(.estimatedDataRate), bps > 0 {
                guard isCurrentAsset(asset, generation: generation) else { return }
                statsBitrate = NBiOSMediaCore.formatBitrate(bps: Double(bps))
            }
            guard isCurrentAsset(asset, generation: generation) else { return }
            if let descs = try? await vTrack.load(.formatDescriptions), let first = descs.first {
                guard isCurrentAsset(asset, generation: generation) else { return }
                statsVideoCodec = fourCC(CMFormatDescriptionGetMediaSubType(first))
            }
        }
        guard isCurrentAsset(asset, generation: generation) else { return }
        if let aTrack = (try? await asset.loadTracks(withMediaType: .audio))?.first {
            guard isCurrentAsset(asset, generation: generation) else { return }
            if let descs = try? await aTrack.load(.formatDescriptions), let first = descs.first {
                guard isCurrentAsset(asset, generation: generation) else { return }
                statsAudioCodec = fourCC(CMFormatDescriptionGetMediaSubType(first))
            }
            guard isCurrentAsset(asset, generation: generation) else { return }
            if statsBitrate == "—", let bps = try? await aTrack.load(.estimatedDataRate), bps > 0 {
                guard isCurrentAsset(asset, generation: generation) else { return }
                statsBitrate = NBiOSMediaCore.formatBitrate(bps: Double(bps))
            }
        }
        guard isCurrentAsset(asset, generation: generation) else { return }
        if let audible = try? await asset.loadMediaSelectionGroup(for: .audible) {
            guard isCurrentAsset(asset, generation: generation) else { return }
            audioSelectionGroup = audible
            audioTracks = audible.options.enumerated().map { idx, opt in
                NBiOSTrackItem(id: "a_\(idx)", title: opt.displayName, option: opt)
            }
            if let def = audible.defaultOption, let m = audioTracks.first(where: { $0.option == def }) {
                selectedAudioId = m.id
            }
        }
        guard isCurrentAsset(asset, generation: generation) else { return }
        if let legible = try? await asset.loadMediaSelectionGroup(for: .legible) {
            guard isCurrentAsset(asset, generation: generation) else { return }
            legibleSelectionGroup = legible
            var list: [NBiOSTrackItem] = [NBiOSTrackItem(id: "off", title: "Off", option: nil)]
            for (idx, opt) in legible.options.enumerated() {
                list.append(NBiOSTrackItem(id: "s_\(idx)", title: opt.displayName, option: opt))
            }
            subtitleTracks = list
        }
        guard isCurrentAsset(asset, generation: generation) else { return }
        if let locales = try? await asset.load(.availableChapterLocales), let loc = locales.first,
           let groups = try? await asset.loadChapterMetadataGroups(withTitleLocale: loc, containingItemsWithCommonKeys: [.commonKeyTitle]) {
            guard isCurrentAsset(asset, generation: generation) else { return }
            var chs: [NBiOSChapterItem] = []
            for (idx, grp) in groups.enumerated() {
                let titleItem = AVMetadataItem.metadataItems(from: grp.items, withKey: AVMetadataKey.commonKeyTitle, keySpace: .common).first
                let title = (try? await titleItem?.load(.stringValue)) ?? "Chapter \(idx + 1)"
                guard isCurrentAsset(asset, generation: generation) else { return }
                chs.append(NBiOSChapterItem(id: idx, title: title, startMs: Int64(max(0, grp.timeRange.start.seconds) * 1000)))
            }
            chapters = chs
        }
    }
}
