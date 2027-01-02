import SwiftUI

/// White section card container for Settings and Connect views.
/// Tokens: white background, 14pt corner radius, 1pt #E4DDD3 border, 15pt padding, 12pt section spacing.
struct SettingsCard<Content: View>: View {
    let title: String?
    let footer: String?
    let padding: CGFloat
    @ViewBuilder let content: Content

    init(
        title: String? = nil,
        footer: String? = nil,
        padding: CGFloat = 15,
        @ViewBuilder content: () -> Content
    ) {
        self.title = title
        self.footer = footer
        self.padding = padding
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let title, !title.isEmpty {
                Text(title.uppercased())
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.nbMuted)
                    .padding(.horizontal, 4)
            }

            VStack(alignment: .leading, spacing: 12) {
                content
            }
            .padding(padding)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.white, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .stroke(Color.nbBorder, lineWidth: 1)
            )
            .shadow(color: Color.nbObsidian.opacity(0.035), radius: 8, y: 2)

            if let footer, !footer.isEmpty {
                Text(footer)
                    .font(.caption)
                    .foregroundStyle(Color.nbMuted)
                    .padding(.horizontal, 4)
            }
        }
    }
}
