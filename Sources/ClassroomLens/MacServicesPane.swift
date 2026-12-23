import SwiftUI

struct MacServicesPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var remoteLiveKit = ""
    @State private var remoteKey = ""
    @State private var remoteSecret = ""
    @State private var remoteVID = ""
    @State private var peerURL = ""

    private var flags: [String: Any] { CongressJSON.dict(engine.snapshot["flags"]) }
    private var mac: [String: Any] { CongressJSON.dict(CongressJSON.dict(engine.snapshot["probes"])["mac_services"]) }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text(L("本机服务")).font(.title2.weight(.semibold))
                Text(L("V-Lens 现在只面向 macOS。本机会议、V-ID 和桥接可以在这里启动并现场核验。远程地址需要用户自己提供，未配置时不会显示为已接通。"))
                    .foregroundStyle(.secondary)
                statusRow("media_multi_track", CongressJSON.string(flags["media_multi_track"]))
                statusRow("native_vid", CongressJSON.bool(flags["native_vid"]) ? "true" : "false")
                statusRow("phase5_status", CongressJSON.string(flags["phase5_status"]))
                statusRow("phase6_status", CongressJSON.string(flags["phase6_status"]))
                statusRow("bridge_cross_system", CongressJSON.string(flags["bridge_cross_system"]))
                statusRow("bridge_remote_wan", CongressJSON.string(flags["bridge_remote_wan"]))
                statusRow("MeetingService", CongressJSON.bool(CongressJSON.dict(mac["meeting"])["ok"]) ? "ok" : "unavailable")
                statusRow("local V-ID", CongressJSON.bool(CongressJSON.dict(mac["vid"])["ok"]) ? "ok" : "unavailable")
                statusRow("local bridge", CongressJSON.bool(CongressJSON.dict(mac["bridge"])["ok"]) ? "ok" : "unavailable")

                HStack {
                    Button(L("启动本机会议")) { engine.call("mac_service_start", args: ["name": "meeting"]) }
                    Button(L("核验多轨房间")) { engine.call("media_live_verify") }
                }
                HStack {
                    Button(L("启动本机 V-ID")) { engine.call("mac_service_start", args: ["name": "vid"]) }
                    Button(L("核验本机 V-ID")) { engine.call("vid_local_verify") }
                }
                HStack {
                    Button(L("启动本机桥接")) { engine.call("mac_service_start", args: ["name": "bridge"]) }
                    Button(L("核验双进程桥接")) { engine.call("bridge_local_verify") }
                }
                Button(L("核验第五、六阶段")) { engine.call("phase_acceptance", args: ["include_mac": true]) }

                VLensCard(title: L("远程端点"), subtitle: L("仅保存配置。未实际连通前，状态保持未配置。")) {
                    TextField(L("LiveKit URL"), text: $remoteLiveKit)
                    TextField(L("LiveKit API key"), text: $remoteKey)
                    SecureField(L("LiveKit API secret"), text: $remoteSecret)
                    TextField(L("外部 V-ID endpoint"), text: $remoteVID)
                    TextField(L("远程 bridge peer URL"), text: $peerURL)
                    Text("remote_livekit=\(CongressJSON.string(flags["remote_livekit"]))")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            .padding(20)
        }
    }

    private func statusRow(_ key: String, _ value: String) -> some View {
        HStack {
            Text(key).foregroundStyle(.secondary).frame(width: 180, alignment: .leading)
            Text(value.isEmpty ? "—" : value)
            Spacer()
        }
    }
}
