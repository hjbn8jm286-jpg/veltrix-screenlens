import XCTest
import AppKit
import AVFoundation
@testable import ClassroomLens

final class RecordingAndShortcutTests:XCTestCase {
    func testCustomShortcutsPersistAndRejectCollisions()throws {
        let suite="ScreenLensTests.Shortcuts."+UUID().uuidString
        let defaults=UserDefaults(suiteName:suite)!
        defer{defaults.removePersistentDomain(forName:suite)}
        // Isolated preferences never alter the user's actual shortcuts.
        defaults.removeObject(forKey:"classroom.shortcuts")
        let registry=ShortcutRegistry(defaults:defaults)
        let custom=ShortcutBinding(key:"k",flags:3)
        try registry.assign(custom,to:"record")
        XCTAssertEqual(ShortcutRegistry(defaults:defaults).binding("record"),custom)
        XCTAssertThrowsError(try registry.assign(ShortcutBinding(key:"c",flags:1),to:"record"))
        XCTAssertThrowsError(try registry.assign(custom,to:"tools"))
        try registry.assign(nil,to:"record");XCTAssertNil(registry.shortcut("record"))
        registry.reset();XCTAssertEqual(registry.binding("record"),ShortcutBinding(key:"r",flags:3))
        defaults.removeObject(forKey:"classroom.shortcuts")
    }
    @MainActor func testMissingVideoFailsBeforeCreatingFolder()async throws {
        let root=FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at:root,withIntermediateDirectories:true);defer{try? FileManager.default.removeItem(at:root)}
        let preferences=UserDefaults(suiteName:"ScreenLensTests.Record."+UUID().uuidString)!
        let recorder=LectureRecorder(preferences:preferences);recorder.environment=false
        await recorder.start(image:nil,destinationFolder:root)
        XCTAssertFalse(recorder.recording);XCTAssertFalse(recorder.finishing);XCTAssertNil(recorder.lastFolder)
        XCTAssertTrue(try FileManager.default.contentsOfDirectory(atPath:root.path).isEmpty)
        XCTAssertTrue(recorder.status.contains("没有可录制画面"))
    }
    @MainActor func testRecordingCompletesAndCanBeFoundAfterRelaunch()async throws {
        let root=FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at:root,withIntermediateDirectories:true);defer{try? FileManager.default.removeItem(at:root)}
        let preferences=UserDefaults(suiteName:"ScreenLensTests.Record."+UUID().uuidString)!
        let recorder=LectureRecorder(preferences:preferences);recorder.environment=false
        let ctx=CGContext(data:nil,width:640,height:360,bitsPerComponent:8,bytesPerRow:0,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)!
        ctx.setFillColor(CGColor(red:0,green:0.3,blue:1,alpha:1));ctx.fill(CGRect(x:0,y:0,width:640,height:360))
        let image=NSImage(cgImage:ctx.makeImage()!,size:NSSize(width:640,height:360))
        await recorder.start(image:image,sourceSlot:2,sourceName:"测试画面2",destinationFolder:root)
        XCTAssertTrue(recorder.recording,recorder.status);XCTAssertEqual(recorder.pictureSlot,2)
        for _ in 0..<10 {recorder.appendPicture(image);try await Task.sleep(for:.milliseconds(80))}
        recorder.stop()
        for _ in 0..<100 where recorder.finishing{try await Task.sleep(for:.milliseconds(30))}
        XCTAssertFalse(recorder.finishing);XCTAssertTrue(recorder.status.contains("录制已保存"),recorder.status)
        let file=try XCTUnwrap(recorder.lastFile);XCTAssertTrue(FileManager.default.fileExists(atPath:file.path))
        let duration=try await AVURLAsset(url:file).load(.duration);XCTAssertGreaterThan(duration.seconds,0.6)
        let reopened=LectureRecorder(preferences:preferences);XCTAssertEqual(reopened.lastFile,file)
    }
}
