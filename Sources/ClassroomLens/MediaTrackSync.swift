import Foundation

/// Maps LiveKit-style meeting track lifecycle events onto the congress host registry.
enum MediaTrackSync {
    static func event(
        _ name: String,
        meetingID: String,
        owner: String,
        kind: String,
        trackKey: String,
        label: String = ""
    ) -> [String: Any] {
        [
            "event": name,
            "meeting_id": meetingID,
            "owner": owner,
            "kind": kind,
            "track_key": trackKey,
            "label": label,
        ]
    }

    static func send(_ payload: [String: Any]) {
        CongressEngineClient.shared.startIfNeeded()
        CongressEngineClient.shared.call("media_track_sync", args: payload)
    }
}
