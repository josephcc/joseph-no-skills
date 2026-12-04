#if os(iOS)
import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// The iPhone and iPad app: the same prompter, full screen, with a control bar for what the Mac
/// does with hotkeys. A paired keyboard's arrows and space work too. Every input becomes a
/// `PrompterModel.Command`, the same list the Mac uses.
public struct PrompterScene: Scene {
  public init() {}

  public var body: some Scene {
    WindowGroup { TouchRoot() }
  }
}

struct TouchRoot: View {
  @StateObject private var model = PrompterModel(scriptURL: nil)
  @FocusState private var focused: Bool
  @Environment(\.scenePhase) private var scenePhase
  /// `--replay`, for measuring a recogniser on this device (see `Replayer`).
  @State private var replayer: Replayer?
  @State private var replayStatus: String?

  var body: some View {
    PrompterView(model: model)
      .background(Color(white: 0.06).ignoresSafeArea())
      .preferredColorScheme(.dark)
      .persistentSystemOverlays(.hidden)
      // The screen stays on through the talk. iOS clears the idle-timer flag every time the app
      // stops being frontmost — a notification pulled down, Control Center, a lock and unlock — so
      // setting it once on appear wears off after the first interruption. Re-arm it on every return
      // to the front, and never set it back: nothing here runs in the background to protect.
      .onChange(of: scenePhase) { _, phase in
        if phase == .active { UIApplication.shared.isIdleTimerDisabled = true }
      }
      .onAppear {
        UIApplication.shared.isIdleTimerDisabled = true
        focused = true
        // `--line N`, as on the Mac: open on line N (for checking the layout).
        if let n = Platform.argument("--line").flatMap(Int.init) { model.jump(toUnit: n) }
        // `--test-watch`: what ⋯ → Test the watch does, for trying it from `devicectl`, once the
        // link to the watch is up.
        if CommandLine.arguments.contains("--test-watch") {
          DispatchQueue.main.asyncAfter(deadline: .now() + 2) { model.testWatch() }
        }
        startReplay()
      }
      .overlay(alignment: .center) {
        if let replayStatus {
          Text(replayStatus)
            .font(.system(size: 17, weight: .semibold))
            .padding(16)
            .background(RoundedRectangle(cornerRadius: 12).fill(Color.black.opacity(0.85)))
        }
      }
      .focusable()
      .focused($focused)
      .focusEffectDisabled()
      .onKeyPress(keys: [.upArrow, .downArrow, .leftArrow, .rightArrow, .space, "[", "]", ",", "."]) { press in
        guard let key = Self.key(press.key), let command = model.command(for: key) else { return .ignored }
        model.perform(command)
        return .handled
      }
      .fileImporter(isPresented: $model.importing,
                    allowedContentTypes: [UTType(filenameExtension: "md") ?? .plainText, .plainText]) { result in
        guard case .success(let url) = result else { return }
        model.open(ScriptFiles.keepCopy(of: url))
      }
  }

  /// `--replay CLIP --out PARTIALS.jsonl [--speed N] [--engine apple|analyzer]`, paths in Documents
  /// (copy the clip in and the results out with `xcrun devicectl device copy`).
  func startReplay() {
    guard replayer == nil, let clip = Platform.argument("--replay"), let out = Platform.argument("--out") else { return }
    let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
    let engine = SpeechEngine(rawValue: Platform.argument("--engine") ?? "apple") ?? .apple
    let r = Replayer(audio: docs.appendingPathComponent(clip), out: docs.appendingPathComponent(out),
                     speed: Platform.argument("--speed").flatMap(Double.init) ?? 1, engine: engine)
    replayer = r
    replayStatus = "Measuring the \(engine.rawValue) recogniser on \(clip)…\nLeave the app open."
    r.run { error in replayStatus = error.map { "Replay failed: \($0)" } ?? "Done: wrote \(out)" }
  }

  static func key(_ k: KeyEquivalent) -> PrompterKey? {
    switch k {
    case .upArrow: .up
    case .downArrow: .down
    case .leftArrow: .left
    case .rightArrow: .right
    case .space: .space
    case "[": .leftBracket
    case "]": .rightBracket
    case ",": .comma
    case ".": .period
    default: nil
    }
  }
}

/// A script picked in Files is copied into the app's Documents, so it stays readable after the
/// picker's access ends. Screenshots don't come with it; the built-in script has them.
enum ScriptFiles {
  static func keepCopy(of url: URL) -> URL {
    let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
    let dest = docs.appendingPathComponent(url.lastPathComponent)
    let scoped = url.startAccessingSecurityScopedResource()
    defer { if scoped { url.stopAccessingSecurityScopedResource() } }
    try? FileManager.default.removeItem(at: dest)
    try? FileManager.default.copyItem(at: url, to: dest)
    return FileManager.default.fileExists(atPath: dest.path) ? dest : url
  }
}

/// What the Mac does with ⌃⌥ hotkeys and its menu, as buttons.
struct ControlBar: View {
  @ObservedObject var model: PrompterModel

  var body: some View {
    HStack(spacing: 0) {
      button("backward.end", "Start of step", .prevStep)
      button("chevron.up", "Previous line", .prevLine)
      listen
      button("chevron.down", "Next line", .nextLine)
      button("forward.end", "Next step", .nextStep)
      button("checklist", "Did I forget anything?", .recall)
      // A UIKit button takes all the height it is offered; the other buttons are 44 high.
      MoreMenu(model: model).frame(maxWidth: .infinity).frame(height: 44)
    }
    .font(.system(size: 20, weight: .medium))
    .foregroundStyle(.white.opacity(0.85))
    .padding(.horizontal, 6)
    .background(Color.white.opacity(0.06))
  }

  func button(_ symbol: String, _ label: String, _ command: PrompterModel.Command) -> some View {
    Button { model.perform(command) } label: {
      Image(systemName: symbol).frame(maxWidth: .infinity, minHeight: 44)
    }
    .accessibilityLabel(label)
  }

  var listen: some View {
    let on = model.listenState == .listening
    return Button { model.perform(.toggleListening) } label: {
      Image(systemName: on ? "mic.fill" : "mic.slash")
        .foregroundStyle(on ? Color(red: 0.4, green: 0.9, blue: 0.5) : .white.opacity(0.85))
        .frame(maxWidth: .infinity, minHeight: 44)
    }
    .accessibilityLabel("Listen")
  }
}

/// The ⋯ menu, as a UIKit button. A SwiftUI `Menu` is handed to UIKit again on every update of the
/// view around it (the clock ticks twice a second, the mic level many times while listening), and
/// iOS redraws an open menu each time, so it flashes; holding its contents still doesn't stop that.
/// This one is built when it opens and nothing touches it while it's open.
struct MoreMenu: UIViewRepresentable {
  let model: PrompterModel

  func makeUIView(context: Context) -> UIButton {
    let button = UIButton(type: .system)
    let symbol = UIImage.SymbolConfiguration(pointSize: 20, weight: .medium)
    button.setImage(UIImage(systemName: "ellipsis.circle", withConfiguration: symbol), for: .normal)
    button.tintColor = UIColor.white.withAlphaComponent(0.85)
    button.accessibilityLabel = "More"
    button.showsMenuAsPrimaryAction = true
    button.menu = UIMenu(children: [
      UIDeferredMenuElement.uncached { [weak model] done in
        MainActor.assumeIsolated { done(model.map(Self.items) ?? []) }
      },
    ])
    return button
  }

  func updateUIView(_ button: UIButton, context: Context) {}

  @MainActor static func items(_ model: PrompterModel) -> [UIMenuElement] {
    func item(_ title: String, _ symbol: String, _ command: PrompterModel.Command,
              keepOpen: Bool = false, on: Bool = false, enabled: Bool = true) -> UIAction {
      var attributes: UIMenuElement.Attributes = keepOpen ? .keepsMenuPresented : []
      if !enabled { attributes.insert(.disabled) }
      return UIAction(title: title, image: UIImage(systemName: symbol),
                      attributes: attributes, state: on ? .on : .off) { _ in
        MainActor.assumeIsolated { model.perform(command) }
      }
    }
    func group(_ items: [UIAction]) -> UIMenu { UIMenu(options: .displayInline, children: items) }
    return [
      group([item("Copy next prompt", "doc.on.doc", .copyPrompt),
             item("Restart from the top", "arrow.counterclockwise", .restart)]),
      // Larger and Smaller keep the menu open, so you can tap until the size is right (or pinch).
      group([item("Larger text", "textformat.size.larger", .larger, keepOpen: true),
             item("Smaller text", "textformat.size.smaller", .smaller, keepOpen: true)]),
      // The screenshots' size beside showing them (or pinch the screenshots).
      group([item("Screenshots", "photo", .toggleScreens, on: model.showImages),
             item("Larger screenshots", "arrow.up.left.and.arrow.down.right", .largerScreens,
                  keepOpen: true, enabled: model.showImages),
             item("Smaller screenshots", "arrow.down.right.and.arrow.up.left", .smallerScreens,
                  keepOpen: true, enabled: model.showImages)]),
      group([item("Open a script…", "folder", .openScript),
             item("Use the built-in script", "doc.text", .useBuiltInScript)]),
      // The watch taps three times when you pass a clock checkpoint behind time, once when ahead.
      UIMenu(options: .displayInline, children: [
        UIAction(title: "Test the watch", image: UIImage(systemName: "applewatch.radiowaves.left.and.right")) { _ in
          MainActor.assumeIsolated { model.testWatch() }
        },
      ]),
    ]
  }
}
#endif
