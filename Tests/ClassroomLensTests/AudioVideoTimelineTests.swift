import XCTest
import AppKit
import AVFoundation
@testable import ClassroomLens

final class AudioVideoTimelineTests:XCTestCase {
    func testIndependentAudioTracksKeepVideoClockDuringPause()async throws {
        let folder=FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at:folder,withIntermediateDirectories:true);defer{try? FileManager.default.removeItem(at:folder)}
        let file=folder.appendingPathComponent("同步测试.mov"),mux=LectureMuxer()
        try mux.queue.sync{try mux.start(url:file,size:CGSize(width:320,height:180),audio:["环境人声","个人口述"],lossless:true)}
        let epoch=mux.epoch
        let context=CGContext(data:nil,width:320,height:180,bitsPerComponent:8,bytesPerRow:0,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)!
        context.setFillColor(CGColor(red:0,green:0.6,blue:1,alpha:1));context.fill(CGRect(x:0,y:0,width:320,height:180));let image=context.makeImage()!
        for index in 0..<6 {
            let time=CMTimeAdd(epoch,CMTime(value:Int64(index*4800),timescale:48000))
            let teacher=try pcm(time:time,frequency:440),personal=try pcm(time:time,frequency:880)
            mux.pause("个人口述",index>=2 && index<=3)
            mux.queue.async{mux.appendImage(image,hostTime:time);mux.appendAudio(teacher,name:"环境人声");mux.appendAudio(personal,name:"个人口述")}
            try await Task.sleep(for:.milliseconds(35))
        }
        try await Task.sleep(for:.milliseconds(100))
        try await withCheckedThrowingContinuation{(continuation:CheckedContinuation<Void,Error>) in mux.queue.async{mux.finish{continuation.resume(with:$0)}}}
        let asset=AVURLAsset(url:file),audio=try await asset.loadTracks(withMediaType:.audio),video=try await asset.loadTracks(withMediaType:.video)
        XCTAssertEqual(audio.count,2);XCTAssertEqual(video.count,1)
        let first=try await audio[0].load(.timeRange),second=try await audio[1].load(.timeRange),picture=try await video[0].load(.timeRange)
        XCTAssertEqual(first.start.seconds,second.start.seconds,accuracy:0.001)
        XCTAssertEqual(first.duration.seconds,second.duration.seconds,accuracy:0.001)
        XCTAssertGreaterThan(first.duration.seconds,0.5)
        XCTAssertLessThan(abs(first.start.seconds-picture.start.seconds),0.04)
        XCTAssertLessThan(abs(first.end.seconds-picture.end.seconds),0.12)
    }
    private func pcm(time:CMTime,frequency:Double)throws->CMSampleBuffer {
        let count=4800
        var description=AudioStreamBasicDescription(mSampleRate:48000,mFormatID:kAudioFormatLinearPCM,mFormatFlags:kAudioFormatFlagIsSignedInteger|kAudioFormatFlagIsPacked,mBytesPerPacket:2,mFramesPerPacket:1,mBytesPerFrame:2,mChannelsPerFrame:1,mBitsPerChannel:16,mReserved:0)
        var format:CMAudioFormatDescription?
        XCTAssertEqual(CMAudioFormatDescriptionCreate(allocator:kCFAllocatorDefault,asbd:&description,layoutSize:0,layout:nil,magicCookieSize:0,magicCookie:nil,extensions:nil,formatDescriptionOut:&format),noErr)
        let values=(0..<count).map{Int16(sin(Double($0)*2*Double.pi*frequency/48000)*6000)}
        var block:CMBlockBuffer?
        XCTAssertEqual(CMBlockBufferCreateWithMemoryBlock(allocator:kCFAllocatorDefault,memoryBlock:nil,blockLength:count*2,blockAllocator:kCFAllocatorDefault,customBlockSource:nil,offsetToData:0,dataLength:count*2,flags:0,blockBufferOut:&block),noErr)
        let memory=try XCTUnwrap(block)
        values.withUnsafeBytes{bytes in _ = CMBlockBufferReplaceDataBytes(with:bytes.baseAddress!,blockBuffer:memory,offsetIntoDestination:0,dataLength:count*2)}
        var timing=CMSampleTimingInfo(duration:CMTime(value:1,timescale:48000),presentationTimeStamp:time,decodeTimeStamp:.invalid),size=2
        var sample:CMSampleBuffer?
        XCTAssertEqual(CMSampleBufferCreateReady(allocator:kCFAllocatorDefault,dataBuffer:memory,formatDescription:try XCTUnwrap(format),sampleCount:count,sampleTimingEntryCount:1,sampleTimingArray:&timing,sampleSizeEntryCount:1,sampleSizeArray:&size,sampleBufferOut:&sample),noErr)
        return try XCTUnwrap(sample)
    }
}
