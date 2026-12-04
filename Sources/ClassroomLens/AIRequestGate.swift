import Foundation
import CryptoKit

struct AIReply:Sendable {
    enum Origin:Sendable {case network,cache,shared}
    let text:String
    let origin:Origin
}
struct AIServiceFailure:LocalizedError,Sendable {
    let status:Int
    var retryAfter:Double=60
    var errorDescription:String? {
        let reason:String
        switch status {case 401:reason="API密钥无效或未授权";case 402:reason="API余额不足，请检查服务商账户余额";case 403:reason="账号或网络区域无访问权限";case 404:reason="请检查接口地址和模型名称";case 429:reason="服务商限流或额度不足；已暂停短时请求，请稍后重试并检查API额度";case 500...599:reason="服务暂时不可用，请稍后重试";default:reason="请检查接口、模型与密钥"}
        return "连接失败（HTTP \(status)）："+reason
    }
}
/// One gate for all AI entry points. Only successful results are kept, in RAM, for ten minutes.
actor AIRequestGate {
    static let shared=AIRequestGate()
    private struct Cached {let answer:String;let expires:Double;let scope:String;var accessed:Double}
    private var cache:[String:Cached]=[:]
    private var flights:[String:Task<String,Error>]=[:]
    private var activeScopes:Set<String>=[]
    private var nextAllowed:[String:Double]=[:]
    private let ttl:Double
    private let cooldown:Double
    private let maxEntries:Int
    private let now:@Sendable()->Double
    init(ttl:Double=600,cooldown:Double=3,maxEntries:Int=64,now:@escaping @Sendable()->Double={ProcessInfo.processInfo.systemUptime}){self.ttl=ttl;self.cooldown=cooldown;self.maxEntries=maxEntries;self.now=now}
    static func digest(_ value:String)->String{SHA256.hash(data:Data(value.utf8)).map{String(format:"%02x",$0)}.joined()}
    static func scope(endpoint:URL,key:String)->String {
        #if os(macOS)
        let user=NSUserName()
        #else
        let user="mobile-sandbox"
        #endif
        return digest("\(user)|\(endpoint.host?.lowercased() ?? "")|\(endpoint.port ?? 443)|"+digest(key))
    }
    static func identity(scope:String,endpoint:URL,model:String,system:String,prompt:String)->String{digest(scope+"|"+endpoint.absoluteString+"|"+model+"|"+system+"|"+prompt)}
    func response(identity:String,scope:String,operation:@escaping @Sendable()async throws->String)async throws->AIReply {
        let identity=Self.digest(scope+"|"+identity)
        let time=now();cache=cache.filter{$0.value.expires>time};nextAllowed=nextAllowed.filter{$0.value>time || activeScopes.contains($0.key)}
        if var hit=cache[identity],hit.scope==scope {hit.accessed=time;cache[identity]=hit;return AIReply(text:hit.answer,origin:.cache)}
        if let flight=flights[identity]{return AIReply(text:try await flight.value,origin:.shared)}
        guard !activeScopes.contains(scope) else{throw NoteError(text:"上一条AI请求仍在处理中，请等待完成；没有重复发送")}
        let wait=(nextAllowed[scope] ?? 0)-time
        guard wait<=0 else{throw NoteError(text:"请求过于频繁，请等待\(max(1,Int(ceil(wait))))秒再试；没有发送新请求")}
        activeScopes.insert(scope);nextAllowed[scope]=time+cooldown
        let flight=Task{try await operation()};flights[identity]=flight
        defer {flights[identity]=nil;activeScopes.remove(scope)}
        do {
            let text=try await flight.value
            guard !text.isEmpty,text.utf8.count<=1_000_000 else{throw NoteError(text:"AI返回内容为空或过大")}
            cache[identity]=Cached(answer:text,expires:now()+ttl,scope:scope,accessed:now())
            while cache.count>maxEntries || cache.values.reduce(0,{$0+$1.answer.utf8.count})>4_000_000 {guard let oldest=cache.min(by:{$0.value.accessed<$1.value.accessed})?.key else{break};cache[oldest]=nil}
            return AIReply(text:text,origin:.network)
        } catch {
            if let failure=error as? AIServiceFailure,failure.status==429 {nextAllowed[scope]=now()+min(600,max(10,failure.retryAfter))}
            throw error
        }
    }
    func clearCache(scope:String){cache=cache.filter{$0.value.scope != scope}}
}
