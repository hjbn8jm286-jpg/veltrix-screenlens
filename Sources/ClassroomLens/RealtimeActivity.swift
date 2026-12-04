import Foundation

/// Keep a live capture workload out of App Nap; release the activity as soon as inputs stop.
final class RealtimeActivity {
    static let shared=RealtimeActivity()
    private let lock=NSLock()
    private var sources:Set<Int>=[]
    private var token:NSObjectProtocol?
    func begin(_ slot:Int){lock.lock();defer{lock.unlock()};sources.insert(slot);if token==nil{token=ProcessInfo.processInfo.beginActivity(options:[.userInitiated,.latencyCritical],reason:"课堂实时画面与音画同步")}}
    func end(_ slot:Int){lock.lock();defer{lock.unlock()};sources.remove(slot);if sources.isEmpty,let token{ProcessInfo.processInfo.endActivity(token);self.token=nil}}
}
