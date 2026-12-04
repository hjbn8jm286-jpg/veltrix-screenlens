import Foundation
@main struct CatalogCheck {
    @MainActor static func main() {
        let suite="ScreenLens.CatalogTest."+UUID().uuidString
        let defaults=UserDefaults(suiteName:suite)!
        defer { defaults.removePersistentDomain(forName:suite) }
        let catalog=ApplicationCatalog(defaults:defaults)
        let ai=LocalApplication(id:"ai",name:"Claude",url:URL(fileURLWithPath:"/tmp/a.app"),category:"AI")
        let notes=LocalApplication(id:"notes",name:"Notes",url:URL(fileURLWithPath:"/tmp/n.app"),category:"笔记")
        let other=LocalApplication(id:"other",name:"Example",url:URL(fileURLWithPath:"/tmp/o.app"),category:"其他")
        catalog.applications=[ai,notes,other]
        precondition(catalog.pinned.count==2)
        catalog.update(ai) { $0.pinned=false }
        precondition(!catalog.pinned.contains(where:{$0.id==ai.id}))
        catalog.update(other) { $0.pinned=true }
        catalog.move(other,by:-1)
        precondition(catalog.pinned.first?.id==other.id)
        catalog.update(notes) { $0.hidden=true }
        precondition(catalog.pinned.count==1)
        let restored=ApplicationCatalog(defaults:defaults);restored.applications=[ai,notes,other]
        precondition(restored.pinned.map(\.id)==[other.id])
        restored.update(ai) { $0.opens=10 }
        precondition(restored.recommended.first?.id==ai.id)
        precondition(ApplicationCatalog.classify("ChatGPT",id:"com.openai.chat") == "AI")
        precondition(ApplicationCatalog.classify("Passwords",id:"com.apple.Passwords") == "其他")
        precondition(ApplicationCatalog.classify("QQLive",id:"com.tencent.tenvideo") == "其他")
        precondition(!ApplicationCatalog.installedApps().isEmpty)
        print("PASS: app discovery, category defaults, unpin/hide, reorder, persisted preferences, usage ranking")
    }
}
