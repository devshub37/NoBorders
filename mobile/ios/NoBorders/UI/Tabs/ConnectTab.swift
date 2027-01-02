import SwiftUI

struct ConnectTab: View {
    @EnvironmentObject var manager: HybridConnectionManager
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let onOpenAccess: (_ macId: String?, _ title: String) -> Void

    @State private var pin = ""
    @State private var macUrl = ""
    @State private var relayUrl = ""
    @State private var macId = ""
    @State private var showManual = false
    @State private var showingScanner = false
    @State private var pairMessage = ""
    @State private var pairIsError = false
    @State private var isPairing = false
    @State private var entered = false

    private var cleanPin: String {
        pin.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 14) {
                    SettingsCard(title: "Connection") {
                        HStack(spacing: 8) {
                            LivePulseDot(
                                color: manager.isConnected ? Color.nbGreen : Color.nbBrown,
                                isPulsing: manager.isConnected,
                                size: 9
                            )
                            Text(manager.statusText)
                                .foregroundStyle(Color.nbInk)
                            Spacer()
                            if manager.isPaired && manager.isReadOnly {
                                ViewOnlyBadge()
                            }
                        }

                        if manager.isPaired {
                            Text("Linked Device: \(manager.macName)")
                                .font(.subheadline)
                                .foregroundStyle(Color.nbMuted)

                            HStack(spacing: 8) {
                                CompactActionButton(
                                    title: "Reconnect Now",
                                    systemImage: "arrow.clockwise",
                                    variant: .brown,
                                    compact: false
                                ) {
                                    manager.reconnectNow()
                                }

                                CompactActionButton(
                                    title: "Unlink Device",
                                    systemImage: "trash",
                                    variant: .danger,
                                    compact: false
                                ) {
                                    manager.unpair()
                                    pairMessage = ""
                                }
                            }
                        }
                    }

                    if !manager.savedHosts.isEmpty {
                        SettingsCard(title: "Saved Computers") {
                            VStack(spacing: 10) {
                                ForEach(manager.savedHosts) { host in
                                    let isActive = (host.macId == manager.activeMacId && manager.isPaired)
                                    let policySummary = manager.storageHandler.getHostPolicy(macId: host.macId).summaryText
                                    LinkedDeviceCard(
                                        host: host,
                                        isActive: isActive,
                                        isConnected: manager.isConnected,
                                        transportMode: manager.transportMode,
                                        accessSummary: policySummary,
                                        onSelect: {
                                            manager.switchHost(macId: host.macId)
                                        },
                                        onAccess: {
                                            onOpenAccess(host.macId, "Access for \(host.macName)")
                                        },
                                        onUnlink: {
                                            let wasActive = (host.macId == manager.activeMacId)
                                            manager.unpair(macId: host.macId)
                                            if wasActive {
                                                pairMessage = ""
                                            }
                                        }
                                    )
                                }
                            }
                        }
                    }

                    SettingsCard(title: "Scan QR Code") {
                        CompactActionButton(
                            title: "Scan Device QR Code",
                            systemImage: "qrcode.viewfinder",
                            variant: .brown,
                            compact: false,
                            fillWidth: true
                        ) {
                            showingScanner = true
                        }
                    }

                    SettingsCard(title: "Pair with 6-Digit PIN") {
                        TextField("6-Digit PIN", text: $pin)
                            .keyboardType(.numberPad)
                            .padding(10)
                            .background(Color.nbIvory, in: RoundedRectangle(cornerRadius: 8))
                            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.nbBorder, lineWidth: 1))

                        DisclosureGroup("Enter address manually", isExpanded: $showManual.animation(reduceMotion ? nil : .timingCurve(0.22, 1, 0.36, 1, duration: 0.26))) {
                            VStack(spacing: 8) {
                                TextField("Wi-Fi Address (e.g. http://192.168.1.10:8765)", text: $macUrl)
                                    .textInputAutocapitalization(.never)
                                    .autocorrectionDisabled()
                                    .padding(9)
                                    .background(Color.nbIvory, in: RoundedRectangle(cornerRadius: 8))
                                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.nbBorder, lineWidth: 1))
                                TextField("Relay URL (optional)", text: $relayUrl)
                                    .textInputAutocapitalization(.never)
                                    .autocorrectionDisabled()
                                    .padding(9)
                                    .background(Color.nbIvory, in: RoundedRectangle(cornerRadius: 8))
                                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.nbBorder, lineWidth: 1))
                                TextField("Device ID (optional)", text: $macId)
                                    .textInputAutocapitalization(.never)
                                    .autocorrectionDisabled()
                                    .padding(9)
                                    .background(Color.nbIvory, in: RoundedRectangle(cornerRadius: 8))
                                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.nbBorder, lineWidth: 1))
                            }
                            .padding(.top, 8)
                        }
                        .tint(Color.nbBrown)

                        CompactActionButton(
                            title: isPairing ? "Pairing…" : "Connect",
                            systemImage: "link",
                            variant: .black,
                            compact: false,
                            fillWidth: true
                        ) {
                            guard !isPairing, cleanPin.count >= 6 else { return }
                            isPairing = true
                            pairIsError = false
                            pairMessage = "Pairing…"
                            Task {
                                defer { isPairing = false }
                                do {
                                    try await manager.pairWithPin(pin: cleanPin, macUrl: macUrl, relayUrl: relayUrl, macId: macId)
                                    pin = ""
                                    pairIsError = false
                                    pairMessage = "Paired successfully"
                                } catch {
                                    pairIsError = true
                                    pairMessage = error.localizedDescription
                                }
                            }
                        }
                        .disabled(isPairing || cleanPin.count < 6)
                        .opacity((isPairing || cleanPin.count < 6) ? 0.5 : 1.0)

                        if !pairMessage.isEmpty {
                            Text(pairMessage)
                                .font(.caption)
                                .foregroundStyle(pairIsError ? Color.nbDanger : Color.nbMuted)
                        }
                    }

                    SettingsCard(title: "Computers on Same Wi-Fi") {
                        Button {
                            Task { _ = await manager.discoverLanHosts(timeout: 0.9) }
                        } label: {
                            HStack {
                                Label("Scan Wi-Fi / Hotspot", systemImage: "dot.radiowaves.left.and.right")
                                    .foregroundStyle(Color.nbBrown)
                                    .font(.subheadline.weight(.medium))
                                Spacer()
                                if manager.isDiscovering {
                                    ProgressView().controlSize(.small)
                                }
                            }
                        }

                        ForEach(Array(manager.discoveredHosts.enumerated()), id: \.offset) { _, host in
                            let name = (host["device_name"] as? String) ?? "Host"
                            let httpUrl = (host["http_url"] as? String) ?? ((host["lan_urls"] as? [String])?.first ?? "")
                            Divider().overlay(Color.nbBorder)
                            Button {
                                macUrl = httpUrl
                                showManual = true
                            } label: {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(name).foregroundStyle(Color.nbInk).fontWeight(.medium)
                                    Text(httpUrl).font(.caption).foregroundStyle(Color.nbMuted)
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                            }
                        }
                    }
                }
                .padding(14)
                .opacity(entered || reduceMotion ? 1 : 0)
                .offset(y: entered || reduceMotion ? 0 : 8)
                .animation(reduceMotion ? nil : .timingCurve(0.22, 1, 0.36, 1, duration: 0.34), value: entered)
            }
            .onAppear {
                if !entered { entered = true }
            }
            .background(Color.nbIvory)
            .navigationTitle("Connect")
            .sheet(isPresented: $showingScanner) {
                QRScannerView { scanned in
                    pairIsError = false
                    pairMessage = "Connecting via QR…"
                    isPairing = true
                    Task {
                        defer { isPairing = false }
                        do {
                            try await manager.pairWithQrText(scanned)
                            pairIsError = false
                            pairMessage = "Paired successfully"
                        } catch {
                            pairIsError = true
                            pairMessage = error.localizedDescription
                        }
                    }
                }
            }
        }
    }
}
