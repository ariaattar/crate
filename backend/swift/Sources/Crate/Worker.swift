import Foundation

struct Request: Encodable {
    var id, name, url, folder: String?
    var plan: Plan?
    var hotCues: Bool?
    var replacement: String?
    var reuseRegistered: Bool?
    var features: [Feature]?
    var playlistName, playlistId: String?
    var assignments: [Assignment]?
}
struct Sources: Decodable {
    let playlists: [Playlist]
    let catalog: [Feature]
    let collection: [Track]
    let order: [String: [String]]
    var snapshot: LibrarySnapshot { LibrarySnapshot(playlists: playlists, collection: collection, order: order) }
    let likesUrl, outputDir, preferredId: String
    let warning: String?
    let running: Bool
}
struct Prepared: Decodable {
    let features: [Feature]
    let failures: [Failure]
    let exportDir: String
}
struct Receipt: Decodable {
    let id, name, backupDir, playlistId: String?
    let added, removed, skipped, created, addedToPlaylist: Int?
}
struct Event: Decodable {
    var event, message: String?
    var current, total: Int?
}
struct WorkerError: LocalizedError {
    var errorDescription: String?
    init(_ message: String) { errorDescription = message }
}

final class Worker: @unchecked Sendable {
    private let process = Process()
    private let lock = NSLock()
    private var cancelled = false

    func cancel() {
        lock.lock()
        defer { lock.unlock() }
        cancelled = true
        if process.isRunning {
            let pid = process.processIdentifier
            if getpgid(pid) == pid { kill(-pid, SIGTERM) } else { process.terminate() }
        }
    }

    func run<T: Decodable & Sendable>(_ command: String, request: Request, token: String = "",
                            status: @escaping (Event) -> Void) async throws -> T {
        try await withCheckedThrowingContinuation { continuation in
            DispatchQueue.global(qos: .userInitiated).async { [self] in
                do {
                    let input = try Codec.encode(request)
                    let response = try execute(command, input, token, status)
                    let result: T = try Codec.decode(response)
                    continuation.resume(returning: result)
                } catch { continuation.resume(throwing: error) }
            }
        }
    }

    private func execute(_ command: String, _ input: Data, _ token: String,
                         _ status: @escaping (Event) -> Void) throws -> Data {
        let bundle = Bundle.main.resourceURL?.appendingPathComponent("crate-worker/crate-worker")
        if let bundle, FileManager.default.isExecutableFile(atPath: bundle.path) {
            process.executableURL = bundle
            process.arguments = [command]
        } else {
            #if CRATE_BUNDLE
            throw WorkerError("The Crate engine is missing. Reinstall Crate to restore it.")
            #else
            let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
                .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            process.executableURL = root.appendingPathComponent(".venv/bin/python")
            process.currentDirectoryURL = root
            process.arguments = ["-m", "app.swift_bridge", command]
            #endif
        }
        var env = ProcessInfo.processInfo.environment
        env["CRATE_ENGINE"] = "rust"
        if !token.isEmpty { env["SOUNDCLOUD_ACCESS_TOKEN"] = token }
        process.environment = env
        let stdin = Pipe(), stdout = Pipe()
        process.standardInput = stdin
        process.standardOutput = stdout
        process.standardError = FileHandle.nullDevice
        try lock.withLock {
            if cancelled { throw CancellationError() }
            try process.run()
        }
        let write = stdin.fileHandleForWriting
        do { try write.write(contentsOf: input) } catch { try? write.close(); throw error }
        try write.close()
        var buffer = Data(), result: Data?, problem: String?
        let stream = stdout.fileHandleForReading
        while true {
            let chunk = stream.availableData
            if chunk.isEmpty { break }
            buffer.append(chunk)
            while let end = buffer.firstIndex(of: 10) {
                let line = buffer.prefix(upTo: end)
                buffer.removeSubrange(...end)
                guard let info: Event = try? Codec.decode(line) else { continue }
                switch info.event {
                case "progress": DispatchQueue.main.async { status(info) }
                case "error": problem = info.message
                case "done": result = line
                default: break
                }
            }
        }
        process.waitUntilExit()
        if lock.withLock({ cancelled }) { throw CancellationError() }
        guard let result, process.terminationStatus == 0 else {
            throw WorkerError(problem ?? "The Crate engine stopped. Try again or check the app installation.")
        }
        return result
    }
}
