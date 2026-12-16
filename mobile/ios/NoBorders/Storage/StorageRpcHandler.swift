import AVFoundation
import Foundation
import UniformTypeIdentifiers
import UIKit

struct SharedFolderBookmark: Codable, Identifiable {
    let id: String
    let name: String
    let bookmarkData: Data
}

final class StorageRpcHandler {
    private static let imageExts: Set<String> = [".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif"]
    private static let videoExts: Set<String> = [".mp4", ".mov", ".m4v", ".webm", ".mkv"]
    private static let textExts: Set<String> = [".txt", ".md", ".json", ".yaml", ".yml", ".py", ".js", ".ts", ".swift", ".kt", ".html", ".css", ".csv", ".log"]

    private let bookmarksKey = "noborders.ios.folder_bookmarks"
    private(set) var sharedFolders: [SharedFolderBookmark] = []
    private var activeSecurityURLs: [String: URL] = [:]

    init() {
        loadBookmarks()
    }

    private func documentsRoot() -> URL {
        FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first!
    }

    private func loadBookmarks() {
        guard let data = UserDefaults.standard.data(forKey: bookmarksKey),
              let items = try? JSONDecoder().decode([SharedFolderBookmark].self, from: data) else {
            return
        }
        sharedFolders = items
        for item in items {
            var stale = false
            if let url = try? URL(resolvingBookmarkData: item.bookmarkData, options: [], relativeTo: nil, bookmarkDataIsStale: &stale) {
                if url.startAccessingSecurityScopedResource() {
                    activeSecurityURLs[item.id] = url
                }
            }
        }
    }

    func addSharedFolder(url: URL) throws {
        let didAccess = url.startAccessingSecurityScopedResource()
        let bookmark = try url.bookmarkData(options: .minimalBookmark, includingResourceValuesForKeys: nil, relativeTo: nil)
        let id = "folder_" + UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(8)
        let entry = SharedFolderBookmark(id: String(id), name: url.lastPathComponent, bookmarkData: bookmark)
        sharedFolders.append(entry)
        if didAccess {
            activeSecurityURLs[entry.id] = url
        }
        if let encoded = try? JSONEncoder().encode(sharedFolders) {
            UserDefaults.standard.set(encoded, forKey: bookmarksKey)
        }
    }

    func removeSharedFolder(id: String) {
        if let url = activeSecurityURLs.removeValue(forKey: id) {
            url.stopAccessingSecurityScopedResource()
        }
        sharedFolders.removeAll { $0.id == id }
        if let encoded = try? JSONEncoder().encode(sharedFolders) {
            UserDefaults.standard.set(encoded, forKey: bookmarksKey)
        }
    }

    private func roots() -> [(id: String, name: String, url: URL)] {
        var list: [(String, String, URL)] = [
            ("iphone_docs", "iPhone NoBorders Folder", documentsRoot())
        ]
        for folder in sharedFolders {
            if let url = activeSecurityURLs[folder.id] {
                list.append((folder.id, folder.name, url))
            }
        }
        return list
    }

    private func normalizeVPath(_ raw: String) throws -> String {
        let cleaned = raw.replacingOccurrences(of: "\\", with: "/").trimmingCharacters(in: .whitespacesAndNewlines)
        if cleaned.isEmpty || cleaned == "/" { return "" }
        var out: [String] = []
        for p in cleaned.split(separator: "/") {
            if p == "." { continue }
            if p == ".." {
                throw NSError(domain: "NoBordersStorage", code: 403, userInfo: [NSLocalizedDescriptionKey: "Path traversal denied"])
            }
            out.append(String(p))
        }
        return out.joined(separator: "/")
    }

    private func resolve(_ vpath: String) throws -> (norm: String, url: URL) {
        let norm = try normalizeVPath(vpath)
        guard !norm.isEmpty else {
            throw NSError(domain: "NoBordersStorage", code: 400, userInfo: [NSLocalizedDescriptionKey: "Empty path"])
        }
        let parts = norm.split(separator: "/", maxSplits: 1).map(String.init)
        guard let root = roots().first(where: { $0.id == parts[0] }) else {
            throw NSError(domain: "NoBordersStorage", code: 404, userInfo: [NSLocalizedDescriptionKey: "Unknown root"])
        }
        let rootStd = root.url.standardizedFileURL
        let target = parts.count > 1 ? rootStd.appendingPathComponent(parts[1]).standardizedFileURL : rootStd
        if target.path != rootStd.path && !target.path.hasPrefix(rootStd.path + "/") {
            throw NSError(domain: "NoBordersStorage", code: 403, userInfo: [NSLocalizedDescriptionKey: "Escapes root"])
        }
        return (norm, target)
    }

    private func guessMime(_ url: URL, isDir: Bool) -> String {
        if isDir { return "inode/directory" }
        if let ut = UTType(filenameExtension: url.pathExtension), let mime = ut.preferredMIMEType {
            return mime
        }
        return "application/octet-stream"
    }

    private func entryDict(url: URL, vpath: String, displayName: String? = nil) -> [String: Any] {
        let vals = try? url.resourceValues(forKeys: [.isDirectoryKey, .fileSizeKey, .contentModificationDateKey, .creationDateKey])
        let isDir = vals?.isDirectory ?? false
        let size = isDir ? 0 : (vals?.fileSize ?? 0)
        let mtime = vals?.contentModificationDate?.timeIntervalSince1970 ?? 0
        let ctime = vals?.creationDate?.timeIntervalSince1970 ?? mtime
        let ext = isDir || url.pathExtension.isEmpty ? "" : ".\(url.pathExtension.lowercased())"
        let mime = guessMime(url, isDir: isDir)
        let editable = !isDir && size <= 5 * 1024 * 1024 && (mime.hasPrefix("text/") || Self.textExts.contains(ext) || mime == "application/json")
        return [
            "name": displayName ?? url.lastPathComponent,
            "path": vpath,
            "is_dir": isDir,
            "size": size,
            "mtime": mtime,
            "ctime": ctime,
            "mime": mime,
            "ext": ext,
            "has_thumb": !isDir && (Self.imageExts.contains(ext) || Self.videoExts.contains(ext)),
            "editable": editable,
            "readonly": false
        ]
    }

    func listRootsEntries() -> [[String: Any]] {
        roots().map { r in
            var dict = entryDict(url: r.url, vpath: r.id, displayName: r.name)
            dict["is_root"] = true
            dict["root_id"] = r.id
            return dict
        }
    }

    private func searchFiles(query: String, rootVPath: String, limit: Int) throws -> [[String: Any]] {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if q.isEmpty { return [] }

        let scanTargets: [(vpath: String, url: URL)]
        let normRoot = try normalizeVPath(rootVPath)
        if normRoot.isEmpty {
            scanTargets = roots().map { ($0.id, $0.url.standardizedFileURL) }
        } else {
            let (norm, url) = try resolve(normRoot)
            scanTargets = [(norm, url)]
        }

        var results: [[String: Any]] = []
        let fm = FileManager.default
        let keys: [URLResourceKey] = [.isDirectoryKey, .isSymbolicLinkKey, .fileSizeKey, .contentModificationDateKey]

        for (baseVPath, baseUrl) in scanTargets {
            guard let enumerator = fm.enumerator(
                at: baseUrl,
                includingPropertiesForKeys: keys,
                options: [.skipsHiddenFiles, .skipsPackageDescendants]
            ) else { continue }

            let basePath = baseUrl.standardizedFileURL.path
            for case let fileURL as URL in enumerator {
                let vals = try? fileURL.resourceValues(forKeys: Set(keys))
                if vals?.isSymbolicLink == true {
                    enumerator.skipDescendants()
                    continue
                }
                let name = fileURL.lastPathComponent
                if name.lowercased().contains(q) {
                    let stdPath = fileURL.standardizedFileURL.path
                    let rel: String
                    if stdPath.hasPrefix(basePath + "/") {
                        rel = String(stdPath.dropFirst(basePath.count + 1))
                    } else {
                        rel = name
                    }
                    results.append(entryDict(url: fileURL, vpath: "\(baseVPath)/\(rel)"))
                    if results.count >= limit {
                        return results
                    }
                }
            }
        }
        return results
    }

    private final class VideoThumbResultBox: @unchecked Sendable {
        private let lock = NSLock()
        private var image: CGImage?
        private var error: Error?

        func set(image: CGImage?, error: Error?) {
            lock.lock()
            self.image = image
            self.error = error
            lock.unlock()
        }

        func take() -> (CGImage?, Error?) {
            lock.lock()
            defer { lock.unlock() }
            return (image, error)
        }
    }

    private func videoThumbnailImage(url: URL, maxSize: CGFloat) throws -> UIImage {
        let asset = AVURLAsset(url: url)
        let generator = AVAssetImageGenerator(asset: asset)
        generator.appliesPreferredTrackTransform = true
        generator.maximumSize = CGSize(width: maxSize, height: maxSize)

        let targetTime = CMTime.zero
        if #available(iOS 16.0, *) {
            let sem = DispatchSemaphore(value: 0)
            let box = VideoThumbResultBox()
            generator.generateCGImageAsynchronously(for: targetTime) { cgImg, _, err in
                box.set(image: cgImg, error: err)
                sem.signal()
            }
            if sem.wait(timeout: .now() + 8.0) == .timedOut {
                generator.cancelAllCGImageGeneration()
                throw NSError(domain: "NoBordersStorage", code: 504, userInfo: [NSLocalizedDescriptionKey: "Video thumbnail timed out"])
            }
            let (cgImg, err) = box.take()
            if let cgImg = cgImg {
                return UIImage(cgImage: cgImg)
            }
            throw err ?? NSError(domain: "NoBordersStorage", code: 415, userInfo: [NSLocalizedDescriptionKey: "Cannot decode video thumbnail"])
        } else {
            let cgImg = try generator.copyCGImage(at: targetTime, actualTime: nil)
            return UIImage(cgImage: cgImg)
        }
    }

    private func thumbnailData(url: URL, maxSize: CGFloat) throws -> Data {
        let ext = url.pathExtension.isEmpty ? "" : ".\(url.pathExtension.lowercased())"
        let image: UIImage
        if Self.videoExts.contains(ext) {
            image = try videoThumbnailImage(url: url, maxSize: maxSize)
        } else if let decoded = UIImage(contentsOfFile: url.path) {
            image = decoded
        } else {
            throw NSError(domain: "NoBordersStorage", code: 415, userInfo: [NSLocalizedDescriptionKey: "Cannot decode image thumbnail"])
        }
        let orig = image.size
        guard orig.width > 0 && orig.height > 0 else {
            throw NSError(domain: "NoBordersStorage", code: 415, userInfo: [NSLocalizedDescriptionKey: "Empty image"])
        }
        let scale = min(1.0, maxSize / max(orig.width, orig.height))
        let targetSize = CGSize(width: max(1, (orig.width * scale).rounded()), height: max(1, (orig.height * scale).rounded()))
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1.0
        let renderer = UIGraphicsImageRenderer(size: targetSize, format: format)
        let resized = renderer.image { _ in
            image.draw(in: CGRect(origin: .zero, size: targetSize))
        }
        guard let jpeg = resized.jpegData(compressionQuality: 0.78) else {
            throw NSError(domain: "NoBordersStorage", code: 500, userInfo: [NSLocalizedDescriptionKey: "JPEG encode failed"])
        }
        return jpeg
    }

    func handle(method: String, params: [String: Any]) throws -> Any {
        switch method {
        case "fs.roots":
            return ["roots": listRootsEntries()]

        case "fs.list":
            let path = try normalizeVPath(params["path"] as? String ?? "")
            let includeHidden = (params["include_hidden"] as? Bool) ?? false
            if path.isEmpty {
                return ["path": "", "name": "iPhone Storage", "entries": listRootsEntries()]
            }
            let (norm, dir) = try resolve(path)
            let contents = try FileManager.default.contentsOfDirectory(
                at: dir,
                includingPropertiesForKeys: [.isDirectoryKey, .fileSizeKey, .contentModificationDateKey],
                options: includeHidden ? [] : [.skipsHiddenFiles]
            )
            let entries = contents.map { item -> [String: Any] in
                entryDict(url: item, vpath: "\(norm)/\(item.lastPathComponent)")
            }.sorted { a, b in
                let ad = (a["is_dir"] as? Bool) ?? false
                let bd = (b["is_dir"] as? Bool) ?? false
                if ad != bd { return ad }
                return ((a["name"] as? String) ?? "").lowercased() < ((b["name"] as? String) ?? "").lowercased()
            }
            return ["path": norm, "name": dir.lastPathComponent, "entries": entries]

        case "fs.stat":
            let path = try normalizeVPath(params["path"] as? String ?? "")
            if path.isEmpty {
                return ["name": "iPhone Storage", "path": "", "is_dir": true]
            }
            let (norm, url) = try resolve(path)
            guard FileManager.default.fileExists(atPath: url.path) else {
                throw NSError(domain: "NoBordersStorage", code: 404, userInfo: [NSLocalizedDescriptionKey: "Not found"])
            }
            return entryDict(url: url, vpath: norm)

        case "fs.read_chunk":
            let (norm, url) = try resolve(params["path"] as? String ?? "")
            let offset = (params["offset"] as? NSNumber)?.uint64Value ?? 0
            let length = min((params["length"] as? Int) ?? 262_144, 2 * 1024 * 1024)
            let attrs = try FileManager.default.attributesOfItem(atPath: url.path)
            let total = (attrs[.size] as? NSNumber)?.uint64Value ?? 0
            let fh = try FileHandle(forReadingFrom: url)
            defer { try? fh.close() }
            try fh.seek(toOffset: offset)
            let data = fh.readData(ofLength: length)
            return [
                "path": norm,
                "offset": offset,
                "length": data.count,
                "total_size": total,
                "eof": offset + UInt64(data.count) >= total,
                "data_b64": data.base64EncodedString()
            ]

        case "fs.write_chunk":
            let (norm, url) = try resolve(params["path"] as? String ?? "")
            let offset = (params["offset"] as? NSNumber)?.uint64Value ?? 0
            let truncate = (params["truncate"] as? Bool) ?? false
            let b64 = params["data_b64"] as? String ?? ""
            let data = Data(base64Encoded: b64) ?? Data()
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            if truncate || !FileManager.default.fileExists(atPath: url.path) {
                FileManager.default.createFile(atPath: url.path, contents: nil)
            }
            let fh = try FileHandle(forWritingTo: url)
            defer { try? fh.close() }
            try fh.seek(toOffset: offset)
            fh.write(data)
            return entryDict(url: url, vpath: norm)

        case "fs.read_text":
            let (norm, url) = try resolve(params["path"] as? String ?? "")
            let text = try String(contentsOf: url, encoding: .utf8)
            return ["path": norm, "text": text]

        case "fs.write_text":
            let (norm, url) = try resolve(params["path"] as? String ?? "")
            let text = params["text"] as? String ?? ""
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try text.write(to: url, atomically: true, encoding: .utf8)
            return entryDict(url: url, vpath: norm)

        case "fs.mkdir":
            let (norm, url) = try resolve(params["path"] as? String ?? "")
            let existOk = (params["exist_ok"] as? Bool) ?? false
            var isDir: ObjCBool = false
            if FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir) {
                if !existOk || !isDir.boolValue {
                    throw NSError(domain: "NoBordersStorage", code: 409, userInfo: [NSLocalizedDescriptionKey: "Path already exists"])
                }
            } else {
                try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
            }
            return entryDict(url: url, vpath: norm)

        case "fs.rename":
            let (srcNorm, srcUrl) = try resolve(params["path"] as? String ?? "")
            let newName = (params["new_name"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !newName.isEmpty,
                  newName != ".",
                  newName != "..",
                  !newName.contains("/"),
                  !newName.contains("\\") else {
                throw NSError(domain: "NoBordersStorage", code: 400, userInfo: [NSLocalizedDescriptionKey: "Invalid filename"])
            }
            let overwrite = (params["overwrite"] as? Bool) ?? false
            let dstUrl = srcUrl.deletingLastPathComponent().appendingPathComponent(newName)
            if FileManager.default.fileExists(atPath: dstUrl.path) {
                if !overwrite {
                    throw NSError(domain: "NoBordersStorage", code: 409, userInfo: [NSLocalizedDescriptionKey: "Destination already exists"])
                }
                try FileManager.default.removeItem(at: dstUrl)
            }
            try FileManager.default.moveItem(at: srcUrl, to: dstUrl)
            let parent = (srcNorm as NSString).deletingLastPathComponent
            let dstNorm = parent.isEmpty ? newName : "\(parent)/\(newName)"
            return entryDict(url: dstUrl, vpath: dstNorm)

        case "fs.move":
            let (_, srcUrl) = try resolve(params["src"] as? String ?? "")
            let (dstNorm, dstUrl) = try resolve(params["dst"] as? String ?? "")
            let srcStd = srcUrl.standardizedFileURL.path
            let dstStd = dstUrl.standardizedFileURL.path
            if dstStd == srcStd || dstStd.hasPrefix(srcStd + "/") {
                throw NSError(domain: "NoBordersStorage", code: 400, userInfo: [NSLocalizedDescriptionKey: "Cannot move folder into itself"])
            }
            let overwrite = (params["overwrite"] as? Bool) ?? false
            try FileManager.default.createDirectory(at: dstUrl.deletingLastPathComponent(), withIntermediateDirectories: true)
            if FileManager.default.fileExists(atPath: dstUrl.path) {
                if !overwrite {
                    throw NSError(domain: "NoBordersStorage", code: 409, userInfo: [NSLocalizedDescriptionKey: "Destination already exists"])
                }
                try FileManager.default.removeItem(at: dstUrl)
            }
            try FileManager.default.moveItem(at: srcUrl, to: dstUrl)
            return entryDict(url: dstUrl, vpath: dstNorm)

        case "fs.copy":
            let (_, srcUrl) = try resolve(params["src"] as? String ?? "")
            let (dstNorm, dstUrl) = try resolve(params["dst"] as? String ?? "")
            let overwrite = (params["overwrite"] as? Bool) ?? false
            try FileManager.default.createDirectory(at: dstUrl.deletingLastPathComponent(), withIntermediateDirectories: true)
            if FileManager.default.fileExists(atPath: dstUrl.path) {
                if !overwrite {
                    throw NSError(domain: "NoBordersStorage", code: 409, userInfo: [NSLocalizedDescriptionKey: "Destination already exists"])
                }
                try FileManager.default.removeItem(at: dstUrl)
            }
            try FileManager.default.copyItem(at: srcUrl, to: dstUrl)
            return entryDict(url: dstUrl, vpath: dstNorm)

        case "fs.delete":
            let (norm, url) = try resolve(params["path"] as? String ?? "")
            guard norm.contains("/") else {
                throw NSError(domain: "NoBordersStorage", code: 403, userInfo: [NSLocalizedDescriptionKey: "Cannot delete a top-level storage root"])
            }
            guard FileManager.default.fileExists(atPath: url.path) else {
                throw NSError(domain: "NoBordersStorage", code: 404, userInfo: [NSLocalizedDescriptionKey: "Not found"])
            }
            let toTrash = (params["to_trash"] as? Bool) ?? true
            if toTrash {
                if (try? FileManager.default.trashItem(at: url, resultingItemURL: nil)) != nil {
                    return ["deleted": norm, "trashed_to": "Trash"]
                }
                let rootId = norm.split(separator: "/", maxSplits: 1).first.map(String.init) ?? ""
                if let rootEntry = roots().first(where: { $0.id == rootId }),
                   !norm.hasPrefix("\(rootId)/.noborders_trash/") {
                    let trashDir = rootEntry.url.appendingPathComponent(".noborders_trash", isDirectory: true)
                    try FileManager.default.createDirectory(at: trashDir, withIntermediateDirectories: true)
                    let baseName = url.lastPathComponent
                    let isDir = (try? url.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) ?? false
                    let ext = (isDir || url.pathExtension.isEmpty) ? "" : ".\(url.pathExtension)"
                    let stem = ext.isEmpty ? baseName : url.deletingPathExtension().lastPathComponent
                    var candidate = trashDir.appendingPathComponent(baseName)
                    var counter = 2
                    while FileManager.default.fileExists(atPath: candidate.path) {
                        candidate = trashDir.appendingPathComponent("\(stem) (\(counter))\(ext)")
                        counter += 1
                    }
                    try FileManager.default.moveItem(at: url, to: candidate)
                    return ["deleted": norm, "trashed_to": candidate.lastPathComponent]
                }
            }
            try FileManager.default.removeItem(at: url)
            return ["deleted": norm]

        case "fs.search":
            let query = params["query"] as? String ?? ""
            let root = params["root"] as? String ?? ""
            let limit = min((params["limit"] as? Int) ?? 100, 200)
            let entries = try searchFiles(query: query, rootVPath: root, limit: limit)
            return ["entries": entries]

        case "fs.thumbnail":
            let (_, url) = try resolve(params["path"] as? String ?? "")
            let maxSize = CGFloat((params["max_size"] as? Int) ?? 320)
            let jpeg = try thumbnailData(url: url, maxSize: maxSize)
            return ["data_b64": jpeg.base64EncodedString(), "mime": "image/jpeg"]

        case "device.info":
            return [
                "device_name": UIDevice.current.name,
                "platform": "ios",
                "roots": listRootsEntries()
            ]

        default:
            throw NSError(domain: "NoBordersStorage", code: 404, userInfo: [NSLocalizedDescriptionKey: "Unknown method \(method)"])
        }
    }
}
