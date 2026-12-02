import AppKit
import Carbon.HIToolbox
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

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
  var model: PrompterModel!
  var panel: PrompterPanel!
  let hotKeys = HotKeys()
  var scriptArg: URL?
  /// `--line N`: open on line N (for checking the layout).
  var startLine: Int?
  /// `--play AUDIO [--heard STREAM] [--speed N] [--from M:SS]`: play a recording into the prompter.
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
    hotKeys.register(kVK_DownArrow) { [weak self] in self?.model.nextLine() }
    hotKeys.register(kVK_UpArrow) { [weak self] in self?.model.prevLine() }
    hotKeys.register(kVK_RightArrow) { [weak self] in self?.model.nextStep() }
    hotKeys.register(kVK_LeftArrow) { [weak self] in self?.model.prevStep() }
    hotKeys.register(kVK_ANSI_P) { [weak self] in self?.model.toggleListening() }
    hotKeys.register(kVK_ANSI_C) { [weak self] in self?.model.copyNextPrompt() }
    hotKeys.register(kVK_ANSI_0) { [weak self] in self?.model.restart() }
    hotKeys.register(kVK_ANSI_F) { [weak self] in self?.model.showRecall() }
    // Keys while the prompter itself has focus.
    NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] e in
      guard let self, e.modifierFlags.intersection([.command, .control, .option]).isEmpty else { return e }
      if model.playback != nil {
        switch Int(e.keyCode) {
        case kVK_Space: model.togglePause(); return nil
        case kVK_ANSI_LeftBracket: model.changeRate(by: -0.25); return nil
        case kVK_ANSI_RightBracket: model.changeRate(by: 0.25); return nil
        case kVK_ANSI_Comma: model.skip(-10); return nil
        case kVK_ANSI_Period: model.skip(10); return nil
        default: break
        }
      }
      switch Int(e.keyCode) {
      case kVK_DownArrow, kVK_Space: model.nextLine()
      case kVK_UpArrow: model.prevLine()
      case kVK_RightArrow: model.nextStep()
      case kVK_LeftArrow: model.prevStep()
      default: return e
      }
      return nil
    }
  }

  func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }

  func makePanel() {
    let size = NSSize(width: 960, height: 470)
    let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
    // Top centre, just under the camera.
    let frame = NSRect(x: screen.midX - size.width / 2, y: screen.maxY - size.height, width: size.width, height: size.height)
    panel = PrompterPanel(contentRect: frame,
                          styleMask: [.titled, .closable, .resizable, .miniaturizable, .fullSizeContentView, .nonactivatingPanel],
                          backing: .buffered, defer: false)
    panel.title = "Prompter"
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

  func makeMenu() {
    let main = NSMenu()
    func submenu(_ title: String, _ items: [NSMenuItem]) {
      let top = NSMenuItem(title: title, action: nil, keyEquivalent: "")
      let m = NSMenu(title: title)
      items.forEach(m.addItem)
      top.submenu = m
      main.addItem(top)
    }
    func item(_ title: String, _ sel: Selector, _ key: String = "", _ mods: NSEvent.ModifierFlags = .command) -> NSMenuItem {
      let i = NSMenuItem(title: title, action: sel, keyEquivalent: key)
      i.keyEquivalentModifierMask = mods
      i.target = self
      return i
    }
    let quit = NSMenuItem(title: "Quit Prompter", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
    submenu("Prompter", [quit])
    submenu("File", [item("Open Script…", #selector(openScript), "o"), item("Reload Script", #selector(reloadScript), "r")])
    submenu("View", [
      item("Larger Text", #selector(larger), "+"),
      item("Smaller Text", #selector(smaller), "-"),
      item("Show Screenshots", #selector(toggleImages), "i"),
      item("Visible in Screen Sharing", #selector(toggleSharing)),
    ])
    submenu("Go", [
      item("Listen", #selector(toggleListening), "p", [.control, .option]),
      item("Next Line", #selector(nextLine), "↓", [.control, .option]),
      item("Previous Line", #selector(prevLine), "↑", [.control, .option]),
      item("Next Step", #selector(nextStep), "→", [.control, .option]),
      item("Start of Step", #selector(prevStep), "←", [.control, .option]),
      item("Copy Next Prompt", #selector(copyPrompt), "c", [.control, .option]),
      item("Restart from the Top", #selector(restart), "0", [.control, .option]),
      item("Did I Forget Anything?", #selector(recall), "f", [.control, .option]),
    ])
    NSApp.mainMenu = main
  }

  @objc func openScript() {
    let p = NSOpenPanel()
    p.allowedContentTypes = [.init(filenameExtension: "md")!, .plainText]
    p.directoryURL = model.scriptURL.deletingLastPathComponent()
    NSApp.activate(ignoringOtherApps: true)
    if p.runModal() == .OK, let url = p.url { model.open(url) }
  }
  @objc func reloadScript() { model.load(keepPlace: true) }
  @objc func larger() { model.scale = min(2.2, model.scale + 0.1) }
  @objc func smaller() { model.scale = max(0.6, model.scale - 0.1) }
  @objc func toggleImages() { model.showImages.toggle() }
  @objc func toggleSharing() {
    let show = !UserDefaults.standard.bool(forKey: "showInShares")
    UserDefaults.standard.set(show, forKey: "showInShares")
    panel.sharingType = show ? .readOnly : .none
  }
  @objc func toggleListening() { model.toggleListening() }
  @objc func nextLine() { model.nextLine() }
  @objc func prevLine() { model.prevLine() }
  @objc func nextStep() { model.nextStep() }
  @objc func prevStep() { model.prevStep() }
  @objc func copyPrompt() { model.copyNextPrompt() }
  @objc func restart() { model.restart() }
  @objc func recall() { model.showRecall() }

  func validateMenuItem(_ item: NSMenuItem) -> Bool {
    switch item.action {
    case #selector(toggleImages): item.state = model.showImages ? .on : .off
    case #selector(toggleSharing): item.state = UserDefaults.standard.bool(forKey: "showInShares") ? .on : .off
    case #selector(toggleListening): item.state = model.listenState == .listening ? .on : .off
    default: break
    }
    return true
  }
}
