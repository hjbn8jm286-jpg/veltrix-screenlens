import SwiftUI
import AppKit

/// Native selectable text: Command-A/C, native Find, word selection and keyboard navigation.
struct NativeReadingText:NSViewRepresentable {
    let text:String
    var markdown=false
    func makeCoordinator()->Coordinator{Coordinator()}
    func makeNSView(context:Context)->NSScrollView {
        let scroll=NSScrollView();scroll.hasVerticalScroller=true;scroll.drawsBackground=false;scroll.findBarPosition = .aboveContent
        let editor=NSTextView();editor.isEditable=false;editor.isSelectable=true;editor.isRichText=true;editor.drawsBackground=false;editor.usesFindBar=true;editor.isVerticallyResizable=true;editor.isHorizontallyResizable=false;editor.autoresizingMask=[.width];editor.textContainer?.widthTracksTextView=true;editor.textContainerInset=NSSize(width:8,height:10);scroll.documentView=editor;context.coordinator.editor=editor;return scroll
    }
    func updateNSView(_ scroll:NSScrollView,context:Context){
        guard let editor=scroll.documentView as? NSTextView,context.coordinator.value != text else{return};context.coordinator.value=text
        let value:NSMutableAttributedString
        if markdown,let parsed=try? AttributedString(markdown:text,options:.init(interpretedSyntax:.inlineOnlyPreservingWhitespace)){value=NSMutableAttributedString(attributedString:NSAttributedString(parsed))}else{value=NSMutableAttributedString(string:text)}
        value.addAttributes([.font:NSFont.systemFont(ofSize:14),.foregroundColor:NSColor.labelColor],range:NSRange(location:0,length:value.length));editor.textStorage?.setAttributedString(value)
    }
    final class Coordinator:NSObject {
        weak var editor:NSTextView?
        var value:String?
        private var observer:NSObjectProtocol?
        override init(){super.init();observer=NotificationCenter.default.addObserver(forName:.classroomFind,object:nil,queue:.main){[weak self] note in guard let editor=self?.editor,editor.window?.isKeyWindow==true else{return};editor.window?.makeFirstResponder(editor);let item=NSMenuItem();switch note.object as? String{case "next":item.tag=NSTextFinder.Action.nextMatch.rawValue;case "previous":item.tag=NSTextFinder.Action.previousMatch.rawValue;case "selection":item.tag=NSTextFinder.Action.setSearchString.rawValue;default:item.tag=NSTextFinder.Action.showFindInterface.rawValue};editor.performFindPanelAction(item)}}
        deinit{if let observer{NotificationCenter.default.removeObserver(observer)}}
    }
}
