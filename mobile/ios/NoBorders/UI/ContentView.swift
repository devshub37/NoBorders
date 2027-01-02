import SwiftUI
import UIKit

struct ContentView: View {
    @EnvironmentObject var manager: HybridConnectionManager
    @Environment(\.openURL) private var openURL
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    @State private var showingFolderPicker = false
    @State private var actionError: String? = nil
    @State private var altStoreFallbackNotice: String? = nil
    @State private var accessTarget: (macId: String?, title: String)? = nil
    @State private var showingAccessSheet = false
    @State private var showLaunchOverlay = ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] == nil

    var body: some View {
        ZStack {
            TabView {
                FilesTab(actionError: $actionError)
                    .tabItem { Label("Device", systemImage: "laptopcomputer") }

                PhoneStorageTab(
                    showingFolderPicker: $showingFolderPicker,
                    onOpenAccess: openAccessSheet
                )
                .tabItem { Label("Phone", systemImage: "folder.badge.plus") }

                ClipboardTab(actionError: $actionError)
                    .tabItem { Label("Clipboard", systemImage: "doc.on.clipboard") }

                ConnectTab(onOpenAccess: openAccessSheet)
                    .tabItem { Label("Connect", systemImage: "qrcode.viewfinder") }

                SettingsTab(
                    showingFolderPicker: $showingFolderPicker,
                    altStoreFallbackNotice: $altStoreFallbackNotice,
                    onOpenAccess: openAccessSheet,
                    onOpenSideStoreOrAltStore: openSideStoreOrAltStore
                )
                .tabItem { Label("Settings", systemImage: "gearshape.fill") }
            }

            if showLaunchOverlay && !reduceMotion {
                LaunchOverlayView {
                    showLaunchOverlay = false
                }
                .transition(.opacity)
                .zIndex(100)
            }
        }
        .onAppear {
            if reduceMotion {
                showLaunchOverlay = false
            }
        }
        .sheet(isPresented: $showingFolderPicker) {
            FolderPicker { url in
                do {
                    try manager.storageHandler.addSharedFolder(url: url)
                    manager.refreshPermissionStatuses()
                } catch {
                    actionError = error.localizedDescription
                }
            }
        }
        .sheet(isPresented: $showingAccessSheet) {
            let target = accessTarget
            IOSAccessControlSheet(
                title: target?.title ?? "Shared Folders & Files",
                initialPolicy: target?.macId.map { manager.storageHandler.getHostPolicy(macId: $0) } ?? manager.storageHandler.getDefaultPolicy(),
                loadChildren: { path in manager.storageHandler.listDirUnfiltered(vpath: path) },
                onSave: { nextPol in
                    if let id = target?.macId {
                        manager.storageHandler.setHostPolicy(macId: id, policy: nextPol)
                        manager.recordRecentOption("Device File Access")
                    } else {
                        manager.storageHandler.setDefaultPolicy(nextPol)
                        manager.recordRecentOption("Default File Access")
                    }
                    showingAccessSheet = false
                },
                onCancel: { showingAccessSheet = false }
            )
        }
        .tint(Color.nbBrown)
        .alert("Error", isPresented: Binding(get: { actionError != nil }, set: { if !$0 { actionError = nil } })) {
            Button("OK", role: .cancel) { actionError = nil }
        } message: {
            Text(actionError ?? "")
        }
        .alert(
            "Update Available · v\(manager.availableUpdate?.latestVersion ?? "")",
            isPresented: $manager.updatePromptPending
        ) {
            Button("Update via SideStore / AltStore") {
                manager.dismissUpdatePrompt(skipVersion: false)
                openSideStoreOrAltStore()
            }
            if let notesUrl = ExternalURLValidator.safeHttpsURL(from: manager.availableUpdate?.releaseNotesUrl) {
                Button("Open Release Page") {
                    manager.dismissUpdatePrompt(skipVersion: false)
                    openURL(notesUrl)
                }
            }
            if let latest = manager.availableUpdate?.latestVersion {
                Button("Skip v\(latest)") {
                    manager.dismissUpdatePrompt(skipVersion: true)
                }
            }
            Button("Not Now", role: .cancel) {
                manager.dismissUpdatePrompt(skipVersion: false)
            }
        } message: {
            Text("Installed: v\(manager.currentAppVersion)\nNew release: v\(manager.availableUpdate?.latestVersion ?? "")\n\nWould you like to update now or stay on your current version?")
        }
    }

    private func openAccessSheet(macId: String?, title: String) {
        accessTarget = (macId, title)
        showingAccessSheet = true
    }

    private func openSideStoreOrAltStore() {
        altStoreFallbackNotice = nil
        let sourceUrl = HybridConnectionManager.altStoreSourceUrl
        let encoded = sourceUrl.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? sourceUrl
        guard let altStoreUrl = URL(string: "altstore://source?url=\(encoded)") else {
            manager.copyTextToPasteboard(sourceUrl)
            altStoreFallbackNotice = "SideStore / AltStore source URL copied to clipboard."
            return
        }
        UIApplication.shared.open(altStoreUrl, options: [:]) { opened in
            Task { @MainActor in
                if !opened {
                    manager.copyTextToPasteboard(sourceUrl)
                    altStoreFallbackNotice = "SideStore / AltStore not detected — source URL copied to clipboard."
                }
            }
        }
    }
}
