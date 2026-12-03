import SwiftUI
import WatchConnectivity
import WatchKit

/// Puppeteer on the Apple Watch. As the talk passes each clock checkpoint, Puppeteer on the iPhone
/// works out whether you're behind or ahead (`PaceNudge`), and this taps your wrist: three gentle
/// taps for behind, one for ahead. It also shows the pace readout. Open it before the talk: it
/// stays the frontmost app with the screen off for up to an hour (a mindfulness runtime session,
/// the kind that may play haptics with the wrist down), so don't press the crown to leave it.
@main
struct PuppeteerWatchApp: App {
  @StateObject private var model = WatchModel()
  @Environment(\.scenePhase) private var phase

  var body: some Scene {
    WindowGroup {
      WatchView(model: model)
        .onAppear { model.stayAwake() }
        .onChange(of: phase) { _, now in if now == .active { model.stayAwake() } }
    }
  }
}

struct WatchView: View {
  @ObservedObject var model: WatchModel

  var body: some View {
    // "+0:40 · ends ≈ 11:45 · Step 9 by 6:40": the first part large, the rest below it.
    let parts = model.pace.components(separatedBy: " · ")
    ScrollView {
      VStack(alignment: .leading, spacing: 8) {
        Text(parts[0]).font(.system(.title2, design: .rounded).monospacedDigit().bold())
        if parts.count > 1 {
          Text(parts.dropFirst().joined(separator: "\n")).font(.footnote).foregroundStyle(.secondary)
        }
        Divider()
        if model.awake {
          Text("Three taps: behind\nOne tap: ahead").font(.footnote)
        } else {
          Text("Won't tap with the screen off").font(.footnote).foregroundStyle(.orange)
          Button("Keep running") { model.stayAwake() }
        }
        if let last = model.last {
          Text(last).font(.caption2).foregroundStyle(.secondary)
        }
      }
      .frame(maxWidth: .infinity, alignment: .leading)
    }
  }
}

final class WatchModel: NSObject, ObservableObject {
  @Published private(set) var pace = "Open Puppeteer on the iPhone"
  @Published private(set) var awake = false
  @Published private(set) var last: String?
  private var runtime: WKExtendedRuntimeSession?
  /// When the last tap played was sent. Taps sent before the app opened are never played.
  private var lastAt = Date().timeIntervalSince1970
  private var poll: Timer?
  /// Whether the phone has answered yet, or why it didn't, so the log shows the link's state once.
  private var linkNoted: String?

  override init() {
    super.init()
    if WCSession.isSupported() {
      WCSession.default.delegate = self
      WCSession.default.activate()
    }
    // The phone can't reach this app while the screen is off, so ask it.
    poll = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in self?.ask() }
  }

  /// Keeps the app running with the screen off, for up to an hour. It must start while the app is
  /// on screen, so it's started on opening, and again from the button once it has run out.
  func stayAwake() {
    // Opening the app asks twice (appearing, becoming active); a second session would cancel itself.
    if let runtime, runtime.state != .invalid { return }
    let session = WKExtendedRuntimeSession()
    session.delegate = self
    session.start()
    runtime = session
  }

  private func ask() {
    guard WCSession.default.activationState == .activated else { return }
    WCSession.default.sendMessage(["poll": 1], replyHandler: { [weak self] reply in
      DispatchQueue.main.async {
        self?.note("the phone answered")
        self?.take(reply, via: "asked")
      }
    }, errorHandler: { [weak self] error in
      DispatchQueue.main.async { self?.note("the phone didn't answer: \(error.localizedDescription)") }
    })
  }

  fileprivate func take(_ message: [String: Any], via: String) {
    if let text = message["pace"] as? String, !text.isEmpty { pace = text }
    guard let at = message["at"] as? Double, at > lastAt, let kind = message["kind"] as? String else { return }
    lastAt = at
    let age = Date().timeIntervalSince1970 - at
    // A tap that arrives long after it was meant is no use; it would only confuse.
    guard age < 30 else { return log("dropped \(kind), \(Int(age)) s old (\(via))") }
    let taps = kind == "behind" ? 3 : 1
    // `.click`, the lightest, couldn't be felt; `.start` is one short firm tap. Spaced so three
    // taps count as three.
    for i in 0..<taps {
      DispatchQueue.main.asyncAfter(deadline: .now() + 0.6 * Double(i)) {
        WKInterfaceDevice.current().play(.start)
      }
    }
    let time = Date().formatted(date: .omitted, time: .shortened)
    last = "\(taps == 3 ? "●●●" : "●") \(kind) at \(time)"
    log("tapped \(kind) ×\(taps), \(String(format: "%.1f", age)) s after sending (\(via))")
  }

  private func note(_ link: String) {
    guard link != linkNoted else { return }
    linkNoted = link
    log(link)
  }

  /// Documents/watch.log, for checking what happened with the screen off (copy it off the watch with
  /// `devicectl device copy from`).
  private func log(_ text: String) {
    let state = ["active", "inactive", "background"][min(2, WKApplication.shared().applicationState.rawValue)]
    let line = "\(Date().formatted(.iso8601)) [\(state)] \(text)\n"
    let url = URL.documentsDirectory.appending(path: "watch.log")
    if let h = try? FileHandle(forWritingTo: url) {
      h.seekToEndOfFile()
      h.write(Data(line.utf8))
      try? h.close()
    } else {
      try? Data(line.utf8).write(to: url)
    }
  }
}

extension WatchModel: WCSessionDelegate {
  func session(_ session: WCSession, activationDidCompleteWith state: WCSessionActivationState, error: Error?) {}

  /// The phone telling, when it can reach this app (screen on).
  func session(_ session: WCSession, didReceiveMessage message: [String: Any]) {
    DispatchQueue.main.async { self.take(message, via: "told") }
  }
}

extension WatchModel: WKExtendedRuntimeSessionDelegate {
  func extendedRuntimeSessionDidStart(_ session: WKExtendedRuntimeSession) {
    DispatchQueue.main.async {
      self.awake = true
      self.log("runtime session started")
    }
  }

  func extendedRuntimeSessionWillExpire(_ session: WKExtendedRuntimeSession) {}

  func extendedRuntimeSession(_ session: WKExtendedRuntimeSession,
                              didInvalidateWith reason: WKExtendedRuntimeSessionInvalidationReason,
                              error: Error?) {
    DispatchQueue.main.async {
      self.awake = false
      self.log("runtime session ended: reason \(reason.rawValue) \(error?.localizedDescription ?? "")")
    }
  }
}
