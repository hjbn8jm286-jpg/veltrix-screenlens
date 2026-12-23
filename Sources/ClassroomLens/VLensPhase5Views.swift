import SwiftUI

private let vlensInheritableItems = ["content", "mission", "tasks", "governance", "data_access", "tech_license", "contract_obligations", "resource_rights"]
private let vlensCapabilityChoices = ["review", "speak", "task", "write"]

struct VLensCompositioPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var showCompose = false
    @State private var selectedID = ""
    @State private var mission = ""
    @State private var kind = "task"
    @State private var selectedMembers: Set<String> = []
    @State private var representative = ""
    @State private var declared: Set<String> = []
    @State private var delegations: [String: Set<String>] = [:]
    @State private var budgetReserved = ""
    @State private var invokeCapability = "review"
    @State private var invokeActor = ""
    @State private var ownerGrant = false
    @State private var domainAllows = false
    @State private var runtimeAllows = false
    @State private var invokeCost = "0"
    @State private var grantProvider = ""
    @State private var grantConsumer = ""
    @State private var grantCapability = "review"
    @State private var revokeGrantID = ""
    @State private var settleBudget = false
    @State private var taskID = ""
    @State private var obligation = ""

    private var principals: [[String: Any]] { CongressJSON.array(engine.snapshot["principals"]) }
    private var composites: [[String: Any]] {
        Array(CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase5"])["composites"]).values.compactMap { $0 as? [String: Any] })
            .sorted { CongressJSON.string($0["composite_id"]) < CongressJSON.string($1["composite_id"]) }
    }

    var body: some View {
        VLensPhase5Split {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("COMPOSITIO").font(.title3.weight(.semibold))
                    Spacer()
                    Button(L("组合主体")) { showCompose = true }
                }
                Text(L("成员身份保持独立。声明能力不等于权限并集。委托、所有者授予和预算结算必须由用户显式选择。"))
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
        } right: {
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
                    labeled("delegations", delegationSummary(selected["member_delegations"]))
                    VLensCard(title: L("显式能力授予")) {
                        Picker(L("授予方"), selection: $grantProvider) {
                            Text(L("选择授予方")).tag("")
                            ForEach(CongressJSON.strings(selected["members"]), id: \.self) { Text($0).tag($0) }
                        }
                        Picker(L("接受方"), selection: $grantConsumer) {
                            Text(L("选择接受方")).tag("")
                            ForEach(CongressJSON.strings(selected["members"]), id: \.self) { Text($0).tag($0) }
                        }
                        Picker(L("授予能力"), selection: $grantCapability) {
                            ForEach(CongressJSON.strings(selected["declared_capabilities"]), id: \.self) { Text($0).tag($0) }
                        }
                        Button(L("写入能力授予")) {
                            engine.call("phase5_grant_capability", args: [
                                "provider": grantProvider,
                                "consumer": grantConsumer,
                                "capability": grantCapability,
                            ])
                        }
                        .disabled(grantProvider.isEmpty || grantConsumer.isEmpty || grantProvider == grantConsumer)
                        let grants = CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase5"])["capability_grants"])
                        ForEach(grants.keys.sorted(), id: \.self) { grantID in
                            let row = CongressJSON.dict(grants[grantID])
                            Text(grantID + " · " + CongressJSON.string(row["capability"]) + " · revoked=" + (CongressJSON.bool(row["revoked"]) ? "true" : "false"))
                                .font(.caption)
                        }
                        TextField(L("要撤销的授予 ID"), text: $revokeGrantID)
                        Button(L("撤销能力授予")) {
                            engine.call("phase5_revoke_capability", args: ["grant_id": revokeGrantID])
                        }
                        .disabled(revokeGrantID.isEmpty)
                    }
                    VLensCard(title: L("调用能力")) {
                        Picker(L("调用主体"), selection: $invokeActor) {
                            Text(L("选择成员或代表")).tag("")
                            ForEach(CongressJSON.strings(selected["members"]), id: \.self) { Text($0).tag($0) }
                        }
                        Picker(L("能力"), selection: $invokeCapability) {
                            ForEach(CongressJSON.strings(selected["declared_capabilities"]), id: \.self) { Text($0).tag($0) }
                        }
                        Toggle(L("资源所有者明确授予 owner_grant"), isOn: $ownerGrant)
                        Toggle(L("域约束允许 domain_allows"), isOn: $domainAllows)
                        Toggle(L("运行时约束允许 runtime_allows"), isOn: $runtimeAllows)
                        TextField(L("本次消耗"), text: $invokeCost)
                        Button(L("按显式授予调用")) {
                            engine.call("phase5_invoke", args: [
                                "composite_id": CongressJSON.string(selected["composite_id"]),
                                "actor": invokeActor,
                                "capability": invokeCapability,
                                "owner_grant": ownerGrant,
                                "domain_allows": domainAllows,
                                "runtime_allows": runtimeAllows,
                                "cost": Int(invokeCost) ?? 0,
                            ])
                        }
                        .disabled(invokeActor.isEmpty)
                    }
                    VLensCard(title: L("分离阻断")) {
                        let blockers = CongressJSON.array(selected["separation_blockers"])
                        if blockers.isEmpty {
                            Text(L("当前快照没有列出阻断项。")).foregroundStyle(.secondary)
                        } else {
                            ForEach(Array(blockers.enumerated()), id: \.offset) { _, row in
                                Text("\(CongressJSON.string(row["code"])): \(blockerDetail(row))")
                                    .font(.callout)
                            }
                        }
                        TextField(L("未完成任务 ID"), text: $taskID)
                        HStack {
                            Button(L("记录未完成任务")) {
                                engine.call("phase5_composite_task", args: [
                                    "composite_id": CongressJSON.string(selected["composite_id"]),
                                    "task_id": taskID,
                                    "action": "add",
                                ])
                            }
                            .disabled(taskID.isEmpty)
                            Button(L("完成任务")) {
                                engine.call("phase5_composite_task", args: [
                                    "composite_id": CongressJSON.string(selected["composite_id"]),
                                    "task_id": taskID,
                                    "action": "complete",
                                ])
                            }
                            .disabled(taskID.isEmpty)
                        }
                        TextField(L("未结合同义务"), text: $obligation)
                        Button(L("记录义务")) {
                            engine.call("phase5_composite_obligation", args: [
                                "composite_id": CongressJSON.string(selected["composite_id"]),
                                "obligation": obligation,
                            ])
                        }
                        .disabled(obligation.isEmpty)
                        Toggle(L("明确结算剩余预算 settle_budget"), isOn: $settleBudget)
                        Button(L("尝试分离")) {
                            engine.call("phase5_separate", args: [
                                "composite_id": CongressJSON.string(selected["composite_id"]),
                                "settle_budget": settleBudget,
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
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Text(L("组合复合主体")).font(.title3.weight(.semibold))
                TextField(L("共同使命"), text: $mission)
                Picker(L("类型"), selection: $kind) {
                    ForEach(["temporary", "task", "long_term", "dynamic", "recursive"], id: \.self) { Text($0).tag($0) }
                }
                Text(L("成员")).font(.headline)
                ForEach(principals, id: \.principalPickID) { row in
                    let eid = CongressJSON.string(row["entity_id"])
                    Toggle("\(CongressJSON.string(row["display"])) · \(eid)", isOn: memberBinding(eid))
                }
                Picker(L("代表主体"), selection: $representative) {
                    Text(L("选择代表")).tag("")
                    ForEach(Array(selectedMembers).sorted(), id: \.self) { Text($0).tag($0) }
                }
                Text(L("声明能力")).font(.headline)
                ForEach(vlensCapabilityChoices, id: \.self) { cap in
                    Toggle(cap, isOn: setBinding($declared, cap))
                }
                Text(L("各成员委托，不会自动填 review")).font(.headline)
                ForEach(Array(selectedMembers).sorted(), id: \.self) { member in
                    VStack(alignment: .leading) {
                        Text(member).font(.caption).foregroundStyle(.secondary)
                        ForEach(vlensCapabilityChoices, id: \.self) { cap in
                            Toggle(cap, isOn: delegationBinding(member, cap))
                        }
                    }
                }
                TextField(L("预留预算"), text: $budgetReserved)
                HStack {
                    Spacer()
                    Button(L("取消")) { showCompose = false }
                    Button(L("创建")) {
                        let ids = Array(selectedMembers).sorted()
                        var memberDelegations: [String: [String]] = [:]
                        for id in ids {
                            memberDelegations[id] = Array(delegations[id] ?? []).sorted()
                        }
                        engine.call("phase5_compose", args: [
                            "members": ids,
                            "kind": kind,
                            "mission": mission,
                            "representative": representative,
                            "declared_capabilities": Array(declared).sorted(),
                            "member_delegations": memberDelegations,
                            "budget_reserved": Int(budgetReserved) ?? 0,
                        ])
                        showCompose = false
                    }
                    .disabled(mission.isEmpty || selectedMembers.count < 2 || representative.isEmpty || declared.isEmpty || budgetReserved.isEmpty)
                    .keyboardShortcut(.defaultAction)
                }
            }
            .padding(20)
        }
        .frame(width: 520, height: 640)
    }

    private func memberBinding(_ eid: String) -> Binding<Bool> {
        Binding(
            get: { selectedMembers.contains(eid) },
            set: { on in
                if on { selectedMembers.insert(eid) } else { selectedMembers.remove(eid) }
            }
        )
    }

    private func setBinding(_ set: Binding<Set<String>>, _ value: String) -> Binding<Bool> {
        Binding(
            get: { set.wrappedValue.contains(value) },
            set: { on in
                if on { set.wrappedValue.insert(value) } else { set.wrappedValue.remove(value) }
            }
        )
    }

    private func delegationBinding(_ member: String, _ cap: String) -> Binding<Bool> {
        Binding(
            get: { delegations[member, default: []].contains(cap) },
            set: { on in
                var current = delegations[member, default: []]
                if on { current.insert(cap) } else { current.remove(cap) }
                delegations[member] = current
            }
        )
    }

    private func labeled(_ key: String, _ value: String) -> some View {
        HStack(alignment: .top) {
            Text(key).foregroundStyle(.secondary).frame(width: 130, alignment: .leading)
            Text(value.isEmpty ? "—" : value).textSelection(.enabled)
            Spacer()
        }
        .font(.callout)
    }

    private func delegationSummary(_ value: Any?) -> String {
        let dict = CongressJSON.dict(value)
        return dict.keys.sorted().map { "\($0)=\(CongressJSON.strings(dict[$0]).joined(separator: "/"))" }.joined(separator: "; ")
    }

    private func blockerDetail(_ row: [String: Any]) -> String {
        if let list = row["detail"] as? [String] { return list.joined(separator: ", ") }
        return CongressJSON.string(row["detail"])
    }
}

private extension Dictionary where Key == String, Value == Any {
    var compositeRowID: String { CongressJSON.string(self["composite_id"]) }
    var successionRowID: String { CongressJSON.string(self["case_id"]) }
    var genesisRowID: String { CongressJSON.string(self["case_id"]) }
    var competitionRowID: String { CongressJSON.string(self["competition_id"]) }
    var principalPickID: String { CongressJSON.string(self["entity_id"]) }
}

struct VLensSuccessioPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var show = false
    @State private var mode = "partial"
    @State private var selectedSources: Set<String> = []
    @State private var selectedTargets: Set<String> = []
    @State private var selectedItems: Set<String> = []
    @State private var selected = ""
    @State private var rightsOK = false
    @State private var conflict = false
    @State private var acceptActor = ""
    @State private var verifier = ""
    @State private var payloadText = ""

    private var principals: [[String: Any]] { CongressJSON.array(engine.snapshot["principals"]) }
    private var cases: [[String: Any]] {
        Array(CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase5"])["successions"]).values.compactMap { $0 as? [String: Any] })
    }

    var body: some View {
        VLensPhase5Split {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("SUCCESSIO").font(.title3.weight(.semibold))
                    Spacer()
                    Button(L("提出继承")) { show = true }
                }
                Text(L("不复制私钥、凭证、余额或信用。会议身份保持稳定。权利核验必须由用户显式给出。"))
                    .font(.caption).foregroundStyle(.secondary)
                if cases.isEmpty {
                    VLensEmptyState(title: L("还没有继承案"), detail: L("选择模式、来源、目标和授权条目后提出。"), actionTitle: L("提出继承")) { show = true }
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
            .frame(minWidth: 280)
        } right: {
            if let row = cases.first(where: { CongressJSON.string($0["case_id"]) == selected }) {
                successionInspector(row)
                    .frame(minWidth: 420)
            } else {
                Text(L("选择一个继承案")).foregroundStyle(.secondary).padding(16)
            }
        }
        .sheet(isPresented: $show) { proposeSheet }
    }

    private func successionInspector(_ row: [String: Any]) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                Text(CongressJSON.string(row["case_id"])).font(.title3)
                labeled("status", CongressJSON.string(row["status"]))
                labeled("mode", CongressJSON.string(row["mode"]))
                Text("\(CongressJSON.strings(row["sources"]).joined(separator: ",")) → \(CongressJSON.strings(row["targets"]).joined(separator: ","))")
                labeled("items", CongressJSON.strings(row["items"]).joined(separator: ", "))
                labeled("acceptances", CongressJSON.strings(row["acceptances"]).joined(separator: ", "))
                labeled("verified", CongressJSON.bool(row["verified"]) ? "true" : "false")
                let blockers = CongressJSON.strings(row["blockers"])
                if !blockers.isEmpty {
                    VLensCard(title: L("当前阻断")) {
                        ForEach(blockers, id: \.self) { Text($0).font(.callout) }
                    }
                }
                VLensCard(title: L("来源与权利核验")) {
                    Toggle(L("权利核验通过 rights_ok"), isOn: $rightsOK)
                    Toggle(L("存在冲突 conflict"), isOn: $conflict)
                    Button(L("提交核验决定")) {
                        engine.call("phase5_succession_advance", args: [
                            "case_id": CongressJSON.string(row["case_id"]),
                            "step": "provenance",
                            "rights_ok": rightsOK,
                            "conflict": conflict,
                        ])
                    }
                }
                Button(L("批准")) { advance(row, "approve") }
                VLensCard(title: L("双方接受")) {
                    Picker(L("接受主体"), selection: $acceptActor) {
                        Text(L("选择当事方")).tag("")
                        ForEach(CongressJSON.strings(row["sources"]) + CongressJSON.strings(row["targets"]), id: \.self) { Text($0).tag($0) }
                    }
                    Button(L("记录接受")) {
                        engine.call("phase5_succession_advance", args: [
                            "case_id": CongressJSON.string(row["case_id"]),
                            "step": "accept",
                            "actor": acceptActor,
                        ])
                    }
                    .disabled(acceptActor.isEmpty)
                }
                VLensCard(title: L("隔离交接")) {
                    Text(L("载荷只能包含已授权条目，格式 item=value，每行一项。"))
                        .font(.caption).foregroundStyle(.secondary)
                    TextEditor(text: $payloadText).frame(minHeight: 70)
                    Button(L("提交隔离载荷")) {
                        engine.call("phase5_succession_advance", args: [
                            "case_id": CongressJSON.string(row["case_id"]),
                            "step": "isolate",
                            "payload": parsePayload(payloadText),
                        ])
                    }
                }
                VLensCard(title: L("独立核验")) {
                    Picker(L("核验者（不得为当事方）"), selection: $verifier) {
                        Text(L("选择独立主体")).tag("")
                        ForEach(principals, id: \.principalPickID) { p in
                            Text("\(CongressJSON.string(p["display"])) · \(CongressJSON.string(p["entity_id"]))")
                                .tag(CongressJSON.string(p["entity_id"]))
                        }
                    }
                    Button(L("独立核验交接")) {
                        engine.call("phase5_succession_advance", args: [
                            "case_id": CongressJSON.string(row["case_id"]),
                            "step": "verify",
                            "verifier": verifier,
                        ])
                    }
                    .disabled(verifier.isEmpty)
                }
                HStack {
                    Button(L("切换")) { advance(row, "switch") }
                    Button(L("撤销旧授予")) { advance(row, "revoke_old") }
                    Button(L("回滚")) { advance(row, "rollback") }
                }
            }
            .padding(16)
        }
    }

    private var proposeSheet: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Text(L("提出选择性继承")).font(.title3.weight(.semibold))
                Picker(L("模式"), selection: $mode) {
                    ForEach(["whole", "partial", "one_to_many", "many_to_one"], id: \.self) { Text($0).tag($0) }
                }
                Text(L("来源")).font(.headline)
                ForEach(principals, id: \.principalPickID) { row in
                    Toggle("\(CongressJSON.string(row["display"])) · \(CongressJSON.string(row["entity_id"]))", isOn: setBinding($selectedSources, CongressJSON.string(row["entity_id"])))
                }
                Text(L("目标")).font(.headline)
                ForEach(principals, id: \.principalPickID) { row in
                    Toggle("\(CongressJSON.string(row["display"])) · \(CongressJSON.string(row["entity_id"]))", isOn: setBinding($selectedTargets, CongressJSON.string(row["entity_id"])))
                }
                Text(L("授权条目")).font(.headline)
                ForEach(vlensInheritableItems, id: \.self) { item in
                    Toggle(item, isOn: setBinding($selectedItems, item))
                }
                HStack {
                    Spacer()
                    Button(L("取消")) { show = false }
                    Button(L("提交")) {
                        engine.call("phase5_succession_propose", args: [
                            "mode": mode,
                            "sources": Array(selectedSources).sorted(),
                            "targets": Array(selectedTargets).sorted(),
                            "items": Array(selectedItems).sorted(),
                        ])
                        show = false
                    }
                    .disabled(selectedSources.isEmpty || selectedTargets.isEmpty || selectedItems.isEmpty)
                }
            }
            .padding(20)
        }
        .frame(width: 520, height: 640)
    }

    private func advance(_ row: [String: Any], _ step: String) {
        engine.call("phase5_succession_advance", args: [
            "case_id": CongressJSON.string(row["case_id"]),
            "step": step,
        ])
    }

    private func parsePayload(_ raw: String) -> [String: String] {
        var out: [String: String] = [:]
        for line in raw.split(separator: "\n") {
            let parts = line.split(separator: "=", maxSplits: 1).map { $0.trimmingCharacters(in: .whitespaces) }
            if parts.count == 2 { out[parts[0]] = parts[1] }
        }
        return out
    }

    private func setBinding(_ set: Binding<Set<String>>, _ value: String) -> Binding<Bool> {
        Binding(
            get: { set.wrappedValue.contains(value) },
            set: { on in
                if on { set.wrappedValue.insert(value) } else { set.wrappedValue.remove(value) }
            }
        )
    }

    private func labeled(_ key: String, _ value: String) -> some View {
        HStack {
            Text(key).foregroundStyle(.secondary).frame(width: 110, alignment: .leading)
            Text(value.isEmpty ? "—" : value)
            Spacer()
        }
    }
}

struct VLensGenesisPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var show = false
    @State private var display = ""
    @State private var kind = "agent"
    @State private var relation = "delegated"
    @State private var budgetReserved = ""
    @State private var isolation = ""
    @State private var selected = ""
    @State private var constitutionAllows = false
    @State private var availableBudget = ""
    @State private var certifier = ""

    private var principals: [[String: Any]] { CongressJSON.array(engine.snapshot["principals"]) }
    private var cases: [[String: Any]] {
        Array(CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase5"])["geneses"]).values.compactMap { $0 as? [String: Any] })
    }

    var body: some View {
        VLensPhase5Split {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("GENESIS").font(.title3.weight(.semibold))
                    Spacer()
                    Button(L("提出创生")) { show = true }
                }
                Text(L("新主体不自动继承成员资格、私钥、记忆、权限或余额。宪章决定必须显式给出。"))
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
            .frame(minWidth: 280)
        } right: {
            if let row = cases.first(where: { CongressJSON.string($0["case_id"]) == selected }) {
                genesisInspector(row)
                    .frame(minWidth: 420)
            } else {
                Text(L("选择一个创生案")).foregroundStyle(.secondary).padding(16)
            }
        }
        .sheet(isPresented: $show) { proposeSheet }
    }

    private func genesisInspector(_ row: [String: Any]) -> some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                labeled("case", CongressJSON.string(row["case_id"]))
                labeled("status", CongressJSON.string(row["status"]))
                labeled("relation", CongressJSON.string(row["relation"]))
                labeled("budget_reserved", CongressJSON.string(row["budget_reserved"]))
                labeled("entity", CongressJSON.string(row["entity_id"]))
                labeled("certified", CongressJSON.bool(row["capability_certified"]) ? "true" : "false")
                let blockers = CongressJSON.strings(row["blockers"])
                if !blockers.isEmpty {
                    VLensCard(title: L("当前阻断")) {
                        ForEach(blockers, id: \.self) { Text($0) }
                    }
                }
                VLensCard(title: L("非继承")) {
                    let flags = CongressJSON.dict(row["non_inheritance"])
                    ForEach(["membership", "keys", "memory", "permissions", "balance", "credit"], id: \.self) { key in
                        Text("inherits_\(key)=\(CongressJSON.bool(flags[key]) ? "true" : "false")")
                            .font(.caption)
                    }
                }
                VLensCard(title: L("宪章批准")) {
                    Toggle(L("宪章允许 constitution_allows"), isOn: $constitutionAllows)
                    Button(L("提交宪章决定")) {
                        engine.call("phase5_genesis_advance", args: [
                            "case_id": CongressJSON.string(row["case_id"]),
                            "step": "approve",
                            "constitution_allows": constitutionAllows,
                        ])
                    }
                }
                VLensCard(title: L("预算预留")) {
                    TextField(L("当前可用额度"), text: $availableBudget)
                    Button(L("按可用额度预留")) {
                        engine.call("phase5_genesis_advance", args: [
                            "case_id": CongressJSON.string(row["case_id"]),
                            "step": "reserve",
                            "available": Int(availableBudget) ?? -1,
                        ])
                    }
                    .disabled(availableBudget.isEmpty)
                }
                Button(L("登记独立身份")) { advance(row, "register") }
                VLensCard(title: L("能力认证")) {
                    Picker(L("独立认证者"), selection: $certifier) {
                        Text(L("选择非提案人")).tag("")
                        ForEach(principals, id: \.principalPickID) { p in
                            Text("\(CongressJSON.string(p["display"])) · \(CongressJSON.string(p["entity_id"]))")
                                .tag(CongressJSON.string(p["entity_id"]))
                        }
                    }
                    Button(L("独立认证能力")) {
                        engine.call("phase5_genesis_advance", args: [
                            "case_id": CongressJSON.string(row["case_id"]),
                            "step": "certify",
                            "verifier": certifier,
                        ])
                    }
                    .disabled(certifier.isEmpty)
                }
            }
            .padding(16)
        }
    }

    private var proposeSheet: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(L("会议创生提案")).font(.title3.weight(.semibold))
            TextField(L("显示名"), text: $display)
            Picker(L("种类"), selection: $kind) {
                ForEach(["agent", "project", "application", "plugin", "file", "congress"], id: \.self) { Text($0).tag($0) }
            }
            Picker(L("关系"), selection: $relation) {
                ForEach(["delegated", "co_created", "authorized_independent"], id: \.self) { Text($0).tag($0) }
            }
            TextField(L("预留预算"), text: $budgetReserved)
            Picker(L("隔离分类"), selection: $isolation) {
                Text(L("普通 ordinary")).tag("")
                Text("aurum_vita").tag("aurum_vita")
            }
            Text(L("新主体不会继承父主体的成员资格、密钥、记忆、权限、余额或信用。"))
                .font(.caption).foregroundStyle(.secondary)
            HStack {
                Spacer()
                Button(L("取消")) { show = false }
                Button(L("提交")) {
                    engine.call("phase5_genesis_propose", args: [
                        "kind": kind,
                        "display": display,
                        "relation": relation,
                        "parent_delegation": ["participate"],
                        "budget_reserved": Int(budgetReserved) ?? 0,
                        "isolation": isolation,
                    ])
                    show = false
                }
                .disabled(display.isEmpty || budgetReserved.isEmpty || engine.selectedCongressID.isEmpty)
            }
        }
        .padding(20)
        .frame(width: 420)
    }

    private func advance(_ row: [String: Any], _ step: String) {
        engine.call("phase5_genesis_advance", args: ["case_id": CongressJSON.string(row["case_id"]), "step": step])
    }

    private func labeled(_ key: String, _ value: String) -> some View {
        HStack {
            Text(key).foregroundStyle(.secondary).frame(width: 130, alignment: .leading)
            Text(value.isEmpty ? "—" : value)
            Spacer()
        }
    }
}

struct VLensCertamenPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var show = false
    @State private var requirement = ""
    @State private var domainID = ""
    @State private var budgetReserved = ""
    @State private var proposal = ""
    @State private var submitter = ""
    @State private var selected = ""
    @State private var safetyOK = false
    @State private var regressionOK = false
    @State private var selectedProposal = ""
    @State private var scoreText = ""
    @State private var reviewNote = ""
    @State private var reviewer = ""
    @State private var verifier = ""
    @State private var fuse = false
    @State private var acceptIDs: Set<String> = []

    private var principals: [[String: Any]] { CongressJSON.array(engine.snapshot["principals"]) }
    private var competitions: [[String: Any]] {
        Array(CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase5"])["competitions"]).values.compactMap { $0 as? [String: Any] })
    }

    var body: some View {
        VLensPhase5Split {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("CERTAMEN").font(.title3.weight(.semibold))
                    Spacer()
                    Button(L("发布需求")) { show = true }
                }
                Text(L("安全与回归门禁先于评分，且可以失败。域和预算由用户选择。"))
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
            .frame(minWidth: 280)
        } right: {
            if let row = competitions.first(where: { CongressJSON.string($0["competition_id"]) == selected }) {
                certamenInspector(row)
                    .frame(minWidth: 420)
            } else {
                Text(L("选择一个竞争域")).foregroundStyle(.secondary).padding(16)
            }
        }
        .sheet(isPresented: $show) { publishSheet }
        .onChange(of: selected) { _, _ in
            acceptIDs.removeAll()
            selectedProposal = ""
            fuse = false
        }
    }

    private func certamenInspector(_ row: [String: Any]) -> some View {
        let proposals = CongressJSON.dict(row["proposals"])
        return ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                Text(CongressJSON.string(row["requirement"])).font(.title3)
                labeled("domain", CongressJSON.string(row["domain_id"]))
                labeled("status", CongressJSON.string(row["status"]))
                labeled("budget", "\(CongressJSON.string(row["budget_spent"])) / \(CongressJSON.string(row["budget_reserved"]))")
                labeled("gates", "safety=\(CongressJSON.bool(row["safety_gate_passed"])) regression=\(CongressJSON.bool(row["regression_gate_passed"]))")
                VLensCard(title: L("提交方案")) {
                    Picker(L("提交主体"), selection: $submitter) {
                        Text(L("选择提交者")).tag("")
                        ForEach(principals, id: \.principalPickID) { p in
                            Text("\(CongressJSON.string(p["display"])) · \(CongressJSON.string(p["entity_id"]))")
                                .tag(CongressJSON.string(p["entity_id"]))
                        }
                    }
                    TextField(L("方案正文"), text: $proposal)
                    Button(L("提交方案")) {
                        let competitionID = CongressJSON.string(row["competition_id"])
                        let domainID = CongressJSON.string(row["domain_id"])
                        let body = proposal
                        let who = submitter
                        engine.call("phase5_evidence_digest", args: ["body": body]) { result in
                            guard case .success(let reply) = result,
                                  let payload = reply["result"] as? [String: Any],
                                  let digest = payload["sha256"] as? String else { return }
                            engine.call("phase5_certamen_submit", args: [
                                "competition_id": competitionID,
                                "submitter": who,
                                "body": body,
                                "domain_id": domainID,
                                "evidence_sha256": digest,
                            ])
                        }
                    }
                    .disabled(proposal.isEmpty || submitter.isEmpty)
                }
                VLensCard(title: L("安全与回归门禁")) {
                    Toggle(L("安全门禁通过 safety_ok"), isOn: $safetyOK)
                    Toggle(L("回归门禁通过 regression_ok"), isOn: $regressionOK)
                    Button(L("提交门禁决定")) {
                        engine.call("phase5_certamen_advance", args: [
                            "competition_id": CongressJSON.string(row["competition_id"]),
                            "step": "gates",
                            "safety_ok": safetyOK,
                            "regression_ok": regressionOK,
                        ])
                    }
                }
                ForEach(proposals.keys.sorted(), id: \.self) { pid in
                    let item = CongressJSON.dict(proposals[pid])
                    VLensCard(title: pid, subtitle: CongressJSON.string(item["submitter"])) {
                        Text("score=\(CongressJSON.string(item["score"])) qualified=\(CongressJSON.bool(item["qualified"]) ? "true" : "false")")
                            .font(.caption)
                        Toggle(L("纳入验收"), isOn: Binding(
                            get: { acceptIDs.contains(pid) },
                            set: { on in if on { acceptIDs.insert(pid) } else { acceptIDs.remove(pid) } }
                        ))
                    }
                }
                VLensCard(title: L("评分 / 选择 / 评审")) {
                    Picker(L("方案"), selection: $selectedProposal) {
                        Text(L("选择方案")).tag("")
                        ForEach(proposals.keys.sorted(), id: \.self) { Text($0).tag($0) }
                    }
                    TextField(L("分数 0-1"), text: $scoreText)
                    Button(L("评分")) {
                        engine.call("phase5_certamen_advance", args: [
                            "competition_id": CongressJSON.string(row["competition_id"]),
                            "step": "score",
                            "proposal_id": selectedProposal,
                            "score": Double(scoreText) ?? 0,
                        ])
                    }
                    .disabled(selectedProposal.isEmpty || scoreText.isEmpty)
                    Button(L("选择")) {
                        engine.call("phase5_certamen_advance", args: [
                            "competition_id": CongressJSON.string(row["competition_id"]),
                            "step": "select",
                            "proposal_id": selectedProposal,
                        ])
                    }
                    .disabled(selectedProposal.isEmpty)
                    Picker(L("独立评审者"), selection: $reviewer) {
                        Text(L("选择非提交者")).tag("")
                        ForEach(principals, id: \.principalPickID) { p in
                            Text("\(CongressJSON.string(p["display"])) · \(CongressJSON.string(p["entity_id"]))")
                                .tag(CongressJSON.string(p["entity_id"]))
                        }
                    }
                    TextField(L("评审意见"), text: $reviewNote)
                    Button(L("评审")) {
                        engine.call("phase5_certamen_advance", args: [
                            "competition_id": CongressJSON.string(row["competition_id"]),
                            "step": "review",
                            "proposal_id": selectedProposal,
                            "reviewer": reviewer,
                            "note": reviewNote,
                        ])
                    }
                    .disabled(selectedProposal.isEmpty || reviewer.isEmpty || reviewNote.isEmpty)
                }
                VLensCard(title: L("独立验收")) {
                    Picker(L("独立验收者"), selection: $verifier) {
                        Text(L("选择非提交者")).tag("")
                        ForEach(principals, id: \.principalPickID) { p in
                            Text("\(CongressJSON.string(p["display"])) · \(CongressJSON.string(p["entity_id"]))")
                                .tag(CongressJSON.string(p["entity_id"]))
                        }
                    }
                    Toggle(L("选择性融合 fuse"), isOn: $fuse)
                    Button(L("验收合格方案")) {
                        engine.call("phase5_certamen_advance", args: [
                            "competition_id": CongressJSON.string(row["competition_id"]),
                            "step": "accept",
                            "verifier": verifier,
                            "proposal_ids": Array(acceptIDs).sorted(),
                            "fuse": fuse,
                        ])
                    }
                    .disabled(verifier.isEmpty || acceptIDs.isEmpty)
                    labeled("accepted", CongressJSON.strings(row["accepted"]).joined(separator: ", "))
                    labeled("fused", CongressJSON.strings(row["fused"]).joined(separator: ", "))
                }
            }
            .padding(16)
        }
    }

    private var publishSheet: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(L("发布竞争需求")).font(.title3.weight(.semibold))
            TextField(L("需求"), text: $requirement)
            TextField(L("竞争域 domain_id"), text: $domainID)
            TextField(L("预留预算"), text: $budgetReserved)
            HStack {
                Spacer()
                Button(L("取消")) { show = false }
                Button(L("发布")) {
                    engine.call("phase5_certamen_publish", args: [
                        "requirement": requirement,
                        "domain_id": domainID,
                        "budget_reserved": Int(budgetReserved) ?? 0,
                    ])
                    show = false
                }
                .disabled(requirement.isEmpty || domainID.isEmpty || budgetReserved.isEmpty)
            }
        }
        .padding(20)
        .frame(width: 420)
    }

    private func labeled(_ key: String, _ value: String) -> some View {
        HStack {
            Text(key).foregroundStyle(.secondary).frame(width: 80, alignment: .leading)
            Text(value.isEmpty ? "—" : value)
            Spacer()
        }
    }
}
