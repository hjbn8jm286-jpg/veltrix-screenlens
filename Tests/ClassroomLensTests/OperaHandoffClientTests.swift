import XCTest
@testable import ClassroomLens

final class OperaHandoffClientTests: XCTestCase {
    func testOperaUIRequiresExplicitGrants() throws {
        let root = try CongressEngineClient.findPackageRoot()
        let source = try String(contentsOf: root.appendingPathComponent("Sources/ClassroomLens/OperaHandoffCard.swift"), encoding: .utf8)
        XCTAssertTrue(source.contains("vita_auto\": 0"))
        XCTAssertTrue(source.contains("\"files\": files"))
        XCTAssertTrue(source.contains("\"recording\": recording"))
        XCTAssertFalse(source.contains("\"files\": true"))
        XCTAssertFalse(source.contains("\"recording\": true"))
        XCTAssertTrue(source.contains("opera_meet_handoff"))
        XCTAssertTrue(source.contains("opera_meet_leave"))
    }

    func testLiveHostReportsOperaStatusWithoutKeys() throws {
        let python = try CongressEngineClient.findPython()
        let root = try CongressEngineClient.findPackageRoot()
        let store = FileManager.default.temporaryDirectory.appendingPathComponent("vlens-opera-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: store, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: store) }

        let proc = Process()
        proc.executableURL = python
        proc.arguments = ["-B", "-m", "UniversalCongress.native_host", store.path]
        proc.currentDirectoryURL = root
        var env = ProcessInfo.processInfo.environment
        env["PYTHONPATH"] = root.path
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc.environment = env
        let stdin = Pipe()
        let stdout = Pipe()
        proc.standardInput = stdin
        proc.standardOutput = stdout
        proc.standardError = Pipe()
        try proc.run()
        defer { proc.terminate() }

        func readLine() -> [String: Any] {
            var data = Data()
            while true {
                let chunk = stdout.fileHandleForReading.availableData
                if chunk.isEmpty { break }
                data.append(chunk)
                if data.contains(0x0A) { break }
            }
            let line = data.split(separator: 0x0A).first ?? data[...]
            return (try? JSONSerialization.jsonObject(with: Data(line))) as? [String: Any] ?? [:]
        }

        _ = readLine()
        var payload = try JSONSerialization.data(withJSONObject: ["id": "1", "op": "snapshot", "args": [:]])
        payload.append(0x0A)
        try stdin.fileHandleForWriting.write(contentsOf: payload)
        let reply = readLine()
        let snap = reply["result"] as? [String: Any] ?? [:]
        let opera = snap["opera"] as? [String: Any] ?? [:]
        XCTAssertEqual(opera["vita_auto"] as? Int, 0)
        XCTAssertEqual(opera["opera_keys_exposed"] as? Bool, false)
        let vos = opera["vos"] as? [String: Any] ?? [:]
        XCTAssertTrue(["running", "absent"].contains(vos["vos_qemu_guest"] as? String ?? ""))
        XCTAssertEqual((snap["flags"] as? [String: Any])?["production_clearance"] as? Bool, false)
    }
}
