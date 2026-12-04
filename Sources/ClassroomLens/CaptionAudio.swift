import AVFoundation
import Foundation

/// One connection, one caption subscriber. Only append sound after the peer requests
/// captions and the sender has explicitly enabled its microphone.
final class CaptionAudioPort {
    private let lock = NSLock()
    private var subscription: (UUID, (Data)->Void)?
    private var peerWantsAudio=false
    private var samples=Data()
    var demandChanged: ((Bool)->Void)?
    var peerDemandChanged: (() -> Void)?
    var requested: Bool {lock.withLock {subscription != nil}}
    var sending: Bool {lock.withLock {peerWantsAudio}}
    static let limit=16_000 // half a second of mono 16 kHz signed PCM
    private static let prefix=Data("SLCA1".utf8)

    func listen(_ callback:@escaping (Data)->Void) -> UUID {
        let id=UUID()
        lock.withLock {subscription=(id,callback)}
        demandChanged?(true)
        return id
    }
    func cancel(_ id:UUID) {
        let removed=lock.withLock { ()->Bool in
            guard subscription?.0 == id else{return false}
            subscription=nil;return true
        }
        if removed {demandChanged?(false)}
    }
    func setPeerDemand(_ wanted:Bool) {
        let changed=lock.withLock { ()->Bool in
            guard peerWantsAudio != wanted else{return false}
            peerWantsAudio=wanted;samples.removeAll();return true
        }
        if changed {peerDemandChanged?()}
    }
    func clearAudio(){lock.withLock {samples.removeAll()}}
    func offer(_ pcm:Data) {
        guard !pcm.isEmpty, pcm.count.isMultiple(of:2) else{return}
        lock.withLock {
            guard peerWantsAudio else{return}
            samples.append(pcm.suffix(Self.limit))
            if samples.count>Self.limit {samples.removeFirst(samples.count-Self.limit)}
        }
    }
    func pack(_ video:Data)->Data {
        let audio=lock.withLock { ()->Data in let bytes=samples;samples=Data();return bytes }
        guard !audio.isEmpty, video.count+audio.count+7<=12_000_000 else{return video}
        var result=Data();result.reserveCapacity(video.count+audio.count+7)
        result.append(Self.prefix);result.append(UInt8(audio.count>>8));result.append(UInt8(audio.count & 255))
        result.append(audio);result.append(video)
        return result
    }
    func unpack(_ data:Data)->Data? {
        guard data.starts(with:Self.prefix) else{return data}
        let bytes=data[data.startIndex...]
        guard bytes.count>7 else{return nil}
        let n=Int(bytes[bytes.startIndex+5])*256+Int(bytes[bytes.startIndex+6])
        guard n>0,n<=Self.limit,n.isMultiple(of:2),7+n<bytes.count else{return nil}
        let start=bytes.startIndex+7
        if let callback=lock.withLock({subscription?.1}) {callback(Data(bytes[start..<start+n]))}
        return Data(bytes[(start+n)...])
    }
}

/// Capture and resample on a separate serial queue. The camera session and the
/// recording session keep their own inputs and clocks.
final class CaptionMicrophone:NSObject,AVCaptureAudioDataOutputSampleBufferDelegate,@unchecked Sendable {
    private let queue=DispatchQueue(label:"classroom.captions.microphone",qos:.userInitiated)
    private let session=AVCaptureSession()
    private let target=AVAudioFormat(commonFormat:.pcmFormatInt16,sampleRate:16000,channels:1,interleaved:false)!
    private var converter:AVAudioConverter?
    private let deliver:(Data)->Void
    private let stopped=NSLock()
    private var cancelled=false
    private var observers=[NSObjectProtocol]()
    init(deliver:@escaping(Data)->Void){self.deliver=deliver}
    func start(onFailure:@escaping(String)->Void) async throws {
        guard await AVCaptureDevice.requestAccess(for:.audio) else{throw NoteError(text:"请在系统设置允许麦克风访问")}
        try await withCheckedThrowingContinuation { (continuation:CheckedContinuation<Void,Error>) in
            queue.async {
                do {
                    guard !self.stopped.withLock({self.cancelled}) else{throw CancellationError()}
                    guard let device=AVCaptureDevice.default(for:.audio) else{throw NoteError(text:"没有可用麦克风")}
                    let input=try AVCaptureDeviceInput(device:device),output=AVCaptureAudioDataOutput()
                    guard self.session.canAddInput(input),self.session.canAddOutput(output) else{throw NoteError(text:"没有可用麦克风")}
                    self.session.addInput(input);self.session.addOutput(output)
                    output.setSampleBufferDelegate(self,queue:self.queue)
                    for name in [AVCaptureSession.runtimeErrorNotification,AVCaptureSession.wasInterruptedNotification] {
                        self.observers.append(NotificationCenter.default.addObserver(forName:name,object:self.session,queue:nil){ _ in onFailure("麦克风已中断，请重新开启字幕") })
                    }
                    self.session.startRunning()
                    guard self.session.isRunning else{throw NoteError(text:"没有可用麦克风")}
                    continuation.resume()
                } catch {continuation.resume(throwing:error)}
            }
        }
    }
    func stop(){
        stopped.withLock {cancelled=true}
        queue.async {
            for observer in self.observers {NotificationCenter.default.removeObserver(observer)}
            self.observers.removeAll()
            if self.session.isRunning {self.session.stopRunning()}
            self.session.outputs.forEach {self.session.removeOutput($0)}
            self.session.inputs.forEach {self.session.removeInput($0)}
            self.converter=nil
        }
    }
    func captureOutput(_ output:AVCaptureOutput,didOutput sample:CMSampleBuffer,from connection:AVCaptureConnection) {
        guard !stopped.withLock({cancelled}),let description=sample.formatDescription,sample.numSamples>0 else{return}
        let format=AVAudioFormat(cmAudioFormatDescription:description)
        guard format.sampleRate>0,let buffer=AVAudioPCMBuffer(pcmFormat:format,frameCapacity:AVAudioFrameCount(sample.numSamples)) else{return}
        buffer.frameLength=buffer.frameCapacity
        guard CMSampleBufferCopyPCMDataIntoAudioBufferList(sample,at:0,frameCount:Int32(sample.numSamples),into:buffer.mutableAudioBufferList)==noErr else{return}
        if converter?.inputFormat != format {converter=AVAudioConverter(from:format,to:target)}
        let capacity=AVAudioFrameCount(ceil(Double(buffer.frameLength)*target.sampleRate/format.sampleRate))+16
        guard let converter,let result=AVAudioPCMBuffer(pcmFormat:target,frameCapacity:capacity) else{return}
        var supplied=false
        let status=converter.convert(to:result,error:nil){ _,state in
            if supplied {state.pointee = .noDataNow;return nil}
            supplied=true;state.pointee = .haveData;return buffer
        }
        if status != .error, result.frameLength>0,let audio=result.int16ChannelData {
            let bytes=Data(bytes:audio[0],count:Int(result.frameLength)*2)
            stopped.withLock {if !cancelled {deliver(bytes)}}
        }
    }
}
