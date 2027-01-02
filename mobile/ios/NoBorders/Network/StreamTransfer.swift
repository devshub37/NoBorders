import Foundation

enum StreamTransfer {
    static func lanFileDownloadURL(
        lanHttpBase: String?,
        vpath: String,
        download: Bool = false
    ) -> URL? {
        guard let base = lanHttpBase else { return nil }
        var comps = URLComponents(string: base + "/api/mac/fs/download")
        comps?.queryItems = [
            URLQueryItem(name: "path", value: vpath),
            URLQueryItem(name: "download", value: download ? "1" : "0")
        ]
        return comps?.url
    }

    static func lanMediaStreamURL(
        lanHttpBase: String?,
        vpath: String,
        mediaToken: String,
        download: Bool = false
    ) -> URL? {
        guard let base = lanHttpBase, !mediaToken.isEmpty else { return nil }
        var comps = URLComponents(string: base + "/api/mac/fs/download")
        comps?.queryItems = [
            URLQueryItem(name: "path", value: vpath),
            URLQueryItem(name: "media_token", value: mediaToken),
            URLQueryItem(name: "download", value: download ? "1" : "0")
        ]
        return comps?.url
    }

    static func mintMediaToken(
        lanHttpBase: String?,
        authToken: String,
        vpath: String,
        side: String = "mac",
        peerId: String? = nil,
        ttlSeconds: Int = 300,
        sessionForUrl: (URL) -> URLSession
    ) async throws -> String {
        guard let base = lanHttpBase, !authToken.isEmpty,
              let url = URL(string: base + "/api/media/token") else {
            throw NSError(domain: "NoBorders", code: 400, userInfo: [NSLocalizedDescriptionKey: "LAN connection unavailable"])
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 10
        req.setValue("Bearer \(authToken)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var body: [String: Any] = [
            "side": side,
            "path": vpath,
            "ttl_seconds": ttlSeconds
        ]
        if let peerId, !peerId.isEmpty {
            body["peer_id"] = peerId
        }
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, resp) = try await sessionForUrl(url).data(for: req)
        guard let http = resp as? HTTPURLResponse else {
            throw URLError(.badServerResponse)
        }
        guard http.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let token = obj["media_token"] as? String,
              !token.isEmpty else {
            let msg = ((try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["message"] as? String)
                ?? "Media token error (HTTP \(http.statusCode))"
            throw NSError(domain: "NoBorders", code: http.statusCode, userInfo: [NSLocalizedDescriptionKey: msg])
        }
        return token
    }

    static func fetchThumbnailData(
        lanHttpBase: String?,
        authToken: String,
        vpath: String,
        sessionForUrl: (URL) -> URLSession,
        callMac: (String, [String: Any]) async throws -> [String: Any]
    ) async -> Data? {
        if let base = lanHttpBase, !authToken.isEmpty {
            var comps = URLComponents(string: base + "/api/mac/fs/thumbnail")
            comps?.queryItems = [URLQueryItem(name: "path", value: vpath)]
            if let url = comps?.url {
                var req = URLRequest(url: url)
                req.timeoutInterval = 5
                req.setValue("Bearer \(authToken)", forHTTPHeaderField: "Authorization")
                if let (data, resp) = try? await sessionForUrl(url).data(for: req),
                   let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                    return data
                }
            }
        }
        if let res = try? await callMac("fs.thumbnail", ["path": vpath, "max_size": 320]),
           let b64 = res["data_b64"] as? String {
            return Data(base64Encoded: b64)
        }
        return nil
    }

    static func downloadMacFileToTemp(
        vpath: String,
        fileName: String,
        lanHttpBase: String?,
        authToken: String,
        sessionForUrl: (URL) -> URLSession,
        callMac: @escaping (String, [String: Any]) async throws -> [String: Any]
    ) async throws -> URL {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("noborders_preview", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let safe = fileName.replacingOccurrences(of: "/", with: "_")
        let dest = dir.appendingPathComponent(safe.isEmpty ? "file.bin" : safe)
        if FileManager.default.fileExists(atPath: dest.path) {
            try? FileManager.default.removeItem(at: dest)
        }

        if !authToken.isEmpty,
           let lanUrl = lanFileDownloadURL(lanHttpBase: lanHttpBase, vpath: vpath, download: true) {
            var req = URLRequest(url: lanUrl)
            req.timeoutInterval = 300
            req.setValue("Bearer \(authToken)", forHTTPHeaderField: "Authorization")
            let (tmpUrl, resp) = try await sessionForUrl(lanUrl).download(for: req)
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                try FileManager.default.moveItem(at: tmpUrl, to: dest)
                return dest
            }
        }

        // Fallback / Relay: 1 MB x 6 sliding-window pipelined RPC chunks
        let stat = try await callMac("fs.stat", ["path": vpath])
        let total = (stat["size"] as? NSNumber)?.int64Value ?? 0
        FileManager.default.createFile(atPath: dest.path, contents: nil)
        let handle = try FileHandle(forWritingTo: dest)
        defer { try? handle.close() }

        let chunkSize = 1_048_576
        do {
            if total <= Int64(chunkSize) {
                var offset: Int64 = 0
                while true {
                    let res = try await callMac("fs.read_chunk", [
                        "path": vpath,
                        "offset": offset,
                        "length": chunkSize
                    ])
                    let b64 = (res["data_b64"] as? String) ?? ""
                    if let chunk = Data(base64Encoded: b64), !chunk.isEmpty {
                        try handle.write(contentsOf: chunk)
                        offset += Int64(chunk.count)
                    }
                    if (res["eof"] as? Bool) ?? true { break }
                }
                return dest
            }

            var offsets: [Int64] = []
            var cur: Int64 = 0
            while cur < total {
                offsets.append(cur)
                cur += Int64(chunkSize)
            }

            let maxConcurrency = 6
            try await withThrowingTaskGroup(of: (Int64, Data).self) { group in
                var nextIdx = 0
                let initial = min(maxConcurrency, offsets.count)
                for _ in 0..<initial {
                    let off = offsets[nextIdx]
                    nextIdx += 1
                    group.addTask {
                        let res = try await callMac("fs.read_chunk", [
                            "path": vpath,
                            "offset": off,
                            "length": chunkSize
                        ])
                        let b64 = (res["data_b64"] as? String) ?? ""
                        return (off, Data(base64Encoded: b64) ?? Data())
                    }
                }
                while let (off, data) = try await group.next() {
                    if !data.isEmpty {
                        try handle.seek(toOffset: UInt64(off))
                        try handle.write(contentsOf: data)
                    }
                    if nextIdx < offsets.count {
                        let nextOff = offsets[nextIdx]
                        nextIdx += 1
                        group.addTask {
                            let res = try await callMac("fs.read_chunk", [
                                "path": vpath,
                                "offset": nextOff,
                                "length": chunkSize
                            ])
                            let b64 = (res["data_b64"] as? String) ?? ""
                            return (nextOff, Data(base64Encoded: b64) ?? Data())
                        }
                    }
                }
            }
            return dest
        } catch {
            try? FileManager.default.removeItem(at: dest)
            throw error
        }
    }

    private final class UploadProgressDelegate: NSObject, URLSessionTaskDelegate {
        let onProgress: @Sendable (Double) -> Void
        init(onProgress: @escaping @Sendable (Double) -> Void) {
            self.onProgress = onProgress
        }
        func urlSession(
            _ session: URLSession,
            task: URLSessionTask,
            didSendBodyData bytesSent: Int64,
            totalBytesSent: Int64,
            totalBytesExpectedToSend: Int64
        ) {
            guard totalBytesExpectedToSend > 0 else { return }
            let frac = max(0.0, min(1.0, Double(totalBytesSent) / Double(totalBytesExpectedToSend)))
            onProgress(frac)
        }
    }

    static func uploadViaRpcResumable(
        totalSize: Int64,
        destDirVpath: String,
        fileName: String,
        callMac: (String, [String: Any]) async throws -> [String: Any],
        onProgress: (@Sendable (Double) -> Void)? = nil,
        readChunk: (Int64, Int) throws -> Data
    ) async throws {
        let targetPath = "\(destDirVpath)/\(fileName)"
        let partPath = "\(destDirVpath)/.\(fileName).noborders.part"
        let chunkSize = 1_048_576

        if totalSize <= 0 {
            _ = try await callMac("fs.write_chunk", [
                "path": partPath,
                "offset": 0,
                "truncate": true,
                "eof": true,
                "total_size": 0,
                "data_b64": ""
            ])
            _ = try await callMac("fs.move", [
                "src": partPath,
                "dst": targetPath,
                "overwrite": true
            ])
            onProgress?(1.0)
            return
        }

        // Resume check: inspect existing partial upload (.noborders.part) for start_offset
        var startOffset: Int64 = 0
        if let stat = try? await callMac("fs.stat", ["path": partPath]),
           (stat["is_dir"] as? Bool) != true,
           let existingSize = (stat["size"] as? NSNumber)?.int64Value,
           existingSize > 0,
           existingSize <= totalSize {
            startOffset = existingSize
        }

        var offset = startOffset
        onProgress?(Double(offset) / Double(totalSize))
        while offset < totalSize {
            let len = Int(min(Int64(chunkSize), totalSize - offset))
            let chunk = try readChunk(offset, len)
            if chunk.isEmpty { break }
            let isEof = (offset + Int64(chunk.count)) >= totalSize
            _ = try await callMac("fs.write_chunk", [
                "path": partPath,
                "offset": offset,
                "truncate": offset == 0,
                "eof": isEof,
                "total_size": totalSize,
                "data_b64": chunk.base64EncodedString()
            ])
            offset += Int64(chunk.count)
            onProgress?(min(1.0, Double(offset) / Double(totalSize)))
        }

        guard offset >= totalSize else {
            throw NSError(
                domain: "NoBorders",
                code: 500,
                userInfo: [NSLocalizedDescriptionKey: "Short read while uploading \(fileName): read \(offset) of \(totalSize) bytes"]
            )
        }

        _ = try await callMac("fs.move", [
            "src": partPath,
            "dst": targetPath,
            "overwrite": true
        ])
        onProgress?(1.0)
    }

    static func uploadDataToMac(
        data: Data,
        destDirVpath: String,
        fileName: String,
        lanHttpBase: String?,
        authToken: String,
        sessionForUrl: (URL) -> URLSession,
        callMac: (String, [String: Any]) async throws -> [String: Any]
    ) async throws {
        let dir = destDirVpath.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard !dir.isEmpty else {
            throw NSError(domain: "NoBorders", code: 400, userInfo: [NSLocalizedDescriptionKey: "Open a destination folder first"])
        }

        if let base = lanHttpBase, !authToken.isEmpty {
            var comps = URLComponents(string: base + "/api/mac/fs/upload")
            comps?.queryItems = [URLQueryItem(name: "dir", value: dir)]
            if let url = comps?.url {
                let boundary = "NoBordersBoundary\(UUID().uuidString.replacingOccurrences(of: "-", with: ""))"
                var req = URLRequest(url: url)
                req.httpMethod = "POST"
                req.timeoutInterval = 300
                req.setValue("Bearer \(authToken)", forHTTPHeaderField: "Authorization")
                req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")

                var body = Data()
                body.append(Data("--\(boundary)\r\n".utf8))
                body.append(Data("Content-Disposition: form-data; name=\"file\"; filename=\"\(fileName)\"\r\n".utf8))
                body.append(Data("Content-Type: application/octet-stream\r\n\r\n".utf8))
                body.append(data)
                body.append(Data("\r\n--\(boundary)--\r\n".utf8))

                let (respData, resp) = try await sessionForUrl(url).upload(for: req, from: body)
                if let http = resp as? HTTPURLResponse {
                    if http.statusCode >= 200 && http.statusCode < 300 {
                        return
                    }
                    if http.statusCode == 403 {
                        let msg = (try? JSONSerialization.jsonObject(with: respData) as? [String: Any])?["message"] as? String
                        throw NSError(domain: "NoBorders", code: 403, userInfo: [NSLocalizedDescriptionKey: msg ?? "View-only access enabled"])
                    }
                }
            }
        }

        try await uploadViaRpcResumable(totalSize: Int64(data.count), destDirVpath: dir, fileName: fileName, callMac: callMac) { offset, len in
            let start = Int(offset)
            let end = min(start + len, data.count)
            return data.subdata(in: start..<end)
        }
    }

    static func uploadFileToMac(
        localURL: URL,
        destDirVpath: String,
        fileName: String,
        lanHttpBase: String?,
        authToken: String,
        sessionForUrl: (URL) -> URLSession,
        callMac: (String, [String: Any]) async throws -> [String: Any],
        onProgress: (@Sendable (Double) -> Void)? = nil
    ) async throws {
        let dir = destDirVpath.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard !dir.isEmpty else {
            throw NSError(domain: "NoBorders", code: 400, userInfo: [NSLocalizedDescriptionKey: "Open a destination folder first"])
        }
        let attrs = try FileManager.default.attributesOfItem(atPath: localURL.path)
        let total = (attrs[.size] as? NSNumber)?.int64Value ?? 0

        if let base = lanHttpBase, !authToken.isEmpty {
            var comps = URLComponents(string: base + "/api/mac/fs/upload")
            comps?.queryItems = [URLQueryItem(name: "dir", value: dir)]
            if let url = comps?.url {
                let boundary = "NoBordersBoundary\(UUID().uuidString.replacingOccurrences(of: "-", with: ""))"
                let tempMultipart = FileManager.default.temporaryDirectory
                    .appendingPathComponent("nb-upload-\(UUID().uuidString).tmp")
                FileManager.default.createFile(atPath: tempMultipart.path, contents: nil)
                defer { try? FileManager.default.removeItem(at: tempMultipart) }

                do {
                    do {
                        let outFh = try FileHandle(forWritingTo: tempMultipart)
                        let srcFh = try FileHandle(forReadingFrom: localURL)
                        defer {
                            try? outFh.close()
                            try? srcFh.close()
                        }
                        let safeFileName = fileName.replacingOccurrences(of: "\"", with: "_")
                        outFh.write(Data("--\(boundary)\r\n".utf8))
                        outFh.write(Data("Content-Disposition: form-data; name=\"file\"; filename=\"\(safeFileName)\"\r\n".utf8))
                        outFh.write(Data("Content-Type: application/octet-stream\r\n\r\n".utf8))
                        while true {
                            let chunk = srcFh.readData(ofLength: 262_144)
                            if chunk.isEmpty { break }
                            outFh.write(chunk)
                        }
                        outFh.write(Data("\r\n--\(boundary)--\r\n".utf8))
                    }

                    var req = URLRequest(url: url)
                    req.httpMethod = "POST"
                    req.timeoutInterval = 300
                    req.setValue("Bearer \(authToken)", forHTTPHeaderField: "Authorization")
                    req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")

                    let delegate = onProgress.map { UploadProgressDelegate(onProgress: $0) }
                    let (respData, resp) = try await sessionForUrl(url).upload(for: req, fromFile: tempMultipart, delegate: delegate)
                    if let http = resp as? HTTPURLResponse {
                        if http.statusCode >= 200 && http.statusCode < 300 {
                            onProgress?(1.0)
                            return
                        }
                        if http.statusCode == 403 {
                            let msg = (try? JSONSerialization.jsonObject(with: respData) as? [String: Any])?["message"] as? String
                            throw NSError(domain: "NoBorders", code: 403, userInfo: [NSLocalizedDescriptionKey: msg ?? "View-only access enabled"])
                        }
                    }
                } catch let err as NSError where err.code == 403 {
                    throw err
                } catch {
                    // Fall back to resumable WS RPC chunked streaming below
                }
            }
        }

        let fh = try FileHandle(forReadingFrom: localURL)
        defer { try? fh.close() }
        try await uploadViaRpcResumable(
            totalSize: total,
            destDirVpath: dir,
            fileName: fileName,
            callMac: callMac,
            onProgress: onProgress
        ) { offset, len in
            try fh.seek(toOffset: UInt64(offset))
            return fh.readData(ofLength: len)
        }
    }
}
