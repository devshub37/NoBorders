import SwiftUI

struct AccessNodeEntry: Identifiable {
    var id: String { path }
    let name: String
    let path: String
    let isDir: Bool
    let isRoot: Bool
    let depth: Int
}

@MainActor
final class NBAccessPopoverState: ObservableObject {
    @Published var draft: DeviceAccessPolicy
    @Published var draftReadonly: Bool
    @Published var expandedPaths: Set<String> = []
    @Published var childrenByPath: [String: [AccessNodeEntry]] = [:]
    @Published var loadingPaths: Set<String> = []

    init(policy: DeviceAccessPolicy, readonly: Bool) {
        self.draft = policy
        self.draftReadonly = readonly
    }
}

/// Shared AccessControlTree view (SPEC §3.4): expandable root/folder/file tree with Allow/Deny/Partial state.
struct AccessControlTree: View {
    @ObservedObject var client: NoBordersHubClient
    @ObservedObject var vm: NBAccessPopoverState
    let onPolicyChange: (DeviceAccessPolicy) -> Void

    private var allRootIds: [String] {
        client.macRoots.map { $0.id }
    }

    private var visibleRows: [AccessNodeEntry] {
        var rows: [AccessNodeEntry] = []
        func appendChildren(of path: String, depth: Int) {
            guard let kids = vm.childrenByPath[path] else { return }
            for kid in kids {
                rows.append(AccessNodeEntry(name: kid.name, path: kid.path, isDir: kid.isDir, isRoot: false, depth: depth))
                if kid.isDir && vm.expandedPaths.contains(kid.path) {
                    appendChildren(of: kid.path, depth: depth + 1)
                }
            }
        }
        for root in client.macRoots {
            rows.append(AccessNodeEntry(name: root.name, path: root.id, isDir: true, isRoot: true, depth: 0))
            if vm.expandedPaths.contains(root.id) {
                appendChildren(of: root.id, depth: 1)
            }
        }
        return rows
    }

    private func isChecked(_ node: AccessNodeEntry) -> Bool {
        vm.draft.isPathAllowed(node.path)
    }

    private func isPartial(_ node: AccessNodeEntry) -> Bool {
        guard node.isDir else { return false }
        let allowed = vm.draft.isPathAllowed(node.path)
        return (allowed && vm.draft.hasDeniedDescendant(under: node.path))
            || (!allowed && vm.draft.hasAllowedDescendant(under: node.path))
    }

    private func toggleExpand(_ node: AccessNodeEntry) {
        if vm.expandedPaths.contains(node.path) {
            vm.expandedPaths.remove(node.path)
            return
        }
        vm.expandedPaths.insert(node.path)
        if vm.childrenByPath[node.path] == nil {
            vm.loadingPaths.insert(node.path)
            Task { @MainActor in
                let raw = await client.listRemoteEntries(side: "mac", peerId: nil, path: node.path)
                let parsed = raw.compactMap { e -> AccessNodeEntry? in
                    guard let name = e["name"] as? String,
                          let p = e["path"] as? String else { return nil }
                    let isDir = (e["is_dir"] as? Bool) ?? false
                    return AccessNodeEntry(name: name, path: p, isDir: isDir, isRoot: false, depth: node.depth + 1)
                }
                vm.childrenByPath[node.path] = parsed
                vm.loadingPaths.remove(node.path)
            }
        }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(visibleRows) { node in
                    let checked = isChecked(node)
                    let partial = isPartial(node)
                    HStack(spacing: 6) {
                        Spacer().frame(width: CGFloat(node.depth) * NBTheme.accessTreeIndent)

                        if node.isDir {
                            Button {
                                toggleExpand(node)
                            } label: {
                                if vm.loadingPaths.contains(node.path) {
                                    ProgressView().controlSize(.mini).frame(width: 18, height: 24)
                                } else {
                                    Image(systemName: vm.expandedPaths.contains(node.path) ? "chevron.down" : "chevron.right")
                                        .font(.system(size: 9.5, weight: .bold))
                                        .foregroundStyle(NBTheme.muted)
                                        .frame(width: 18, height: 24)
                                        .contentShape(Rectangle())
                                }
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel(vm.expandedPaths.contains(node.path) ? "Collapse \(node.name)" : "Expand \(node.name)")
                        } else {
                            Spacer().frame(width: 18)
                        }

                        Button {
                            let next = vm.draft.toggle(
                                vpath: node.path,
                                isRoot: node.isRoot,
                                allRootIds: allRootIds,
                                currentlyAllowed: checked
                            )
                            vm.draft = next
                            onPolicyChange(next)
                        } label: {
                            Image(systemName: partial ? "minus.square.fill" : (checked ? "checkmark.square.fill" : "square"))
                                .font(.system(size: 14))
                                .foregroundStyle(partial || checked ? NBTheme.brown : NBTheme.borderStrong)
                                .frame(width: 22, height: 24)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("\(node.name) access: \(partial ? "Partial" : (checked ? "Allowed" : "Denied"))")

                        Image(systemName: node.isRoot ? "externaldrive.fill" : (node.isDir ? "folder.fill" : "doc"))
                            .font(.system(size: 11.5))
                            .foregroundStyle(checked ? (node.isDir ? NBTheme.brown : NBTheme.ink) : NBTheme.muted.opacity(0.6))

                        Text(node.name)
                            .font(.system(size: 12, weight: node.isRoot ? .semibold : .regular))
                            .foregroundStyle(checked ? NBTheme.ink : NBTheme.muted)
                            .lineLimit(1)
                            .truncationMode(.middle)

                        Spacer(minLength: 4)

                        NBBadgePill(
                            partial ? "Partial" : (checked ? "Allow" : "Deny"),
                            fg: partial ? NBTheme.brown : (checked ? NBTheme.ok : NBTheme.danger),
                            bg: partial ? NBTheme.brownSoft : (checked ? NBTheme.ok.opacity(0.1) : NBTheme.dangerBg),
                            horizontalPadding: 7,
                            verticalPadding: 2
                        )
                    }
                    .frame(minHeight: NBTheme.accessTreeRowMinHeight)
                    .padding(.horizontal, 6)
                    .background(checked ? Color.clear : NBTheme.dangerBg.opacity(0.45))
                    .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                }
            }
        }
        .frame(maxHeight: 280)
        .padding(6)
        .background(NBTheme.white)
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .stroke(NBTheme.border, lineWidth: 1)
        )
    }
}

struct NBAccessControlPopover: View {
    let title: String
    @ObservedObject var client: NoBordersHubClient
    let policy: DeviceAccessPolicy
    let showReadonlyToggle: Bool
    let readonly: Bool
    let showApplyAll: Bool
    let onToggleReadonly: ((Bool) -> Void)?
    let onPolicyChange: (DeviceAccessPolicy) -> Void
    let onApplyAll: ((DeviceAccessPolicy) -> Void)?
    let onClose: () -> Void

    @StateObject private var vm: NBAccessPopoverState

    init(
        title: String,
        client: NoBordersHubClient,
        policy: DeviceAccessPolicy,
        showReadonlyToggle: Bool,
        readonly: Bool,
        showApplyAll: Bool,
        onToggleReadonly: ((Bool) -> Void)?,
        onPolicyChange: @escaping (DeviceAccessPolicy) -> Void,
        onApplyAll: ((DeviceAccessPolicy) -> Void)?,
        onClose: @escaping () -> Void
    ) {
        self.title = title
        self.client = client
        self.policy = policy
        self.showReadonlyToggle = showReadonlyToggle
        self.readonly = readonly
        self.showApplyAll = showApplyAll
        self.onToggleReadonly = onToggleReadonly
        self.onPolicyChange = onPolicyChange
        self.onApplyAll = onApplyAll
        self.onClose = onClose
        _vm = StateObject(wrappedValue: NBAccessPopoverState(policy: policy, readonly: readonly))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(title)
                    .font(.system(size: 13.5, weight: .bold))
                    .foregroundStyle(NBTheme.ink)
                    .lineLimit(1)
                Spacer()
                CompactActionButton("Done", variant: .black, compact: true) {
                    onClose()
                }
            }

            if showReadonlyToggle {
                HStack(spacing: 6) {
                    Button {
                        vm.draftReadonly = false
                        vm.draft.readonly = false
                        onToggleReadonly?(false)
                    } label: {
                        Text("Full Access (Edit)")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NBActionButtonStyle(variant: !vm.draftReadonly ? .brown : .outline, compact: true))

                    Button {
                        vm.draftReadonly = true
                        vm.draft.readonly = true
                        onToggleReadonly?(true)
                    } label: {
                        Text("View Only")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NBActionButtonStyle(variant: vm.draftReadonly ? .brown : .outline, compact: true))
                }
            }

            HStack(spacing: 6) {
                CompactActionButton("Allow All", variant: .outline, compact: true) {
                    let next = DeviceAccessPolicy(readonly: vm.draftReadonly, allowedRoots: nil, allowedPaths: nil, deniedPaths: [])
                    vm.draft = next
                    onPolicyChange(next)
                }

                CompactActionButton("Block All", variant: .outline, compact: true) {
                    let next = DeviceAccessPolicy(readonly: vm.draftReadonly, allowedRoots: [], allowedPaths: nil, deniedPaths: [])
                    vm.draft = next
                    onPolicyChange(next)
                }

                Spacer()
                Text(vm.draft.summaryText(totalRoots: client.macRoots.count, readonly: vm.draftReadonly))
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(NBTheme.muted)
            }

            AccessControlTree(client: client, vm: vm, onPolicyChange: onPolicyChange)

            if showApplyAll, let onApplyAll {
                HStack {
                    Text("Tip: expand folders to allow or block individual files.")
                        .font(.system(size: 10.5))
                        .foregroundStyle(NBTheme.muted)
                    Spacer()
                    CompactActionButton("Apply to Existing Devices", variant: .brown, compact: true) {
                        onApplyAll(vm.draft)
                    }
                }
            } else {
                Text("Expand any folder with ▸ to control individual subfolders and files.")
                    .font(.system(size: 10.5))
                    .foregroundStyle(NBTheme.muted)
            }
        }
        .padding(14)
        .frame(width: 410)
        .background(NBTheme.ivory)
    }
}
