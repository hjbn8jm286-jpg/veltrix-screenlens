import XCTest
import AVFoundation
import AppKit
import MedCoreCore
@testable import ClassroomLens

final class LectureTests:XCTestCase {
    func temporary()throws->URL{let url=FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString);try FileManager.default.createDirectory(at:url,withIntermediateDirectories:true);return url}
    func audio(_ time:CMTime,frequency:Double=440,amplitude:Double=0.3)throws->CMSampleBuffer {
        let count=4800;var pcm=(0..<count).map{Int16(sin(Double($0)*2*Double.pi*frequency/48000)*amplitude*32767)}
        var block:CMBlockBuffer?;XCTAssertEqual(CMBlockBufferCreateWithMemoryBlock(allocator:kCFAllocatorDefault,memoryBlock:nil,blockLength:count*2,blockAllocator:kCFAllocatorDefault,customBlockSource:nil,offsetToData:0,dataLength:count*2,flags:0,blockBufferOut:&block),noErr)
        pcm.withUnsafeMutableBytes{_ = CMBlockBufferReplaceDataBytes(with:$0.baseAddress!,blockBuffer:block!,offsetIntoDestination:0,dataLength:count*2)}
        var asbd=AudioStreamBasicDescription(mSampleRate:48000,mFormatID:kAudioFormatLinearPCM,mFormatFlags:kAudioFormatFlagIsSignedInteger|kAudioFormatFlagIsPacked,mBytesPerPacket:2,mFramesPerPacket:1,mBytesPerFrame:2,mChannelsPerFrame:1,mBitsPerChannel:16,mReserved:0)
        var format:CMAudioFormatDescription?;XCTAssertEqual(CMAudioFormatDescriptionCreate(allocator:kCFAllocatorDefault,asbd:&asbd,layoutSize:0,layout:nil,magicCookieSize:0,magicCookie:nil,extensions:nil,formatDescriptionOut:&format),noErr)
        var timing=CMSampleTimingInfo(duration:CMTime(value:1,timescale:48000),presentationTimeStamp:time,decodeTimeStamp:.invalid),size=2
        var sample:CMSampleBuffer?;XCTAssertEqual(CMSampleBufferCreateReady(allocator:kCFAllocatorDefault,dataBuffer:block,formatDescription:format,sampleCount:count,sampleTimingEntryCount:1,sampleTimingArray:&timing,sampleSizeEntryCount:1,sampleSizeArray:&size,sampleBufferOut:&sample),noErr);return sample!
    }
    func testSynchronizedIndependentTracksAndPause()async throws {
        let folder=try temporary();defer{try? FileManager.default.removeItem(at:folder)}
        let mux=LectureMuxer();let url=folder.appendingPathComponent("lecture.mov")
        try mux.queue.sync{try mux.start(url:url,size:CGSize(width:640,height:360),audio:["环境人声","个人口述"],lossless:true)}
        let base=CMClockGetTime(CMClockGetHostTimeClock())
        let ctx=CGContext(data:nil,width:640,height:360,bitsPerComponent:8,bytesPerRow:0,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)!;ctx.setFillColor(CGColor(red:0,green:0,blue:1,alpha:1));ctx.fill(CGRect(x:0,y:0,width:640,height:360));let image=ctx.makeImage()!
        for index in 0..<12 {
            let time=CMTimeAdd(base,CMTime(seconds:Double(index)/10,preferredTimescale:48000))
            if index==4{mux.pause("个人口述",true)};if index==7{mux.pause("个人口述",false)}
            let env=try audio(time,frequency:440),own=try audio(time,frequency:880)
            mux.queue.sync{mux.appendImage(image,hostTime:time);mux.appendAudio(env,name:"环境人声");mux.appendAudio(own,name:"个人口述")}
            try await Task.sleep(for:.milliseconds(35))
        }
        try await withCheckedThrowingContinuation{(continuation:CheckedContinuation<Void,Error>) in mux.queue.async{mux.finish{continuation.resume(with:$0)}}}
        let asset=AVURLAsset(url:url);let video=try await asset.loadTracks(withMediaType:.video),tracks=try await asset.loadTracks(withMediaType:.audio)
        XCTAssertEqual(video.count,1);XCTAssertEqual(tracks.count,2)
        let vr=try await video[0].load(.timeRange)
        for track in tracks{let range=try await track.load(.timeRange);XCTAssertLessThan(abs(range.start.seconds-vr.start.seconds),0.08);XCTAssertGreaterThan(range.end.seconds,1.0)}
        // Decode both tracks; a distinct tone in each proves the inputs were not mixed.
        var crossings:[Int]=[]
        for track in tracks {let reader=try AVAssetReader(asset:asset);let output=AVAssetReaderTrackOutput(track:track,outputSettings:[AVFormatIDKey:kAudioFormatLinearPCM,AVLinearPCMBitDepthKey:16,AVLinearPCMIsFloatKey:false,AVLinearPCMIsNonInterleaved:false]);reader.add(output);XCTAssertTrue(reader.startReading());var previous:Int16=0,crossing=0,samples=0
            while let sample=output.copyNextSampleBuffer(){if let block=CMSampleBufferGetDataBuffer(sample){var data=Data(count:CMBlockBufferGetDataLength(block));let byteCount=data.count;data.withUnsafeMutableBytes{_ = CMBlockBufferCopyDataBytes(block,atOffset:0,dataLength:byteCount,destination:$0.baseAddress!)};data.withUnsafeBytes{raw in for value in raw.bindMemory(to:Int16.self){if samples<14400{if previous<0 && value>=0{crossing+=1};previous=value};samples+=1}}}}
            XCTAssertEqual(reader.status,.completed);crossings.append(Int(Double(crossing)*48000/Double(min(14400,max(1,samples)))))
        }
        XCTAssertTrue(crossings.contains(where:{abs($0-440)<40}),"\(crossings)");XCTAssertTrue(crossings.contains(where:{abs($0-880)<100}),"\(crossings)")
    }
    @MainActor func testNoteImagesPaginateAndIncludeAnnotation()throws {
        let folder=try temporary();defer{try? FileManager.default.removeItem(at:folder)}
        let ctx=CGContext(data:nil,width:640,height:360,bitsPerComponent:8,bytesPerRow:0,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)!;ctx.setFillColor(CGColor(red:1,green:0,blue:0,alpha:1));ctx.fill(CGRect(x:0,y:0,width:640,height:360))
        let files=try NoteImageExporter.write(text:String(repeating:"神经解剖学课堂笔记，保留教师讲解与个人疑问。\n",count:250),illustrations:[ctx.makeImage()!],folder:folder)
        XCTAssertGreaterThan(files.count,1);let image=NSImage(contentsOf:files[0])!.cgImage(forProposedRect:nil,context:nil,hints:nil)!;XCTAssertEqual(image.width,1400);XCTAssertEqual(image.height,1980)
    }
    func testNoiseFilterKeepsClockAndSamples()throws {let source=try audio(CMTime(seconds:12,preferredTimescale:48000),frequency:40,amplitude:0.001);let result=VoiceNoiseFilter().process(source);XCTAssertEqual(CMSampleBufferGetPresentationTimeStamp(result),CMSampleBufferGetPresentationTimeStamp(source));XCTAssertEqual(CMSampleBufferGetNumSamples(result),4800);XCTAssertFalse(result === source)}
    func testMedCoreMatchingAndWrongAnswerUseSharedStore()async throws {
        let folder=try temporary();defer{try? FileManager.default.removeItem(at:folder)}
        let store=try Store(directory:folder)
        _ = try await store.importQuestions([ExchangeQuestion(textbook:"神经解剖",prompt:"三叉神经属于哪类神经？",options:["混合神经","纯运动神经"],answer:0,explanation:"三叉神经为混合神经")])
        try await store.saveKnowledge(KnowledgePoint(title:"三叉神经",body:"三叉神经分为眼神经、上颌神经、下颌神经",textbook:"神经解剖"))
        let bridge=ClassroomMedCore(directory:folder);let result=try await bridge.find(["三叉神经"])
        XCTAssertEqual(result.knowledge.count,1);XCTAssertEqual(result.questions.count,1)
        let question=try XCTUnwrap(result.questions.first)
        let correct=try await bridge.answer(question,selected:[1],text:"",selfReviewed:nil,elapsed:4)
        XCTAssertFalse(correct)
        let secondConnection=try Store(directory:folder);let mistake=try await secondConnection.isMistake(question.id),attempts=try await secondConnection.recentAttempts()
        XCTAssertTrue(mistake);XCTAssertEqual(attempts.count,1);XCTAssertEqual(attempts.first?.questionReference,question.id)
    }
    func testNativeEnlargementActuallyProducesMorePixels()throws {
        let ctx=CGContext(data:nil,width:640,height:360,bitsPerComponent:8,bytesPerRow:0,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)!
        ctx.setFillColor(CGColor(red:0,green:0,blue:1,alpha:1));ctx.fill(CGRect(x:0,y:0,width:640,height:360));ctx.setFillColor(CGColor(red:1,green:0,blue:0,alpha:1));ctx.fill(CGRect(x:0,y:0,width:320,height:180))
        let source=ctx.makeImage()!,upscaler=FrameUpscaler()
        for factor in [2,4] {let enlarged=upscaler.upscale(source,scale:factor,frozen:false);XCTAssertEqual(enlarged.width,640*factor);XCTAssertEqual(enlarged.height,360*factor)
            let original=NSBitmapImageRep(cgImage:source),output=NSBitmapImageRep(cgImage:enlarged)
            for point in [(50,50),(500,50),(50,300),(500,300)] {let a=try XCTUnwrap(original.colorAt(x:point.0,y:point.1)?.usingColorSpace(.deviceRGB)),b=try XCTUnwrap(output.colorAt(x:point.0*factor,y:point.1*factor)?.usingColorSpace(.deviceRGB));XCTAssertEqual(a.redComponent,b.redComponent,accuracy:0.08);XCTAssertEqual(a.blueComponent,b.blueComponent,accuracy:0.08)}
        }
        let (width,height)=FrameUpscaler.dimensions(width:3840,height:2160,scale:4,frozen:false);XCTAssertEqual(width,3840);XCTAssertEqual(height,2160)
    }
    func testRepairEndpointRejectsUnencryptedRemoteAndCredentials()throws {XCTAssertThrowsError(try TranscriptRepairAPI.endpoint("http://example.com/v1/chat/completions"));XCTAssertThrowsError(try TranscriptRepairAPI.endpoint("https://user:secret@example.com/api"));XCTAssertNoThrow(try TranscriptRepairAPI.endpoint("http://127.0.0.1:1234/v1/chat/completions"))}
}
