import AppKit

final class AppLifecycle:NSObject,NSApplicationDelegate {
    private var nativeFullScreenEscape: Any?
    func applicationDidFinishLaunching(_ notification: Notification) {
        nativeFullScreenEscape = NSEvent.addLocalMonitorForEvents(matching:.keyDown) { event in
            guard event.keyCode == 53, let window = NSApp.keyWindow,
                  window.styleMask.contains(.fullScreen), !ClassroomFullScreen.shared.manages(window),
                  window.attachedSheet == nil, NSApp.modalWindow == nil,
                  event.window == nil || event.window === window,
                  (window.firstResponder as? NSTextView)?.hasMarkedText() != true else { return event }
            window.toggleFullScreen(nil)
            return nil
        }
    }
    func applicationWillTerminate(_ notification: Notification) {
        if let nativeFullScreenEscape { NSEvent.removeMonitor(nativeFullScreenEscape) }
    }
    final class WeakRecorder {weak var value:MediaRecorder?;init(_ value:MediaRecorder){self.value=value}}
    static var recorders:[WeakRecorder]=[]
    static func register(_ recorder:MediaRecorder){recorders.removeAll{$0.value==nil};if !recorders.contains(where:{$0.value === recorder}){recorders.append(WeakRecorder(recorder))}}
    static weak var lecture:LectureRecorder?
    static func register(_ recorder:LectureRecorder){lecture=recorder}
    func applicationShouldTerminate(_ sender:NSApplication)->NSApplication.TerminateReply {
        let active=Self.recorders.compactMap(\.value).filter{$0.recordingVideo || $0.recordingAudio || $0.finishingVideo}
        guard !active.isEmpty || Self.lecture?.recording == true || Self.lecture?.finishing == true else{return .terminateNow}
        let alert=NSAlert();alert.messageText=L("停止所有画面的录制并退出？");alert.informativeText=L("会先完成并保存两路录像和录音文件。");alert.addButton(withTitle:L("保存并退出"));alert.addButton(withTitle:L("取消"))
        guard alert.runModal() == .alertFirstButtonReturn else{return .terminateCancel}
        Self.lecture?.stop()
        for recorder in active{if recorder.recordingAudio{recorder.stopAudio()};if recorder.recordingVideo{recorder.stopVideo()}}
        wait(active,app:sender);return .terminateLater
    }
    private func wait(_ recorders:[MediaRecorder],app:NSApplication){DispatchQueue.main.asyncAfter(deadline:.now()+0.1){if recorders.contains(where:{$0.finishingVideo}) || Self.lecture?.finishing == true{self.wait(recorders,app:app)}else{app.reply(toApplicationShouldTerminate:true)}}}
}
