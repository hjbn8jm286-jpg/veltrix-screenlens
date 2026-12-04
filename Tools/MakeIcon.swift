import AppKit
let size = NSSize(width: 1024, height: 1024)
let image = NSImage(size: size)
image.lockFocus()
let bounds = NSRect(x: 48, y: 48, width: 928, height: 928)
NSColor(calibratedRed: 0.04, green: 0.13, blue: 0.26, alpha: 1).setFill()
NSBezierPath(roundedRect: bounds, xRadius: 210, yRadius: 210).fill()
let gradient = NSGradient(starting: NSColor.systemCyan, ending: NSColor.systemBlue)!
gradient.draw(in: NSBezierPath(ovalIn: NSRect(x: 240,y: 240,width: 544,height: 544)), angle: -60)
NSColor.white.withAlphaComponent(0.9).setStroke()
let ring = NSBezierPath(ovalIn: NSRect(x: 320,y: 320,width: 384,height: 384)); ring.lineWidth = 24; ring.stroke()
NSColor.white.setStroke()
for (x,y,dx,dy) in [(190.0,190.0,1.0,1.0),(834,190,-1,1),(190,834,1,-1),(834,834,-1,-1)] {
 let p = NSBezierPath(); p.move(to: NSPoint(x:x,y:y+dy*110)); p.line(to:NSPoint(x:x,y:y)); p.line(to:NSPoint(x:x+dx*110,y:y)); p.lineWidth = 30; p.lineCapStyle = .round; p.lineJoinStyle = .round; p.stroke()
}
image.unlockFocus()
let bitmap = NSBitmapImageRep(data: image.tiffRepresentation!)!
try bitmap.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
