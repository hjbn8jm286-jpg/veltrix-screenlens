import XCTest
import UIKit
import AVFoundation
import SwiftUI
import CoreMedia
import CoreImage
import Speech
import LiveKit
import Security
@testable import ScreenLensCompanion

final class NativeReceiverTests:XCTestCase {
    func testSwitchingLanguagesUpdatesExistingStatusMessages() {
        let defaults = UserDefaults.standard
        let key = "classroom.language"
        let previous = defaults.object(forKey: key)
        defer {
            if let previous { defaults.set(previous, forKey: key) }
            else { defaults.removeObject(forKey: key) }
        }
        let path = "/Documents/课堂笔记.txt"
        defaults.set("en", forKey: key)
        XCTAssertEqual(L("摄像头发射端"), "Camera sender")
        XCTAssertEqual(L("无线输入 1920 × 1080"), "Wireless input 1920 × 1080")
        XCTAssertEqual(L("已自动保存 · 32字"), "Autosaved · 32 characters")
        XCTAssertEqual(L("保存到：" + path), "Saved to: " + path)
        defaults.set("zh-Hant", forKey: key)
        XCTAssertEqual(L("保存到：" + path), "儲存到：" + path)
        XCTAssertEqual(L("摄像头发射端"), "攝影機發射端")
        defaults.set("zh-Hans", forKey: key)
        XCTAssertEqual(L("无线输入 1920 × 1080"), "无线输入 1920 × 1080")
    }

    func testMobileAIParsesBothServicesAndRejectsIncompleteAnswers() throws {
        let open = try MobileAI.endpoint(" https://api.openai.com/v1/ ")
        let deep = try MobileAI.endpoint("https://api.deepseek.com")
        XCTAssertEqual(open.absoluteString,MobileAI.openAI)
        XCTAssertEqual(deep.absoluteString,MobileAI.deepseek)
        XCTAssertThrowsError(try MobileAI.endpoint("https://user@example.org"))
        for (url, task) in [(open,MobileAITask.proofread), (deep,.explanation)] {
            let request = try MobileAI.request(task,prompt:"示例文字",endpoint:url,model:"test",key:"fixture",instruction:task.instruction(language:"English"))
            let body = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(request.httpBody)) as? [String:Any])
            XCTAssertEqual(request.value(forHTTPHeaderField:"Authorization"), "Bearer fixture")
            XCTAssertNotNil(body[url == open ? "max_completion_tokens" : "max_tokens"])
            XCTAssertEqual((body["messages"] as? [[String:String]])?.last?["content"],"示例文字")
            XCTAssertThrowsError(try MobileAI.request(task,prompt:" ",endpoint:url,model:"test",key:"fixture",instruction:""))
        }
        let okay = try XCTUnwrap(HTTPURLResponse(url:deep,statusCode:200,httpVersion:nil,headerFields:nil))
        for content:Any in ["  answer  ", [["type":"text","text":"answer"]]] {
            let data = try JSONSerialization.data(withJSONObject:["choices":[["finish_reason":"stop","message":["content":content]]]])
            XCTAssertEqual(try MobileAI.answer(data,response:okay),"answer")
        }
        for reason in ["length","stop"] {
            let data = try JSONSerialization.data(withJSONObject:["choices":[["finish_reason":reason,"message":["content":reason == "length" ? "partial" : ""]]]])
            XCTAssertThrowsError(try MobileAI.answer(data,response:okay))
        }
        let limited = try XCTUnwrap(HTTPURLResponse(url:deep,statusCode:429,httpVersion:nil,headerFields:["Retry-After":"13"]))
        XCTAssertThrowsError(try MobileAI.answer(Data(),response:limited)) { error in
            XCTAssertEqual((error as? AIServiceFailure)?.retryAfter,13)
        }
    }

    @MainActor func testDeepSeekProfilesRouteIndependently() throws {
        let suite="ScreenLensAI."+UUID().uuidString
        let defaults=try XCTUnwrap(UserDefaults(suiteName:suite))
        defer {defaults.removePersistentDomain(forName:suite)}
        defaults.set(MobileAI.deepseek,forKey:"mobile.ai.endpoint")
        defaults.set("deepseek-flash",forKey:"mobile.ai.model")
        let profiles=AIModelProfiles(defaults:defaults)
        let endpoint=try MobileAI.endpoint(MobileAI.deepseek)
        XCTAssertNotEqual(profiles.original.keyAccount(for:endpoint),profiles.paul.keyAccount(for:endpoint))
        for slot in [AIModelSlot.paul,.original] {
            profiles.select(slot)
            let selected=AIModelProfiles(defaults:defaults).active
            for task in [MobileAITask.explanation,.proofread,.test] {
                let request=try MobileAI.request(task,prompt:"Sample",endpoint:endpoint,model:selected.model,key:"fixture",instruction:"Reply")
                let body=try XCTUnwrap(JSONSerialization.jsonObject(with:XCTUnwrap(request.httpBody)) as? [String:Any])
                XCTAssertEqual(body["model"] as? String,slot == .paul ? "deepseek-v4-pro" : "deepseek-flash")
            }
        }
    }

    @MainActor func testStudyServicesOnlyLaunchInstalledApps() async {
        var available = [String]()
        for app in StudyApp.all {
            var attempted = [URL]()
            let opened = await app.open { url, options in
                attempted.append(url)
                if url.scheme == "https" { XCTAssertEqual(options[.universalLinksOnly] as? Bool,true) }
                return false
            }
            XCTAssertFalse(opened)
            XCTAssertEqual(attempted.map(\.scheme), [app.scheme, "https"])
            if let url = attempted.first, UIApplication.shared.canOpenURL(url) { available.append(app.name) }
        }
        print("Native app schemes available on this device: " + available.joined(separator:", "))
    }

    @MainActor func testFullscreenReceiverFillsLandscapeAndPortraitFrames() async throws {
        let input = MobileWallInput(slot: 1, camera: PhoneCamera(label: "FillGeometry"))
        defer { withExtendedLifetime(input) {} }
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at:folder) }
        let view = MobileReceiverCanvas(camera:input.camera,stage:input.stage,notes:MobileNotebook(directory:folder),scenes:input.scenes,fullscreenMode:true) {}
        let host = UIHostingController(rootView:view.ignoresSafeArea())
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene:scene)
        window.rootViewController=host;window.isHidden=false
        defer { window.isHidden=true }
        let context=CIContext()
        for size in [CGSize(width:640,height:360),CGSize(width:360,height:640)] {
            input.camera.received = UIGraphicsImageRenderer(size:size).image { renderer in
                UIColor.green.setFill();renderer.fill(CGRect(origin:.zero,size:size))
            }
            host.view.setNeedsLayout();host.view.layoutIfNeeded()
            try await Task.sleep(for:.milliseconds(120))
            let snapshot = UIGraphicsImageRenderer(bounds:host.view.bounds).image { _ in host.view.drawHierarchy(in:host.view.bounds,afterScreenUpdates:true) }
            let image=CIImage(cgImage:try XCTUnwrap(snapshot.cgImage))
            for x in [0.09,0.91] { for y in [0.10,0.90] {
                var rgb=[UInt8](repeating:0,count:4)
                context.render(image,toBitmap:&rgb,rowBytes:4,bounds:CGRect(x:floor(image.extent.width*x),y:floor(image.extent.height*y),width:1,height:1),format:.RGBA8,colorSpace:CGColorSpaceCreateDeviceRGB())
                XCTAssertGreaterThan(rgb[1],200,"Frame \(size), corner \(x), \(y): \(rgb)")
                XCTAssertLessThan(rgb[0],50)
            }}
        }
    }

    func testConfiguredMobileAIConnection() async throws {
        guard ProcessInfo.processInfo.environment["LENS_DEVICE_SERVICE_CHECK"] == "1" else { throw XCTSkip("Opt-in service integration") }
        let profile=await AIModelProfiles.shared.active
        guard let host=URL(string:profile.endpoint)?.host?.lowercased(),["api.deepseek.com","api.openai.com"].contains(host),
              let connection=try? profile.connection() else {throw XCTSkip("No configured official service credential on this device")}
        let result=try await MobileAI.shared.perform(.test,"OK",connection:connection)
        XCTAssertFalse(result.text.isEmpty)
    }

    @MainActor func testInstalledGrokOpensViaNativeLink() async throws {
        guard ProcessInfo.processInfo.environment["LENS_DEVICE_SERVICE_CHECK"] == "1" else { throw XCTSkip("Opt-in device with Grok installed") }
        let grok = try XCTUnwrap(StudyApp.all.first { $0.name=="Grok" })
        let opened = await grok.open()
        XCTAssertTrue(opened)
    }

    @MainActor func testTLSReceiverPairsAndTransfersFrames()async throws {
        let receiver=MobileTLSReceiver(channel:"IntegrationTest")
        let client=DirectCameraLink()
        receiver.start();defer{client.disconnect();receiver.stop()}
        for _ in 0..<100 where receiver.port.isEmpty{try await Task.sleep(for:.milliseconds(50))}
        XCTAssertFalse(receiver.port.isEmpty,receiver.status)
        guard !receiver.port.isEmpty else{return}
        client.connect(host:"127.0.0.1",port:receiver.port,pin:receiver.pin,code:receiver.code)
        for _ in 0..<100 where !client.connected{try await Task.sleep(for:.milliseconds(50))}
        XCTAssertTrue(client.connected,client.status)
        guard client.connected else{return}
        let received=expectation(description:"paired TLS frame")
        let image=Data([0,1,2,3,4,5,6])
        receiver.onFrame={data in XCTAssertEqual(data,image);received.fulfill()}
        client.sendFrame(image)
        await fulfillment(of:[received],timeout:5)
    }
    @MainActor func testCaptionAudioOverTLSAndRemoteStop() async throws {
        let receiver=MobileTLSReceiver(channel:"CaptionsTest"), sender=DirectCameraLink()
        receiver.start()
        defer {sender.disconnect();receiver.stop()}
        for _ in 0..<120 where receiver.port.isEmpty {try await Task.sleep(for:.milliseconds(50))}
        sender.connect(host:"127.0.0.1",port:receiver.port,pin:receiver.pin,code:receiver.code)
        for _ in 0..<120 where !sender.connected {try await Task.sleep(for:.milliseconds(50))}
        XCTAssertTrue(sender.connected)
        let sound=Data(repeating:97,count:640),frame=Data([0xff,0xd8,0xff,0xd9])
        let gotSound=expectation(description:"PCM from paired sender"),gotVideo=expectation(description:"Camera image after stripping audio")
        let id=receiver.captionAudio.listen {bytes in XCTAssertEqual(bytes,sound);gotSound.fulfill()}
        sender.sendFrame(frame)
        for _ in 0..<120 where !sender.captionAudio.sending {try await Task.sleep(for:.milliseconds(25))}
        XCTAssertTrue(sender.captionAudio.sending)
        receiver.onFrame={bytes in XCTAssertEqual(bytes,frame);gotVideo.fulfill()}
        sender.captionAudio.offer(sound);sender.sendFrame(frame)
        await fulfillment(of:[gotSound,gotVideo],timeout:5)
        receiver.onFrame=nil;receiver.captionAudio.cancel(id)
        for _ in 0..<120 where !sender.isReadyForFrame() {try await Task.sleep(for:.milliseconds(25))}
        sender.sendFrame(frame)
        for _ in 0..<120 where sender.captionAudio.sending {try await Task.sleep(for:.milliseconds(25))}
        XCTAssertFalse(sender.captionAudio.sending)
        XCTAssertTrue(sender.connected)
    }

    @MainActor func testMicrophoneAlongsideLiveSenderCamera() async throws {
        guard ProcessInfo.processInfo.environment["LENS_CAPTION_MIC"]=="1" else {throw XCTSkip("Requires an unlocked, consenting physical device")}
        let camera=PhoneCamera(label:"caption hardware check")
        camera.start(); camera.receiving=false
        defer {camera.receiving=true;camera.link.stop()}
        for _ in 0..<80 where !camera.session.isRunning {try await Task.sleep(for:.milliseconds(100))}
        guard camera.session.isRunning else {throw XCTSkip("Camera unavailable")}
        let port=CaptionAudioPort(),sharing=SenderCaptionMic()
        sharing.observe([port]);sharing.setSharing(true)
        defer {sharing.setSharing(false)}
        port.setPeerDemand(true)
        XCTAssertEqual(port.pack(Data([42])),Data([42]))
        sharing.setAllowed(true)
        var bytes=0
        for _ in 0..<200 where bytes<8_000 {
            try await Task.sleep(for:.milliseconds(100))
            if !sharing.allowed {throw XCTSkip("Microphone unavailable: "+sharing.status)}
            let packet=port.pack(Data([42]))
            if packet.count>7 {bytes+=packet.count-8}
        }
        if AVCaptureDevice.authorizationStatus(for:.audio) != .authorized {throw XCTSkip("Microphone permission pending or denied.")}
        XCTAssertGreaterThanOrEqual(bytes,8_000,sharing.status)
        XCTAssertTrue(camera.session.isRunning)
        XCTAssertFalse(camera.session.isInterrupted)
        port.setPeerDemand(false)
        try await Task.sleep(for:.milliseconds(200))
        XCTAssertEqual(port.pack(Data([42])),Data([42]))
        if bytes>0 {print("Real microphone delivered "+String(bytes)+" PCM bytes alongside a running camera; remote stop verified.")}
    }

    // An explicitly enabled hardware run supplies a spoken fixture from the Mac.
    // It traverses the same PCM input and on-device recognizer as a paired sender.
    @MainActor func testRecognizesSpokenCaptionFixture() async throws {
        let env=ProcessInfo.processInfo.environment
        guard let encoded=env["LENS_CAPTION_PCM"],let audio=Data(base64Encoded:encoded) else {throw XCTSkip("Requires spoken PCM fixture")}
        let captions=LiveCaptions(),receiver=CaptionAudioPort(),sender=CaptionAudioPort()
        receiver.demandChanged={sender.setPeerDemand($0)}
        let defaults=UserDefaults.standard,key="classroom.language",previous=defaults.object(forKey:key)
        let expected=env["LENS_CAPTION_EXPECT"] ?? "class"
        defaults.set(env["LENS_CAPTION_LANGUAGE"] ?? "en",forKey:key)
        defer {captions.stop();defaults.set(previous,forKey:key)}
        captions.start(.remote,slot:2,port:receiver)
        for _ in 0..<400 where !receiver.requested && captions.failure.isEmpty {try await Task.sleep(for:.milliseconds(100))}
        guard receiver.requested else {throw XCTSkip("Speech permission or model unavailable: "+captions.failure)}
        var seen=""
        for i in stride(from:0,to:audio.count,by:1280) {
            sender.offer(audio.subdata(in:i..<min(i+1280,audio.count)))
            _=receiver.unpack(sender.pack(Data([1])))
            if !captions.line.isEmpty {seen=captions.line}
            try await Task.sleep(for:.milliseconds(40))
        }
        for _ in 0..<100 where !seen.lowercased().contains(expected) {
            if !captions.line.isEmpty {seen=captions.line}
            try await Task.sleep(for:.milliseconds(50))
        }
        XCTAssertTrue(seen.lowercased().contains(expected),"Recognized: "+seen+" "+captions.failure)
        print("On-device speech fixture: "+seen)
        captions.stop()
        XCTAssertFalse(receiver.requested)
        XCTAssertTrue(captions.line.isEmpty)
    }

    @MainActor func testEnteringAndExitingFullScreenReusesCameraLayer() async throws {
        let camera = PhoneCamera()
        func stage(_ fullscreen: Bool) -> some View {
            SenderViewfinder(camera: camera, fullscreen: fullscreen) { Text("Controls") }
        }
        let host = UIHostingController(rootView: stage(false))
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene: scene)
        window.frame = CGRect(x: 0, y: 0, width: 480, height: 640)
        window.rootViewController = host; window.isHidden = false
        defer { window.isHidden = true }
        func findPreview(_ parent: UIView) -> PhonePreview.Surface? {
            if let surface = parent as? PhonePreview.Surface { return surface }
            return parent.subviews.lazy.compactMap(findPreview).first
        }
        for _ in 0..<50 where findPreview(host.view) == nil {
            host.view.layoutIfNeeded(); try await Task.sleep(for: .milliseconds(10))
        }
        let original = try XCTUnwrap(findPreview(host.view))
        let layer = try XCTUnwrap(original.layer as? AVCaptureVideoPreviewLayer)
        var fullArea: CGFloat?
        for full in [true, false, true, false] {
            host.rootView = stage(full)
            host.view.setNeedsLayout(); host.view.layoutIfNeeded()
            try await Task.sleep(for: .milliseconds(40))
            host.view.layoutIfNeeded()
            XCTAssertTrue(findPreview(host.view) === original)
            XCTAssertTrue(layer.session === camera.session)
            // The side controls consume width in landscape and height in portrait.
            let area = original.bounds.width * original.bounds.height
            if full { fullArea = area } else { XCTAssertLessThan(area, try XCTUnwrap(fullArea)) }
        }
    }

    @MainActor func testMobileVideoDecodesAcrossTLSAndPresentsTheLatestFrame() async throws {
        let sender = DirectCameraLink(), receiver = PhoneCamera(label: "CodecIntegration")
        receiver.start()
        receiver.useDirectReceiver()
        receiver.receiver.start()
        defer { sender.disconnect(); receiver.receiver.stop(); receiver.link.stop() }
        for _ in 0..<100 where receiver.receiver.port.isEmpty { try await Task.sleep(for: .milliseconds(40)) }
        sender.connect(host: "127.0.0.1", port: receiver.receiver.port, pin: receiver.receiver.pin, code: receiver.receiver.code)
        for _ in 0..<100 where !sender.connected { try await Task.sleep(for: .milliseconds(40)) }
        let ticket = try XCTUnwrap(sender.videoTicket())
        let encoder = LiveVideoEncoder(), ci = CIContext()
        var buffer: CVPixelBuffer?
        let attrs = [kCVPixelBufferIOSurfacePropertiesKey as String: [:]] as CFDictionary
        XCTAssertEqual(CVPixelBufferCreate(nil, 360, 640, kCVPixelFormatType_32BGRA, attrs, &buffer), kCVReturnSuccess)
        let pixels = try XCTUnwrap(buffer)
        for i in 0..<4 {
            ci.render(CIImage(color: i == 3 ? .white : .black).cropped(to: CGRect(x:0,y:0,width:360,height:640)), to:pixels)
            let encoded = try XCTUnwrap(encoder.encode(pixels, time: CMTime(value: Int64(i), timescale:30)))
            sender.sendFrame(encoded, videoTicket:ticket)
            for _ in 0..<120 where !sender.isReadyForFrame() { try await Task.sleep(for: .milliseconds(5)) }
            XCTAssertEqual(sender.videoTicket(), ticket)
        }
        let timeout = ContinuousClock.now + .seconds(3)
        while ContinuousClock.now < timeout {
            if let frame = receiver.received?.cgImage {
                var sample = [UInt8](repeating:0,count:4)
                ci.render(CIImage(cgImage:frame), toBitmap:&sample,rowBytes:4,bounds:CGRect(x:8,y:8,width:1,height:1),format:.RGBA8,colorSpace:CGColorSpaceCreateDeviceRGB())
                if sample[0] > 220 { XCTAssertEqual(frame.width,360); XCTAssertEqual(frame.height,640); return }
            }
            try await Task.sleep(for:.milliseconds(10))
        }
        XCTFail("The receiver did not present the final white portrait frame")
    }

    // Opt-in two-device test. Only the other half of this particular run may pair.
    @MainActor func testPairedPhoneToPadVideo() async throws {
        guard let run = ProcessInfo.processInfo.environment["LENS_PAIR_TEST"], !run.isEmpty else {
            throw XCTSkip("Requires a paired physical iPhone and iPad")
        }
        let isPad = UIDevice.current.userInterfaceIdiom == .pad
        let local = run + (isPad ? "-pad" : "-phone")
        let mac = ProcessInfo.processInfo.environment["LENS_MAC_RX"] == "1"
        let reverse = ProcessInfo.processInfo.environment["LENS_REVERSE"] == "1"
        let isReceiver = (reverse ? !isPad : isPad) && !mac
        let other = mac ? run + (isPad ? "-m2" : "-m1") : run + (isPad ? "-phone" : "-pad")
        let camera = PhoneCamera(label:local)
        camera.start()
        let link = camera.link
        link.requestCameraWhenConnected = false
        defer { link.stop() }
        var invited = false
        let deadline = ContinuousClock.now + .seconds(50)
        while link.connected.isEmpty && ContinuousClock.now < deadline {
            if isReceiver, link.invitation?.hasSuffix(other) == true { link.answer(true) }
            if !isReceiver, !invited, let peer = link.peers.first(where: { $0.displayName.hasSuffix(other) }) {
                link.connect(peer); invited = true
            }
            try await Task.sleep(for: .milliseconds(50))
        }
        guard link.connected.contains(where: { $0.displayName.hasSuffix(other) }) else { XCTFail("Test peer did not connect"); return }
        if let sampleText=ProcessInfo.processInfo.environment["LENS_PAIR_SPEECH"],
           let fixture=Data(base64Encoded:sampleText) {
            let picture=Data([42])
            if isReceiver {
                let captions=LiveCaptions()
                let defaults=UserDefaults.standard,key="classroom.language",previous=defaults.object(forKey:key)
                defaults.set("en",forKey:key)
                defer {captions.stop();defaults.set(previous,forKey:key)}
                for _ in 0..<160 where camera.received==nil {try await Task.sleep(for:.milliseconds(50))}
                captions.start(.remote,slot:1,port:link.captionAudio)
                var recognized=""
                for _ in 0..<400 where !recognized.lowercased().contains("class") && captions.failure.isEmpty {
                    if !captions.line.isEmpty {recognized=captions.line}
                    try await Task.sleep(for:.milliseconds(100))
                }
                XCTAssertTrue(recognized.lowercased().contains("class"),recognized+" "+captions.failure)
                XCTAssertNotNil(camera.received)
                print("PHYSICAL caption for spoken fixture: "+recognized)
                captions.stop()
                try await Task.sleep(for:.seconds(1))
                let roomAudio=expectation(description:"Physical sender microphone samples")
                let id=link.captionAudio.listen {pcm in if pcm.count>=2 {roomAudio.fulfill()} }
                roomAudio.assertForOverFulfill=false
                await fulfillment(of:[roomAudio],timeout:20)
                link.captionAudio.cancel(id)
                try await Task.sleep(for:.seconds(1))
            } else {
                camera.receiving=false;camera.sharing=true
                defer {camera.sharing=false;camera.receiving=true}
                for _ in 0..<400 where !link.captionAudio.sending {try await Task.sleep(for:.milliseconds(100))}
                XCTAssertTrue(link.captionAudio.sending)
                let phrase=fixture+Data(repeating:0,count:96_000)
                for i in stride(from:0,to:phrase.count,by:1280) {
                    if !link.captionAudio.sending {break}
                    link.captionAudio.offer(phrase.subdata(in:i..<min(i+1280,phrase.count)))
                    try await Task.sleep(for:.milliseconds(40))
                }
                for _ in 0..<250 where link.captionAudio.sending {try await Task.sleep(for:.milliseconds(100))}
                XCTAssertFalse(link.captionAudio.sending)
                let sharing=SenderCaptionMic()
                sharing.observe([link.captionAudio]);sharing.setSharing(true);sharing.setAllowed(true)
                defer {sharing.setSharing(false)}
                for _ in 0..<200 where !link.captionAudio.sending {try await Task.sleep(for:.milliseconds(25))}
                XCTAssertTrue(link.captionAudio.sending)
                for _ in 0..<800 where link.captionAudio.sending {try await Task.sleep(for:.milliseconds(25))}
                XCTAssertFalse(link.captionAudio.sending,sharing.status)
                XCTAssertEqual(link.captionAudio.pack(picture),picture)
                XCTAssertTrue(camera.session.isRunning)
                print("PHYSICAL sender camera active after receiver stopped its live microphone.")
            }
            return
        }
        let live = ProcessInfo.processInfo.environment["LENS_LIVE_CAPTURE"] == "1"
        let verifyCaptions=ProcessInfo.processInfo.environment["LENS_CAPTION_ROUTE"] == "1"
        let sample=Data(repeating:isPad ? 0x2a : 0x15,count:640)
        if verifyCaptions && isReceiver {
            let expected=Data(repeating:isPad ? 0x15 : 0x2a,count:640)
            let received=expectation(description:"Captions arrive on the peer video connection")
            var subscription:UUID?
            subscription=link.captionAudio.listen { bytes in
                guard bytes.count>=expected.count else{return}
                XCTAssertEqual(Data(bytes.prefix(expected.count)),expected)
                if let subscription {link.captionAudio.cancel(subscription)}
                received.fulfill()
            }
            await fulfillment(of:[received],timeout:12)
        }
        if live && !isReceiver {
            guard AVCaptureDevice.authorizationStatus(for:.video) == .authorized else { throw XCTSkip("Requires previously authorized device camera") }
            camera.receiving=false;camera.sharing=true
            defer {camera.sharing=false;camera.receiving=true}
            try await Task.sleep(for:.seconds(8))
            let capture = await withCheckedContinuation { continuation in
                camera.queue.async {
                    guard let device=(camera.session.inputs.first as? AVCaptureDeviceInput)?.device else {continuation.resume(returning:"none");return}
                    let dimensions=CMVideoFormatDescriptionGetDimensions(device.activeFormat.formatDescription)
                    continuation.resume(returning:"\(dimensions.width)x\(dimensions.height) sensor cap \(1/device.activeVideoMinFrameDuration.seconds) fps")
                }
            }
            print("PHYSICAL live sender \(local): \(capture), LAN=\(link.usesLocalVideoChannel)")
            XCTAssertNotEqual(capture,"none")
        } else if isReceiver {
            var count = 0
            var arrivals=[Double]()
            let frames = camera.frameStream.sink { image in if let image, (live || image.size == CGSize(width:1080,height:1920)) { count += 1;arrivals.append(ProcessInfo.processInfo.systemUptime) } }
            defer { frames.cancel() }
            let until = ContinuousClock.now + .seconds(20)
            while !link.connected.isEmpty && ContinuousClock.now < until { try await Task.sleep(for: .milliseconds(25)) }
            XCTAssertGreaterThanOrEqual(count, 20)
            print("PHYSICAL \(local) presented \(count) frames")
            if live, arrivals.count>1 {
                let gaps=zip(arrivals.dropFirst(),arrivals).map{($0-$1)*1000}.sorted()
                print("PHYSICAL \(local) live receive fps=\(Double(count-1)/(arrivals.last!-arrivals.first!)) inter-frame p95=\(gaps[Int(Double(gaps.count)*0.95)]) ms")
            }
        } else {
            let encoder = LiveVideoEncoder(), ci = CIContext()
            var buffer: CVPixelBuffer?
            let attrs = [kCVPixelBufferIOSurfacePropertiesKey as String: [:]] as CFDictionary
            XCTAssertEqual(CVPixelBufferCreate(nil,1080,1920,kCVPixelFormatType_32BGRA,attrs,&buffer),kCVReturnSuccess)
            let pixels = try XCTUnwrap(buffer)
            var elapsed: [Double] = []
            var sawDemand=false,sawStop=false
            for i in 0..<90 {
                if verifyCaptions {if link.captionAudio.sending {sawDemand=true;link.captionAudio.offer(sample)} else if sawDemand {sawStop=true}}
                let slide = CIImage(color: .white).cropped(to:CGRect(x:20+i*7,y:50,width:40,height:100))
                    .composited(over:CIImage(color:.black)).cropped(to:CGRect(x:0,y:0,width:1080,height:1920))
                ci.render(slide,to:pixels)
                for _ in 0..<200 where link.videoTicket() == nil { try await Task.sleep(for:.milliseconds(5)) }
                let ticket = try XCTUnwrap(link.videoTicket())
                let start = ProcessInfo.processInfo.systemUptime
                let packet = try XCTUnwrap(encoder.encode(pixels,time:CMTime(value:Int64(i),timescale:30)))
                link.sendVideo(packet,ticket:ticket)
                for _ in 0..<200 where !link.isReadyForFrame() { try await Task.sleep(for:.milliseconds(2)) }
                XCTAssertTrue(link.isReadyForFrame())
                elapsed.append((ProcessInfo.processInfo.systemUptime-start)*1000)
                try await Task.sleep(for:.milliseconds(25))
            }
            if verifyCaptions {XCTAssertTrue(sawDemand);XCTAssertTrue(sawStop);print("Caption PCM request, delivery and remote stop verified")}
            let sorted=elapsed.sorted()
            print("PHYSICAL \(local) → \(other), LAN=\(link.usesLocalVideoChannel) 1080p encode + wireless + decode + ACK (ms): p50=\(sorted[sorted.count/2]), p95=\(sorted[Int(Double(sorted.count)*0.95)])")
            try await Task.sleep(for:.milliseconds(500))
        }
    }

    @MainActor func testImagePipelineMirrorsWithoutChangingResolution()throws {
        let context=CGContext(data:nil,width:40,height:20,bitsPerComponent:8,bytesPerRow:0,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)!
        context.setFillColor(CGColor(red:1,green:0,blue:0,alpha:1));context.fill(CGRect(x:0,y:0,width:20,height:20))
        context.setFillColor(CGColor(red:0,green:0,blue:1,alpha:1));context.fill(CGRect(x:20,y:0,width:20,height:20))
        let image=try XCTUnwrap(context.makeImage());var settings=MobileFrameSettings();settings.mirrored=true
        let result=try XCTUnwrap(MobileStage.render(image,settings:settings));XCTAssertEqual(result.width,40);XCTAssertEqual(result.height,20)
        let bytes=UnsafeMutablePointer<UInt8>.allocate(capacity:4);defer{bytes.deallocate()}
        let sample=CGContext(data:bytes,width:1,height:1,bitsPerComponent:8,bytesPerRow:4,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)!
        sample.draw(try XCTUnwrap(result.cropping(to:CGRect(x:2,y:2,width:1,height:1))),in:CGRect(x:0,y:0,width:1,height:1));XCTAssertGreaterThan(bytes[2],240);XCTAssertLessThan(bytes[0],15)
    }
    func testOfficeDocumentsKeepText()throws{let text="原生iOS\n知识点\t关键词";XCTAssertEqual(try OfficeDocumentCodec.read(OfficeDocumentCodec.word(text),kind:"docx"),text);XCTAssertEqual(try OfficeDocumentCodec.read(OfficeDocumentCodec.spreadsheet(text),kind:"xlsx"),text)}
}

private final class MobileMeetingProbe: NSObject, VideoRenderer, AudioRenderer, @unchecked Sendable {
    let isAdaptiveStreamEnabled = true
    let adaptiveStreamSize = CGSize(width: 320, height: 180)
    private let lock = NSLock()
    private var lightest: UInt8 = 0
    private var darkest: UInt8 = 255
    private var hasAudio = false
    var hasMovingVideo: Bool { lock.withLock { Int(lightest) - Int(darkest) > 40 } }
    var hasSound: Bool { lock.withLock { hasAudio } }

    func render(frame: VideoFrame) {
        guard !hasMovingVideo, let pixels = frame.toCVPixelBuffer() else { return }
        CVPixelBufferLockBaseAddress(pixels, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pixels, .readOnly) }
        let base = CVPixelBufferIsPlanar(pixels) ? CVPixelBufferGetBaseAddressOfPlane(pixels, 0) : CVPixelBufferGetBaseAddress(pixels)
        if let level = base?.load(as: UInt8.self) {
            lock.withLock { lightest = max(lightest, level); darkest = min(darkest, level) }
        }
    }
    func render(pcmBuffer: AVAudioPCMBuffer) {
        guard !hasSound else { return }
        let count = Int(pcmBuffer.frameLength)
        let sound: Bool
        if let channel = pcmBuffer.floatChannelData?.pointee {
            sound = (0..<count).contains { abs(channel[$0]) > 0.005 }
        } else if let channel = pcmBuffer.int16ChannelData?.pointee {
            sound = (0..<count).contains { abs(Int(channel[$0])) > 160 }
        } else { return }
        if sound { lock.withLock { hasAudio = true } }
    }
}

extension NativeReceiverTests {
    func testLANCertificateWithDeviceTrustStore() throws {
        let env = ProcessInfo.processInfo.environment
        guard let host = env["SCREENLENS_TEST_HOSTNAME"],
              let leafData = Data(base64Encoded: env["SCREENLENS_TEST_LEAF_DER"] ?? ""), !leafData.isEmpty,
              let rootData = Data(base64Encoded: env["SCREENLENS_TEST_ROOT_DER"] ?? ""), !rootData.isEmpty
        else { throw XCTSkip("Requires public certificates from the local fixture") }
        let leaf = try XCTUnwrap(SecCertificateCreateWithData(nil, leafData as CFData))
        let root = try XCTUnwrap(SecCertificateCreateWithData(nil, rootData as CFData))
        func check(knownRoot: Bool) throws {
            var reference: SecTrust?
            XCTAssertEqual(SecTrustCreateWithCertificates(leaf, SecPolicyCreateSSL(true, host as CFString), &reference), errSecSuccess)
            let trust = try XCTUnwrap(reference)
            SecTrustSetNetworkFetchAllowed(trust, false)
            if knownRoot { XCTAssertEqual(SecTrustSetAnchorCertificates(trust, [root] as CFArray), errSecSuccess) }
            var error: CFError?
            let accepted = SecTrustEvaluateWithError(trust, &error)
            let detail = error.map { String(describing: $0) } ?? ""
            XCTAssertTrue(accepted, "\(knownRoot ? "Offline certificate chain" : "Device trust store"): \(detail)")
        }
        // Independent offline checks only. The production client always uses normal system trust.
        try check(knownRoot: true)
        try check(knownRoot: false)
    }

    @MainActor func testInvitedMobileClassroom() async throws {
        let env = ProcessInfo.processInfo.environment
        guard let address = env["SCREENLENS_MOBILE_TEST_URL"], let invite = env["SCREENLENS_MOBILE_TEST_INVITE"],
              let second = env["SCREENLENS_MOBILE_TEST_REJOIN"] else { throw XCTSkip("Requires a test classroom and two single-use invitations") }
        let client = MeetingSession(), probe = MobileMeetingProbe()
        let name = UIDevice.current.userInterfaceIdiom == .pad ? "iPad QA" : "iPhone QA"
        try await client.enter(address: address, name: name, code: invite, hostKey: "", create: false)
        #if !targetEnvironment(simulator)
        if client.seat?.role == "camera" {
            if AVCaptureDevice.authorizationStatus(for:.video) == .authorized { try await client.setCamera(true) }
            if AVCaptureDevice.authorizationStatus(for:.audio) == .authorized { try await client.setMic(true) }
        }
        #endif
        AudioManager.shared.add(remoteAudioRenderer: probe)
        defer { AudioManager.shared.remove(remoteAudioRenderer: probe) }
        for _ in 0..<100 where client.videos.isEmpty { try await Task.sleep(for: .milliseconds(100)) }
        let track = try XCTUnwrap(client.videos.first?.track)
        track.add(videoRenderer: probe)
        defer { track.remove(videoRenderer: probe) }
        for _ in 0..<120 where !probe.hasMovingVideo || !probe.hasSound || client.liveCaption != "Mobile captions" {
            try await Task.sleep(for: .milliseconds(100))
        }
        XCTAssertTrue(probe.hasMovingVideo, "Expected two different decoded brightness levels")
        XCTAssertTrue(probe.hasSound, "Expected decoded classroom tone")
        XCTAssertEqual(client.liveCaption, "Mobile captions")
        try await client.action("hand", ["on": true])
        try await client.action("chat", ["text": "Mobile media verified"])
        for _ in 0..<100 where !client.canRecordAudio { try await Task.sleep(for: .milliseconds(100)) }
        XCTAssertTrue(client.canRecordAudio)
        XCTAssertFalse(client.canRecordVideo)
        try await client.action("chat", ["text": "Remove this test member"])
        for _ in 0..<100 where client.seat != nil { try await Task.sleep(for: .milliseconds(100)) }
        XCTAssertNil(client.seat)
        XCTAssertTrue(client.videos.isEmpty)
        XCTAssertTrue(client.liveCaption.isEmpty)
        try await client.enter(address: address, name: name, code: second, hostKey: "", create: false)
        for _ in 0..<100 where client.liveCaption != "Mobile captions" { try await Task.sleep(for: .milliseconds(100)) }
        XCTAssertEqual(client.liveCaption, "Mobile captions")
        XCTAssertFalse(client.canRecordAudio)
        try await client.leave()
        XCTAssertNil(client.seat)
    }
}
