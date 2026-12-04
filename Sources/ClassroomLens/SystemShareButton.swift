import SwiftUI
import AppKit

struct SystemShareButton: NSViewRepresentable {
    var title: String
    var items: () -> [Any]
    func makeCoordinator() -> Coordinator { Coordinator(items: items) }
    func makeNSView(context: Context) -> NSButton {
        let button = NSButton(title: L(title), target: context.coordinator, action: #selector(Coordinator.share(_:)))
        button.bezelStyle = .rounded
        return button
    }
    func updateNSView(_ button: NSButton, context: Context) {
        let _ = context.environment.locale
        button.title = L(title); context.coordinator.items = items
    }
    final class Coordinator: NSObject {
        var items: () -> [Any]
        init(items: @escaping () -> [Any]) { self.items = items }
        @objc func share(_ sender: NSButton) {
            let values = items()
            guard !values.isEmpty else { return }
            NSSharingServicePicker(items: values).show(relativeTo: sender.bounds, of: sender, preferredEdge: .minY)
        }
    }
}

struct AirDropButton:View {
    @Environment(\.locale) private var interfaceLocale
    var title="隔空投送"
    var items:()->[Any]
    @State private var error=""
    var body:some View {
        let _ = interfaceLocale
        
        Button {let values=AirDropTransfer.files(items());guard !values.isEmpty else{return};guard let service=NSSharingService(named:.sendViaAirDrop),service.canPerform(withItems:values) else{error="当前无法使用隔空投送，请检查 Wi-Fi、蓝牙和接收方可被发现设置。";return};service.perform(withItems:values)} label:{Label(LocalizedStringKey(title),systemImage:"airplayaudio")}
            .alert("隔空投送",isPresented:Binding(get:{!error.isEmpty},set:{if !$0{error=""}})){Button("好"){error=""}}message:{Text(L(error))}
    }
}

enum AirDropTransfer {
    static func encoded<T:Encodable>(_ value:T,name:String)->[Any]{
        do{return [try save(JSONEncoder().encode(value),name:name,extension:"json")]}catch{show(error);return []}
    }
    static func files(_ items:[Any])->[Any]{
        do{return try items.map{item in
            if let text=item as? String{return try save(Data(text.utf8),name:"课堂笔记",extension:"txt")}
            if let image=item as? NSImage,let cg=image.cgImage(forProposedRect:nil,context:nil,hints:nil),let data=NSBitmapImageRep(cgImage:cg).representation(using:.png,properties:[:]){return try save(data,name:"课堂画面",extension:"png")}
            return item
        }}catch{show(error);return []}
    }
    private static func save(_ data:Data,name:String,extension ext:String)throws->URL{
        let folder=FileManager.default.urls(for:.applicationSupportDirectory,in:.userDomainMask)[0].appendingPathComponent("ClassroomLens/AirDrop",isDirectory:true)
        try FileManager.default.createDirectory(at:folder,withIntermediateDirectories:true)
        let file=folder.appendingPathComponent(name+"-"+UUID().uuidString+"."+ext)
        try data.write(to:file,options:.atomic);return file
    }
    private static func show(_ error:Error){let alert=NSAlert();alert.messageText=L("无法准备隔空投送文件");alert.informativeText=error.localizedDescription;alert.runModal()}
}
