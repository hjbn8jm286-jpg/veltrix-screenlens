import Foundation
import Combine

/// Live client for the vendored UNIVERSAL CONGRESS Python engine.
/// Snapshots come only from the host process; the UI never invents congress rows.
final class CongressEngineClient: ObservableObject {
    static let shared = CongressEngineClient()
    @Published private(set) var snapshot: [String: Any] = [:]
    @Published private(set) var lastError: String = ""
    @Published private(set) var engineReady = false
    @Published private(set) var busy = false
    @Published var selectedCongressID: String = ""

    private var process: Process?
    private var stdinHandle: FileHandle?
    private var stdoutHandle: FileHandle?
    private var buffer = Data()
    private var nextID = 0
    private var pending: [String: (Result<[String: Any], Error>) -> Void] = [:]
    private let queue = DispatchQueue(label: "vlens.congress.host")
    private var started = false

    deinit { stop() }

    func startIfNeeded() {
        queue.async { [weak self] in
            guard let self, !self.started else { return }
            self.started = true
            self.launch()
        }
    }

    func stop() {
        queue.async { [weak self] in
            self?.stdinHandle?.closeFile()
            self?.process?.terminate()
            self?.process = nil
            self?.started = false
        }
    }

    func refresh() {
        call("snapshot")
    }

    func call(_ op: String, args: [String: Any] = [:], completion: ((Result<[String: Any], Error>) -> Void)? = nil) {
        queue.async { [weak self] in
            guard let self else { return }
            DispatchQueue.main.async { self.busy = true }
            do {
                try self.ensureRunning()
                self.nextID += 1
                let id = String(self.nextID)
                let payload: [String: Any] = ["id": id, "op": op, "args": args]
                let data = try JSONSerialization.data(withJSONObject: payload, options: [])
                self.pending[id] = { result in
                    DispatchQueue.main.async {
                        self.busy = false
                        switch result {
                        case .success(let reply):
                            if let snap = reply["snapshot"] as? [String: Any] {
                                self.apply(snapshot: snap)
                            } else if op == "snapshot", let snap = reply["result"] as? [String: Any] {
                                self.apply(snapshot: snap)
                            }
                            if reply["ok"] as? Bool == true {
                                self.lastError = ""
                            } else {
                                self.lastError = Self.errorText(reply)
                            }
                        case .failure(let error):
                            self.lastError = error.localizedDescription
                        }
                        completion?(result)
                    }
                }
                var line = data
                line.append(0x0A)
                try self.stdinHandle?.write(contentsOf: line)
            } catch {
                DispatchQueue.main.async {
                    self.busy = false
                    self.lastError = error.localizedDescription
                    completion?(.failure(error))
                }
            }
        }
    }

    private func apply(snapshot: [String: Any]) {
        self.snapshot = snapshot
        self.engineReady = true
        if let selected = snapshot["selected_congress"] as? String, !selected.isEmpty {
            self.selectedCongressID = selected
        }
    }

    private func launch() {
        do {
            try ensureRunning()
            DispatchQueue.main.async { [weak self] in
                self?.call("snapshot")
            }
        } catch {
            DispatchQueue.main.async { [weak self] in
                self?.engineReady = false
                self?.lastError = error.localizedDescription
            }
        }
    }

    private func ensureRunning() throws {
        if process?.isRunning == true { return }
        let python = try Self.findPython()
        let packageRoot = try Self.findPackageRoot()
        let store = Self.storeRoot()
        try FileManager.default.createDirectory(at: store, withIntermediateDirectories: true)

        let proc = Process()
        proc.executableURL = python
        proc.arguments = ["-B", "-m", "UniversalCongress.native_host", store.path]
        proc.currentDirectoryURL = packageRoot
        var env = ProcessInfo.processInfo.environment
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["VLENS_CONGRESS_ROOT"] = store.path
        env["PYTHONPATH"] = packageRoot.path
        proc.environment = env

        let stdin = Pipe()
        let stdout = Pipe()
        let stderr = Pipe()
        proc.standardInput = stdin
        proc.standardOutput = stdout
        proc.standardError = stderr
        try proc.run()
        process = proc
        stdinHandle = stdin.fileHandleForWriting
        stdoutHandle = stdout.fileHandleForReading
        stderr.fileHandleForReading.readabilityHandler = { handle in
            _ = handle.availableData
        }

        let ready = try readLineBlocking(from: stdout.fileHandleForReading, timeout: 8)
        stdout.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let chunk = handle.availableData
            guard !chunk.isEmpty else { return }
            self?.queue.async { self?.consume(chunk) }
        }
        guard let obj = try JSONSerialization.jsonObject(with: ready) as? [String: Any],
              obj["ok"] as? Bool == true,
              obj["event"] as? String == "ready" else {
            throw NSError(domain: "VLensCongress", code: 1, userInfo: [NSLocalizedDescriptionKey: "UNIVERSAL CONGRESS host 未能就绪"])
        }
        DispatchQueue.main.async { [weak self] in
            self?.engineReady = true
        }
    }

    private func consume(_ chunk: Data) {
        buffer.append(chunk)
        while let range = buffer.firstRange(of: Data([0x0A])) {
            let line = buffer.subdata(in: buffer.startIndex..<range.lowerBound)
            buffer.removeSubrange(buffer.startIndex...range.lowerBound)
            guard !line.isEmpty else { continue }
            handleLine(line)
        }
    }

    private func handleLine(_ line: Data) {
        guard let obj = try? JSONSerialization.jsonObject(with: line) as? [String: Any] else { return }
        if let id = obj["id"] as? String, let waiter = pending.removeValue(forKey: id) {
            waiter(.success(obj))
            return
        }
        if obj["event"] as? String == "ready" { return }
    }

    private func readLineBlocking(from handle: FileHandle, timeout: TimeInterval) throws -> Data {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if let range = buffer.firstRange(of: Data([0x0A])) {
                let line = buffer.subdata(in: buffer.startIndex..<range.lowerBound)
                buffer.removeSubrange(buffer.startIndex...range.lowerBound)
                return line
            }
            let chunk = handle.availableData
            if !chunk.isEmpty { buffer.append(chunk) }
            else { Thread.sleep(forTimeInterval: 0.02) }
            if process?.isRunning != true, buffer.firstRange(of: Data([0x0A])) == nil {
                throw NSError(domain: "VLensCongress", code: 2, userInfo: [NSLocalizedDescriptionKey: "UNIVERSAL CONGRESS host 已退出"])
            }
        }
        throw NSError(domain: "VLensCongress", code: 3, userInfo: [NSLocalizedDescriptionKey: "等待 UNIVERSAL CONGRESS host 超时"])
    }

    static func errorText(_ reply: [String: Any]) -> String {
        if let err = reply["error"] as? [String: Any] {
            let code = err["code"] as? String ?? "ERROR"
            let message = err["message"] as? String ?? ""
            return "\(code): \(message)"
        }
        return "congress host error"
    }

    static func storeRoot() -> URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/ClassroomLens/UniversalCongress", isDirectory: true)
    }

    static func findPython() throws -> URL {
        let candidates = [
            "/usr/bin/python3",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/opt/rlp/python-bin/python3",
        ]
        for path in candidates where FileManager.default.isExecutableFile(atPath: path) {
            return URL(fileURLWithPath: path)
        }
        throw NSError(domain: "VLensCongress", code: 4, userInfo: [NSLocalizedDescriptionKey: "未找到 python3，无法启动 UNIVERSAL CONGRESS 引擎"])
    }

    static func findPackageRoot() throws -> URL {
        var candidates: [URL] = []
        if let resource = Bundle.main.resourceURL {
            candidates.append(resource)
        }
        let exe = URL(fileURLWithPath: CommandLine.arguments[0]).resolvingSymlinksInPath()
        var cursor = exe.deletingLastPathComponent()
        for _ in 0..<8 {
            candidates.append(cursor)
            cursor.deleteLastPathComponent()
        }
        candidates.append(URL(fileURLWithPath: FileManager.default.currentDirectoryPath))
        for root in candidates {
            let marker = root.appendingPathComponent("UniversalCongress/native_host.py")
            if FileManager.default.fileExists(atPath: marker.path) {
                return root
            }
        }
        throw NSError(domain: "VLensCongress", code: 5, userInfo: [NSLocalizedDescriptionKey: "未找到 UniversalCongress/native_host.py"])
    }
}

enum CongressJSON {
    static func dict(_ value: Any?) -> [String: Any] { value as? [String: Any] ?? [:] }
    static func array(_ value: Any?) -> [[String: Any]] {
        if let rows = value as? [[String: Any]] { return rows }
        if let rows = value as? [Any] { return rows.compactMap { $0 as? [String: Any] } }
        return []
    }
    static func strings(_ value: Any?) -> [String] { value as? [String] ?? [] }
    static func string(_ value: Any?) -> String {
        if let s = value as? String { return s }
        if let n = value as? NSNumber { return n.stringValue }
        if value is NSNull || value == nil { return "" }
        return String(describing: value!)
    }
    static func bool(_ value: Any?) -> Bool {
        if let b = value as? Bool { return b }
        if let n = value as? NSNumber { return n.boolValue }
        return false
    }
}
