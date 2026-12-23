import SwiftUI

struct OperaHandoffCard: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var inviteID = ""
    @State private var topic = ""
    @State private var relation = "Active"
    @State private var files = false
    @State private var prisma = false
    @State private var recording = false
    @State private var transcription = false
    @State private var ai = false

    private var opera: [String: Any] { CongressJSON.dict(engine.snapshot["opera"]) }
    private var handoffs: [[String: Any]] { CongressJSON.array(opera["handoffs"]) }

    var body: some View {
        VLensCard(title: L("Opera 会议交接"), subtitle: L("vita_auto=0。只授予用户勾选的最小会议权限。OPERA 密钥不会进入会议域。")) {
            labeled("meeting_service", CongressJSON.string(opera["meeting_service"]))
            labeled("platform", CongressJSON.string(opera["platform"]).isEmpty ? "macos" : CongressJSON.string(opera["platform"]))
            labeled("vita_auto", "0")
            TextField(L("invite_id"), text: $inviteID)
            TextField(L("topic"), text: $topic)
            Picker(L("relation_state"), selection: $relation) {
                Text("Active").tag("Active")
                Text("Paused").tag("Paused")
                Text("Inactive").tag("Inactive")
            }
            Toggle("files", isOn: $files)
            Toggle("prisma", isOn: $prisma)
            Toggle("recording", isOn: $recording)
            Toggle("transcription", isOn: $transcription)
            Toggle("ai", isOn: $ai)
            HStack {
                Button(L("接受并加入交接")) {
                    engine.call("opera_meet_handoff", args: [
                        "invite_id": inviteID,
                        "topic": topic,
                        "relation_state": relation,
                        "vita_auto": 0,
                        "grants": [
                            "files": files,
                            "prisma": prisma,
                            "recording": recording,
                            "transcription": transcription,
                            "ai": ai,
                        ],
                    ])
                }
                .disabled(inviteID.isEmpty || topic.isEmpty)
                Button(L("离开并撤销")) {
                    engine.call("opera_meet_leave", args: ["invite_id": inviteID])
                }
                .disabled(inviteID.isEmpty)
            }
            ForEach(Array(handoffs.enumerated()), id: \.offset) { _, row in
                VStack(alignment: .leading, spacing: 4) {
                    Text("invite_id=\(CongressJSON.string(row["invite_id"])) · \(CongressJSON.string(row["status"]))")
                        .font(.headline)
                    Text("topic=\(CongressJSON.string(row["topic"])) room=\(CongressJSON.string(row["room"])) vita_auto=0")
                        .font(.caption)
                    Text("grants \(grantText(row))")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
        }
    }

    private func grantText(_ row: [String: Any]) -> String {
        let grants = CongressJSON.dict(row["grants"])
        return ["files", "prisma", "recording", "transcription", "ai"]
            .map { "\($0)=\(CongressJSON.bool(grants[$0]) ? "1" : "0")" }
            .joined(separator: " ")
    }

    private func labeled(_ key: String, _ value: String) -> some View {
        HStack {
            Text(key).foregroundStyle(.secondary).frame(width: 140, alignment: .leading)
            Text(value.isEmpty ? "—" : value).textSelection(.enabled)
            Spacer()
        }
        .font(.caption)
    }
}
