import SwiftUI

/// Landing overlay combining Echo Ring (#06), Split Text Reveal (#47 / seq #45),
/// and Preloader Counter hairline (#50 / seq #48).
/// Automatically bypassed under Reduce Motion or XCTest, supports tap-to-dismiss,
/// and invokes `onFinished` once complete so the host removes it from view hierarchy.
struct LaunchOverlayView: View {
    let onFinished: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    @State private var ringOneExpanded = false
    @State private var ringTwoExpanded = false
    @State private var textRevealed = false
    @State private var progress: Double = 0.0
    @State private var isDismissing = false
    @State private var didComplete = false
    @State private var dismissTask: Task<Void, Never>? = nil

    private static let warmAccent = Color(red: 198 / 255, green: 154 / 255, blue: 114 / 255)
    private static let isRunningTests = ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil

    var body: some View {
        ZStack {
            Color.nbObsidian
                .ignoresSafeArea()

            RadialGradient(
                colors: [Color.nbBrown.opacity(0.28), Color.nbObsidian],
                center: .center,
                startRadius: 12,
                endRadius: 280
            )
            .ignoresSafeArea()

            VStack(spacing: 22) {
                // Badge + Echo Ring (#06)
                ZStack {
                    RoundedRectangle(cornerRadius: 20, style: .continuous)
                        .stroke(Self.warmAccent.opacity(ringOneExpanded ? 0.0 : 0.62), lineWidth: 1.5)
                        .frame(width: 68, height: 68)
                        .scaleEffect(ringOneExpanded ? 1.58 : 1.0)

                    RoundedRectangle(cornerRadius: 20, style: .continuous)
                        .stroke(Color.nbBrown.opacity(ringTwoExpanded ? 0.0 : 0.55), lineWidth: 1.5)
                        .frame(width: 68, height: 68)
                        .scaleEffect(ringTwoExpanded ? 1.48 : 1.0)

                    Image("BrandIcon")
                        .resizable()
                        .interpolation(.high)
                        .aspectRatio(contentMode: .fit)
                        .frame(width: 68, height: 68)
                        .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 18, style: .continuous)
                                .stroke(Color.nbBrown.opacity(0.45), lineWidth: 1)
                        )
                }

                // Split Text Reveal (#47 / seq #45)
                VStack(spacing: 5) {
                    Text("NoBorders")
                        .font(.system(size: 26, weight: .bold))
                        .foregroundStyle(Color.nbIvory)
                        .offset(y: textRevealed ? 0 : 28)
                        .opacity(textRevealed ? 1 : 0)
                        .frame(height: 32)
                        .clipped()

                    Text("Direct Wi-Fi Link")
                        .font(.caption.weight(.medium))
                        .tracking(0.6)
                        .foregroundStyle(Self.warmAccent)
                        .offset(y: textRevealed ? 0 : 20)
                        .opacity(textRevealed ? 1 : 0)
                        .frame(height: 18)
                        .clipped()
                }

                // Minimal 2pt bronze hairline sweep (clean, no percentage readout)
                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(Color.white.opacity(0.14))
                        .frame(width: 156, height: 2)

                    Capsule()
                        .fill(Self.warmAccent)
                        .frame(width: 156, height: 2)
                        .scaleEffect(x: max(0.02, progress), y: 1, anchor: .leading)
                }
                .padding(.top, 4)
            }
            .padding(24)
        }
        .opacity(isDismissing ? 0 : 1)
        .scaleEffect(isDismissing ? 1.02 : 1.0)
        .contentShape(Rectangle())
        .onTapGesture {
            dismissImmediately()
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("NoBorders launching")
        .accessibilityHint("Tap to dismiss")
        .accessibilityAddTraits(.isButton)
        .onDisappear {
            dismissTask?.cancel()
            dismissTask = nil
        }
        .task {
            if reduceMotion || Self.isRunningTests {
                finishOnce()
                return
            }

            withAnimation(.easeOut(duration: 1.50)) {
                ringOneExpanded = true
            }
            withAnimation(.easeOut(duration: 1.40).delay(0.32)) {
                ringTwoExpanded = true
            }
            withAnimation(.timingCurve(0.22, 1, 0.36, 1, duration: 0.90)) {
                textRevealed = true
            }

            let steps = 26
            for step in 1...steps {
                try? await Task.sleep(nanoseconds: 60_000_000)
                if Task.isCancelled || didComplete { return }
                withAnimation(.easeOut(duration: 0.12)) {
                    progress = Double(step) / Double(steps)
                }
            }

            try? await Task.sleep(nanoseconds: 180_000_000)
            if Task.isCancelled || didComplete { return }

            withAnimation(.easeOut(duration: 0.32)) {
                isDismissing = true
            }
            try? await Task.sleep(nanoseconds: 330_000_000)
            if !Task.isCancelled {
                finishOnce()
            }
        }
    }

    private func dismissImmediately() {
        guard !didComplete else { return }
        if reduceMotion {
            finishOnce()
            return
        }
        withAnimation(.easeOut(duration: 0.14)) {
            isDismissing = true
        }
        dismissTask?.cancel()
        dismissTask = Task { @MainActor in
            try? await Task.sleep(nanoseconds: 145_000_000)
            guard !Task.isCancelled else { return }
            finishOnce()
        }
    }

    private func finishOnce() {
        guard !didComplete else { return }
        didComplete = true
        onFinished()
    }
}
