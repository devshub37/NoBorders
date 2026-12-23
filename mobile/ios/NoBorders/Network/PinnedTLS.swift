import AVFoundation
import CryptoKit
import Foundation
import Security
import UniformTypeIdentifiers

final class PinnedTLSDelegate: NSObject, URLSessionDelegate {
    let expectedSha256Hex: String

    init(expectedSha256Hex: String) {
        self.expectedSha256Hex = Self.normalizeSha256(expectedSha256Hex)
    }

    static func normalizeSha256(_ raw: String?) -> String {
        (raw ?? "")
            .replacingOccurrences(of: ":", with: "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
    }

    static func verifyServerTrust(
        _ challenge: URLAuthenticationChallenge,
        expectedSha256Hex: String
    ) -> (URLSession.AuthChallengeDisposition, URLCredential?) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              let trust = challenge.protectionSpace.serverTrust else {
            return (.performDefaultHandling, nil)
        }
        let expected = normalizeSha256(expectedSha256Hex)
        guard !expected.isEmpty,
              SecTrustGetCertificateCount(trust) > 0,
              let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate],
              let leaf = chain.first else {
            return (.cancelAuthenticationChallenge, nil)
        }
        let der = SecCertificateCopyData(leaf) as Data
        let actualHex = SHA256.hash(data: der).map { String(format: "%02x", $0) }.joined()
        if actualHex == expected {
            return (.useCredential, URLCredential(trust: trust))
        }
        return (.cancelAuthenticationChallenge, nil)
    }

    func urlSession(
        _ session: URLSession,
        didReceive challenge: URLAuthenticationChallenge,
        completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
    ) {
        let (disposition, credential) = Self.verifyServerTrust(challenge, expectedSha256Hex: expectedSha256Hex)
        completionHandler(disposition, credential)
    }
}

final class PinnedTLSAssetLoader: NSObject, AVAssetResourceLoaderDelegate, URLSessionDataDelegate {
    static let customScheme = "nb-https"

    private let expectedSha256Hex: String
    private let fileExtension: String
    let loaderQueue = DispatchQueue(label: "noborders.avloader")
    private lazy var opQueue: OperationQueue = {
        let q = OperationQueue()
        q.underlyingQueue = loaderQueue
        q.maxConcurrentOperationCount = 1
        return q
    }()
    private lazy var session: URLSession = {
        URLSession(configuration: .ephemeral, delegate: self, delegateQueue: opQueue)
    }()
    private var activeTasks: [Int: (request: AVAssetResourceLoadingRequest, isInfoOnly: Bool, task: URLSessionDataTask)] = [:]

    init(expectedSha256Hex: String, fileExtension: String) {
        self.expectedSha256Hex = PinnedTLSDelegate.normalizeSha256(expectedSha256Hex)
        self.fileExtension = fileExtension
    }

    static func rewriteToCustomScheme(_ url: URL) -> URL? {
        guard url.scheme?.lowercased() == "https",
              var comps = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return nil
        }
        comps.scheme = customScheme
        return comps.url
    }

    func invalidate() {
        loaderQueue.async { [weak self] in
            guard let self else { return }
            self.activeTasks.removeAll()
            self.session.invalidateAndCancel()
        }
    }

    func resourceLoader(
        _ resourceLoader: AVAssetResourceLoader,
        shouldWaitForLoadingOfRequestedResource loadingRequest: AVAssetResourceLoadingRequest
    ) -> Bool {
        guard let reqUrl = loadingRequest.request.url,
              var comps = URLComponents(url: reqUrl, resolvingAgainstBaseURL: false) else {
            return false
        }
        comps.scheme = "https"
        guard let httpsUrl = comps.url else { return false }

        var req = URLRequest(url: httpsUrl)
        req.timeoutInterval = 60
        let isInfoOnly = (loadingRequest.dataRequest == nil)
        if let dataReq = loadingRequest.dataRequest {
            let start = dataReq.currentOffset != 0 ? dataReq.currentOffset : dataReq.requestedOffset
            if dataReq.requestsAllDataToEndOfResource {
                req.setValue("bytes=\(start)-", forHTTPHeaderField: "Range")
            } else {
                let end = start + Int64(dataReq.requestedLength) - 1
                req.setValue("bytes=\(start)-\(end)", forHTTPHeaderField: "Range")
            }
        } else {
            req.setValue("bytes=0-0", forHTTPHeaderField: "Range")
        }

        let task = session.dataTask(with: req)
        activeTasks[task.taskIdentifier] = (loadingRequest, isInfoOnly, task)
        task.resume()
        return true
    }

    func resourceLoader(
        _ resourceLoader: AVAssetResourceLoader,
        didCancel loadingRequest: AVAssetResourceLoadingRequest
    ) {
        if let match = activeTasks.first(where: { $0.value.request === loadingRequest }) {
            activeTasks.removeValue(forKey: match.key)
            match.value.task.cancel()
        }
    }

    func urlSession(
        _ session: URLSession,
        didReceive challenge: URLAuthenticationChallenge,
        completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
    ) {
        let (disposition, credential) = PinnedTLSDelegate.verifyServerTrust(challenge, expectedSha256Hex: expectedSha256Hex)
        completionHandler(disposition, credential)
    }

    func urlSession(
        _ session: URLSession,
        dataTask: URLSessionDataTask,
        didReceive response: URLResponse,
        completionHandler: @escaping (URLSession.ResponseDisposition) -> Void
    ) {
        guard let entry = activeTasks[dataTask.taskIdentifier] else {
            completionHandler(.cancel)
            return
        }
        let loadingRequest = entry.request
        if let http = response as? HTTPURLResponse {
            if http.statusCode >= 400 {
                activeTasks.removeValue(forKey: dataTask.taskIdentifier)
                let err = NSError(
                    domain: "NoBorders",
                    code: http.statusCode,
                    userInfo: [NSLocalizedDescriptionKey: "Stream HTTP \(http.statusCode)"]
                )
                loadingRequest.finishLoading(with: err)
                completionHandler(.cancel)
                return
            }
            if let info = loadingRequest.contentInformationRequest {
                let rawMime = http.value(forHTTPHeaderField: "Content-Type")?
                    .split(separator: ";")
                    .first
                    .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                if let m = rawMime, let ut = UTType(mimeType: m) {
                    info.contentType = ut.identifier
                } else if !fileExtension.isEmpty, let ut = UTType(filenameExtension: fileExtension) {
                    info.contentType = ut.identifier
                } else {
                    info.contentType = UTType.mpeg4Movie.identifier
                }
                info.isByteRangeAccessSupported = true
                if let rangeHdr = http.value(forHTTPHeaderField: "Content-Range"),
                   let slashIdx = rangeHdr.lastIndex(of: "/"),
                   let total = Int64(rangeHdr[rangeHdr.index(after: slashIdx)...]) {
                    info.contentLength = total
                } else if http.statusCode == 200 && http.expectedContentLength >= 0 {
                    info.contentLength = http.expectedContentLength
                }
            }
        }
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard let entry = activeTasks[dataTask.taskIdentifier], !entry.isInfoOnly else { return }
        entry.request.dataRequest?.respond(with: data)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard let entry = activeTasks.removeValue(forKey: task.taskIdentifier) else { return }
        if let error = error {
            if (error as NSError).code != NSURLErrorCancelled {
                entry.request.finishLoading(with: error)
            }
        } else {
            entry.request.finishLoading()
        }
    }
}
