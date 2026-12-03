import Foundation

/// When the Apple Watch taps you: as the talk passes each clock checkpoint (the end of its step),
/// three taps when more than `tolerance` behind the checkpoint's time, one when more than
/// `tolerance` ahead, nothing when on time. Each checkpoint is judged once.
public struct PaceNudge: Sendable {
  public enum Kind: String, Sendable {
    case behind, ahead
    public var taps: Int { self == .behind ? 3 : 1 }
  }

  public static let tolerance: Double = 30
  /// The step of the last checkpoint judged.
  private var judged = -1

  public init() {}

  public mutating func reset() { judged = -1 }

  /// Call as the talk goes, with the step the speaker is in. A checkpoint is passed once the
  /// speaker is in a later step; a jump past several judges only the last. Checkpoints passed while
  /// the clock is stopped are skipped, not saved for later.
  public mutating func update(checkpoints: [Checkpoint], step: Int, elapsed: Double, running: Bool) -> Kind? {
    guard let c = checkpoints.filter({ $0.step < step }).max(by: { $0.step < $1.step }), c.step > judged else { return nil }
    judged = c.step
    guard running else { return nil }
    let late = elapsed - c.expected
    return late > Self.tolerance ? .behind : late < -Self.tolerance ? .ahead : nil
  }
}
