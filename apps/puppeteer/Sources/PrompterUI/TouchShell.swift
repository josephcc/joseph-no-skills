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

  var body: some View {
    PrompterView(model: model)
      .background(Color(white: 0.06).ignoresSafeArea())
      .preferredColorScheme(.dark)
      .persistentSystemOverlays(.hidden)
      // The screen stays on through the talk.
      .onAppear {
        UIApplication.shared.isIdleTimerDisabled = true
        focused = true
        // `--line N`, as on the Mac: open on line N (for checking the layout).
        if let n = Platform.argument("--line").flatMap(Int.init) { model.jump(toUnit: n) }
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
      MoreMenu(model: model, showImages: model.showImages).equatable()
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

/// The ⋯ menu. It holds the model without observing it, so the clock ticking twice a second (and
/// the mic level while listening) doesn't rebuild it: iOS redraws an open menu each time it is
/// rebuilt, which shows as a flash. It's rebuilt only when the screenshots setting it shows changes.
struct MoreMenu: View, Equatable {
  let model: PrompterModel
  let showImages: Bool

  static func == (a: MoreMenu, b: MoreMenu) -> Bool { a.model === b.model && a.showImages == b.showImages }

  var body: some View {
    Menu {
      Button("Copy next prompt", systemImage: "doc.on.doc") { model.perform(.copyPrompt) }
      Button("Restart from the top", systemImage: "arrow.counterclockwise") { model.perform(.restart) }
      Divider()
      // These two keep the menu open, so you can tap until the size is right (or pinch the script).
      Button("Larger text", systemImage: "textformat.size.larger") { model.perform(.larger) }
        .menuActionDismissBehavior(.disabled)
      Button("Smaller text", systemImage: "textformat.size.smaller") { model.perform(.smaller) }
        .menuActionDismissBehavior(.disabled)
      Toggle("Screenshots", systemImage: "photo", isOn: Binding(get: { showImages }, set: { model.showImages = $0 }))
      Divider()
      Button("Open a script…", systemImage: "folder") { model.perform(.openScript) }
      Button("Use the built-in script", systemImage: "doc.text") { model.perform(.useBuiltInScript) }
    } label: {
      Image(systemName: "ellipsis.circle").frame(maxWidth: .infinity, minHeight: 44)
    }
    .accessibilityLabel("More")
  }
}
#endif
