import AppKit
import Carbon

func show(_ value: [String: Any]) {
    let data = try! JSONSerialization.data(withJSONObject: value, options: [.sortedKeys])
    print(String(data: data, encoding: .utf8)!)
}

func automation(_ bundle: String) -> Int {
    let target = NSAppleEventDescriptor(bundleIdentifier: bundle)
    return Int(AEDeterminePermissionToAutomateTarget(target.aeDesc!, typeWildCard, typeWildCard, false))
}

func locked() -> Bool {
    let session = CGSessionCopyCurrentDictionary() as? [String: Any] ?? [:]
    return session["CGSSessionScreenIsLocked"] as? Bool ?? false
}

switch CommandLine.arguments[1] {
case "permissions":
    var states: [String: Int] = [:]
    for bundle in CommandLine.arguments.dropFirst(2) { states[bundle] = automation(bundle) }
    show([
        "accessibility": AXIsProcessTrusted(), "screen_recording": CGPreflightScreenCaptureAccess(),
        "automation": states, "screen_locked": locked(),
    ])
case "windows":
    let listed = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]] ?? []
    show(["windows": listed.map { window in
        [
            "pid": window["kCGWindowOwnerPID"] as? Int ?? 0, "id": window["kCGWindowNumber"] as? Int ?? 0,
            "layer": window["kCGWindowLayer"] as? Int ?? 0, "owner": window["kCGWindowOwnerName"] as? String ?? "",
            "bounds": window["kCGWindowBounds"] as? [String: Any] ?? [:],
        ]
    }])
case "frontmost":
    show(["pid": Int(NSWorkspace.shared.frontmostApplication?.processIdentifier ?? 0)])
case "lock":
    typealias Lock = @convention(c) () -> Int32
    let library = dlopen("/System/Library/PrivateFrameworks/login.framework/Versions/Current/login", RTLD_NOW)
    guard let library, let symbol = dlsym(library, "SACLockScreenImmediate") else {
        show(["error": "SACLockScreenImmediate is not there"])
        exit(1)
    }
    show(["status": Int(unsafeBitCast(symbol, to: Lock.self)())])
case "connect":
    var hints = addrinfo()
    hints.ai_socktype = SOCK_STREAM
    hints.ai_family = AF_INET
    var found: UnsafeMutablePointer<addrinfo>?
    let looked = getaddrinfo("example.com", "80", &hints, &found)
    var joined: Int32 = -1
    if looked == 0, let address = found?.pointee {
        let descriptor = socket(address.ai_family, address.ai_socktype, address.ai_protocol)
        joined = connect(descriptor, address.ai_addr, address.ai_addrlen)
        close(descriptor)
    }
    show(["lookup": Int(looked), "connect": Int(joined)])
default:
    exit(2)
}
