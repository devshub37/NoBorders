import AppKit
import SwiftUI

/// Live Pulse Beacon (`live-pulse`, #66/seq #64) around the peer status dot when connected.
private struct NBPeerPulseDot: View {
    let connected: Bool
    @State private var pulseActive = false

    var body: some View {
        let reduce = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        ZStack {
            if connected && !reduce {
                Circle()
                    .stroke(NBTheme.ok.opacity(pulseActive ? 0.0 : 0.65), lineWidth: 1.5)
                    .frame(width: 9, height: 9)
                    .scaleEffect(pulseActive ? 2.45 : 1.0)
                    .allowsHitTesting(false)
            }
            Circle()
                .fill(connected ? NBTheme.ok : NBTheme.borderStrong)
                .frame(width: 9, height: 9)
                .overlay(Circle().stroke(NBTheme.ivory, lineWidth: 1.5))
        }
        .onAppear {
            startPulseIfNeeded()
        }
        .onChange(of: connected) { _ in
            startPulseIfNeeded()
        }
    }

    private func startPulseIfNeeded() {
        let reduce = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        guard connected && !reduce else {
            pulseActive = false
            return
        }
        pulseActive = false
        withAnimation(.easeOut(duration: 1.8).repeatForever(autoreverses: false)) {
            pulseActive = true
        }
    }
}

/// Shared LinkedDeviceCard primitive (SPEC §3.4): corner radius 12pt, inner padding 12pt,
/// header/action gap 8pt, hairline divider, online indicator, transport pill, ViewOnlyBadge,
/// access summary, and action row.
struct PeerRowView: View {
    let peer: PeerInfo
    @ObservedObject var client: NoBordersHubClient
    @ObservedObject var ui: NoBordersUIState
    @State private var spotlightPoint: CGPoint? = nil

    var body: some View {
        let reduce = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        VStack(alignment: .leading, spacing: NBTheme.linkedDeviceGap) {
            HStack(alignment: .center, spacing: 11) {
                ZStack(alignment: .bottomTrailing) {
                    ZStack {
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(peer.connected ? NBTheme.obsidian : NBTheme.linen)
                            .frame(width: 38, height: 38)
                        Image(systemName: peer.platform == "ios" ? "iphone" : "smartphone")
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(peer.connected ? NBTheme.brownLight : NBTheme.muted)
                    }
                    NBPeerPulseDot(connected: peer.connected)
                        .offset(x: 2, y: 2)
                }

                VStack(alignment: .leading, spacing: 3) {
                    HStack(alignment: .center, spacing: 6) {
                        Text(peer.name)
                            .font(.system(size: 13.5, weight: .bold))
                            .foregroundStyle(NBTheme.ink)
                            .lineLimit(1)
                            .truncationMode(.tail)
                            .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)

                        HStack(spacing: 5) {
                            if peer.connected {
                                NBBadgePill(
                                    peer.transport == "relay" ? "Relay" : "Same Wi-Fi",
                                    fg: NBTheme.ok,
                                    bg: NBTheme.ok.opacity(0.11),
                                    horizontalPadding: 8,
                                    verticalPadding: 3
                                )
                            } else {
                                NBBadgePill(
                                    "Offline",
                                    fg: NBTheme.muted,
                                    bg: NBTheme.linen,
                                    horizontalPadding: 8,
                                    verticalPadding: 3
                                )
                            }
                            if peer.isBrowserBridge {
                                NBBadgePill(
                                    "Browser",
                                    fg: NBTheme.brown,
                                    bg: NBTheme.brownSoft,
                                    horizontalPadding: 8,
                                    verticalPadding: 3
                                )
                            }
                            if peer.readonly {
                                ViewOnlyBadge()
                            }
                        }
                        .fixedSize(horizontal: true, vertical: false)
                    }

                    Text(
                        peer.connected
                            ? (peer.finderMounted ? "Mounted in Finder · \(peer.mountedPath ?? client.drivesDir)" : "Connected · \(peer.accessPolicy.summaryText(totalRoots: client.macRoots.count, readonly: peer.readonly))")
                            : "Paired · \(peer.accessPolicy.summaryText(totalRoots: client.macRoots.count, readonly: peer.readonly))"
                    )
                    .font(.system(size: 11.5))
                    .foregroundStyle(NBTheme.muted)
                    .lineLimit(1)
                    .truncationMode(.tail)
                }
            }

            if peer.isBrowserBridge {
                Text("Browser mode only shows files picked in the phone’s Share tab (keep that tab open). Use the NoBorders Android app for full phone storage.")
                    .font(.system(size: 11))
                    .foregroundStyle(NBTheme.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if let err = peer.mountError, !err.isEmpty {
                Text("Finder mount note: \(err)")
                    .font(.system(size: 11))
                    .foregroundStyle(NBTheme.danger)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Rectangle()
                .fill(NBTheme.border.opacity(0.7))
                .frame(height: 1)

            HStack(spacing: NBTheme.linkedDeviceGap) {
                Spacer(minLength: 0)

                if peer.connected {
                    CompactActionButton(variant: .brown, compact: true) {
                        Task { await client.openPeerInFinder(peerId: peer.peerId) }
                    } label: {
                        Label("Open in Finder", systemImage: "macwindow.on.rectangle")
                    }
                }

                CompactActionButton(variant: .outline, compact: true) {
                    ui.openAccessPopoverPeerId = (ui.openAccessPopoverPeerId == peer.peerId) ? nil : peer.peerId
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "folder.badge.gearshape")
                        Text("Access")
                        Image(systemName: "chevron.down")
                            .font(.system(size: 9, weight: .bold))
                    }
                }
                .popover(
                    isPresented: Binding(
                        get: { ui.openAccessPopoverPeerId == peer.peerId },
                        set: { isOpen in
                            if !isOpen && ui.openAccessPopoverPeerId == peer.peerId {
                                ui.openAccessPopoverPeerId = nil
                            }
                        }
                    ),
                    arrowEdge: .bottom
                ) {
                    NBAccessControlPopover(
                        title: "\(peer.name) Access",
                        client: client,
                        policy: peer.accessPolicy,
                        showReadonlyToggle: true,
                        readonly: peer.readonly,
                        showApplyAll: false,
                        onToggleReadonly: { ro in
                            Task {
                                await client.updatePeerAccessPolicy(peerId: peer.peerId, policy: peer.accessPolicy, readonly: ro)
                            }
                        },
                        onPolicyChange: { updated in
                            Task {
                                await client.updatePeerAccessPolicy(peerId: peer.peerId, policy: updated)
                            }
                        },
                        onApplyAll: nil,
                        onClose: { ui.openAccessPopoverPeerId = nil }
                    )
                }

                CompactActionButton("Unlink", variant: .danger, compact: true) {
                    Task { await client.unlinkPeer(peerId: peer.peerId) }
                }
            }
        }
        .padding(NBTheme.linkedDevicePadding)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NBTheme.ivory)
        .overlay {
            if let pt = spotlightPoint, !reduce {
                Circle()
                    .fill(
                        RadialGradient(
                            colors: [
                                NBTheme.brownLight.opacity(0.20),
                                NBTheme.brown.opacity(0.06),
                                Color.clear,
                            ],
                            center: .center,
                            startRadius: 0,
                            endRadius: 96
                        )
                    )
                    .frame(width: 192, height: 192)
                    .position(pt)
                    .allowsHitTesting(false)
            }
        }
        .clipShape(RoundedRectangle(cornerRadius: NBTheme.linkedDeviceCornerRadius, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: NBTheme.linkedDeviceCornerRadius, style: .continuous)
                .stroke(spotlightPoint != nil ? NBTheme.borderStrong : NBTheme.border, lineWidth: 1)
        )
        .onContinuousHover(coordinateSpace: .local) { phase in
            switch phase {
            case .active(let location):
                spotlightPoint = location
            case .ended:
                spotlightPoint = nil
            }
        }
    }
}

typealias LinkedDeviceCard = PeerRowView
