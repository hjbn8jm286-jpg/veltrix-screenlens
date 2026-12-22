import XCTest
@testable import ClassroomLens

final class CongressEngineClientTests: XCTestCase {
    func testHonestFlagParsingDoesNotInventClearance() {
        let flags: [String: Any] = [
            "production_clearance": false,
            "live_market": 0,
            "native_vid": false,
            "phase5_started": false,
            "bridge_cross_system": "BLOCKED",
        ]
        XCTAssertFalse(CongressJSON.bool(flags["production_clearance"]))
        XCTAssertEqual(CongressJSON.string(flags["live_market"]), "0")
        XCTAssertFalse(CongressJSON.bool(flags["native_vid"]))
        XCTAssertEqual(CongressJSON.string(flags["bridge_cross_system"]), "BLOCKED")
    }

    func testEmptyCollectionsStayEmpty() {
        XCTAssertTrue(CongressJSON.array(nil).isEmpty)
        XCTAssertTrue(CongressJSON.dict(nil).isEmpty)
        XCTAssertEqual(CongressJSON.string(nil), "")
    }

    func testStoreRootKeepsClassroomLensApplicationSupport() {
        let path = CongressEngineClient.storeRoot().path
        XCTAssertTrue(path.hasSuffix("Library/Application Support/ClassroomLens/UniversalCongress"))
        XCTAssertFalse(path.contains("Application Support/V-Lens"))
    }

    func testPhase5UIDoesNotHardcodeApprovals() throws {
        let root = try CongressEngineClient.findPackageRoot()
        let source = try String(contentsOf: root.appendingPathComponent("Sources/ClassroomLens/VLensPhase5Views.swift"), encoding: .utf8)
        for needle in [
            "\"owner_grant\": true",
            "\"settle_budget\": true",
            "\"rights_ok\": true",
            "\"constitution_allows\": true",
            "\"safety_ok\": true",
            "\"regression_ok\": true",
            "\"domain_id\": \"dom_local\"",
        ] {
            XCTAssertFalse(source.contains(needle), needle)
        }
        XCTAssertTrue(source.contains("owner_grant\": ownerGrant"))
        XCTAssertTrue(source.contains("rights_ok\": rightsOK"))
        XCTAssertTrue(source.contains("constitution_allows\": constitutionAllows"))
        XCTAssertTrue(source.contains("safety_ok\": safetyOK"))
    }

    func testPackageRootFindsVendoredEngine() throws {
        let root = try CongressEngineClient.findPackageRoot()
        let host = root.appendingPathComponent("UniversalCongress/native_host.py")
        XCTAssertTrue(FileManager.default.fileExists(atPath: host.path), host.path)
    }

    func testLiveHostSnapshotHasNoPlaceholderCongress() throws {
        let python = try CongressEngineClient.findPython()
        let root = try CongressEngineClient.findPackageRoot()
        let store = FileManager.default.temporaryDirectory.appendingPathComponent("vlens-congress-\(UUID().uuidString)", isDirectory: true)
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
        XCTAssertEqual(ready["event"] as? String, "ready")
        let flags = ready["flags"] as? [String: Any] ?? [:]
        XCTAssertEqual(flags["production_clearance"] as? Bool, false)
        XCTAssertEqual(flags["native_vid"] as? Bool, false)

        let req = try JSONSerialization.data(withJSONObject: ["id": "1", "op": "snapshot", "args": [:]])
        var payload = req
        payload.append(0x0A)
        try stdin.fileHandleForWriting.write(contentsOf: payload)
        let reply = readLine()
        XCTAssertEqual(reply["ok"] as? Bool, true)
        let snap = reply["result"] as? [String: Any] ?? [:]
        XCTAssertEqual(snap["empty"] as? Bool, true)
        XCTAssertEqual((snap["congresses"] as? [Any])?.count, 0)
        XCTAssertEqual((snap["principals"] as? [Any])?.count, 0)
    }
}
