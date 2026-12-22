import SwiftUI

enum VLensPane: String, CaseIterable, Identifiable {
    case overview, congress, subjects, spectrum, prometheus, capture
    var id: String { rawValue }
    var title: String {
        switch self {
        case .overview: return "总览"
        case .congress: return "会议"
        case .subjects: return "主体"
        case .spectrum: return "SPECTRUM"
        case .prometheus: return "PROMETHEUS"
        case .capture: return "V-Capture"
        }
    }
    var symbol: String {
        switch self {
        case .overview: return "rectangle.3.group"
        case .congress: return "person.3.sequence"
        case .subjects: return "person.crop.rectangle.stack"
        case .spectrum: return "circle.hexagongrid"
        case .prometheus: return "shippingbox"
        case .capture: return "video"
        }
    }
}

struct VLensWorkspace: View {
    @StateObject private var engine = CongressEngineClient()
    @State private var pane: VLensPane? = .overview
    @AppStorage("classroom.language") private var appLanguage = "zh-Hans"

    var body: some View {
        NavigationSplitView {
            List(VLensPane.allCases, selection: $pane) { item in
                Label(L(item.title), systemImage: item.symbol).tag(item)
            }
            .navigationSplitViewColumnWidth(min: 168, ideal: 188, max: 220)
            .safeAreaInset(edge: .bottom) {
                VLensFlagBar(engine: engine)
                    .padding(10)
            }
        } detail: {
            Group {
                if pane == .capture {
                    DualClassroomView()
                } else {
                    congressDetail
                }
            }
        }
        .navigationTitle("V-Lens")
        .onAppear { engine.startIfNeeded() }
        .environment(\.locale, Locale(identifier: appLanguage))
    }

    @ViewBuilder private var congressDetail: some View {
        VStack(spacing: 0) {
            HStack {
                Text("V-Lens").font(.title2.weight(.semibold))
                Text(L("UNIVERSAL CONGRESS 原生工作台")).foregroundStyle(.secondary)
                Spacer()
                if engine.busy { ProgressView().controlSize(.small) }
                Button(L("刷新")) { engine.refresh() }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 10)
            Divider()
            if !engine.lastError.isEmpty {
                Text(engine.lastError)
                    .foregroundStyle(.red)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 6)
            }
            if !engine.engineReady && engine.snapshot.isEmpty {
                ContentUnavailableView(L("引擎未连接"), systemImage: "bolt.slash", description: Text(engine.lastError.isEmpty ? L("正在启动本机 UNIVERSAL CONGRESS 引擎。界面不会填入虚构会议。") : engine.lastError))
            } else {
                switch pane ?? .overview {
                case .overview: CongressOverviewPane(engine: engine)
                case .congress: CongressMeetingPane(engine: engine)
                case .subjects: CongressSubjectsPane(engine: engine)
                case .spectrum: CongressSpectrumPane(engine: engine)
                case .prometheus: CongressPrometheusPane(engine: engine)
                case .capture: EmptyView()
                }
            }
        }
    }
}

private struct VLensFlagBar: View {
    @ObservedObject var engine: CongressEngineClient
    var body: some View {
        let flags = CongressJSON.dict(engine.snapshot["flags"])
        VStack(alignment: .leading, spacing: 4) {
            Text(engine.engineReady ? L("引擎已连接") : L("引擎未连接")).font(.caption.weight(.semibold))
            Text("production_clearance=\(CongressJSON.bool(flags["production_clearance"]) ? "true" : "false")")
            Text("live_market=\(CongressJSON.string(flags["live_market"]).isEmpty ? "0" : CongressJSON.string(flags["live_market"]))")
            Text("native_vid=\(CongressJSON.bool(flags["native_vid"]) ? "true" : "false")")
            Text("Phase 5 \(L("未开始"))")
        }
        .font(.caption2)
        .foregroundStyle(.secondary)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct CongressOverviewPane: View {
    @ObservedObject var engine: CongressEngineClient
    var body: some View {
        let snap = engine.snapshot
        let flags = CongressJSON.dict(snap["flags"])
        let probes = CongressJSON.dict(snap["probes"])
        let pin = CongressJSON.dict(flags["engine_pin"])
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text(L("本页只显示引擎快照与探测结果。没有会议时列表为空，不会填演示数据。"))
                    .foregroundStyle(.secondary)
                Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 8) {
                    flagRow("production_clearance", CongressJSON.bool(flags["production_clearance"]) ? "true" : "false")
                    flagRow("live_market", CongressJSON.string(flags["live_market"]))
                    flagRow("native_vid", CongressJSON.bool(flags["native_vid"]) ? "true" : "false")
                    flagRow("auth_class", CongressJSON.string(flags["auth_class"]))
                    flagRow("media_multi_track", CongressJSON.string(flags["media_multi_track"]))
                    flagRow("bridge_cross_system", CongressJSON.string(flags["bridge_cross_system"]))
                    flagRow("phase5_started", CongressJSON.bool(flags["phase5_started"]) ? "true" : "false")
                    flagRow("engine_commit", CongressJSON.string(pin["commit"]))
                    flagRow("store", CongressJSON.string(snap["store_root"]))
                    flagRow("operator", CongressJSON.string(snap["operator_id"]))
                }
                Divider()
                Text(L("生态探测")).font(.headline)
                probeRow("MeetingService", CongressJSON.dict(probes["meeting_service"]))
                probeRow("Formal Prisma", CongressJSON.dict(probes["formal_prisma"]))
                probeRow("VTX", CongressJSON.dict(probes["vtx"]))
                probeRow("VHub", CongressJSON.dict(probes["vhub"]))
                let bridge = CongressJSON.dict(probes["bridge"])
                labeled("Bridge cross_system_execution", CongressJSON.string(bridge["cross_system_execution"]))
                labeled("Bridge simulated_remote", CongressJSON.bool(bridge["simulated_remote"]) ? "true" : "false")
                Divider()
                Text(L("未实现 / 未宣称")).font(.headline)
                ForEach(Array(CongressJSON.array(snap["unimplemented"]).enumerated()), id: \.offset) { _, row in
                    labeled(CongressJSON.string(row["id"]), "\(CongressJSON.string(row["status"]))  \(CongressJSON.string(row["detail"]))")
                }
                Divider()
                Text(L("V-Capture 课堂能力仍保留在侧栏，不因本次原生工作台而删除。Bundle ID 仍为 local.classroomlens.app，用户数据仍在 Application Support/ClassroomLens。"))
                    .foregroundStyle(.secondary)
            }
            .padding(20)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func flagRow(_ key: String, _ value: String) -> some View {
        GridRow {
            Text(key).foregroundStyle(.secondary)
            Text(value.isEmpty ? "—" : value).textSelection(.enabled)
        }
    }
    private func labeled(_ key: String, _ value: String) -> some View {
        HStack(alignment: .top) {
            Text(key).foregroundStyle(.secondary).frame(width: 220, alignment: .leading)
            Text(value.isEmpty ? "—" : value).textSelection(.enabled)
            Spacer()
        }
        .font(.callout)
    }
    private func probeRow(_ title: String, _ row: [String: Any]) -> some View {
        let status = CongressJSON.string(row["status"]).isEmpty ? (CongressJSON.bool(row["ok"]) ? "ok" : "unavailable") : CongressJSON.string(row["status"])
        return labeled(title, "\(status)  \(CongressJSON.string(row["note"]))")
    }
}

struct CongressMeetingPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var mission = ""
    @State private var topicTitle = ""
    @State private var resolution = ""
    @State private var wakeNonce = ""

    var body: some View {
        let congresses = CongressJSON.array(engine.snapshot["congresses"])
        let selected = congresses.first { CongressJSON.string($0["congress_id"]) == engine.selectedCongressID } ?? congresses.first
        HSplitView {
            VStack(alignment: .leading, spacing: 10) {
                Text(L("会议")).font(.headline)
                if congresses.isEmpty {
                    Text(L("尚无会议。创建后才会出现在此列表。")).foregroundStyle(.secondary)
                }
                List(congresses, id: \.congressRowID) { row in
                    Button {
                        let cid = CongressJSON.string(row["congress_id"])
                        engine.selectedCongressID = cid
                        engine.call("select_congress", args: ["congress_id": cid])
                    } label: {
                        VStack(alignment: .leading) {
                            Text(CongressJSON.string(CongressJSON.dict(row["charter"])["mission"]))
                            Text("\(CongressJSON.string(row["lifecycle"])) · \(CongressJSON.string(row["freeze"]))")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                    .buttonStyle(.plain)
                }
                TextField(L("会议使命"), text: $mission)
                Button(L("创建会议")) {
                    engine.call("create_congress", args: ["mission": mission, "template": "single_admin"])
                }
                .disabled(mission.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            .padding(12)
            .frame(minWidth: 260)

            ScrollView {
                if let selected {
                    meetingDetail(selected)
                } else {
                    Text(L("选择或创建一场会议。")).foregroundStyle(.secondary).padding()
                }
            }
        }
    }

    @ViewBuilder private func meetingDetail(_ row: [String: Any]) -> some View {
        let cid = CongressJSON.string(row["congress_id"])
        let charter = CongressJSON.dict(row["charter"])
        VStack(alignment: .leading, spacing: 12) {
            Text(CongressJSON.string(charter["mission"])).font(.title3.weight(.semibold))
            labeled("congress_id", cid)
            labeled("lifecycle", CongressJSON.string(row["lifecycle"]))
            labeled("activity", CongressJSON.string(row["activity"]))
            labeled("freeze", CongressJSON.string(row["freeze"]))
            labeled("session", CongressJSON.string(row["session"]))
            labeled("charter_fp", CongressJSON.string(charter["fingerprint"]))
            labeled("template", CongressJSON.string(charter["template"]))
            labeled("decision_rule", CongressJSON.string(charter["decision_rule"]))
            labeled("disclosure.aurum_vita", CongressJSON.string(CongressJSON.dict(charter["disclosure_rules"])["aurum_vita"]))
            Text(L("宪章扩展 delegated / inherited / constrained_autonomy 仍为关闭。")).font(.caption).foregroundStyle(.secondary)
            HStack {
                Button(L("休眠")) { engine.call("sleep", args: ["congress_id": cid]) }
                Button(L("唤醒")) { engine.call("wake", args: ["congress_id": cid, "event_nonce": wakeNonce.isEmpty ? UUID().uuidString : wakeNonce]) }
                Button(L("冬眠")) { engine.call("hibernate", args: ["congress_id": cid]) }
                Button(L("恢复")) { engine.call("restore", args: ["congress_id": cid]) }
                Button(L("冻结")) { engine.call("freeze", args: ["congress_id": cid]) }
                Button(L("解冻")) { engine.call("thaw", args: ["congress_id": cid, "governance_approved": true]) }
                Button(L("打开会话")) { engine.call("open_session", args: ["congress_id": cid]) }
                Button(L("关闭会话")) { engine.call("close_session", args: ["congress_id": cid]) }
            }
            .controlSize(.small)
            Divider()
            Text(L("成员（身份与权限分列）")).font(.headline)
            ForEach(Array(CongressJSON.array(row["members"]).enumerated()), id: \.offset) { _, member in
                VStack(alignment: .leading, spacing: 2) {
                    Text("\(CongressJSON.string(member["display"])) · \(CongressJSON.string(member["kind"]))")
                    Text("id \(CongressJSON.string(member["entity_id"]))")
                        .font(.caption).foregroundStyle(.secondary)
                    Text("scopes \(CongressJSON.strings(member["scopes"]).joined(separator: ",")) · revoked=\(CongressJSON.bool(member["revoked"]) ? "true" : "false") · identity_is_permission=false")
                        .font(.caption)
                }
                .padding(.vertical, 4)
            }
            Divider()
            TextField(L("议题"), text: $topicTitle)
            TextField(L("决议"), text: $resolution)
            Button(L("记录决议")) {
                engine.call("resolve_topic", args: ["congress_id": cid, "title": topicTitle, "resolution": resolution])
            }
            ForEach(Array(CongressJSON.dict(row["topics"]).keys.sorted()), id: \.self) { tid in
                let topic = CongressJSON.dict(CongressJSON.dict(row["topics"])[tid])
                Text("\(CongressJSON.string(topic["title"])) → \(CongressJSON.string(topic["resolution"]))")
                    .font(.callout)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func labeled(_ key: String, _ value: String) -> some View {
        HStack(alignment: .top) {
            Text(key).foregroundStyle(.secondary).frame(width: 160, alignment: .leading)
            Text(value.isEmpty ? "—" : value).textSelection(.enabled)
            Spacer()
        }
        .font(.callout)
    }
}

private extension Dictionary where Key == String, Value == Any {
    var congressRowID: String { CongressJSON.string(self["congress_id"]) }
}

struct CongressSubjectsPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var display = ""
    @State private var kind = "human"
    @State private var representative = ""
    private let kinds = ["human", "agent", "application", "plugin", "project", "federation_domain"]

    var body: some View {
        let principals = CongressJSON.array(engine.snapshot["principals"])
        let kindStatus = CongressJSON.dict(engine.snapshot["kind_status"])
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Text(L("主体使用 local-ed25519-attest，不是 Native V-ID。字符串不能冒充认证。")).foregroundStyle(.secondary)
                HStack {
                    TextField(L("显示名"), text: $display)
                    Picker(L("种类"), selection: $kind) {
                        ForEach(kinds, id: \.self) { Text($0).tag($0) }
                    }
                    .frame(width: 180)
                    Button(L("注册主体")) {
                        engine.call("register_subject", args: ["kind": kind, "display": display])
                    }
                    .disabled(display.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
                Text(L("种类状态")).font(.headline)
                ForEach(kindStatus.keys.sorted(), id: \.self) { key in
                    Text("\(key): \(CongressJSON.string(kindStatus[key]))").font(.callout)
                }
                Divider()
                if principals.isEmpty {
                    Text(L("尚无已注册主体。")).foregroundStyle(.secondary)
                }
                ForEach(Array(principals.enumerated()), id: \.offset) { _, row in
                    HStack {
                        VStack(alignment: .leading) {
                            Text("\(CongressJSON.string(row["display"])) · \(CongressJSON.string(row["kind"]))")
                            Text(CongressJSON.string(row["entity_id"])).font(.caption).foregroundStyle(.secondary)
                            Text("auth=\(CongressJSON.string(row["auth_class"])) native_vid=\(CongressJSON.bool(row["native_vid"]) ? "true" : "false") scopes=\(CongressJSON.strings(row["scopes"]).joined(separator: ","))")
                                .font(.caption)
                        }
                        Spacer()
                        Button(L("设为操作者")) {
                            engine.call("set_operator", args: ["entity_id": CongressJSON.string(row["entity_id"])])
                        }
                        Button(L("加入当前会议")) {
                            engine.call("join_congress", args: [
                                "congress_id": engine.selectedCongressID,
                                "entity_id": CongressJSON.string(row["entity_id"]),
                            ])
                        }
                        .disabled(engine.selectedCongressID.isEmpty)
                    }
                    .padding(.vertical, 4)
                }
                Divider()
                Text(L("代表权")).font(.headline)
                TextField(L("代表主体 ID"), text: $representative)
                Button(L("授予代表权")) {
                    engine.call("grant_representation", args: [
                        "congress_id": engine.selectedCongressID,
                        "representative_entity_id": representative,
                        "scope": ["speak", "request"],
                        "disclosable": ["public_summary"],
                    ])
                }
                .disabled(engine.selectedCongressID.isEmpty || representative.isEmpty)
                ForEach(Array(CongressJSON.array(engine.snapshot["representations"]).enumerated()), id: \.offset) { _, grant in
                    HStack {
                        Text("\(CongressJSON.string(grant["grant_id"])) → \(CongressJSON.string(grant["representative_entity_id"])) revoked=\(CongressJSON.bool(grant["revoked"]) ? "true" : "false")")
                            .font(.caption)
                        Spacer()
                        Button(L("撤销")) {
                            engine.call("revoke_representation", args: [
                                "congress_id": CongressJSON.string(grant["congress_id"]),
                                "grant_id": CongressJSON.string(grant["grant_id"]),
                            ])
                        }
                    }
                }
                labeledCrossDomain
            }
            .padding(20)
        }
    }

    private var labeledCrossDomain: some View {
        let cross = CongressJSON.dict(engine.snapshot["cross_domain"])
        return Text("cross_domain \(CongressJSON.string(cross["status"])): \(CongressJSON.string(cross["reason"]))")
            .font(.caption)
            .foregroundStyle(.secondary)
    }
}

struct CongressSpectrumPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var fileID = "file_local"
    @State private var container = "local://notes"
    @State private var grantSubject = ""
    @State private var partition = "private"
    @State private var plaintext = ""
    @State private var audience = ""
    @State private var authorized = ""
    @State private var openSubject = ""
    @State private var opened = ""
    @State private var lastEnvelope = ""

    var body: some View {
        let spectrum = CongressJSON.dict(engine.snapshot["spectrum"])
        let files = CongressJSON.dict(spectrum["files"])
        let probes = CongressJSON.dict(CongressJSON.dict(engine.snapshot["probes"])["formal_prisma"])
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Text(L("SPECTRUM 视图来自引擎按主体打开信封的结果。未授权主体不能读到明文。")).foregroundStyle(.secondary)
                Text("formal_prisma=\(CongressJSON.string(probes["status"]))  media_multi_track=PARTIAL")
                    .font(.caption)
                Text(CongressJSON.string(probes["note"])).font(.caption).foregroundStyle(.secondary)
                HStack {
                    TextField("file entity_id", text: $fileID)
                    TextField("container_ref", text: $container)
                    Button(L("登记文件主体")) {
                        engine.call("spectrum_register_file", args: [
                            "entity_id": fileID,
                            "container_ref": container,
                            "owner_entity_id": CongressJSON.string(engine.snapshot["operator_id"]),
                        ])
                    }
                    Button(L("唤醒文件主体")) {
                        engine.call("spectrum_wake_file", args: ["entity_id": fileID])
                    }
                }
                ForEach(files.keys.sorted(), id: \.self) { key in
                    let rec = CongressJSON.dict(files[key])
                    Text("\(key) state=\(CongressJSON.string(rec["state"])) container=\(CongressJSON.string(rec["container_ref"]))")
                        .font(.callout)
                }
                Divider()
                HStack {
                    TextField(L("主体 ID"), text: $grantSubject)
                    TextField("partition", text: $partition)
                    Button(L("授予 READ")) {
                        engine.call("spectrum_set_grant", args: ["subject": grantSubject, "partition": partition, "rights": "READ"])
                    }
                    Button(L("收回授权")) {
                        engine.call("spectrum_clear_grant", args: ["subject": grantSubject, "partition": partition])
                    }
                }
                TextField(L("披露正文"), text: $plaintext)
                TextField(L("audience，逗号分隔"), text: $audience)
                TextField(L("authorized，逗号分隔"), text: $authorized)
                Button(L("选择性披露")) {
                    engine.call("spectrum_disclose", args: [
                        "plaintext": plaintext,
                        "audience_rule": "subjects",
                        "audience": split(audience),
                        "authorized": split(authorized),
                    ]) { result in
                        if case .success(let reply) = result, let payload = reply["result"] as? [String: Any] {
                            lastEnvelope = CongressJSON.string(payload["envelope_id"])
                        }
                    }
                }
                HStack {
                    TextField(L("打开信封的主体"), text: $openSubject)
                    Button(L("按主体打开")) {
                        engine.call("spectrum_open", args: ["envelope_id": lastEnvelope, "subject": openSubject]) { result in
                            switch result {
                            case .success(let reply):
                                if reply["ok"] as? Bool == true, let payload = reply["result"] as? [String: Any] {
                                    opened = CongressJSON.string(payload["plaintext"])
                                } else {
                                    opened = CongressEngineClient.errorText(reply)
                                }
                            case .failure(let error):
                                opened = error.localizedDescription
                            }
                        }
                    }
                    .disabled(lastEnvelope.isEmpty || openSubject.isEmpty)
                }
                if !opened.isEmpty {
                    Text(opened).textSelection(.enabled).padding(8).background(Color(nsColor: .textBackgroundColor))
                }
                ForEach(Array(CongressJSON.array(spectrum["envelopes"]).enumerated()), id: \.offset) { _, env in
                    Text("\(CongressJSON.string(env["envelope_id"])) recipients=\(CongressJSON.strings(env["recipients"]).joined(separator: ",")) denied=\(CongressJSON.strings(env["denied"]).joined(separator: ",")) plaintext_in_snapshot=false")
                        .font(.caption)
                }
                let partial = CongressJSON.dict(spectrum["partial"])
                ForEach(partial.keys.sorted(), id: \.self) { key in
                    Text("\(key): \(CongressJSON.string(partial[key]))").font(.caption).foregroundStyle(.secondary)
                }
            }
            .padding(20)
        }
    }

    private func split(_ raw: String) -> [String] {
        raw.split(separator: ",").map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
    }
}

struct CongressPrometheusPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var goal = ""
    @State private var executor = ""
    @State private var verifier = ""
    @State private var lastDecision = ""
    @State private var lastContract = ""
    @State private var lastArtifact = ""
    @State private var lastVerify = ""

    var body: some View {
        let selected = CongressJSON.array(engine.snapshot["congresses"]).first { CongressJSON.string($0["congress_id"]) == engine.selectedCongressID }
        let promo = CongressJSON.dict(selected?["prometheus"])
        let probes = CongressJSON.dict(engine.snapshot["probes"])
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Text(L("PROMETHEUS 显示本机引擎里的决议、契约、交付与核验。跨系统 Bridge 保持 BLOCKED，本地执行不会被标成跨系统。")).foregroundStyle(.secondary)
                Text("VTX=\(CongressJSON.string(CongressJSON.dict(probes["vtx"])["status"]))  Bridge=\(CongressJSON.string(CongressJSON.dict(probes["bridge"])["cross_system_execution"]))  formal_veritas=false")
                    .font(.caption)
                if engine.selectedCongressID.isEmpty {
                    Text(L("先在会议页选择一场会议。")).foregroundStyle(.secondary)
                }
                TextField(L("决议目标"), text: $goal)
                Button(L("提出决议")) {
                    engine.call("prometheus_propose", args: ["congress_id": engine.selectedCongressID, "goal": goal, "budget_cap": 0]) { result in
                        if case .success(let reply) = result, let payload = reply["result"] as? [String: Any] {
                            lastDecision = CongressJSON.string(payload["decision_id"])
                        }
                    }
                }
                .disabled(engine.selectedCongressID.isEmpty || goal.isEmpty)
                HStack {
                    Button(L("批准决议")) { engine.call("prometheus_approve", args: ["congress_id": engine.selectedCongressID, "decision_id": lastDecision]) }
                        .disabled(lastDecision.isEmpty)
                    TextField(L("执行者 ID"), text: $executor)
                    Button(L("起草契约")) {
                        engine.call("prometheus_draft_contract", args: [
                            "congress_id": engine.selectedCongressID,
                            "decision_id": lastDecision,
                            "executor": executor.isEmpty ? CongressJSON.string(engine.snapshot["operator_id"]) : executor,
                            "task_body": goal.isEmpty ? "deterministic-local" : goal,
                            "resource_limit": 0,
                        ]) { result in
                            if case .success(let reply) = result, let payload = reply["result"] as? [String: Any] {
                                lastContract = CongressJSON.string(payload["contract_id"])
                            }
                        }
                    }
                    .disabled(lastDecision.isEmpty)
                }
                HStack {
                    Button(L("批准契约")) { engine.call("prometheus_approve_contract", args: ["congress_id": engine.selectedCongressID, "contract_id": lastContract]) }
                        .disabled(lastContract.isEmpty)
                    Button(L("本地确定性执行")) {
                        engine.call("prometheus_execute", args: [
                            "congress_id": engine.selectedCongressID,
                            "contract_id": lastContract,
                            "actor": executor.isEmpty ? CongressJSON.string(engine.snapshot["operator_id"]) : executor,
                        ]) { result in
                            if case .success(let reply) = result, let payload = reply["result"] as? [String: Any] {
                                lastArtifact = CongressJSON.string(payload["artifact_id"])
                            }
                        }
                    }
                    .disabled(lastContract.isEmpty)
                    TextField(L("核验者 ID"), text: $verifier)
                    Button(L("独立核验")) {
                        engine.call("prometheus_verify", args: [
                            "congress_id": engine.selectedCongressID,
                            "verifier": verifier,
                            "artifact_id": lastArtifact,
                        ]) { result in
                            if case .success(let reply) = result, let payload = reply["result"] as? [String: Any] {
                                lastVerify = CongressJSON.string(payload["verify_id"])
                            }
                        }
                    }
                    .disabled(lastArtifact.isEmpty || verifier.isEmpty)
                    Button(L("回写会议")) {
                        engine.call("prometheus_writeback", args: [
                            "congress_id": engine.selectedCongressID,
                            "decision_id": lastDecision,
                            "artifact_id": lastArtifact,
                            "verify_id": lastVerify,
                        ])
                    }
                    .disabled(lastVerify.isEmpty)
                }
                labeled("decision", lastDecision)
                labeled("contract", lastContract)
                labeled("artifact", lastArtifact)
                labeled("verify", lastVerify)
                Divider()
                section("decisions", CongressJSON.dict(promo["decisions"]))
                section("contracts", CongressJSON.dict(promo["contracts"]))
                section("artifacts", CongressJSON.dict(promo["artifacts"]))
                section("verifications", CongressJSON.dict(promo["verifications"]))
                let partial = CongressJSON.dict(promo["partial"])
                ForEach(partial.keys.sorted(), id: \.self) { key in
                    Text("\(key): \(CongressJSON.string(partial[key]))").font(.caption).foregroundStyle(.secondary)
                }
            }
            .padding(20)
        }
    }

    private func labeled(_ key: String, _ value: String) -> some View {
        HStack {
            Text(key).foregroundStyle(.secondary).frame(width: 90, alignment: .leading)
            Text(value.isEmpty ? "—" : value).textSelection(.enabled)
            Spacer()
        }
        .font(.caption)
    }

    private func section(_ title: String, _ rows: [String: Any]) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.headline)
            if rows.isEmpty { Text(L("无记录")).foregroundStyle(.secondary).font(.caption) }
            ForEach(rows.keys.sorted(), id: \.self) { key in
                Text("\(key) \(String(describing: rows[key] ?? ""))")
                    .font(.caption)
                    .textSelection(.enabled)
            }
        }
    }
}
