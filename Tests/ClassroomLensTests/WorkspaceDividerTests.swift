import AppKit
import XCTest
@testable import ClassroomLens

@MainActor final class WorkspaceDividerTests: XCTestCase {
    func testMouseDragInWindowCoordinatesAndAccessibility() throws {
        for direction in [WorkspaceDivider.Direction.width, .height] {
            let handle = WorkspaceDivider.Handle(frame: NSRect(x: 0, y: 0, width: 10, height: 10))
            handle.value = 240
            handle.direction = direction
            var values: [CGFloat] = [], ended: [Bool] = []
            handle.apply = { value, end in values.append(value); ended.append(end); handle.value = value }
            func event(_ type: NSEvent.EventType, _ x: CGFloat, _ y: CGFloat) throws -> NSEvent {
                try XCTUnwrap(NSEvent.mouseEvent(with: type, location: NSPoint(x: x, y: y), modifierFlags: [],
                    timestamp: 0, windowNumber: 0, context: nil, eventNumber: 0, clickCount: 1, pressure: 1))
            }
            handle.mouseDown(with: try event(.leftMouseDown, 400, 300))
            handle.mouseDragged(with: try event(.leftMouseDragged, 330, 270))
            for index in 0..<15 {
                handle.mouseDragged(with: try event(.leftMouseDragged, 329 - CGFloat(index), 269 - CGFloat(index)))
            }
            handle.frame.origin = NSPoint(x: 200, y: 200)
            handle.mouseUp(with: try event(.leftMouseUp, 300, 260))
            RunLoop.current.run(until: Date().addingTimeInterval(0.02))
            XCTAssertEqual(values, direction == .width ? [310, 340] : [270, 280])
            XCTAssertEqual(ended, [false, true])
            XCTAssertTrue(handle.accessibilityPerformIncrement())
            XCTAssertTrue(handle.accessibilityPerformDecrement())
            XCTAssertEqual(values.last, direction == .width ? 340 : 280)
            handle.apply = nil
        }
    }
}
