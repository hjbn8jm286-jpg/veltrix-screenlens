import SwiftUI
import AppKit

struct ScrollResponsiveness:NSViewRepresentable {
    var multiplier:Double
    func makeNSView(context:Context)->Surface{Surface(multiplier:multiplier)}
    func updateNSView(_ view:Surface,context:Context){view.multiplier=multiplier}
    final class Surface:NSView {
        var multiplier:Double
        private var monitor:Any?
        init(multiplier:Double){self.multiplier=multiplier;super.init(frame:.zero)}
        required init?(coder:NSCoder){fatalError()}
        override func hitTest(_ point:NSPoint)->NSView?{nil}
        override func viewDidMoveToWindow(){super.viewDidMoveToWindow();if let monitor{NSEvent.removeMonitor(monitor);self.monitor=nil};guard window != nil else{return}
            monitor=NSEvent.addLocalMonitorForEvents(matching:.scrollWheel){[weak self] event in
                guard let self,event.window === self.window,self.bounds.contains(self.convert(event.locationInWindow,from:nil)),abs(event.scrollingDeltaY)>abs(event.scrollingDeltaX),!event.modifierFlags.contains(.option),!event.modifierFlags.contains(.control),self.multiplier>1 else{return event}
                var hit=self.window?.contentView?.hitTest(self.window?.contentView?.convert(event.locationInWindow,from:nil) ?? .zero)
                while let view=hit {
                    if let scroll=view as? NSScrollView,let document=scroll.documentView,document.frame.height>scroll.contentView.bounds.height+1 {
                        let clip=scroll.contentView,current=clip.bounds.origin
                        let maximum=max(0,document.frame.height-clip.bounds.height)
                        let delta=event.scrollingDeltaY*self.multiplier*(document.isFlipped ? -1:1)
                        let next=min(maximum,max(0,current.y+delta))
                        if abs(next-current.y)>0.01{clip.scroll(to:NSPoint(x:current.x,y:next));scroll.reflectScrolledClipView(clip);return nil}
                    }
                    hit=view.superview
                }
                return event
            }
        }
        deinit{if let monitor{NSEvent.removeMonitor(monitor)}}
    }
}
