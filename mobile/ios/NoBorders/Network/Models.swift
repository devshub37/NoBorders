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
