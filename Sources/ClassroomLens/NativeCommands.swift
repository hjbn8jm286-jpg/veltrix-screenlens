import SwiftUI
import AppKit

extension Notification.Name { static let classroomAction = Notification.Name("classroom.native.action"); static let classroomNoteAction = Notification.Name("classroom.note.action") }
extension Notification.Name {
    static let classroomWorkspaceTab=Notification.Name("classroom.workspace.tab")
    static let classroomFind=Notification.Name("classroom.find")
    static let classroomEditorFind=Notification.Name("classroom.editor.find")
    static let classroomLectureAction=Notification.Name("classroom.lecture.action")
}
struct ClassroomCommands: Commands {
    @AppStorage("classroom.language") private var language = "zh-Hans"
    @ObservedObject private var shortcuts=ShortcutRegistry.shared
    private func command(_ id:String,_ action:@escaping()->Void)->some View{Button(L(shortcuts.title(id)),action:action).keyboardShortcut(shortcuts.shortcut(id))}
    func send(_ action: String) { NotificationCenter.default.post(name: .classroomAction, object: action) }
    private func find(_ action:String?=nil){
        if let editor=NSApp.keyWindow?.firstResponder as? NSTextView,!editor.isFieldEditor {
            editor.usesFindBar=true;editor.enclosingScrollView?.findBarPosition = .aboveContent
            let item=NSMenuItem();switch action{case "next":item.tag=NSTextFinder.Action.nextMatch.rawValue;case "previous":item.tag=NSTextFinder.Action.previousMatch.rawValue;case "selection":item.tag=NSTextFinder.Action.setSearchString.rawValue;default:item.tag=NSTextFinder.Action.showFindInterface.rawValue};editor.performFindPanelAction(item)
        }else{NotificationCenter.default.post(name:.classroomFind,object:action)}
    }
    var body: some Commands {
        let _ = language
        CommandGroup(replacing:.appSettings){command("settings"){NotificationCenter.default.post(name:.classroomWorkspaceTab,object:"设置")}}
        CommandGroup(after:.pasteboard){command("find"){find()};command("next"){find("next")};command("previous"){find("previous")};command("selection"){find("selection")};command("pasteNotes"){NotificationCenter.default.post(name:.classroomNoteAction,object:"paste")}}
        CommandGroup(after:.newItem){command("open"){send("open")};command("save"){send("save")};command("import"){NotificationCenter.default.post(name:.classroomNoteAction,object:"import")};command("export"){NotificationCenter.default.post(name:.classroomNoteAction,object:"export")};command("print"){send("print")}}
        CommandMenu(L("工作区")){
            ForEach(Array(["课堂笔记","知识库","题库","应用与文件","设置"].enumerated()),id:\.offset){index,title in command("tab\(index+1)"){NotificationCenter.default.post(name:.classroomWorkspaceTab,object:title)}}
            Divider();command("ai"){NotificationCenter.default.post(name:.classroomNoteAction,object:"ai")}
        }
        CommandMenu(L("课堂")){
            command("record"){NotificationCenter.default.post(name:.classroomLectureAction,object:"toggle")};Divider()
            command("view1"){NotificationCenter.default.post(name:.classroomSelectView,object:1)};command("view2"){NotificationCenter.default.post(name:.classroomSelectView,object:2)};Divider()
            Menu(L("设备与画面工具")){ForEach(["tools","tools-devices","tools-framing","tools-quality","tools-repair","tools-scenes"],id:\.self){id in command(id){send(id)}}}
            Menu(L("批注")){ForEach(["annotate","undoInk","clearInk"],id:\.self){id in command(id){send(id)}}}
            Menu(L("取景与显示")){ForEach(["manual","perspective","rotate","display-fit","display-fill","display-stretch","resetPicture"],id:\.self){id in command(id){send(id)}}}
            ForEach(["freeze","auto","ocr","ocrCopy","zoomIn","zoomOut","zoomReset","copy"],id:\.self){id in command(id){send(id)}}
            Divider();command("fullScreen"){send("fullScreen")}
        }
    }
}
