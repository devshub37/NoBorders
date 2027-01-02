import AVFoundation
import CryptoKit
import Foundation

// MARK: - Shared Pure Player Logic (aligned with Android VlcPlayerCore.kt)

enum NBiOSMediaCore {
    static let minSpeed: Float = 0.25
    static let maxSpeed: Float = 8.0
    static let delayStepUs: Int64 = 50_000
    static let resumeMinMs: Int64 = 5_000
    static let resumeEndMarginMs: Int64 = 5_000

    static let videoExtensions: Set<String> = [
        "mp4", "mov", "m4v", "webm", "mkv", "avi", "3gp", "wmv", "flv", "ts", "mts", "m2ts", "ogv"
    ]
    static let audioExtensions: Set<String> = [
        "mp3", "m4a", "aac", "wav", "flac", "ogg", "opus", "amr", "3ga", "wma", "aiff", "caf", "alac"
    ]

    static func fileExtension(of name: String) -> String {
        (name as NSString).pathExtension.lowercased()
    }

    static func isAudioFile(_ name: String, mime: String = "") -> Bool {
        mime.lowercased().hasPrefix("audio/") || audioExtensions.contains(fileExtension(of: name))
    }

    static func isVideoFile(_ name: String, mime: String = "") -> Bool {
        mime.lowercased().hasPrefix("video/") || videoExtensions.contains(fileExtension(of: name))
    }

    static func isMediaFile(_ name: String, mime: String = "") -> Bool {
        isVideoFile(name, mime: mime) || isAudioFile(name, mime: mime)
    }

    static func millisToString(_ millis: Int64, text: Bool = false) -> String {
        let negative = millis < 0
        var value = abs(millis) / 1000
        let sec = Int(value % 60)
        value /= 60
        let min = Int(value % 60)
        value /= 60
        let hours = Int(value)
        let prefix = negative ? "-" : ""
        if text {
            if hours > 0 { return "\(prefix)\(hours)h\(min)min" }
            if min > 0 { return "\(prefix)\(min)min" }
            return "\(prefix)\(sec)s"
        }
        if hours > 0 {
            return String(format: "%@%d:%02d:%02d", prefix, hours, min, sec)
        }
        return String(format: "%@%02d:%02d", prefix, min, sec)
    }

    static func formatLengthDisplay(timeMs: Int64, lengthMs: Int64, showRemaining: Bool) -> String {
        guard lengthMs > 0 else { return "--:--" }
        if showRemaining {
            return "-\(millisToString(max(0, lengthMs - timeMs)))"
        }
        return millisToString(lengthMs)
    }

    /// Exact VLC bi-cubic swipe seek formula (VideoTouchDelegate.doSeekTouch).
    static func computeSwipeSeekJumpMs(
        gestureSizeCm: Float,
        currentTimeMs: Int64,
        lengthMs: Int64
    ) -> Int64 {
        guard lengthMs > 0, abs(gestureSizeCm) >= 0.4 else { return 0 }
        let signVal: Double = gestureSizeCm >= 0 ? 1.0 : -1.0
        let raw = Int64(signVal * (600_000.0 * pow(Double(gestureSizeCm) / 8.0, 4.0) + 3_000.0))
        if raw > 0 && currentTimeMs + raw > lengthMs {
            return max(0, lengthMs - currentTimeMs)
        }
        if raw < 0 && currentTimeMs + raw < 0 {
            return -currentTimeMs
        }
        return raw
    }

    static func speedProgressToRate(_ progress: Int) -> Float {
        let p = max(0, min(200, progress))
        let coef = p < 100 ? 4.0 : 8.0
        let raw = Float(pow(coef, Double(p) / 100.0 - 1.0))
        return max(minSpeed, min(maxSpeed, raw))
    }

    static func rateToSpeedProgress(_ rate: Float) -> Int {
        let clamped = Double(max(minSpeed, min(maxSpeed, rate)))
        let coef = clamped < 1.0 ? 4.0 : 8.0
        let progress = 100.0 * (1.0 + log(clamped) / log(coef))
        return max(0, min(200, Int(progress.rounded())))
    }

    static func formatRateString(_ rate: Float) -> String {
        var formatted = String(format: "%.2f", rate)
        while formatted.contains(".") && (formatted.hasSuffix("0") || formatted.hasSuffix(".")) {
            formatted.removeLast()
        }
        return "\(formatted)x"
    }

    static func shouldResume(savedMs: Int64, durationMs: Int64) -> Bool {
        if savedMs < resumeMinMs { return false }
        if durationMs > 0 && savedMs >= durationMs - resumeEndMarginMs { return false }
        return true
    }

    static func resumeKey(for entry: NBiOSMediaEntry) -> String {
        let keySource: String
        if let vp = entry.vpath, !vp.isEmpty {
            keySource = vp
        } else if !entry.title.isEmpty {
            keySource = entry.title
        } else {
            keySource = entry.url.absoluteString
        }
        let digest = SHA256.hash(data: Data(keySource.utf8))
        let hex = digest.map { String(format: "%02x", $0) }.joined()
        return "nb.ios.resume.\(hex)"
    }

    static func parseJumpToTimeMs(hours: String, minutes: String, seconds: String) -> Int64? {
        let hStr = hours.trimmingCharacters(in: .whitespacesAndNewlines)
        let mStr = minutes.trimmingCharacters(in: .whitespacesAndNewlines)
        let sStr = seconds.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let h = Int64(hStr.isEmpty ? "0" : hStr),
              let m = Int64(mStr.isEmpty ? "0" : mStr),
              let s = Int64(sStr.isEmpty ? "0" : sStr),
              h >= 0, m >= 0, s >= 0 else {
            return nil
        }
        return (h * 3600 + m * 60 + s) * 1000
    }

    static func formatBitrate(bps: Double) -> String {
        let safe = max(0, bps)
        if safe >= 1_000_000 { return String(format: "%.2f Mbps", safe / 1_000_000) }
        if safe >= 1_000 { return String(format: "%.0f kbps", safe / 1_000) }
        return String(format: "%.0f bps", safe)
    }

    static func parseSubtitles(_ raw: String) -> [NBiOSSubtitleCue] {
        let normalized = raw
            .replacingOccurrences(of: "\u{FEFF}", with: "")
            .replacingOccurrences(of: "\r\n", with: "\n")
            .replacingOccurrences(of: "\r", with: "\n")
        var cues: [NBiOSSubtitleCue] = []
        for block in normalized.components(separatedBy: "\n\n") {
            let lines = block
                .split(separator: "\n", omittingEmptySubsequences: false)
                .map { String($0).trimmingCharacters(in: .whitespaces) }
            guard let tIdx = lines.firstIndex(where: { $0.contains("-->") }) else { continue }
            let parts = lines[tIdx].components(separatedBy: "-->")
            guard parts.count >= 2,
                  let startMs = parseTimestampMs(parts[0]),
                  let endMs = parseTimestampMs(parts[1].trimmingCharacters(in: .whitespaces).components(separatedBy: " ").first ?? parts[1]),
                  endMs > startMs else { continue }
            let txt = lines[(tIdx + 1)...]
                .filter { !$0.isEmpty }
                .joined(separator: "\n")
                .replacingOccurrences(of: "<[^>]+>", with: "", options: .regularExpression)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if !txt.isEmpty {
                cues.append(NBiOSSubtitleCue(startMs: startMs, endMs: endMs, text: txt))
            }
        }
        return cues.sorted { $0.startMs < $1.startMs }
    }

    private static func parseTimestampMs(_ raw: String) -> Int64? {
        let clean = raw.trimmingCharacters(in: .whitespacesAndNewlines).replacingOccurrences(of: ",", with: ".")
        let pieces = clean.components(separatedBy: ":")
        guard pieces.count == 2 || pieces.count == 3 else { return nil }
        let secSplit = pieces.last!.components(separatedBy: ".")
        guard let sec = Int64(secSplit[0]) else { return nil }
        let msRaw = secSplit.count > 1 ? secSplit[1].padding(toLength: 3, withPad: "0", startingAt: 0) : "0"
        let ms = Int64(msRaw.prefix(3)) ?? 0
        if pieces.count == 3 {
            guard let hr = Int64(pieces[0]), let min = Int64(pieces[1]) else { return nil }
            return (hr * 3600 + min * 60 + sec) * 1000 + ms
        }
        guard let min = Int64(pieces[0]) else { return nil }
        return (min * 60 + sec) * 1000 + ms
    }

    static func activeCue(in cues: [NBiOSSubtitleCue], atMs positionMs: Int64, delayUs: Int64) -> NBiOSSubtitleCue? {
        let shifted = positionMs - (delayUs / 1000)
        for cue in cues {
            if shifted >= cue.startMs && shifted <= cue.endMs { return cue }
            if cue.startMs > shifted { break }
        }
        return nil
    }
}

struct NBiOSSubtitleCue: Equatable {
    let startMs: Int64
    let endMs: Int64
    let text: String
}

struct NBiOSMediaEntry: Identifiable, Equatable {
    let id: String
    let url: URL
    let title: String
    let fileExtension: String
    let isAudio: Bool
    let tlsCertSha256: String
    let vpath: String?

    init(
        url: URL,
        title: String,
        fileExtension: String,
        isAudio: Bool,
        tlsCertSha256: String,
        vpath: String? = nil
    ) {
        self.id = (vpath ?? url.absoluteString) + "::" + title
        self.url = url
        self.title = title
        self.fileExtension = fileExtension
        self.isAudio = isAudio
        self.tlsCertSha256 = tlsCertSha256
        self.vpath = vpath
    }
}

struct NBiOSAbRepeat: Equatable {
    var active = false
    var startMs: Int64 = -1
    var stopMs: Int64 = -1

    mutating func step(currentMs: Int64) {
        let t = max(0, currentMs)
        if !active {
            active = true; startMs = t; stopMs = -1
        } else if stopMs < 0 {
            if t > startMs { stopMs = t } else { stopMs = startMs; startMs = t }
        } else {
            active = false; startMs = -1; stopMs = -1
        }
    }

    func shouldLoop(at posMs: Int64) -> Bool {
        active && startMs >= 0 && stopMs > startMs && posMs >= stopMs
    }
}

enum NBiOSAspectMode: String, CaseIterable, Identifiable {
    case fit = "Fit"
    case fill = "Fill"
    case stretch = "Stretch"
    case ratio16x9 = "16:9"
    case ratio4x3 = "4:3"
    case ratio239x1 = "2.39:1"

    var id: String { rawValue }

    var gravity: AVLayerVideoGravity {
        switch self {
        case .fit, .ratio16x9, .ratio4x3, .ratio239x1: return .resizeAspect
        case .fill: return .resizeAspectFill
        case .stretch: return .resize
        }
    }

    var fixedRatio: CGFloat? {
        switch self {
        case .ratio16x9: return 16.0 / 9.0
        case .ratio4x3: return 4.0 / 3.0
        case .ratio239x1: return 2.39
        default: return nil
        }
    }

    func next() -> NBiOSAspectMode {
        let all = Self.allCases
        guard let idx = all.firstIndex(of: self) else { return .fit }
        return all[(idx + 1) % all.count]
    }
}

enum NBiOSOverlaySheet: Equatable {
    case none, options, speed, resize, tracks, jump, sleep, chapters, stats, queue
}

struct NBiOSTrackItem: Identifiable, Equatable {
    let id: String
    let title: String
    let option: AVMediaSelectionOption?
}

struct NBiOSChapterItem: Identifiable, Equatable {
    let id: Int
    let title: String
    let startMs: Int64
}
