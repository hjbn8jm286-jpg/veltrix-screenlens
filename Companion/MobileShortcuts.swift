import SwiftUI

struct MobileKey:Codable,Equatable {var key:String;var flags:Int}
@MainActor final class MobileShortcuts:ObservableObject {
    static let shared=MobileShortcuts()
    static let commands=[("freeze","冻结 / 恢复实时"),("ocr","提取文字"),("record","开始 / 停止课堂录制"),("fullScreen","进入全屏"),("tools","画面工具"),("import","导入笔记")]
    private static let defaults:[String:MobileKey]=["freeze":.init(key:"f",flags:3),"ocr":.init(key:"t",flags:3),"record":.init(key:"r",flags:3),"fullScreen":.init(key:"f",flags:9),"tools":.init(key:"i",flags:5),"import":.init(key:"o",flags:1)]
    @Published private var overrides:[String:MobileKey]=[:]
    init(){if let data=UserDefaults.standard.data(forKey:"mobile.shortcuts"),let values=try? JSONDecoder().decode([String:MobileKey].self,from:data){overrides=values}}
    func binding(_ id:String)->MobileKey{overrides[id] ?? Self.defaults[id] ?? .init(key:"",flags:1)}
    func shortcut(_ id:String)->KeyboardShortcut?{let value=binding(id);guard value.key.count==1,let key=value.key.first else{return nil};var flags:EventModifiers=[];if value.flags&1 != 0{flags.insert(.command)};if value.flags&2 != 0{flags.insert(.shift)};if value.flags&4 != 0{flags.insert(.option)};if value.flags&8 != 0{flags.insert(.control)};return KeyboardShortcut(KeyEquivalent(key),modifiers:flags)}
    func assign(_ value:MobileKey,to id:String)throws{
        let value=MobileKey(key:value.key.lowercased(),flags:value.flags)
        if !value.key.isEmpty{guard value.key.utf8.count==1,value.flags&9 != 0 else{throw NoteError(text:"请使用单个英文字母、数字或符号，并包含Command或Control")};let protected:Set<String>=["1:c","1:v","1:x","1:a","1:z","3:z","1:f","1:g","3:g","1:q","1:w","1:h","1: "];guard !protected.contains("\(value.flags):\(value.key)") else{throw NoteError(text:"此组合保留给系统编辑与窗口操作")};for (command,_) in Self.commands where command != id{guard binding(command) != value else{throw NoteError(text:"此组合已分配给其他功能")}}}
        overrides[id]=value;UserDefaults.standard.set(try JSONEncoder().encode(overrides),forKey:"mobile.shortcuts")
    }
    func restore(){overrides=[:];UserDefaults.standard.removeObject(forKey:"mobile.shortcuts")}
}
struct MobileShortcutSettings:View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject private var registry=MobileShortcuts.shared
    @State private var command="freeze"
    @State private var key=""
    @State private var flags=1
    @State private var status=""
    private func modifier(_ title:String,_ mask:Int)->some View{Toggle(title,isOn:Binding(get:{flags&mask != 0},set:{if $0{flags |= mask}else{flags &= ~mask}}))}
    var body:some View{
        let _ = interfaceLocale
        Section("自定义快捷键（外接键盘）"){Picker("功能",selection:$command){ForEach(MobileShortcuts.commands,id:\.0){id,title in Text(LocalizedStringKey(title)).tag(id)}}.onChange(of:command){_,value in let binding=registry.binding(value);key=binding.key;flags=binding.flags};TextField("单个按键",text:$key).textInputAutocapitalization(.never).autocorrectionDisabled();modifier("Command ⌘",1);modifier("Shift ⇧",2);modifier("Option ⌥",4);modifier("Control ⌃",8);Button("保存快捷键"){do{try registry.assign(.init(key:key,flags:flags),to:command);status="快捷键已保存"}catch{status=error.localizedDescription}};Button("清除本项"){do{try registry.assign(.init(key:"",flags:1),to:command);key="";status="此快捷键已清除"}catch{status=error.localizedDescription}};Button("恢复全部默认"){registry.restore();let binding=registry.binding(command);key=binding.key;flags=binding.flags};Text(L(status)).font(.caption);Text("复制、粘贴、撤销、全选与查找由系统文本编辑器处理。双画面时快捷键作用于当前操作画面。").font(.caption).foregroundStyle(.secondary)}.onAppear{let binding=registry.binding(command);key=binding.key;flags=binding.flags}}
}
