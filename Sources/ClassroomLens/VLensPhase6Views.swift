import SwiftUI

struct VLensCognitioPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var stance = ""
    @State private var evidence = ""
    @State private var target = ""
    @State private var dissent = false
    @State private var rightsOK = false
    @State private var subject = ""

    private var principals: [[String: Any]] { CongressJSON.array(engine.snapshot["principals"]) }
    private var perspectives: [[String: Any]] {
        Array(CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase6"])["perspectives"]).values.compactMap { $0 as? [String: Any] })
            .sorted { CongressJSON.string($0["perspective_id"]) < CongressJSON.string($1["perspective_id"]) }
    }

    var body: some View {
        VLensPhase5Split {
            VStack(alignment: .leading, spacing: 10) {
                Text("COGNITIO PLURALIS").font(.title3.weight(.semibold))
                Text(L("不同立场并列保存。异议不会被压成单一共识。rights_ok 必须由用户显式给出。"))
                    .font(.caption).foregroundStyle(.secondary)
                if perspectives.isEmpty {
                    VLensEmptyState(title: L("还没有认知视角"), detail: L("提交后才会出现。空库不会预填演示观点。"), actionTitle: L("填写立场")) {}
                } else {
                    List(perspectives, id: \.perspectiveRowID) { row in
                        VStack(alignment: .leading, spacing: 4) {
                            Text(CongressJSON.string(row["stance"])).font(.headline)
                            Text("\(CongressJSON.string(row["subject"])) · dissent=\(CongressJSON.bool(row["dissent"]) ? "true" : "false")")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
            }
            .padding(16)
            .frame(minWidth: 280)
        } right: {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    Picker(L("主体"), selection: $subject) {
                        Text(L("选择主体")).tag("")
                        ForEach(principals, id: \.phase6PrincipalID) { row in
                            Text(CongressJSON.string(row["display"])).tag(CongressJSON.string(row["entity_id"]))
                        }
                    }
                    TextField(L("立场"), text: $stance)
                    TextField(L("证据或推理"), text: $evidence)
                    TextField(L("针对的会议或决议"), text: $target)
                    Toggle(L("这是异议"), isOn: $dissent)
                    Toggle("rights_ok", isOn: $rightsOK)
                    Button(L("提交多元认知")) {
                        engine.call("phase6_submit_perspective", args: [
                            "congress_id": engine.selectedCongressID,
                            "subject": subject,
                            "stance": stance,
                            "evidence": evidence,
                            "target": target,
                            "dissent": dissent,
                            "rights_ok": rightsOK,
                        ])
                    }
                    .disabled(subject.isEmpty)
                    ForEach(perspectives, id: \.perspectiveRowID) { row in
                        VLensCard(title: CongressJSON.string(row["stance"]), subtitle: CongressJSON.string(row["perspective_id"])) {
                            Text(CongressJSON.string(row["evidence"])).textSelection(.enabled)
                            Text("dissent=\(CongressJSON.bool(row["dissent"]) ? "true" : "false") · consensus_forced=false")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
                .padding(16)
            }
        }
        .onAppear { if subject.isEmpty { subject = CongressJSON.string(principals.first?["entity_id"]) } }
    }
}

struct VLensReviewPane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var decisionBody = ""
    @State private var selectedDecision = ""
    @State private var selectedReview = ""
    @State private var evidence = ""
    @State private var amendment = ""
    @State private var outcome = "upheld"
    @State private var rightsOK = false
    @State private var quorumOK = false
    @State private var auditOK = false
    @State private var dissent = true

    private var decisions: [[String: Any]] {
        Array(CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase6"])["decisions"]).values.compactMap { $0 as? [String: Any] })
    }
    private var reviews: [[String: Any]] {
        Array(CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase6"])["reviews"]).values.compactMap { $0 as? [String: Any] })
    }

    var body: some View {
        VLensPhase5Split {
            VStack(alignment: .leading, spacing: 10) {
                Text(L("决策复审")).font(.title3.weight(.semibold))
                Text(L("复审只追加记录，并用哈希链回原始决议。原始决议不会被静默覆盖。"))
                    .font(.caption).foregroundStyle(.secondary)
                TextField(L("决议正文"), text: $decisionBody)
                Button(L("记录决议")) {
                    engine.call("phase6_record_decision", args: [
                        "congress_id": engine.selectedCongressID,
                        "body": decisionBody,
                    ])
                }
                List(decisions, id: \.decisionRowID, selection: $selectedDecision) { row in
                    VStack(alignment: .leading) {
                        Text(CongressJSON.string(row["body"])).font(.headline)
                        Text(CongressJSON.string(row["sha256"])).font(.caption2).foregroundStyle(.secondary)
                    }
                    .tag(CongressJSON.string(row["decision_id"]))
                }
            }
            .padding(16)
            .frame(minWidth: 280)
        } right: {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    Toggle("rights_ok", isOn: $rightsOK)
                    Button(L("开启复审")) {
                        engine.call("phase6_open_review", args: [
                            "decision_id": selectedDecision,
                            "rights_ok": rightsOK,
                        ])
                    }
                    .disabled(selectedDecision.isEmpty)
                    Picker(L("复审"), selection: $selectedReview) {
                        Text(L("选择复审")).tag("")
                        ForEach(reviews, id: \.reviewRowID) { row in
                            Text(CongressJSON.string(row["review_id"])).tag(CongressJSON.string(row["review_id"]))
                        }
                    }
                    TextField(L("反证或异议"), text: $evidence)
                    Toggle(L("这是异议"), isOn: $dissent)
                    Button(L("附上反证")) {
                        engine.call("phase6_attach_evidence", args: [
                            "review_id": selectedReview,
                            "body": evidence,
                            "dissent": dissent,
                            "rights_ok": rightsOK,
                        ])
                    }
                    .disabled(selectedReview.isEmpty)
                    Picker(L("复审结果"), selection: $outcome) {
                        ForEach(["upheld", "amended", "remanded", "revoked"], id: \.self) { Text($0).tag($0) }
                    }
                    TextField(L("修正文本"), text: $amendment)
                    Toggle("quorum_ok", isOn: $quorumOK)
                    Toggle("audit_ok", isOn: $auditOK)
                    Button(L("核验哈希链")) {
                        engine.call("phase6_verify_review", args: ["review_id": selectedReview])
                    }
                    .disabled(selectedReview.isEmpty)
                    Button(L("关闭复审")) {
                        engine.call("phase6_close_review", args: [
                            "review_id": selectedReview,
                            "outcome": outcome,
                            "amendment": amendment,
                            "rights_ok": rightsOK,
                            "quorum_ok": quorumOK,
                            "audit_ok": auditOK,
                        ])
                    }
                    .disabled(selectedReview.isEmpty)
                    ForEach(reviews, id: \.reviewRowID) { row in
                        VLensCard(title: CongressJSON.string(row["review_id"]), subtitle: CongressJSON.string(row["status"])) {
                            Text("original=\(CongressJSON.string(row["original_sha256"]))").font(.caption).textSelection(.enabled)
                            Text("outcome=\(CongressJSON.string(row["outcome"])) link=\(CongressJSON.string(row["link_sha256"]))")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
                .padding(16)
            }
        }
    }
}

struct VLensSharePane: View {
    @ObservedObject var engine: CongressEngineClient
    @State private var artifactBody = ""
    @State private var scope = "read"
    @State private var rightsOK = false
    @State private var ownerGrant = false
    @State private var owner = ""
    @State private var recipient = ""
    @State private var selectedArtifact = ""
    @State private var selectedGrant = ""
    @State private var readResult = ""

    private var principals: [[String: Any]] { CongressJSON.array(engine.snapshot["principals"]) }
    private var artifacts: [[String: Any]] {
        Array(CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase6"])["artifacts"]).values.compactMap { $0 as? [String: Any] })
    }
    private var shares: [[String: Any]] {
        Array(CongressJSON.dict(CongressJSON.dict(engine.snapshot["phase6"])["shares"]).values.compactMap { $0 as? [String: Any] })
    }

    var body: some View {
        VLensPhase5Split {
            VStack(alignment: .leading, spacing: 10) {
                Text(L("授权共享认知")).font(.title3.weight(.semibold))
                Text(L("共享必须有 owner_grant 和明确范围。撤销后读取会被拒绝。私钥不会被复制。"))
                    .font(.caption).foregroundStyle(.secondary)
                if artifacts.isEmpty {
                    VLensEmptyState(title: L("还没有认知产物"), detail: L("创建后才能授权共享。"), actionTitle: L("填写正文")) {}
                } else {
                    List(artifacts, id: \.artifactRowID, selection: $selectedArtifact) { row in
                        VStack(alignment: .leading) {
                            Text(CongressJSON.string(row["artifact_id"])).font(.headline)
                            Text(CongressJSON.string(row["body"])).font(.caption).lineLimit(2)
                        }
                        .tag(CongressJSON.string(row["artifact_id"]))
                    }
                }
            }
            .padding(16)
            .frame(minWidth: 280)
        } right: {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    subjectPicker(L("所有者"), selection: $owner)
                    TextField(L("认知正文"), text: $artifactBody)
                    TextField(L("范围"), text: $scope)
                    Toggle("rights_ok", isOn: $rightsOK)
                    Button(L("创建认知产物")) {
                        engine.call("phase6_create_artifact", args: [
                            "owner": owner,
                            "congress_id": engine.selectedCongressID,
                            "body": artifactBody,
                            "scope": [scope],
                            "rights_ok": rightsOK,
                        ])
                    }
                    .disabled(owner.isEmpty)
                    subjectPicker(L("接收者"), selection: $recipient)
                    Toggle("owner_grant", isOn: $ownerGrant)
                    Button(L("授予共享")) {
                        engine.call("phase6_grant_share", args: [
                            "owner": owner,
                            "recipient": recipient,
                            "artifact_id": selectedArtifact,
                            "scope": [scope],
                            "owner_grant": ownerGrant,
                        ])
                    }
                    .disabled(selectedArtifact.isEmpty || recipient.isEmpty)
                    Picker(L("共享授权"), selection: $selectedGrant) {
                        Text(L("选择授权")).tag("")
                        ForEach(shares, id: \.shareRowID) { row in
                            Text("\(CongressJSON.string(row["grant_id"])) revoked=\(CongressJSON.bool(row["revoked"]) ? "true" : "false")")
                                .tag(CongressJSON.string(row["grant_id"]))
                        }
                    }
                    Button(L("读取共享认知")) {
                        engine.call("phase6_read_share", args: [
                            "reader": recipient,
                            "grant_id": selectedGrant,
                        ]) { result in
                            if case .success(let reply) = result {
                                readResult = CongressJSON.string(CongressJSON.dict(reply["result"])["body"])
                                if reply["ok"] as? Bool != true {
                                    readResult = CongressEngineClient.errorText(reply)
                                }
                            }
                        }
                    }
                    .disabled(selectedGrant.isEmpty || recipient.isEmpty)
                    Button(L("撤销共享")) {
                        engine.call("phase6_revoke_share", args: [
                            "owner": owner,
                            "grant_id": selectedGrant,
                            "owner_grant": ownerGrant,
                        ])
                    }
                    .disabled(selectedGrant.isEmpty)
                    if !readResult.isEmpty {
                        Text(readResult).textSelection(.enabled)
                    }
                }
                .padding(16)
            }
        }
        .onAppear {
            if owner.isEmpty { owner = CongressJSON.string(principals.first?["entity_id"]) }
            if recipient.isEmpty { recipient = CongressJSON.string(principals.dropFirst().first?["entity_id"]) }
        }
    }

    private func subjectPicker(_ title: String, selection: Binding<String>) -> some View {
        Picker(title, selection: selection) {
            Text(L("选择主体")).tag("")
            ForEach(principals, id: \.phase6PrincipalID) { row in
                Text(CongressJSON.string(row["display"])).tag(CongressJSON.string(row["entity_id"]))
            }
        }
    }
}

private extension Dictionary where Key == String, Value == Any {
    var perspectiveRowID: String { CongressJSON.string(self["perspective_id"]) }
    var decisionRowID: String { CongressJSON.string(self["decision_id"]) }
    var reviewRowID: String { CongressJSON.string(self["review_id"]) }
    var artifactRowID: String { CongressJSON.string(self["artifact_id"]) }
    var shareRowID: String { CongressJSON.string(self["grant_id"]) }
    var phase6PrincipalID: String { CongressJSON.string(self["entity_id"]) }
}
