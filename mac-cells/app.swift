import AppKit

let arguments = CommandLine.arguments
let title = arguments[1]
let left = Double(arguments[3])!
let top = Double(arguments[4])!
let kind = arguments[5]

FileManager.default.createFile(atPath: arguments[2], contents: nil)
let log = FileHandle(forWritingAtPath: arguments[2])!

func note(_ entry: [String: Any]) {
    var line = try! JSONSerialization.data(withJSONObject: entry, options: [.sortedKeys])
    line.append(10)
    log.write(line)
}

final class CellApplication: NSApplication {
    let watched: Set<NSEvent.EventType> = [
        .leftMouseDown, .leftMouseUp, .rightMouseDown, .rightMouseUp, .otherMouseDown, .otherMouseUp,
        .keyDown, .keyUp, .scrollWheel,
    ]

    override func sendEvent(_ event: NSEvent) {
        if watched.contains(event.type) {
            var entry: [String: Any] = [
                "e": "event", "type": Int(event.type.rawValue), "t": event.timestamp,
                "now": ProcessInfo.processInfo.systemUptime, "win": event.windowNumber,
                "x": Double(event.locationInWindow.x), "y": Double(event.locationInWindow.y),
            ]
            if event.type == .keyDown || event.type == .keyUp {
                entry["key"] = Int(event.keyCode)
            }
            note(entry)
        }
        super.sendEvent(event)
    }
}

final class Pad: NSView {
    override var acceptsFirstResponder: Bool { true }
    override func mouseDown(with event: NSEvent) { note(["e": "pad", "what": "down"]) }
    override func mouseUp(with event: NSEvent) { note(["e": "pad", "what": "up"]) }
    override func draw(_ dirtyRect: NSRect) {
        NSColor.systemTeal.setFill()
        bounds.fill()
    }
}

final class Owner: NSObject, NSApplicationDelegate, NSTextFieldDelegate, NSWindowDelegate {
    var window: NSWindow!

    func applicationDidFinishLaunching(_ notification: Notification) {
        window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 360, height: 220),
            styleMask: [.titled, .closable], backing: .buffered, defer: false)
        window.title = title
        window.isReleasedWhenClosed = false
        window.delegate = self
        let content = window.contentView!
        if kind != "cover" {
            let field = NSTextField(frame: NSRect(x: 20, y: 170, width: 320, height: 28))
            field.delegate = self
            content.addSubview(field)
            let button = NSButton(title: "step", target: self, action: #selector(step))
            button.frame = NSRect(x: 20, y: 120, width: 100, height: 32)
            content.addSubview(button)
            content.addSubview(Pad(frame: NSRect(x: 200, y: 110, width: 140, height: 50)))
            let scroll = NSScrollView(frame: NSRect(x: 20, y: 10, width: 320, height: 90))
            scroll.hasVerticalScroller = true
            scroll.documentView = NSView(frame: NSRect(x: 0, y: 0, width: 300, height: 2000))
            content.addSubview(scroll)
            if kind == "overlay" {
                let over = NSButton(title: "overlay", target: self, action: #selector(overlay))
                over.bezelStyle = .regularSquare
                over.frame = NSRect(x: 10, y: 162, width: 340, height: 44)
                content.addSubview(over)
            }
        } else {
            window.level = .floating
        }
        let screen = NSScreen.screens[0].frame
        window.setFrameTopLeftPoint(NSPoint(x: left, y: screen.maxY - top))
        window.orderFrontRegardless()
        note(["e": "ready", "win": window.windowNumber])
    }

    @objc func step() { note(["e": "button", "name": "step"]) }
    @objc func overlay() { note(["e": "button", "name": "overlay"]) }
    func controlTextDidChange(_ notification: Notification) {
        note(["e": "text", "value": (notification.object as! NSTextField).stringValue])
    }
    func applicationDidBecomeActive(_ notification: Notification) { note(["e": "active", "on": true]) }
    func applicationDidResignActive(_ notification: Notification) { note(["e": "active", "on": false]) }
    func windowDidBecomeKey(_ notification: Notification) { note(["e": "key", "on": true]) }
    func windowDidResignKey(_ notification: Notification) { note(["e": "key", "on": false]) }
}

let application = CellApplication.shared
let owner = Owner()
application.setActivationPolicy(.regular)
application.delegate = owner
application.run()
