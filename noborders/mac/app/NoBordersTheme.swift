import AppKit
import Combine
import SwiftUI

enum NBTheme {
    static let obsidian = Color(red: 17 / 255, green: 15 / 255, blue: 13 / 255)
    static let charcoal = Color(red: 30 / 255, green: 26 / 255, blue: 22 / 255)
    static let white = Color.white
    static let ivory = Color(red: 248 / 255, green: 245 / 255, blue: 240 / 255)
    static let linen = Color(red: 239 / 255, green: 234 / 255, blue: 226 / 255)
    static let border = Color(red: 228 / 255, green: 221 / 255, blue: 211 / 255)
    static let borderStrong = Color(red: 201 / 255, green: 191 / 255, blue: 177 / 255)
    static let ink = Color(red: 20 / 255, green: 17 / 255, blue: 14 / 255)
    static let muted = Color(red: 111 / 255, green: 98 / 255, blue: 86 / 255)
    static let brown = Color(red: 125 / 255, green: 78 / 255, blue: 45 / 255)
    static let brownHover = Color(red: 100 / 255, green: 60 / 255, blue: 32 / 255)
    static let brownLight = Color(red: 198 / 255, green: 154 / 255, blue: 114 / 255)
    static let brownSoft = Color(red: 125 / 255, green: 78 / 255, blue: 45 / 255, opacity: 0.11)
    static let danger = Color(red: 155 / 255, green: 44 / 255, blue: 44 / 255)
    static let dangerBg = Color(red: 155 / 255, green: 44 / 255, blue: 44 / 255, opacity: 0.09)
    static let ok = Color(red: 45 / 255, green: 106 / 255, blue: 79 / 255)

    // Canonical shared UI spacing tokens (SPEC §3.4)
    static let cardCornerRadius: CGFloat = 14
    static let linkedDeviceCornerRadius: CGFloat = 12
    static let linkedDevicePadding: CGFloat = 12
    static let linkedDeviceGap: CGFloat = 8
    static let settingsSectionSpacing: CGFloat = 14
    static let accessTreeIndent: CGFloat = 16
    static let accessTreeRowMinHeight: CGFloat = 36
}

struct NBCard<Content: View>: View {
    let padding: CGFloat
    @ViewBuilder let content: Content

    init(padding: CGFloat = 16, @ViewBuilder content: () -> Content) {
        self.padding = padding
        self.content = content()
    }

    var body: some View {
        content
            .padding(padding)
            .background(NBTheme.white)
            .clipShape(RoundedRectangle(cornerRadius: NBTheme.cardCornerRadius, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: NBTheme.cardCornerRadius, style: .continuous)
                    .stroke(NBTheme.border, lineWidth: 1)
            )
            .shadow(color: Color(red: 17 / 255, green: 15 / 255, blue: 13 / 255, opacity: 0.04), radius: 10, y: 3)
    }
}

/// Shared SettingsCard primitive (SPEC §3.4): white card, 14pt radius, 1px #E4DDD3 border, 14–16pt padding.
struct SettingsCard<Content: View>: View {
    let padding: CGFloat
    @ViewBuilder let content: Content

    init(padding: CGFloat = 14, @ViewBuilder content: () -> Content) {
        self.padding = padding
        self.content = content()
    }

    var body: some View {
        NBCard(padding: padding) {
            content
        }
    }
}

struct NBBadgePill: View {
    let text: String
    let fg: Color
    let bg: Color
    let borderColor: Color
    let horizontalPadding: CGFloat
    let verticalPadding: CGFloat

    init(
        _ text: String,
        fg: Color = NBTheme.brown,
        bg: Color = NBTheme.brownSoft,
        border: Color = Color.clear,
        horizontalPadding: CGFloat = 9,
        verticalPadding: CGFloat = 3.5
    ) {
        self.text = text
        self.fg = fg
        self.bg = bg
        self.borderColor = border
        self.horizontalPadding = horizontalPadding
        self.verticalPadding = verticalPadding
    }

    var body: some View {
        Text(text)
            .font(.system(size: 11, weight: .semibold))
            .lineLimit(1)
            .fixedSize(horizontal: true, vertical: false)
            .foregroundStyle(fg)
            .padding(.horizontal, horizontalPadding)
            .padding(.vertical, verticalPadding)
            .background(bg)
            .clipShape(Capsule())
            .overlay(Capsule().stroke(borderColor, lineWidth: 1))
    }
}

/// Shared ViewOnlyBadge primitive (SPEC §3.4): compact "View Only" capsule, 8x3 padding, brown-soft bg + border.
struct ViewOnlyBadge: View {
    var body: some View {
        NBBadgePill(
            "View Only",
            fg: NBTheme.brown,
            bg: NBTheme.brownSoft,
            border: NBTheme.brown.opacity(0.28),
            horizontalPadding: 8,
            verticalPadding: 3
        )
    }
}

struct NBMarkView: View {
    var size: CGFloat = 34

    private var bundledIcon: NSImage? {
        guard let url = Bundle.main.url(forResource: "AppIcon", withExtension: "icns") else {
            return nil
        }
        return NSImage(contentsOf: url)
    }

    var body: some View {
        if let icon = bundledIcon {
            Image(nsImage: icon)
                .resizable()
                .interpolation(.high)
                .aspectRatio(contentMode: .fit)
                .frame(width: size * 1.18, height: size * 1.18)
                .frame(width: size, height: size)
        } else {
            // Crisp Concept A Dissolving Bridge fallback for non-bundled contexts/tests
            let s = size / 128.0
            ZStack {
                RoundedRectangle(cornerRadius: 28 * s, style: .continuous)
                    .fill(NBTheme.obsidian)
                    .overlay(
                        RoundedRectangle(cornerRadius: 28 * s, style: .continuous)
                            .stroke(Color(red: 60 / 255, green: 48 / 255, blue: 36 / 255), lineWidth: max(1, 2 * s))
                    )
                // Left landscape ivory desktop card
                RoundedRectangle(cornerRadius: 11 * s, style: .continuous)
                    .fill(NBTheme.ivory)
                    .frame(width: 46 * s, height: 54 * s)
                    .offset(x: -19 * s, y: 0)
                // Right portrait saddle-brown phone card
                RoundedRectangle(cornerRadius: 13 * s, style: .continuous)
                    .fill(NBTheme.brown)
                    .overlay(
                        RoundedRectangle(cornerRadius: 13 * s, style: .continuous)
                            .stroke(NBTheme.brownLight, lineWidth: max(1, 2 * s))
                    )
                    .frame(width: 40 * s, height: 80 * s)
                    .offset(x: 21 * s, y: 0)
                // Dissolving center bridge pill + two glowing nodes
                Capsule()
                    .fill(Color(red: 251 / 255, green: 246 / 255, blue: 238 / 255))
                    .frame(width: 36 * s, height: 16 * s)
                HStack(spacing: 12.8 * s) {
                    Circle().fill(Color.white).frame(width: 7.2 * s, height: 7.2 * s)
                    Circle().fill(Color.white).frame(width: 7.2 * s, height: 7.2 * s)
                }
            }
            .frame(width: size, height: size)
        }
    }
}

struct NBActionButtonStyle: ButtonStyle {
    enum Variant {
        case black
        case brown
        case outline
        case subtleDark
        case danger
    }

    let variant: Variant
    var compact: Bool = false

    func makeBody(configuration: Configuration) -> some View {
        NBActionButtonBody(
            configuration: configuration,
            variant: variant,
            compact: compact
        )
    }
}

private struct NBActionButtonBody: View {
    let configuration: ButtonStyleConfiguration
    let variant: NBActionButtonStyle.Variant
    let compact: Bool

    @State private var isHovered: Bool = false
    @State private var shineProgress: CGFloat = -0.4

    private var supportsShine: Bool {
        variant == .black || variant == .brown
    }

    var body: some View {
        let reduce = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        let pressed = configuration.isPressed
        let cornerRadius: CGFloat = compact ? 8 : 9

        configuration.label
            .font(.system(size: compact ? 12 : 12.5, weight: .semibold))
            .lineLimit(1)
            .fixedSize(horizontal: true, vertical: false)
            .padding(.horizontal, compact ? 10 : 14)
            .padding(.vertical, compact ? 6 : 8)
            .foregroundStyle(foreground)
            .background(background(isPressed: pressed, isHovered: isHovered))
            .overlay {
                if supportsShine && !reduce {
                    GeometryReader { geo in
                        LinearGradient(
                            colors: [
                                Color.white.opacity(0.0),
                                Color.white.opacity(0.24),
                                Color.white.opacity(0.0),
                            ],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                        .frame(width: max(24, geo.size.width * 0.48))
                        .rotationEffect(.degrees(18))
                        .offset(x: geo.size.width * shineProgress)
                        .opacity(isHovered ? 1.0 : 0.0)
                    }
                    .allowsHitTesting(false)
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: cornerRadius, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                    .stroke(border(isHovered: isHovered), lineWidth: 1)
            )
            .shadow(
                color: pressLipColor,
                radius: 0,
                x: 0,
                y: pressed ? 0 : (compact ? 1.5 : 2)
            )
            .offset(y: pressed ? (compact ? 1.25 : 1.5) : 0)
            .scaleEffect(pressed ? 0.985 : 1.0)
            .animation(reduce ? .linear(duration: 0.01) : .easeOut(duration: 0.1), value: pressed)
            .onHover { hovering in
                isHovered = hovering
                guard supportsShine && !reduce else { return }
                if hovering {
                    shineProgress = -0.45
                    withAnimation(.timingCurve(0.22, 1, 0.36, 1, duration: 0.44)) {
                        shineProgress = 1.35
                    }
                } else {
                    shineProgress = -0.45
                }
            }
    }

    private var foreground: Color {
        switch variant {
        case .black, .brown: return NBTheme.white
        case .outline: return NBTheme.ink
        case .subtleDark: return Color(red: 245 / 255, green: 239 / 255, blue: 231 / 255)
        case .danger: return NBTheme.danger
        }
    }

    private func background(isPressed: Bool, isHovered: Bool) -> Color {
        switch variant {
        case .black:
            if isPressed { return Color(red: 38 / 255, green: 32 / 255, blue: 26 / 255) }
            return isHovered ? Color(red: 28 / 255, green: 24 / 255, blue: 20 / 255) : NBTheme.obsidian
        case .brown:
            if isPressed { return NBTheme.brownHover }
            return isHovered ? Color(red: 140 / 255, green: 88 / 255, blue: 52 / 255) : NBTheme.brown
        case .outline:
            if isPressed { return NBTheme.linen }
            return isHovered ? Color(red: 247 / 255, green: 244 / 255, blue: 239 / 255) : NBTheme.white
        case .subtleDark:
            if isPressed { return Color(red: 44 / 255, green: 37 / 255, blue: 31 / 255) }
            return isHovered ? Color(red: 38 / 255, green: 32 / 255, blue: 27 / 255) : NBTheme.charcoal
        case .danger:
            if isPressed { return Color(red: 155 / 255, green: 44 / 255, blue: 44 / 255, opacity: 0.16) }
            return isHovered ? Color(red: 155 / 255, green: 44 / 255, blue: 44 / 255, opacity: 0.13) : NBTheme.dangerBg
        }
    }

    private func border(isHovered: Bool) -> Color {
        switch variant {
        case .black: return NBTheme.obsidian
        case .brown: return NBTheme.brown
        case .outline: return isHovered ? NBTheme.borderStrong : NBTheme.border
        case .subtleDark: return Color(red: isHovered ? 78 / 255 : 56 / 255, green: isHovered ? 66 / 255 : 47 / 255, blue: isHovered ? 56 / 255 : 39 / 255)
        case .danger: return Color(red: 155 / 255, green: 44 / 255, blue: 44 / 255, opacity: isHovered ? 0.42 : 0.28)
        }
    }

    private var pressLipColor: Color {
        switch variant {
        case .black: return Color.black.opacity(0.28)
        case .brown: return Color(red: 82 / 255, green: 48 / 255, blue: 24 / 255, opacity: 0.45)
        case .outline: return NBTheme.borderStrong.opacity(0.75)
        case .subtleDark: return Color.black.opacity(0.32)
        case .danger: return Color(red: 155 / 255, green: 44 / 255, blue: 44 / 255, opacity: 0.18)
        }
    }
}

/// Shared CompactActionButton primitive (SPEC §3.4).
struct CompactActionButton<Label: View>: View {
    let variant: NBActionButtonStyle.Variant
    var compact: Bool = true
    let action: () -> Void
    @ViewBuilder let label: Label

    init(
        variant: NBActionButtonStyle.Variant = .outline,
        compact: Bool = true,
        action: @escaping () -> Void,
        @ViewBuilder label: () -> Label
    ) {
        self.variant = variant
        self.compact = compact
        self.action = action
        self.label = label()
    }

    var body: some View {
        Button(action: action) {
            label
        }
        .buttonStyle(NBActionButtonStyle(variant: variant, compact: compact))
    }
}

extension CompactActionButton where Label == Text {
    init(
        _ title: String,
        variant: NBActionButtonStyle.Variant = .outline,
        compact: Bool = true,
        action: @escaping () -> Void
    ) {
        self.init(variant: variant, compact: compact, action: action) {
            Text(title)
        }
    }
}

@MainActor
final class NBConfirmStore: ObservableObject {
    @Published private(set) var confirmedIds: Set<String> = []
    @Published private(set) var pulsingIds: Set<String> = []
    private var timers: [String: Task<Void, Never>] = [:]

    func trigger(_ id: String) {
        timers[id]?.cancel()
        let reduce = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        if reduce {
            confirmedIds.insert(id)
        } else {
            withAnimation(.spring(response: 0.24, dampingFraction: 0.72)) {
                _ = confirmedIds.insert(id)
                _ = pulsingIds.insert(id)
            }
            Task { @MainActor in
                try? await Task.sleep(nanoseconds: 220_000_000)
                withAnimation(.easeOut(duration: 0.28)) {
                    _ = pulsingIds.remove(id)
                }
            }
        }
        timers[id] = Task { @MainActor in
            try? await Task.sleep(nanoseconds: 1_450_000_000)
            guard !Task.isCancelled else { return }
            withAnimation(.easeOut(duration: 0.2)) {
                _ = confirmedIds.remove(id)
                _ = pulsingIds.remove(id)
            }
        }
    }
}

/// Tip 01 + 03: Button with checkmark morph, blur-scale icon crossfade, and confirm pulse.
struct NBPulseConfirmButton: View {
    let id: String
    let title: String
    let confirmedTitle: String
    let systemImage: String?
    let variant: NBActionButtonStyle.Variant
    var compact: Bool = true
    @ObservedObject var store: NBConfirmStore
    let action: () -> Void

    init(
        _ id: String,
        title: String,
        confirmedTitle: String = "Copied",
        systemImage: String? = nil,
        variant: NBActionButtonStyle.Variant = .outline,
        compact: Bool = true,
        store: NBConfirmStore,
        action: @escaping () -> Void
    ) {
        self.id = id
        self.title = title
        self.confirmedTitle = confirmedTitle
        self.systemImage = systemImage
        self.variant = variant
        self.compact = compact
        self.store = store
        self.action = action
    }

    private var isConfirmed: Bool { store.confirmedIds.contains(id) }
    private var isPulsing: Bool { store.pulsingIds.contains(id) }

    var body: some View {
        Button {
            action()
            store.trigger(id)
        } label: {
            ZStack {
                HStack(spacing: 5) {
                    if let icon = systemImage {
                        Image(systemName: icon)
                            .font(.system(size: compact ? 11 : 12, weight: .semibold))
                    }
                    Text(title)
                }
                .opacity(isConfirmed ? 0 : 1)
                .scaleEffect(isConfirmed ? 0.82 : 1.0)
                .blur(radius: isConfirmed ? 3 : 0)

                HStack(spacing: 5) {
                    Image(systemName: "checkmark")
                        .font(.system(size: compact ? 11 : 12, weight: .bold))
                    Text(confirmedTitle)
                }
                .opacity(isConfirmed ? 1 : 0)
                .scaleEffect(isConfirmed ? 1.0 : 0.82)
                .blur(radius: isConfirmed ? 0 : 3)
            }
            .animation(.spring(response: 0.24, dampingFraction: 0.78), value: isConfirmed)
        }
        .buttonStyle(NBActionButtonStyle(variant: variant, compact: compact))
        .overlay(
            RoundedRectangle(cornerRadius: compact ? 8 : 9, style: .continuous)
                .fill(isConfirmed ? NBTheme.ok.opacity(0.16) : Color.clear)
                .allowsHitTesting(false)
        )
        .overlay(
            RoundedRectangle(cornerRadius: compact ? 8 : 9, style: .continuous)
                .stroke(NBTheme.ok.opacity(isPulsing ? 0.75 : 0.0), lineWidth: 2)
                .scaleEffect(isPulsing ? 1.08 : 0.94)
                .allowsHitTesting(false)
        )
        .scaleEffect(isPulsing ? 1.03 : 1.0)
    }
}

extension View {
    /// Tip 06: Stage the foreground modal/sheet focus by dimming & stepping back the background.
    func nbStageFocus(_ active: Bool) -> some View {
        let reduce = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        return self
            .scaleEffect(active && !reduce ? 0.985 : 1.0)
            .blur(radius: active && !reduce ? 2.0 : 0.0)
            .opacity(active ? 0.92 : 1.0)
            .animation(reduce ? .linear(duration: 0.01) : .spring(response: 0.28, dampingFraction: 0.86), value: active)
    }
}
