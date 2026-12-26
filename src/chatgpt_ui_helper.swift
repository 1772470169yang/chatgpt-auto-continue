import Cocoa
import ApplicationServices
import Foundation

// MARK: - Data Models

struct RectInfo: Codable {
    let x: Int
    let y: Int
    let w: Int
    let h: Int
}

struct ComposerInfo: Codable {
    let found: Bool
    let title: String
    let description: String
    let enabled: Bool
    let focused: Bool
    let value: String
    let cleanedValue: String
    let isProseMirror: Bool
    let frame: RectInfo?
}

struct ButtonInfo: Codable {
    let found: Bool
    let title: String
    let description: String
    let enabled: Bool
    let actions: [String]
    let frame: RectInfo?
}

struct InspectResult: Codable {
    let ok: Bool
    let axTrusted: Bool
    let appRunning: Bool
    let pid: Int32?
    let appName: String?
    let frontmost: Bool
    let windowCount: Int
    let limitDetected: Bool
    let limitTexts: [String]
    let composer: ComposerInfo?
    let sendButton: ButtonInfo?
    let elapsedMs: Int
    let error: String?
}

struct SendResult: Codable {
    let ok: Bool
    let dryRun: Bool
    let axTrusted: Bool
    let appRunning: Bool
    let threadId: String?
    let message: String
    let method: String
    let composerBefore: String
    let composerAfter: String
    let sendButtonEnabledBefore: Bool
    let sendButtonEnabledAfterPaste: Bool
    let submitted: Bool
    let elapsedMs: Int
    let notes: [String]
    let error: String?
}

// MARK: - AX Helpers

func axAttr(_ el: AXUIElement, _ name: String) -> AnyObject? {
    var val: AnyObject?
    let err = AXUIElementCopyAttributeValue(el, name as CFString, &val)
    return err == .success ? val : nil
}

func axString(_ el: AXUIElement, _ name: String) -> String {
    return (axAttr(el, name) as? String) ?? ""
}

func axBool(_ el: AXUIElement, _ name: String) -> Bool {
    if let b = axAttr(el, name) as? Bool { return b }
    if let n = axAttr(el, name) as? NSNumber { return n.boolValue }
    return false
}

func axClassList(_ el: AXUIElement) -> [String] {
    return (axAttr(el, "AXDOMClassList") as? [String]) ?? []
}

func axActions(_ el: AXUIElement) -> [String] {
    var names: CFArray?
    if AXUIElementCopyActionNames(el, &names) == .success, let arr = names as? [String] {
        return arr
    }
    return []
}

func axFrame(_ el: AXUIElement) -> RectInfo? {
    var posVal: AnyObject?
    var sizeVal: AnyObject?
    var pt = CGPoint.zero
    var sz = CGSize.zero
    guard AXUIElementCopyAttributeValue(el, kAXPositionAttribute as CFString, &posVal) == .success,
          AXUIElementCopyAttributeValue(el, kAXSizeAttribute as CFString, &sizeVal) == .success,
          let pv = posVal, let sv = sizeVal else {
        return nil
    }
    let ok1 = AXValueGetValue(pv as! AXValue, .cgPoint, &pt)
    let ok2 = AXValueGetValue(sv as! AXValue, .cgSize, &sz)
    guard ok1 && ok2 else { return nil }
    return RectInfo(x: Int(pt.x.rounded()), y: Int(pt.y.rounded()), w: Int(sz.width.rounded()), h: Int(sz.height.rounded()))
}

func cleanComposerValue(_ raw: String) -> String {
    var s = raw
    let stripChars: [String] = ["\u{203A}", "\u{200B}", "\u{FEFF}", "\u{00A0}"]
    for ch in stripChars {
        s = s.replacingOccurrences(of: ch, with: "")
    }
    return s.trimmingCharacters(in: .whitespacesAndNewlines)
}

func findChatGPTApp() -> NSRunningApplication? {
    let apps = NSWorkspace.shared.runningApplications
    if let codex = apps.first(where: { $0.bundleIdentifier == "com.openai.codex" }) {
        return codex
    }
    if let chatgpt = apps.first(where: { $0.bundleIdentifier == "com.openai.chat" }) {
        return chatgpt
    }
    return apps.first(where: { ($0.localizedName ?? "").lowercased() == "chatgpt" })
}

struct ScanBundle {
    var windowCount: Int = 0
    var limitTexts: [String] = []
    var composerElement: AXUIElement? = nil
    var composerScore: Int = -1
    var composerInfo: ComposerInfo? = nil
    var sendElement: AXUIElement? = nil
    var sendScore: Int = -1
    var sendInfo: ButtonInfo? = nil
}

func normalizeQuotes(_ s: String) -> String {
    return s.replacingOccurrences(of: "\u{2019}", with: "'")
            .replacingOccurrences(of: "\u{2018}", with: "'")
            .lowercased()
}

func isUsageLimitText(_ text: String) -> Bool {
    let low = normalizeQuotes(text)
    if low.isEmpty || low.count > 400 { return false }
    return low.contains("you've hit your usage limit") ||
           low.contains("you're out of usage") ||
           low.contains("usage limit reached") ||
           (low.contains("out of usage") && low.contains("until")) ||
           (low.contains("usage limit") && low.contains("try again at"))
}

func scanChatGPTUI(_ app: NSRunningApplication) -> ScanBundle {
    let axApp = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetAttributeValue(axApp, "AXManualAccessibility" as CFString, kCFBooleanTrue)

    var bundle = ScanBundle()
    guard let windows = axAttr(axApp, kAXWindowsAttribute) as? [AXUIElement] else {
        return bundle
    }
    bundle.windowCount = windows.count

    var visited = 0
    var seenTexts = Set<String>()

    func walk(_ el: AXUIElement, depth: Int) {
        if depth > 65 || visited > 12000 { return }
        visited += 1

        let role = axString(el, kAXRoleAttribute)
        if role == "AXStaticText" {
            let val = axString(el, kAXValueAttribute)
            let title = axString(el, kAXTitleAttribute)
            for candidate in [val, title] {
                if isUsageLimitText(candidate) && !seenTexts.contains(candidate) {
                    seenTexts.insert(candidate)
                    bundle.limitTexts.append(candidate)
                }
            }
        } else if role == "AXTextArea" {
            let title = axString(el, kAXTitleAttribute)
            let desc = axString(el, kAXDescriptionAttribute)
            let classes = axClassList(el)
            let isPM = classes.contains("ProseMirror")
            let enabled = axBool(el, kAXEnabledAttribute)
            let focused = axBool(el, kAXFocusedAttribute)
            let val = axString(el, kAXValueAttribute)
            let frame = axFrame(el)

            var score = 0
            if isPM { score += 100 }
            let combined = (title + " " + desc).lowercased()
            if combined.contains("codex") || combined.contains("chatgpt") ||
               combined.contains("do anything") || combined.contains("ask anything") ||
               combined.contains("message") || combined.contains("消息") {
                score += 50
            }
            if enabled { score += 20 }
            if let f = frame, f.w > 150 && f.h >= 20 {
                score += 10
                score += min(f.y / 100, 15) // prefer bottom composer
            }
            if score > bundle.composerScore {
                bundle.composerScore = score
                bundle.composerElement = el
                bundle.composerInfo = ComposerInfo(
                    found: true,
                    title: title,
                    description: desc,
                    enabled: enabled,
                    focused: focused,
                    value: val,
                    cleanedValue: cleanComposerValue(val),
                    isProseMirror: isPM,
                    frame: frame
                )
            }
        } else if role == "AXButton" {
            let title = axString(el, kAXTitleAttribute)
            let desc = axString(el, kAXDescriptionAttribute)
            let classes = axClassList(el)
            let lowT = title.lowercased()
            let lowD = desc.lowercased()
            let isExcluded = lowT.contains("voice") || lowD.contains("voice") ||
                             lowT.contains("stop") || lowD.contains("stop") ||
                             title.contains("语音") || desc.contains("语音") ||
                             title.contains("停止") || desc.contains("停止")
            let isSendLabel = !isExcluded && (lowT == "send" || lowD == "send" ||
                               lowT == "send message" || lowD == "send message" ||
                               title == "发送" || desc == "发送")
            let isComposerBtn = !isExcluded && classes.contains("size-token-button-composer")
            if isSendLabel || isComposerBtn {
                let enabled = axBool(el, kAXEnabledAttribute)
                let frame = axFrame(el)
                var score = 0
                if isSendLabel { score += 100 }
                if isComposerBtn { score += 40 }
                if enabled { score += 15 }
                if let f = frame {
                    score += min(f.x / 100, 15) // send button is on right side
                }
                if score > bundle.sendScore {
                    bundle.sendScore = score
                    bundle.sendElement = el
                    bundle.sendInfo = ButtonInfo(
                        found: true,
                        title: title,
                        description: desc,
                        enabled: enabled,
                        actions: axActions(el),
                        frame: frame
                    )
                }
            }
        }

        if let children = axAttr(el, kAXChildrenAttribute) as? [AXUIElement] {
            for child in children {
                walk(child, depth: depth + 1)
            }
        }
    }

    for w in windows {
        walk(w, depth: 0)
    }
    return bundle
}

// MARK: - Input Automation Helpers

struct SavedPasteboardItem {
    let entries: [(NSPasteboard.PasteboardType, Data)]
}

func savePasteboard() -> [SavedPasteboardItem] {
    let pb = NSPasteboard.general
    var saved: [SavedPasteboardItem] = []
    for item in pb.pasteboardItems ?? [] {
        var entries: [(NSPasteboard.PasteboardType, Data)] = []
        for t in item.types {
            if let data = item.data(forType: t) {
                entries.append((t, data))
            }
        }
        if !entries.isEmpty {
            saved.append(SavedPasteboardItem(entries: entries))
        }
    }
    return saved
}

func restorePasteboard(_ saved: [SavedPasteboardItem]) {
    let pb = NSPasteboard.general
    pb.clearContents()
    guard !saved.isEmpty else { return }
    var objects: [NSPasteboardItem] = []
    for s in saved {
        let item = NSPasteboardItem()
        for (t, data) in s.entries {
            item.setData(data, forType: t)
        }
        objects.append(item)
    }
    pb.writeObjects(objects)
}

func postKey(_ keyCode: CGKeyCode, flags: CGEventFlags = []) {
    let src = CGEventSource(stateID: .hidSystemState)
    if let down = CGEvent(keyboardEventSource: src, virtualKey: keyCode, keyDown: true) {
        down.flags = flags
        down.post(tap: .cghidEventTap)
    }
    usleep(30_000)
    if let up = CGEvent(keyboardEventSource: src, virtualKey: keyCode, keyDown: false) {
        up.flags = flags
        up.post(tap: .cghidEventTap)
    }
}

func clickPoint(_ pt: CGPoint) {
    let prevPos = CGEvent(source: nil)?.location
    let src = CGEventSource(stateID: .hidSystemState)
    if let move = CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: .left) {
        move.post(tap: .cghidEventTap)
    }
    usleep(25_000)
    if let down = CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: pt, mouseButton: .left) {
        down.post(tap: .cghidEventTap)
    }
    usleep(35_000)
    if let up = CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: pt, mouseButton: .left) {
        up.post(tap: .cghidEventTap)
    }
    if let prev = prevPos {
        usleep(25_000)
        if let restore = CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: prev, mouseButton: .left) {
            restore.post(tap: .cghidEventTap)
        }
    }
}

func printJSON<T: Encodable>(_ obj: T) {
    let enc = JSONEncoder()
    enc.outputFormatting = [.prettyPrinted, .sortedKeys]
    if let data = try? enc.encode(obj), let str = String(data: data, encoding: .utf8) {
        print(str)
    }
}

// MARK: - Commands

func runInspect() {
    let start = Date()
    let trusted = AXIsProcessTrusted()
    guard let app = findChatGPTApp() else {
        printJSON(InspectResult(
            ok: true, axTrusted: trusted, appRunning: false, pid: nil, appName: nil,
            frontmost: false, windowCount: 0, limitDetected: false, limitTexts: [],
            composer: nil, sendButton: nil,
            elapsedMs: Int(Date().timeIntervalSince(start) * 1000),
            error: nil
        ))
        return
    }
    if !trusted {
        printJSON(InspectResult(
            ok: false, axTrusted: false, appRunning: true, pid: app.processIdentifier, appName: app.localizedName,
            frontmost: app.isActive, windowCount: 0, limitDetected: false, limitTexts: [],
            composer: nil, sendButton: nil,
            elapsedMs: Int(Date().timeIntervalSince(start) * 1000),
            error: "accessibility_not_trusted"
        ))
        return
    }
    let scan = scanChatGPTUI(app)
    printJSON(InspectResult(
        ok: true,
        axTrusted: true,
        appRunning: true,
        pid: app.processIdentifier,
        appName: app.localizedName,
        frontmost: app.isActive,
        windowCount: scan.windowCount,
        limitDetected: !scan.limitTexts.isEmpty,
        limitTexts: scan.limitTexts,
        composer: scan.composerInfo,
        sendButton: scan.sendInfo,
        elapsedMs: Int(Date().timeIntervalSince(start) * 1000),
        error: nil
    ))
}

func activateChatGPT(_ app: NSRunningApplication, notes: inout [String]) -> Bool {
    if app.isActive { return true }
    // Modern macOS activation + AppleScript fallback for background CLI callers
    app.activate()
    for _ in 0..<8 {
        if app.isActive { return true }
        usleep(100_000)
    }
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
    proc.arguments = ["-e", "tell application id \"com.openai.codex\" to activate"]
    try? proc.run()
    proc.waitUntilExit()
    notes.append("used osascript activate fallback (rc=\(proc.terminationStatus))")
    for _ in 0..<12 {
        if app.isActive { return true }
        usleep(100_000)
    }
    return app.isActive
}

func runSend(message: String, threadId: String?, dryRun: Bool, force: Bool, nudgeRefresh: Bool) {
    let start = Date()
    let trusted = AXIsProcessTrusted()
    var notes: [String] = []

    guard trusted else {
        printJSON(SendResult(
            ok: false, dryRun: dryRun, axTrusted: false, appRunning: findChatGPTApp() != nil,
            threadId: threadId, message: message, method: "none",
            composerBefore: "", composerAfter: "",
            sendButtonEnabledBefore: false, sendButtonEnabledAfterPaste: false,
            submitted: false, elapsedMs: Int(Date().timeIntervalSince(start) * 1000),
            notes: notes, error: "accessibility_not_trusted"
        ))
        exit(2)
    }

    guard let app = findChatGPTApp() else {
        printJSON(SendResult(
            ok: false, dryRun: dryRun, axTrusted: true, appRunning: false,
            threadId: threadId, message: message, method: "none",
            composerBefore: "", composerAfter: "",
            sendButtonEnabledBefore: false, sendButtonEnabledAfterPaste: false,
            submitted: false, elapsedMs: Int(Date().timeIntervalSince(start) * 1000),
            notes: notes, error: "app_not_running"
        ))
        exit(3)
    }

    if let tid = threadId, !tid.isEmpty {
        if dryRun {
            notes.append("dry-run: would open codex://threads/\(tid)")
        } else {
            if nudgeRefresh, let newUrl = URL(string: "codex://threads/new") {
                let nudged = NSWorkspace.shared.open(newUrl)
                notes.append("nudge-refresh: opened codex://threads/new -> \(nudged)")
                usleep(600_000)
            }
            if let url = URL(string: "codex://threads/\(tid)") {
                let opened = NSWorkspace.shared.open(url)
                notes.append("opened deep link codex://threads/\(tid) -> \(opened)")
                usleep(1_100_000)
            }
        }
    }

    if !dryRun {
        let activated = activateChatGPT(app, notes: &notes)
        guard activated else {
            printJSON(SendResult(
                ok: false, dryRun: false, axTrusted: true, appRunning: true,
                threadId: threadId, message: message, method: "none",
                composerBefore: "", composerAfter: "",
                sendButtonEnabledBefore: false, sendButtonEnabledAfterPaste: false,
                submitted: false, elapsedMs: Int(Date().timeIntervalSince(start) * 1000),
                notes: notes, error: "failed_to_activate_chatgpt"
            ))
            exit(8)
        }
        usleep(250_000)
    }

    // Wait briefly for composer to appear after navigation
    var scan = scanChatGPTUI(app)
    var attempts = 0
    while scan.composerElement == nil && attempts < 8 {
        usleep(250_000)
        scan = scanChatGPTUI(app)
        attempts += 1
    }

    guard let composerEl = scan.composerElement, let composerInfo = scan.composerInfo else {
        printJSON(SendResult(
            ok: false, dryRun: dryRun, axTrusted: true, appRunning: true,
            threadId: threadId, message: message, method: "none",
            composerBefore: "", composerAfter: "",
            sendButtonEnabledBefore: false, sendButtonEnabledAfterPaste: false,
            submitted: false, elapsedMs: Int(Date().timeIntervalSince(start) * 1000),
            notes: notes, error: "composer_not_found"
        ))
        exit(4)
    }

    let beforeClean = composerInfo.cleanedValue
    let sendBeforeEnabled = scan.sendInfo?.enabled ?? false

    if dryRun {
        notes.append("dry-run: composer found (ProseMirror=\(composerInfo.isProseMirror), enabled=\(composerInfo.enabled), cleanedValue=\(beforeClean.debugDescription))")
        notes.append("dry-run: send button found=\(scan.sendInfo?.found ?? false), enabled=\(sendBeforeEnabled)")
        printJSON(SendResult(
            ok: true, dryRun: true, axTrusted: true, appRunning: true,
            threadId: threadId, message: message, method: "dry-run",
            composerBefore: beforeClean, composerAfter: beforeClean,
            sendButtonEnabledBefore: sendBeforeEnabled, sendButtonEnabledAfterPaste: sendBeforeEnabled,
            submitted: false, elapsedMs: Int(Date().timeIntervalSince(start) * 1000),
            notes: notes, error: nil
        ))
        return
    }

    if !beforeClean.isEmpty && beforeClean.lowercased() != message.lowercased() && !force {
        notes.append("composer already contains unrelated draft text; refusing to overwrite without --force")
        printJSON(SendResult(
            ok: false, dryRun: false, axTrusted: true, appRunning: true,
            threadId: threadId, message: message, method: "aborted",
            composerBefore: beforeClean, composerAfter: beforeClean,
            sendButtonEnabledBefore: sendBeforeEnabled, sendButtonEnabledAfterPaste: sendBeforeEnabled,
            submitted: false, elapsedMs: Int(Date().timeIntervalSince(start) * 1000),
            notes: notes, error: "composer_not_empty"
        ))
        exit(5)
    }

    // Double-check ChatGPT is still frontmost before posting any HID events
    guard app.isActive else {
        printJSON(SendResult(
            ok: false, dryRun: false, axTrusted: true, appRunning: true,
            threadId: threadId, message: message, method: "aborted",
            composerBefore: beforeClean, composerAfter: beforeClean,
            sendButtonEnabledBefore: sendBeforeEnabled, sendButtonEnabledAfterPaste: false,
            submitted: false, elapsedMs: Int(Date().timeIntervalSince(start) * 1000),
            notes: notes, error: "chatgpt_lost_focus_before_input"
        ))
        exit(9)
    }

    // Focus composer via AX + click fallback
    AXUIElementSetAttributeValue(composerEl, kAXFocusedAttribute as CFString, kCFBooleanTrue)
    usleep(120_000)
    if !axBool(composerEl, kAXFocusedAttribute), let f = composerInfo.frame {
        let center = CGPoint(x: Double(f.x) + Double(f.w) * 0.5, y: Double(f.y) + Double(f.h) * 0.5)
        clickPoint(center)
        notes.append("clicked composer center to focus")
        usleep(180_000)
    }

    // Paste message if not already present (uses Cmd+V so Chinese IME cannot hijack keystrokes)
    var currentClean = cleanComposerValue(axString(composerEl, kAXValueAttribute))
    if currentClean.lowercased() != message.lowercased() {
        let savedPB = savePasteboard()
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(message, forType: .string)
        usleep(50_000)

        postKey(9, flags: .maskCommand) // Cmd+V
        usleep(280_000)

        currentClean = cleanComposerValue(axString(composerEl, kAXValueAttribute))
        if !currentClean.lowercased().contains(message.lowercased()), let f = composerInfo.frame {
            // Retry once with explicit click into ProseMirror
            let center = CGPoint(x: Double(f.x) + min(80.0, Double(f.w) * 0.3), y: Double(f.y) + Double(f.h) * 0.5)
            clickPoint(center)
            usleep(180_000)
            postKey(9, flags: .maskCommand)
            usleep(300_000)
            notes.append("retried Cmd+V after clicking ProseMirror")
            currentClean = cleanComposerValue(axString(composerEl, kAXValueAttribute))
        }

        restorePasteboard(savedPB)
    } else {
        notes.append("message already in composer; skipped paste")
    }

    guard currentClean.lowercased().contains(message.lowercased()) else {
        printJSON(SendResult(
            ok: false, dryRun: false, axTrusted: true, appRunning: true,
            threadId: threadId, message: message, method: "paste-failed",
            composerBefore: beforeClean, composerAfter: currentClean,
            sendButtonEnabledBefore: sendBeforeEnabled, sendButtonEnabledAfterPaste: false,
            submitted: false, elapsedMs: Int(Date().timeIntervalSince(start) * 1000),
            notes: notes, error: "paste_did_not_populate_composer"
        ))
        exit(6)
    }

    // Wait up to 1.5s for Send button to enable
    var postScan = scanChatGPTUI(app)
    var waitCount = 0
    while !(postScan.sendInfo?.enabled ?? false) && waitCount < 6 {
        usleep(250_000)
        postScan = scanChatGPTUI(app)
        waitCount += 1
    }
    let sendEnabledAfter = postScan.sendInfo?.enabled ?? false
    var submitMethod = "none"
    var submitted = false

    // Attempt 1: AXPress on enabled Send button
    if sendEnabledAfter, let btn = postScan.sendElement, (postScan.sendInfo?.actions.contains("AXPress") ?? false) {
        let err = AXUIElementPerformAction(btn, kAXPressAction as CFString)
        notes.append("AXPress on Send button -> \(err.rawValue)")
        usleep(450_000)
        let afterVal = cleanComposerValue(axString(composerEl, kAXValueAttribute))
        if afterVal.isEmpty {
            submitMethod = "ax-press"
            submitted = true
        }
    }

    // Attempt 2: Click enabled Send button center
    if !submitted, sendEnabledAfter, let f = postScan.sendInfo?.frame {
        let center = CGPoint(x: Double(f.x) + Double(f.w) * 0.5, y: Double(f.y) + Double(f.h) * 0.5)
        clickPoint(center)
        notes.append("clicked Send button center (\(Int(center.x)),\(Int(center.y)))")
        usleep(450_000)
        let afterVal = cleanComposerValue(axString(composerEl, kAXValueAttribute))
        if afterVal.isEmpty {
            submitMethod = "click-send"
            submitted = true
        }
    }

    // Attempt 3: Press Return key
    if !submitted {
        postKey(36, flags: []) // Return
        notes.append("sent Return key")
        usleep(500_000)
        let afterVal = cleanComposerValue(axString(composerEl, kAXValueAttribute))
        if afterVal.isEmpty {
            submitMethod = "return-key"
            submitted = true
        }
    }

    let finalClean = cleanComposerValue(axString(composerEl, kAXValueAttribute))
    printJSON(SendResult(
        ok: submitted,
        dryRun: false,
        axTrusted: true,
        appRunning: true,
        threadId: threadId,
        message: message,
        method: submitMethod,
        composerBefore: beforeClean,
        composerAfter: finalClean,
        sendButtonEnabledBefore: sendBeforeEnabled,
        sendButtonEnabledAfterPaste: sendEnabledAfter,
        submitted: submitted,
        elapsedMs: Int(Date().timeIntervalSince(start) * 1000),
        notes: notes,
        error: submitted ? nil : "composer_did_not_clear_after_submit"
    ))
    if !submitted { exit(7) }
}

// MARK: - Daemon Supervisor & Accessibility Check

func runCheckAX(prompt: Bool) {
    let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: prompt] as CFDictionary
    let trusted = AXIsProcessTrustedWithOptions(opts)
    struct AXCheckResult: Codable {
        let axTrusted: Bool
        let bundleId: String?
        let executablePath: String
    }
    printJSON(AXCheckResult(
        axTrusted: trusted,
        bundleId: Bundle.main.bundleIdentifier,
        executablePath: CommandLine.arguments.first ?? ""
    ))
    exit(trusted ? 0 : 1)
}

func runDaemon(scriptPath: String, message: String, extraArgs: [String]) -> Never {
    // Ignore SIGPIPE; forward SIGTERM/SIGINT cleanly to the Python watcher child
    signal(SIGPIPE, SIG_IGN)

    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    var pyArgs = [scriptPath, "watch", "--message", message]
    pyArgs.append(contentsOf: extraArgs)
    proc.arguments = pyArgs

    var env = ProcessInfo.processInfo.environment
    env["PYTHONUNBUFFERED"] = "1"
    if let exe = CommandLine.arguments.first {
        env["CHATGPT_UI_HELPER_BIN"] = exe
    }
    proc.environment = env
    proc.standardOutput = FileHandle.standardOutput
    proc.standardError = FileHandle.standardError

    // Keep child reference for clean signal forwarding
    let termSource = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .global())
    signal(SIGTERM, SIG_IGN)
    termSource.setEventHandler {
        if proc.isRunning { proc.terminate() }
    }
    termSource.resume()

    let intSource = DispatchSource.makeSignalSource(signal: SIGINT, queue: .global())
    signal(SIGINT, SIG_IGN)
    intSource.setEventHandler {
        if proc.isRunning { proc.terminate() }
    }
    intSource.resume()

    do {
        try proc.run()
        proc.waitUntilExit()
        exit(proc.terminationStatus)
    } catch {
        fputs("Failed to launch watcher script \(scriptPath): \(error)\n", stderr)
        exit(1)
    }
}

// MARK: - Main CLI Parsing

let args = Array(CommandLine.arguments.dropFirst())
guard let cmd = args.first else {
    fputs("Usage: chatgpt-ui-helper <inspect | check-ax [--prompt] | daemon --script PATH [--message TEXT] | send --message TEXT [--thread-id UUID] [--dry-run] [--force] [--nudge-refresh]>\n", stderr)
    exit(1)
}

switch cmd {
case "inspect":
    runInspect()
case "check-ax":
    let prompt = args.contains("--prompt")
    runCheckAX(prompt: prompt)
case "daemon":
    var scriptPath = ""
    var message = "Continue"
    var extra: [String] = []
    var i = 1
    while i < args.count {
        let a = args[i]
        if a == "--script", i + 1 < args.count {
            scriptPath = args[i + 1]; i += 2
        } else if a == "--message", i + 1 < args.count {
            message = args[i + 1]; i += 2
        } else {
            extra.append(a); i += 1
        }
    }
    guard !scriptPath.isEmpty else {
        fputs("daemon requires --script PATH\n", stderr)
        exit(1)
    }
    runDaemon(scriptPath: scriptPath, message: message, extraArgs: extra)
case "send":
    var message = "Continue"
    var threadId: String? = nil
    var dryRun = false
    var force = false
    var nudgeRefresh = false
    var i = 1
    while i < args.count {
        let a = args[i]
        if a == "--message", i + 1 < args.count {
            message = args[i + 1]; i += 2
        } else if a == "--thread-id", i + 1 < args.count {
            threadId = args[i + 1]; i += 2
        } else if a == "--dry-run" {
            dryRun = true; i += 1
        } else if a == "--force" {
            force = true; i += 1
        } else if a == "--nudge-refresh" {
            nudgeRefresh = true; i += 1
        } else {
            i += 1
        }
    }
    runSend(message: message, threadId: threadId, dryRun: dryRun, force: force, nudgeRefresh: nudgeRefresh)
default:
    fputs("Unknown command: \(cmd)\n", stderr)
    exit(1)
}
