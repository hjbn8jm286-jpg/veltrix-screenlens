import AppKit
import SwiftUI
import AVFoundation
import ScreenCaptureKit
import Speech

/// All inputs share the host clock. Track pauses leave time gaps rather than closing the gap.
final class LectureMuxer {
    let queue=DispatchQueue(label:"classroom.lecture.mux",qos:.userInitiated)
    private(set) var writer:AVAssetWriter?
    private var video:AVAssetWriterInput?
    private var adaptor:AVAssetWriterInputPixelBufferAdaptor?
    private var tracks:[String:AVAssetWriterInput]=[:]
    private var last:[String:CMTime]=[:]
    private(set) var epoch=CMTime.zero
    private var size=CGSize.zero
    private var paused:Set<String>=[]
    var error:((String)->Void)?
    var dropped=0
    func start(url:URL,size:CGSize?,audio:[String],lossless:Bool=false)throws {
        let writer=try AVAssetWriter(outputURL:url,fileType:.mov)
        if let size {
            self.size=size
            let input=AVAssetWriterInput(mediaType:.video,outputSettings:[AVVideoCodecKey:AVVideoCodecType.h264,AVVideoWidthKey:Int(size.width),AVVideoHeightKey:Int(size.height),AVVideoCompressionPropertiesKey:[AVVideoAverageBitRateKey:max(8_000_000,Int(size.width*size.height)*5),AVVideoAllowFrameReorderingKey:false,AVVideoExpectedSourceFrameRateKey:30]])
            input.expectsMediaDataInRealTime=true;guard writer.canAdd(input) else{throw MediaRecorder.RecorderError.configuration};writer.add(input);video=input
            adaptor=AVAssetWriterInputPixelBufferAdaptor(assetWriterInput:input,sourcePixelBufferAttributes:[kCVPixelBufferPixelFormatTypeKey as String:kCVPixelFormatType_32BGRA,kCVPixelBufferWidthKey as String:Int(size.width),kCVPixelBufferHeightKey as String:Int(size.height),kCVPixelBufferCGImageCompatibilityKey as String:true,kCVPixelBufferCGBitmapContextCompatibilityKey as String:true])
        }
        for name in audio {
            let settings:[String:Any]=lossless ? [AVFormatIDKey:kAudioFormatAppleLossless,AVSampleRateKey:48000,AVNumberOfChannelsKey:1,AVEncoderBitDepthHintKey:16]:[AVFormatIDKey:kAudioFormatMPEG4AAC,AVSampleRateKey:48000,AVNumberOfChannelsKey:1,AVEncoderBitRateKey:256000]
            let input=AVAssetWriterInput(mediaType:.audio,outputSettings:settings)
            input.expectsMediaDataInRealTime=true
            let label=AVMutableMetadataItem();label.identifier = .commonIdentifierTitle;label.value=name as NSString;input.metadata=[label]
            guard writer.canAdd(input) else{throw MediaRecorder.RecorderError.configuration};writer.add(input);tracks[name]=input
        }
        guard writer.startWriting() else{throw writer.error ?? MediaRecorder.RecorderError.configuration}
        epoch=CMClockGetTime(CMClockGetHostTimeClock());writer.startSession(atSourceTime:.zero);self.writer=writer
    }
    func pause(_ name:String,_ value:Bool){queue.async{if value{self.paused.insert(name)}else{self.paused.remove(name)}}}
    private let pixelRenderQueue=DispatchQueue(label:"classroom.recording.pixels",qos:.userInitiated)
    private let pixelRenderGate=DispatchSemaphore(value:1)
    func appendImage(_ image:CGImage,hostTime:CMTime,completion:(()->Void)?=nil){
        guard let input=video,input.isReadyForMoreMediaData,let adaptor,let pool=adaptor.pixelBufferPool,writer?.status == .writing,pixelRenderGate.wait(timeout:.now()) == .success else{completion?();return}
        let dimensions=size
        pixelRenderQueue.async {
            var pixel:CVPixelBuffer?
            guard CVPixelBufferPoolCreatePixelBuffer(nil,pool,&pixel)==kCVReturnSuccess,let pixel else{self.pixelRenderGate.signal();completion?();return}
            CVPixelBufferLockBaseAddress(pixel,[])
            if let ctx=CGContext(data:CVPixelBufferGetBaseAddress(pixel),width:Int(dimensions.width),height:Int(dimensions.height),bitsPerComponent:8,bytesPerRow:CVPixelBufferGetBytesPerRow(pixel),space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedFirst.rawValue|CGBitmapInfo.byteOrder32Little.rawValue){
                ctx.setFillColor(CGColor(gray:0,alpha:1));ctx.fill(CGRect(origin:.zero,size:dimensions))
                let scale=min(dimensions.width/CGFloat(image.width),dimensions.height/CGFloat(image.height)),w=CGFloat(image.width)*scale,h=CGFloat(image.height)*scale
                ctx.interpolationQuality = .high;ctx.draw(image,in:CGRect(x:(dimensions.width-w)/2,y:(dimensions.height-h)/2,width:w,height:h))
            }
            CVPixelBufferUnlockBaseAddress(pixel,[])
            self.queue.async{self.appendPixel(pixel,hostTime:hostTime);self.pixelRenderGate.signal();completion?()}
        }
    }
    func appendPixel(_ buffer:CVPixelBuffer,hostTime:CMTime){
        guard let input=video,let adaptor,writer?.status == .writing else{return}
        let time=CMTimeSubtract(hostTime,epoch)
        guard time.isNumeric,time.seconds>=0,last["video"].map({CMTimeCompare(time,$0)>0}) ?? true else{return}
        guard input.isReadyForMoreMediaData else{dropped+=1;return}
        if adaptor.append(buffer,withPresentationTime:time){last["video"]=time}else{error?(writer?.error?.localizedDescription ?? "视频写入失败")}
    }
    func appendAudio(_ sample:CMSampleBuffer,name:String){
        guard let input=tracks[name],writer?.status == .writing,CMSampleBufferDataIsReady(sample) else{return}
        guard input.isReadyForMoreMediaData else{error?("音频写入跟不上采集，录制已停止以避免丢音和失步");return}
        guard let sample=paused.contains(name) ? silence(sample):sample else{error?("无法生成暂停静音，已停止录制以保护暂停状态");return}
        var timing=CMSampleTimingInfo();guard CMSampleBufferGetSampleTimingInfo(sample,at:0,timingInfoOut:&timing)==noErr else{return}
        timing.presentationTimeStamp=CMTimeSubtract(timing.presentationTimeStamp,epoch);timing.decodeTimeStamp = .invalid
        guard timing.presentationTimeStamp.isNumeric,timing.presentationTimeStamp.seconds>=0,last[name].map({CMTimeCompare(timing.presentationTimeStamp,$0)>0}) ?? true else{return}
        var copy:CMSampleBuffer?;guard CMSampleBufferCreateCopyWithNewTiming(allocator:kCFAllocatorDefault,sampleBuffer:sample,sampleTimingEntryCount:1,sampleTimingArray:&timing,sampleBufferOut:&copy)==noErr,let copy else{return}
        if input.append(copy){last[name]=timing.presentationTimeStamp}else{error?(writer?.error?.localizedDescription ?? "音轨写入失败")}
    }
    private func silence(_ sample:CMSampleBuffer)->CMSampleBuffer? {
        guard let block=CMSampleBufferGetDataBuffer(sample),let format=CMSampleBufferGetFormatDescription(sample) else{return nil}
        let length=CMBlockBufferGetDataLength(block);var data:CMBlockBuffer?
        guard CMBlockBufferCreateWithMemoryBlock(allocator:kCFAllocatorDefault,memoryBlock:nil,blockLength:length,blockAllocator:kCFAllocatorDefault,customBlockSource:nil,offsetToData:0,dataLength:length,flags:0,blockBufferOut:&data)==noErr,let data else{return nil}
        guard CMBlockBufferFillDataBytes(with:0,blockBuffer:data,offsetIntoDestination:0,dataLength:length)==noErr else{return nil}
        var timing=CMSampleTimingInfo();guard CMSampleBufferGetSampleTimingInfo(sample,at:0,timingInfoOut:&timing)==noErr else{return nil};var size=CMSampleBufferGetSampleSize(sample,at:0);var copy:CMSampleBuffer?
        guard CMSampleBufferCreateReady(allocator:kCFAllocatorDefault,dataBuffer:data,formatDescription:format,sampleCount:CMSampleBufferGetNumSamples(sample),sampleTimingEntryCount:1,sampleTimingArray:&timing,sampleSizeEntryCount:1,sampleSizeArray:&size,sampleBufferOut:&copy)==noErr,let copy else{return nil};return copy
    }
    // Serialize the first frame and shutdown with the capture callbacks.
    func enqueueFirstFrame(_ image: CGImage, at time: CMTime) {
        queue.async { self.appendImage(image, hostTime: time) }
    }

    func shutdown(completion: @escaping @MainActor @Sendable (Result<Void, Error>) -> Void) {
        queue.async {
            self.finish { result in
                DispatchQueue.main.async { completion(result) }
            }
        }
    }

    func finish(_ completion:@escaping(Result<Void,Error>)->Void){
        guard let writer else{completion(.success(()));return};self.writer=nil
        guard writer.status == .writing else{completion(.failure(writer.error ?? MediaRecorder.RecorderError.configuration));return}
        video?.markAsFinished();tracks.values.forEach{$0.markAsFinished()};video=nil;adaptor=nil;tracks=[:]
        writer.finishWriting{if writer.status == .completed{completion(.success(()))}else{completion(.failure(writer.error ?? MediaRecorder.RecorderError.configuration))}}
    }
}

// AVCaptureSession start/stop are blocking. Serialize them off the main
// actor and deliver samples only on the muxer's queue.
private actor LectureCaptureSession {
    private let executor = DispatchSerialQueue(label: "classroom.lecture.capture")
    nonisolated var unownedExecutor: UnownedSerialExecutor { executor.asUnownedSerialExecutor() }
    private let session = AVCaptureSession()

    init(device: AVCaptureDevice, output: AVCaptureAudioDataOutput) throws {
        let input = try AVCaptureDeviceInput(device: device)
        guard session.canAddInput(input), session.canAddOutput(output) else {
            throw NoteError(text: "无法使用音频输入：" + device.localizedName)
        }
        session.addInput(input)
        session.addOutput(output)
    }

    func start() -> Bool {
        session.startRunning()
        return session.isRunning
    }

    func stop() { session.stopRunning() }
}

final class LectureAudioInput: NSObject, AVCaptureAudioDataOutputSampleBufferDelegate {
    private let capture: LectureCaptureSession
    let name: String
    var receive: ((CMSampleBuffer, String) -> Void)?
    var noiseReduction = false
    private let noiseFilter = VoiceNoiseFilter()

    init(device: AVCaptureDevice, name: String, queue: DispatchQueue) throws {
        self.name = name
        let output = AVCaptureAudioDataOutput()
        output.audioSettings = [
            AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: 48000,
            AVNumberOfChannelsKey: 1, AVLinearPCMBitDepthKey: 16,
            AVLinearPCMIsFloatKey: false, AVLinearPCMIsNonInterleaved: false
        ]
        capture = try LectureCaptureSession(device: device, output: output)
        super.init()
        output.setSampleBufferDelegate(self, queue: queue)
    }

    func startSession() async -> Bool { await capture.start() }
    func stopSession() async { await capture.stop() }

    func captureOutput(_ output:AVCaptureOutput,didOutput sampleBuffer:CMSampleBuffer,from connection:AVCaptureConnection){receive?(noiseReduction ? noiseFilter.process(sampleBuffer):sampleBuffer,name)}
}

final class LectureRecorder:NSObject,ObservableObject,SCStreamOutput,SCStreamDelegate {
    @Published var recording=false
    @Published var finishing=false
    @Published var preparing=false
    static let initialStatus = "统一时间轴 · 原始独立音轨 · 可选课堂画面或整个工作区"
    @Published var status = LectureRecorder.initialStatus
    @Published var mode="课堂画面"
    @Published var environment=true
    @Published var personal=false
    @Published var systemAudio=false
    @Published var environmentID=""
    @Published var personalID=""
    @Published var pausedEnvironment=false
    @Published var pausedPersonal=false
    @Published var pausedSystem=false
    @Published var losslessAudio=true
    @Published var noiseReduction=true
    @Published var transcription=false
    @Published var language="zh-CN"
    @Published var vocabulary=""
    @Published var partial=""
    @Published var audioDevices:[AVCaptureDevice]=[]
    @Published var systemApplication=""
    @Published var applications:[SCRunningApplication]=[]
    @Published var lastFolder:URL?
    @Published var lastFile:URL?
    @Published var saveDirectory:URL?
    @Published var pictureSlot=1
    @Published var sourceName=""
    @Published var capturedVideo=false
    private var finalDuration=0.0
    private var failureReason:String?
    private let preferences:UserDefaults
    init(preferences:UserDefaults = .standard){self.preferences=preferences;super.init();if let path=preferences.string(forKey:"classroom.recordings.directory"){saveDirectory=URL(fileURLWithPath:path)};if let path=preferences.string(forKey:"classroom.recordings.lastFile"),FileManager.default.fileExists(atPath:path){lastFile=URL(fileURLWithPath:path);lastFolder=lastFile?.deletingLastPathComponent()}}
    var durationText:String {let seconds=Int(recording ? max(0,CMTimeSubtract(CMClockGetTime(CMClockGetHostTimeClock()),captureEpoch).seconds):finalDuration);return String(format:"%02d:%02d:%02d",seconds/3600,(seconds/60)%60,seconds%60)}
    @MainActor @discardableResult func chooseSaveDirectory()->URL? {
        let panel=NSOpenPanel();panel.canChooseDirectories=true;panel.canChooseFiles=false;panel.canCreateDirectories=true;panel.prompt="选择录制保存位置";panel.directoryURL=saveDirectory
        guard panel.runModal() == .OK,let url=panel.url else{return nil};saveDirectory=url;preferences.set(url.path,forKey:"classroom.recordings.directory");return url
    }
    func revealRecording(){if let lastFile,FileManager.default.fileExists(atPath:lastFile.path){NSWorkspace.shared.activateFileViewerSelecting([lastFile])}else if let lastFolder{NSWorkspace.shared.open(lastFolder)}else if let saveDirectory{NSWorkspace.shared.open(saveDirectory)}}

    var onTranscript:((String)->Void)?
    private var mux:LectureMuxer?
    private let pictureGate=DispatchSemaphore(value:1)
    private var microphones:[LectureAudioInput]=[]
    private var streams:[SCStream]=[]
    private var workspaceStream:SCStream?
    private var speech:[String:LiveSpeech]=[:]
    private var notesFile:URL?
    private var started=Date()
    private var transcriptText=""
    private var transcriptStart:[String:Double]=[:]
    private var captureEpoch=CMTime.zero
    private var activeMode=""
    private var trackEvents:[[String:Any]]=[]
    private var activeTracks:[String]=[]
    func refreshDevices(){audioDevices=AVCaptureDevice.DiscoverySession(deviceTypes:[.microphone,.external],mediaType:.audio,position:.unspecified).devices;if environmentID.isEmpty{environmentID=AVCaptureDevice.default(for:.audio)?.uniqueID ?? ""};if personalID.isEmpty{personalID=audioDevices.first(where:{$0.uniqueID != environmentID})?.uniqueID ?? ""}}
    @MainActor func refreshApplications()async{do{let content=try await SCShareableContent.excludingDesktopWindows(true,onScreenWindowsOnly:false);applications=content.applications.filter{!$0.bundleIdentifier.isEmpty}.sorted{$0.applicationName<$1.applicationName}}catch{status=error.localizedDescription}}
    @MainActor func start(image:NSImage?,sourceSlot:Int=1,sourceName:String="",destinationFolder:URL?=nil)async {
        guard !recording,!preparing,!finishing else{return};preparing=true;defer{preparing=false}
        do {
            failureReason=nil
            guard mode != "课堂画面" || image != nil else{throw NoteError(text:"当前没有可录制画面，请先连接摄像头或切换到有画面的通道") }
            if environment || personal {guard await AVCaptureDevice.requestAccess(for:.audio) else{throw NoteError(text:"请在系统设置允许麦克风")}}
            refreshDevices()
            if environment && personal && environmentID==personalID{throw NoteError(text:"两个人声轨需要不同麦克风：请连接教师麦克风或耳麦，再选择独立输入")}
            let selected:[(String,String)]=[("环境人声",environment ? environmentID:""),("个人口述",personal ? personalID:"")]
            for (name,id) in selected where (name=="环境人声" ? environment:personal) {guard audioDevices.contains(where:{$0.uniqueID==id}) else{throw NoteError(text:"请选择"+name+"输入设备")}}
            guard mode != "仅录音" || environment || personal || systemAudio else{throw NoteError(text:"请至少选择一路音轨")}
            if transcription {guard await LiveSpeech.authorize() else{throw NoteError(text:"请允许语音识别权限")};guard SFSpeechRecognizer(locale:Locale(identifier:language))?.supportsOnDeviceRecognition == true else{throw NoteError(text:"当前语音语言未提供本地识别，请在系统下载语音资源或关闭实时转录；不会自动上传录音")}}
            var content:SCShareableContent?
            if mode=="整个工作区" || systemAudio {content=try await SCShareableContent.excludingDesktopWindows(true,onScreenWindowsOnly:false);applications=content?.applications ?? []}
            var dimensions:CGSize?
            var window:SCWindow?
            if mode=="整个工作区" {guard let number=NSApp.keyWindow?.windowNumber,let found=content?.windows.first(where:{$0.windowID==CGWindowID(number)}) else{throw NoteError(text:"未找到课堂工作区窗口，请回到主窗口重试")};window=found;let ratio=min(2,3840/max(found.frame.width,found.frame.height));dimensions=CGSize(width:max(2,Int(found.frame.width*ratio)/2*2),height:max(2,Int(found.frame.height*ratio)/2*2))}
            else if mode=="课堂画面" {guard let cg=image?.cgImage(forProposedRect:nil,context:nil,hints:nil) else{throw NoteError(text:"当前没有可录制画面")};let ratio=min(1,3840/Double(max(cg.width,cg.height)));dimensions=CGSize(width:max(2,Int(Double(cg.width)*ratio)/2*2),height:max(2,Int(Double(cg.height)*ratio)/2*2))}
            if systemAudio,!systemApplication.isEmpty,content?.applications.contains(where:{$0.bundleIdentifier==systemApplication}) != true {throw NoteError(text:"所选播放应用已退出，请重新选择声音来源")}
            guard let parent=destinationFolder ?? saveDirectory ?? chooseSaveDirectory() else{status="已取消录制，尚未开始";return}
            let folder=parent.appendingPathComponent("课堂-"+Date().formatted(.iso8601).replacingOccurrences(of:":",with:"-")+"-"+String(UUID().uuidString.prefix(6)))
            try FileManager.default.createDirectory(at:folder,withIntermediateDirectories:false)
            lastFolder=folder;lastFile=folder.appendingPathComponent("课堂录制.mov");self.pictureSlot=sourceSlot;self.sourceName=sourceName;capturedVideo=false;finalDuration=0;notesFile=folder.appendingPathComponent("实时转录.txt");started=Date();transcriptText="";trackEvents=[]
            let engine=LectureMuxer();engine.error={[weak self] message in DispatchQueue.main.async{self?.failureReason=message;self?.status=message;self?.stop()}}
            activeTracks=(environment ? ["环境人声"]:[])+(personal ? ["个人口述"]:[])+(systemAudio ? ["课件系统声音"]:[])
            try engine.queue.sync{try engine.start(url:folder.appendingPathComponent("课堂录制.mov"),size:dimensions,audio:activeTracks,lossless:losslessAudio)}
            captureEpoch=engine.epoch;transcriptStart=[:]
            mux=engine;activeMode=mode;pausedEnvironment=false;pausedPersonal=false;pausedSystem=false
            for (name,id) in selected where !id.isEmpty {
                guard let device=audioDevices.first(where:{$0.uniqueID==id}) else{continue}
                let source=try LectureAudioInput(device:device,name:name,queue:engine.queue)
                source.noiseReduction=noiseReduction
                source.receive={[weak self,weak engine] sample,name in engine?.appendAudio(sample,name:name);DispatchQueue.main.async{self?.transcribe(sample,name:name)}};microphones.append(source)
            }
            if let window,let dimensions {
                let config=SCStreamConfiguration();config.width=Int(dimensions.width);config.height=Int(dimensions.height);config.minimumFrameInterval=CMTime(value:1,timescale:30);config.queueDepth=5;config.pixelFormat=kCVPixelFormatType_32BGRA;config.showsCursor=true
                let stream=SCStream(filter:SCContentFilter(desktopIndependentWindow:window),configuration:config,delegate:self);workspaceStream=stream;try stream.addStreamOutput(self,type:.screen,sampleHandlerQueue:engine.queue);streams.append(stream)
            }
            if systemAudio,let content,let display=content.displays.first {
                let config=SCStreamConfiguration();config.capturesAudio=true;config.excludesCurrentProcessAudio=false;config.sampleRate=48000;config.channelCount=1;config.width=2;config.height=2
                let filter:SCContentFilter
                if !systemApplication.isEmpty,let app=content.applications.first(where:{$0.bundleIdentifier==systemApplication}){filter=SCContentFilter(display:display,including:[app],exceptingWindows:[])}else{filter=SCContentFilter(display:display,excludingApplications:[],exceptingWindows:[])}
                let stream=SCStream(filter:filter,configuration:config,delegate:self);try stream.addStreamOutput(self,type:.audio,sampleHandlerQueue:engine.queue);streams.append(stream)
            }
            if transcription {for name in activeTracks {let transcriber=LiveSpeech(locale:language,context:vocabulary.components(separatedBy:"，"));transcriber.onPartial={[weak self] text in self?.partial=name+"："+text};transcriber.onFinal={[weak self] text in self?.commitTranscript(text,track:name)};transcriber.onError={[weak self] message in self?.status="转录："+message};speech[name]=transcriber;try transcriber.start()}}
            for stream in streams {try await stream.startCapture()}
            for source in microphones {let running = await source.startSession();guard running else{throw NoteError(text:"麦克风未能开始采集，请检查输入设备")}}
            if mode=="课堂画面",let cg=image?.cgImage(forProposedRect:nil,context:nil,hints:nil){let hostTime=CMClockGetTime(CMClockGetHostTimeClock());engine.enqueueFirstFrame(cg, at: hostTime);capturedVideo=true}
            recording=true;status="录制中 · "+sourceName+" · "+activeMode+" · "+(activeTracks.isEmpty ? "无音轨":activeTracks.joined(separator:" / "))
            saveManifest()
        }catch{failureReason=error.localizedDescription;status="未能开始录制："+error.localizedDescription;stop()}
    }
    func appendPicture(_ image:@autoclosure()->NSImage?,hostTime:CMTime?=nil){
        guard recording,activeMode=="课堂画面",let engine=mux,pictureGate.wait(timeout:.now()) == .success else{return}
        guard let cg=image()?.cgImage(forProposedRect:nil,context:nil,hints:nil) else{pictureGate.signal();return}
        let time=hostTime.flatMap{$0.isNumeric ? $0:nil} ?? CMClockGetTime(CMClockGetHostTimeClock());engine.queue.async{engine.appendImage(cg,hostTime:time){self.pictureGate.signal()}}
    }
    func stream(_ stream:SCStream,didOutputSampleBuffer sampleBuffer:CMSampleBuffer,of type:SCStreamOutputType){
        guard let engine=mux else{return}
        if type == .audio {engine.appendAudio(sampleBuffer,name:"课件系统声音");DispatchQueue.main.async{self.transcribe(sampleBuffer,name:"课件系统声音")}}
        else if type == .screen,let pixel=CMSampleBufferGetImageBuffer(sampleBuffer) {engine.appendPixel(pixel,hostTime:CMSampleBufferGetPresentationTimeStamp(sampleBuffer))}
    }
    func stream(_ stream:SCStream,didStopWithError error:Error){DispatchQueue.main.async{self.failureReason=error.localizedDescription;self.status="系统采集停止："+error.localizedDescription;self.stop()}}
    func pause(_ name:String,_ value:Bool){mux?.pause(name,value);if value{speech[name]?.pause()}else{try? speech[name]?.start()};trackEvents.append(["track":name,"paused":value,"seconds":Date().timeIntervalSince(started)]);saveManifest()}
    func stop(){
        guard mux != nil || !streams.isEmpty || !microphones.isEmpty else{return}
        finalDuration=max(0,CMTimeSubtract(CMClockGetTime(CMClockGetHostTimeClock()),captureEpoch).seconds)
        recording=false;finishing=true
        speech.values.forEach{$0.stop()};speech=[:];partial=""
        saveManifest()
        let sources=microphones;microphones=[];let captured=streams;streams=[];workspaceStream=nil;let engine=mux;mux=nil
        Task { @MainActor in
            for stream in captured { try? await stream.stopCapture() }
            for source in sources { await source.stopSession() }
            guard let engine else {
                finishing = false
                return
            }
            engine.shutdown { [weak self] result in
                guard let self else { return }
                self.finishing = false
                switch result {
                case .success:
                    if let failure = self.failureReason {
                        self.status = "录制已提前结束：" + failure + "；可查看已保存文件"
                    } else {
                        self.status = "录制已保存 · " + self.durationText
                    }
                    if let file = self.lastFile {
                        self.preferences.set(file.path, forKey: "classroom.recordings.lastFile")
                    }
                case .failure(let error):
                    self.status = "录制保存失败：" + error.localizedDescription
                }
                self.saveManifest()
            }
        }
    }
    private func transcribe(_ sample:CMSampleBuffer,name:String){guard speech[name]?.isActive == true else{return};if transcriptStart[name]==nil{transcriptStart[name]=max(0,CMTimeSubtract(CMSampleBufferGetPresentationTimeStamp(sample),captureEpoch).seconds)};speech[name]?.append(sample)}
    private func commitTranscript(_ text:String,track:String){guard !text.trimmingCharacters(in:.whitespacesAndNewlines).isEmpty else{return};let seconds=Int(transcriptStart.removeValue(forKey:track) ?? Date().timeIntervalSince(started));let line=String(format:"[%02d:%02d] %@：%@",seconds/60,seconds%60,track,text);transcriptText += line+"\n";onTranscript?(line);if let notesFile{do{try Data(transcriptText.utf8).write(to:notesFile,options:.atomic)}catch{status="转录文本保存失败："+error.localizedDescription}}}
    private func saveManifest(){guard let folder=lastFolder else{return};let object:[String:Any]=["format":"ScreenLensLecture/1","started":started.formatted(.iso8601),"mode":activeMode,"tracks":activeTracks,"events":trackEvents,"clock":"CMClockGetHostTimeClock","trackPause":"silence_preserving_sample_count","transcript":"实时转录.txt"];do{try JSONSerialization.data(withJSONObject:object,options:.prettyPrinted).write(to:folder.appendingPathComponent("时间轴.json"),options:.atomic)}catch{status=error.localizedDescription}}
    @MainActor func exportAudioTracks()async {
        guard let folder=lastFolder,!recording,!finishing else{return}
        do{let asset=AVURLAsset(url:folder.appendingPathComponent("课堂录制.mov"));let tracks=try await asset.loadTracks(withMediaType:.audio)
            for (index,track) in tracks.enumerated(){let mix=AVMutableComposition();guard let target=mix.addMutableTrack(withMediaType:.audio,preferredTrackID:kCMPersistentTrackID_Invalid) else{continue};try target.insertTimeRange(try await track.load(.timeRange),of:track,at:try await track.load(.timeRange).start);let name=index<activeTracks.count ? activeTracks[index]:"音轨\(index+1)";let url=folder.appendingPathComponent(name+"-"+String(UUID().uuidString.prefix(4))+".m4a");guard let session=AVAssetExportSession(asset:mix,presetName:AVAssetExportPresetPassthrough) else{continue};session.outputURL=url;session.outputFileType = .m4a;await session.export();if let error=session.error{throw error}}
            status="已按轨导出 M4A 到录制目录";NSWorkspace.shared.open(folder)
        }catch{status="音轨导出失败："+error.localizedDescription}
    }
}

final class LiveSpeech {
    private let recognizer:SFSpeechRecognizer?
    private let context:[String]
    private var request:SFSpeechAudioBufferRecognitionRequest?
    private var task:SFSpeechRecognitionTask?
    private var timer:Timer?
    private var silenceTimer:Timer?
    private var pending=""
    private var generation=UUID()
    private var active=false
    var isActive:Bool{active}
    var onFinal:((String)->Void)?
    var onPartial:((String)->Void)?
    var onError:((String)->Void)?
    init(locale:String,context:[String]){recognizer=SFSpeechRecognizer(locale:Locale(identifier:locale));self.context=Array(context.filter{!$0.isEmpty}.prefix(100))}
    static func authorize()async->Bool{await withCheckedContinuation{continuation in SFSpeechRecognizer.requestAuthorization{continuation.resume(returning:$0 == .authorized)}}}
    func start()throws {
        guard request==nil else{return};guard let recognizer,recognizer.supportsOnDeviceRecognition else{throw NoteError(text:"此语言不支持本地语音识别")}
        active=true;generation=UUID();let token=generation
        let request=SFSpeechAudioBufferRecognitionRequest();request.requiresOnDeviceRecognition=true;request.shouldReportPartialResults=true;request.addsPunctuation=true;request.contextualStrings=context;request.taskHint = .dictation;self.request=request
        task=recognizer.recognitionTask(with:request){[weak self] result,error in DispatchQueue.main.async{guard let self,self.generation==token else{return};if let result{self.pending=result.bestTranscription.formattedString;self.onPartial?(self.pending);self.silenceTimer?.invalidate();self.silenceTimer=Timer.scheduledTimer(withTimeInterval:2.0,repeats:false){[weak self] _ in self?.rotate()};if result.isFinal{self.rotate()}}else if let error{self.onError?(error.localizedDescription);self.pause()}}}
        timer=Timer.scheduledTimer(withTimeInterval:45,repeats:false){[weak self] _ in self?.rotate()}
    }
    func append(_ sample:CMSampleBuffer){request?.appendAudioSampleBuffer(sample)}
    private func rotate(){let resume=active;finish();if resume{do{try start()}catch{onError?(error.localizedDescription)}}}
    private func finish(){generation=UUID();timer?.invalidate();timer=nil;silenceTimer?.invalidate();silenceTimer=nil;request?.endAudio();task?.cancel();request=nil;task=nil;if !pending.isEmpty{onFinal?(pending);pending=""}}
    func pause(){active=false;finish()}
    func stop(){pause()}
}

struct LectureRecordingControls:View {
    @Binding var mode: String
    @Binding var wall: ScreenWallRouting
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var recorder:LectureRecorder
    var image:()->NSImage?
    var sourceSlot:()->Int = {1}
    var sourceName:()->String = {"画面1"}
    @ObservedObject var notes:Notebook
    @State private var expanded=false
    @State private var showingFiles=false
    var body:some View {
        let _ = interfaceLocale
        
        VStack(alignment:.leading,spacing:5){
            HStack(spacing: 10) {
                ScreenWallControls(wall: $wall, mode: $mode)
                Divider().frame(height: 18)
                Button(recorder.recording ? L("停止并保存课堂"):recorder.preparing ? L("正在准备…"):recorder.finishing ? L("正在保存…"):L("开始录制")){if recorder.recording{recorder.stop()}else{Task{await recorder.start(image:image(),sourceSlot:sourceSlot(),sourceName:sourceName())}}}.disabled(recorder.preparing || recorder.finishing)
                Picker("录制范围",selection:$recorder.mode){ForEach(["课堂画面","整个工作区","仅录音"],id:\.self){Text(LocalizedStringKey($0))}}.labelsHidden().help("录制范围").frame(maxWidth:145).disabled(recorder.recording || recorder.preparing || recorder.finishing)
                Button("录制设置"){expanded=true;recorder.refreshDevices()}.popover(isPresented:$expanded){VStack(alignment:.leading,spacing:14){HStack{Text("音轨与实时转录").font(.headline);Spacer();Button("完成"){expanded=false}};
                HStack {
                    Toggle("录制课堂环境音",isOn:$recorder.environment).disabled(recorder.recording || recorder.preparing || recorder.finishing)
                    Picker("教师麦克风",selection:$recorder.environmentID){Text("请选择").tag("");ForEach(recorder.audioDevices,id:\.uniqueID){Text($0.localizedName).tag($0.uniqueID)}}.frame(maxWidth:220).disabled(recorder.recording || recorder.preparing || recorder.finishing)
                    Toggle("录制我的口述",isOn:$recorder.personal).disabled(recorder.recording || recorder.preparing || recorder.finishing)
                    Picker("个人麦克风",selection:$recorder.personalID){Text("请选择").tag("");ForEach(recorder.audioDevices,id:\.uniqueID){Text($0.localizedName).tag($0.uniqueID)}}.frame(maxWidth:220).disabled(recorder.recording || recorder.preparing || recorder.finishing)
                    Toggle("录制应用播放的声音",isOn:$recorder.systemAudio).disabled(recorder.recording || recorder.preparing || recorder.finishing)
                }
                HStack {
                    Toggle("轻度人声降噪",isOn:$recorder.noiseReduction).disabled(recorder.recording || recorder.preparing || recorder.finishing)
                    Toggle("实时转录到当前笔记（本地）",isOn:$recorder.transcription).disabled(recorder.recording || recorder.preparing || recorder.finishing)
                    Picker("语音语言",selection:$recorder.language){Text("普通话").tag("zh-CN");Text("English").tag("en-US");Text("粵語").tag("zh-HK")}.frame(width:190).disabled(recorder.recording || recorder.preparing || recorder.finishing)
                    TextField("专业词汇，用中文逗号分隔",text:$recorder.vocabulary).disabled(recorder.recording || recorder.preparing || recorder.finishing)
                    Button("导出独立音轨"){Task{await recorder.exportAudioTracks()}}.disabled(recorder.recording || recorder.finishing || recorder.lastFolder==nil)
                }
                Toggle("48kHz 无损音轨（ALAC）",isOn:$recorder.losslessAudio).disabled(recorder.recording || recorder.preparing || recorder.finishing)
                if recorder.systemAudio {
                    HStack{Picker("课件声音来源",selection:$recorder.systemApplication){Text("全部系统播放声音").tag("");ForEach(recorder.applications,id:\.processID){Text($0.applicationName).tag($0.bundleIdentifier)}}.frame(maxWidth:350);Button("刷新播放应用"){Task{await recorder.refreshApplications()}}}.disabled(recorder.recording || recorder.preparing || recorder.finishing)
                }
                Text("环境与口述同时录制需两只不同输入设备；系统声音单独一轨。人声无法仅靠同一麦克风可靠分离。当前不接收手机麦克风音轨。轻度降噪为低频过滤和噪声门，不能只保留教师声音。").font(.caption).foregroundStyle(.secondary)
            }.padding(18).frame(width:760)}
                Button("录制文件") { showingFiles.toggle() }
                    .popover(isPresented: $showingFiles) {
                        VStack(alignment: .leading, spacing: 10) {
                            if let directory = recorder.saveDirectory {
                                Text(L("保存到：") + directory.path)
                                    .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                            }
                            Button("更改保存位置…") { recorder.chooseSaveDirectory() }
                                .disabled(recorder.recording || recorder.preparing || recorder.finishing)
                            if let file = recorder.lastFile {
                                Divider()
                                Button("在访达中显示录制文件") { recorder.revealRecording() }
                                Button("回放上次录制") { NSWorkspace.shared.open(file) }
                                    .disabled(recorder.recording || recorder.finishing)
                                AirDropButton(title: "投送录制") { [file] }
                                    .disabled(recorder.recording || recorder.finishing)
                            }
                        }.padding(14)
                    }
                Spacer()
                LectureStatusBadge(recorder:recorder)
            }
            if recorder.recording {
                HStack{if recorder.environment{Toggle("暂停环境",isOn:$recorder.pausedEnvironment).onChange(of:recorder.pausedEnvironment){_,value in recorder.pause("环境人声",value)}};if recorder.personal{Toggle("暂停口述",isOn:$recorder.pausedPersonal).onChange(of:recorder.pausedPersonal){_,value in recorder.pause("个人口述",value)}};if recorder.systemAudio{Toggle("暂停课件声音",isOn:$recorder.pausedSystem).onChange(of:recorder.pausedSystem){_,value in recorder.pause("课件系统声音",value)}}}
            }
            HStack(spacing: 12) {
                if recorder.mode == "课堂画面" {
                    Text(L("录制来源：") + L(recorder.recording ? recorder.sourceName : sourceName()))
                }
                if recorder.status != LectureRecorder.initialStatus {
                    Text(L(recorder.status)).textSelection(.enabled).lineLimit(2)
                }
            }.font(.caption).foregroundStyle(.secondary)
            if !recorder.partial.isEmpty{Text(recorder.partial).font(.caption).lineLimit(2)}
        }.padding(.horizontal,12).padding(.vertical,6)
    }
}

struct LectureStatusBadge:View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var recorder:LectureRecorder
    var body:some View {
        let _ = interfaceLocale
        
        if recorder.recording {
            TimelineView(.periodic(from:.now,by:1)){_ in HStack(spacing:6){Image(systemName:"record.circle.fill");Text("录制中").fontWeight(.semibold);Text(recorder.durationText).monospacedDigit()}.font(.callout).foregroundStyle(.red).padding(.horizontal,10).padding(.vertical,6).background(.red.opacity(0.12),in:Capsule())}
        }else if recorder.preparing || recorder.finishing{HStack{ProgressView().controlSize(.small);Text(recorder.preparing ? L("正在准备录制"):L("正在完成文件"))}.font(.caption)}
    }
}
