import SwiftUI

enum AIModelSlot: String, CaseIterable, Codable { case original, paul }

struct AIModelProfile: Equatable, Codable {
    static let officialEndpoint = "https://api.deepseek.com/chat/completions"
    let slot: AIModelSlot
    var endpoint: String
    var model: String

    var title: String {
        if slot == .paul { return "paul · " + (model == "deepseek-v4-pro" ? "DeepSeek V4 Pro" : model) }
        return model == "deepseek-flash" ? "DeepSeek Flash" : model
    }

    func validated() throws -> Self {
        #if os(macOS)
        let url = try TranscriptRepairAPI.endpoint(endpoint)
        #else
        let url = try MobileAI.endpoint(endpoint)
        #endif
        let name = model.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { throw NoteError(text:"请填写模型名称") }
        return Self(slot:slot, endpoint:url.absoluteString, model:name)
    }

    func keyAccount(for url: URL) -> String {
        // Preserve the original account naming when upgrading. Two keys for the
        // same provider must never collide, even when its API URL is identical.
        if slot == .paul { return "profile:paul:" + url.absoluteString }
        let host = url.host?.lowercased() ?? ""
        #if os(macOS)
        return "api-key@" + host + (url.port.map { ":" + String($0) } ?? "")
        #else
        return host
        #endif
    }

    func credential(for url: URL) -> String {
        #if os(macOS)
        if slot == .original { return AIKeyStore.read(endpoint:url.absoluteString) }
        return AIKeyStore.readAccount(keyAccount(for:url))
        #else
        return MobileAIKey.read(host:keyAccount(for:url))
        #endif
    }

    func connection() throws -> AIModelConnection {
        let profile = try validated()
        guard let url = URL(string:profile.endpoint) else { throw NoteError(text:"请先填写有效的服务接口地址") }
        let key = profile.credential(for:url)
        guard !key.isEmpty else { throw NoteError(text:"请在 AI 连接中保存此模型的密钥") }
        return AIModelConnection(profile:profile, url:url, key:key)
    }
}

struct AIModelConnection {
    let profile: AIModelProfile
    let url: URL
    let key: String
}

@MainActor final class AIModelProfiles: ObservableObject {
    static let shared = AIModelProfiles()
    @Published private(set) var selected: AIModelSlot
    @Published private(set) var original: AIModelProfile
    @Published private(set) var paul: AIModelProfile
    private let defaults: UserDefaults
    private static let selectionKey = "ai.models.selected"
    private static func storageKey(_ slot: AIModelSlot) -> String { "ai.models.profile." + slot.rawValue }

    init(defaults: UserDefaults = .standard) {
        self.defaults=defaults
        #if os(macOS)
        let prefix="classroom.ai."
        #else
        let prefix="mobile.ai."
        #endif
        func saved(_ slot:AIModelSlot) -> AIModelProfile? {
            guard let data=defaults.data(forKey:Self.storageKey(slot)),
                  let profile=try? JSONDecoder().decode(AIModelProfile.self,from:data),profile.slot==slot else {return nil}
            return profile
        }
        let legacyURL=defaults.string(forKey:prefix+"endpoint") ?? ""
        let legacyModel=defaults.string(forKey:prefix+"model") ?? ""
        original=saved(.original) ?? AIModelProfile(slot:.original,endpoint:legacyURL.isEmpty ? AIModelProfile.officialEndpoint : legacyURL,
                                                    model:legacyModel.isEmpty ? "deepseek-flash" : legacyModel)
        paul=saved(.paul) ?? AIModelProfile(slot:.paul,endpoint:AIModelProfile.officialEndpoint,model:"deepseek-v4-pro")
        selected=AIModelSlot(rawValue:defaults.string(forKey:Self.selectionKey) ?? "") ?? .original
    }

    var active: AIModelProfile { selected == .original ? original : paul }

    func select(_ slot: AIModelSlot) {
        guard selected != slot else {return}
        defaults.set(slot.rawValue,forKey:Self.selectionKey)
        selected=slot
    }

    func save(_ draft: AIModelProfile, key input: String) throws {
        let profile=try draft.validated()
        guard let url=URL(string:profile.endpoint) else {throw NoteError(text:"请先填写有效的服务接口地址")}
        let encoded=try JSONEncoder().encode(profile)
        let key=input.trimmingCharacters(in:.whitespacesAndNewlines)
        if !key.isEmpty {
            #if os(macOS)
            try AIKeyStore.save(key,account:profile.keyAccount(for:url))
            #else
            try MobileAIKey.write(key,host:profile.keyAccount(for:url))
            #endif
        } else if profile.credential(for:url).isEmpty {
            throw NoteError(text:"请在 AI 连接中保存此模型的密钥")
        }
        defaults.set(encoded,forKey:Self.storageKey(profile.slot))
        if profile.slot == .original {original=profile} else {paul=profile}
    }
}

struct AIModelPicker: View {
    @ObservedObject private var profiles=AIModelProfiles.shared
    var body: some View {
        Picker("当前 AI 模型",selection:Binding(get:{profiles.selected},set:profiles.select)) {
            Text(verbatim:profiles.original.title).tag(AIModelSlot.original)
            Text(verbatim:profiles.paul.title).tag(AIModelSlot.paul)
        }.pickerStyle(.menu)
    }
}

struct AIConnectionSettings: View {
    @ObservedObject private var profiles=AIModelProfiles.shared
    var body: some View {
        AIModelPicker()
        AIProfileEditor(profile:profiles.active).id(profiles.selected)
    }
}

private struct AIProfileEditor: View {
    @State private var draft: AIModelProfile
    @State private var key=""
    @State private var status=""
    @State private var testing=false
    init(profile:AIModelProfile) { _draft=State(initialValue:profile) }

    var body: some View {
        VStack(alignment:.leading,spacing:8) {
            #if os(iOS)
            if draft.slot == .original {
                Menu("服务预设") {
                    Button("DeepSeek"){draft.endpoint=AIModelProfile.officialEndpoint;draft.model="deepseek-flash";key="";status=""}
                    Button("OpenAI"){draft.endpoint=MobileAI.openAI;draft.model="gpt-4o-mini";key="";status=""}
                }
            }
            #endif
            Group {
                TextField("完整API地址（兼容Chat Completions）",text:$draft.endpoint)
                TextField("模型名称",text:$draft.model)
                SecureField("输入API密钥（不显示已有密钥）",text:$key)
            }
            #if os(iOS)
            .textInputAutocapitalization(.never).autocorrectionDisabled()
            #else
            .textFieldStyle(.roundedBorder)
            #endif
            HStack {
                Button("保存配置"){save(test:false)}
                Button("保存并测试连接"){save(test:true)}
                if testing {ProgressView().controlSize(.small)}
            }
            if !status.isEmpty {Text(L(status)).font(.caption).textSelection(.enabled)}
        }
        .disabled(testing)
        .onChange(of:draft.endpoint){_,_ in key="";status=""}
    }

    private func save(test:Bool) {
        do {
            try AIModelProfiles.shared.save(draft,key:key)
            key=""
            status="配置已保存"
            guard test else {return}
            let connection=try draft.connection()
            testing=true
            status="正在测试连接"
            Task {
                defer {testing=false}
                do {
                    #if os(macOS)
                    _ = try await TranscriptRepairAPI.complete("OK",system:"Reply with OK.",endpoint:connection.url,model:connection.profile.model,key:connection.key,maxTokens:32,disableThinking:true,fresh:true)
                    #else
                    _ = try await MobileAI.shared.perform(.test,"OK",connection:connection)
                    #endif
                    status=L("连接成功")+" · "+connection.profile.title
                } catch {status=error.localizedDescription}
            }
        } catch {status=error.localizedDescription}
    }
}
