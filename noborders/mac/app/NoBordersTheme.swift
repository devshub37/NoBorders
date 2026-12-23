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

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: size * 0.26, style: .continuous)
                .fill(NBTheme.charcoal)
                .overlay(
                    RoundedRectangle(cornerRadius: size * 0.26, style: .continuous)
                        .stroke(Color(red: 60 / 255, green: 48 / 255, blue: 36 / 255), lineWidth: 1)
                )
            Image(systemName: "arrow.left.arrow.right.circle.fill")
                .font(.system(size: size * 0.52, weight: .semibold))
                .foregroundStyle(NBTheme.white, NBTheme.brownLight)
        }
        .frame(width: size, height: size)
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
        configuration.label
            .font(.system(size: compact ? 12 : 12.5, weight: .semibold))
            .lineLimit(1)
            .fixedSize(horizontal: true, vertical: false)
            .padding(.horizontal, compact ? 10 : 14)
            .padding(.vertical, compact ? 6 : 8)
            .foregroundStyle(foreground)
            .background(background(isPressed: configuration.isPressed))
            .clipShape(RoundedRectangle(cornerRadius: compact ? 8 : 9, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: compact ? 8 : 9, style: .continuous)
                    .stroke(border, lineWidth: 1)
            )
            .scaleEffect(configuration.isPressed ? 0.985 : 1.0)
            .animation(.easeOut(duration: 0.1), value: configuration.isPressed)
    }

    private var foreground: Color {
        switch variant {
        case .black, .brown: return NBTheme.white
        case .outline: return NBTheme.ink
        case .subtleDark: return Color(red: 245 / 255, green: 239 / 255, blue: 231 / 255)
        case .danger: return NBTheme.danger
        }
    }

    private func background(isPressed: Bool) -> Color {
        switch variant {
        case .black:
            return isPressed ? Color(red: 38 / 255, green: 32 / 255, blue: 26 / 255) : NBTheme.obsidian
        case .brown:
            return isPressed ? NBTheme.brownHover : NBTheme.brown
        case .outline:
            return isPressed ? NBTheme.linen : NBTheme.white
        case .subtleDark:
            return isPressed ? Color(red: 44 / 255, green: 37 / 255, blue: 31 / 255) : NBTheme.charcoal
        case .danger:
            return isPressed ? Color(red: 155 / 255, green: 44 / 255, blue: 44 / 255, opacity: 0.16) : NBTheme.dangerBg
        }
    }

    private var border: Color {
        switch variant {
        case .black: return NBTheme.obsidian
        case .brown: return NBTheme.brown
        case .outline: return NBTheme.border
        case .subtleDark: return Color(red: 56 / 255, green: 47 / 255, blue: 39 / 255)
        case .danger: return Color(red: 155 / 255, green: 44 / 255, blue: 44 / 255, opacity: 0.28)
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
