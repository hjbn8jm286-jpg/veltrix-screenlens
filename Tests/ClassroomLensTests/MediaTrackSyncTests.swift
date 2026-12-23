import XCTest
@testable import ClassroomLens

final class MediaTrackSyncTests: XCTestCase {
    func testLiveKitStyleEventsSyncIntoHostRegistry() throws {
        let python = try CongressEngineClient.findPython()
        let root = try CongressEngineClient.findPackageRoot()
        let store = FileManager.default.temporaryDirectory.appendingPathComponent("vlens-tracks-\(UUID().uuidString)", isDirectory: true)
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

        func call(_ id: String, _ op: String, _ args: [String: Any]) throws -> [String: Any] {
            var payload = try JSONSerialization.data(withJSONObject: ["id": id, "op": op, "args": args])
            payload.append(0x0A)
            try stdin.fileHandleForWriting.write(contentsOf: payload)
            return readLine()
        }

        let ready = readLine()
        XCTAssertEqual(ready["event"] as? String, "ready")
        XCTAssertEqual((ready["flags"] as? [String: Any])?["media_multi_track"] as? String, "PARTIAL")
        XCTAssertEqual((ready["flags"] as? [String: Any])?["native_vid"] as? Bool, false)
        let bridgeFlag = (ready["flags"] as? [String: Any])?["bridge_cross_system"] as? String
        XCTAssertTrue(bridgeFlag == "not_started" || bridgeFlag == "unverified")
        XCTAssertNotEqual(bridgeFlag, "LOCAL_READY")

        _ = try call("1", "media_track_sync", MediaTrackSync.event("publish", meetingID: "room-swift", owner: "mac", kind: "audio", trackKey: "lk-audio"))
        _ = try call("2", "media_track_sync", MediaTrackSync.event("publish", meetingID: "room-swift", owner: "mac", kind: "video", trackKey: "lk-video"))
        _ = try call("3", "media_track_sync", MediaTrackSync.event("publish", meetingID: "room-swift", owner: "mac", kind: "screen", trackKey: "lk-screen"))
        _ = try call("4", "media_track_sync", MediaTrackSync.event("mute", meetingID: "room-swift", owner: "mac", kind: "audio", trackKey: "lk-audio"))
        let snapReply = try call("5", "snapshot", [:])
        let snap = snapReply["result"] as? [String: Any] ?? [:]
        let media = snap["media_tracks"] as? [String: Any] ?? [:]
        XCTAssertEqual(media["live_count"] as? Int, 3)
        XCTAssertEqual(media["livekit_session_bound"] as? Bool, true)
        XCTAssertEqual(media["media_multi_track"] as? String, "PARTIAL")

        _ = try call("6", "media_track_sync", ["event": "disconnect", "meeting_id": "room-swift"])
        let after = try call("7", "snapshot", [:])
        let mediaAfter = (after["result"] as? [String: Any])?["media_tracks"] as? [String: Any] ?? [:]
        XCTAssertEqual(mediaAfter["live_count"] as? Int, 0)
    }
}
