import Foundation
import UserNotifications

enum AppUpdater {
    static let releaseManifestUrl = "https://github.com/devshub37/NoBorders/releases/latest/download/noborders-release.json"
    static let releasesApiUrl = "https://api.github.com/repos/devshub37/NoBorders/releases/latest"
    static let altStoreSourceUrl = "https://github.com/devshub37/NoBorders/releases/latest/download/noborders-altstore.json"
    static let releasesPageUrl = "https://github.com/devshub37/NoBorders/releases/latest"

    static var currentAppVersion: String {
        let raw = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0.5.2")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return raw.isEmpty ? "0.5.2" : raw
    }

    static func stripLeadingV(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        while s.first == "v" || s.first == "V" {
            s.removeFirst()
        }
        return s
    }

    static func parseVersionTuple(_ raw: String) -> (nums: [Int], pre: String) {
        let cleaned = stripLeadingV(raw)
        if cleaned.isEmpty {
            return ([0, 0, 0], "")
        }
        let parts = cleaned.split(separator: "-", maxSplits: 1, omittingEmptySubsequences: false)
        let core = String(parts[0])
        let pre = parts.count > 1
            ? String(parts[1]).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            : ""
        var nums: [Int] = core.split(separator: ".", omittingEmptySubsequences: false).map { seg in
            let trimmed = seg.trimmingCharacters(in: .whitespacesAndNewlines)
            let digits = trimmed.prefix(while: { $0.isNumber })
            return Int(digits) ?? 0
        }
        while nums.count < 3 {
            nums.append(0)
        }
        return (nums, pre)
    }

    static func isNewerVersion(current: String, candidate: String) -> Bool {
        let cur = parseVersionTuple(current)
        let cand = parseVersionTuple(candidate)
        let count = max(cur.nums.count, cand.nums.count)
        for idx in 0..<count {
            let cVal = idx < cur.nums.count ? cur.nums[idx] : 0
            let nVal = idx < cand.nums.count ? cand.nums[idx] : 0
            if nVal != cVal {
                return nVal > cVal
            }
        }
        if !cur.pre.isEmpty && cand.pre.isEmpty {
            return true
        }
        if cur.pre.isEmpty && !cand.pre.isEmpty {
            return false
        }
        return cand.pre > cur.pre
    }

    static func postUpdateAvailableNotification(latestVersion: String, currentVersion: String) {
        let center = UNUserNotificationCenter.current()
        let content = UNMutableNotificationContent()
        content.title = "NoBorders v\(latestVersion) Available"
        content.body = "Installed: v\(currentVersion). Tap to choose whether to update."
        content.sound = .default
        content.userInfo = ["noborders_open_update_prompt": true]

        let req = UNNotificationRequest(
            identifier: "noborders.update.\(latestVersion)",
            content: content,
            trigger: nil
        )
        center.getNotificationSettings { settings in
            switch settings.authorizationStatus {
            case .authorized, .provisional, .ephemeral:
                center.add(req, withCompletionHandler: nil)
            case .notDetermined:
                center.requestAuthorization(options: [.alert, .sound]) { granted, _ in
                    if granted {
                        center.add(req, withCompletionHandler: nil)
                    }
                }
            default:
                break
            }
        }
    }

    static func fetchLatestAppUpdateInfo(userAgent: String) async throws -> AppUpdateInfo {
        if let manifestUrl = URL(string: releaseManifestUrl) {
            var req = URLRequest(url: manifestUrl)
            req.timeoutInterval = 10
            req.cachePolicy = .reloadIgnoringLocalCacheData
            req.setValue(userAgent, forHTTPHeaderField: "User-Agent")
            req.setValue("application/json", forHTTPHeaderField: "Accept")
            if let (data, resp) = try? await URLSession.shared.data(for: req),
               let http = resp as? HTTPURLResponse,
               http.statusCode == 200,
               let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                let rawVer = (obj["version"] as? String) ?? (obj["tag"] as? String) ?? ""
                let ver = stripLeadingV(rawVer)
                if !ver.isEmpty {
                    let rawTag = (obj["tag"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
                    let tag = (rawTag?.isEmpty == false ? rawTag! : "v\(ver)")
                    let rawNotes = (obj["release_notes_url"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
                    let notesUrl = (rawNotes?.isEmpty == false ? rawNotes! : releasesPageUrl)
                    let iosAsset = (obj["assets"] as? [String: Any])?["ios"] as? [String: Any]
                    let rawIpa = (iosAsset?["url"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
                    let ipaUrl = (rawIpa?.isEmpty == false ? rawIpa : nil)
                    return AppUpdateInfo(
                        latestVersion: ver,
                        releaseNotesUrl: notesUrl,
                        ipaUrl: ipaUrl,
                        tag: tag
                    )
                }
            }
        }

        guard let apiUrl = URL(string: releasesApiUrl) else {
            throw URLError(.badURL)
        }
        var apiReq = URLRequest(url: apiUrl)
        apiReq.timeoutInterval = 12
        apiReq.cachePolicy = .reloadIgnoringLocalCacheData
        apiReq.setValue(userAgent, forHTTPHeaderField: "User-Agent")
        apiReq.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")

        let (data, resp) = try await URLSession.shared.data(for: apiReq)
        guard let http = resp as? HTTPURLResponse else {
            throw URLError(.badServerResponse)
        }
        guard http.statusCode == 200 else {
            throw NSError(
                domain: "NoBorders",
                code: http.statusCode,
                userInfo: [NSLocalizedDescriptionKey: "HTTP \(http.statusCode)"]
            )
        }
        guard let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw URLError(.cannotParseResponse)
        }
        let rawTag = (obj["tag_name"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let ver = stripLeadingV(rawTag)
        guard !ver.isEmpty else {
            throw URLError(.cannotParseResponse)
        }
        let tag = rawTag.isEmpty ? "v\(ver)" : rawTag
        let rawNotes = (obj["html_url"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
        let notesUrl = (rawNotes?.isEmpty == false ? rawNotes! : releasesPageUrl)
        let assets = obj["assets"] as? [[String: Any]] ?? []
        let ipaAsset = assets.first { ($0["name"] as? String) == "NoBorders-iOS-Unsigned.ipa" }
        let rawIpa = (ipaAsset?["browser_download_url"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
        let ipaUrl = (rawIpa?.isEmpty == false ? rawIpa : nil)

        return AppUpdateInfo(
            latestVersion: ver,
            releaseNotesUrl: notesUrl,
            ipaUrl: ipaUrl,
            tag: tag
        )
    }
}

final class UpdateNotificationDelegate: NSObject, UNUserNotificationCenterDelegate {
    private let onOpenUpdatePrompt: @Sendable () -> Void

    init(onOpenUpdatePrompt: @escaping @Sendable () -> Void) {
        self.onOpenUpdatePrompt = onOpenUpdatePrompt
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification
    ) async -> UNNotificationPresentationOptions {
        [.banner, .sound]
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse
    ) async {
        let userInfo = response.notification.request.content.userInfo
        if (userInfo["noborders_open_update_prompt"] as? Bool) == true {
            onOpenUpdatePrompt()
        }
    }
}
