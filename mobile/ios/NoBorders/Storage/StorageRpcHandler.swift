import AVFoundation
import Darwin
import Foundation
import UniformTypeIdentifiers
import UIKit

struct SharedFolderBookmark: Codable, Identifiable {
    let id: String
    let name: String
    let bookmarkData: Data
}

struct IOSAccessPolicy: Codable, Equatable {
    var allowedRoots: [String]? = nil
    var allowedPaths: [String]? = nil
    var deniedPaths: [String] = []
    var readonly: Bool = true

    enum CodingKeys: String, CodingKey {
        case allowedRoots = "allowed_roots"
        case allowedPaths = "allowed_paths"
        case deniedPaths = "denied_paths"
        case readonly = "readonly"
    }

    init(allowedRoots: [String]? = nil, allowedPaths: [String]? = nil, deniedPaths: [String] = [], readonly: Bool = true) {
        self.allowedRoots = allowedRoots
        self.allowedPaths = allowedPaths
        self.deniedPaths = deniedPaths
        self.readonly = readonly
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        allowedRoots = try c.decodeIfPresent([String].self, forKey: .allowedRoots)
        allowedPaths = try c.decodeIfPresent([String].self, forKey: .allowedPaths)
        deniedPaths = try c.decodeIfPresent([String].self, forKey: .deniedPaths) ?? []
        readonly = try c.decodeIfPresent(Bool.self, forKey: .readonly) ?? true
    }

    private func norm(_ p: String) -> String {
        p.replacingOccurrences(of: "\\", with: "/")
            .split(separator: "/")
            .map(String.init)
            .filter { !$0.isEmpty && $0 != "." && $0 != ".." }
            .joined(separator: "/")
    }

    func isPathAllowed(_ vpath: String) -> Bool {
        let clean = norm(vpath)
        if clean.isEmpty { return true }
        for d in deniedPaths {
            let dc = norm(d)
            if !dc.isEmpty && (clean == dc || clean.hasPrefix(dc + "/")) {
                return false
            }
        }
        if let ap = allowedPaths {
            for a in ap {
                let ac = norm(a)
                if !ac.isEmpty && (clean == ac || clean.hasPrefix(ac + "/")) {
                    return true
                }
            }
        }
        if let ar = allowedRoots {
            let rootId = clean.split(separator: "/", maxSplits: 1).first.map(String.init) ?? ""
            return ar.contains(rootId)
        }
        return true
    }

    func isRootVisible(_ rootId: String) -> Bool {
        let rid = norm(rootId)
        if allowedRoots == nil && allowedPaths == nil {
            return isPathAllowed(rid)
        }
        if let ar = allowedRoots, ar.contains(rid), isPathAllowed(rid) {
            return true
        }
        if let ap = allowedPaths, ap.contains(where: { let c = norm($0); return c == rid || c.hasPrefix(rid + "/") }) {
            return true
        }
        return false
    }

    func hasDeniedDescendant(under vpath: String) -> Bool {
        let clean = norm(vpath)
        return deniedPaths.contains(where: { norm($0).hasPrefix(clean + "/") })
    }

    func toggle(vpath: String, isRoot: Bool, allRootIds: [String]) -> IOSAccessPolicy {
        let clean = norm(vpath)
        let allowed = isPathAllowed(clean)
        var next = self
        if isRoot {
            var baseRoots = allowedRoots ?? allRootIds
            next.deniedPaths.removeAll { let d = norm($0); return d == clean || d.hasPrefix(clean + "/") }
            if allowed {
                baseRoots.removeAll { $0 == clean }
                next.allowedPaths?.removeAll { let a = norm($0); return a == clean || a.hasPrefix(clean + "/") }
            } else if !baseRoots.contains(clean) {
                baseRoots.append(clean)
            }
            next.allowedRoots = baseRoots
            return next
        }
        if allowed {
            next.deniedPaths.removeAll { let d = norm($0); return d == clean || d.hasPrefix(clean + "/") }
            next.deniedPaths.append(clean)
            next.allowedPaths?.removeAll { let a = norm($0); return a == clean || a.hasPrefix(clean + "/") }
        } else {
            next.deniedPaths.removeAll { let d = norm($0); return d == clean || d.hasPrefix(clean + "/") }
            let rid = clean.split(separator: "/", maxSplits: 1).first.map(String.init) ?? ""
            if let ar = allowedRoots, !ar.contains(rid) {
                var ap = allowedPaths ?? []
                if !ap.contains(clean) { ap.append(clean) }
                next.allowedPaths = ap
            }
        }
        return next
    }

    var summaryText: String {
        let base: String
        if let ar = allowedRoots, ar.isEmpty, (allowedPaths ?? []).isEmpty { base = "Blocked" }
        else if allowedRoots != nil || allowedPaths != nil || !deniedPaths.isEmpty { base = "Custom" }
        else { base = "All Folders" }
        return (readonly && base != "Blocked") ? "View Only · \(base)" : base
    }
}

final class StorageRpcHandler {
    private static let imageExts: Set<String> = [".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif"]
    private static let videoExts: Set<String> = [".mp4", ".mov", ".m4v", ".webm", ".mkv"]
    private static let textExts: Set<String> = [".txt", ".md", ".json", ".yaml", ".yml", ".py", ".js", ".ts", ".swift", ".kt", ".html", ".css", ".csv", ".log"]

    private let bookmarksKey = "noborders.ios.folder_bookmarks"
    private let accessPrefix = "noborders.ios.access_policy."
    private let stateLock = NSRecursiveLock()
    private var _sharedFolders: [SharedFolderBookmark] = []
    private var _activeSecurityURLs: [String: URL] = [:]
    private var _activeHostId: String? = nil

    var sharedFolders: [SharedFolderBookmark] {
        stateLock.lock()
        defer { stateLock.unlock() }
        return _sharedFolders
    }

    func setActiveHost(macId: String?) {
        let trimmed = macId?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        stateLock.lock()
        _activeHostId = trimmed.isEmpty ? nil : trimmed
        stateLock.unlock()
    }

    func getDefaultPolicy() -> IOSAccessPolicy {
        guard let data = UserDefaults.standard.data(forKey: accessPrefix + "default"),
              let pol = try? JSONDecoder().decode(IOSAccessPolicy.self, from: data) else {
            return IOSAccessPolicy()
        }
        return pol
    }

    func setDefaultPolicy(_ policy: IOSAccessPolicy) {
        if let data = try? JSONEncoder().encode(policy) {
            UserDefaults.standard.set(data, forKey: accessPrefix + "default")
        }
    }

    func getHostPolicy(macId: String) -> IOSAccessPolicy {
        guard let data = UserDefaults.standard.data(forKey: accessPrefix + macId),
              let pol = try? JSONDecoder().decode(IOSAccessPolicy.self, from: data) else {
            return getDefaultPolicy()
        }
        return pol
    }

    func setHostPolicy(macId: String, policy: IOSAccessPolicy) {
        if let data = try? JSONEncoder().encode(policy) {
            UserDefaults.standard.set(data, forKey: accessPrefix + macId)
        }
    }

    private func currentPolicy() -> IOSAccessPolicy {
        stateLock.lock()
        let id = _activeHostId
        stateLock.unlock()
        if let id = id { return getHostPolicy(macId: id) }
        return getDefaultPolicy()
    }

    private func ensureAllowed(_ vpath: String) throws {
        let norm = try normalizeVPath(vpath)
        if !norm.isEmpty && !currentPolicy().isPathAllowed(norm) {
            throw NSError(domain: "NoBordersStorage", code: 403, userInfo: [NSLocalizedDescriptionKey: "Access blocked by iPhone owner: \(norm)"])
        }
    }

    private func ensureWritable(_ vpath: String) throws {
        try ensureAllowed(vpath)
        if currentPolicy().readonly {
            throw NSError(domain: "NoBordersStorage", code: 403, userInfo: [NSLocalizedDescriptionKey: "View-only mode enabled by iPhone owner"])
        }
    }

    init() {
        loadBookmarks()
    }

    deinit {
        stateLock.lock()
        let urls = Array(_activeSecurityURLs.values)
        _activeSecurityURLs.removeAll()
        stateLock.unlock()
        for url in urls {
            url.stopAccessingSecurityScopedResource()
        }
    }

    private func documentsRoot() -> URL {
        FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first!
    }

    private func loadBookmarks() {
        guard let data = UserDefaults.standard.data(forKey: bookmarksKey),
              var items = try? JSONDecoder().decode([SharedFolderBookmark].self, from: data) else {
            return
        }
        var refreshedAny = false
        var newSecurityURLs: [String: URL] = [:]
        for idx in items.indices {
            var stale = false
            if let url = try? URL(resolvingBookmarkData: items[idx].bookmarkData, options: [], relativeTo: nil, bookmarkDataIsStale: &stale) {
                if url.startAccessingSecurityScopedResource() {
                    newSecurityURLs[items[idx].id] = url
                    if stale,
                       let updatedBookmark = try? url.bookmarkData(options: .minimalBookmark, includingResourceValuesForKeys: nil, relativeTo: nil) {
                        items[idx] = SharedFolderBookmark(id: items[idx].id, name: items[idx].name, bookmarkData: updatedBookmark)
                        refreshedAny = true
                    }
                }
            }
        }
        stateLock.lock()
        _sharedFolders = items
        _activeSecurityURLs = newSecurityURLs
        if refreshedAny, let encoded = try? JSONEncoder().encode(_sharedFolders) {
            UserDefaults.standard.set(encoded, forKey: bookmarksKey)
        }
        stateLock.unlock()
    }

    func addSharedFolder(url: URL) throws {
        let didAccess = url.startAccessingSecurityScopedResource()
        let bookmark: Data
        do {
            bookmark = try url.bookmarkData(options: .minimalBookmark, includingResourceValuesForKeys: nil, relativeTo: nil)
        } catch {
            if didAccess {
                url.stopAccessingSecurityScopedResource()
            }
            throw error
        }
        let id = "folder_" + UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(8)
        let entry = SharedFolderBookmark(id: String(id), name: url.lastPathComponent, bookmarkData: bookmark)
        stateLock.lock()
        _sharedFolders.append(entry)
        if didAccess {
            _activeSecurityURLs[entry.id] = url
        }
        if let encoded = try? JSONEncoder().encode(_sharedFolders) {
            UserDefaults.standard.set(encoded, forKey: bookmarksKey)
        }
        stateLock.unlock()
    }

    func removeSharedFolder(id: String) {
        stateLock.lock()
        let removedUrl = _activeSecurityURLs.removeValue(forKey: id)
        _sharedFolders.removeAll { $0.id == id }
        if let encoded = try? JSONEncoder().encode(_sharedFolders) {
            UserDefaults.standard.set(encoded, forKey: bookmarksKey)
        }
        stateLock.unlock()
        removedUrl?.stopAccessingSecurityScopedResource()
    }

    private func roots() -> [(id: String, name: String, url: URL)] {
        stateLock.lock()
        let foldersSnapshot = _sharedFolders
        let urlsSnapshot = _activeSecurityURLs
        stateLock.unlock()

        var list: [(String, String, URL)] = [
            ("iphone_docs", "iPhone NoBorders Folder", documentsRoot())
        ]
        for folder in foldersSnapshot {
            if let url = urlsSnapshot[folder.id] {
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

    private func isSymlink(_ path: String) -> Bool {
        var st = Darwin.stat()
        guard Darwin.lstat(path, &st) == 0 else { return false }
        return (st.st_mode & S_IFMT) == S_IFLNK
    }

    private func existsOrSymlink(_ path: String) -> Bool {
        var st = Darwin.stat()
        return Darwin.lstat(path, &st) == 0
    }

    private func isWithinRoot(_ candidateRealPath: String, rootRealPath: String) -> Bool {
        candidateRealPath == rootRealPath || candidateRealPath.hasPrefix(rootRealPath + "/")
    }

    private func verifyNoSymlinkEscape(target: URL, rootUrl: URL) throws {
        let rootReal = rootUrl.resolvingSymlinksInPath().standardizedFileURL.path
        let rootStd = rootUrl.standardizedFileURL.path
        let targetStd = target.standardizedFileURL.path
        guard isWithinRoot(targetStd, rootRealPath: rootStd) else {
            throw NSError(domain: "NoBordersStorage", code: 403, userInfo: [NSLocalizedDescriptionKey: "Escapes root"])
        }

        // Check every existing path prefix from root down to target for symlinks escaping root
        let rel = targetStd == rootStd ? "" : String(targetStd.dropFirst(rootStd.count + 1))
        var cursor = rootUrl.standardizedFileURL
        if !rel.isEmpty {
            for comp in rel.split(separator: "/") {
                cursor = cursor.appendingPathComponent(String(comp))
                if existsOrSymlink(cursor.path) {
                    let resolved = cursor.resolvingSymlinksInPath().standardizedFileURL.path
                    if !isWithinRoot(resolved, rootRealPath: rootReal) {
                        throw NSError(domain: "NoBordersStorage", code: 403, userInfo: [NSLocalizedDescriptionKey: "Symlink escapes root"])
                    }
                    if isSymlink(cursor.path) && !FileManager.default.fileExists(atPath: cursor.path) {
                        // Dangling symlink: also check readlink target
                        var buf = [CChar](repeating: 0, count: Int(PATH_MAX))
                        let len = Darwin.readlink(cursor.path, &buf, buf.count - 1)
                        if len > 0 {
                            let linkDest = String(cString: buf)
                            let destUrl = linkDest.hasPrefix("/")
                                ? URL(fileURLWithPath: linkDest)
                                : cursor.deletingLastPathComponent().appendingPathComponent(linkDest)
                            let destReal = destUrl.resolvingSymlinksInPath().standardizedFileURL.path
                            if !isWithinRoot(destReal, rootRealPath: rootReal) {
                                throw NSError(domain: "NoBordersStorage", code: 403, userInfo: [NSLocalizedDescriptionKey: "Symlink escapes root"])
                            }
                        }
                    }
                }
            }
        }

        if existsOrSymlink(target.path) {
            let targetReal = target.resolvingSymlinksInPath().standardizedFileURL.path
            if !isWithinRoot(targetReal, rootRealPath: rootReal) {
                throw NSError(domain: "NoBordersStorage", code: 403, userInfo: [NSLocalizedDescriptionKey: "Symlink escapes root"])
            }
        }
    }

    private func resolve(_ vpath: String) throws -> (norm: String, url: URL) {
        let (norm, url, _) = try resolveWithRoot(vpath)
        return (norm, url)
    }

    private func resolveWithRoot(_ vpath: String) throws -> (norm: String, url: URL, rootUrl: URL) {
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
        try verifyNoSymlinkEscape(target: target, rootUrl: rootStd)
        return (norm, target, rootStd)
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
            "readonly": currentPolicy().readonly
        ]
    }

    func listAllRootsUnfiltered() -> [(id: String, name: String, isDir: Bool)] {
        roots().map { ($0.id, $0.name, true) }
    }

    func listDirUnfiltered(vpath: String) -> [(name: String, path: String, isDir: Bool)] {
        guard let norm = try? normalizeVPath(vpath) else { return [] }
        if norm.isEmpty {
            return roots().map { ($0.name, $0.id, true) }
        }
        guard let (_, dir, rootUrl) = try? resolveWithRoot(norm),
              let contents = try? FileManager.default.contentsOfDirectory(
                  at: dir,
                  includingPropertiesForKeys: [.isDirectoryKey, .isSymbolicLinkKey],
                  options: [.skipsHiddenFiles]
              ) else { return [] }
        let rootReal = rootUrl.resolvingSymlinksInPath().standardizedFileURL.path
        return contents.compactMap { item -> (name: String, path: String, isDir: Bool)? in
            let itemReal = item.resolvingSymlinksInPath().standardizedFileURL.path
            guard isWithinRoot(itemReal, rootRealPath: rootReal) else { return nil }
            let isDir = (try? item.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) ?? false
            return (item.lastPathComponent, "\(norm)/\(item.lastPathComponent)", isDir)
        }.sorted { a, b in
            if a.isDir != b.isDir { return a.isDir }
            return a.name.lowercased() < b.name.lowercased()
        }
    }

    func listRootsEntries() -> [[String: Any]] {
        let pol = currentPolicy()
        return roots().filter { pol.isRootVisible($0.id) }.map { r in
            var dict = entryDict(url: r.url, vpath: r.id, displayName: r.name)
            dict["is_root"] = true
            dict["root_id"] = r.id
            return dict
        }
    }

    private func searchFiles(query: String, rootVPath: String, limit: Int) throws -> [[String: Any]] {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if q.isEmpty { return [] }
        let pol = currentPolicy()

        let scanTargets: [(vpath: String, url: URL)]
        let normRoot = try normalizeVPath(rootVPath)
        if normRoot.isEmpty {
            scanTargets = roots().filter { pol.isRootVisible($0.id) }.map { ($0.id, $0.url.standardizedFileURL) }
        } else {
            try ensureAllowed(normRoot)
            let (norm, url) = try resolve(normRoot)
            scanTargets = [(norm, url)]
        }

        var results: [[String: Any]] = []
        let fm = FileManager.default
        let keys: [URLResourceKey] = [.isDirectoryKey, .isSymbolicLinkKey, .fileSizeKey, .contentModificationDateKey]

        for (baseVPath, baseUrl) in scanTargets {
            let baseReal = baseUrl.resolvingSymlinksInPath().standardizedFileURL.path
            guard let enumerator = fm.enumerator(
                at: baseUrl,
                includingPropertiesForKeys: keys,
                options: [.skipsHiddenFiles, .skipsPackageDescendants]
            ) else { continue }

            let basePath = baseUrl.standardizedFileURL.path
            for case let fileURL as URL in enumerator {
                let vals = try? fileURL.resourceValues(forKeys: Set(keys))
                if vals?.isSymbolicLink == true || isSymlink(fileURL.path) {
                    enumerator.skipDescendants()
                    continue
                }
                let realPath = fileURL.resolvingSymlinksInPath().standardizedFileURL.path
                if !isWithinRoot(realPath, rootRealPath: baseReal) {
                    if vals?.isDirectory == true { enumerator.skipDescendants() }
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
                    let fullVp = "\(baseVPath)/\(rel)"
                    if !pol.isPathAllowed(fullVp) {
                        if vals?.isDirectory == true { enumerator.skipDescendants() }
                        continue
                    }
                    results.append(entryDict(url: fileURL, vpath: fullVp))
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
            let pol = currentPolicy()
            if path.isEmpty {
                return ["path": "", "name": "iPhone Storage", "entries": listRootsEntries()]
            }
            try ensureAllowed(path)
            let (norm, dir, rootUrl) = try resolveWithRoot(path)
            let rootReal = rootUrl.resolvingSymlinksInPath().standardizedFileURL.path
            let contents = try FileManager.default.contentsOfDirectory(
                at: dir,
                includingPropertiesForKeys: [.isDirectoryKey, .isSymbolicLinkKey, .fileSizeKey, .contentModificationDateKey],
                options: includeHidden ? [] : [.skipsHiddenFiles]
            )
            let entries = contents.filter { item in
                let real = item.resolvingSymlinksInPath().standardizedFileURL.path
                guard isWithinRoot(real, rootRealPath: rootReal) else { return false }
                return pol.isPathAllowed("\(norm)/\(item.lastPathComponent)")
            }.map { item -> [String: Any] in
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
            try ensureAllowed(path)
            let (norm, url) = try resolve(path)
            guard FileManager.default.fileExists(atPath: url.path) else {
                throw NSError(domain: "NoBordersStorage", code: 404, userInfo: [NSLocalizedDescriptionKey: "Not found"])
            }
            return entryDict(url: url, vpath: norm)

        case "fs.read_chunk":
            let (norm, url) = try resolve(params["path"] as? String ?? "")
            try ensureAllowed(norm)
            let rawOffset = (params["offset"] as? NSNumber)?.int64Value ?? 0
            guard rawOffset >= 0 else {
                throw NSError(domain: "NoBordersStorage", code: 400, userInfo: [NSLocalizedDescriptionKey: "Negative offset not allowed"])
            }
            let rawLength = (params["length"] as? Int) ?? 262_144
            guard rawLength > 0 else {
                throw NSError(domain: "NoBordersStorage", code: 400, userInfo: [NSLocalizedDescriptionKey: "Chunk length must be positive"])
            }
            let offset = UInt64(rawOffset)
            let length = min(rawLength, 2 * 1024 * 1024)
            var isDir: ObjCBool = false
            guard FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir), !isDir.boolValue else {
                throw NSError(domain: "NoBordersStorage", code: isDir.boolValue ? 400 : 404, userInfo: [NSLocalizedDescriptionKey: isDir.boolValue ? "Cannot read directory" : "Not found"])
            }
            let attrs = try FileManager.default.attributesOfItem(atPath: url.path)
            let total = (attrs[.size] as? NSNumber)?.uint64Value ?? 0
            if offset >= total {
                return [
                    "path": norm,
                    "offset": offset,
                    "length": 0,
                    "total_size": total,
                    "eof": true,
                    "data_b64": ""
                ]
            }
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
            try ensureWritable(norm)
            var isDir: ObjCBool = false
            if FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir) && isDir.boolValue {
                throw NSError(domain: "NoBordersStorage", code: 400, userInfo: [NSLocalizedDescriptionKey: "Path is a directory"])
            }
            let rawOffset = (params["offset"] as? NSNumber)?.int64Value ?? 0
            guard rawOffset >= 0 else {
                throw NSError(domain: "NoBordersStorage", code: 400, userInfo: [NSLocalizedDescriptionKey: "Negative offset not allowed"])
            }
            let offset = UInt64(rawOffset)
            let truncate = (params["truncate"] as? Bool) ?? false
            let b64 = params["data_b64"] as? String ?? ""
            guard let data = Data(base64Encoded: b64) else {
                throw NSError(domain: "NoBordersStorage", code: 400, userInfo: [NSLocalizedDescriptionKey: "Invalid base64 chunk"])
            }
            guard data.count <= 4 * 1024 * 1024 else {
                throw NSError(domain: "NoBordersStorage", code: 413, userInfo: [NSLocalizedDescriptionKey: "Chunk too large"])
            }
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
            try ensureAllowed(norm)
            var isDir: ObjCBool = false
            guard FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir), !isDir.boolValue else {
                throw NSError(domain: "NoBordersStorage", code: isDir.boolValue ? 400 : 404, userInfo: [NSLocalizedDescriptionKey: isDir.boolValue ? "Cannot read directory" : "Not found"])
            }
            let attrs = try FileManager.default.attributesOfItem(atPath: url.path)
            let fileSize = (attrs[.size] as? NSNumber)?.intValue ?? 0
            guard fileSize <= NoBordersLimits.maxReadTextBytes else {
                throw NSError(domain: "NoBordersStorage", code: 413, userInfo: [NSLocalizedDescriptionKey: "File exceeds 5 MiB text read limit"])
            }
            let text = try String(contentsOf: url, encoding: .utf8)
            return ["path": norm, "text": text]

        case "fs.write_text":
            let (norm, url) = try resolve(params["path"] as? String ?? "")
            try ensureWritable(norm)
            let text = params["text"] as? String ?? ""
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try text.write(to: url, atomically: true, encoding: .utf8)
            return entryDict(url: url, vpath: norm)

        case "fs.mkdir":
            let (norm, url) = try resolve(params["path"] as? String ?? "")
            try ensureWritable(norm)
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
            let (srcNorm, srcUrl, rootUrl) = try resolveWithRoot(params["path"] as? String ?? "")
            try ensureWritable(srcNorm)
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
            try verifyNoSymlinkEscape(target: dstUrl, rootUrl: rootUrl)
            let parent = (srcNorm as NSString).deletingLastPathComponent
            let dstNorm = parent.isEmpty ? newName : "\(parent)/\(newName)"
            try ensureWritable(dstNorm)
            if FileManager.default.fileExists(atPath: dstUrl.path) {
                if !overwrite {
                    throw NSError(domain: "NoBordersStorage", code: 409, userInfo: [NSLocalizedDescriptionKey: "Destination already exists"])
                }
                try FileManager.default.removeItem(at: dstUrl)
            }
            try FileManager.default.moveItem(at: srcUrl, to: dstUrl)
            return entryDict(url: dstUrl, vpath: dstNorm)

        case "fs.move":
            let (srcNorm, srcUrl) = try resolve(params["src"] as? String ?? "")
            let (dstNorm, dstUrl) = try resolve(params["dst"] as? String ?? "")
            try ensureWritable(srcNorm)
            try ensureWritable(dstNorm)
            let srcStd = srcUrl.resolvingSymlinksInPath().standardizedFileURL.path
            let dstStd = dstUrl.resolvingSymlinksInPath().standardizedFileURL.path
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
            let (srcNorm, srcUrl) = try resolve(params["src"] as? String ?? "")
            let (dstNorm, dstUrl) = try resolve(params["dst"] as? String ?? "")
            try ensureAllowed(srcNorm)
            try ensureWritable(dstNorm)
            guard !isSymlink(srcUrl.path) else {
                throw NSError(domain: "NoBordersStorage", code: 403, userInfo: [NSLocalizedDescriptionKey: "Cannot copy symlink directly"])
            }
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
            try ensureWritable(norm)
            guard norm.contains("/") else {
                throw NSError(domain: "NoBordersStorage", code: 403, userInfo: [NSLocalizedDescriptionKey: "Cannot delete a top-level storage root"])
            }
            guard existsOrSymlink(url.path) else {
                throw NSError(domain: "NoBordersStorage", code: 404, userInfo: [NSLocalizedDescriptionKey: "Not found"])
            }
            let toTrash = (params["to_trash"] as? Bool) ?? true
            if toTrash && !isSymlink(url.path) {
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
            let rawLimit = (params["limit"] as? Int) ?? 100
            let limit = max(1, min(rawLimit, 200))
            let entries = try searchFiles(query: query, rootVPath: root, limit: limit)
            return ["entries": entries]

        case "fs.thumbnail":
            let (norm, url) = try resolve(params["path"] as? String ?? "")
            try ensureAllowed(norm)
            let rawMaxSize = (params["max_size"] as? Int) ?? 320
            let clampedSize = max(NoBordersLimits.minThumbnailMaxSize, min(rawMaxSize, NoBordersLimits.maxThumbnailMaxSize))
            let maxSize = CGFloat(clampedSize)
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
