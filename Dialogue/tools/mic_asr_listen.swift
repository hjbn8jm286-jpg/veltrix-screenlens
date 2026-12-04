import AVFoundation
import Foundation
import Speech

/// V-Lens Dialogue mic ASR CLI — on-device only, JSON on stdout, never simulates success.

struct Options {
    var seconds: Double = 6
    var locale: String = "zh-CN"
}

func parseArgs() -> Options {
    var opts = Options()
    var args = Array(CommandLine.arguments.dropFirst())
    while !args.isEmpty {
        let a = args.removeFirst()
        switch a {
        case "--seconds":
            if let v = args.first, let d = Double(v) {
                opts.seconds = max(1.0, min(d, 30.0))
                args.removeFirst()
            }
        case "--locale":
            if let v = args.first {
                opts.locale = v
                args.removeFirst()
            }
        default:
            break
        }
    }
    return opts
}

func emit(_ obj: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]),
       let line = String(data: data, encoding: .utf8) {
        FileHandle.standardOutput.write(Data((line + "\n").utf8))
    } else {
        FileHandle.standardOutput.write(Data("{\"ok\":false,\"error\":\"json_encode_failed\",\"simulated\":false}\n".utf8))
    }
}

func requestSpeechAuth(completion: @escaping (SFSpeechRecognizerAuthorizationStatus) -> Void) {
    SFSpeechRecognizer.requestAuthorization { status in
        DispatchQueue.main.async { completion(status) }
    }
}

func requestMicAuth(completion: @escaping (Bool) -> Void) {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized:
        completion(true)
    case .notDetermined:
        AVCaptureDevice.requestAccess(for: .audio) { ok in
            DispatchQueue.main.async { completion(ok) }
        }
    default:
        completion(false)
    }
}

final class Listener: NSObject {
    let engine = AVAudioEngine()
    var request: SFSpeechAudioBufferRecognitionRequest?
    var task: SFSpeechRecognitionTask?
    var partials: [String] = []
    var finalText = ""
    var errorText = ""
    let lock = NSLock()
    var finished = false

    func finish(code: Int32, payload: [String: Any]) {
        guard !finished else { return }
        finished = true
        engine.inputNode.removeTap(onBus: 0)
        if engine.isRunning { engine.stop() }
        request?.endAudio()
        task?.cancel()
        emit(payload)
        exit(code)
    }

    func run(seconds: Double, locale: String) {
        requestSpeechAuth { [weak self] speechStatus in
            guard let self else { return }
            guard speechStatus == .authorized else {
                self.finish(code: 2, payload: [
                    "ok": false,
                    "error": "speech_authorization_\(speechStatus.rawValue)",
                    "simulated": false,
                    "source": "microphone",
                ])
                return
            }
            requestMicAuth { micOK in
                guard micOK else {
                    self.finish(code: 3, payload: [
                        "ok": false,
                        "error": "microphone_permission_denied",
                        "simulated": false,
                        "source": "microphone",
                        "hint": "Grant Microphone to Terminal/Cursor in System Settings → Privacy & Security.",
                    ])
                    return
                }
                self.startRecognition(seconds: seconds, locale: locale)
            }
        }
    }

    func startRecognition(seconds: Double, locale: String) {
        guard let recognizer = SFSpeechRecognizer(locale: Locale(identifier: locale)),
              recognizer.isAvailable
        else {
            finish(code: 4, payload: [
                "ok": false,
                "error": "speech_recognizer_unavailable",
                "locale": locale,
                "simulated": false,
                "source": "microphone",
            ])
            return
        }
        if !recognizer.supportsOnDeviceRecognition {
            finish(code: 5, payload: [
                "ok": false,
                "error": "on_device_recognition_unavailable",
                "locale": locale,
                "simulated": false,
                "source": "microphone",
                "note": "Download the language pack in System Settings; cloud ASR is refused.",
            ])
            return
        }

        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        request.requiresOnDeviceRecognition = true
        request.taskHint = .dictation
        if #available(macOS 13.0, *) {
            request.addsPunctuation = true
        }
        request.contextualStrings = ["V-Lens", "Entity", "entity_hello", "unittest", "MedCore", "V-Mail", "VOS"]
        self.request = request

        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else {
            finish(code: 6, payload: [
                "ok": false,
                "error": "no_usable_microphone_input",
                "sample_rate": format.sampleRate,
                "channels": format.channelCount,
                "simulated": false,
                "source": "microphone",
            ])
            return
        }

        input.installTap(onBus: 0, bufferSize: 1024, format: format) { [weak self] buffer, _ in
            self?.request?.append(buffer)
        }

        task = recognizer.recognitionTask(with: request) { [weak self] result, error in
            guard let self else { return }
            self.lock.lock()
            if let result {
                let text = result.bestTranscription.formattedString
                if !text.isEmpty {
                    if self.partials.last != text {
                        self.partials.append(text)
                    }
                    self.finalText = text
                }
            }
            if let error {
                self.errorText = error.localizedDescription
            }
            let isFinal = result?.isFinal == true
            let errCopy = self.errorText
            self.lock.unlock()
            if isFinal || error != nil {
                // Prefer waiting until capture window ends unless hard error.
                if error != nil && self.finalText.isEmpty {
                    self.finish(code: 9, payload: [
                        "ok": false,
                        "error": errCopy,
                        "simulated": false,
                        "source": "microphone",
                        "on_device": true,
                    ])
                }
            }
        }

        do {
            try engine.start()
        } catch {
            finish(code: 7, payload: [
                "ok": false,
                "error": "audio_engine_start_failed",
                "detail": error.localizedDescription,
                "simulated": false,
                "source": "microphone",
            ])
            return
        }

        DispatchQueue.main.asyncAfter(deadline: .now() + seconds) { [weak self] in
            guard let self else { return }
            self.request?.endAudio()
            self.engine.inputNode.removeTap(onBus: 0)
            if self.engine.isRunning { self.engine.stop() }
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                self.lock.lock()
                let text = self.finalText.trimmingCharacters(in: .whitespacesAndNewlines)
                let partials = self.partials
                let err = self.errorText
                self.lock.unlock()
                if text.isEmpty {
                    self.finish(code: 8, payload: [
                        "ok": false,
                        "error": err.isEmpty ? "no_speech_recognized" : err,
                        "partials": partials,
                        "seconds": seconds,
                        "locale": locale,
                        "sample_rate": format.sampleRate,
                        "channels": Int(format.channelCount),
                        "simulated": false,
                        "source": "microphone",
                        "on_device": true,
                    ])
                } else {
                    self.finish(code: 0, payload: [
                        "ok": true,
                        "text": text,
                        "partials": partials,
                        "seconds": seconds,
                        "locale": locale,
                        "sample_rate": format.sampleRate,
                        "channels": Int(format.channelCount),
                        "simulated": false,
                        "source": "microphone",
                        "on_device": true,
                    ])
                }
            }
        }
    }
}

let opts = parseArgs()
FileHandle.standardError.write(Data("vlens-mic-asr starting seconds=\(opts.seconds) locale=\(opts.locale)\n".utf8))
let listener = Listener()
listener.run(seconds: opts.seconds, locale: opts.locale)
RunLoop.main.run()
