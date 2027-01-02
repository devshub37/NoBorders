import SwiftUI

struct SettingsTab: View {
    @EnvironmentObject var manager: HybridConnectionManager
    @Environment(\.openURL) private var openURL

    @Binding var showingFolderPicker: Bool
    @Binding var altStoreFallbackNotice: String?
    let onOpenAccess: (_ macId: String?, _ title: String) -> Void
    let onOpenSideStoreOrAltStore: () -> Void

    @State private var deviceNameDraft = ""
    @State private var showingGuideSheet = false
    @State private var isCopyingDebugInfo = false
    @State private var debugCopyNotice: String? = nil

    private var displayedUpdateNotice: String? {
        if let fallback = altStoreFallbackNotice, !fallback.isEmpty {
            return fallback
        }
        guard let msg = manager.updateStatusMessage, !msg.isEmpty else {
            return nil
        }
        if let update = manager.availableUpdate, msg == "Version \(update.latestVersion) is available." {
            return nil
        }
        return msg
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 13) {
                    if !manager.recentOptions.isEmpty {
                        SettingsCard(title: "Recently Used") {
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 8) {
                                    ForEach(manager.recentOptions.prefix(6), id: \.self) { label in
                                        CompactActionButton(title: label, variant: .outline, compact: true) {
                                            switch label {
                                            case "Default File Access":
                                                onOpenAccess(nil, "Default Shared Folders & Files")
                                            case "Grant All Permissions":
                                                Task { await manager.requestAllPermissionsUpfrontIfNeeded(force: true) }
                                            case "Check for Updates":
                                                Task { await manager.checkForAppUpdate(userInitiated: true) }
                                            default:
                                                break
                                            }
                                        }
                                    }
                                }
                                .padding(.vertical, 2)
                            }
                        }
                    }

                    SettingsCard(title: "iPhone Setup & Permissions") {
                        VStack(spacing: 10) {
                            ForEach(["Photos", "Camera", "Notifications", "Files"], id: \.self) { key in
                                HStack {
                                    Text(key).foregroundStyle(Color.nbInk)
                                    Spacer()
                                    Text(manager.permissionStatuses[key] ?? "Unknown")
                                        .font(.caption.weight(.semibold))
                                        .foregroundStyle((manager.permissionStatuses[key] == "Allowed") ? Color.nbGreen : Color.nbMuted)
                                }
                            }

                            Divider().overlay(Color.nbBorder)

                            Button {
                                Task { await manager.requestAllPermissionsUpfrontIfNeeded(force: true) }
                            } label: {
                                Label("Grant All Permissions", systemImage: "checkmark.shield")
                                    .foregroundStyle(Color.nbBrown)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            }

                            Divider().overlay(Color.nbBorder)

                            Button {
                                showingFolderPicker = true
                            } label: {
                                Label("Add Shared Folder (Files App)", systemImage: "folder.badge.plus")
                                    .foregroundStyle(Color.nbInk)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            }

                            Divider().overlay(Color.nbBorder)

                            Button {
                                onOpenAccess(nil, "Default Shared Folders & Files")
                            } label: {
                                HStack {
                                    Label("Default Shared Access ▾", systemImage: "checklist")
                                        .foregroundStyle(Color.nbInk)
                                    Spacer()
                                    Text(manager.storageHandler.getDefaultPolicy().summaryText)
                                        .font(.caption)
                                        .foregroundStyle(Color.nbMuted)
                                }
                            }
                        }
                    }

                    SettingsCard(title: "Device Identity") {
                        TextField("iPhone Display Name", text: $deviceNameDraft)
                            .padding(10)
                            .background(Color.nbIvory, in: RoundedRectangle(cornerRadius: 8))
                            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.nbBorder, lineWidth: 1))
                            .onAppear { deviceNameDraft = manager.effectiveDeviceName }

                        HStack(spacing: 8) {
                            CompactActionButton(
                                title: "Save Device Name",
                                systemImage: "checkmark",
                                variant: .brown,
                                compact: false
                            ) {
                                manager.saveCustomDeviceName(deviceNameDraft)
                            }

                            if manager.isPaired {
                                CompactActionButton(
                                    title: "Reconnect Now",
                                    systemImage: "arrow.clockwise",
                                    variant: .outline,
                                    compact: false
                                ) {
                                    manager.reconnectNow()
                                }
                            }
                        }
                    }

                    SettingsCard(
                        title: "Clipboard Sync",
                        footer: "When disabled, clipboard changes on this iPhone won't sync automatically and remote updates won't overwrite your pasteboard. You can still send or copy items manually."
                    ) {
                        Toggle("Auto-Sync Clipboard", isOn: $manager.autoClipboardSync)
                            .tint(Color.nbBrown)
                    }

                    SettingsCard(
                        title: "App Version & Updates",
                        footer: "SideStore / AltStore source: \(HybridConnectionManager.altStoreSourceUrl)"
                    ) {
                        HStack {
                            Text("Current Version")
                                .foregroundStyle(Color.nbInk)
                            Spacer()
                            Text("v\(manager.currentAppVersion)")
                                .font(.subheadline.monospacedDigit())
                                .foregroundStyle(Color.nbMuted)
                        }

                        if let update = manager.availableUpdate {
                            let isSkipped = manager.skippedUpdateVersion?.caseInsensitiveCompare(update.latestVersion) == .orderedSame
                            VStack(alignment: .leading, spacing: 10) {
                                HStack(spacing: 8) {
                                    Image(systemName: "arrow.down.circle.fill")
                                        .foregroundStyle(Color.nbBrown)
                                    Text(isSkipped ? "v\(update.latestVersion) Available (Skipped)" : "v\(update.latestVersion) Available")
                                        .font(.subheadline.weight(.semibold))
                                        .foregroundStyle(Color.nbIvory)
                                    Spacer()
                                }

                                Text("Install via SideStore / AltStore or view the release page on GitHub.")
                                    .font(.caption)
                                    .foregroundStyle(Color.nbLinen.opacity(0.85))

                                Button {
                                    onOpenSideStoreOrAltStore()
                                } label: {
                                    Label("Update via SideStore / AltStore", systemImage: "arrow.triangle.2.circlepath.circle.fill")
                                        .font(.subheadline.weight(.semibold))
                                        .frame(maxWidth: .infinity)
                                }
                                .buttonStyle(.borderedProminent)
                                .tint(Color.nbBrown)

                                if let notesUrl = ExternalURLValidator.safeHttpsURL(from: update.releaseNotesUrl) {
                                    Button {
                                        openURL(notesUrl)
                                    } label: {
                                        Label("Open Release Page", systemImage: "safari")
                                            .font(.subheadline.weight(.medium))
                                            .frame(maxWidth: .infinity)
                                    }
                                    .buttonStyle(.bordered)
                                    .tint(Color.nbIvory)
                                }
                            }
                            .padding(12)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(Color.nbObsidian, in: RoundedRectangle(cornerRadius: 10))
                        }

                        Divider().overlay(Color.nbBorder)

                        Button {
                            altStoreFallbackNotice = nil
                            manager.recordRecentOption("Check for Updates")
                            Task { await manager.checkForAppUpdate(userInitiated: true) }
                        } label: {
                            HStack {
                                Text(manager.checkingUpdate ? "Checking for Updates…" : "Check for Updates")
                                    .foregroundStyle(Color.nbBrown)
                                    .fontWeight(.medium)
                                Spacer()
                                if manager.checkingUpdate {
                                    ProgressView().controlSize(.small)
                                }
                            }
                        }
                        .disabled(manager.checkingUpdate)

                        if let notice = displayedUpdateNotice {
                            Text(notice)
                                .font(.caption)
                                .foregroundStyle(Color.nbMuted)
                        }
                    }

                    SettingsCard(
                        title: "Diagnostics",
                        footer: "Copies redacted device, transport, and connection metadata (tokens and keys are excluded)."
                    ) {
                        Button {
                            guard !isCopyingDebugInfo else { return }
                            isCopyingDebugInfo = true
                            debugCopyNotice = nil
                            manager.recordRecentOption("Copy Debug Info")
                            Task {
                                let bundle = await manager.buildDebugInfoBundle()
                                manager.copyTextToPasteboard(bundle)
                                isCopyingDebugInfo = false
                                debugCopyNotice = "Diagnostic info copied to clipboard."
                            }
                        } label: {
                            HStack {
                                Label(
                                    isCopyingDebugInfo ? "Collecting Debug Info…" : "Copy Debug Info",
                                    systemImage: "doc.on.doc"
                                )
                                .foregroundStyle(Color.nbInk)
                                .fontWeight(.medium)
                                Spacer()
                                if isCopyingDebugInfo {
                                    ProgressView().controlSize(.small)
                                }
                            }
                        }
                        .disabled(isCopyingDebugInfo)

                        if let notice = debugCopyNotice {
                            Text(notice)
                                .font(.caption)
                                .foregroundStyle(Color.nbGreen)
                        }
                    }
                }
                .padding(14)
            }
            .background(Color.nbIvory)
            .navigationTitle("Settings")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        showingGuideSheet = true
                    } label: {
                        Image(systemName: "questionmark.circle")
                            .foregroundStyle(Color.nbBrown)
                    }
                    .accessibilityLabel("Quick Guide")
                }
            }
            .sheet(isPresented: $showingGuideSheet) {
                GuideSheet()
            }
            .onAppear { manager.refreshPermissionStatuses() }
        }
    }
}
