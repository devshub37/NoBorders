import AppKit
import SwiftUI

struct SettingsSheetView: View {
    @ObservedObject var client: NoBordersHubClient
    @ObservedObject var ui: NoBordersUIState

    private var effectiveRecentOptionIds: [String] {
        let fallback = ["auto_mount", "permissions", "default_access", "shared_folders", "relay", "launch_login"]
        var combined = client.settings.recentlyUsedOptions
        for id in fallback where !combined.contains(id) && combined.count < 6 {
            combined.append(id)
        }
        return combined
    }

    private func recentOptionMeta(_ id: String) -> (title: String, icon: String, action: () -> Void)? {
        switch id {
        case "auto_mount":
            return (client.autoMountFinder ? "Auto-Finder: On" : "Auto-Finder: Off", "macwindow.on.rectangle", {
                Task { await client.setAutoMountFinder(!client.autoMountFinder) }
            })
        case "launch_login":
            return (client.launchAtLogin ? "At Login: On" : "At Login: Off", "power", {
                client.setLaunchAtLogin(!client.launchAtLogin)
            })
        case "permissions":
            return ("Grant Folder Access", "lock.shield", {
                Task { await client.requestAllFolderPermissionsUpfront(force: true) }
            })
        case "default_access":
            return ("Default Access ▾", "folder.badge.gearshape", {
                ui.showingDefaultAccessPopover = true
            })
        case "access_control":
            return ("Connected Phones", "iphone.and.arrow.forward", {
                ui.showingSettingsSheet = false
            })
        case "shared_folders":
            return ("Shared Folders", "folder.badge.plus", {
                ui.pendingSettingsFollowUp = .folders
                ui.showingSettingsSheet = false
            })
        case "relay":
            return ("Relay Setup", "network", {
                ui.relayDraft = client.settings.relayUrl
                ui.pendingSettingsFollowUp = .relay
                ui.showingSettingsSheet = false
            })
        case "updates":
            return ("Check Updates", "arrow.down.circle", {
                Task { await client.checkForUpdates(userInitiated: true) }
            })
        case "drives_finder":
            return ("Open Drives", "folder.fill", {
                client.openDrivesFolderInFinder()
            })
        case "permanent_delete":
            return (client.allowPermanentDelete ? "Perm. Delete: On" : "Perm. Delete: Off", "trash.slash", {
                Task { await client.setAllowPermanentDelete(!client.allowPermanentDelete) }
            })
        case "debug_info":
            return ("Copy Debug Info", "doc.on.doc", {
                Task { await client.copyDebugInfo() }
            })
        default:
            return nil
        }
    }

    private var updateSubtitleText: String {
        if let status = client.updateStatusText, !status.isEmpty {
            return status
        }
        if client.updateAvailable, let latest = client.latestVersion {
            return "New release v\(latest) ready to install"
        }
        return client.isStandaloneBundle ? "Standalone Mac app · GitHub releases" : "Checks GitHub releases for updates"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Settings")
                        .font(.system(size: 17, weight: .bold))
                        .foregroundStyle(NBTheme.ink)
                    Text("Recently used options, Mac setup, permissions & default access")
                        .font(.system(size: 11.5))
                        .foregroundStyle(NBTheme.muted)
                }
                Spacer()
                CompactActionButton("Done", variant: .black, compact: true) {
                    ui.showingSettingsSheet = false
                }
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 14)
            .background(NBTheme.white)
            .overlay(Rectangle().frame(height: 1).foregroundStyle(NBTheme.border), alignment: .bottom)

            ScrollView {
                VStack(alignment: .leading, spacing: NBTheme.settingsSectionSpacing) {
                    SettingsCard(padding: 14) {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("Recently Used")
                                .font(.system(size: 13.5, weight: .bold))
                                .foregroundStyle(NBTheme.ink)
                            LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), spacing: 8)], spacing: 8) {
                                ForEach(effectiveRecentOptionIds, id: \.self) { optId in
                                    if let meta = recentOptionMeta(optId) {
                                        Button(action: meta.action) {
                                            HStack(spacing: 6) {
                                                Image(systemName: meta.icon)
                                                    .font(.system(size: 11.5, weight: .semibold))
                                                    .foregroundStyle(NBTheme.brown)
                                                Text(meta.title)
                                                    .font(.system(size: 11.5, weight: .semibold))
                                                    .foregroundStyle(NBTheme.ink)
                                                    .lineLimit(1)
                                                Spacer(minLength: 0)
                                            }
                                            .padding(.horizontal, 10)
                                            .padding(.vertical, 7)
                                            .background(NBTheme.ivory)
                                            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                                            .overlay(
                                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                                    .stroke(NBTheme.border, lineWidth: 1)
                                            )
                                        }
                                        .buttonStyle(.plain)
                                    }
                                }
                            }
                        }
                    }

                    automationCard

                    SettingsCard(padding: 14) {
                        HStack(spacing: 12) {
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 6) {
                                    Text("Default Device Access")
                                        .font(.system(size: 13.5, weight: .bold))
                                        .foregroundStyle(NBTheme.ink)
                                    if client.defaultAccessPolicy.readonly {
                                        ViewOnlyBadge()
                                    }
                                }
                                Text("Applied to newly paired devices · \(client.defaultAccessPolicy.summaryText(totalRoots: client.macRoots.count, readonly: client.defaultAccessPolicy.readonly))")
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(NBTheme.muted)
                            }
                            Spacer()
                            CompactActionButton(variant: .outline, compact: true) {
                                ui.showingDefaultAccessPopover = true
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: "folder.badge.gearshape")
                                    Text("Control Folders & Files")
                                    Image(systemName: "chevron.down")
                                        .font(.system(size: 9, weight: .bold))
                                }
                            }
                            .popover(isPresented: $ui.showingDefaultAccessPopover, arrowEdge: .bottom) {
                                NBAccessControlPopover(
                                    title: "Default Folder & File Access",
                                    client: client,
                                    policy: client.defaultAccessPolicy,
                                    showReadonlyToggle: true,
                                    readonly: client.defaultAccessPolicy.readonly,
                                    showApplyAll: true,
                                    onToggleReadonly: { ro in
                                        var next = client.defaultAccessPolicy
                                        next.readonly = ro
                                        Task { await client.updateDefaultAccessPolicy(next, applyToExisting: false) }
                                    },
                                    onPolicyChange: { updated in
                                        var next = updated
                                        next.readonly = client.defaultAccessPolicy.readonly
                                        Task { await client.updateDefaultAccessPolicy(next, applyToExisting: false) }
                                    },
                                    onApplyAll: { updated in
                                        var next = updated
                                        next.readonly = client.defaultAccessPolicy.readonly
                                        Task { await client.updateDefaultAccessPolicy(next, applyToExisting: true) }
                                    },
                                    onClose: { ui.showingDefaultAccessPopover = false }
                                )
                            }
                        }
                    }

                    SettingsCard(padding: 14) {
                        VStack(alignment: .leading, spacing: 10) {
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("Shareable Folder Permissions")
                                        .font(.system(size: 13.5, weight: .bold))
                                        .foregroundStyle(NBTheme.ink)
                                    Text("Requested upfront so linked phones never trigger surprise prompts")
                                        .font(.system(size: 11.5))
                                        .foregroundStyle(NBTheme.muted)
                                }
                                Spacer()
                                CompactActionButton(client.requestingPermissions ? "Checking…" : "Grant All", variant: .brown, compact: true) {
                                    Task { await client.requestAllFolderPermissionsUpfront(force: true) }
                                }
                                .disabled(client.requestingPermissions)
                            }

                            if !client.folderPermissions.isEmpty {
                                LazyVGrid(columns: [GridItem(.adaptive(minimum: 155), spacing: 6)], spacing: 6) {
                                    ForEach(client.folderPermissions) { item in
                                        HStack(spacing: 6) {
                                            Circle()
                                                .fill(item.status == "granted" ? NBTheme.ok : (item.status == "denied" ? NBTheme.danger : NBTheme.borderStrong))
                                                .frame(width: 7, height: 7)
                                            Text(item.name)
                                                .font(.system(size: 11.5, weight: .medium))
                                                .foregroundStyle(NBTheme.ink)
                                                .lineLimit(1)
                                            Spacer(minLength: 0)
                                            Text(item.status == "granted" ? "OK" : (item.status == "denied" ? "Denied" : (item.status == "missing" ? "N/A" : "…")))
                                                .font(.system(size: 10, weight: .semibold))
                                                .foregroundStyle(item.status == "granted" ? NBTheme.ok : (item.status == "denied" ? NBTheme.danger : NBTheme.muted))
                                        }
                                        .padding(.horizontal, 8)
                                        .padding(.vertical, 5)
                                        .background(NBTheme.ivory)
                                        .clipShape(RoundedRectangle(cornerRadius: 7, style: .continuous))
                                    }
                                }
                            }

                            HStack(spacing: 8) {
                                CompactActionButton("Open Files & Folders Privacy", variant: .outline, compact: true) {
                                    client.openPrivacySettings(fullDisk: false)
                                }
                                CompactActionButton("Open Full Disk Access", variant: .outline, compact: true) {
                                    client.openPrivacySettings(fullDisk: true)
                                }
                            }
                        }
                    }

                    SettingsCard(padding: 14) {
                        HStack(spacing: 8) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Remembered Devices & Diagnostics")
                                    .font(.system(size: 13.5, weight: .bold))
                                    .foregroundStyle(NBTheme.ink)
                                Text("\(client.peers.count) remembered device(s) · duplicates auto-merged by hardware ID & key")
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(NBTheme.muted)
                            }
                            Spacer()
                            CompactActionButton("Clear Offline", variant: .outline, compact: true) {
                                Task { await client.clearOfflinePeers() }
                            }
                            NBPulseConfirmButton(
                                "copy_debug_info",
                                title: "Copy Debug Info",
                                confirmedTitle: "Copied",
                                systemImage: "doc.on.doc",
                                variant: .outline,
                                compact: true,
                                store: ui.confirmStore
                            ) {
                                Task { await client.copyDebugInfo() }
                            }
                            CompactActionButton("View Log", variant: .outline, compact: true) {
                                client.openHubLog()
                            }
                        }
                    }
                }
                .padding(18)
            }
            .background(NBTheme.ivory)
        }
        .frame(width: 610, height: 600)
        .background(NBTheme.ivory)
    }

    private var automationCard: some View {
        SettingsCard(padding: 16) {
            VStack(alignment: .leading, spacing: 12) {
                Text("Mac Setup & Automation")
                    .font(.system(size: 15, weight: .bold))
                    .foregroundStyle(NBTheme.ink)

                Toggle(isOn: Binding(
                    get: { client.autoMountFinder },
                    set: { val in Task { await client.setAutoMountFinder(val) } }
                )) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Open Finder immediately when phone connects")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(NBTheme.ink)
                        Text("Auto-mounts phone files at ~/NoBorders Drives")
                            .font(.system(size: 11.5))
                            .foregroundStyle(NBTheme.muted)
                    }
                }
                .toggleStyle(.switch)
                .tint(NBTheme.brown)

                Divider()

                Toggle(isOn: Binding(
                    get: { client.launchAtLogin },
                    set: { val in client.setLaunchAtLogin(val) }
                )) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Launch NoBorders in Menu Bar at Login")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(NBTheme.ink)
                        Text("Ready in your menu bar whenever your Mac wakes up")
                            .font(.system(size: 11.5))
                            .foregroundStyle(NBTheme.muted)
                    }
                }
                .toggleStyle(.switch)
                .tint(NBTheme.brown)

                Divider()

                Toggle(isOn: Binding(
                    get: { client.allowPermanentDelete },
                    set: { val in Task { await client.setAllowPermanentDelete(val) } }
                )) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Allow Permanent Delete (Skip Trash)")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(NBTheme.ink)
                        Text("When off, all deletions move files to Trash only")
                            .font(.system(size: 11.5))
                            .foregroundStyle(NBTheme.muted)
                    }
                }
                .toggleStyle(.switch)
                .tint(NBTheme.brown)

                Divider()

                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Access Away From Home")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(NBTheme.ink)
                        Text((client.relayUrl ?? "").isEmpty ? "Off (using home Wi-Fi or hotspot)" : (client.relayUrl ?? ""))
                            .font(.system(size: 11.5))
                            .foregroundStyle(NBTheme.muted)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }
                    Spacer()
                    CompactActionButton("Configure…", variant: .outline, compact: true) {
                        ui.relayDraft = client.settings.relayUrl
                        ui.pendingSettingsFollowUp = .relay
                        ui.showingSettingsSheet = false
                    }
                }

                Divider()

                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Shared Mac Folders (\(client.macRoots.count))")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(NBTheme.ink)
                        Text("Accessible from your phone when linked")
                            .font(.system(size: 11.5))
                            .foregroundStyle(NBTheme.muted)
                    }
                    Spacer()
                    CompactActionButton("Manage…", variant: .outline, compact: true) {
                        ui.pendingSettingsFollowUp = .folders
                        ui.showingSettingsSheet = false
                    }
                    CompactActionButton("Add Folder…", variant: .black, compact: true) {
                        client.addSharedFolder()
                    }
                }

                Divider()

                updateRow
            }
        }
    }

    private var updateRow: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text("Installed: v\(client.currentAppVersion)")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(NBTheme.ink)
                        if client.updateAvailable, let latest = client.latestVersion, !client.updateDownloading {
                            let isSkipped = client.skippedUpdateVersion?.caseInsensitiveCompare(latest) == .orderedSame
                            NBBadgePill(
                                isSkipped ? "v\(latest) skipped" : "v\(latest) available",
                                fg: NBTheme.brown,
                                bg: NBTheme.brownSoft
                            )
                        }
                    }
                    Text(updateSubtitleText)
                        .font(.system(size: 11.5))
                        .foregroundStyle(client.updateAvailable && !client.updateDownloading ? NBTheme.brown : NBTheme.muted)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
                Spacer()
                if client.updateDownloading {
                    HStack(spacing: 6) {
                        ProgressView()
                            .controlSize(.small)
                        if client.updateProgress > 0 {
                            Text("\(Int(client.updateProgress * 100))%")
                                .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                                .foregroundStyle(NBTheme.brown)
                        }
                    }
                } else {
                    if client.updateAvailable, let latest = client.latestVersion {
                        if let notesStr = client.latestReleaseNotesUrl,
                           let notesURL = URL(string: notesStr),
                           HubApiClient.isSafeExternalNotesURL(notesURL) {
                            CompactActionButton("Notes", variant: .outline, compact: true) {
                                NSWorkspace.shared.open(notesURL)
                            }
                        }
                        CompactActionButton("Update to v\(latest)", variant: .brown, compact: true) {
                            Task { await client.installAvailableUpdate() }
                        }
                    }
                    CompactActionButton(client.updateChecking ? "Checking…" : "Check Updates", variant: .outline, compact: true) {
                        Task { await client.checkForUpdates(userInitiated: true) }
                    }
                    .disabled(client.updateChecking)
                }
            }

            if client.updateDownloading {
                if client.updateProgress > 0 {
                    ProgressView(value: client.updateProgress)
                        .tint(NBTheme.brown)
                } else {
                    ProgressView()
                        .progressViewStyle(.linear)
                        .tint(NBTheme.brown)
                }
            }
        }
    }
}

struct RelaySettingsSheet: View {
    @ObservedObject var client: NoBordersHubClient
    @ObservedObject var ui: NoBordersUIState

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Cross-Network Relay Server")
                .font(.system(size: 16, weight: .bold))
                .foregroundStyle(NBTheme.ink)
            Text("Enter your deployed NoBorders Relay URL (for example wss://your-relay.fly.dev) to reach your Mac and phone across completely different Wi-Fi or cellular networks.")
                .font(.system(size: 12.5))
                .foregroundStyle(NBTheme.muted)
                .fixedSize(horizontal: false, vertical: true)

            TextField("wss://your-relay.example.com", text: $ui.relayDraft)
                .textFieldStyle(.roundedBorder)

            HStack {
                if !client.settings.relayUrl.isEmpty {
                    CompactActionButton("Clear Relay", variant: .danger, compact: true) {
                        ui.showingRelaySheet = false
                        Task { await client.saveRelay(urlText: "") }
                    }
                }
                Spacer()
                CompactActionButton("Cancel", variant: .outline, compact: true) {
                    ui.showingRelaySheet = false
                }
                CompactActionButton("Save & Connect", variant: .brown, compact: true) {
                    ui.showingRelaySheet = false
                    Task { await client.saveRelay(urlText: ui.relayDraft) }
                }
            }
        }
        .padding(20)
        .frame(width: 440)
        .background(NBTheme.ivory)
    }
}

struct SharedFoldersSheet: View {
    @ObservedObject var client: NoBordersHubClient
    @ObservedObject var ui: NoBordersUIState

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("Shared Mac Folders")
                    .font(.system(size: 16, weight: .bold))
                    .foregroundStyle(NBTheme.ink)
                Spacer()
                CompactActionButton("Add Folder…", variant: .brown, compact: true) {
                    client.addSharedFolder()
                }
            }

            List {
                ForEach(client.macRoots) { root in
                    HStack {
                        Image(systemName: "folder.fill")
                            .foregroundStyle(NBTheme.brown)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(root.name)
                                .font(.system(size: 13, weight: .semibold))
                            Text(root.realPath)
                                .font(.system(size: 11))
                                .foregroundStyle(NBTheme.muted)
                        }
                        Spacer()
                        if root.id.hasPrefix("custom_") {
                            CompactActionButton("Remove", variant: .danger, compact: true) {
                                client.removeCustomRoot(root)
                            }
                        }
                    }
                    .padding(.vertical, 3)
                }
            }
            .frame(height: 240)

            HStack {
                Spacer()
                CompactActionButton("Done", variant: .black, compact: true) {
                    ui.showingFoldersSheet = false
                }
            }
        }
        .padding(20)
        .frame(width: 480)
        .background(NBTheme.ivory)
    }
}
