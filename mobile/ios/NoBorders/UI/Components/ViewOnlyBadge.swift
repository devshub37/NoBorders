import SwiftUI

extension Color {
    static let nbObsidian = Color(red: 17 / 255, green: 15 / 255, blue: 13 / 255)
    static let nbCharcoal = Color(red: 30 / 255, green: 26 / 255, blue: 22 / 255)
    static let nbIvory = Color(red: 248 / 255, green: 245 / 255, blue: 240 / 255)
    static let nbLinen = Color(red: 239 / 255, green: 234 / 255, blue: 226 / 255)
    static let nbBorder = Color(red: 228 / 255, green: 221 / 255, blue: 211 / 255) // #E4DDD3
    static let nbBorderStrong = Color(red: 201 / 255, green: 191 / 255, blue: 177 / 255)
    static let nbBrown = Color(red: 125 / 255, green: 78 / 255, blue: 45 / 255)
    static let nbBrownHover = Color(red: 100 / 255, green: 60 / 255, blue: 32 / 255)
    static let nbBrownSoft = Color(red: 125 / 255, green: 78 / 255, blue: 45 / 255, opacity: 0.11)
    static let nbInk = Color(red: 20 / 255, green: 17 / 255, blue: 14 / 255)
    static let nbMuted = Color(red: 111 / 255, green: 98 / 255, blue: 86 / 255)
    static let nbGreen = Color(red: 31 / 255, green: 110 / 255, blue: 67 / 255)
    static let nbDanger = Color(red: 155 / 255, green: 44 / 255, blue: 44 / 255)
    static let nbDangerBg = Color(red: 155 / 255, green: 44 / 255, blue: 44 / 255, opacity: 0.09)
}

/// Compact single-line capsule badge shown when `readonly == true`.
struct ViewOnlyBadge: View {
    var body: some View {
        Text("View Only")
            .font(.caption2.weight(.semibold))
            .lineLimit(1)
            .fixedSize(horizontal: true, vertical: false)
            .foregroundStyle(Color.nbBrown)
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .background(Color.nbBrownSoft, in: Capsule())
            .overlay(Capsule().stroke(Color.nbBrown.opacity(0.28), lineWidth: 1))
    }
}

/// Live pulse beacon status dot (`live-pulse`, #66 / seq #64).
struct LivePulseDot: View {
    let color: Color
    var isPulsing: Bool = true
    var size: CGFloat = 8

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var pulseCycle = false

    private static let isRunningTests = ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil

    var body: some View {
        ZStack {
            if isPulsing && !reduceMotion && !Self.isRunningTests {
                Circle()
                    .stroke(color.opacity(0.65), lineWidth: 1.5)
                    .frame(width: size, height: size)
                    .scaleEffect(pulseCycle ? 2.4 : 1.0)
                    .opacity(pulseCycle ? 0.0 : 0.65)
                    .animation(.easeOut(duration: 1.7).repeatForever(autoreverses: false), value: pulseCycle)
                    .onAppear {
                        pulseCycle = true
                    }
                    .onDisappear {
                        pulseCycle = false
                    }
            }

            Circle()
                .fill(color)
                .frame(width: size, height: size)
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

/// Compact transport / status capsule pill.
struct StatusBadgePill: View {
    let text: String
    var foreground: Color = .nbMuted
    var background: Color = .nbLinen
    var border: Color = .nbBorder

    var body: some View {
        Text(text)
            .font(.caption2.weight(.semibold))
            .lineLimit(1)
            .fixedSize(horizontal: true, vertical: false)
            .foregroundStyle(foreground)
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .background(background, in: Capsule())
            .overlay(Capsule().stroke(border, lineWidth: 1))
    }
}

private struct CompactActionButtonBody<Label: View>: View {
    let label: Label
    let compact: Bool
    let fillWidth: Bool
    let foreground: Color
    let background: Color
    let border: Color
    let isPressed: Bool

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        label
            .font(.system(size: compact ? 12 : 13, weight: .semibold))
            .lineLimit(1)
            .fixedSize(horizontal: !fillWidth, vertical: false)
            .frame(maxWidth: fillWidth ? .infinity : nil)
            .padding(.horizontal, compact ? 10 : 14)
            .padding(.vertical, compact ? 6 : 8)
            .foregroundStyle(foreground)
            .background(background)
            .clipShape(RoundedRectangle(cornerRadius: compact ? 8 : 9, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: compact ? 8 : 9, style: .continuous)
                    .stroke(border, lineWidth: 1)
            )
            .scaleEffect(isPressed && !reduceMotion ? 0.97 : 1.0)
            .animation(reduceMotion ? nil : .spring(response: 0.22, dampingFraction: 0.72), value: isPressed)
    }
}

/// Standardized compact rounded action button aligned across Android, iOS, and macOS.
struct CompactActionButtonStyle: ButtonStyle {
    enum Variant {
        case black
        case brown
        case outline
        case danger
    }

    let variant: Variant
    var compact: Bool = true
    var fillWidth: Bool = false

    func makeBody(configuration: Configuration) -> some View {
        CompactActionButtonBody(
            label: configuration.label,
            compact: compact,
            fillWidth: fillWidth,
            foreground: foreground,
            background: background(isPressed: configuration.isPressed),
            border: border,
            isPressed: configuration.isPressed
        )
    }

    private var foreground: Color {
        switch variant {
        case .black, .brown: return .white
        case .outline: return .nbInk
        case .danger: return .nbDanger
        }
    }

    private func background(isPressed: Bool) -> Color {
        switch variant {
        case .black:
            return isPressed ? Color.nbCharcoal : Color.nbObsidian
        case .brown:
            return isPressed ? Color.nbBrownHover : Color.nbBrown
        case .outline:
            return isPressed ? Color.nbLinen : Color.white
        case .danger:
            return isPressed ? Color.nbDanger.opacity(0.16) : Color.nbDangerBg
        }
    }

    private var border: Color {
        switch variant {
        case .black: return Color.nbObsidian
        case .brown: return Color.nbBrown
        case .outline: return Color.nbBorder
        case .danger: return Color.nbDanger.opacity(0.28)
        }
    }
}

struct CompactActionButton: View {
    let title: String
    var systemImage: String? = nil
    var variant: CompactActionButtonStyle.Variant = .outline
    var compact: Bool = true
    var fillWidth: Bool = false
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 5) {
                if let systemImage {
                    Image(systemName: systemImage)
                        .font(.system(size: compact ? 11 : 12, weight: .semibold))
                }
                Text(title)
            }
        }
        .buttonStyle(CompactActionButtonStyle(variant: variant, compact: compact, fillWidth: fillWidth))
    }
}
