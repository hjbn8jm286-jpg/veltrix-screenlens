import AppKit
import SwiftUI

/// Native editors own normal paste. In a read-only workspace, paste is routed into classroom notes.
struct NativePasteBridge:NSViewRepresentable {
    func makeNSView(context:Context)->Surface{Surface()}
    func updateNSView(_ view:Surface,context:Context){}
    final class Surface:NSView {
        private var monitor:Any?
        override func hitTest(_ point:NSPoint)->NSView?{nil}
        override func viewDidMoveToWindow(){
            super.viewDidMoveToWindow();if let monitor{NSEvent.removeMonitor(monitor);self.monitor=nil};guard window != nil else{return}
            monitor=NSEvent.addLocalMonitorForEvents(matching:.keyDown){[weak self] event in
                guard let self,let ownWindow=self.window,(event.window === ownWindow || event.window?.sheetParent === ownWindow),NSApp.modalWindow==nil,event.charactersIgnoringModifiers?.lowercased()=="v",event.modifierFlags.intersection([.command,.control,.option,.shift]) == .command else{return event}
                let responder=event.window?.firstResponder
                if responder is ShortcutCaptureField{return event}
                if let editor=responder as? NSTextView,editor.isEditable{return event}
                if let field=responder as? NSTextField,field.isEditable{return event}
                let board=NSPasteboard.general
                guard board.canReadObject(forClasses:[NSURL.self],options:[.urlReadingFileURLsOnly:true]) || board.string(forType:.string) != nil || board.availableType(from:[.png,.tiff]) != nil else{return event}
                NotificationCenter.default.post(name:.classroomNoteAction,object:"paste");return nil
            }
        }
        deinit{if let monitor{NSEvent.removeMonitor(monitor)}}
    }
}
