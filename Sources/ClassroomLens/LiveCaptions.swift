import AVFoundation
import Speech
import SwiftUI

enum CaptionSource: String, CaseIterable {
    case local = "接收端麦克风"
    case remote = "发射端麦克风"
    case transcript = "已有课堂转录"
}

/// Wait for the first samples before creating a recognizer. This also keeps the
/// first syllable while the recognition task is starting or rotating.
private final class CaptionSpeechInput {
    private let lock = NSLock()
    private let format = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16_000, channels: 1, interleaved: false)!
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var pending = Data()
    private var onFirstSamples: (() -> Void)?
    private var waiting = false

    func prepare(_ start: @escaping () -> Void) {
        lock.withLock { request=nil; pending.removeAll(); onFirstSamples=start; waiting=false }
    }

    func attach(_ request: SFSpeechAudioBufferRecognitionRequest) {
        lock.withLock {
            self.request=request
            append(pending, to: request)
            pending.removeAll()
        }
    }

    func receive(_ bytes: Data) {
        let start = lock.withLock { () -> (() -> Void)? in
            if let request { append(bytes, to:request); return nil }
            guard let onFirstSamples else {return nil}
            pending.append(bytes)
            if pending.count > CaptionAudioPort.limit {pending.removeFirst(pending.count - CaptionAudioPort.limit)}
            guard !waiting else {return nil}
            waiting=true
            return onFirstSamples
        }
        start?()
    }

    func stop() {
        lock.withLock { request=nil; onFirstSamples=nil; pending.removeAll() }
    }

    private func append(_ bytes: Data, to request: SFSpeechAudioBufferRecognitionRequest) {
        let count=bytes.count/2
        guard count>0, let buffer=AVAudioPCMBuffer(pcmFormat:format,frameCapacity:AVAudioFrameCount(count)), let samples=buffer.int16ChannelData else {return}
        buffer.frameLength=buffer.frameCapacity
        bytes.copyBytes(to:UnsafeMutableRawBufferPointer(start:samples[0],count:count*2))
        request.append(buffer)
    }
}

// The classroom stream is already 16 kHz mono PCM, one of SpeechTranscriber's
// native input formats. No resampling or network service is needed here.
@available(iOS 26, macOS 26, *)
private final class ClassroomCaptionAnalyzer {
    private let module:SpeechTranscriber
    private let analyzer:SpeechAnalyzer
    private let format:AVAudioFormat
    private let inputs=AsyncStream<AnalyzerInput>.makeStream(bufferingPolicy:.bufferingNewest(32))
    @MainActor private var results:Task<Void,Never>?
    @MainActor private var idle:Task<Void,Never>?
    private let clockLock=NSLock()
    private var lastInput:TimeInterval?

    private init(_ module:SpeechTranscriber, format:AVAudioFormat) {
        self.module=module
        self.analyzer=SpeechAnalyzer(modules:[module])
        self.format=format
    }

    static func available(for language:Locale) async -> ClassroomCaptionAnalyzer? {
        guard SpeechTranscriber.isAvailable,let locale=await SpeechTranscriber.supportedLocale(equivalentTo:language) else{return nil}
        let module=SpeechTranscriber(locale:locale,preset:.progressiveTranscription)
        guard let format=await module.availableCompatibleAudioFormats.first(where:{
            $0.sampleRate == 16_000 && $0.channelCount == 1 && $0.commonFormat == .pcmFormatInt16
        }) else{return nil}
        return ClassroomCaptionAnalyzer(module,format:format)
    }

    @MainActor func start(preparing:@MainActor () -> Void, result:@escaping @MainActor (String) -> Void,
               failure:@escaping @MainActor (String) -> Void) async throws {
        if let install=try await AssetInventory.assetInstallationRequest(supporting:[module]) {
            preparing()
            try await install.downloadAndInstall()
        }
        try Task.checkCancellation()
        try await analyzer.prepareToAnalyze(in:format)
        try Task.checkCancellation()
        results=Task {
            do {
                for try await entry in module.results {
                    guard !Task.isCancelled else{return}
                    let text=String(entry.text.characters)
                    if !text.isEmpty {result(text)}
                }
            } catch {if !Task.isCancelled {failure(error.localizedDescription)}}
        }
        try await analyzer.start(inputSequence:inputs.stream)
        try Task.checkCancellation()
        idle=Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for:.milliseconds(400))
                guard !Task.isCancelled,let self else{return}
                if takePause() {try? await analyzer.finalize(through:nil)}
            }
        }
    }

    func receive(_ pcm:Data) {
        let frames=pcm.count/2
        guard frames>0,let buffer=AVAudioPCMBuffer(pcmFormat:format,frameCapacity:AVAudioFrameCount(frames)),let target=buffer.int16ChannelData else{return}
        buffer.frameLength=buffer.frameCapacity
        pcm.copyBytes(to:UnsafeMutableRawBufferPointer(start:target[0],count:frames*2))
        clockLock.withLock {
            lastInput=ProcessInfo.processInfo.systemUptime
            inputs.continuation.yield(AnalyzerInput(buffer:buffer))
        }
    }

    // A muted or disconnected sender provides no trailing samples. Give the
    // acoustic model a short silence interval to finalize the last spoken word.
    private func takePause() -> Bool {
        clockLock.withLock {
            guard let lastInput,ProcessInfo.processInfo.systemUptime-lastInput>0.8,
                  let silence=AVAudioPCMBuffer(pcmFormat:format,frameCapacity:16_000),
                  let samples=silence.int16ChannelData else{return false}
            self.lastInput=nil
            silence.frameLength=silence.frameCapacity
            samples[0].update(repeating:0,count:Int(silence.frameLength))
            inputs.continuation.yield(AnalyzerInput(buffer:silence))
            return true
        }
    }

    @MainActor func stop() {
        idle?.cancel()
        inputs.continuation.finish()
        results?.cancel()
        Task {await analyzer.cancelAndFinishNow()}
    }
}

@MainActor final class LiveCaptions: ObservableObject {
    @Published private(set) var source: CaptionSource?
    @Published private(set) var slot=0
    @Published private(set) var line=""
    @Published private(set) var status=""
    @Published private(set) var failure=""
    private var setup: Task<Void,Never>?
    private var stopAnalyzer: (() -> Void)?
    private var port: CaptionAudioPort?
    private var subscription: UUID?
    private var microphone: CaptionMicrophone?
    private var input: CaptionSpeechInput?
    private var task: SFSpeechRecognitionTask?
    private var recognizer: SFSpeechRecognizer?
    private var generation=UUID()
    private var segment=UUID()
    private var rotation: Task<Void,Never>?
    private var expiry: Task<Void,Never>?

    func start(_ source: CaptionSource, slot: Int, port: CaptionAudioPort?) {
        stop()
        self.slot=slot
        if source == .remote && port == nil {failure="请先连接该画面的发射端";return}
        self.source=source
        if source == .transcript {status="等待课堂转录";return}
        status="正在准备实时字幕"
        let current=generation
        setup=Task { [self] in
            let language=UserDefaults.standard.string(forKey:"classroom.language") ?? "zh-Hans"
            let locale=Locale(identifier:language=="en" ? "en-US" : language=="zh-Hant" ? "zh-TW" : "zh-CN")
            let receive:(Data)->Void
            if #available(macOS 26,iOS 26,*), let analyzer=await ClassroomCaptionAnalyzer.available(for:locale) {
                guard current == generation else{return}
                stopAnalyzer=analyzer.stop
                do {
                    try await analyzer.start(preparing:{if current == self.generation {self.status="正在下载本地字幕语言资源"}},
                        result:{ [weak self] text in if self?.generation==current {self?.status="正在聆听";self?.display(text)}},
                        failure:{ [weak self] reason in if self?.generation==current {self?.fail(reason)}})
                } catch {if current==generation {fail(error.localizedDescription)};return}
                receive=analyzer.receive
            } else {
                guard current == generation else{return}
                let authorization=await withCheckedContinuation { continuation in
                    SFSpeechRecognizer.requestAuthorization {continuation.resume(returning:$0)}
                }
                guard current == generation else {return}
                guard authorization == .authorized else {fail("请在系统设置允许语音识别");return}
                guard let recognizer=SFSpeechRecognizer(locale:locale),recognizer.isAvailable,recognizer.supportsOnDeviceRecognition else {
                    fail("当前设备未提供此语言的本地语音识别，请先下载语言资源；未上传录音");return
                }
                self.recognizer=recognizer
                let input=CaptionSpeechInput()
                self.input=input
                prepareSegment()
                receive=input.receive
            }
            guard current == generation else{return}
            if source == .remote, let port {
                self.port=port
                self.subscription=port.listen(receive)
                status="等待发射端声音，请开启共享字幕麦克风"
            } else {
                let mic=CaptionMicrophone(deliver:receive)
                microphone=mic
                do {
                    try await mic.start { [weak self] message in
                        Task { @MainActor in if self?.generation == current {self?.fail(message)} }
                    }
                    if current == generation && line.isEmpty {status="正在聆听"}
                } catch {if current == generation {fail(error.localizedDescription)}}
            }
        }
    }

    func stop() {
        generation=UUID(); segment=UUID()
        setup?.cancel(); setup=nil
        stopAnalyzer?(); stopAnalyzer=nil
        input?.stop(); input=nil
        if let subscription {port?.cancel(subscription)}
        port=nil; subscription=nil
        microphone?.stop(); microphone=nil
        rotation?.cancel(); rotation=nil; expiry?.cancel(); expiry=nil
        task?.cancel(); task=nil; recognizer=nil
        source=nil; line=""; status=""; failure=""
    }

    func routeChanged(slot:Int, port:CaptionAudioPort?) {
        if self.slot == slot && source == .remote {start(.remote,slot:slot,port:port)}
    }

    private func fail(_ reason:String) {stop(); failure=reason}

    private func prepareSegment() {
        let id=UUID()
        segment=id
        rotation?.cancel(); rotation=nil
        input?.prepare { [weak self] in Task { @MainActor in self?.beginSegment(id) } }
        task?.cancel(); task=nil
    }

    private func beginSegment(_ id:UUID) {
        guard segment == id, let recognizer, let input else{return}
        let request=SFSpeechAudioBufferRecognitionRequest()
        request.requiresOnDeviceRecognition=true
        request.shouldReportPartialResults=true
        let vocabulary=UserDefaults.standard.string(forKey:"mobile.transcriptVocabulary") ?? ""
        request.contextualStrings=Array(vocabulary.components(separatedBy:CharacterSet(charactersIn:",，;；\n")).filter{!$0.isEmpty}.prefix(100))
        request.taskHint = .dictation
        request.addsPunctuation=true
        status="正在聆听"
        task=recognizer.recognitionTask(with:request) { [weak self] result,error in
            let text=result?.bestTranscription.formattedString
            let final=result?.isFinal == true
            Task { @MainActor in
                guard let self, self.segment == id else{return}
                if let text, !text.isEmpty {self.display(text)}
                if final {self.prepareSegment()}
                else if let error=error as NSError? {
                    if error.domain=="kAFAssistantErrorDomain" && [203,1107,1110].contains(error.code) {self.prepareSegment()}
                    else {self.fail(error.localizedDescription)}
                }
            }
        }
        input.attach(request)
        rotation=Task { [weak self] in
            try? await Task.sleep(for:.seconds(53))
            guard !Task.isCancelled,let self,self.segment==id else{return}
            self.prepareSegment()
        }
    }

    func transcript(_ value:String) {
        if source == .transcript && !value.isEmpty {display(value)}
    }

    private func display(_ value:String) {
        line=String(value.suffix(75))
        expiry?.cancel()
        expiry=Task { [weak self] in
            try? await Task.sleep(for:.seconds(5))
            guard !Task.isCancelled else {return}
            self?.line=""
        }
    }
}

struct CaptionControl: View {
    @ObservedObject var captions: LiveCaptions
    let slot:Int
    let port:CaptionAudioPort?
    private var enabled:Bool {captions.slot==slot && captions.source != nil}
    var body: some View {
        Menu {
            ForEach(CaptionSource.allCases,id:\.self) {source in
                Button {captions.start(source,slot:slot,port:port)} label:{
                    if enabled && captions.source == source {Label(L(source.rawValue),systemImage:"checkmark")}
                    else {Text(L(source.rawValue))}
                }
            }
            if enabled || (captions.slot==slot && !captions.failure.isEmpty) {Divider(); Button("关闭字幕"){captions.stop()} }
        } label: {Label(L(enabled ? "字幕已开启" : "实时字幕"),systemImage:enabled ? "captions.bubble.fill" : "captions.bubble")}
        .fixedSize()
        .onChange(of:port.map(ObjectIdentifier.init)){_,_ in captions.routeChanged(slot:slot,port:port)}
    }
}
struct CaptionOverlay: View {
    @ObservedObject var captions: LiveCaptions
    let slot:Int
    var body: some View {
        if captions.slot==slot && (captions.source != nil || !captions.failure.isEmpty) {
            let text=captions.line.isEmpty ? L(captions.failure.isEmpty ? captions.status : captions.failure) : captions.line
            if !text.isEmpty {
                Text(verbatim:text).font(.system(captions.line.isEmpty ? .callout : .title3,weight:.semibold))
                    .foregroundStyle(.white).lineLimit(2).truncationMode(.head).multilineTextAlignment(.center)
                    .padding(.horizontal,12).padding(.vertical,6).background(.black.opacity(0.78),in:RoundedRectangle(cornerRadius:8))
                    .padding(.horizontal,14).allowsHitTesting(false)
            }
        }
    }
}

#if os(iOS)
@MainActor final class SenderCaptionMic:ObservableObject {
    @Published private(set) var allowed=false
    @Published private(set) var status=""
    private var ports=[CaptionAudioPort]()
    private var mic:CaptionMicrophone?
    private var sharing=false

    func observe(_ ports:[CaptionAudioPort]) {
        self.ports=ports
        for port in ports {port.peerDemandChanged={ [weak self] in Task { @MainActor in self?.refresh() } }}
    }

    func setAllowed(_ enabled:Bool) {allowed=enabled;status="";refresh()}
    func setSharing(_ sharing:Bool) {
        self.sharing=sharing
        if !sharing {setAllowed(false)} else {refresh()}
    }

    private func refresh() {
        guard allowed && sharing && ports.contains(where:{$0.sending}) else {
            mic?.stop(); mic=nil
            ports.forEach{$0.clearAudio()}
            if allowed {status="等待接收端开启字幕"}
            return
        }
        guard mic == nil else{return}
        let ports=self.ports
        let capture=CaptionMicrophone { bytes in ports.forEach{$0.offer(bytes)} }
        mic=capture
        status="正在准备字幕麦克风"
        func failed(_ message:String) {
            guard mic === capture else{return}
            setAllowed(false);status=message
        }
        Task {
            do {
                try await capture.start {message in Task { @MainActor in failed(message) }}
                if mic === capture {status="正在共享字幕麦克风"}
            } catch { failed(error.localizedDescription) }
        }
    }
}
#endif
