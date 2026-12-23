import SwiftUI

struct ConnectTab: View {
    @EnvironmentObject var manager: HybridConnectionManager
    let onOpenAccess: (_ macId: String?, _ title: String) -> Void

    @State private var pin = ""
    @State private var macUrl = ""
    @State private var relayUrl = ""
    @State private var macId = ""
    @State private var showManual = false
    @State private var showingScanner = false
    @State private var pairMessage = ""

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 14) {
                    SettingsCard(title: "Connection") {
                        HStack(spacing: 8) {
                            Circle()
                                .fill(manager.isConnected ? Color.nbGreen : Color.nbBrown)
                                .frame(width: 9, height: 9)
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

                        DisclosureGroup("Enter address manually", isExpanded: $showManual) {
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
                            title: "Connect",
                            systemImage: "link",
                            variant: .black,
                            compact: false,
                            fillWidth: true
                        ) {
                            pairMessage = "Pairing…"
                            Task {
                                do {
                                    try await manager.pairWithPin(pin: pin, macUrl: macUrl, relayUrl: relayUrl, macId: macId)
                                    pin = ""
                                    pairMessage = "Paired successfully"
                                } catch {
                                    pairMessage = error.localizedDescription
                                }
                            }
                        }
                        .disabled(pin.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        .opacity(pin.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? 0.5 : 1.0)

                        if !pairMessage.isEmpty {
                            Text(pairMessage)
                                .font(.caption)
                                .foregroundStyle(Color.nbMuted)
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
            }
            .background(Color.nbIvory)
            .navigationTitle("Connect")
            .sheet(isPresented: $showingScanner) {
                QRScannerView { scanned in
                    pairMessage = "Connecting via QR…"
                    Task {
                        do {
                            try await manager.pairWithQrText(scanned)
                            pairMessage = "Paired successfully"
                        } catch {
                            pairMessage = error.localizedDescription
                        }
                    }
                }
            }
        }
    }
}
