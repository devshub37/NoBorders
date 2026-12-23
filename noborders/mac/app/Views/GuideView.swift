import SwiftUI

struct GuideSheetView: View {
    @ObservedObject var ui: NoBordersUIState

    var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .center) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Quick Guide")
                        .font(.system(size: 16, weight: .bold))
                        .foregroundStyle(NBTheme.white)
                    Text("How to connect & what NoBorders can do")
                        .font(.system(size: 11.5))
                        .foregroundStyle(NBTheme.brownLight)
                }
                Spacer()
                CompactActionButton("Done", variant: .subtleDark, compact: true) {
                    ui.showingGuideSheet = false
                }
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 14)
            .background(NBTheme.obsidian)

            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    guideSection("How to Connect") {
                        guideStep("1.", "Keep NoBorders open on this Mac.")
                        guideStep("2.", "Scan the QR code from your phone, or enter the 6-digit PIN.")
                        guideStep("3.", "Allow folder prompts once — the device appears in Linked Devices.")
                    }

                    guideSection("Ways to Connect") {
                        guideRow("Same Wi-Fi / Hotspot", "Fastest direct local link, no internet needed.")
                        guideRow("Private Relay", "Encrypted tunnel across different networks.")
                        guideRow("Web Browser / Safari", "Open the host link — no app install needed.")
                        guideRow("Termux CLI", "Headless Android agent from Connect / QR.")
                    }

                    guideSection("Features") {
                        guideRow("Files & Streaming", "Browse, upload, download, ZIP & edit text.")
                        guideRow("View Only Default", "New devices are read-only; adjust via Access ▾.")
                        guideRow("Native Mount", "Auto-opens in Finder, File Explorer, or Files app.")
                        guideRow("Clipboard Sync", "Instant text & image sharing across linked devices.")
                        guideRow("Media Player", "Built-in video & audio streaming player.")
                        guideRow("Devices & Updates", "One remembered entry per device & optional update checks.")
                    }
                }
                .padding(16)
            }
            .background(NBTheme.ivory)
        }
        .frame(width: 440, height: 520)
    }

    private func guideSection<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        NBCard(padding: 12) {
            VStack(alignment: .leading, spacing: 7) {
                Text(title)
                    .font(.system(size: 13, weight: .bold))
                    .foregroundStyle(NBTheme.ink)
                content()
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func guideStep(_ num: String, _ text: String) -> some View {
        HStack(alignment: .top, spacing: 6) {
            Text(num)
                .font(.system(size: 12, weight: .bold))
                .foregroundStyle(NBTheme.brown)
            Text(text)
                .font(.system(size: 12))
                .foregroundStyle(NBTheme.ink)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func guideRow(_ title: String, _ detail: String) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(title)
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(NBTheme.ink)
            Text(detail)
                .font(.system(size: 11.5))
                .foregroundStyle(NBTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}
