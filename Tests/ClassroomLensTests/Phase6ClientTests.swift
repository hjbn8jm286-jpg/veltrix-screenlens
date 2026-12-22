import XCTest
@testable import ClassroomLens

final class Phase6ClientTests: XCTestCase {
    func testPhase6UIDoesNotHardcodeApprovals() throws {
        let root = try CongressEngineClient.findPackageRoot()
        let source = try String(contentsOf: root.appendingPathComponent("Sources/ClassroomLens/VLensPhase6Views.swift"), encoding: .utf8)
        for needle in [
            "\"rights_ok\": true",
            "\"owner_grant\": true",
            "\"quorum_ok\": true",
            "\"audit_ok\": true",
        ] {
            XCTAssertFalse(source.contains(needle), needle)
        }
        XCTAssertTrue(source.contains("rights_ok\": rightsOK"))
        XCTAssertTrue(source.contains("owner_grant\": ownerGrant"))
        XCTAssertTrue(source.contains("quorum_ok\": quorumOK"))
        XCTAssertTrue(source.contains("audit_ok\": auditOK"))
    }

    func testLiveHostReportsPhase6Candidate() throws {
        let python = try CongressEngineClient.findPython()
        let root = try CongressEngineClient.findPackageRoot()
        let store = FileManager.default.temporaryDirectory.appendingPathComponent("vlens-phase6-\(UUID().uuidString)", isDirectory: true)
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

        let ready = readLine()
        let flags = ready["flags"] as? [String: Any] ?? [:]
        XCTAssertEqual(flags["phase6_started"] as? Bool, true)
        XCTAssertEqual(flags["phase6_status"] as? String, "candidate_local")
        XCTAssertEqual(flags["production_clearance"] as? Bool, false)
        XCTAssertEqual(flags["native_vid"] as? Bool, false)

        var payload = try JSONSerialization.data(withJSONObject: ["id": "1", "op": "snapshot", "args": [:]])
        payload.append(0x0A)
        try stdin.fileHandleForWriting.write(contentsOf: payload)
        let reply = readLine()
        let snap = reply["result"] as? [String: Any] ?? [:]
        let phase6 = snap["phase6"] as? [String: Any] ?? [:]
        XCTAssertEqual(phase6["phase6_status"] as? String, "candidate_local")
        XCTAssertEqual(phase6["consensus_forced"] as? Bool, false)
    }
}
