import SwiftUI

/// Paired device card shared across Connect/Devices views.
/// Tokens: 12pt corner radius, 12pt inner padding, 8pt header/action gap, hairline divider.
struct LinkedDeviceCard: View {
    let host: SavedHost
    let isActive: Bool
    let isConnected: Bool
    let transportMode: String
    let accessSummary: String
    let onSelect: () -> Void
    let onAccess: () -> Void
    let onUnlink: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var appeared = ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil

    private var dotColor: Color {
        if isActive {
            return isConnected ? Color.nbGreen : Color.nbBrown
        }
        return Color.nbMuted.opacity(0.45)
    }

    private var transportLabel: String {
        if isActive {
            return isConnected ? transportMode.uppercased() : "CONNECTING"
        }
        if let sha = host.tlsCertSha256, !sha.isEmpty {
            return "TLS PINNED"
        }
        return "SAVED"
    }

    private var statusSubtitle: String {
        if isActive {
            return isConnected ? "Active · \(accessSummary)" : "Connecting · \(accessSummary)"
        }
        return "Tap to connect · \(accessSummary)"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Button(action: onSelect) {
                HStack(spacing: 10) {
                    LivePulseDot(
                        color: dotColor,
                        isPulsing: isActive && isConnected,
                        size: 8
                    )

                    Image(systemName: isActive ? "laptopcomputer.and.arrow.down" : "laptopcomputer")
                        .font(.body.weight(.medium))
                        .foregroundStyle(isActive ? Color.nbBrown : Color.nbInk)

                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(host.macName)
                                .font(.subheadline.weight(isActive ? .semibold : .medium))
                                .foregroundStyle(Color.nbInk)
                                .lineLimit(1)

                            StatusBadgePill(
                                text: transportLabel,
                                foreground: isActive && isConnected ? Color.nbGreen : Color.nbMuted,
                                background: isActive && isConnected ? Color.nbGreen.opacity(0.11) : Color.nbLinen,
                                border: isActive && isConnected ? Color.nbGreen.opacity(0.28) : Color.nbBorder
                            )

                            if host.readonly {
                                ViewOnlyBadge()
                            }
                        }

                        Text(statusSubtitle)
                            .font(.caption)
                            .foregroundStyle(Color.nbMuted)
                            .lineLimit(1)
                    }

                    Spacer()

                    if isActive {
                        Image(systemName: "checkmark.circle.fill")
                            .foregroundStyle(isConnected ? Color.nbGreen : Color.nbBrown)
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            Divider()
                .overlay(Color.nbBorder)

            HStack(spacing: 8) {
                if !isActive {
                    CompactActionButton(
                        title: "Connect",
                        systemImage: "bolt.horizontal.fill",
                        variant: .brown,
                        compact: true,
                        action: onSelect
                    )
                }

                CompactActionButton(
                    title: "Access ▾",
                    systemImage: "checklist",
                    variant: .outline,
                    compact: true,
                    action: onAccess
                )

                Spacer()

                CompactActionButton(
                    title: "Unlink",
                    systemImage: "trash",
                    variant: .danger,
                    compact: true,
                    action: onUnlink
                )
            }
        }
        .padding(12)
        .background(isActive ? Color.nbIvory : Color.white, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .stroke(isActive ? Color.nbBrown.opacity(0.45) : Color.nbBorder, lineWidth: 1)
        )
        .opacity(appeared || reduceMotion ? 1 : 0)
        .offset(y: (appeared || reduceMotion) ? 0 : 12)
        .onAppear {
            guard !appeared else { return }
            if reduceMotion {
                appeared = true
            } else {
                withAnimation(.spring(response: 0.36, dampingFraction: 0.84)) {
                    appeared = true
                }
            }
        }
    }
}
