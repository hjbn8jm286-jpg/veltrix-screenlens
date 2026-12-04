import Foundation

/// At most one running job and one replacement pending job; never builds a video FIFO.
final class LatestFrameWorker<Value> {
    private let lock=NSLock()
    private let queue:DispatchQueue
    private let process:(Value)->Void
    private var pending:Value?
    private var scheduled=false
    init(queue:DispatchQueue,process:@escaping(Value)->Void){self.queue=queue;self.process=process}
    func submit(_ value:Value){
        lock.lock();pending=value
        let start = !scheduled
        scheduled=true;lock.unlock()
        if start{schedule()}
    }
    private func schedule(){queue.async{[self] in runOne()}}
    private func runOne(){
        lock.lock();let value=pending;pending=nil;lock.unlock()
        if let value{autoreleasepool{process(value)}}
        lock.lock();let again=pending != nil
        if !again{scheduled=false};lock.unlock()
        // Yield between jobs, especially on the main queue, so input and both cameras stay fair.
        if again{schedule()}
    }
}

/// Single-owner packet storage avoids re-copying an entire 4K JPEG for every TCP fragment.
final class FramePacketBuffer {
    let expected:Int
    private(set) var data=Data()
    init(expected:Int){self.expected=expected;data.reserveCapacity(expected)}
    func append(_ chunk:Data)->Bool{guard chunk.count<=expected-data.count else{return false};data.append(chunk);return true}
}

/// Keeps the newest raw frame until the transport can accept it. An ACK can resume
/// sending between camera callbacks. Compressed reference frames never enter this mailbox.
final class ReadyFrameWorker<Frame, Permit> {
    private let lock = NSLock()
    private let queue: DispatchQueue
    private let permit: () -> Permit?
    private let send: (Frame, Permit) -> Void
    private var latest: Frame?
    private var scheduled = false

    init(queue: DispatchQueue, permit: @escaping () -> Permit?, send: @escaping (Frame, Permit) -> Void) {
        self.queue = queue
        self.permit = permit
        self.send = send
    }
    func submit(_ frame: Frame) {
        lock.withLock { latest = frame; scheduleIfNeeded() }
    }
    func transportReady() {
        lock.withLock { scheduleIfNeeded() }
    }
    private func scheduleIfNeeded() {
        guard !scheduled, latest != nil else { return }
        scheduled = true
        queue.async { [self] in
            // Clear before querying the transport so an ACK racing with that query schedules a retry.
            lock.withLock { scheduled = false }
            guard let permit = permit() else { return }
            let frame = lock.withLock { let frame = latest; latest = nil; return frame }
            if let frame { autoreleasepool { send(frame, permit) } }
        }
    }
}
