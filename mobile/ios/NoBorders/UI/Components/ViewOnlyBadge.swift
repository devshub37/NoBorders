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
        configuration.label
            .font(.system(size: compact ? 12 : 13, weight: .semibold))
            .lineLimit(1)
            .fixedSize(horizontal: !fillWidth, vertical: false)
            .frame(maxWidth: fillWidth ? .infinity : nil)
            .padding(.horizontal, compact ? 10 : 14)
            .padding(.vertical, compact ? 6 : 8)
            .foregroundStyle(foreground)
            .background(background(isPressed: configuration.isPressed))
            .clipShape(RoundedRectangle(cornerRadius: compact ? 8 : 9, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: compact ? 8 : 9, style: .continuous)
                    .stroke(border, lineWidth: 1)
            )
            .scaleEffect(configuration.isPressed ? 0.98 : 1.0)
            .animation(.easeOut(duration: 0.1), value: configuration.isPressed)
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
