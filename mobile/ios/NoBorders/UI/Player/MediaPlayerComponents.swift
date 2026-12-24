import AVFoundation
import AVKit
import SwiftUI
import UIKit

enum NBiOSPlayerPalette {
    static let obsidian = Color(red: 17 / 255, green: 15 / 255, blue: 13 / 255)
    static let charcoal = Color(red: 30 / 255, green: 26 / 255, blue: 22 / 255)
    static let brown = Color(red: 125 / 255, green: 78 / 255, blue: 45 / 255)
    static let brownLight = Color(red: 198 / 255, green: 154 / 255, blue: 114 / 255)
}

// MARK: - AVPlayerLayer UIViewRepresentable

final class NBiOSPlayerUIView: UIView {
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

struct NBiOSAVPlayerLayerView: UIViewRepresentable {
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

struct NBiOSSystemPlayerWrapper: UIViewControllerRepresentable {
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

// MARK: - Scrubber & Overlay Sheets

struct NBiOSPlayerScrubber: View {
    @ObservedObject var vm: NBiOSMediaPlayerViewModel
    @Binding var scrubFraction: Double
    @Binding var isDraggingScrubber: Bool

    var body: some View {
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
                    Rectangle().fill(NBiOSPlayerPalette.brownLight.opacity(0.55)).frame(width: max(2, w * (bFrac - aFrac)), height: 7).offset(x: w * aFrac)
                }
                Capsule().fill(NBiOSPlayerPalette.brownLight).frame(width: max(0, min(w, w * p)), height: 5)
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
}

struct NBiOSPlayerOverlaySheet: View {
    @ObservedObject var vm: NBiOSMediaPlayerViewModel
    @Binding var showingSubPicker: Bool
    @Binding var jumpH: String
    @Binding var jumpM: String
    @Binding var jumpS: String
    @Binding var customSleepMins: String

    var body: some View {
        ZStack {
            Color.black.opacity(0.45).ignoresSafeArea().onTapGesture { vm.activeSheet = .none }
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Text(sheetTitle).font(.headline).foregroundStyle(.white)
                    Spacer()
                    Button("Done") { vm.activeSheet = .none }
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(NBiOSPlayerPalette.brownLight)
                }
                sheetBody
            }
            .padding(18)
            .frame(maxWidth: 380)
            .background(NBiOSPlayerPalette.charcoal, in: RoundedRectangle(cornerRadius: 16))
            .overlay(RoundedRectangle(cornerRadius: 16).stroke(NBiOSPlayerPalette.brownLight.opacity(0.35), lineWidth: 1))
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
                    .foregroundStyle(NBiOSPlayerPalette.brownLight)
                Slider(
                    value: Binding(
                        get: { Double(NBiOSMediaCore.rateToSpeedProgress(vm.playbackRate)) },
                        set: { vm.setRate(NBiOSMediaCore.speedProgressToRate(Int($0.rounded())), announce: false) }
                    ),
                    in: 0...200
                )
                .tint(NBiOSPlayerPalette.brownLight)
                LazyVGrid(columns: Array(repeating: GridItem(.flexible()), count: 4), spacing: 8) {
                    ForEach([Float(0.25), 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 4.0], id: \.self) { r in
                        Button(NBiOSMediaCore.formatRateString(r)) { vm.setRate(r) }
                            .font(.caption.weight(.bold))
                            .frame(maxWidth: .infinity).padding(.vertical, 8)
                            .background(abs(vm.playbackRate - r) < 0.02 ? NBiOSPlayerPalette.brown : NBiOSPlayerPalette.obsidian, in: RoundedRectangle(cornerRadius: 8))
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
                        .background(vm.aspectMode == m ? NBiOSPlayerPalette.brown : NBiOSPlayerPalette.obsidian, in: RoundedRectangle(cornerRadius: 8))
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
                            .foregroundStyle(NBiOSPlayerPalette.brownLight)
                    }
                    if let name = vm.externalSubName {
                        optRow(name, vm.selectedSubId == "external" ? "✓" : "") {
                            vm.selectSubtitle(NBiOSTrackItem(id: "external", title: name, option: nil))
                        }
                        HStack {
                            Text("Delay").font(.caption).foregroundStyle(.white.opacity(0.75))
                            Spacer()
                            Button("−50ms") { vm.stepSubDelay(-50_000) }.font(.caption.weight(.bold)).foregroundStyle(.white)
                            Text(String(format: "%+dms", vm.subDelayUs / 1000)).font(.caption.monospacedDigit()).foregroundStyle(NBiOSPlayerPalette.brownLight)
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
                .tint(NBiOSPlayerPalette.brown)
            }
        case .sleep:
            VStack(spacing: 10) {
                LazyVGrid(columns: Array(repeating: GridItem(.flexible()), count: 4), spacing: 8) {
                    ForEach([15, 30, 45, 60], id: \.self) { m in
                        Button("\(m)m") { vm.setSleepMinutes(m); vm.activeSheet = .none }
                            .font(.subheadline.weight(.bold))
                            .frame(maxWidth: .infinity).padding(.vertical, 8)
                            .background(NBiOSPlayerPalette.obsidian, in: RoundedRectangle(cornerRadius: 8))
                            .foregroundStyle(.white)
                    }
                }
                HStack {
                    TextField("Minutes", text: $customSleepMins).keyboardType(.numberPad).textFieldStyle(.roundedBorder)
                    Button("Set") {
                        if let m = Int(customSleepMins), m > 0 { vm.setSleepMinutes(m); vm.activeSheet = .none }
                    }
                    .buttonStyle(.borderedProminent).tint(NBiOSPlayerPalette.brown)
                }
                HStack {
                    Button("Stop at End") { vm.setSleepAtEnd(); vm.activeSheet = .none }.foregroundStyle(NBiOSPlayerPalette.brownLight)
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
                Text(value).font(.caption).foregroundStyle(NBiOSPlayerPalette.brownLight)
            }
            .padding(.horizontal, 12).padding(.vertical, 9)
            .background(NBiOSPlayerPalette.obsidian, in: RoundedRectangle(cornerRadius: 8))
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
