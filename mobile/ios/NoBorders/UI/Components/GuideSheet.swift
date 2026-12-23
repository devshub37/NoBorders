import SwiftUI

struct GuideSheet: View {
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 12) {
                    SettingsCard(title: "How to Connect") {
                        VStack(alignment: .leading, spacing: 6) {
                            guideStep("1. Open NoBorders on your host Mac or Windows PC.")
                            guideStep("2. Scan the QR code or enter the 6-digit PIN.")
                            guideStep("3. Allow folder prompts once — it appears in Linked Devices.")
                        }
                    }

                    SettingsCard(title: "Ways to Connect") {
                        VStack(alignment: .leading, spacing: 8) {
                            guideRow("Same Wi-Fi / Hotspot", "Fastest direct local link, no internet needed.")
                            guideRow("Private Relay", "Encrypted tunnel across different networks.")
                            guideRow("Web Browser / Safari", "Open the host link — no app install needed.")
                            guideRow("Termux CLI", "Headless Android agent from Connect / QR.")
                        }
                    }

                    SettingsCard(title: "Features") {
                        VStack(alignment: .leading, spacing: 8) {
                            guideRow("Files & Streaming", "Browse, upload, download, ZIP & edit text.")
                            guideRow("View Only Default", "New devices are read-only; adjust via Access ▾.")
                            guideRow("Native Mount", "Opens in Finder, File Explorer, or Files app.")
                            guideRow("Clipboard Sync", "Instant text & image sharing across devices.")
                            guideRow("Media Player", "Built-in video & audio streaming player.")
                            guideRow("Devices & Updates", "One entry per device & optional update checks.")
                        }
                    }
                }
                .padding(14)
            }
            .background(Color.nbIvory)
            .navigationTitle("Quick Guide")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                        .foregroundStyle(Color.nbBrown)
                }
            }
        }
    }

    private func guideStep(_ text: String) -> some View {
        Text(text)
            .font(.subheadline)
            .foregroundStyle(Color.nbInk)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func guideRow(_ title: String, _ detail: String) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(title)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(Color.nbInk)
            Text(detail)
                .font(.caption)
                .foregroundStyle(Color.nbMuted)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
