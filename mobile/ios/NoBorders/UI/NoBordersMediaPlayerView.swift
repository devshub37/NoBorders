import SwiftUI
import UniformTypeIdentifiers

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

    init(
        playlist: [NBiOSMediaEntry],
        startIndex: Int,
        resolveMediaURL: ((NBiOSMediaEntry) async throws -> URL)? = nil
    ) {
        _vm = StateObject(
            wrappedValue: NBiOSMediaPlayerViewModel(
                queue: playlist,
                startIndex: startIndex,
                resolveMediaURL: resolveMediaURL
            )
        )
    }

    var body: some View {
        ZStack {
            NBiOSPlayerPalette.obsidian.ignoresSafeArea()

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
                                .background(NBiOSPlayerPalette.charcoal.opacity(0.9), in: Capsule())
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
                        .tint(NBiOSPlayerPalette.brownLight)
                        .scaleEffect(1.25)
                        .padding(16)
                        .background(Color.black.opacity(0.5), in: RoundedRectangle(cornerRadius: 12))
                }

                if let err = vm.errorText {
                    VStack(spacing: 12) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.title)
                            .foregroundStyle(NBiOSPlayerPalette.brownLight)
                        Text("Cannot Play Media")
                            .font(.headline)
                            .foregroundStyle(.white)
                        Text(err)
                            .font(.caption)
                            .foregroundStyle(.white.opacity(0.72))
                            .multilineTextAlignment(.center)
                        Button("Close") { dismiss() }
                            .buttonStyle(.borderedProminent)
                            .tint(NBiOSPlayerPalette.brown)
                    }
                    .padding(20)
                    .background(NBiOSPlayerPalette.charcoal, in: RoundedRectangle(cornerRadius: 14))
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
                            .overlay(Capsule().stroke(NBiOSPlayerPalette.brownLight.opacity(0.45), lineWidth: 1))
                            .padding(.top, 68)
                        Spacer()
                    }
                    .allowsHitTesting(false)
                }

                if vm.hudVisible {
                    hudLayer
                }

                if vm.activeSheet != .none {
                    NBiOSPlayerOverlaySheet(
                        vm: vm,
                        showingSubPicker: $showingSubPicker,
                        jumpH: $jumpH,
                        jumpM: $jumpM,
                        jumpS: $jumpS,
                        customSleepMins: $customSleepMins
                    )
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
                                .fill(NBiOSPlayerPalette.brown.opacity(vm.isPlaying ? 0.28 : 0.14))
                                .frame(width: 144, height: 144)
                            Circle()
                                .stroke(NBiOSPlayerPalette.brownLight.opacity(vm.isPlaying ? 0.7 : 0.3), lineWidth: 2)
                                .frame(width: 120, height: 120)
                            Image(systemName: "music.note")
                                .font(.system(size: 46, weight: .semibold))
                                .foregroundStyle(NBiOSPlayerPalette.brownLight)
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
                                .background(NBiOSPlayerPalette.charcoal, in: Capsule())
                                .foregroundStyle(NBiOSPlayerPalette.brownLight)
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
                        RadialGradient(
                            colors: [Color(red: 58 / 255, green: 36 / 255, blue: 22 / 255), NBiOSPlayerPalette.obsidian],
                            center: .center,
                            startRadius: 30,
                            endRadius: 420
                        )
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
            HStack(spacing: 10) {
                Button { dismiss() } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 14, weight: .bold))
                        .foregroundStyle(.white)
                        .frame(width: 34, height: 34)
                        .background(NBiOSPlayerPalette.charcoal.opacity(0.82), in: Circle())
                }
                .accessibilityLabel("Close player")

                VStack(alignment: .leading, spacing: 1) {
                    Text(vm.currentEntry.title)
                        .font(.subheadline.weight(.bold))
                        .foregroundStyle(.white)
                        .lineLimit(1)
                    HStack(spacing: 6) {
                        Text(vm.currentEntry.isAudio ? "Audio" : "Video")
                        if let s = vm.sleepText { Text("· Sleep \(s)").foregroundStyle(NBiOSPlayerPalette.brownLight) }
                        if vm.abRepeat.active { Text("· A–B").foregroundStyle(NBiOSPlayerPalette.brownLight) }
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
                            .background(NBiOSPlayerPalette.brown, in: Capsule())
                            .foregroundStyle(.white)
                    }
                } else {
                    Button { vm.activeSheet = .queue } label: { hudIcon("list.bullet") }
                        .accessibilityLabel("Playlist")
                    Button { vm.useSystemPlayer = true } label: { hudIcon("pip.enter") }
                        .accessibilityLabel("Switch to system player")
                    Button { vm.activeSheet = .stats } label: { hudIcon("info.circle") }
                        .accessibilityLabel("Media info")
                    Button { vm.activeSheet = .options } label: { hudIcon("ellipsis.circle") }
                        .accessibilityLabel("Player options")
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

                        NBiOSPlayerScrubber(
                            vm: vm,
                            scrubFraction: $scrubFraction,
                            isDraggingScrubber: $isDraggingScrubber
                        )

                        Button { vm.toggleRemaining() } label: {
                            Text(NBiOSMediaCore.formatLengthDisplay(timeMs: vm.positionMs, lengthMs: vm.durationMs, showRemaining: vm.showRemaining))
                                .font(.caption.monospacedDigit().weight(.semibold))
                                .foregroundStyle(.white.opacity(0.85))
                                .frame(minWidth: 50, alignment: .leading)
                        }
                        .accessibilityLabel(vm.showRemaining ? "Remaining time" : "Total duration")
                    }

                    HStack(spacing: 16) {
                        Button { vm.isLocked = true; vm.activeSheet = .none; vm.scheduleHudHide() } label: {
                            Image(systemName: "lock.fill").foregroundStyle(.white)
                        }
                        .accessibilityLabel("Lock player controls")
                        Spacer()
                        Button { vm.playPrev() } label: { Image(systemName: "backward.end.fill").foregroundStyle(vm.currentIndex > 0 ? .white : .white.opacity(0.35)) }
                            .accessibilityLabel("Previous track")
                        Button { vm.seekRelative(ms: -10_000) } label: { Image(systemName: "gobackward.10").font(.title3).foregroundStyle(.white) }
                            .accessibilityLabel("Rewind 10 seconds")
                        Button { vm.togglePlay() } label: {
                            Image(systemName: vm.isPlaying ? "pause.fill" : "play.fill")
                                .font(.title2.weight(.bold))
                                .foregroundStyle(.white)
                                .frame(width: 52, height: 52)
                                .background(NBiOSPlayerPalette.brown, in: Circle())
                        }
                        .accessibilityLabel(vm.isPlaying ? "Pause" : "Play")
                        Button { vm.seekRelative(ms: 10_000) } label: { Image(systemName: "goforward.10").font(.title3).foregroundStyle(.white) }
                            .accessibilityLabel("Forward 10 seconds")
                        Button { vm.playNext() } label: { Image(systemName: "forward.end.fill").foregroundStyle(vm.currentIndex + 1 < vm.queue.count ? .white : .white.opacity(0.35)) }
                            .accessibilityLabel("Next track")
                        Spacer()
                        Button { vm.cycleAspect() } label: {
                            Text(vm.aspectMode.rawValue)
                                .font(.caption2.weight(.bold))
                                .padding(.horizontal, 8).padding(.vertical, 5)
                                .background(vm.aspectMode == .fit ? NBiOSPlayerPalette.charcoal : NBiOSPlayerPalette.brown, in: Capsule())
                                .foregroundStyle(.white)
                        }
                        .accessibilityLabel("Aspect ratio \(vm.aspectMode.rawValue)")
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
            .background(NBiOSPlayerPalette.charcoal.opacity(0.75), in: Circle())
    }

    private func chip(_ label: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(label)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.white)
                .padding(.horizontal, 11)
                .padding(.vertical, 5)
                .background(active ? NBiOSPlayerPalette.brown : NBiOSPlayerPalette.charcoal.opacity(0.88), in: Capsule())
                .overlay(Capsule().stroke(NBiOSPlayerPalette.brownLight.opacity(active ? 0.8 : 0.3), lineWidth: 1))
        }
    }
}
