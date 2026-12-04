import Foundation

/// The run clock behind the timer in the header.
///
/// It counts only while the mic is listening. Stopping the mic banks the time so far and freezes
/// the display; listening again carries on from there instead of starting over. That way a pause
/// to answer a question, or to set something up mid-run, doesn't inflate the time the run took.
///
/// `now` is passed in rather than read, so the behaviour is testable without waiting.
public struct RunClock: Equatable, Sendable {
  private var banked: TimeInterval = 0
  private var startedAt: Date?

  public init() {}

  /// Counting right now.
  public var isRunning: Bool { startedAt != nil }

  /// Has run at all — false only before the first listen, and after a reset. A paused clock
  /// has started, which is what the pace readout needs to know.
  public var hasStarted: Bool { startedAt != nil || banked > 0 }

  public func elapsed(now: Date) -> TimeInterval {
    banked + (startedAt.map { now.timeIntervalSince($0) } ?? 0)
  }

  /// Start, or resume after a pause. A second call while already running is ignored, so it can
  /// be called on every listen without losing the segment in progress.
  public mutating func start(now: Date) {
    guard startedAt == nil else { return }
    startedAt = now
  }

  /// Bank the segment in progress and stop counting. Ignored if already paused.
  public mutating func pause(now: Date) {
    guard let from = startedAt else { return }
    banked += now.timeIntervalSince(from)
    startedAt = nil
  }

  /// Back to zero. Carries on counting at once when the mic is still listening.
  public mutating func reset(now: Date, running: Bool) {
    banked = 0
    startedAt = running ? now : nil
  }
}
