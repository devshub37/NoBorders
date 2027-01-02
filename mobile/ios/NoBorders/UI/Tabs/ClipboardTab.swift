import PhotosUI
import SwiftUI
import UIKit

struct ClipboardTab: View {
    @EnvironmentObject var manager: HybridConnectionManager
    @Binding var actionError: String?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    @State private var clipDraft = ""
    @State private var clipDraftImage: UIImage? = nil
    @State private var clipPhotoItem: PhotosPickerItem? = nil
    @State private var clipFeedback: String? = nil
    @State private var clipFeedbackTask: Task<Void, Never>? = nil
    @State private var jellyScaleX: CGFloat = 1.0
    @State private var jellyScaleY: CGFloat = 1.0
    @State private var jellyTask: Task<Void, Never>? = nil

    var body: some View {
        NavigationStack {
            VStack(spacing: 12) {
                if let draftImg = clipDraftImage {
                    ZStack(alignment: .topTrailing) {
                        Image(uiImage: draftImg)
                            .resizable()
                            .scaledToFit()
                            .frame(maxWidth: .infinity, maxHeight: 140)
                            .padding(8)
                            .background(Color.white, in: RoundedRectangle(cornerRadius: 10))
                            .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.nbLinen, lineWidth: 1))
                        Button {
                            clipDraftImage = nil
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(.title3)
                                .foregroundStyle(Color.nbObsidian, Color.nbIvory)
                                .padding(8)
                        }
                        .accessibilityLabel("Clear draft image")
                    }
                } else {
                    TextEditor(text: $clipDraft)
                        .frame(height: 92)
                        .padding(6)
                        .background(Color.white, in: RoundedRectangle(cornerRadius: 10))
                        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.nbLinen, lineWidth: 1))
                        .accessibilityLabel("Clipboard text draft")
                }

                HStack(spacing: 12) {
                    Button("Paste from iPhone") {
                        if UIPasteboard.general.hasImages, let img = UIPasteboard.general.image {
                            clipDraftImage = img
                            clipDraft = ""
                        } else {
                            let str = (UIPasteboard.general.string ?? "").replacingOccurrences(of: "\u{fffc}", with: "")
                            clipDraft = str
                            clipDraftImage = nil
                        }
                    }
                    .foregroundStyle(Color.nbInk)

                    PhotosPicker(selection: $clipPhotoItem, matching: .images, photoLibrary: .shared()) {
                        Image(systemName: "photo")
                            .foregroundStyle(Color.nbBrown)
                    }
                    .accessibilityLabel("Attach image from Photos")
                    .onChange(of: clipPhotoItem) { newItem in
                        guard let newItem else { return }
                        clipPhotoItem = nil
                        Task {
                            if let data = try? await newItem.loadTransferable(type: Data.self),
                               let img = UIImage(data: data) {
                                clipDraftImage = img
                                clipDraft = ""
                            }
                        }
                    }

                    Spacer()

                    Button("Send to Device") {
                        if let img = clipDraftImage {
                            Task {
                                let ok = await manager.pushClipboardImage(img)
                                if ok {
                                    clipDraftImage = nil
                                    showClipFeedback("Image sent ✓")
                                } else {
                                    actionError = manager.isConnected
                                        ? "Could not send image (exceeds 1.5 MB limit)."
                                        : "Connect to a device first."
                                }
                            }
                        } else {
                            let val = clipDraft
                            Task {
                                let ok = await manager.pushClipboard(val)
                                if ok {
                                    clipDraft = ""
                                    showClipFeedback("Sent ✓")
                                } else {
                                    actionError = manager.isConnected
                                        ? "Could not send text (exceeds 2M character limit)."
                                        : "Connect to a device first."
                                }
                            }
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(Color.nbBrown)
                    .disabled(clipDraftImage == nil && clipDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }

                if let fb = clipFeedback {
                    HStack {
                        HStack(spacing: 6) {
                            Image(systemName: "checkmark.circle.fill")
                                .font(.caption.weight(.bold))
                            Text(fb)
                                .font(.caption.weight(.semibold))
                        }
                        .foregroundStyle(Color.nbGreen)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(Color.nbGreen.opacity(0.12), in: Capsule())
                        .overlay(Capsule().stroke(Color.nbGreen.opacity(0.28), lineWidth: 1))
                        .scaleEffect(x: jellyScaleX, y: jellyScaleY, anchor: .center)
                        .accessibilityAddTraits(.isStaticText)

                        Spacer()
                    }
                    .transition(.opacity.combined(with: .scale(scale: 0.92, anchor: .leading)))
                }

                if manager.clipboardHistory.isEmpty {
                    VStack(spacing: 10) {
                        Spacer()
                        Image(systemName: "doc.on.clipboard")
                            .font(.system(size: 36))
                            .foregroundStyle(Color.nbBrown.opacity(0.7))
                        Text("No Clipboard History Yet")
                            .font(.headline)
                            .foregroundStyle(Color.nbInk)
                        Text(manager.autoClipboardSync
                            ? "Copy text or images on either device, or send a note above."
                            : "Auto-sync is off. Use Send to Device above to share clipboard items manually.")
                            .font(.subheadline)
                            .foregroundStyle(Color.nbMuted)
                            .multilineTextAlignment(.center)
                            .padding(.horizontal, 24)
                        Spacer()
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    List(manager.clipboardHistory) { item in
                        if item.isImage {
                            if let data = item.imageData, let img = UIImage(data: data) {
                                VStack(alignment: .leading, spacing: 8) {
                                    Image(uiImage: img)
                                        .resizable()
                                        .scaledToFit()
                                        .frame(maxWidth: .infinity, maxHeight: 180)
                                        .clipShape(RoundedRectangle(cornerRadius: 8))
                                        .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.nbLinen, lineWidth: 1))

                                    HStack(spacing: 10) {
                                        Button {
                                            manager.copyImageToPasteboard(img)
                                            showClipFeedback("Copied ✓")
                                        } label: {
                                            Label("Copy", systemImage: "doc.on.doc")
                                                .font(.caption.weight(.medium))
                                        }
                                        .buttonStyle(.bordered)
                                        .tint(Color.nbBrown)

                                        Button {
                                            saveClipboardImageToPhotos(img)
                                        } label: {
                                            Label("Save Image", systemImage: "square.and.arrow.down")
                                                .font(.caption.weight(.medium))
                                        }
                                        .buttonStyle(.bordered)
                                        .tint(Color.nbObsidian)

                                        Spacer()
                                    }
                                }
                                .padding(.vertical, 4)
                            } else {
                                HStack(spacing: 8) {
                                    Image(systemName: "photo")
                                        .foregroundStyle(Color.nbMuted)
                                    Text(item.text.isEmpty ? "[Image]" : item.text)
                                        .foregroundStyle(Color.nbMuted)
                                }
                            }
                        } else {
                            Button {
                                manager.copyTextToPasteboard(item.text)
                                showClipFeedback("Copied ✓")
                            } label: {
                                HStack {
                                    Text(item.text)
                                        .foregroundStyle(Color.nbInk)
                                        .lineLimit(3)
                                    Spacer()
                                    Image(systemName: "doc.on.doc")
                                        .foregroundStyle(Color.nbBrown)
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("Copy clipboard text: \(item.text)")
                        }
                    }
                    .scrollContentBackground(.hidden)
                }
            }
            .padding()
            .background(Color.nbIvory)
            .navigationTitle("Clipboard")
        }
    }

    private func showClipFeedback(_ message: String) {
        if reduceMotion {
            clipFeedback = message
            jellyScaleX = 1.0
            jellyScaleY = 1.0
        } else {
            withAnimation(.spring(response: 0.28, dampingFraction: 0.72)) {
                clipFeedback = message
            }
            triggerJellyPop()
        }
        clipFeedbackTask?.cancel()
        clipFeedbackTask = Task {
            try? await Task.sleep(nanoseconds: 1_800_000_000)
            if !Task.isCancelled {
                if reduceMotion {
                    clipFeedback = nil
                } else {
                    withAnimation(.easeOut(duration: 0.16)) {
                        clipFeedback = nil
                    }
                }
            }
        }
    }

    private func triggerJellyPop() {
        jellyTask?.cancel()
        jellyTask = Task { @MainActor in
            withAnimation(.easeOut(duration: 0.09)) {
                jellyScaleX = 1.12
                jellyScaleY = 0.88
            }
            try? await Task.sleep(nanoseconds: 90_000_000)
            if Task.isCancelled { return }
            withAnimation(.easeInOut(duration: 0.11)) {
                jellyScaleX = 0.95
                jellyScaleY = 1.06
            }
            try? await Task.sleep(nanoseconds: 110_000_000)
            if Task.isCancelled { return }
            withAnimation(.spring(response: 0.24, dampingFraction: 0.58)) {
                jellyScaleX = 1.0
                jellyScaleY = 1.0
            }
        }
    }

    private func saveClipboardImageToPhotos(_ image: UIImage) {
        PhotoSaveHelper.save(image) { err in
            if let err = err {
                actionError = err.localizedDescription
            } else {
                showClipFeedback("Saved to Photos ✓")
            }
        }
    }
}

private final class PhotoSaveHelper: NSObject {
    private static var active: [ObjectIdentifier: PhotoSaveHelper] = [:]
    private let completion: (Error?) -> Void

    private init(completion: @escaping (Error?) -> Void) {
        self.completion = completion
    }

    static func save(_ image: UIImage, completion: @escaping (Error?) -> Void) {
        let helper = PhotoSaveHelper(completion: completion)
        let key = ObjectIdentifier(helper)
        DispatchQueue.main.async {
            active[key] = helper
            UIImageWriteToSavedPhotosAlbum(
                image,
                helper,
                #selector(PhotoSaveHelper.image(_:didFinishSavingWithError:contextInfo:)),
                nil
            )
        }
    }

    @objc func image(_ image: UIImage, didFinishSavingWithError error: Error?, contextInfo: UnsafeRawPointer?) {
        let key = ObjectIdentifier(self)
        DispatchQueue.main.async {
            Self.active.removeValue(forKey: key)
            self.completion(error)
        }
    }
}
