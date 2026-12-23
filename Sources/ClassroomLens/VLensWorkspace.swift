import SwiftUI

enum VLensPane: String, CaseIterable, Identifiable, Hashable {
    case overview, congress, subjects, spectrum, prometheus
    case compositio, successio, genesis, certamen
    case cognitio, review, share, services, capture
    var id: String { rawValue }
    var title: String {
        switch self {
        case .overview: return "总览"
        case .congress: return "会议"
        case .subjects: return "主体"
        case .spectrum: return "SPECTRUM"
        case .prometheus: return "PROMETHEUS"
        case .compositio: return "COMPOSITIO 组合"
        case .successio: return "SUCCESSIO 继承"
        case .genesis: return "GENESIS 创生"
        case .certamen: return "CERTAMEN 竞争"
        case .cognitio: return "多元认知"
        case .review: return "决策复审"
        case .share: return "授权共享认知"
        case .services: return "本机服务"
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
        case .compositio: return "square.stack.3d.up"
        case .successio: return "arrow.triangle.branch"
        case .genesis: return "sparkles"
        case .certamen: return "flag.2.crossed"
        case .cognitio: return "brain.head.profile"
        case .review: return "checkmark.seal"
        case .share: return "person.2.badge.gearshape"
        case .services: return "externaldrive.connected.to.line.below"
        case .capture: return "video"
        }
    }
}

struct VLensWorkspace: View {
    @ObservedObject private var engine = CongressEngineClient.shared
    @State private var pane: VLensPane? = .overview
    @AppStorage("classroom.language") private var appLanguage = "zh-Hans"
    @State private var showCongressSheet = false
    @State private var showSubjectSheet = false
    @State private var showPhase5Sheet = false

    var body: some View {
        NavigationSplitView {
            List(selection: $pane) {
                Section(L("工作台")) {
                    ForEach([VLensPane.overview, .congress, .subjects]) { item in
                        Label(L(item.title), systemImage: item.symbol).tag(item)
                    }
                }
                Section(L("治理与视界")) {
                    ForEach([VLensPane.spectrum, .prometheus]) { item in
                        Label(L(item.title), systemImage: item.symbol).tag(item)
                    }
                }
                Section(L("第五阶段演进")) {
                    ForEach([VLensPane.compositio, .successio, .genesis, .certamen]) { item in
                        Label(L(item.title), systemImage: item.symbol).tag(item)
                    }
                }
                Section(L("第六阶段")) {
                    ForEach([VLensPane.cognitio, .review, .share]) { item in
                        Label(L(item.title), systemImage: item.symbol).tag(item)
                    }
                }
                Section(L("本机")) {
                    Label(L(VLensPane.services.title), systemImage: VLensPane.services.symbol).tag(VLensPane.services)
                }
                Section(L("采集")) {
                    Label(L(VLensPane.capture.title), systemImage: VLensPane.capture.symbol).tag(VLensPane.capture)
                }
            }
            .listStyle(.sidebar)
            .navigationSplitViewColumnWidth(min: 210, ideal: 236, max: 280)
            .safeAreaInset(edge: .bottom) {
                VLensSidebarFooter(engine: engine)
                    .padding(12)
            }
        } detail: {
            if pane == .capture {
                DualClassroomView()
            } else {
                congressDetail
            }
        }
        .navigationTitle("V-Lens")
        .onAppear { engine.startIfNeeded() }
        .environment(\.locale, Locale(identifier: appLanguage))
        .sheet(isPresented: $showCongressSheet) { VLensNewCongressSheet(engine: engine, isPresented: $showCongressSheet) }
        .sheet(isPresented: $showSubjectSheet) { VLensNewSubjectSheet(engine: engine, isPresented: $showSubjectSheet) }
        .sheet(isPresented: $showPhase5Sheet) { VLensPhase5LaunchSheet(engine: engine, pane: $pane, isPresented: $showPhase5Sheet) }
    }

    @ViewBuilder private var congressDetail: some View {
        VStack(spacing: 0) {
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("V-Lens").font(.title2.weight(.semibold))
                    Text(L("UNIVERSAL CONGRESS 原生工作台")).foregroundStyle(.secondary)
                }
                Spacer()
                VLensStatusPill(text: engine.engineReady ? L("引擎已连接") : L("引擎未连接"), tone: engine.engineReady ? .green : .orange)
                if engine.busy { ProgressView().controlSize(.small) }
                Button(L("刷新")) { engine.refresh() }
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
            Divider()
            if !engine.lastError.isEmpty {
                Text(engine.lastError)
                    .foregroundStyle(.red)
                    .lineLimit(3)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 20)
                    .padding(.vertical, 8)
            }
            if !engine.engineReady && engine.snapshot.isEmpty {
                ContentUnavailableView(L("引擎未连接"), systemImage: "bolt.slash", description: Text(engine.lastError.isEmpty ? L("正在启动本机 UNIVERSAL CONGRESS 引擎。界面不会填入虚构会议。") : engine.lastError))
            } else {
                switch pane ?? .overview {
                case .overview:
                    CongressOverviewPane(engine: engine, onNewCongress: { showCongressSheet = true }, onNewSubject: { showSubjectSheet = true }, onPhase5: { showPhase5Sheet = true })
                case .congress: CongressMeetingPane(engine: engine, onCreate: { showCongressSheet = true })
                case .subjects: CongressSubjectsPane(engine: engine, onRegister: { showSubjectSheet = true })
                case .spectrum: CongressSpectrumPane(engine: engine)
                case .prometheus: CongressPrometheusPane(engine: engine)
                case .compositio: VLensCompositioPane(engine: engine)
                case .successio: VLensSuccessioPane(engine: engine)
                case .genesis: VLensGenesisPane(engine: engine)
                case .certamen: VLensCertamenPane(engine: engine)
                case .cognitio: VLensCognitioPane(engine: engine)
                case .review: VLensReviewPane(engine: engine)
                case .share: VLensSharePane(engine: engine)
                case .services: MacServicesPane(engine: engine)
                case .capture: EmptyView()
                }
            }
        }
        .background(Color(nsColor: .windowBackgroundColor))
    }
}

private struct VLensSidebarFooter: View {
    @ObservedObject var engine: CongressEngineClient
    var body: some View {
        let flags = CongressJSON.dict(engine.snapshot["flags"])
        VStack(alignment: .leading, spacing: 6) {
            VLensStatusPill(text: engine.engineReady ? L("本机引擎") : L("未连接"), tone: engine.engineReady ? .green : .orange)
            Text("Phase 5 · \(CongressJSON.string(flags["phase5_status"]).isEmpty ? "candidate_local" : CongressJSON.string(flags["phase5_status"]))")
            Text("Phase 6 · \(CongressJSON.string(flags["phase6_status"]).isEmpty ? "candidate_local" : CongressJSON.string(flags["phase6_status"]))")
            Text("production_clearance=false")
            Text("live_market=0 · native_vid=\(CongressJSON.bool(flags["native_vid"]) ? "true" : "false")")
        }
        .font(.caption2)
        .foregroundStyle(.secondary)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct CongressOverviewPane: View {
    @ObservedObject var engine: CongressEngineClient
    var onNewCongress: () -> Void
    var onNewSubject: () -> Void
    var onPhase5: () -> Void
    @State private var showProbes = true

    var body: some View {
        let snap = engine.snapshot
        let flags = CongressJSON.dict(snap["flags"])
        let probes = CongressJSON.dict(snap["probes"])
        let phase5 = CongressJSON.dict(snap["phase5"])
        let congresses = CongressJSON.array(snap["congresses"])
        let principals = CongressJSON.array(snap["principals"])
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                HStack(alignment: .top, spacing: 12) {
                    VLensMetricCard(title: L("进行中的会议"), value: "\(congresses.filter { CongressJSON.string($0["lifecycle"]) == "active" }.count)", footnote: L("来自引擎快照，空库为 0"))
                    VLensMetricCard(title: L("已注册主体"), value: "\(principals.count)", footnote: L("local-ed25519-attest"))
                    VLensMetricCard(title: L("复合主体"), value: "\(CongressJSON.dict(phase5["composites"]).count)", footnote: "COMPOSITIO \(CongressJSON.string(flags["phase5_status"]))")
                    VLensMetricCard(title: L("竞争域"), value: "\(CongressJSON.dict(phase5["competitions"]).count)", footnote: "CERTAMEN \(CongressJSON.string(flags["phase5_status"]))")
                }
                HStack(spacing: 8) {
                    Button(L("新建会议"), action: onNewCongress).buttonStyle(.borderedProminent)
                    Button(L("注册主体"), action: onNewSubject)
                    Button(L("发起第五阶段提案"), action: onPhase5)
                }
                VLensCard(title: L("阶段能力"), subtitle: L("只显示当前引擎与宿主探测结果")) {
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), spacing: 8)], alignment: .leading, spacing: 8) {
                        VLensStatusPill(text: "P0–1 Fundamentum", tone: .green)
                        VLensStatusPill(text: "P2 Persona", tone: .green)
                        VLensStatusPill(text: "P3 SPECTRUM", tone: .green)
                        VLensStatusPill(text: "P4 PROMETHEUS", tone: .green)
                        VLensStatusPill(text: "P5 \(CongressJSON.string(flags["phase5_status"]))", tone: CongressJSON.string(flags["phase5_status"]) == "accepted_local" ? .green : .blue)
                        VLensStatusPill(text: "P6 \(CongressJSON.string(flags["phase6_status"]).isEmpty ? "candidate_local" : CongressJSON.string(flags["phase6_status"]))", tone: CongressJSON.string(flags["phase6_status"]) == "accepted_local" ? .green : .blue)
                    }
                }
                DisclosureGroup(isExpanded: $showProbes) {
                    VStack(alignment: .leading, spacing: 10) {
                        probeLine("MeetingService", CongressJSON.bool(CongressJSON.dict(probes["meeting_service"])["ok"]) ? "ok" : "unavailable")
                        probeLine("Formal Prisma", CongressJSON.string(CongressJSON.dict(probes["formal_prisma"])["status"]))
                        probeLine("Prisma missing", CongressJSON.strings(CongressJSON.dict(probes["formal_prisma"])["missing"]).joined(separator: ", "))
                        probeLine("VHub", CongressJSON.string(CongressJSON.dict(probes["vhub"])["status"]))
                        probeLine("Bridge", CongressJSON.string(CongressJSON.dict(probes["bridge"])["cross_system_execution"]))
                        probeLine("Bridge remote WAN", CongressJSON.string(CongressJSON.dict(probes["bridge"])["remote_wan"]))
                        probeLine("Bridge loopback", CongressJSON.string(CongressJSON.dict(CongressJSON.dict(probes["bridge"])["loopback"])["implementation"]))
                        probeLine("media tracks live", CongressJSON.string(CongressJSON.dict(snap["media_tracks"])["live_count"]))
                        probeLine("native_vid remaining", CongressJSON.string(flags["native_vid_remaining"]))
                        Divider()
                        probeLine("production_clearance", CongressJSON.bool(flags["production_clearance"]) ? "true" : "false")
                        probeLine("live_market", CongressJSON.string(flags["live_market"]))
                        probeLine("native_vid", CongressJSON.bool(flags["native_vid"]) ? "true" : "false")
                        probeLine("Native V-ID", CongressJSON.bool(CongressJSON.dict(probes["native_vid"])["reachable"]) ? "reachable" : "absent")
                        probeLine("media_multi_track", CongressJSON.string(flags["media_multi_track"]))
                        probeLine("LiveKit sync events", CongressJSON.string(CongressJSON.dict(snap["media_tracks"])["livekit_events"]))
                        probeLine("bridge_cross_system", CongressJSON.string(flags["bridge_cross_system"]))
                        probeLine("media remaining", CongressJSON.string(flags["media_multi_track"]) == "LOCAL_READY" ? "live local multi-track room verified" : CongressJSON.string(CongressJSON.dict(snap["media_tracks"])["remaining_gap"]))
                        probeLine("Bridge peer", CongressJSON.bool(CongressJSON.dict(CongressJSON.dict(probes["bridge"])["peer_transport"])["connected"]) ? "connected" : "absent")
                        probeLine("engine_commit", CongressJSON.string(CongressJSON.dict(flags["engine_pin"])["commit"]))
                    }
                    .padding(.top, 8)
                } label: {
                    Text(L("生态探测与诚实标志")).font(.headline)
                }
                .padding(16)
                .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12, style: .continuous))

                if congresses.isEmpty && principals.isEmpty {
                    VLensEmptyState(title: L("工作台还是空的"), detail: L("没有会议或主体时不会填入演示数据。先注册一名本机主体，再创建会议。"), actionTitle: L("注册主体"), action: onNewSubject)
                        .frame(minHeight: 220)
                }
            }
            .padding(20)
        }
    }

    private func probeLine(_ title: String, _ status: String) -> some View {
        HStack {
            Text(title).frame(width: 180, alignment: .leading)
            VLensStatusPill(text: status.isEmpty ? "—" : status, tone: vlensTone(for: status))
            Spacer()
        }
    }
}

struct VLensNewCongressSheet: View {
    @ObservedObject var engine: CongressEngineClient
    @Binding var isPresented: Bool
    @State private var mission = ""
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(L("新建会议")).font(.title3.weight(.semibold))
            TextField(L("会议使命"), text: $mission)
            HStack {
                Spacer()
                Button(L("取消")) { isPresented = false }
                Button(L("创建")) {
                    engine.call("create_congress", args: ["mission": mission, "template": "single_admin"])
                    isPresented = false
                }
                .disabled(mission.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                .keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(width: 420)
    }
}

struct VLensNewSubjectSheet: View {
    @ObservedObject var engine: CongressEngineClient
    @Binding var isPresented: Bool
    @State private var display = ""
    @State private var kind = "human"
    @State private var isolation = ""
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(L("注册主体")).font(.title3.weight(.semibold))
            TextField(L("显示名"), text: $display)
            Picker(L("种类"), selection: $kind) {
                ForEach(["human", "agent", "application", "plugin", "project"], id: \.self) { Text($0).tag($0) }
            }
            Picker(L("隔离分类"), selection: $isolation) {
                Text(L("普通 ordinary")).tag("")
                Text("aurum_vita").tag("aurum_vita")
            }
            Text(L("认证类别是 local-ed25519-attest，不是 Native V-ID。AURUM VITA 隔离以 isolation=aurum_vita 标记为准，不依赖显示名。"))
                .font(.caption).foregroundStyle(.secondary)
            HStack {
                Spacer()
                Button(L("取消")) { isPresented = false }
                Button(L("注册")) {
                    engine.call("register_subject", args: ["kind": kind, "display": display, "isolation": isolation])
                    isPresented = false
                }
                .disabled(display.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(20)
        .frame(width: 460)
    }
}

struct VLensPhase5LaunchSheet: View {
    @ObservedObject var engine: CongressEngineClient
    @Binding var pane: VLensPane?
    @Binding var isPresented: Bool
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(L("第五阶段提案")).font(.title3.weight(.semibold))
            Text(L("选择要进入的本地候选能力。不会预填演示记录。"))
                .foregroundStyle(.secondary)
            Button("COMPOSITIO") { pane = .compositio; isPresented = false }
            Button("SUCCESSIO") { pane = .successio; isPresented = false }
            Button("GENESIS") { pane = .genesis; isPresented = false }
            Button("CERTAMEN") { pane = .certamen; isPresented = false }
            HStack { Spacer(); Button(L("关闭")) { isPresented = false } }
        }
        .padding(20)
        .frame(width: 360)
    }
}

// Remaining Phase 0–4 panes stay operational; layout is master-detail / cards.
struct CongressMeetingPane: View {
    @ObservedObject var engine: CongressEngineClient
    var onCreate: () -> Void
    @State private var topicTitle = ""
    @State private var resolution = ""

    var body: some View {
        let congresses = CongressJSON.array(engine.snapshot["congresses"])
        let selected = congresses.first { CongressJSON.string($0["congress_id"]) == engine.selectedCongressID } ?? congresses.first
        HSplitView {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text(L("会议")).font(.title3.weight(.semibold))
                    Spacer()
                    Button(L("新建会议"), action: onCreate)
                }
                if congresses.isEmpty {
                    VLensEmptyState(title: L("还没有会议"), detail: L("创建后才会出现在此列表。"), actionTitle: L("新建会议"), action: onCreate)
                } else {
                    List(congresses, id: \.congressRowID) { row in
                        Button {
                            let cid = CongressJSON.string(row["congress_id"])
                            engine.selectedCongressID = cid
                            engine.call("select_congress", args: ["congress_id": cid])
                        } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(CongressJSON.string(CongressJSON.dict(row["charter"])["mission"])).font(.headline)
                                HStack {
                                    VLensStatusPill(text: CongressJSON.string(row["lifecycle"]), tone: vlensTone(for: CongressJSON.string(row["lifecycle"])))
                                    VLensStatusPill(text: CongressJSON.string(row["freeze"]), tone: CongressJSON.string(row["freeze"]) == "frozen" ? .orange : .green)
                                }
                            }
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            .padding(16)
            .frame(minWidth: 280)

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
            Text(CongressJSON.string(charter["mission"])).font(.title2.weight(.semibold))
            labeled("congress_id", cid)
            labeled("lifecycle", CongressJSON.string(row["lifecycle"]))
            labeled("activity", CongressJSON.string(row["activity"]))
            labeled("freeze", CongressJSON.string(row["freeze"]))
            labeled("charter_fp", CongressJSON.string(charter["fingerprint"]))
            HStack {
                Button(L("休眠")) { engine.call("sleep", args: ["congress_id": cid]) }
                Button(L("唤醒")) { engine.call("wake", args: ["congress_id": cid, "event_nonce": UUID().uuidString]) }
                Button(L("冬眠")) { engine.call("hibernate", args: ["congress_id": cid]) }
                Button(L("恢复")) { engine.call("restore", args: ["congress_id": cid]) }
                Button(L("冻结")) { engine.call("freeze", args: ["congress_id": cid]) }
                Button(L("解冻")) { engine.call("thaw", args: ["congress_id": cid, "governance_approved": true]) }
            }
            .controlSize(.small)
            VLensCard(title: L("成员（身份与权限分列）")) {
                ForEach(Array(CongressJSON.array(row["members"]).enumerated()), id: \.offset) { _, member in
                    VStack(alignment: .leading, spacing: 2) {
                        Text("\(CongressJSON.string(member["display"])) · \(CongressJSON.string(member["kind"]))")
                        Text("scopes \(CongressJSON.strings(member["scopes"]).joined(separator: ",")) · identity_is_permission=false")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            TextField(L("议题"), text: $topicTitle)
            TextField(L("决议"), text: $resolution)
            Button(L("记录决议")) {
                engine.call("resolve_topic", args: ["congress_id": cid, "title": topicTitle, "resolution": resolution])
            }
            VLensCard(title: L("审计")) {
                VLensAuditTimeline(rows: CongressJSON.array(row["evidence_tail"]))
            }
            OperaHandoffCard(engine: engine)
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func labeled(_ key: String, _ value: String) -> some View {
        HStack(alignment: .top) {
            Text(key).foregroundStyle(.secondary).frame(width: 120, alignment: .leading)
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
    var onRegister: () -> Void
    @State private var representative = ""

    var body: some View {
        let principals = CongressJSON.array(engine.snapshot["principals"])
        HSplitView {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text(L("主体")).font(.title3.weight(.semibold))
                    Spacer()
                    Button(L("注册主体"), action: onRegister)
                }
                Text(L("身份与权限分开。字符串不能冒充 V-ID。未标记 isolation=aurum_vita 的普通主体不会被硬隔离。")).font(.caption).foregroundStyle(.secondary)
                if principals.isEmpty {
                    VLensEmptyState(title: L("还没有主体"), detail: L("注册后才会出现在此列表。"), actionTitle: L("注册主体"), action: onRegister)
                } else {
                    List(principals, id: \.principalRowID) { row in
                        VStack(alignment: .leading, spacing: 4) {
                            Text("\(CongressJSON.string(row["display"])) · \(CongressJSON.string(row["kind"]))").font(.headline)
                            Text(CongressJSON.string(row["entity_id"])).font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
            }
            .padding(16)
            .frame(minWidth: 280)

            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(Array(principals.enumerated()), id: \.offset) { _, row in
                        VLensCard(title: CongressJSON.string(row["display"]), subtitle: CongressJSON.string(row["kind"])) {
                            Text(CongressJSON.string(row["entity_id"])).font(.caption).textSelection(.enabled)
                            Text("auth=\(CongressJSON.string(row["auth_class"])) native_vid=false isolation=\(CongressJSON.string(row["isolation"]).isEmpty ? "ordinary" : CongressJSON.string(row["isolation"]))")
                                .font(.caption).foregroundStyle(.secondary)
                            passportLines(for: CongressJSON.string(row["entity_id"]))
                            HStack {
                                Button(L("设为操作者")) { engine.call("set_operator", args: ["entity_id": CongressJSON.string(row["entity_id"])]) }
                                Button(L("标记 AURUM 隔离")) {
                                    engine.call("classify_isolation", args: [
                                        "entity_id": CongressJSON.string(row["entity_id"]),
                                        "isolation": "aurum_vita",
                                    ])
                                }
                                Button(L("签发本机护照")) {
                                    engine.call("issue_passport", args: [
                                        "entity_id": CongressJSON.string(row["entity_id"]),
                                        "audience": "local",
                                    ])
                                }
                                Button(L("撤销本机护照")) {
                                    if let passport = latestPassport(for: CongressJSON.string(row["entity_id"])) {
                                        engine.call("revoke_passport", args: ["passport_id": CongressJSON.string(passport["passport_id"])])
                                    }
                                }
                                .disabled(latestPassport(for: CongressJSON.string(row["entity_id"])) == nil || CongressJSON.bool(latestPassport(for: CongressJSON.string(row["entity_id"]))?["revoked"]))
                                Button(L("加入当前会议")) {
                                    engine.call("join_congress", args: ["congress_id": engine.selectedCongressID, "entity_id": CongressJSON.string(row["entity_id"])])
                                }
                                .disabled(engine.selectedCongressID.isEmpty)
                            }
                        }
                    }
                    VLensCard(title: L("代表权")) {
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
                    }
                }
                .padding(16)
            }
        }
    }

    private func latestPassport(for entityID: String) -> [String: Any]? {
        let rows = CongressJSON.dict(CongressJSON.dict(engine.snapshot["passports"])["passports"])
        let matches = rows.values.compactMap { $0 as? [String: Any] }.filter { CongressJSON.string($0["entity_id"]) == entityID }
        return matches.max { lhs, rhs in
            (lhs["issued_at"] as? Double ?? 0) < (rhs["issued_at"] as? Double ?? 0)
        }
    }

    @ViewBuilder
    private func passportLines(for entityID: String) -> some View {
        if let passport = latestPassport(for: entityID) {
            Text("passport=\(CongressJSON.string(passport["passport_id"]))")
                .font(.caption).textSelection(.enabled)
            Text("attest=local-ed25519-attest state=\(CongressJSON.bool(passport["revoked"]) ? "revoked" : "valid")")
                .font(.caption).foregroundStyle(.secondary)
        } else {
            Text(L("尚未签发本机护照")).font(.caption).foregroundStyle(.secondary)
        }
    }
}

private extension Dictionary where Key == String, Value == Any {
    var principalRowID: String { CongressJSON.string(self["entity_id"]) }
}

struct CongressSpectrumPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var fileID = ""
    @State private var container = ""
    @State private var grantSubject = ""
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
        HSplitView {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    Text("SPECTRUM").font(.title3.weight(.semibold))
                    VLensStatusPill(text: "formal_prisma \(CongressJSON.string(probes["status"]))", tone: vlensTone(for: CongressJSON.string(probes["status"])))
                    TextField("file entity_id", text: $fileID)
                    TextField("container_ref", text: $container)
                    Button(L("登记文件主体")) {
                        engine.call("spectrum_register_file", args: [
                            "entity_id": fileID,
                            "container_ref": container,
                            "owner_entity_id": CongressJSON.string(engine.snapshot["operator_id"]),
                        ])
                    }
                    .disabled(fileID.isEmpty || container.isEmpty)
                    if files.isEmpty {
                        Text(L("还没有文件主体。")).foregroundStyle(.secondary)
                    }
                    ForEach(files.keys.sorted(), id: \.self) { key in
                        let rec = CongressJSON.dict(files[key])
                        Text("\(key) · \(CongressJSON.string(rec["state"]))").font(.callout)
                    }
                }
                .padding(16)
            }
            .frame(minWidth: 280)

            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    VLensCard(title: L("授权与披露")) {
                        TextField(L("主体 ID"), text: $grantSubject)
                        Button(L("授予 READ")) { engine.call("spectrum_set_grant", args: ["subject": grantSubject, "partition": "private", "rights": "READ"]) }
                        TextField(L("披露正文"), text: $plaintext)
                        TextField(L("audience"), text: $audience)
                        TextField(L("authorized"), text: $authorized)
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
                        if !opened.isEmpty { Text(opened).textSelection(.enabled) }
                    }
                }
                .padding(16)
            }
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
        HSplitView {
            VStack(alignment: .leading, spacing: 12) {
                Text("PROMETHEUS").font(.title3.weight(.semibold))
                Text(L("本地执行不会被标成跨系统。")).font(.caption).foregroundStyle(.secondary)
                if engine.selectedCongressID.isEmpty {
                    VLensEmptyState(title: L("先选择会议"), detail: L("PROMETHEUS 记录挂在当前会议上。"), actionTitle: L("刷新")) { engine.refresh() }
                } else {
                    TextField(L("决议目标"), text: $goal)
                    Button(L("提出决议")) {
                        engine.call("prometheus_propose", args: ["congress_id": engine.selectedCongressID, "goal": goal, "budget_cap": 0]) { result in
                            if case .success(let reply) = result, let payload = reply["result"] as? [String: Any] {
                                lastDecision = CongressJSON.string(payload["decision_id"])
                            }
                        }
                    }
                    .disabled(goal.isEmpty)
                    Button(L("批准决议")) { engine.call("prometheus_approve", args: ["congress_id": engine.selectedCongressID, "decision_id": lastDecision]) }
                        .disabled(lastDecision.isEmpty)
                    TextField(L("执行者 ID"), text: $executor)
                    Button(L("起草并执行本地交付")) {
                        engine.call("prometheus_draft_contract", args: [
                            "congress_id": engine.selectedCongressID,
                            "decision_id": lastDecision,
                            "executor": executor.isEmpty ? CongressJSON.string(engine.snapshot["operator_id"]) : executor,
                            "task_body": goal.isEmpty ? "deterministic-local" : goal,
                            "resource_limit": 0,
                        ]) { result in
                            if case .success(let reply) = result, let payload = reply["result"] as? [String: Any] {
                                lastContract = CongressJSON.string(payload["contract_id"])
                                engine.call("prometheus_approve_contract", args: ["congress_id": engine.selectedCongressID, "contract_id": lastContract]) { _ in
                                    engine.call("prometheus_execute", args: [
                                        "congress_id": engine.selectedCongressID,
                                        "contract_id": lastContract,
                                        "actor": executor.isEmpty ? CongressJSON.string(engine.snapshot["operator_id"]) : executor,
                                    ]) { exec in
                                        if case .success(let er) = exec, let payload = er["result"] as? [String: Any] {
                                            lastArtifact = CongressJSON.string(payload["artifact_id"])
                                        }
                                    }
                                }
                            }
                        }
                    }
                    .disabled(lastDecision.isEmpty)
                    TextField(L("核验者 ID"), text: $verifier)
                    Button(L("独立核验并回写")) {
                        engine.call("prometheus_verify", args: [
                            "congress_id": engine.selectedCongressID,
                            "verifier": verifier,
                            "artifact_id": lastArtifact,
                        ]) { result in
                            if case .success(let reply) = result, let payload = reply["result"] as? [String: Any] {
                                lastVerify = CongressJSON.string(payload["verify_id"])
                                engine.call("prometheus_writeback", args: [
                                    "congress_id": engine.selectedCongressID,
                                    "decision_id": lastDecision,
                                    "artifact_id": lastArtifact,
                                    "verify_id": lastVerify,
                                ])
                            }
                        }
                    }
                    .disabled(lastArtifact.isEmpty || verifier.isEmpty)
                }
                Spacer()
            }
            .padding(16)
            .frame(minWidth: 320)

            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    section("decisions", CongressJSON.dict(promo["decisions"]))
                    section("contracts", CongressJSON.dict(promo["contracts"]))
                    section("artifacts", CongressJSON.dict(promo["artifacts"]))
                    section("verifications", CongressJSON.dict(promo["verifications"]))
                }
                .padding(16)
            }
        }
    }

    private func section(_ title: String, _ rows: [String: Any]) -> some View {
        VLensCard(title: title) {
            if rows.isEmpty { Text(L("无记录")).foregroundStyle(.secondary).font(.caption) }
            ForEach(rows.keys.sorted(), id: \.self) { key in
                Text(key).font(.caption).textSelection(.enabled)
            }
        }
    }
}
