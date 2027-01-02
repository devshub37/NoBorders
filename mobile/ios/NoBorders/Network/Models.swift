import Foundation

struct SavedHost: Codable, Identifiable, Equatable {
    var id: String { macId }
    let macId: String
    var macName: String
    var authToken: String
    var sharedKeyData: Data?
    var tlsCertSha256: String?
    var lanUrls: [String]
    var relayUrl: String
    var readonly: Bool
}

struct ClipboardEntryItem: Identifiable, Equatable {
    let id: String
    let text: String
    let kind: String
    let imageB64: String?

    var imageData: Data? {
        guard let b64 = imageB64, !b64.isEmpty else { return nil }
        return Data(base64Encoded: b64)
    }

    var isImage: Bool {
        kind == "image" || (imageB64?.isEmpty == false)
    }
}

struct AppUpdateInfo: Equatable {
    let latestVersion: String
    let releaseNotesUrl: String
    let ipaUrl: String?
    let tag: String
}

/// Canonical `access_policy` representation aligned with `docs/PROTOCOL.md`.
/// Reads nested `access_policy` (or `default_access_policy`) first and falls back
/// to top-level keys only when the nested object is absent. Defaults `readonly` to `true`.
struct CanonicalAccessPolicy: Codable, Equatable {
    var readonly: Bool = true
    var allowedRoots: [String]? = nil
    var allowedPaths: [String]? = nil
    var deniedPaths: [String] = []

    enum CodingKeys: String, CodingKey {
        case readonly = "readonly"
        case allowedRoots = "allowed_roots"
        case allowedPaths = "allowed_paths"
        case deniedPaths = "denied_paths"
    }

    static func parse(from dict: [String: Any]?) -> CanonicalAccessPolicy {
        guard let dict else { return CanonicalAccessPolicy() }
        let source: [String: Any]
        if let nested = dict["access_policy"] as? [String: Any] {
            source = nested
        } else if let nestedDefault = dict["default_access_policy"] as? [String: Any] {
            source = nestedDefault
        } else {
            source = dict
        }

        let readonly = (source["readonly"] as? Bool) ?? (dict["readonly"] as? Bool) ?? true
        let allowedRoots: [String]? = (source["allowed_roots"] is NSNull)
            ? nil
            : (source["allowed_roots"] as? [String])
        let allowedPaths: [String]? = (source["allowed_paths"] is NSNull)
            ? nil
            : (source["allowed_paths"] as? [String])
        let deniedPaths = (source["denied_paths"] as? [String]) ?? []

        return CanonicalAccessPolicy(
            readonly: readonly,
            allowedRoots: allowedRoots,
            allowedPaths: allowedPaths,
            deniedPaths: deniedPaths
        )
    }

    func toDictionary() -> [String: Any] {
        [
            "readonly": readonly,
            "allowed_roots": allowedRoots as Any? ?? NSNull(),
            "allowed_paths": allowedPaths as Any? ?? NSNull(),
            "denied_paths": deniedPaths
        ]
    }

    func toCanonicalRequestPayload() -> [String: Any] {
        [
            "access_policy": toDictionary(),
            "readonly": readonly,
            "allowed_roots": allowedRoots as Any? ?? NSNull(),
            "allowed_paths": allowedPaths as Any? ?? NSNull(),
            "denied_paths": deniedPaths
        ]
    }
}

enum HubDiagnosticsRedactor {
    private static func isSensitiveKey(_ key: String) -> Bool {
        let lower = key.lowercased()
        return lower.contains("token")
            || lower.contains("shared_key")
            || lower.contains("secret")
            || lower.contains("priv")
            || lower == "pin"
    }

    static func redact(_ value: Any) -> Any {
        if let dict = value as? [String: Any] {
            var out: [String: Any] = [:]
            for (k, v) in dict {
                if isSensitiveKey(k) {
                    out[k] = "<redacted>"
                } else {
                    out[k] = redact(v)
                }
            }
            return out
        }
        if let arr = value as? [Any] {
            return arr.map { redact($0) }
        }
        return value
    }
}

enum NoBordersLimits {
    static let maxClipboardTextChars = 2_000_000
    static let maxClipboardImageBytes = 1_500_000
    static let maxReadTextBytes = 5 * 1024 * 1024
    static let minThumbnailMaxSize = 32
    static let maxThumbnailMaxSize = 1024
}

enum ExternalURLValidator {
    static func safeHttpsURL(from raw: String?) -> URL? {
        guard let trimmed = raw?.trimmingCharacters(in: .whitespacesAndNewlines),
              !trimmed.isEmpty,
              let url = URL(string: trimmed),
              url.scheme?.lowercased() == "https",
              let host = url.host,
              !host.isEmpty else {
            return nil
        }
        return url
    }
}

struct RemoteFileEntry: Identifiable, Equatable {
    let id: String
    let name: String
    let path: String
    let isDir: Bool
    let size: Int64
    let mime: String
    let hasThumb: Bool
    let editable: Bool
    let readonly: Bool
    let isRoot: Bool

    init(
        name: String,
        path: String,
        isDir: Bool,
        size: Int64,
        mime: String,
        hasThumb: Bool,
        editable: Bool,
        readonly: Bool,
        isRoot: Bool
    ) {
        self.id = path.isEmpty ? name : path
        self.name = name
        self.path = path
        self.isDir = isDir
        self.size = size
        self.mime = mime
        self.hasThumb = hasThumb
        self.editable = editable
        self.readonly = readonly
        self.isRoot = isRoot
    }

    init?(dict: [String: Any]) {
        let path = (dict["path"] as? String) ?? ""
        let name = (dict["name"] as? String) ?? ""
        guard !path.isEmpty || !name.isEmpty else { return nil }
        self.init(
            name: name,
            path: path,
            isDir: (dict["is_dir"] as? Bool) ?? false,
            size: (dict["size"] as? NSNumber)?.int64Value ?? 0,
            mime: (dict["mime"] as? String) ?? "",
            hasThumb: (dict["has_thumb"] as? Bool) ?? false,
            editable: (dict["editable"] as? Bool) ?? false,
            readonly: (dict["readonly"] as? Bool) ?? false,
            isRoot: (dict["is_root"] as? Bool) ?? false
        )
    }
}
