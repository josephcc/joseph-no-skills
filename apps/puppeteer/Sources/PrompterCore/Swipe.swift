/// Turns a vertical swipe over the screenshots into one press of ↓ or ↑: a finger on iPhone and
/// iPad, two fingers on a Mac trackpad, or a notch of a mouse wheel.
///
/// Deltas follow the content: negative when it moves up (swiping up, or scrolling down a page),
/// which is the next line, +1; positive is the previous line, -1. A swipe counts once it has
/// travelled `threshold` points, and only once, however far it goes on.
public struct SwipeStep {
  public let threshold: Double
  private var travel = 0.0
  private var counted = false

  public init(threshold: Double = 24) { self.threshold = threshold }

  /// A new swipe starts (a finger goes down, or a trackpad scroll begins).
  public mutating func begin() {
    travel = 0
    counted = false
  }

  /// The swipe moved by `dy`. Returns +1 for the next line, -1 for the previous one, 0 for neither.
  public mutating func move(by dy: Double) -> Int {
    guard !counted else { return 0 }
    travel += dy
    guard abs(travel) >= threshold else { return 0 }
    counted = true
    return travel < 0 ? 1 : -1
  }

  /// A mouse wheel has no swipes, only notches: each one is a press.
  public mutating func notch(_ dy: Double) -> Int {
    begin()
    return dy == 0 ? 0 : move(by: dy < 0 ? -threshold : threshold)
  }
}
