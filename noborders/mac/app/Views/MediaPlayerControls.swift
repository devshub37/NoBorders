import AppKit
import AVFoundation
import SwiftUI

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

struct NBAVPlayerLayerView: NSViewRepresentable {
    let player: AVPlayer
    let aspectMode: NBMediaAspectMode

    func makeNSView(context: Context) -> NSView {
        let view = NBPlayerHostView()
        view.playerLayer.player = player
        view.aspectMode = aspectMode
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        guard let hostView = nsView as? NBPlayerHostView else { return }
        if hostView.playerLayer.player !== player {
            hostView.playerLayer.player = player
        }
        if hostView.aspectMode != aspectMode {
            hostView.aspectMode = aspectMode
        }
    }
}

// MARK: - HUD Overlay

struct NBMediaHudOverlay: View {
    @ObservedObject var vm: NBMediaPlayerViewModel
    let onOpenFile: () -> Void
    let onReloadLibrary: (String) -> Void

    var body: some View {
        VStack(spacing: 0) {
            // Top Bar
            HStack(spacing: 10) {
                Button(action: onOpenFile) {
                    Image(systemName: "folder.fill")
                        .font(.system(size: 13, weight: .semibold))
                }
                .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))
                .accessibilityLabel("Open media file")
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
                    CompactActionButton(variant: .brown, compact: true) {
                        vm.toggleLock()
                    } label: {
                        Label("Unlock", systemImage: "lock.open.fill")
                    }
                } else {
                    CompactActionButton(variant: vm.showLibraryDrawer ? .brown : .subtleDark, compact: true) {
                        vm.showLibraryDrawer.toggle()
                        if vm.showLibraryDrawer {
                            onReloadLibrary(vm.libraryPath)
                        }
                    } label: {
                        Label("Library", systemImage: "list.bullet")
                    }

                    CompactActionButton(variant: vm.alwaysOnTop ? .brown : .subtleDark, compact: true) {
                        vm.toggleAlwaysOnTop()
                    } label: {
                        Image(systemName: vm.alwaysOnTop ? "pin.fill" : "pin")
                    }
                    .accessibilityLabel(vm.alwaysOnTop ? "Unpin player from top" : "Float player above other windows")
                    .help("Float player above other windows")

                    CompactActionButton(variant: vm.activeSheet == .stats ? .brown : .subtleDark, compact: true) {
                        vm.activeSheet = vm.activeSheet == .stats ? .none : .stats
                    } label: {
                        Image(systemName: "info.circle")
                    }
                    .accessibilityLabel("Media info and stats")
                    .help("Media info & stats (I)")

                    CompactActionButton(variant: vm.activeSheet == .options ? .brown : .subtleDark, compact: true) {
                        vm.activeSheet = vm.activeSheet == .options ? .none : .options
                    } label: {
                        Image(systemName: "ellipsis.circle")
                    }
                    .accessibilityLabel("Player options")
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
                        .accessibilityLabel(vm.showRemaining ? "Remaining time" : "Total duration")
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
                        .accessibilityLabel(vm.isPlaying ? "Pause" : "Play")
                        .help("Play / Pause (Space)")

                        hudIconBtn("goforward.10", help: "Forward 10s (→)") { vm.seekRelative(deltaMs: 10_000) }
                        hudIconBtn("forward.end.fill", disabled: vm.currentIndex + 1 >= vm.queue.count, help: "Next") { vm.playNext() }

                        Spacer(minLength: 4)

                        CompactActionButton(NBMediaPlayerCore.formatRateString(vm.playbackRate), variant: vm.playbackRate == 1.0 ? .subtleDark : .brown, compact: true) {
                            vm.activeSheet = vm.activeSheet == .speed ? .none : .speed
                        }
                        .help("Playback speed ([ / ])")

                        CompactActionButton(vm.aspectMode.rawValue, variant: vm.aspectMode == .fit ? .subtleDark : .brown, compact: true) {
                            vm.cycleAspectMode()
                        }
                        .help("Aspect ratio (A)")

                        CompactActionButton(variant: vm.selectedSubtitleTrackId != "off" ? .brown : .subtleDark, compact: true) {
                            vm.activeSheet = vm.activeSheet == .tracks ? .none : .tracks
                        } label: {
                            Image(systemName: "captions.bubble")
                        }
                        .accessibilityLabel("Audio and subtitles")
                        .help("Audio & subtitles")

                        CompactActionButton(variant: .subtleDark, compact: true) {
                            vm.toggleMute()
                        } label: {
                            Image(systemName: vm.isMuted || vm.volume == 0 ? "speaker.slash.fill" : (vm.volume < 0.5 ? "speaker.wave.1.fill" : "speaker.wave.2.fill"))
                        }
                        .accessibilityLabel(vm.isMuted || vm.volume == 0 ? "Unmute" : "Mute")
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
                        .accessibilityLabel("Volume")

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
        .accessibilityLabel(help)
        .help(help)
    }

    private var scrubberBar: some View {
        GeometryReader { geo in
            let w = max(1, geo.size.width)
            let progress = vm.durationMs > 0
                ? (vm.isScrubbing ? vm.scrubFraction : Double(vm.positionMs) / Double(vm.durationMs))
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
                        if !vm.isScrubbing {
                            vm.beginScrubbing()
                        }
                        let frac = max(0, min(1, value.location.x / w))
                        vm.scrubFraction = frac
                        vm.positionMs = Int64(frac * Double(vm.durationMs))
                    }
                    .onEnded { value in
                        guard vm.durationMs > 0 else { return }
                        let frac = max(0, min(1, value.location.x / w))
                        vm.endScrubbing(targetMs: Int64(frac * Double(vm.durationMs)))
                    }
            )
            .accessibilityLabel("Playback position")
        }
        .frame(height: 24)
    }
}

// MARK: - Overlay Sheets

struct NBMediaOverlaySheetCard: View {
    @ObservedObject var vm: NBMediaPlayerViewModel

    var body: some View {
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
                    CompactActionButton("Close", variant: .subtleDark, compact: true) {
                        vm.activeSheet = .none
                    }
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
                CompactActionButton("Reset 1x", variant: .outline, compact: true) {
                    vm.applyPlaybackRate(1.0)
                }
            }
            Slider(
                value: Binding(
                    get: { Double(NBMediaPlayerCore.rateToSpeedProgress(vm.playbackRate)) },
                    set: { vm.applyPlaybackRate(NBMediaPlayerCore.speedProgressToRate(Int($0.rounded())), announce: false) }
                ),
                in: 0...200
            )
            .tint(NBTheme.brownLight)
            .accessibilityLabel("Playback speed")
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 6), count: 5), spacing: 6) {
                ForEach(presets, id: \.self) { rate in
                    CompactActionButton(NBMediaPlayerCore.formatRateString(rate), variant: abs(vm.playbackRate - rate) < 0.02 ? .brown : .subtleDark, compact: true) {
                        vm.applyPlaybackRate(rate)
                    }
                }
            }
        }
    }

    private var resizeSheetBody: some View {
        LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 8) {
            ForEach(NBMediaAspectMode.allCases) { mode in
                CompactActionButton(mode.rawValue, variant: vm.aspectMode == mode ? .brown : .subtleDark, compact: true) {
                    vm.aspectMode = mode
                    vm.showBanner("Aspect: \(mode.rawValue)")
                    vm.activeSheet = .none
                }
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
                CompactActionButton("Load .srt / .vtt…", variant: .brown, compact: true) {
                    vm.pickExternalSubtitle()
                }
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
                    CompactActionButton("-50ms", variant: .subtleDark, compact: true) {
                        vm.stepSubDelay(deltaUs: -50_000)
                    }
                    Text(String(format: "%+dms", vm.subDelayUs / 1000))
                        .font(.system(size: 12, weight: .semibold, design: .monospaced))
                        .foregroundStyle(NBTheme.brownLight)
                        .frame(minWidth: 56)
                    CompactActionButton("+50ms", variant: .subtleDark, compact: true) {
                        vm.stepSubDelay(deltaUs: 50_000)
                    }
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
                CompactActionButton("Jump", variant: .brown, compact: true) {
                    if let ms = NBMediaPlayerCore.parseJumpToTimeMs(hours: vm.jumpHours, minutes: vm.jumpMinutes, seconds: vm.jumpSeconds) {
                        vm.seekTo(ms: ms)
                        vm.activeSheet = .none
                    }
                }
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
                    CompactActionButton("\(m)m", variant: .subtleDark, compact: true) {
                        vm.setSleepTimer(minutes: m)
                        vm.activeSheet = .none
                    }
                }
            }
            HStack(spacing: 8) {
                TextField("Minutes", text: $vm.customSleepMins)
                    .textFieldStyle(.roundedBorder)
                CompactActionButton("Set", variant: .brown, compact: true) {
                    if let m = Int(vm.customSleepMins), m > 0 {
                        vm.setSleepTimer(minutes: m)
                        vm.activeSheet = .none
                    }
                }
            }
            HStack(spacing: 8) {
                CompactActionButton("Stop at End", variant: .subtleDark, compact: true) {
                    vm.setSleepStopAtEnd(true)
                    vm.activeSheet = .none
                }
                Spacer()
                CompactActionButton("Turn Off", variant: .danger, compact: true) {
                    vm.setSleepTimer(minutes: 0)
                    vm.activeSheet = .none
                }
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
}

// MARK: - Library Drawer

struct NBMediaLibraryDrawer: View {
    @ObservedObject var vm: NBMediaPlayerViewModel
    @ObservedObject var client: NoBordersHubClient
    let onReloadLibrary: (String) -> Void
    let onPlayRemoteEntry: (NBRemoteEntryItem) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("Queue & Devices")
                    .font(.system(size: 14, weight: .bold))
                    .foregroundStyle(Color.white)
                Spacer()
                CompactActionButton(variant: .subtleDark, compact: true) {
                    vm.showLibraryDrawer = false
                } label: {
                    Image(systemName: "xmark")
                }
                .accessibilityLabel("Close library drawer")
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

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    CompactActionButton("Mac", variant: vm.librarySource == "mac" ? .brown : .subtleDark, compact: true) {
                        vm.librarySource = "mac"
                        vm.libraryPath = ""
                        onReloadLibrary("")
                    }

                    ForEach(client.peers.filter { $0.connected }) { p in
                        CompactActionButton(p.name, variant: vm.librarySource == "peer:\(p.peerId)" ? .brown : .subtleDark, compact: true) {
                            vm.librarySource = "peer:\(p.peerId)"
                            vm.libraryPath = ""
                            onReloadLibrary("")
                        }
                    }
                }
            }

            if !vm.libraryPath.isEmpty {
                CompactActionButton(variant: .subtleDark, compact: true) {
                    let parent = (vm.libraryPath as NSString).deletingLastPathComponent
                    vm.libraryPath = parent == "/" ? "" : parent
                    onReloadLibrary(vm.libraryPath)
                } label: {
                    Label("Up One Level", systemImage: "arrow.uturn.backward")
                }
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
                                    onReloadLibrary(entry.path)
                                } else {
                                    onPlayRemoteEntry(entry)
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
}
