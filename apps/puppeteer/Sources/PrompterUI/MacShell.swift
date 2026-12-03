#if os(macOS)
import AppKit
import AVFoundation
import Carbon.HIToolbox
import Speech
import SwiftUI

/// System-wide shortcuts, so the prompter can be corrected while the browser has focus.
/// Carbon hot keys need no Accessibility permission.
final class HotKeys {
  private var refs: [EventHotKeyRef?] = []
  private var actions: [UInt32: () -> Void] = [:]

  init() {
    var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
    InstallEventHandler(GetApplicationEventTarget(), { _, event, userData in
      var id = EventHotKeyID()
      GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID),
                        nil, MemoryLayout<EventHotKeyID>.size, nil, &id)
      if let userData {
        let me = Unmanaged<HotKeys>.fromOpaque(userData).takeUnretainedValue()
        DispatchQueue.main.async { me.actions[id.id]?() }
      }
      return noErr
    }, 1, &spec, Unmanaged.passUnretained(self).toOpaque(), nil)
  }

  /// ⌃⌥ + `key`.
  func register(_ key: Int, _ action: @escaping () -> Void) {
    let id = UInt32(actions.count + 1)
    actions[id] = action
    var ref: EventHotKeyRef?
    RegisterEventHotKey(UInt32(key), UInt32(controlKey | optionKey), EventHotKeyID(signature: 0x5052_4D54, id: id),
                        GetApplicationEventTarget(), 0, &ref)
    refs.append(ref)
  }
}

final class PrompterPanel: NSPanel {
  override var canBecomeKey: Bool { true }
}

/// The Mac app: a floating panel under the camera, system-wide hotkeys and a menu. Every input
/// becomes a `PrompterModel.Command`, the same list the iPhone/iPad controls use.
public enum MacApp {
  ///   Prompter [--script PATH] [--line N]
  ///   Prompter --play AUDIO [--heard STREAM] [--speed 1.5] [--from 6:30]
  ///   Prompter --replay AUDIO --out PARTIALS.jsonl [--speed 3]
  @MainActor public static func run() {
    let arg = Platform.argument
    if let audio = arg("--replay") {
      guard let out = arg("--out") else { Replayer.fail("--replay needs --out PARTIALS.jsonl") }
      let r = Replayer(audio: URL(fileURLWithPath: audio), out: URL(fileURLWithPath: out),
                       speed: arg("--speed").flatMap(Double.init) ?? 3)
      r.run()
      withExtendedLifetime(r) { RunLoop.main.run() }
      return
    }
    let delegate = AppDelegate()
    delegate.scriptArg = arg("--script").map { URL(fileURLWithPath: $0) }
    delegate.startLine = arg("--line").flatMap(Int.init)
    delegate.playAudio = arg("--play").map { URL(fileURLWithPath: $0) }
    delegate.playHeard = arg("--heard").map { URL(fileURLWithPath: $0) }
    delegate.playSpeed = arg("--speed").flatMap(Double.init) ?? 1
    // --from accepts seconds or M:SS.
    delegate.playFrom = arg("--from").map { v in v.split(separator: ":").reduce(0.0) { $0 * 60 + (Double($1) ?? 0) } } ?? 0
    let app = NSApplication.shared
    app.delegate = delegate
    app.setActivationPolicy(.regular)
    withExtendedLifetime(delegate) { app.run() }
  }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
  var model: PrompterModel!
  var panel: PrompterPanel!
  let hotKeys = HotKeys()
  var scriptArg: URL?
  /// `--line N`: open on line N (for checking the layout).
  var startLine: Int?
  var playAudio: URL?
  var playHeard: URL?
  var playSpeed = 1.0
  var playFrom = 0.0

  func applicationDidFinishLaunching(_ note: Notification) {
    model = PrompterModel(scriptURL: scriptArg)
    if let startLine { model.jump(toUnit: startLine) }
    if playAudio != nil || playHeard != nil {
      model.startPlayback(audio: playAudio, heard: playHeard, rate: playSpeed, from: playFrom)
    }
    makePanel()
    makeMenu()
    // ⌃⌥ + key, from any app.
    let hot: [(Int, PrompterModel.Command)] = [
      (kVK_DownArrow, .nextLine), (kVK_UpArrow, .prevLine), (kVK_RightArrow, .nextStep), (kVK_LeftArrow, .prevStep),
      (kVK_ANSI_P, .toggleListening), (kVK_ANSI_C, .copyPrompt), (kVK_ANSI_0, .restart), (kVK_ANSI_F, .recall),
      (kVK_ANSI_Equal, .larger), (kVK_ANSI_Minus, .smaller),
    ]
    for (key, command) in hot { hotKeys.register(key) { [weak self] in self?.model.perform(command) } }
    // Plain keys while the prompter itself has focus.
    let keys: [Int: PrompterKey] = [
      kVK_DownArrow: .down, kVK_UpArrow: .up, kVK_RightArrow: .right, kVK_LeftArrow: .left, kVK_Space: .space,
      kVK_ANSI_LeftBracket: .leftBracket, kVK_ANSI_RightBracket: .rightBracket, kVK_ANSI_Comma: .comma, kVK_ANSI_Period: .period,
    ]
    NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] e in
      guard let self, e.modifierFlags.intersection([.command, .control, .option]).isEmpty,
            let key = keys[Int(e.keyCode)], let command = model.command(for: key) else { return e }
      model.perform(command)
      return nil
    }
  }

  // No applicationShouldTerminateAfterLastWindowClosed: AppKit doesn't count the panel as a window,
  // so a tooltip closing looked like the last window going and quit the app. Closing the panel
  // quits it instead (windowWillClose, below).

  func makePanel() {
    let size = NSSize(width: 960, height: 470)
    let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
    // Top centre, just under the camera.
    let frame = NSRect(x: screen.midX - size.width / 2, y: screen.maxY - size.height, width: size.width, height: size.height)
    panel = PrompterPanel(contentRect: frame,
                          styleMask: [.titled, .closable, .resizable, .miniaturizable, .fullSizeContentView, .nonactivatingPanel],
                          backing: .buffered, defer: false)
    panel.title = "Puppeteer"
    panel.titlebarAppearsTransparent = true
    panel.titleVisibility = .hidden
    panel.isMovableByWindowBackground = true
    panel.level = .floating
    panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
    panel.hidesOnDeactivate = false
    panel.isOpaque = false
    panel.backgroundColor = NSColor(calibratedWhite: 0.06, alpha: 0.92)
    // Best effort: kept out of screen recordings and shares that honour it. Check before relying on it.
    panel.sharingType = UserDefaults.standard.bool(forKey: "showInShares") ? .readOnly : .none
    panel.contentView = NSHostingView(rootView: PrompterView(model: model))
    panel.setFrameAutosaveName("PrompterPanel")
    panel.delegate = self
    panel.orderFrontRegardless()
  }

  func windowWillClose(_ notification: Notification) { NSApp.terminate(nil) }

  // MARK: - Menu

  /// Carries a command on a menu item.
  final class Box: NSObject {
    let command: PrompterModel.Command
    init(_ c: PrompterModel.Command) { command = c }
  }

  func makeMenu() {
    let main = NSMenu()
    func submenu(_ title: String, _ items: [NSMenuItem]) {
      let top = NSMenuItem(title: title, action: nil, keyEquivalent: "")
      let m = NSMenu(title: title)
      items.forEach(m.addItem)
      top.submenu = m
      main.addItem(top)
    }
    func item(_ title: String, _ command: PrompterModel.Command, _ key: String = "",
              _ mods: NSEvent.ModifierFlags = [.control, .option]) -> NSMenuItem {
      let i = NSMenuItem(title: title, action: #selector(runCommand(_:)), keyEquivalent: key)
      i.keyEquivalentModifierMask = mods
      i.representedObject = Box(command)
      i.target = self
      return i
    }
    func action(_ title: String, _ sel: Selector, _ key: String = "") -> NSMenuItem {
      let i = NSMenuItem(title: title, action: sel, keyEquivalent: key)
      i.target = self
      return i
    }
    let quit = NSMenuItem(title: "Quit Puppeteer", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
    submenu("Puppeteer", [quit])
    submenu("File", [action("Open Script…", #selector(openScript), "o"), action("Reload Script", #selector(reloadScript), "r")])
    submenu("View", [
      item("Larger Text", .larger, "="),
      item("Smaller Text", .smaller, "-"),
      item("Show Screenshots", .toggleScreens, "i", .command),
      action("Visible in Screen Sharing", #selector(toggleSharing)),
    ])
    submenu("Go", [
      item("Listen", .toggleListening, "p"),
      item("Next Line", .nextLine, "↓"),
      item("Previous Line", .prevLine, "↑"),
      item("Next Step", .nextStep, "→"),
      item("Start of Step", .prevStep, "←"),
      item("Copy Next Prompt", .copyPrompt, "c"),
      item("Restart from the Top", .restart, "0"),
      item("Did I Forget Anything?", .recall, "f"),
    ])
    NSApp.mainMenu = main
  }

  @objc func runCommand(_ sender: NSMenuItem) {
    if let box = sender.representedObject as? Box { model.perform(box.command) }
  }

  @objc func openScript() {
    let p = NSOpenPanel()
    p.allowedContentTypes = [.init(filenameExtension: "md")!, .plainText]
    p.directoryURL = model.scriptURL.deletingLastPathComponent()
    NSApp.activate(ignoringOtherApps: true)
    if p.runModal() == .OK, let url = p.url { model.open(url) }
  }
  @objc func reloadScript() { model.load(keepPlace: true) }
  @objc func toggleSharing() {
    let show = !UserDefaults.standard.bool(forKey: "showInShares")
    UserDefaults.standard.set(show, forKey: "showInShares")
    panel.sharingType = show ? .readOnly : .none
  }

  func validateMenuItem(_ item: NSMenuItem) -> Bool {
    switch (item.representedObject as? Box)?.command {
    case .toggleScreens: item.state = model.showImages ? .on : .off
    case .toggleListening: item.state = model.listenState == .listening ? .on : .off
    default: if item.action == #selector(toggleSharing) {
      item.state = UserDefaults.standard.bool(forKey: "showInShares") ? .on : .off
    }
    }
    return true
  }
}

/// `Prompter --replay AUDIO --out PARTIALS.jsonl [--speed N]`: runs a recording through the same
/// recognition session the live prompter uses, N times faster than real time, and writes every
/// partial result with the audio time it was available at. `prompter-eval` reads the file.
final class Replayer {
  let session = RecognitionSession()
  let audio: URL
  let out: URL
  let speed: Double
  private var pushed = 0.0
  private var handle: FileHandle?
  private var finished = false

  init(audio: URL, out: URL, speed: Double) {
    self.audio = audio
    self.out = out
    self.speed = speed
  }

  func run() {
    SFSpeechRecognizer.requestAuthorization { status in
      DispatchQueue.main.async {
        guard status == .authorized else { Self.fail("speech recognition not authorised (\(status.rawValue))") }
        self.start()
      }
    }
  }

  static func fail(_ msg: String) -> Never {
    FileHandle.standardError.write("replay: \(msg)\n".data(using: .utf8)!)
    exit(3)
  }

  private func start() {
    FileManager.default.createFile(atPath: out.path, contents: nil)
    handle = try? FileHandle(forWritingTo: out)
    session.onResult = { [weak self] text, isFinal, task in
      guard let self else { return }
      let line: [String: Any] = ["t": (self.pushed * 100).rounded() / 100, "text": text, "final": isFinal, "task": task]
      if let d = try? JSONSerialization.data(withJSONObject: line) { self.handle?.write(d + Data("\n".utf8)) }
      if self.finished && isFinal { self.done() }
    }
    session.onFatal = { msg in Self.fail(msg) }
    session.begin()
    let file: AVAudioFile
    do { file = try AVAudioFile(forReading: try AudioPrep.playable(audio)) } catch { Self.fail("can't read \(audio.path): \(error)") }
    let speed = self.speed
    DispatchQueue.global(qos: .userInitiated).async { [weak self] in
      let chunk = AVAudioFrameCount(file.processingFormat.sampleRate / 10)
      while true {
        guard let buf = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: chunk) else { break }
        do { try file.read(into: buf, frameCount: chunk) } catch { break }
        if buf.frameLength == 0 { break }
        self?.session.append(buf)
        let t = Double(file.framePosition) / file.processingFormat.sampleRate
        DispatchQueue.main.async { self?.pushed = t }
        Thread.sleep(forTimeInterval: 0.1 / speed)
      }
      DispatchQueue.main.async {
        self?.finished = true
        self?.session.end()
        DispatchQueue.main.asyncAfter(deadline: .now() + 15) { self?.done() }
      }
    }
  }

  private func done() {
    try? handle?.close()
    FileHandle.standardError.write("replay: wrote \(out.path)\n".data(using: .utf8)!)
    exit(0)
  }
}
#endif
