import AppKit
import XCTest
@testable import ClassroomLens

final class NoteEditorTests: XCTestCase {
    @MainActor func testLargeFontCompositionDuringFrameRefresh() {
        _ = NSApplication.shared
        let scroll = EditableNotes.NoteScrollView(frame: NSRect(x: 0, y: 0, width: 440, height: 190))
        let editor = EditableNotes.DropEditor()
        editor.isRichText = false
        editor.isVerticallyResizable = true
        scroll.documentView = editor
        scroll.tile()
        XCTAssertGreaterThanOrEqual(editor.frame.height, scroll.contentSize.height)
        editor.synchronize(text: "", pointSize: 32)
        editor.setMarkedText("ke", selectedRange: NSRange(location: 2, length: 0),
                             replacementRange: NSRange(location: NSNotFound, length: 0))
        editor.synchronize(text: "", pointSize: 32)
        XCTAssertTrue(editor.hasMarkedText())
        XCTAssertEqual(editor.string, "ke")
        editor.insertText("课", replacementRange: editor.markedRange())
        XCTAssertEqual(editor.string, "课")
        XCTAssertFalse(editor.hasMarkedText())
        XCTAssertEqual(editor.font?.pointSize, 32)
    }
}
