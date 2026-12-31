import AppKit
import SwiftUI

/// Pure policy governing the macOS launch landing animation (`echo-ring`, `split-text-reveal`, `preloader-counter`).
/// Kept independent of `NoBordersAppMain.swift` so unit tests can verify behavior directly.
struct LaunchOverlayPolicy: Equatable {
    static let defaultDurationMs: Int = 620
    static let maxDurationMs: Int = 800

    let durationMs: Int
    let reduceMotion: Bool
    let isSmokeOrTestEnvironment: Bool

    init(
        durationMs: Int = LaunchOverlayPolicy.defaultDurationMs,
        reduceMotion: Bool,
        isSmokeOrTestEnvironment: Bool = LaunchOverlayPolicy.detectSmokeOrTestEnvironment()
    ) {
        self.durationMs = max(0, durationMs)
        self.reduceMotion = reduceMotion
        self.isSmokeOrTestEnvironment = isSmokeOrTestEnvironment
    }

    static func current(durationMs: Int = defaultDurationMs) -> LaunchOverlayPolicy {
        LaunchOverlayPolicy(
            durationMs: durationMs,
            reduceMotion: NSWorkspace.shared.accessibilityDisplayShouldReduceMotion,
            isSmokeOrTestEnvironment: detectSmokeOrTestEnvironment()
        )
    }

    static func detectSmokeOrTestEnvironment(
        arguments: [String] = ProcessInfo.processInfo.arguments,
        environment: [String: String] = ProcessInfo.processInfo.environment
    ) -> Bool {
        if arguments.contains("--smoke-out") || arguments.contains("--smoke-test") {
            return true
        }
        if arguments.contains(where: { $0.hasPrefix("--smoke-out=") }) {
            return true
        }
        if environment["XCTestConfigurationFilePath"] != nil {
            return true
        }
        return false
    }

    var shouldSkipAnimation: Bool {
        reduceMotion || isSmokeOrTestEnvironment || durationMs <= 0
    }

    var effectiveDurationMs: Int {
        shouldSkipAnimation ? 0 : min(max(durationMs, 1), Self.maxDurationMs)
    }

    static func progress(elapsedMs: Int, durationMs: Int) -> Double {
        guard durationMs > 0 else { return 1.0 }
        let clamped = min(max(elapsedMs, 0), durationMs)
        return Double(clamped) / Double(durationMs)
    }

    static func counterPercent(progress: Double) -> Int {
        let clamped = min(max(progress, 0.0), 1.0)
        return Int((clamped * 100.0).rounded())
    }
}

/// Pure state machine for `LaunchOverlayView` lifecycle & dismissal transitions.
struct LaunchOverlayState: Equatable {
    enum Phase: Equatable {
        case animating
        case dismissing
        case completed
    }

    enum DismissReason: Equatable {
        case completed
        case userClick
        case userKey
        case reducedMotion
    }

    private(set) var phase: Phase
    private(set) var progress: Double
    private(set) var didSkip: Bool
    private(set) var dismissReason: DismissReason?

    init(policy: LaunchOverlayPolicy = .current()) {
        if policy.shouldSkipAnimation {
            self.phase = .completed
            self.progress = 1.0
            self.didSkip = true
            self.dismissReason = .reducedMotion
        } else {
            self.phase = .animating
            self.progress = 0.0
            self.didSkip = false
            self.dismissReason = nil
        }
    }

    var isPresented: Bool { phase != .completed }
    var blocksInteraction: Bool { phase != .completed }

    var counterText: String {
        "\(LaunchOverlayPolicy.counterPercent(progress: progress))%"
    }

    mutating func advance(toElapsedMs elapsedMs: Int, policy: LaunchOverlayPolicy) {
        guard phase != .completed else { return }
        let total = policy.effectiveDurationMs
        if total <= 0 {
            dismiss(reason: .reducedMotion)
            return
        }
        let next = LaunchOverlayPolicy.progress(elapsedMs: elapsedMs, durationMs: total)
        progress = next
        if next >= 1.0 {
            dismiss(reason: .completed)
        } else if next >= 0.82 {
            phase = .dismissing
        } else {
            phase = .animating
        }
    }

    mutating func dismiss(reason: DismissReason) {
        guard phase != .completed else { return }
        progress = 1.0
        phase = .completed
        dismissReason = reason
    }
}

/// Obsidian/Espresso launch veil featuring hairline cross-rules, `echo-ring` (#06),
/// clipped `split-text-reveal` (#47/seq #45), and `preloader-counter` (#50/seq #48).
struct LaunchOverlayView: View {
    @Binding var state: LaunchOverlayState
    let policy: LaunchOverlayPolicy

    @State private var rulesScale: CGFloat = 0.05
    @State private var echo1Progress: CGFloat = 0.0
    @State private var echo2Progress: CGFloat = 0.0
    @State private var textRevealed: Bool = false
    @State private var animationTask: Task<Void, Never>? = nil
    @State private var keyMonitor: Any? = nil

    init(state: Binding<LaunchOverlayState>, policy: LaunchOverlayPolicy = .current()) {
        self._state = state
        self.policy = policy
    }

    private var overlayOpacity: Double {
        if state.phase == .completed { return 0.0 }
        if state.phase == .dismissing {
            // Smooth fade-out across final 18% of timeline (0.82 -> 1.0)
            let fadeFraction = max(0.0, min(1.0, (state.progress - 0.82) / 0.18))
            return 1.0 - fadeFraction
        }
        return 1.0
    }

    private var markOffsetY: CGFloat {
        state.phase == .dismissing ? -6 : 0
    }

    var body: some View {
        ZStack {
            RadialGradient(
                colors: [
                    Color(red: 34 / 255, green: 20 / 255, blue: 9 / 255),
                    NBTheme.obsidian,
                ],
                center: UnitPoint(x: 0.5, y: 0.44),
                startRadius: 16,
                endRadius: 520
            )
            .ignoresSafeArea()

            // Hairline cross-rules expanding from center
            Rectangle()
                .fill(NBTheme.brownLight.opacity(0.14))
                .frame(height: 1)
                .scaleEffect(x: rulesScale, y: 1, anchor: .center)
                .allowsHitTesting(false)

            Rectangle()
                .fill(NBTheme.brownLight.opacity(0.14))
                .frame(width: 1)
                .scaleEffect(x: 1, y: rulesScale, anchor: .center)
                .allowsHitTesting(false)

            VStack(spacing: 16) {
                ZStack {
                    // Echo Ring #06 (concentric expanding outlines)
                    RoundedRectangle(cornerRadius: 20, style: .continuous)
                        .stroke(NBTheme.brownLight.opacity(0.75 * (1.0 - echo1Progress)), lineWidth: 1.5)
                        .frame(width: 68, height: 68)
                        .scaleEffect(0.92 + (0.52 * echo1Progress))

                    RoundedRectangle(cornerRadius: 20, style: .continuous)
                        .stroke(NBTheme.brownLight.opacity(0.60 * (1.0 - echo2Progress)), lineWidth: 1.2)
                        .frame(width: 68, height: 68)
                        .scaleEffect(0.92 + (0.52 * echo2Progress))

                    NBMarkView(size: 64)
                        .shadow(color: Color.black.opacity(0.45), radius: 18, y: 8)
                }

                // Split Text Reveal #47 / seq #45
                VStack(spacing: 4) {
                    ZStack {
                        Text("NoBorders")
                            .font(.system(size: 22, weight: .bold))
                            .tracking(-0.3)
                            .foregroundStyle(NBTheme.ivory)
                            .offset(y: textRevealed ? 0 : 28)
                            .opacity(textRevealed ? 1 : 0)
                            .animation(.timingCurve(0.22, 1, 0.36, 1, duration: 0.36), value: textRevealed)
                    }
                    .frame(height: 28)
                    .clipped()

                    ZStack {
                        Text("Direct Wi-Fi Link")
                            .font(.system(size: 12, weight: .medium))
                            .tracking(0.8)
                            .foregroundStyle(NBTheme.brownLight)
                            .offset(y: textRevealed ? 0 : 20)
                            .opacity(textRevealed ? 1 : 0)
                            .animation(.timingCurve(0.22, 1, 0.36, 1, duration: 0.36).delay(0.07), value: textRevealed)
                    }
                    .frame(height: 18)
                    .clipped()
                }

                // Preloader Counter #50 / seq #48 + 2px hairline progress sweep
                HStack(spacing: 10) {
                    ZStack(alignment: .leading) {
                        Capsule()
                            .fill(NBTheme.brownLight.opacity(0.22))
                            .frame(width: 170, height: 2)
                        Capsule()
                            .fill(NBTheme.brownLight)
                            .frame(width: 170, height: 2)
                            .scaleEffect(x: max(0.02, state.progress), y: 1, anchor: .leading)
                    }

                    Text(state.counterText)
                        .font(.system(size: 11, weight: .semibold, design: .monospaced))
                        .monospacedDigit()
                        .foregroundStyle(NBTheme.brownLight)
                        .frame(width: 38, alignment: .trailing)
                }
                .padding(.top, 2)
            }
            .offset(y: markOffsetY)
        }
        .opacity(overlayOpacity)
        .contentShape(Rectangle())
        .onTapGesture {
            handleDismiss(.userClick)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("NoBorders launching")
        .accessibilityAddTraits(.isButton)
        .accessibilityHint("Click or press any key to skip intro")
        .onAppear {
            startIfNeeded()
        }
        .onDisappear {
            cleanup()
        }
    }

    private func startIfNeeded() {
        guard state.isPresented else {
            cleanup()
            return
        }
        if policy.shouldSkipAnimation {
            state.dismiss(reason: .reducedMotion)
            cleanup()
            return
        }

        installKeyMonitor()

        withAnimation(.timingCurve(0.22, 1, 0.36, 1, duration: 0.42)) {
            rulesScale = 1.0
        }
        textRevealed = true

        withAnimation(.easeOut(duration: 0.50)) {
            echo1Progress = 1.0
        }
        withAnimation(.easeOut(duration: 0.50).delay(0.11)) {
            echo2Progress = 1.0
        }

        let totalMs = policy.effectiveDurationMs
        let start = DispatchTime.now().uptimeNanoseconds
        animationTask?.cancel()
        animationTask = Task { @MainActor in
            while !Task.isCancelled && state.isPresented {
                let elapsedNs = DispatchTime.now().uptimeNanoseconds - start
                let elapsedMs = Int(elapsedNs / 1_000_000)
                state.advance(toElapsedMs: elapsedMs, policy: policy)
                if !state.isPresented {
                    cleanup()
                    break
                }
                if elapsedMs >= totalMs {
                    state.dismiss(reason: .completed)
                    cleanup()
                    break
                }
                try? await Task.sleep(nanoseconds: 16_000_000)
            }
        }
    }

    private func installKeyMonitor() {
        guard keyMonitor == nil else { return }
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            Task { @MainActor in
                handleDismiss(.userKey)
            }
            return nil
        }
    }

    private func handleDismiss(_ reason: LaunchOverlayState.DismissReason) {
        cleanup()
        state.dismiss(reason: reason)
    }

    private func cleanup() {
        animationTask?.cancel()
        animationTask = nil
        if let monitor = keyMonitor {
            NSEvent.removeMonitor(monitor)
            keyMonitor = nil
        }
    }
}
