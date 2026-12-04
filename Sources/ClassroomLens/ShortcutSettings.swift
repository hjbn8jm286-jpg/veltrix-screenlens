import SwiftUI
import AppKit

struct ShortcutBinding:Codable,Equatable {
    var key:String
    var flags:Int // command=1, shift=2, option=4, control=8
    var modifiers:EventModifiers {var value:EventModifiers=[];if flags&1 != 0{value.insert(.command)};if flags&2 != 0{value.insert(.shift)};if flags&4 != 0{value.insert(.option)};if flags&8 != 0{value.insert(.control)};return value}
    var label:String {guard !key.isEmpty else{return "未设置"};return (flags&8 != 0 ? "⌃":"")+(flags&4 != 0 ? "⌥":"")+(flags&2 != 0 ? "⇧":"")+(flags&1 != 0 ? "⌘":"")+key.uppercased()}
}
struct ShortcutDescriptor:Identifiable {
    let id:String,title:String
    let initial:ShortcutBinding?
    init(_ id:String,_ title:String,_ key:String?=nil,_ flags:Int=1){self.id=id;self.title=title;initial=key.map{ShortcutBinding(key:$0,flags:flags)}}
}
final class ShortcutRegistry:ObservableObject {
    static let shared=ShortcutRegistry()
    static let commands:[ShortcutDescriptor]=[
        .init("settings","设置…",","),.init("find","查找…","f"),.init("next","查找下一个","g"),.init("previous","查找上一个","g",3),.init("selection","使用所选内容查找","e"),.init("pasteNotes","粘贴到课堂笔记","v",5),
        .init("open","打开图片…","o"),.init("save","保存课堂图片…","s"),.init("import","导入课堂笔记…","o",3),.init("export","导出课堂笔记…","e",3),.init("print","打印当前画面…","p"),
        .init("tab1","课堂笔记","1",9),.init("tab2","知识库","2",9),.init("tab3","题库","3",9),.init("tab4","应用与文件","4",9),.init("tab5","设置","5",9),.init("ai","AI连接与校对…","a",5),
        .init("record","开始 / 停止课堂录制","r",3),.init("view1","定位画面1","1",5),.init("view2","定位画面2","2",5),.init("tools","画面工具","i",5),
        .init("tools-devices","连接设备…"),.init("tools-framing","取景与布局…"),.init("tools-quality","画质增强…"),.init("tools-repair","遮挡补全…"),.init("tools-scenes","场景记忆…"),
        .init("annotate","开启 / 关闭实时批注","b",3),.init("undoInk","撤销上笔批注","z",5),.init("clearInk","清除批注"),.init("manual","手动取景"),.init("perspective","四角矫正"),.init("rotate","旋转90°"),
        .init("display-fit","自适应"),.init("display-fill","填满裁切"),.init("display-stretch","拉伸铺满"),.init("resetPicture","恢复原始"),
        .init("freeze","冻结 / 恢复实时","f",3),.init("auto","自动取景","a",3),.init("ocr","提取文字","t",3),.init("ocrCopy","提取当前帧文字并复制","t",5),.init("zoomIn","放大画面","="),.init("zoomOut","缩小画面","-"),.init("zoomReset","画面实际大小","0"),.init("copy","复制课堂图片","c",3),.init("fullScreen","进入 / 退出全屏","f",9)
    ]
    private let defaults:UserDefaults
    @Published private var overrides:[String:ShortcutBinding]=[:]
    init(defaults:UserDefaults = .standard){self.defaults=defaults;if let data=defaults.data(forKey:"classroom.shortcuts"),let values=try? JSONDecoder().decode([String:ShortcutBinding].self,from:data){overrides=values}}
    func binding(_ id:String)->ShortcutBinding?{if let value=overrides[id]{return value.key.isEmpty ? nil:value};return Self.commands.first{$0.id==id}?.initial}
    func shortcut(_ id:String)->KeyboardShortcut?{guard let value=binding(id),value.key.count==1,let key=value.key.first else{return nil};return KeyboardShortcut(KeyEquivalent(key),modifiers:value.modifiers)}
    func title(_ id:String)->String{Self.commands.first{$0.id==id}?.title ?? id}
    func assign(_ value:ShortcutBinding?,to id:String)throws {
        guard Self.commands.contains(where:{$0.id==id}) else{return}
        if let value {
            guard value.key.count==1,value.flags&9 != 0 else{throw NoteError(text:"请使用包含⌘或⌃的组合键")}
            let key=value.key.lowercased(),flags=value.flags
            if ["c","v","x","a","z","q","w","h","m"].contains(key),flags==1 || (key=="z" && flags==3){throw NoteError(text:"此组合键属于macOS标准编辑或窗口操作，请选择其他组合")}
            if key==" " || key=="\t" || key=="\u{1b}" || (key=="q" && flags==9){throw NoteError(text:"此组合键由macOS系统保留")}
            let protected:[String:String]=["1:f":"find","1:g":"next","3:g":"previous","1:e":"selection","1:,":"settings","1:o":"open","1:s":"save","1:p":"print","9:f":"fullScreen"]
            if let owner=protected["\(flags):\(key)"],owner != id{throw NoteError(text:"此组合键用于系统标准操作："+title(owner))}
            if let conflict=Self.commands.first(where:{$0.id != id && binding($0.id)==value}){throw NoteError(text:"快捷键重复："+conflict.title)}
        }
        overrides[id]=value ?? ShortcutBinding(key:"",flags:0);persist()
    }
    func reset(){overrides=[:];persist()}
    private func persist(){if let data=try? JSONEncoder().encode(overrides){defaults.set(data,forKey:"classroom.shortcuts")}}
}
struct ShortcutSettings:View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject private var registry=ShortcutRegistry.shared
    @State private var command="record"
    @State private var status="点击快捷键框，然后按下新的组合键"
    var body:some View {
        let _ = interfaceLocale
        
        VStack(alignment:.leading,spacing:10){
            Picker("选择功能",selection:$command){ForEach(ShortcutRegistry.commands){item in Text(LocalizedStringKey(item.title)).tag(item.id)}}
            ShortcutCapture(binding:registry.binding(command)){value in do{try registry.assign(value,to:command);status="已保存，即时生效"}catch{status=error.localizedDescription}}.frame(height:34)
            HStack{Button("清除本项"){try? registry.assign(nil,to:command)};Button("恢复全部默认"){registry.reset();status="已恢复默认快捷键"}}
            Text(L(status)).font(.caption).foregroundStyle(.secondary)
            Text("⌘C/V/X/A/Z、⌘⇧Z等标准编辑键保持系统行为；重复组合键会被拒绝。").font(.caption).foregroundStyle(.secondary)
        }
    }
}
struct ShortcutCapture:NSViewRepresentable {
    var binding:ShortcutBinding?
    var capture:(ShortcutBinding?)->Void
    func makeNSView(context:Context)->ShortcutCaptureField{let field=ShortcutCaptureField();field.isEditable=false;field.isSelectable=false;field.isBezeled=true;field.alignment = .center;field.focusRingType = .exterior;field.capture=capture;return field}
    func updateNSView(_ view:ShortcutCaptureField,context:Context){view.stringValue=binding.map { L($0.label) } ?? L("点击设置快捷键");view.capture=capture}
}
final class ShortcutCaptureField:NSTextField {
    var capture:((ShortcutBinding?)->Void)?
    private var monitor:Any?
    override func viewDidMoveToWindow(){super.viewDidMoveToWindow();if let monitor{NSEvent.removeMonitor(monitor);self.monitor=nil};guard window != nil else{return};monitor=NSEvent.addLocalMonitorForEvents(matching:.keyDown){[weak self] event in guard let self,self.window?.firstResponder === self else{return event};self.record(event);return nil}}
    deinit{if let monitor{NSEvent.removeMonitor(monitor)}}
    override var acceptsFirstResponder:Bool{true}
    override func mouseDown(with event:NSEvent){window?.makeFirstResponder(self)}
    override func performKeyEquivalent(with event:NSEvent)->Bool{guard window?.firstResponder === self else{return false};record(event);return true}
    override func keyDown(with event:NSEvent){record(event)}
    private func record(_ event:NSEvent){if event.keyCode==53{window?.makeFirstResponder(nil);return};if event.keyCode==51 || event.keyCode==117{capture?(nil);return};guard let key=event.charactersIgnoringModifiers?.lowercased(),key.count==1 else{return};let modifiers=event.modifierFlags;let flags=(modifiers.contains(.command) ? 1:0)|(modifiers.contains(.shift) ? 2:0)|(modifiers.contains(.option) ? 4:0)|(modifiers.contains(.control) ? 8:0);capture?(ShortcutBinding(key:key,flags:flags))}
}
