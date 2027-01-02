import AppKit
import Foundation

struct SavedRoot: Codable, Identifiable, Equatable {
    let id: String
    let name: String
    let path: String
}

struct AppSettings: Codable, Equatable {
    var relayUrl: String = ""
    var publicRelayUrl: String = ""
    var deviceName: String = ""
    var autoMountFinder: Bool = true
    var allowPermanentDelete: Bool = false
    var customRoots: [SavedRoot] = []
    var recentlyUsedOptions: [String] = []

    enum CodingKeys: String, CodingKey {
        case relayUrl = "relay_url"
        case publicRelayUrl = "public_relay_url"
        case deviceName = "device_name"
        case autoMountFinder = "auto_mount_finder"
        case allowPermanentDelete = "allow_permanent_delete"
        case customRoots = "custom_roots"
        case recentlyUsedOptions = "recently_used_options"
    }

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        relayUrl = try c.decodeIfPresent(String.self, forKey: .relayUrl) ?? ""
        publicRelayUrl = try c.decodeIfPresent(String.self, forKey: .publicRelayUrl) ?? ""
        deviceName = try c.decodeIfPresent(String.self, forKey: .deviceName) ?? ""
        autoMountFinder = try c.decodeIfPresent(Bool.self, forKey: .autoMountFinder) ?? true
        allowPermanentDelete = try c.decodeIfPresent(Bool.self, forKey: .allowPermanentDelete) ?? false
        customRoots = try c.decodeIfPresent([SavedRoot].self, forKey: .customRoots) ?? []
        recentlyUsedOptions = try c.decodeIfPresent([String].self, forKey: .recentlyUsedOptions) ?? []
    }
}

struct DeviceAccessPolicy: Equatable {
    var readonly: Bool = true
    var allowedRoots: [String]? = nil   // nil = all roots allowed
    var allowedPaths: [String]? = nil   // nil = no whitelist restriction
    var deniedPaths: [String] = []

    var isUnrestricted: Bool {
        allowedRoots == nil && allowedPaths == nil && deniedPaths.isEmpty
    }

    /// Reads canonical nested `access_policy` (or `default_access_policy`) first,
    /// falling back to top-level compatibility fields only when absent.
    /// Preserves View Only (`readonly: true`) default.
    static func from(dict: [String: Any]?) -> DeviceAccessPolicy {
        guard let d = dict else { return DeviceAccessPolicy() }
        let source: [String: Any]
        if let nested = d["access_policy"] as? [String: Any] {
            source = nested
        } else if let nestedDefault = d["default_access_policy"] as? [String: Any] {
            source = nestedDefault
        } else {
            source = d
        }
        let ro = (source["readonly"] as? Bool) ?? true
        let ar = source["allowed_roots"] as? [String]
        let ap = source["allowed_paths"] as? [String]
        let dp = (source["denied_paths"] as? [String]) ?? []
        return DeviceAccessPolicy(readonly: ro, allowedRoots: ar, allowedPaths: ap, deniedPaths: dp)
    }

    func toPayload() -> [String: Any] {
        [
            "readonly": readonly,
            "allowed_roots": allowedRoots.map { $0 as Any } ?? NSNull(),
            "allowed_paths": allowedPaths.map { $0 as Any } ?? NSNull(),
            "denied_paths": deniedPaths,
        ]
    }

    func toPeerAccessRequestBody(readonlyOverride: Bool? = nil) -> [String: Any] {
        var effective = self
        if let readonlyOverride {
            effective.readonly = readonlyOverride
        }
        let canonical = effective.toPayload()
        var body = canonical
        body["access_policy"] = canonical
        return body
    }

    func toDefaultAccessRequestBody(applyToExisting: Bool) -> [String: Any] {
        let canonical = toPayload()
        var body = canonical
        body["default_access_policy"] = canonical
        body["access_policy"] = canonical
        body["apply_to_existing"] = applyToExisting
        return body
    }

    func isPathDenied(_ vpath: String) -> Bool {
        let norm = vpath.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        if norm.isEmpty { return false }
        return deniedPaths.contains { norm == $0 || norm.hasPrefix($0 + "/") }
    }

    func isPathAllowed(_ vpath: String) -> Bool {
        let norm = vpath.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        if norm.isEmpty { return true }
        if isPathDenied(norm) { return false }
        let rootId = norm.split(separator: "/", maxSplits: 1).first.map(String.init) ?? norm
        if allowedRoots == nil && allowedPaths == nil {
            return true
        }
        if let ar = allowedRoots, ar.contains(rootId) {
            return true
        }
        if let ap = allowedPaths, ap.contains(where: { norm == $0 || norm.hasPrefix($0 + "/") }) {
            return true
        }
        return false
    }

    func hasDeniedDescendant(under vpath: String) -> Bool {
        let prefix = vpath.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/"
        return deniedPaths.contains { $0.hasPrefix(prefix) }
    }

    func hasAllowedDescendant(under vpath: String) -> Bool {
        let prefix = vpath.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/"
        return (allowedPaths ?? []).contains { $0.hasPrefix(prefix) && !isPathDenied($0) }
    }

    func toggle(vpath: String, isRoot: Bool, allRootIds: [String], currentlyAllowed: Bool) -> DeviceAccessPolicy {
        var next = self
        let norm = vpath.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard !norm.isEmpty else { return next }
        let rootId = norm.split(separator: "/", maxSplits: 1).first.map(String.init) ?? norm

        if currentlyAllowed {
            // Block this folder or file
            if isRoot {
                var roots = next.allowedRoots ?? allRootIds
                roots.removeAll { $0 == rootId }
                next.allowedRoots = roots
                next.allowedPaths = next.allowedPaths?.filter { $0 != rootId && !$0.hasPrefix(rootId + "/") }
                next.deniedPaths.removeAll { $0 == rootId || $0.hasPrefix(rootId + "/") }
            } else {
                // Remove from allowedPaths if present, and add to deniedPaths if parent root/path is allowed
                next.allowedPaths = next.allowedPaths?.filter { $0 != norm && !$0.hasPrefix(norm + "/") }
                let parentAllowed = (next.allowedRoots == nil)
                    || (next.allowedRoots?.contains(rootId) == true)
                    || (next.allowedPaths?.contains(where: { norm.hasPrefix($0 + "/") }) == true)
                if parentAllowed {
                    if !next.deniedPaths.contains(norm) {
                        next.deniedPaths.append(norm)
                    }
                    next.deniedPaths.removeAll { $0 != norm && $0.hasPrefix(norm + "/") }
                }
            }
        } else {
            // Allow this folder or file
            if isRoot {
                next.deniedPaths.removeAll { $0 == rootId || $0.hasPrefix(rootId + "/") }
                if var roots = next.allowedRoots {
                    if !roots.contains(rootId) { roots.append(rootId) }
                    let allSet = Set(allRootIds)
                    if allSet.isSubset(of: Set(roots)) && next.deniedPaths.isEmpty {
                        next.allowedRoots = nil
                        next.allowedPaths = nil
                    } else {
                        next.allowedRoots = roots
                    }
                }
            } else {
                next.deniedPaths.removeAll { $0 == norm || $0.hasPrefix(norm + "/") }
                if let roots = next.allowedRoots, !roots.contains(rootId) {
                    var wl = next.allowedPaths ?? []
                    if !wl.contains(norm) { wl.append(norm) }
                    next.allowedPaths = wl
                }
            }
        }

        // Simplify back to unrestricted when all roots allowed and nothing denied
        if let ar = next.allowedRoots, Set(allRootIds).isSubset(of: Set(ar)), next.deniedPaths.isEmpty {
            next.allowedRoots = nil
            next.allowedPaths = nil
        }
        return next
    }

    func summaryText(totalRoots: Int, readonly: Bool = true) -> String {
        var parts: [String] = []
        if readonly { parts.append("View Only") }
        if isUnrestricted {
            if parts.isEmpty { return "All folders" }
        } else if let ar = allowedRoots {
            if ar.isEmpty && (allowedPaths?.isEmpty ?? true) {
                parts.append("No access")
            } else {
                parts.append("\(ar.count)/\(max(totalRoots, ar.count)) folders")
            }
        }
        if !deniedPaths.isEmpty {
            parts.append("\(deniedPaths.count) blocked")
        }
        return parts.isEmpty ? "All folders" : parts.joined(separator: " · ")
    }
}

struct FolderPermissionItem: Identifiable, Equatable {
    let id: String
    let name: String
    let path: String
    var status: String // "granted" | "denied" | "missing" | "unknown"
}

struct BundledHubConfig: Codable {
    var repoDir: String
    var pythonPath: String
    var apkPath: String?
    var isStandalone: Bool = false

    enum CodingKeys: String, CodingKey {
        case repoDir = "repo_dir"
        case pythonPath = "python_path"
        case apkPath = "apk_path"
    }
}

struct ReleaseCandidate {
    let version: String
    let releaseNotesUrl: String?
    let macAssetUrl: String?
    let macAssetSha256: String?
}

struct NetInterfaceInfo: Identifiable, Equatable {
    var id: String { "\(name)-\(ip)" }
    let name: String
    let ip: String
    let kind: String
}

struct MacRootInfo: Identifiable, Equatable {
    let id: String
    let name: String
    let realPath: String
}

struct PeerInfo: Identifiable, Equatable {
    var id: String { peerId }
    let peerId: String
    let name: String
    let platform: String
    let connected: Bool
    let transport: String
    let finderMounted: Bool
    let mountedPath: String?
    let mountError: String?
    let isBrowserBridge: Bool
    let readonly: Bool
    let deviceModel: String?
    let clientType: String?
    let hardwareId: String?
    let lastIp: String?
    let accessPolicy: DeviceAccessPolicy
}

struct PairingInfo: Equatable {
    let macId: String
    let macName: String
    let pin: String
    let pairToken: String
    let lanUrls: [String]
    let relayUrl: String?
    let relayWebUrl: String?
    let qrLanUrl: String?
    let qrRelayUrl: String?
    let qrUrl: String?
}

struct ClipboardHistoryItem: Identifiable, Equatable {
    let id: String
    let kind: String
    let text: String
    let sourceName: String
    let createdAt: TimeInterval
    let imageB64: String?

    var formattedTime: String {
        guard createdAt > 0 else { return "" }
        let dt = Date(timeIntervalSince1970: createdAt)
        let fmt = DateFormatter()
        fmt.timeStyle = .short
        fmt.dateStyle = .none
        return fmt.string(from: dt)
    }
}

struct DiscoveredHubInfo: Identifiable, Equatable {
    var id: String { deviceId.isEmpty ? url : deviceId }
    let deviceId: String
    let deviceName: String
    let url: String
}
