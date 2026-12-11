import QuickLook
import SwiftUI
import UniformTypeIdentifiers

private extension Color {
    static let nbObsidian = Color(red: 17 / 255, green: 15 / 255, blue: 13 / 255)
    static let nbIvory = Color(red: 248 / 255, green: 245 / 255, blue: 240 / 255)
    static let nbBrown = Color(red: 125 / 255, green: 78 / 255, blue: 45 / 255)
    static let nbInk = Color(red: 20 / 255, green: 17 / 255, blue: 14 / 255)
    static let nbMuted = Color(red: 111 / 255, green: 98 / 255, blue: 86 / 255)
}

struct ContentView: View {
    @EnvironmentObject var manager: HybridConnectionManager
    @State private var macPath = ""
    @State private var macEntries: [[String: Any]] = []
    @State private var previewURL: URL? = nil
    @State private var isPreparingPreview = false
    @State private var showingFolderPicker = false
    @State private var clipDraft = ""
    @State private var pin = ""
    @State private var macUrl = ""
    @State private var relayUrl = ""
    @State private var macId = ""
    @State private var showManual = false
    @State private var pairMessage = ""

    var body: some View {
        TabView {
            NavigationStack {
                List {
                    if !macPath.isEmpty {
                        Button("← Up") {
                            macPath = (macPath as NSString).deletingLastPathComponent
                            Task { await reloadMac() }
                        }
                        .foregroundStyle(Color.nbBrown)
                    }
                    ForEach(Array(macEntries.enumerated()), id: \.offset) { _, entry in
                        let name = (entry["name"] as? String) ?? ""
                        let isDir = (entry["is_dir"] as? Bool) ?? false
                        let path = (entry["path"] as? String) ?? ""
                        Button {
                            if isDir {
                                macPath = path
                                Task { await reloadMac() }
                            } else {
                                Task {
                                    isPreparingPreview = true
                                    defer { isPreparingPreview = false }
                                    if let url = try? await manager.downloadMacFileToTemp(vpath: path, fileName: name) {
                                        previewURL = url
                                    }
                                }
                            }
                        } label: {
                            HStack(spacing: 12) {
                                Image(systemName: isDir ? "folder.fill" : "doc")
                                    .foregroundStyle(isDir ? Color.nbBrown : Color.nbInk)
                                Text(name)
                                    .foregroundStyle(Color.nbInk)
                                Spacer()
                                if !isDir, let size = entry["size"] as? Int {
                                    Text(ByteCountFormatter.string(fromByteCount: Int64(size), countStyle: .file))
                                        .font(.caption)
                                        .foregroundStyle(Color.nbMuted)
                                }
                            }
                        }
                    }
                }
                .scrollContentBackground(.hidden)
                .background(Color.nbIvory)
                .navigationTitle(macPath.isEmpty ? "Mac" : macPath)
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) {
                        HStack {
                            if isPreparingPreview {
                                ProgressView()
                            }
                            Button("Refresh") { Task { await reloadMac() } }
                                .foregroundStyle(Color.nbBrown)
                        }
                    }
                }
                .sheet(isPresented: Binding(get: { previewURL != nil }, set: { if !$0 { previewURL = nil } })) {
                    if let url = previewURL {
                        QuickLookPreview(url: url)
                    }
                }
            }
            .tabItem { Label("Mac", systemImage: "laptopcomputer") }
            .task(id: manager.isConnected) {
                if manager.isConnected { await reloadMac() }
            }

            NavigationStack {
                List {
                    Section("Shared Folders") {
                        Label("NoBorders Folder", systemImage: "folder.fill")
                            .foregroundStyle(Color.nbInk)
                        ForEach(manager.storageHandler.sharedFolders) { folder in
                            Label(folder.name, systemImage: "folder")
                                .foregroundStyle(Color.nbInk)
                        }
                    }
                    Section {
                        Button("Add iPhone Folder") {
                            showingFolderPicker = true
                        }
                        .foregroundStyle(Color.nbBrown)
                    }
                }
                .scrollContentBackground(.hidden)
                .background(Color.nbIvory)
                .navigationTitle("Phone")
                .sheet(isPresented: $showingFolderPicker) {
                    FolderPicker { url in
                        try? manager.storageHandler.addSharedFolder(url: url)
                    }
                }
            }
            .tabItem { Label("Phone", systemImage: "folder.badge.plus") }

            NavigationStack {
                VStack(spacing: 12) {
                    TextField("Text to send to Mac…", text: $clipDraft)
                        .textFieldStyle(.roundedBorder)
                    HStack {
                        Button("Paste") {
                            clipDraft = UIPasteboard.general.string ?? ""
                        }
                        .foregroundStyle(Color.nbInk)
                        Spacer()
                        Button("Send") {
                            let val = clipDraft
                            clipDraft = ""
                            Task { await manager.pushClipboard(val) }
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(Color.nbBrown)
                    }
                    List(manager.clipboardHistory, id: \.self) { item in
                        Text(item)
                            .foregroundStyle(Color.nbInk)
                            .onTapGesture { UIPasteboard.general.string = item }
                    }
                    .scrollContentBackground(.hidden)
                }
                .padding()
                .background(Color.nbIvory)
                .navigationTitle("Clipboard")
            }
            .tabItem { Label("Clipboard", systemImage: "doc.on.clipboard") }

            NavigationStack {
                Form {
                    Section("Link Status") {
                        Text(manager.statusText)
                            .foregroundStyle(Color.nbInk)
                    }
                    Section("Link with PIN") {
                        TextField("6-Digit PIN", text: $pin)
                            .keyboardType(.numberPad)
                        DisclosureGroup("Manual URL / Relay", isExpanded: $showManual) {
                            TextField("Mac URL (optional)", text: $macUrl)
                                .autocapitalization(.none)
                            TextField("Relay URL (optional)", text: $relayUrl)
                                .autocapitalization(.none)
                            TextField("Mac ID (optional)", text: $macId)
                                .autocapitalization(.none)
                        }
                        Button("Connect") {
                            Task {
                                do {
                                    try await manager.pairWithPin(pin: pin, macUrl: macUrl, relayUrl: relayUrl, macId: macId)
                                    pairMessage = "Linked"
                                } catch {
                                    pairMessage = error.localizedDescription
                                }
                            }
                        }
                        .frame(maxWidth: .infinity)
                        .buttonStyle(.borderedProminent)
                        .tint(Color.nbObsidian)
                        if !pairMessage.isEmpty {
                            Text(pairMessage).font(.caption).foregroundStyle(Color.nbMuted)
                        }
                    }
                }
                .scrollContentBackground(.hidden)
                .background(Color.nbIvory)
                .navigationTitle("Connect")
            }
            .tabItem { Label("Connect", systemImage: "qrcode") }
        }
        .tint(Color.nbBrown)
    }

    private func reloadMac() async {
        if let res = try? await manager.callMac(method: "fs.list", params: ["path": macPath]),
           let list = res["entries"] as? [[String: Any]] {
            macEntries = list
        }
    }
}

struct QuickLookPreview: UIViewControllerRepresentable {
    let url: URL

    func makeCoordinator() -> Coordinator { Coordinator(url: url) }

    func makeUIViewController(context: Context) -> UINavigationController {
        let controller = QLPreviewController()
        controller.dataSource = context.coordinator
        return UINavigationController(rootViewController: controller)
    }

    func updateUIViewController(_ uiViewController: UINavigationController, context: Context) {}

    final class Coordinator: NSObject, QLPreviewControllerDataSource {
        let url: URL
        init(url: URL) { self.url = url }
        func numberOfPreviewItems(in controller: QLPreviewController) -> Int { 1 }
        func previewController(_ controller: QLPreviewController, previewItemAt index: Int) -> QLPreviewItem {
            url as NSURL
        }
    }
}

struct FolderPicker: UIViewControllerRepresentable {
    let onPick: (URL) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(onPick: onPick) }

    func makeUIViewController(context: Context) -> UIDocumentPickerViewController {
        let vc = UIDocumentPickerViewController(forOpeningContentTypes: [.folder])
        vc.delegate = context.coordinator
        return vc
    }

    func updateUIViewController(_ uiViewController: UIDocumentPickerViewController, context: Context) {}

    final class Coordinator: NSObject, UIDocumentPickerDelegate {
        let onPick: (URL) -> Void
        init(onPick: @escaping (URL) -> Void) { self.onPick = onPick }
        func documentPicker(_ controller: UIDocumentPickerViewController, didPickDocumentsAt urls: [URL]) {
            if let first = urls.first { onPick(first) }
        }
    }
}
