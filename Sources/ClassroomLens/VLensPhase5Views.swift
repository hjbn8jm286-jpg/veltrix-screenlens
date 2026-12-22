import SwiftUI

struct VLensCompositioPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var showCompose = false
    @State private var selectedID = ""
    @State private var mission = ""
    @State private var kind = "task"
    @State private var members = ""
    @State private var representative = ""
    @State private var capability = "review"

    private var composites: [[String: Any]] {
        Array(CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase5"])["composites"]).values.compactMap { $0 as? [String: Any] })
            .sorted { CongressJSON.string($0["composite_id"]) < CongressJSON.string($1["composite_id"]) }
    }

    var body: some View {
        HSplitView {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("COMPOSITIO").font(.title3.weight(.semibold))
                    Spacer()
                    Button(L("组合主体")) { showCompose = true }
                }
                Text(L("成员身份保持独立。声明能力不等于权限并集。"))
                    .font(.caption).foregroundStyle(.secondary)
                if composites.isEmpty {
                    VLensEmptyState(title: L("还没有复合主体"), detail: L("从已注册主体中选择至少两名成员进行组合。空库不会预填演示数据。"), actionTitle: L("组合主体")) { showCompose = true }
                } else {
                    List(composites, id: \.compositeRowID, selection: $selectedID) { row in
                        VStack(alignment: .leading, spacing: 4) {
                            Text(CongressJSON.string(row["mission"])).font(.headline)
                            HStack {
                                VLensStatusPill(text: CongressJSON.string(row["kind"]), tone: .blue)
                                VLensStatusPill(text: CongressJSON.string(row["status"]), tone: vlensTone(for: CongressJSON.string(row["status"])))
                            }
                        }
                        .tag(CongressJSON.string(row["composite_id"]))
                    }
                }
            }
            .padding(16)
            .frame(minWidth: 280)

            inspector
                .padding(16)
        }
        .sheet(isPresented: $showCompose) { composeSheet }
        .onAppear { if selectedID.isEmpty { selectedID = CongressJSON.string(composites.first?["composite_id"]) } }
    }

    private var selected: [String: Any]? {
        composites.first { CongressJSON.string($0["composite_id"]) == selectedID }
    }

    @ViewBuilder private var inspector: some View {
        if let selected {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    Text(CongressJSON.string(selected["mission"])).font(.title2.weight(.semibold))
                    labeled("composite_id", CongressJSON.string(selected["composite_id"]))
                    labeled("representative", CongressJSON.string(selected["representative"]))
                    labeled("budget", "\(CongressJSON.string(selected["budget_spent"])) / \(CongressJSON.string(selected["budget_reserved"]))")
                    labeled("members", CongressJSON.strings(selected["members"]).joined(separator: ", "))
                    labeled("declared", CongressJSON.strings(selected["declared_capabilities"]).joined(separator: ", "))
                    HStack {
                        Button(L("调用 review")) {
                            engine.call("phase5_invoke", args: [
                                "composite_id": CongressJSON.string(selected["composite_id"]),
                                "capability": capability,
                                "owner_grant": true,
                                "cost": 1,
                            ])
                        }
                        Button(L("分离")) {
                            engine.call("phase5_separate", args: [
                                "composite_id": CongressJSON.string(selected["composite_id"]),
                                "settle_budget": true,
                            ])
                        }
                    }
                    VLensCard(title: L("审计")) {
                        VLensAuditTimeline(rows: CongressJSON.array(CongressJSON.dict(engine.snapshot["phase5"])["audit_tail"]))
                    }
                }
            }
        } else {
            Text(L("选择一个复合主体查看治理与预算。")).foregroundStyle(.secondary)
        }
    }

    private var composeSheet: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(L("组合复合主体")).font(.title3.weight(.semibold))
            TextField(L("共同使命"), text: $mission)
            Picker(L("类型"), selection: $kind) {
                ForEach(["temporary", "task", "long_term", "dynamic", "recursive"], id: \.self) { Text($0).tag($0) }
            }
            TextField(L("成员 ID，逗号分隔"), text: $members)
            TextField(L("代表主体 ID"), text: $representative)
            HStack {
                Spacer()
                Button(L("取消")) { showCompose = false }
                Button(L("创建")) {
                    let ids = split(members)
                    engine.call("phase5_compose", args: [
                        "members": ids,
                        "kind": kind,
                        "mission": mission,
                        "representative": representative.isEmpty ? (ids.first ?? "") : representative,
                        "declared_capabilities": ["review"],
                        "member_delegations": Dictionary(uniqueKeysWithValues: ids.map { ($0, ["review"]) }),
                        "budget_reserved": 3,
                    ])
                    showCompose = false
                }
                .disabled(mission.isEmpty || split(members).count < 2)
                .keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(width: 460)
    }

    private func labeled(_ key: String, _ value: String) -> some View {
        HStack(alignment: .top) {
            Text(key).foregroundStyle(.secondary).frame(width: 130, alignment: .leading)
            Text(value.isEmpty ? "—" : value).textSelection(.enabled)
            Spacer()
        }
        .font(.callout)
    }

    private func split(_ raw: String) -> [String] {
        raw.split(separator: ",").map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
    }
}

private extension Dictionary where Key == String, Value == Any {
    var compositeRowID: String { CongressJSON.string(self["composite_id"]) }
    var successionRowID: String { CongressJSON.string(self["case_id"]) }
    var genesisRowID: String { CongressJSON.string(self["case_id"]) }
    var competitionRowID: String { CongressJSON.string(self["competition_id"]) }
}

struct VLensSuccessioPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var show = false
    @State private var source = ""
    @State private var target = ""
    @State private var selected = ""

    private var cases: [[String: Any]] {
        Array(CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase5"])["successions"]).values.compactMap { $0 as? [String: Any] })
    }

    var body: some View {
        HSplitView {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("SUCCESSIO").font(.title3.weight(.semibold))
                    Spacer()
                    Button(L("提出继承")) { show = true }
                }
                Text(L("不复制私钥、凭证、余额或信用。会议身份保持稳定。"))
                    .font(.caption).foregroundStyle(.secondary)
                if cases.isEmpty {
                    VLensEmptyState(title: L("还没有继承案"), detail: L("选择来源主体与目标主体，按条目授权交接。"), actionTitle: L("提出继承")) { show = true }
                } else {
                    List(cases, id: \.successionRowID, selection: $selected) { row in
                        VStack(alignment: .leading) {
                            Text(CongressJSON.string(row["mode"])).font(.headline)
                            Text(CongressJSON.string(row["status"])).font(.caption).foregroundStyle(.secondary)
                        }
                        .tag(CongressJSON.string(row["case_id"]))
                    }
                }
            }
            .padding(16)
            if let row = cases.first(where: { CongressJSON.string($0["case_id"]) == selected }) {
                VStack(alignment: .leading, spacing: 10) {
                    Text(CongressJSON.string(row["case_id"])).font(.title3)
                    Text("\(CongressJSON.strings(row["sources"]).joined(separator: ",")) → \(CongressJSON.strings(row["targets"]).joined(separator: ","))")
                    Text(L("条目：") + CongressJSON.strings(row["items"]).joined(separator: ", "))
                    HStack {
                        Button(L("核验来源")) { advance(row, "provenance") }
                        Button(L("批准")) { advance(row, "approve") }
                        Button(L("切换")) { advance(row, "switch") }
                        Button(L("回滚")) { advance(row, "rollback") }
                    }
                    Spacer()
                }
                .padding(16)
            }
        }
        .sheet(isPresented: $show) {
            VStack(alignment: .leading, spacing: 12) {
                Text(L("提出选择性继承")).font(.title3.weight(.semibold))
                TextField(L("来源主体 ID"), text: $source)
                TextField(L("目标主体 ID"), text: $target)
                HStack {
                    Spacer()
                    Button(L("取消")) { show = false }
                    Button(L("提交")) {
                        engine.call("phase5_succession_propose", args: [
                            "mode": "partial",
                            "sources": [source],
                            "targets": [target],
                            "items": ["mission", "tasks"],
                        ])
                        show = false
                    }
                    .disabled(source.isEmpty || target.isEmpty)
                }
            }
            .padding(20)
            .frame(width: 420)
        }
    }

    private func advance(_ row: [String: Any], _ step: String) {
        engine.call("phase5_succession_advance", args: [
            "case_id": CongressJSON.string(row["case_id"]),
            "step": step,
            "rights_ok": true,
        ])
    }
}

struct VLensGenesisPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var show = false
    @State private var display = ""
    @State private var kind = "agent"
    @State private var selected = ""

    private var cases: [[String: Any]] {
        Array(CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase5"])["geneses"]).values.compactMap { $0 as? [String: Any] })
    }

    var body: some View {
        HSplitView {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("GENESIS").font(.title3.weight(.semibold))
                    Spacer()
                    Button(L("提出创生")) { show = true }
                }
                Text(L("新主体不自动继承成员资格、私钥、记忆、权限或余额。"))
                    .font(.caption).foregroundStyle(.secondary)
                if cases.isEmpty {
                    VLensEmptyState(title: L("还没有创生提案"), detail: L("先选择一场会议，再按宪章提出创生。"), actionTitle: L("提出创生")) { show = true }
                } else {
                    List(cases, id: \.genesisRowID, selection: $selected) { row in
                        VStack(alignment: .leading) {
                            Text(CongressJSON.string(row["display"])).font(.headline)
                            Text("\(CongressJSON.string(row["kind"])) · \(CongressJSON.string(row["status"]))")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        .tag(CongressJSON.string(row["case_id"]))
                    }
                }
            }
            .padding(16)
            if let row = cases.first(where: { CongressJSON.string($0["case_id"]) == selected }) {
                VStack(alignment: .leading, spacing: 10) {
                    labeled("case", CongressJSON.string(row["case_id"]))
                    labeled("relation", CongressJSON.string(row["relation"]))
                    labeled("entity", CongressJSON.string(row["entity_id"]))
                    labeled("certified", CongressJSON.bool(row["capability_certified"]) ? "true" : "false")
                    HStack {
                        Button(L("批准")) { advance(row, "approve") }
                        Button(L("预留预算")) {
                            engine.call("phase5_genesis_advance", args: ["case_id": CongressJSON.string(row["case_id"]), "step": "reserve", "available": 10])
                        }
                        Button(L("登记身份")) { advance(row, "register") }
                    }
                    Spacer()
                }
                .padding(16)
            }
        }
        .sheet(isPresented: $show) {
            VStack(alignment: .leading, spacing: 12) {
                Text(L("会议创生提案")).font(.title3.weight(.semibold))
                TextField(L("显示名"), text: $display)
                Picker(L("种类"), selection: $kind) {
                    ForEach(["agent", "project", "application", "plugin", "file", "congress"], id: \.self) { Text($0).tag($0) }
                }
                HStack {
                    Spacer()
                    Button(L("取消")) { show = false }
                    Button(L("提交")) {
                        engine.call("phase5_genesis_propose", args: [
                            "kind": kind,
                            "display": display,
                            "relation": "delegated",
                            "parent_delegation": ["participate"],
                            "budget_reserved": 1,
                        ])
                        show = false
                    }
                    .disabled(display.isEmpty || engine.selectedCongressID.isEmpty)
                }
            }
            .padding(20)
            .frame(width: 420)
        }
    }

    private func advance(_ row: [String: Any], _ step: String) {
        engine.call("phase5_genesis_advance", args: ["case_id": CongressJSON.string(row["case_id"]), "step": step])
    }

    private func labeled(_ key: String, _ value: String) -> some View {
        HStack {
            Text(key).foregroundStyle(.secondary).frame(width: 90, alignment: .leading)
            Text(value.isEmpty ? "—" : value)
            Spacer()
        }
    }
}

struct VLensCertamenPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var show = false
    @State private var requirement = ""
    @State private var proposal = ""
    @State private var selected = ""

    private var competitions: [[String: Any]] {
        Array(CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase5"])["competitions"]).values.compactMap { $0 as? [String: Any] })
    }

    var body: some View {
        HSplitView {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("CERTAMEN").font(.title3.weight(.semibold))
                    Spacer()
                    Button(L("发布需求")) { show = true }
                }
                Text(L("安全与回归门禁先于评分。允许多个合格方案共存。"))
                    .font(.caption).foregroundStyle(.secondary)
                if competitions.isEmpty {
                    VLensEmptyState(title: L("还没有竞争域"), detail: L("发布需求后，各主体在同一竞争域提交方案。"), actionTitle: L("发布需求")) { show = true }
                } else {
                    List(competitions, id: \.competitionRowID, selection: $selected) { row in
                        VStack(alignment: .leading) {
                            Text(CongressJSON.string(row["requirement"])).font(.headline)
                            Text("\(CongressJSON.string(row["domain_id"])) · \(CongressJSON.string(row["status"]))")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        .tag(CongressJSON.string(row["competition_id"]))
                    }
                }
            }
            .padding(16)
            if let row = competitions.first(where: { CongressJSON.string($0["competition_id"]) == selected }) {
                VStack(alignment: .leading, spacing: 10) {
                    Text(CongressJSON.string(row["requirement"])).font(.title3)
                    labeled("gates", "safety=\(CongressJSON.bool(row["safety_gate_passed"])) regression=\(CongressJSON.bool(row["regression_gate_passed"]))")
                    TextField(L("方案正文"), text: $proposal)
                    HStack {
                        Button(L("提交方案")) {
                            engine.call("phase5_certamen_submit", args: [
                                "competition_id": CongressJSON.string(row["competition_id"]),
                                "body": proposal,
                            ])
                        }
                        .disabled(proposal.isEmpty)
                        Button(L("通过门禁")) {
                            engine.call("phase5_certamen_advance", args: [
                                "competition_id": CongressJSON.string(row["competition_id"]),
                                "step": "gates",
                                "safety_ok": true,
                                "regression_ok": true,
                            ])
                        }
                    }
                    let proposals = CongressJSON.dict(row["proposals"])
                    ForEach(proposals.keys.sorted(), id: \.self) { pid in
                        let item = CongressJSON.dict(proposals[pid])
                        Text("\(pid) score=\(CongressJSON.string(item["score"])) qualified=\(CongressJSON.bool(item["qualified"]) ? "true" : "false")")
                            .font(.caption)
                    }
                    Spacer()
                }
                .padding(16)
            }
        }
        .sheet(isPresented: $show) {
            VStack(alignment: .leading, spacing: 12) {
                Text(L("发布竞争需求")).font(.title3.weight(.semibold))
                TextField(L("需求"), text: $requirement)
                HStack {
                    Spacer()
                    Button(L("取消")) { show = false }
                    Button(L("发布")) {
                        engine.call("phase5_certamen_publish", args: [
                            "requirement": requirement,
                            "domain_id": "dom_local",
                            "budget_reserved": 4,
                        ])
                        show = false
                    }
                    .disabled(requirement.isEmpty)
                }
            }
            .padding(20)
            .frame(width: 420)
        }
    }

    private func labeled(_ key: String, _ value: String) -> some View {
        HStack {
            Text(key).foregroundStyle(.secondary).frame(width: 80, alignment: .leading)
            Text(value)
            Spacer()
        }
    }
}
