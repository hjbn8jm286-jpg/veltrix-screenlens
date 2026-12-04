import SwiftUI
import UniformTypeIdentifiers

struct MobileNoteEditor:UIViewRepresentable {
    @Binding var text:String
    var importFiles:([URL])->Void
    var importImage:(UIImage)->Void
    func makeCoordinator()->Coordinator{Coordinator(self)}
    func makeUIView(context:Context)->Editor{let view=Editor();view.font = .preferredFont(forTextStyle:.body);view.adjustsFontForContentSizeCategory=true;view.backgroundColor = .clear;view.delegate=context.coordinator;view.isFindInteractionEnabled=true;view.keyboardDismissMode = .interactive;view.imagePaste=importImage;view.filePaste=importFiles;return view}
    func updateUIView(_ view:Editor,context:Context){context.coordinator.parent=self;view.imagePaste=importImage;view.filePaste=importFiles;guard view.text != text else{return};let atEnd=NSMaxRange(view.selectedRange)>=view.text.utf16.count;let selection=view.selectedRange;view.text=text;let count=text.utf16.count;if atEnd{view.selectedRange=NSRange(location:count,length:0)}else{view.selectedRange=NSRange(location:min(selection.location,count),length:min(selection.length,max(0,count-min(selection.location,count))))}}
    final class Coordinator:NSObject,UITextViewDelegate {var parent:MobileNoteEditor;init(_ parent:MobileNoteEditor){self.parent=parent};func textViewDidChange(_ textView:UITextView){parent.text=textView.text}}
    final class Editor:UITextView {
        var imagePaste:((UIImage)->Void)?
        var filePaste:(([URL])->Void)?
        override func paste(_ sender:Any?){let board=UIPasteboard.general;if let urls=board.urls,urls.allSatisfy(\.isFileURL),!urls.isEmpty{filePaste?(urls);return};if let image=board.image{imagePaste?(image);return};super.paste(sender)}
    }
}
