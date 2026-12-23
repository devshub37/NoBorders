import PhotosUI
import SwiftUI
import UIKit

struct ClipboardTab: View {
    @EnvironmentObject var manager: HybridConnectionManager
    @Binding var actionError: String?

    @State private var clipDraft = ""
    @State private var clipDraftImage: UIImage? = nil
    @State private var clipPhotoItem: PhotosPickerItem? = nil
    @State private var clipFeedback: String? = nil
    @State private var clipFeedbackTask: Task<Void, Never>? = nil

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
                    }
                } else {
                    TextEditor(text: $clipDraft)
                        .frame(height: 92)
                        .padding(6)
                        .background(Color.white, in: RoundedRectangle(cornerRadius: 10))
                        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.nbLinen, lineWidth: 1))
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
                            clipDraftImage = nil
                            Task {
                                await manager.pushClipboardImage(img)
                                showClipFeedback("Image sent")
                            }
                        } else {
                            let val = clipDraft
                            clipDraft = ""
                            Task {
                                await manager.pushClipboard(val)
                                showClipFeedback("Sent")
                            }
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(Color.nbBrown)
                    .disabled(clipDraftImage == nil && clipDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }

                if let fb = clipFeedback {
                    Text(fb)
                        .font(.caption.weight(.medium))
                        .foregroundStyle(Color.nbBrown)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }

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
                                        showClipFeedback("Image copied to clipboard")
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
                        HStack {
                            Text(item.text)
                                .foregroundStyle(Color.nbInk)
                                .lineLimit(3)
                            Spacer()
                            Image(systemName: "doc.on.doc")
                                .foregroundStyle(Color.nbBrown)
                        }
                        .contentShape(Rectangle())
                        .onTapGesture {
                            manager.copyTextToPasteboard(item.text)
                            showClipFeedback("Copied to clipboard")
                        }
                    }
                }
                .scrollContentBackground(.hidden)
            }
            .padding()
            .background(Color.nbIvory)
            .navigationTitle("Clipboard")
        }
    }

    private func showClipFeedback(_ message: String) {
        clipFeedback = message
        clipFeedbackTask?.cancel()
        clipFeedbackTask = Task {
            try? await Task.sleep(nanoseconds: 1_800_000_000)
            if !Task.isCancelled {
                clipFeedback = nil
            }
        }
    }

    private func saveClipboardImageToPhotos(_ image: UIImage) {
        PhotoSaveHelper.save(image) { err in
            if let err = err {
                actionError = err.localizedDescription
            } else {
                showClipFeedback("Saved image to Photos")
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
