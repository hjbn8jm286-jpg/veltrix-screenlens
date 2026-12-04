import XCTest
@testable import ClassroomLens

final class LiveCaptionTests:XCTestCase {
    func testAudioIsBoundedAndOnlyDeliveredToTheSubscribedCamera() throws {
        let tx=CaptionAudioPort(), rx=CaptionAudioPort(), other=CaptionAudioPort()
        let video=Data("SLV1picture".utf8)
        let audio=Data(repeating:0x12,count:20_000)
        var received=Data(), otherSamples=Data()
        rx.demandChanged={tx.setPeerDemand($0)}
        let id=rx.listen{received.append($0)}
        let second=rx.listen{received.append($0)}
        rx.cancel(id)
        _=other.listen{otherSamples.append($0)}
        tx.offer(audio)
        let packet=tx.pack(video)
        XCTAssertEqual(rx.unpack(packet),video)
        XCTAssertEqual(received,audio.suffix(CaptionAudioPort.limit))
        XCTAssertTrue(otherSamples.isEmpty)
        tx.offer(audio)
        rx.cancel(second)
        XCTAssertFalse(tx.sending)
        XCTAssertEqual(tx.pack(video),video)
        tx.offer(audio)
        XCTAssertEqual(tx.pack(video),video)
        XCTAssertEqual(rx.unpack(packet),video)
        XCTAssertEqual(received.count,CaptionAudioPort.limit)
        XCTAssertNil(rx.unpack(Data("SLCA1".utf8)+Data([0,3,1,2,3,4])))
    }

    @MainActor func testCaptionsStartOffAndTranscriptModeNeverNeedsMicrophone() {
        let captions=LiveCaptions()
        XCTAssertNil(captions.source)
        captions.start(.transcript,slot:2,port:nil)
        captions.transcript("课堂上的第一句话")
        XCTAssertEqual(captions.slot,2)
        XCTAssertEqual(captions.line,"课堂上的第一句话")
        captions.stop()
        captions.transcript("下一句话")
        XCTAssertTrue(captions.line.isEmpty)
        captions.start(.remote,slot:1,port:nil)
        XCTAssertNil(captions.source)
        XCTAssertFalse(captions.failure.isEmpty)
    }

    @MainActor func testRecognizesRemoteSpeechOnThisMac() async throws {
        guard let path=ProcessInfo.processInfo.environment["LENS_CAPTION_FIXTURE"] else {throw XCTSkip("Requires 16 kHz mono signed PCM speech fixture")}
        let speech=try Data(contentsOf:URL(fileURLWithPath:path))
        let receiver=CaptionAudioPort(),sender=CaptionAudioPort(),captions=LiveCaptions()
        receiver.demandChanged={sender.setPeerDemand($0)}
        let defaults=UserDefaults.standard,key="classroom.language",previous=defaults.object(forKey:key)
        let language=ProcessInfo.processInfo.environment["LENS_CAPTION_LANGUAGE"] ?? "en"
        let expected=ProcessInfo.processInfo.environment["LENS_CAPTION_EXPECT"] ?? "class"
        defaults.set(language,forKey:key)
        defer {captions.stop();defaults.set(previous,forKey:key)}
        captions.start(.remote,slot:1,port:receiver)
        for _ in 0..<400 where !receiver.requested && captions.failure.isEmpty {try await Task.sleep(for:.milliseconds(100))}
        XCTAssertTrue(receiver.requested,captions.status+" "+captions.failure)
        guard receiver.requested else{return}
        var seen=""
        for i in stride(from:0,to:speech.count,by:1280) {
            sender.offer(speech.subdata(in:i..<min(i+1280,speech.count)))
            _=receiver.unpack(sender.pack(Data([42])))
            if !captions.line.isEmpty {seen=captions.line}
            try await Task.sleep(for:.milliseconds(40))
        }
        for _ in 0..<80 where !seen.lowercased().contains(expected) {
            if !captions.line.isEmpty {seen=captions.line}
            try await Task.sleep(for:.milliseconds(50))
        }
        XCTAssertTrue(seen.lowercased().contains(expected),"Recognized: "+seen+" "+captions.failure)
        print("Mac on-device captions: "+seen)
    }
}
