import SwiftUI
import ReplayKit
import AVFoundation
import PencilKit

final class MobileLectureRecorder:ObservableObject {
    @Published var mode="整个工作区"
    @Published var sourceSlot=1
    var frameProvider:((UUID)->MobileRecordingFrame?)?
    private var activeMode=""
    private var sourceTimer:Timer?
    private let pixels=MobileRecordingPixels()
    private lazy var sourceWorker=LatestFrameWorker<MobileRecordingFrame>(queue:DispatchQueue(label:"screenlens.mobile.recording.pixels",qos:.userInitiated)){[weak self] frame in
        guard let self,self.active(),let sample=self.pixels.render(frame) else{return}
        self.queue.async{guard self.active(),self.sessionID==frame.session,let file=self.currentFile else{return};self.append(sample,type:.video,url:file)}
    }
    @Published var recording=false
    @Published var preparing=false
    @Published var finishing=false
    @Published var status="录制工作区（含批注），麦克风与应用声音分轨保存"
    @Published var microphone=true
    @Published var appAudio=true
    @Published var transcription=false
    @Published var transcriptSource="麦克风"
    @Published var partial=""
    let speech=MobileSpeech()
    var onTranscript:((String,Bool)->Void)?
    @Published var lastFile:URL?
    @Published var duration=0.0
    private let queue=DispatchQueue(label:"screenlens.mobile.mux",qos:.userInitiated)
    private let lock=NSLock()
    private var accepting=false
    private var writer:AVAssetWriter?
    private var video:AVAssetWriterInput?
    private var tracks:[RPSampleBufferType:AVAssetWriterInput]=[:]
    private var epoch=CMTime.invalid
    private var last:[RPSampleBufferType:CMTime]=[:]
    private var timer:Timer?
    private var startDate=Date()
    private var currentFile:URL?
    private var pausedTracks:Set<RPSampleBufferType>=[]
    @Published var pausedMicrophone=false {didSet{setPause(.audioMic,pausedMicrophone)}}
    @Published var pausedAppAudio=false {didSet{setPause(.audioApp,pausedAppAudio)}}
    private func setPause(_ type:RPSampleBufferType,_ paused:Bool){queue.async{if paused{self.pausedTracks.insert(type)}else{self.pausedTracks.remove(type)}}}
    private var sessionID=UUID()
    private var failure:String?
    var audioEnabled:[RPSampleBufferType:Bool]=[:]
    private func active()->Bool{lock.lock();defer{lock.unlock()};return accepting}
    @MainActor func start(){
        guard !recording,!preparing,!finishing else{return}
        if transcription,transcriptSource=="麦克风" ? !microphone:!appAudio{status="请开启转录所选音轨";return}
        if mode=="课堂画面",frameProvider?(UUID())==nil{status="请先连接有画面的输入设备";return}
        if mode=="仅录音",!microphone && !appAudio{status="请至少选择一条音轨";return}
        activeMode=mode;pausedMicrophone=false;pausedAppAudio=false;preparing=true;duration=0;let id=UUID();sessionID=id
        Task{
            if transcription{do{try await speech.prepare{[weak self] text,final in self?.partial=text;self?.onTranscript?(text,final)}}catch{guard sessionID==id else{return};preparing=false;status=error.localizedDescription;return}}
            guard preparing,sessionID==id else{speech.stop();return}
            beginCapture()
        }
    }
    @MainActor private func beginCapture(){status="等待系统录制许可…";failure=nil;let source=RPScreenRecorder.shared();source.isMicrophoneEnabled=microphone;audioEnabled=[.audioMic:microphone,.audioApp:appAudio];lock.lock();accepting=true;lock.unlock()
        let directory=FileManager.default.urls(for:.documentDirectory,in:.userDomainMask)[0].appendingPathComponent("课堂扩屏/录制",isDirectory:true)
        do{try FileManager.default.createDirectory(at:directory,withIntermediateDirectories:true)}catch{preparing=false;lock.lock();accepting=false;lock.unlock();status=error.localizedDescription;return}
        let file=directory.appendingPathComponent("课堂录制-"+UUID().uuidString+".mov");currentFile=file
        source.startCapture(handler:{[weak self] sample,type,error in guard let self,self.active() else{return};if let error{DispatchQueue.main.async{self.status=error.localizedDescription;self.stop()};return};if type == .video,self.activeMode != "整个工作区"{return};if self.transcription,type == (self.transcriptSource=="麦克风" ? .audioMic:.audioApp){let paused=type == .audioMic ? self.pausedMicrophone:self.pausedAppAudio;if !paused{self.speech.append(sample)}else if let silence=Self.silence(sample){self.speech.append(silence)}};self.queue.async{self.append(sample,type:type,url:file)}},completionHandler:{[weak self] error in DispatchQueue.main.async{guard let self else{return};self.preparing=false;if let error{self.lock.lock();self.accepting=false;self.lock.unlock();self.speech.stop();self.status="未能开始："+error.localizedDescription}else if self.active(){self.recording=true;if self.activeMode=="课堂画面"{self.sourceTimer=Timer.scheduledTimer(withTimeInterval:1.0/30,repeats:true){[weak self]_ in guard let self,self.recording,let frame=self.frameProvider?(self.sessionID) else{return};self.sourceWorker.submit(frame)}};self.startDate=Date();self.status="录制中 · 应用声音与麦克风为独立音轨";self.timer=Timer.scheduledTimer(withTimeInterval:0.25,repeats:true){[weak self]_ in guard let self else{return};self.duration=Date().timeIntervalSince(self.startDate)}}}})
    }
    private func configure(_ sample:CMSampleBuffer,url:URL)throws{
        var size=CMVideoDimensions(width:0,height:0);if activeMode != "仅录音"{guard let format=CMSampleBufferGetFormatDescription(sample) else{throw NoteError(text:"缺少录屏格式")};size=CMVideoFormatDescriptionGetDimensions(format)}
        let writer=try AVAssetWriter(outputURL:url,fileType:.mov)
        if activeMode != "仅录音"{
        let input=AVAssetWriterInput(mediaType:.video,outputSettings:[AVVideoCodecKey:AVVideoCodecType.h264,AVVideoWidthKey:Int(size.width),AVVideoHeightKey:Int(size.height),AVVideoCompressionPropertiesKey:[AVVideoAverageBitRateKey:max(8_000_000,Int(size.width)*Int(size.height)*6),AVVideoAllowFrameReorderingKey:false,AVVideoExpectedSourceFrameRateKey:30]])
        input.expectsMediaDataInRealTime=true;guard writer.canAdd(input) else{throw NoteError(text:"无法建立视频轨")};writer.add(input);video=input
        }
        for (type,enabled) in audioEnabled where enabled {let track=AVAssetWriterInput(mediaType:.audio,outputSettings:[AVFormatIDKey:kAudioFormatMPEG4AAC,AVSampleRateKey:48000,AVNumberOfChannelsKey:1,AVEncoderBitRateKey:256000]);track.expectsMediaDataInRealTime=true;let title=AVMutableMetadataItem();title.identifier = .commonIdentifierTitle;title.value=(type == .audioMic ? "麦克风":"应用声音") as NSString;track.metadata=[title];guard writer.canAdd(track) else{throw NoteError(text:"无法建立独立音轨")};writer.add(track);tracks[type]=track}
        guard writer.startWriting() else{throw writer.error ?? NoteError(text:"录制文件无法写入")};epoch=CMSampleBufferGetPresentationTimeStamp(sample);writer.startSession(atSourceTime:epoch);self.writer=writer
    }
    private func append(_ sample:CMSampleBuffer,type:RPSampleBufferType,url:URL){
        guard CMSampleBufferDataIsReady(sample) else{return}
        do{if writer==nil{guard type == .video || activeMode=="仅录音" else{return};try configure(sample,url:url)};guard let writer,writer.status == .writing else{return};let time=CMSampleBufferGetPresentationTimeStamp(sample);guard CMTimeCompare(time,epoch)>=0,last[type].map({CMTimeCompare(time,$0)>0}) ?? true else{return};let input=type == .video ? video:tracks[type];guard let input else{return};guard input.isReadyForMoreMediaData else{if type != .video{throw NoteError(text:"音轨写入跟不上采集，已停止以避免丢音失步")};return};let prepared=pausedTracks.contains(type) ? Self.silence(sample):sample;guard let prepared else{throw NoteError(text:"无法生成暂停静音，已停止录制")};guard input.append(prepared) else{throw writer.error ?? NoteError(text:"录制写入失败")};last[type]=time}catch{failure=error.localizedDescription;DispatchQueue.main.async{self.status=error.localizedDescription;self.stop()}}
    }
    private static func silence(_ sample:CMSampleBuffer)->CMSampleBuffer? {
        guard let block=CMSampleBufferGetDataBuffer(sample),let format=CMSampleBufferGetFormatDescription(sample),CMAudioFormatDescriptionGetStreamBasicDescription(format)?.pointee.mFormatID==kAudioFormatLinearPCM else{return nil}
        let size=CMBlockBufferGetDataLength(block);var copy:CMBlockBuffer?
        guard CMBlockBufferCreateWithMemoryBlock(allocator:kCFAllocatorDefault,memoryBlock:nil,blockLength:size,blockAllocator:kCFAllocatorDefault,customBlockSource:nil,offsetToData:0,dataLength:size,flags:0,blockBufferOut:&copy)==noErr,let copy,CMBlockBufferFillDataBytes(with:0,blockBuffer:copy,offsetIntoDestination:0,dataLength:size)==noErr else{return nil}
        var result:CMSampleBuffer?
        guard CMAudioSampleBufferCreateReadyWithPacketDescriptions(allocator:kCFAllocatorDefault,dataBuffer:copy,formatDescription:format,sampleCount:CMSampleBufferGetNumSamples(sample),presentationTimeStamp:CMSampleBufferGetPresentationTimeStamp(sample),packetDescriptions:nil,sampleBufferOut:&result)==noErr else{return nil}
        return result
    }
    @MainActor func stop(){guard recording || preparing else{return};sessionID=UUID();recording=false;preparing=false;finishing=true;sourceTimer?.invalidate();sourceTimer=nil;speech.stop();timer?.invalidate();timer=nil;lock.lock();accepting=false;lock.unlock();RPScreenRecorder.shared().stopCapture{[weak self] error in guard let self else{return};self.queue.async{guard let writer=self.writer else{DispatchQueue.main.async{self.finishing=false;self.status=error?.localizedDescription ?? "没有收到可保存的视频帧"};return};self.video?.markAsFinished();self.tracks.values.forEach{$0.markAsFinished()};self.video=nil;self.tracks=[:];self.writer=nil;self.last=[:];writer.finishWriting{DispatchQueue.main.async{self.finishing=false;if writer.status == .completed{self.lastFile=self.currentFile};self.currentFile=nil;self.status=self.failure.map{"录制提前结束："+$0} ?? (writer.status == .completed ? "录制已保存，可分享或隔空投送":writer.error?.localizedDescription ?? "录制未完成")}}}}}
}
struct MobileRecordingBar<More: View>:View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject private var shortcuts=MobileShortcuts.shared
    @ObservedObject var recorder:MobileLectureRecorder
    @ObservedObject var notes:MobileNotebook
    var listening: Bool
    @ViewBuilder var more: () -> More
    @State private var settings=false
    var body:some View{
        let _ = interfaceLocale
        VStack(alignment:.leading,spacing:4){ScrollView(.horizontal,showsIndicators:false){HStack{Group { Button(recorder.recording ? L("停止并保存"):recorder.preparing ? L("准备中…"):recorder.finishing ? L("保存中…"):L("录制工作区")){if recorder.recording{recorder.stop()}else{recorder.start()}}.keyboardShortcut(shortcuts.shortcut("record")).disabled(recorder.preparing || recorder.finishing).buttonStyle(.borderedProminent).tint(recorder.recording ? .red:.accentColor);if recorder.recording{if recorder.microphone{Button(recorder.pausedMicrophone ? L("恢复麦克风"):L("暂停麦克风")){recorder.pausedMicrophone.toggle()}};if recorder.appAudio{Button(recorder.pausedAppAudio ? L("恢复应用声音"):L("暂停应用声音")){recorder.pausedAppAudio.toggle()}};Text(String(format:"● %02d:%02d",Int(recorder.duration)/60,Int(recorder.duration)%60)).monospacedDigit().foregroundStyle(.red)};Button("录制设置"){settings=true}.disabled(recorder.recording || recorder.preparing || recorder.finishing);if let file=recorder.lastFile{Button("回放 / 隔空投送"){notes.share=MobileShare(items:[file])}.disabled(recorder.recording || recorder.finishing || recorder.preparing)} }.disabled(listening); more() }};Text(L(recorder.status)).font(.caption).foregroundStyle(.secondary);if recorder.transcription{Text(L(recorder.speech.status)).font(.caption).foregroundStyle(.secondary)};if recorder.transcription && !recorder.partial.isEmpty{Text(recorder.partial).font(.caption).lineLimit(2).textSelection(.enabled)}}.padding(.horizontal,10).sheet(isPresented:$settings){NavigationStack{Form{Picker("录制范围",selection:$recorder.mode){Text("课堂画面（原生输入像素）").tag("课堂画面");Text("整个工作区（含批注与笔记）").tag("整个工作区");Text("仅录音").tag("仅录音")};Toggle("录制麦克风",isOn:$recorder.microphone);Button("系统语音突显 / 麦克风模式"){AVCaptureDevice.showSystemUserInterface(.microphoneModes)};Toggle("录制应用播放声音",isOn:$recorder.appAudio);Toggle("本地实时转录到课堂笔记",isOn:$recorder.transcription);if recorder.transcription{Picker("转录来源",selection:$recorder.transcriptSource){Text("麦克风").tag("麦克风");Text("应用声音").tag("应用声音")}};Text("保存到本机“课堂扩屏/录制”。停止后可存入文件、分享或隔空投送。iOS每次录制的系统确认由你操作；同一物理麦克风不能同时拆成教师和个人两个独立输入。").font(.caption)}.navigationTitle("录制设置").toolbar{Button("完成"){settings=false}}}}}
}

struct MobileRecordingFrame {
    let image:CGImage
    let drawing:PKDrawing
    let bounds:CGRect
    let enlargement:Int
    let history:Bool
    let time:CMTime
    let session:UUID
}
private final class MobileRecordingPixels {
    private var pool:CVPixelBufferPool?
    private var size=CGSize.zero
    private var session:UUID?
    private var lastDrawing=PKDrawing()
    private var lastBounds=CGRect.zero
    private var overlay:CGImage?
    private let upscaler=FrameUpscaler()
    func render(_ frame:MobileRecordingFrame)->CMSampleBuffer? {
        let image=upscaler.upscale(frame.image,scale:frame.enlargement,frozen:false)
        if session != frame.session{session=frame.session;size=CGSize(width:image.width,height:image.height);overlay=nil;lastDrawing=PKDrawing();lastBounds = .zero;var next:CVPixelBufferPool?;let attributes:[String:Any]=[kCVPixelBufferPixelFormatTypeKey as String:kCVPixelFormatType_32BGRA,kCVPixelBufferWidthKey as String:image.width,kCVPixelBufferHeightKey as String:image.height,kCVPixelBufferCGImageCompatibilityKey as String:true,kCVPixelBufferCGBitmapContextCompatibilityKey as String:true];guard CVPixelBufferPoolCreate(nil,nil,attributes as CFDictionary,&next)==kCVReturnSuccess else{return nil};pool=next}
        guard let pool else{return nil};var pixel:CVPixelBuffer?;guard CVPixelBufferPoolCreatePixelBuffer(nil,pool,&pixel)==kCVReturnSuccess,let pixel else{return nil}
        if frame.drawing != lastDrawing || frame.bounds != lastBounds{lastDrawing=frame.drawing;lastBounds=frame.bounds;overlay=frame.bounds.width>0 && !frame.drawing.bounds.isEmpty ? frame.drawing.image(from:frame.bounds,scale:CGFloat(image.width)/frame.bounds.width).cgImage:nil}
        CVPixelBufferLockBaseAddress(pixel,[])
        guard let context=CGContext(data:CVPixelBufferGetBaseAddress(pixel),width:Int(size.width),height:Int(size.height),bitsPerComponent:8,bytesPerRow:CVPixelBufferGetBytesPerRow(pixel),space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedFirst.rawValue|CGBitmapInfo.byteOrder32Little.rawValue) else{CVPixelBufferUnlockBaseAddress(pixel,[]);return nil}
        context.setFillColor(CGColor(gray:0,alpha:1));context.fill(CGRect(origin:.zero,size:size));let scale=min(size.width/CGFloat(image.width),size.height/CGFloat(image.height));let target=CGRect(x:(size.width-CGFloat(image.width)*scale)/2,y:(size.height-CGFloat(image.height)*scale)/2,width:CGFloat(image.width)*scale,height:CGFloat(image.height)*scale);context.interpolationQuality = .high;context.draw(image,in:target);if let overlay{context.draw(overlay,in:target)}
        if frame.history{UIGraphicsPushContext(context);("历史画面补全 · 非实时内容" as NSString).draw(at:CGPoint(x:12,y:12),withAttributes:[.font:UIFont.systemFont(ofSize:max(18,size.width*0.015)),.foregroundColor:UIColor.white,.backgroundColor:UIColor.black.withAlphaComponent(0.75)]);UIGraphicsPopContext()}
        CVPixelBufferUnlockBaseAddress(pixel,[]);var format:CMVideoFormatDescription?;guard CMVideoFormatDescriptionCreateForImageBuffer(allocator:kCFAllocatorDefault,imageBuffer:pixel,formatDescriptionOut:&format)==noErr,let format else{return nil};var timing=CMSampleTimingInfo(duration:.invalid,presentationTimeStamp:frame.time,decodeTimeStamp:.invalid);var sample:CMSampleBuffer?;guard CMSampleBufferCreateReadyWithImageBuffer(allocator:kCFAllocatorDefault,imageBuffer:pixel,formatDescription:format,sampleTiming:&timing,sampleBufferOut:&sample)==noErr else{return nil};return sample
    }
}
