import Foundation
import Speech
import AVFoundation
import Combine

final class MobileSpeech:ObservableObject {
    @Published var listening=false
    @Published var partial=""
    @Published var status="本地实时转录"
    private let lock=NSLock()
    private var request:SFSpeechAudioBufferRecognitionRequest?
    private var task:SFSpeechRecognitionTask?
    private var recognizer:SFSpeechRecognizer?
    private var engine:AVAudioEngine?
    private var running=false
    private var generation=UUID()
    private var onText:((String,Bool)->Void)?
    @MainActor func prepare(onText:@escaping(String,Bool)->Void)async throws {
        stop()
        let authorized=await withCheckedContinuation{continuation in SFSpeechRecognizer.requestAuthorization{continuation.resume(returning:$0 == .authorized)}}
        guard authorized else{throw NoteError(text:"请在系统设置允许语音识别")}
        let language=UserDefaults.standard.string(forKey:"classroom.language") ?? "zh-Hans"
        guard let recognizer=SFSpeechRecognizer(locale:Locale(identifier:language=="en" ? "en-US":language=="zh-Hant" ? "zh-TW":"zh-CN")),recognizer.isAvailable,recognizer.supportsOnDeviceRecognition else{throw NoteError(text:"当前设备未提供此语言的本地语音识别，请先下载语言资源；未上传录音")}
        self.recognizer=recognizer;self.onText=onText;running=true;listening=true;status="正在进行本地实时转录";beginRequest()
    }
    @MainActor private func beginRequest(){guard running,let recognizer else{return};let id=UUID();generation=id;partial="";let request=SFSpeechAudioBufferRecognitionRequest();request.shouldReportPartialResults=true;request.requiresOnDeviceRecognition=true;request.taskHint = .dictation;request.addsPunctuation=true;request.contextualStrings=(UserDefaults.standard.string(forKey:"mobile.transcriptVocabulary") ?? "窦房结,房室结,心脏,动脉,静脉,解剖学,生理学").components(separatedBy:CharacterSet(charactersIn:",，;；\n")).filter{!$0.isEmpty}.prefix(100).map{String($0)};lock.lock();self.request=request;lock.unlock();task=recognizer.recognitionTask(with:request){[weak self] result,error in DispatchQueue.main.async{guard let self,self.generation==id,self.running else{return};if let result{let text=result.bestTranscription.formattedString;self.partial=text;self.onText?(text,result.isFinal);if result.isFinal{self.task=nil;self.beginRequest()}};if let error{self.status="转录停止："+error.localizedDescription;self.stop()}}}}
    func append(_ sample:CMSampleBuffer){lock.lock();request?.appendAudioSampleBuffer(sample);lock.unlock()}
    @MainActor func startMicrophone(onText:@escaping(String,Bool)->Void)async throws {
        let allowed=await withCheckedContinuation{continuation in AVAudioApplication.requestRecordPermission{continuation.resume(returning:$0)}}
        guard allowed else{throw NoteError(text:"请允许麦克风访问")}
        try await prepare(onText:onText)
        do{let session=AVAudioSession.sharedInstance();try session.setCategory(.playAndRecord,mode:.measurement,options:[.defaultToSpeaker,.allowBluetooth]);try session.setActive(true);let engine=AVAudioEngine();let input=engine.inputNode;let format=input.outputFormat(forBus:0);guard format.sampleRate>0 else{throw NoteError(text:"没有可用麦克风")};input.installTap(onBus:0,bufferSize:1024,format:format){[weak self] buffer,_ in guard let self else{return};self.lock.lock();self.request?.append(buffer);self.lock.unlock()};try engine.start();self.engine=engine}catch{stop();throw error}
    }
    @MainActor func stop(){running=false;generation=UUID();if let engine{engine.inputNode.removeTap(onBus:0);engine.stop();self.engine=nil;try? AVAudioSession.sharedInstance().setActive(false,options:.notifyOthersOnDeactivation)};lock.lock();let request=self.request;self.request=nil;lock.unlock();request?.endAudio();task?.cancel();task=nil;if !partial.isEmpty{onText?(partial,true)};onText=nil;listening=false}
}
