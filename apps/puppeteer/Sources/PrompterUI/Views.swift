import PrompterCore
import SwiftUI

private let teal = Color(red: 0.45, green: 0.85, blue: 0.82)
private let amber = Color(red: 1.0, green: 0.66, blue: 0.2)

struct PrompterView: View {
  @ObservedObject var model: PrompterModel
  /// The text size when the current pinch began.
  @State private var pinchBase: CGFloat?
  /// The whole window's height. The screenshots' share is of this, not of the space under the
  /// header, which shrinks as the text grows; so the text size never changes the screenshots.
  @State private var windowHeight: CGFloat = 0

  var body: some View {
    VStack(spacing: 0) {
      HeaderView(model: model)
      Rectangle().fill(Color.white.opacity(0.12)).frame(height: 1)
      GeometryReader { geo in
        ZStack(alignment: .top) {
          content(geo.size)
          if let card = model.recall {
            // A click or tap anywhere off the card closes it, like Continue.
            Color.black.opacity(0.3)
              .contentShape(Rectangle())
              .onTapGesture { model.dismissRecall() }
              .transition(.opacity)
            RecallView(model: model, card: card).transition(.opacity)
          }
        }
        .animation(.easeOut(duration: 0.15), value: model.recall)
      }
      #if os(macOS)
      FooterView(model: model)
      #else
      ControlBar(model: model)
      #endif
    }
    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { windowHeight = $0 }
    // On the Mac the header sits in the title bar, beside the window buttons.
    .ignoresSafeArea(.container, edges: Platform.isMac ? .top : [])
    .foregroundStyle(.white)
  }

  /// The script, plus a pane for the next screen: along the bottom of a tall window, down the side of
  /// a wide one. Along the bottom, the pane is only as tall as its screenshots (up to a share of the
  /// height set by the screenshot size) and the script takes the rest, so nothing is left empty.
  @ViewBuilder
  func content(_ size: CGSize) -> some View {
    let w = size.width, h = size.height
    let chrome: CGFloat = 56 * model.scale  // the pane's label, caption and padding
    if !model.showImages || !model.hasScreens {
      script
    } else if h > w * 0.75 {
      VStack(spacing: 0) {
        script
        Rectangle().fill(Color.white.opacity(0.12)).frame(height: 1)
        // The script always keeps at least 15% of the height, whatever the text and screenshot sizes.
        ScreenPane(model: model, width: w, maxHeight: max(h, windowHeight) * PaneLayout.bottomShare(model.screenScale),
                   hardMax: h * 0.85)
      }
    } else {
      let paneW = min(w * PaneLayout.sideShare(model.screenScale), (h - chrome) * PaneLayout.aspect + 20)
      HStack(spacing: 0) {
        script
        Rectangle().fill(Color.white.opacity(0.12)).frame(width: 1)
        ScreenPane(model: model, width: paneW, maxHeight: h, hardMax: h).frame(height: h, alignment: .top)
      }
    }
  }

  /// Pinch the script to change the text size: two fingers on iPhone/iPad, the trackpad on the Mac.
  /// (Pinching the screenshots changes their size instead.)
  var script: some View {
    ScriptView(model: model)
      .simultaneousGesture(
        MagnifyGesture()
          .onChanged { g in
            if pinchBase == nil { pinchBase = model.scale }
            model.pinch(g.magnification, from: pinchBase ?? model.scale)
          }
          .onEnded { _ in pinchBase = nil }
      )
  }
}

/// "Did I forget anything?": the most important lines you moved past without saying, to tick off.
/// Closes on Continue, or after 10 s with no mouse movement or clicks on it.
struct RecallView: View {
  @ObservedObject var model: PrompterModel
  let card: RecallCard

  var body: some View {
    let s = model.scale
    VStack(alignment: .leading, spacing: 12 * s) {
      Text(card.lines.isEmpty ? "NOTHING SKIPPED" : "NOT SAID YET")
        .font(.system(size: 12 * s, weight: .bold))
        .tracking(0.8)
        .foregroundStyle(amber)
      // Scrolls only if five lines don't fit, so Continue is always on screen.
      ViewThatFits(in: .vertical) {
        lines
        ScrollView { lines }
      }
      HStack {
        Spacer()
        Button("Continue") { model.dismissRecall() }
          .controlSize(.large)
          .keyboardShortcut(.defaultAction)
      }
    }
    .padding(16)
    .background(RoundedRectangle(cornerRadius: 12).fill(Color(white: 0.09).opacity(0.97)))
    .overlay(RoundedRectangle(cornerRadius: 12).stroke(amber.opacity(0.8), lineWidth: 1.5))
    // A click on the card itself, between its buttons, keeps it open rather than reaching the
    // backdrop that closes it.
    .contentShape(RoundedRectangle(cornerRadius: 12))
    .onTapGesture { model.recallActivity() }
    .padding(12)
    .onContinuousHover { _ in model.recallActivity() }
  }

  var lines: some View {
    let s = model.scale
    return VStack(alignment: .leading, spacing: 12 * s) {
      ForEach(card.lines, id: \.self) { u in
          let ticked = card.checked.contains(u)
          let step = model.script.steps[model.script.units[u].step]
          Button { model.toggleRecall(u) } label: {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
              Image(systemName: ticked ? "checkmark.square.fill" : "square")
                .font(.system(size: 19 * s))
                .foregroundStyle(ticked ? teal : .white.opacity(0.75))
              VStack(alignment: .leading, spacing: 3) {
                Text("Step \(step.number) · \(step.title)")
                  .font(.system(size: 11 * s, weight: .semibold))
                  .foregroundStyle(teal.opacity(0.8))
                Text(display(model.script.units[u].text))
                  .font(.system(size: 20 * s))
                  .strikethrough(ticked)
                  .foregroundStyle(ticked ? .white.opacity(0.45) : .white)
                  .fixedSize(horizontal: false, vertical: true)
              }
            }
            .contentShape(Rectangle())
          }
          .buttonStyle(.plain)
        }
    }
  }

  /// A line that carries on the sentence before it gets a leading "…".
  func display(_ text: String) -> String {
    text.first?.isLowercase == true ? "…" + text : text
  }
}

/// How big the screenshots in the pane are: as wide as the pane, unless that would make it taller
/// than `maxHeight` at normal text size, in which case as tall as fits. The text size changes only
/// the label and captions, never the pictures (pinching the script shouldn't shrink them), unless
/// the pane would pass `hardMax`. The pane is exactly `height` tall.
struct PaneLayout {
  /// Width over height of the demo screenshots.
  static let aspect: CGFloat = 1.62

  /// The most of the window the pane may take, for a screenshot size (`PrompterModel.screenScale`):
  /// a share of the height along the bottom, of the width down the side.
  static func bottomShare(_ screenScale: CGFloat) -> CGFloat { 0.42 * screenScale }
  static func sideShare(_ screenScale: CGFloat) -> CGFloat { 0.34 * screenScale }
  static let padding: CGFloat = 10, spacing: CGFloat = 6, gap: CGFloat = 3
  let label: CGFloat, caption: CGFloat, imageHeight: CGFloat, height: CGFloat

  init(count: Int, width: CGFloat, maxHeight: CGFloat, scale s: CGFloat, hardMax: CGFloat = .infinity) {
    let n = CGFloat(max(1, count))
    label = 20 * s
    caption = 30 * s
    func chrome(_ s: CGFloat) -> CGFloat { 2 * Self.padding + 20 * s + n * (Self.spacing + Self.gap + 30 * s) }
    imageHeight = max(40, min((width - 2 * Self.padding) / Self.aspect,
                              (maxHeight - chrome(1)) / n,
                              (hardMax - chrome(s)) / n))
    height = chrome(s) + n * imageHeight
  }
}

struct ScreenPane: View {
  @ObservedObject var model: PrompterModel
  let width: CGFloat
  /// The most it may take at normal text size; it is only as tall as its screenshots need.
  let maxHeight: CGFloat
  /// The most it may take at any text size.
  let hardMax: CGFloat
  /// The screenshot size when the current pinch began.
  @State private var pinchBase: CGFloat?

  var body: some View {
    let s = model.scale
    let screens = model.screens
    let p = PaneLayout(count: screens.items.count, width: width, maxHeight: maxHeight, scale: s, hardMax: hardMax)
    let inner = width - 2 * PaneLayout.padding
    VStack(alignment: .leading, spacing: PaneLayout.spacing) {
      Text(screens.label)
        .font(.system(size: 10.5 * s, weight: .bold))
        .tracking(0.8)
        .foregroundStyle(teal.opacity(0.85))
        .frame(height: p.label, alignment: .bottomLeading)
      ForEach(screens.items) { item in
        VStack(alignment: .leading, spacing: PaneLayout.gap) {
          if let path = item.imagePath, let img = model.thumbnail(path) {
            // Sized exactly, so the caption sits right under the picture.
            let a = img.size.height > 0 ? img.size.width / img.size.height : PaneLayout.aspect
            let h = min(p.imageHeight, inner / a)
            Image(platformImage: img)
              .resizable()
              .aspectRatio(contentMode: .fit)
              .clipShape(RoundedRectangle(cornerRadius: 6))
              .frame(width: h * a, height: h)
          }
          Text(PrompterModel.caption(item.text))
            .font(.system(size: 11 * s))
            .foregroundStyle(.white.opacity(0.55))
            .lineLimit(2)
            .frame(width: inner, height: p.caption, alignment: .topLeading)
        }
      }
    }
    .padding(PaneLayout.padding)
    .frame(width: width, alignment: .leading)
    .background(Color.white.opacity(0.03))
    .accessibilityElement(children: .contain)
    .accessibilityIdentifier("screenshots")  // for the iOS UI tests
    // Swipe or scroll here to move a line, like ↓ and ↑: up for the next line, down for the previous.
    .onSwipeLines { n in
      guard model.recall == nil, pinchBase == nil else { return }
      model.perform(n > 0 ? .nextLine : .prevLine)
    }
    // Pinch here to change the screenshots' size.
    .simultaneousGesture(
      MagnifyGesture()
        .onChanged { g in
          if pinchBase == nil { pinchBase = model.screenScale }
          model.pinchScreens(g.magnification, from: pinchBase ?? model.screenScale)
        }
        .onEnded { _ in pinchBase = nil }
    )
    .help("Scroll up or down here to move a line · ⌘I hides the screenshots")
  }
}

/// Two rows of fixed height, so chips coming and going never move the script below.
struct HeaderView: View {
  @ObservedObject var model: PrompterModel

  var body: some View {
    let s = model.scale
    VStack(alignment: .leading, spacing: 4 * s) {
      HStack(spacing: 10) {
        MicDot(state: model.listenState, level: model.level)
          .onTapGesture { model.toggleListening() }
          .help("Listening on/off (⌃⌥P)")
        Text(model.stepLabel)
          .font(.system(size: 15 * s, weight: .semibold))
          .foregroundStyle(teal)
          .lineLimit(1)
          .truncationMode(.tail)
          .layoutPriority(1)
        Spacer(minLength: 8)
        Text(PrompterModel.clock(model.elapsed))
          .font(.system(size: 18 * s, weight: .medium).monospacedDigit())
          .foregroundStyle(model.clock.isRunning ? .white : .white.opacity(0.4))
          .fixedSize()
        if let p = model.paceInfo {
          // The whole readout if it fits, else just how far ahead or behind (narrow iPhones).
          ViewThatFits(in: .horizontal) {
            Text(p.text).fixedSize()
            Text(p.text.components(separatedBy: " · ").first ?? "").fixedSize()
            Color.clear.frame(width: 0)
          }
          .font(.system(size: 12 * s, weight: .medium).monospacedDigit())
          .foregroundStyle(p.color)
        }
      }
      .frame(height: max(24, 24 * s))
      .padding(.leading, Platform.isMac ? 62 : 0)  // beside the Mac window buttons
      HStack(spacing: 8) {
        if !model.tracker.skipped.isEmpty {
          chip("\(model.tracker.skipped.count) skipped", fill: amber, text: .black)
            .help("Lines you moved past without saying (amber bar). Say one and it's ticked off.")
        }
        if model.tracker.lost {
          chip("off script · holding", fill: Color.white.opacity(0.16), text: .white)
        }
        Text(model.statusLine)
          .font(.system(size: 12 * s))
          .foregroundStyle(statusColor)
          .lineLimit(1)
          .truncationMode(.head)
        Spacer(minLength: 8)
        if let cut = model.cutSuggestion {
          Text("Running late → \(cut)")
            .font(.system(size: 12 * s, weight: .medium))
            .foregroundStyle(amber)
            .lineLimit(1)
            .truncationMode(.tail)
        }
      }
      .frame(height: 17 * s)
    }
    .padding(.horizontal, 16)
    .padding(.top, Platform.isMac ? 5 : 8)
    .padding(.bottom, 8)
  }

  func chip(_ label: String, fill: Color, text: Color) -> some View {
    Text(label)
      .font(.system(size: 10.5 * model.scale, weight: .semibold))
      .foregroundStyle(text)
      .lineLimit(1)
      .fixedSize()
      .padding(.horizontal, 6)
      .frame(height: 15 * model.scale)
      .background(Capsule().fill(fill))
  }

  var statusColor: Color {
    if model.flash != nil { return teal }
    if model.loadError != nil || model.notice != nil { return .orange }
    if case .unavailable = model.listenState { return .orange }
    return .white.opacity(0.45)
  }
}

struct MicDot: View {
  let state: ListenState
  let level: Float

  var body: some View {
    let color: Color = switch state {
    case .listening: Color(red: 0.4, green: 0.9, blue: 0.5)
    case .off: .white.opacity(0.3)
    case .unavailable: .orange
    }
    ZStack {
      Circle().fill(color.opacity(0.25)).frame(width: 22, height: 22)
        .scaleEffect(state == .listening ? 0.6 + CGFloat(level) * 0.8 : 0.6)
        .animation(.easeOut(duration: 0.12), value: level)
      Circle().fill(color).frame(width: 10, height: 10)
    }
    .frame(width: 22, height: 22)
    .contentShape(Rectangle())
  }
}

/// Where the line being said sits, in the script's scroll coordinates.
struct CurrentLineFrame: PreferenceKey {
  static let defaultValue = CGRect.zero
  static func reduce(value: inout CGRect, nextValue: () -> CGRect) {
    let next = nextValue()
    if next != .zero { value = next }
  }
}

/// Where the next line to say sits — what the roll has to keep in view when a long action block
/// comes between it and the line being said.
struct NextLineFrame: PreferenceKey {
  static let defaultValue = CGRect.zero
  static func reduce(value: inout CGRect, nextValue: () -> CGRect) {
    let next = nextValue()
    if next != .zero { value = next }
  }
}

/// The script, rolling up smoothly as you speak: the reading line (a third of the way down) moves
/// through the current line in proportion to how much of it you've said, so by the time you finish
/// a line the next one is already there. No row changes size with its state, so nothing reflows.
struct ScriptView: View {
  @ObservedObject var model: PrompterModel
  @State private var position = ScrollPosition(edge: .top)
  @State private var lineFrame = CGRect.zero
  @State private var nextFrame = CGRect.zero
  @State private var height: CGFloat = 0
  @State private var placed = false

  static let readingLine: CGFloat = 0.32

  var body: some View {
    GeometryReader { geo in
      ScrollView(.vertical, showsIndicators: false) {
        VStack(alignment: .leading, spacing: 0) {
          Color.clear.frame(height: geo.size.height * 0.4)
          ForEach(model.script.items) { item in
            ItemRow(model: model, item: item)
              .contentShape(Rectangle())
              .onTapGesture { model.tapped(item) }
          }
          Color.clear.frame(height: geo.size.height * 0.7)
        }
        .padding(.horizontal, 16)
        .coordinateSpace(name: "scriptContent")
      }
      .scrollPosition($position)
      .accessibilityIdentifier("script")  // for the iOS UI tests
      .onPreferenceChange(CurrentLineFrame.self) { frame in
        lineFrame = frame
        follow()
      }
      .onPreferenceChange(NextLineFrame.self) { frame in
        nextFrame = frame
        follow()
      }
      .onChange(of: model.tracker.position) { follow() }
      .onAppear { height = geo.size.height; follow() }
      .onChange(of: geo.size.height) { height = geo.size.height; follow() }
    }
  }

  private func follow() {
    guard lineFrame.height > 0, height > 0 else { return }
    let y = scriptScrollTop(currentTop: lineFrame.minY,
                            currentHeight: lineFrame.height,
                            progress: model.focusProgress,
                            nextBottom: nextFrame.height > 0 ? nextFrame.maxY : nil,
                            viewport: height,
                            readingLine: Self.readingLine)
    if placed {
      // Critically damped, so a new target mid-roll bends the motion instead of restarting it.
      withAnimation(.spring(response: 0.9, dampingFraction: 1)) { position.scrollTo(y: y) }
    } else {
      position.scrollTo(y: y)
      placed = true
    }
  }
}

struct ItemRow: View {
  @ObservedObject var model: PrompterModel
  let item: Item

  var body: some View {
    let s = model.scale
    switch item.kind {
    case .step:
      let n = model.script.steps[item.step].number
      let state = item.step < model.currentStep ? 0 : item.step == model.currentStep ? 1 : 2
      Text("\(n) · \(item.text.uppercased())")
        .font(.system(size: 13 * s, weight: .bold))
        .tracking(0.8)
        .foregroundStyle(state == 0 ? teal.opacity(0.35) : state == 1 ? teal : teal.opacity(0.75))
        .padding(.top, 22 * s).padding(.bottom, 6 * s)
    case .say:
      LineRow(model: model, item: item)
    case .action:
      ActionRow(model: model, item: item)
    case .wait:
      Text("while waiting · \(item.text.replacingOccurrences(of: "Wait line ", with: ""))")
        .font(.system(size: 12 * s).italic())
        .foregroundStyle(Color(red: 0.6, green: 0.7, blue: 1).opacity(0.7))
        .padding(.top, 8 * s)
    case .note:
      Text(markdown(item.text))
        .font(.system(size: 12 * s))
        .foregroundStyle(.white.opacity(0.4))
        .padding(.vertical, 3 * s)
    case .image:
      EmptyView()  // shown in the screen pane instead
    }
  }
}

struct LineRow: View {
  @ObservedObject var model: PrompterModel
  let item: Item

  var body: some View {
    let s = model.scale
    let u = item.unit ?? 0
    let state = model.lineState(u)
    let size: CGFloat = 26 * s
    HStack(alignment: .top, spacing: 10) {
      RoundedRectangle(cornerRadius: 2)
        .fill(state == .current ? teal : state == .skipped ? amber.opacity(0.85)
              : item.duringWait ? Color(red: 0.6, green: 0.7, blue: 1).opacity(0.35) : .clear)
        .frame(width: 4)
      text(state: state, said: state == .current ? model.tracker.saidPrefix(ofUnit: u) : 0)
        .font(.system(size: size, weight: .regular))
        .lineSpacing(3 * s)
        .fixedSize(horizontal: false, vertical: true)
        .background(GeometryReader { g in
          let frame = g.frame(in: .named("scriptContent"))
          Color.clear
            .preference(key: CurrentLineFrame.self, value: state == .current ? frame : .zero)
            .preference(key: NextLineFrame.self, value: state == .next ? frame : .zero)
        })
    }
    .padding(.top, item.paragraphStart ? 12 * s : 3 * s)
    .padding(.bottom, 3 * s)
  }

  func text(state: LineState, said: Int) -> Text {
    let t = item.text
    switch state {
    case .past: return Text(t).foregroundColor(.white.opacity(0.32))
    // Not said yet, though you've moved past it: kept bright so you can come back to it.
    case .skipped: return Text(t).foregroundColor(.white.opacity(0.85))
    case .next: return Text(t).foregroundColor(.white.opacity(0.95))
    case .later: return Text(t).foregroundColor(.white.opacity(0.68))
    case .current:
      let i = t.index(t.startIndex, offsetBy: min(said, t.count))
      return Text(t[..<i]).foregroundColor(teal.opacity(0.75)) + Text(t[i...]).foregroundColor(.white)
    }
  }
}

struct ActionRow: View {
  @ObservedObject var model: PrompterModel
  let item: Item

  var body: some View {
    let s = model.scale
    let state = model.actionState(item)
    let fill: Double = switch state {
    case .now: 0.42
    case .next: 0.26
    case .later: 0.12
    case .done: 0.05
    }
    // Sizes never depend on the state, only colours do, so nothing around it reflows as you move.
    HStack(alignment: .firstTextBaseline, spacing: 8) {
      Text(state == .now ? "DO" : "▸")
        .font(.system(size: 12 * s, weight: .heavy))
        .foregroundStyle(state == .done ? .white.opacity(0.3) : amber)
        .frame(width: 20 * s, alignment: .leading)
      // Smaller than the lines to say (26): these are glanced at, not read, and a long one used
      // to fill the screen under the line being said.
      Text(markdown(item.text))
        .font(.system(size: 15 * s, weight: .medium))
        .foregroundStyle(state == .done ? .white.opacity(0.32) : state == .later ? .white.opacity(0.75) : .white)
        .fixedSize(horizontal: false, vertical: true)
      Spacer(minLength: 0)
      if let code = PrompterModel.code(in: item.text) {
        Button { model.copy(code) } label: {
          Text("Copy").font(.system(size: 12 * s, weight: .semibold))
        }
        .buttonStyle(.bordered)
        .opacity(state == .done ? 0 : 1)
        .disabled(state == .done)
        .help("Copy the prompt (⌃⌥C copies the next one from anywhere)")
      }
    }
    .padding(.vertical, 5 * s)
    .padding(.horizontal, 10)
    .background(RoundedRectangle(cornerRadius: 8).fill(amber.opacity(fill)))
    .overlay(RoundedRectangle(cornerRadius: 8).stroke(amber.opacity(state == .now ? 0.9 : 0), lineWidth: 1.5))
    .padding(.vertical, 5 * s)
  }
}

struct FooterView: View {
  @ObservedObject var model: PrompterModel

  var body: some View {
    if let pb = model.playback {
      HStack(spacing: 14) {
        Text("\(pb.playing ? "▶" : "❚❚")  \(PrompterModel.clock(model.playTime)) / \(PrompterModel.clock(pb.duration))")
          .font(.system(size: 12 * model.scale, weight: .semibold).monospacedDigit())
        Text(String(format: "%g×", pb.rate))
          .font(.system(size: 12 * model.scale, weight: .semibold).monospacedDigit())
          .foregroundStyle(amber)
        Text("space pause   [ ] slower/faster   , . back/ahead 10 s   ·   \(pb.name)")
          .font(.system(size: 10.5 * model.scale))
          .foregroundStyle(.white.opacity(0.4))
          .lineLimit(1)
          .truncationMode(.middle)
      }
      .frame(maxWidth: .infinity, alignment: .leading)
      .padding(.horizontal, 16)
      .padding(.vertical, 6)
      .background(Color.white.opacity(0.06))
    } else {
      keys
    }
  }

  var keys: some View {
    Text("⌃⌥↓↑ line   ⌃⌥→← step   ⌃⌥P listen   ⌃⌥C copy prompt   ⌃⌥0 restart   ⌃⌥F forgot?   ⌃⌥=− text size   click a line to jump")
      .font(.system(size: 10.5 * model.scale))
      .foregroundStyle(.white.opacity(0.28))
      .lineLimit(1)
      .frame(maxWidth: .infinity, alignment: .leading)
      .padding(.horizontal, 16)
      .padding(.vertical, 6)
  }
}

func markdown(_ s: String) -> AttributedString {
  (try? AttributedString(markdown: s, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)))
    ?? AttributedString(s)
}
