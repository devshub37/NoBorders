import SwiftUI

/// Expandable root/folder/file tree with Allow/Deny/Partial state and View Only / Full Access toggle.
/// Tokens: 16pt indent per depth, >= 36pt row touch target, state pill + checkbox/chevron.
struct AccessControlTree: View {
    @Binding var policy: IOSAccessPolicy
    let loadChildren: (String) -> [(name: String, path: String, isDir: Bool)]

    @State private var expanded: Set<String> = []
    @State private var childrenByPath: [String: [(name: String, path: String, isDir: Bool)]] = [:]

    private var rootEntries: [(name: String, path: String, isDir: Bool)] {
        loadChildren("")
    }

    private var flatRows: [(item: (name: String, path: String, isDir: Bool), depth: Int, isRoot: Bool)] {
        var rows: [((name: String, path: String, isDir: Bool), Int, Bool)] = []
        func appendKids(_ parent: String, depth: Int) {
            for kid in (childrenByPath[parent] ?? []) {
                rows.append((kid, depth, false))
                if kid.isDir && expanded.contains(kid.path) {
                    appendKids(kid.path, depth: depth + 1)
                }
            }
        }
        for r in rootEntries {
            rows.append((r, 0, true))
            if r.isDir && expanded.contains(r.path) {
                appendKids(r.path, depth: 1)
            }
        }
        return rows
    }

    var body: some View {
        List {
            Section {
                Picker("Permission", selection: $policy.readonly) {
                    Text("View Only").tag(true)
                    Text("Full Access").tag(false)
                }
                .pickerStyle(.segmented)

                HStack(spacing: 10) {
                    CompactActionButton(
                        title: "Allow All",
                        systemImage: "checkmark.circle",
                        variant: .outline,
                        compact: false
                    ) {
                        policy = IOSAccessPolicy(allowedRoots: nil, allowedPaths: nil, deniedPaths: [], readonly: policy.readonly)
                    }

                    CompactActionButton(
                        title: "Block All",
                        systemImage: "xmark.circle",
                        variant: .danger,
                        compact: false
                    ) {
                        policy = IOSAccessPolicy(allowedRoots: [], allowedPaths: [], deniedPaths: [], readonly: policy.readonly)
                    }

                    Spacer()
                    if policy.readonly {
                        ViewOnlyBadge()
                    }
                }
            }

            Section("Folders & Files") {
                let allRootIds = rootEntries.map { $0.path }
                ForEach(Array(flatRows.enumerated()), id: \.offset) { _, row in
                    let allowed = policy.isPathAllowed(row.item.path)
                    let partial = row.item.isDir && allowed && policy.hasDeniedDescendant(under: row.item.path)

                    HStack(spacing: 8) {
                        if row.depth > 0 {
                            Spacer().frame(width: CGFloat(row.depth) * 16)
                        }

                        if row.item.isDir {
                            Button {
                                if expanded.contains(row.item.path) {
                                    expanded.remove(row.item.path)
                                } else {
                                    if childrenByPath[row.item.path] == nil {
                                        childrenByPath[row.item.path] = loadChildren(row.item.path)
                                    }
                                    expanded.insert(row.item.path)
                                }
                            } label: {
                                Image(systemName: expanded.contains(row.item.path) ? "chevron.down" : "chevron.right")
                                    .font(.caption.weight(.bold))
                                    .foregroundStyle(Color.nbMuted)
                                    .frame(width: 24, height: 36)
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        } else {
                            Spacer().frame(width: 24)
                        }

                        Button {
                            policy = policy.toggle(vpath: row.item.path, isRoot: row.isRoot, allRootIds: allRootIds)
                        } label: {
                            HStack(spacing: 8) {
                                Image(systemName: partial ? "minus.square.fill" : (allowed ? "checkmark.square.fill" : "square"))
                                    .foregroundStyle(partial || allowed ? Color.nbBrown : Color.nbMuted)

                                Text(row.item.name)
                                    .font(row.isRoot ? .body.weight(.semibold) : .body)
                                    .foregroundStyle(allowed ? Color.nbInk : Color.nbMuted)
                                    .lineLimit(1)

                                Spacer()

                                StatusBadgePill(
                                    text: partial ? "Partial" : (allowed ? "Allow" : "Deny"),
                                    foreground: partial ? Color.nbBrown : (allowed ? Color.nbGreen : Color.nbDanger),
                                    background: partial ? Color.nbBrownSoft : (allowed ? Color.nbGreen.opacity(0.10) : Color.nbDangerBg),
                                    border: partial ? Color.nbBrown.opacity(0.28) : (allowed ? Color.nbGreen.opacity(0.25) : Color.nbDanger.opacity(0.25))
                                )
                            }
                            .frame(minHeight: 36)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
        }
        .scrollContentBackground(.hidden)
        .background(Color.nbIvory)
    }
}

struct IOSAccessControlSheet: View {
    let title: String
    let initialPolicy: IOSAccessPolicy
    let loadChildren: (String) -> [(name: String, path: String, isDir: Bool)]
    let onSave: (IOSAccessPolicy) -> Void
    let onCancel: () -> Void

    @State private var draft: IOSAccessPolicy

    init(
        title: String,
        initialPolicy: IOSAccessPolicy,
        loadChildren: @escaping (String) -> [(name: String, path: String, isDir: Bool)],
        onSave: @escaping (IOSAccessPolicy) -> Void,
        onCancel: @escaping () -> Void
    ) {
        self.title = title
        self.initialPolicy = initialPolicy
        self.loadChildren = loadChildren
        self.onSave = onSave
        self.onCancel = onCancel
        _draft = State(initialValue: initialPolicy)
    }

    var body: some View {
        NavigationStack {
            AccessControlTree(policy: $draft, loadChildren: loadChildren)
                .navigationTitle(title)
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel") { onCancel() }
                    }
                    ToolbarItem(placement: .confirmationAction) {
                        Button("Save") { onSave(draft) }
                            .fontWeight(.semibold)
                    }
                }
        }
    }
}
