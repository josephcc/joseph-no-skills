import Foundation
import PrompterCore
#if os(iOS)
import WatchConnectivity
#endif

/// iPhone → Apple Watch. Tells the Puppeteer watch app (ios/Watch) when to tap, from `PaceNudge`,
/// and what the pace readout says. The phone can't reach a watch app whose screen is off, so the
/// watch also asks every few seconds and gets the same state back; a tap is identified by when it
/// was sent, so hearing it both ways plays it once. Elsewhere (Mac, iPad) it does nothing.
final class WatchLink: NSObject {
  static let shared = WatchLink()

  private let lock = NSLock()
  private var state: [String: Any] = [:]

  /// The pace readout, shown on the watch.
  func setPace(_ text: String?) {
    lock.withLock { state["pace"] = text ?? "" }
  }

  /// Three taps for behind, one for ahead.
  func nudge(_ kind: PaceNudge.Kind) {
    let message = lock.withLock {
      state["kind"] = kind.rawValue
      state["at"] = Date().timeIntervalSince1970
      return state
    }
    push(message)
  }

  #if os(iOS)
  override init() {
    super.init()
    guard WCSession.isSupported() else { return }
    WCSession.default.delegate = self
    WCSession.default.activate()
  }

  private func push(_ message: [String: Any]) {
    guard WCSession.isSupported(), WCSession.default.activationState == .activated,
          WCSession.default.isReachable else { return }
    WCSession.default.sendMessage(message, replyHandler: nil, errorHandler: nil)
  }

  /// For the ⋯ menu's test: what's missing, or nil when a watch is paired. (Not whether the app is
  /// on it: a watch app installed straight onto the watch, as make-ios.sh does, isn't counted.)
  var problem: String? {
    guard WCSession.isSupported() else { return "Only an iPhone can reach the watch" }
    return WCSession.default.isPaired ? nil : "No Apple Watch is paired with this iPhone"
  }
  #else
  private func push(_ message: [String: Any]) {}
  var problem: String? { "Only an iPhone can reach the watch" }
  #endif
}

#if os(iOS)
extension WatchLink: WCSessionDelegate {
  func session(_ session: WCSession, activationDidCompleteWith state: WCSessionActivationState, error: Error?) {}
  func sessionDidBecomeInactive(_ session: WCSession) {}
  func sessionDidDeactivate(_ session: WCSession) { WCSession.default.activate() }

  /// The watch asking: the latest state, which includes the latest tap.
  func session(_ session: WCSession, didReceiveMessage message: [String: Any],
               replyHandler: @escaping ([String: Any]) -> Void) {
    replyHandler(lock.withLock { state })
  }
}
#endif
