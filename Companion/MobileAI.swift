import SwiftUI
import Security

struct MobileAIKey {
    static func read(host:String)->String{let query:[String:Any]=[kSecClass as String:kSecClassGenericPassword,kSecAttrService as String:"ScreenLens.MobileAI",kSecAttrAccount as String:host,kSecReturnData as String:true,kSecMatchLimit as String:kSecMatchLimitOne];var result:CFTypeRef?;guard SecItemCopyMatching(query as CFDictionary,&result)==errSecSuccess,let data=result as? Data else{return ""};return String(data:data,encoding:.utf8) ?? ""}
    static func write(_ key:String,host:String)throws{let query:[String:Any]=[kSecClass as String:kSecClassGenericPassword,kSecAttrService as String:"ScreenLens.MobileAI",kSecAttrAccount as String:host];let data=Data(key.utf8);let status=SecItemUpdate(query as CFDictionary,[kSecValueData as String:data] as CFDictionary);if status==errSecItemNotFound{var create=query;create[kSecValueData as String]=data;create[kSecAttrAccessible as String]=kSecAttrAccessibleWhenUnlockedThisDeviceOnly;guard SecItemAdd(create as CFDictionary,nil)==errSecSuccess else{throw NoteError(text:"密钥无法保存到系统钥匙串")}}else if status != errSecSuccess{throw NoteError(text:"钥匙串更新失败：\(status)")}}
}
final class MobileNoRedirect:NSObject,URLSessionTaskDelegate {func urlSession(_ session:URLSession,task:URLSessionTask,willPerformHTTPRedirection response:HTTPURLResponse,newRequest request:URLRequest,completionHandler:@escaping(URLRequest?)->Void){completionHandler(nil)}}
enum MobileAITask {
    case explanation, proofread, test
    func instruction(language: String) -> String {
        switch self {
        case .proofread:
            return "仅校对提供的课堂转录。保留原文语言、原意、段落、数字和否定词。只修正明显错字和标点。不确定的术语标为[待核对]。仅返回校对正文。"
        case .explanation:
            return "用" + language + "讲解提供的知识点或已作答题目。结合参考答案和学生作答说明依据、易错点和巩固提示。不确定时说明，不编造来源。医学内容仅用于学习。"
        case .test:
            return "Reply with OK."
        }
    }
}
actor MobileAI {
    static let shared=MobileAI()
    static let deepseek="https://api.deepseek.com/chat/completions"
    static let openAI="https://api.openai.com/v1/chat/completions"
    static func endpoint(_ input:String) throws -> URL {
        let trimmed = input.trimmingCharacters(in:.whitespacesAndNewlines)
        guard var parts=URLComponents(string:trimmed), parts.scheme?.lowercased()=="https",
              let host=parts.host, !host.isEmpty, parts.user==nil, parts.password==nil,
              parts.query==nil, parts.fragment==nil else { throw NoteError(text:"请在设置填写HTTPS接口地址") }
        var path = parts.path
        while path.hasSuffix("/") { path.removeLast() }
        if path.isEmpty { path = host.lowercased()=="api.openai.com" ? "/v1/chat/completions" : "/chat/completions" }
        else if path.hasSuffix("/v1") { path += "/chat/completions" }
        parts.path=path
        guard let url=parts.url else {throw NoteError(text:"请在设置填写HTTPS接口地址")}
        return url
    }
    static func request(_ task: MobileAITask, prompt: String, endpoint: URL, model: String, key: String, instruction: String) throws -> URLRequest {
        guard !prompt.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty else {throw NoteError(text:"请输入需要处理的文字")}
        guard prompt.count <= 30000 else {throw NoteError(text:"单次最多30000字，请先选取较短内容")}
        guard !model.isEmpty else {throw NoteError(text:"请填写模型名称")}
        var request=URLRequest(url:endpoint)
        request.httpMethod="POST";request.timeoutInterval=90
        request.setValue("Bearer "+key,forHTTPHeaderField:"Authorization")
        request.setValue("application/json",forHTTPHeaderField:"Content-Type")
        var body:[String:Any]=["model":model,"messages":[["role":"system","content":instruction],["role":"user","content":prompt]]]
        let budget = task == .test ? 32 : task == .proofread ? min(8192,max(1024,prompt.count*2+256)) : 3072
        if endpoint.host?.lowercased()=="api.deepseek.com" { body["thinking"]=["type":"disabled"] }
        body[endpoint.host?.lowercased()=="api.openai.com" ? "max_completion_tokens" : "max_tokens"]=budget
        request.httpBody=try JSONSerialization.data(withJSONObject:body)
        return request
    }
    static func answer(_ data:Data, response:HTTPURLResponse) throws -> String {
        guard (200..<300).contains(response.statusCode) else {
            throw AIServiceFailure(status:response.statusCode,retryAfter:Double(response.value(forHTTPHeaderField:"Retry-After") ?? "") ?? 60)
        }
        guard let object=try JSONSerialization.jsonObject(with:data) as? [String:Any],
              let choice=(object["choices"] as? [[String:Any]])?.first,
              let message=choice["message"] as? [String:Any] else {throw NoteError(text:"服务没有返回有效答案，请检查接口是否兼容 Chat Completions")}
        if choice["finish_reason"] as? String == "length" {throw NoteError(text:"回复达到模型长度上限，请缩短本次文字后重试")}
        let text = (message["content"] as? String) ?? (message["content"] as? [[String:Any]])?.compactMap{$0["text"] as? String}.joined(separator:"\n")
        guard let text=text?.trimmingCharacters(in:.whitespacesAndNewlines), !text.isEmpty else {throw NoteError(text:"服务没有返回可显示的正文，请检查模型配置")}
        return text
    }
    func perform(_ task:MobileAITask,_ prompt:String,connection:AIModelConnection) async throws -> AIReply {
        let defaults=UserDefaults.standard
        let url=connection.url, model=connection.profile.model, key=connection.key
        let language=defaults.string(forKey:"classroom.language")
        let system=task.instruction(language:language=="en" ? "English":language=="zh-Hant" ? "正體中文":"简体中文")
        let request=try Self.request(task,prompt:prompt,endpoint:url,model:model,key:key,instruction:system)
        let scope=AIRequestGate.scope(endpoint:url,key:key)
        let identity=AIRequestGate.identity(scope:scope,endpoint:url,model:model,system:system,prompt:prompt)
        return try await AIRequestGate.shared.response(identity:task == .test ? UUID().uuidString : identity,scope:scope){
            let config=URLSessionConfiguration.ephemeral;config.timeoutIntervalForResource=100
            let session=URLSession(configuration:config,delegate:MobileNoRedirect(),delegateQueue:nil);defer{session.finishTasksAndInvalidate()}
            let (data,response)=try await session.data(for:request)
            guard let http=response as? HTTPURLResponse else{throw NoteError(text:"服务未返回HTTP响应")}
            return try Self.answer(data,response:http)
        }
    }
}

struct MobileAIProofreader:View {
    @ObservedObject var notes: MobileNotebook
    @Environment(\.dismiss) private var dismiss
    @State private var source: String
    @State private var corrected: String?
    @State private var replyModel=""
    @State private var busy=false
    @State private var status=""
    init(notes:MobileNotebook) { self.notes=notes; _source=State(initialValue:notes.text) }
    var body:some View {
        NavigationStack { VStack(alignment:.leading,spacing:10) {
            if corrected == nil {AIModelPicker().disabled(busy)} else {Text(verbatim:replyModel).font(.caption)}
            Text(corrected == nil ? L("待校对文字") : L("校对结果")).font(.headline)
            TextEditor(text:Binding(get:{corrected ?? source},set:{if corrected != nil {corrected=$0} else {source=$0}}))
                .disabled(busy)
            if !status.isEmpty { Text(L(status)).font(.caption) }
            if corrected != nil {
                HStack { Button("返回原文"){corrected=nil}; Button("复制"){UIPasteboard.general.string=corrected}
                    Spacer(); Button("追加校对稿"){if let corrected { notes.append(corrected); dismiss() }} }
            } else {
                Button { guard !busy else{return};busy=true;status=""
                    Task { defer{busy=false};do{let connection=try AIModelProfiles.shared.active.connection();corrected=try await MobileAI.shared.perform(.proofread,source,connection:connection).text;replyModel=connection.profile.title}catch{status=error.localizedDescription} }
                } label: { if busy {ProgressView()} else {Text("开始校对")} }.disabled(busy || source.isEmpty)
            }
        }.padding().navigationTitle("AI校对").navigationBarTitleDisplayMode(.inline)
         .toolbar{ToolbarItem(placement:.cancellationAction){Button("关闭"){dismiss()}};ToolbarItem(placement:.primaryAction){NavigationLink("AI连接"){Form{MobileAISettings()}}}} }
    }
}
struct MobileAIExplanation:View {
    @Environment(\.locale) private var interfaceLocale
    let title:String
    let prompt:String
    @ObservedObject var notes:MobileNotebook
    @State private var busy=false
    @State private var result=""
    @State private var replyModel=""
    @State private var status=""
    @State private var showing=false
    @State private var settings=false
    @State private var failed=false
    var body:some View{
        let _ = interfaceLocale
        VStack(alignment:.leading){Button(busy ? L("正在讲解…"):L("AI讲解")){guard !busy else{return};busy=true;failed=false;Task{defer{busy=false};do{let connection=try AIModelProfiles.shared.active.connection();let reply=try await MobileAI.shared.perform(.explanation,prompt,connection:connection);result=reply.text;replyModel=connection.profile.title;status=reply.origin == .cache ? "使用本机缓存，本次未调用API":"讲解已返回";showing=true}catch{status=error.localizedDescription;failed=true}}}.disabled(busy);if failed{Button("AI连接"){settings=true}};if !status.isEmpty{Text(L(status)).font(.caption).foregroundStyle(.secondary)}}.sheet(isPresented:$settings){NavigationStack{Form{MobileAISettings()}.navigationTitle("AI连接").toolbar{Button("关闭"){settings=false}}}}.sheet(isPresented:$showing){NavigationStack{ScrollView{VStack(alignment:.leading){Text(verbatim:replyModel).font(.caption).foregroundStyle(.secondary);Text(result).textSelection(.enabled).frame(maxWidth:.infinity,alignment:.leading)}.padding()}.navigationTitle("AI讲解").navigationBarTitleDisplayMode(.inline).toolbar{ToolbarItem(placement:.cancellationAction){Button("关闭"){showing=false}};ToolbarItemGroup(placement:.bottomBar){Button("复制"){UIPasteboard.general.string=result};Button("加入笔记"){notes.append(title+"\n"+result)};Button("隔空投送"){showing=false;notes.share=MobileShare(items:[title+"\n"+result])}}}}}
    }
}
struct MobileAISettings:View {
    var body:some View {
        Section("AI连接") { AIConnectionSettings() }
    }
}
