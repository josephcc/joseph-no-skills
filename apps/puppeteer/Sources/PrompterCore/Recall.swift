import Foundation

/// Hears you ask "did I forget to cover anything?" (or "did I miss something", "have I forgotten
/// anything", "is there anything I missed", and the same with "we"), once per time you ask.
public struct RecallTrigger: Sendable {
  /// How many of the latest words the question must fall within.
  static let window = 10
  private var firedAt: Int?

  public init() {}

  static let patterns: [NSRegularExpression] = [
    #"\b(did|have|do|has) (i|we) (\w+ ){0,2}(forget|forgot|forgotten|miss|missed|skip|skipped|leave|left)\b( \w+){0,4} (anything|something)\b"#,
    #"\b(anything|something) (\w+ ){0,3}(i|we) (\w+ )?(forgot|forget|forgotten|missed|miss|skipped|skip)\b"#,
  ].map { try! NSRegularExpression(pattern: $0) }

  /// `heard`: recent normalised words; `total`: how many have been heard in all.
  public mutating func check(heard: [String], total: Int) -> Bool {
    // Once it has fired, the question has to scroll out of the window before it can fire again,
    // so partial results repeating the same words don't fire it twice.
    if let firedAt, total - firedAt < Self.window { return false }
    let text = heard.suffix(Self.window).joined(separator: " ")
    let range = NSRange(text.startIndex..., in: text)
    guard Self.patterns.contains(where: { $0.firstMatch(in: text, range: range) != nil }) else { return false }
    firedAt = total
    return true
  }
}

extension Tracker {
  /// The lines you most recently moved past without saying, in script order. Wait-line filler and
  /// lines with fewer than two content words ("Okay.", "So, moving on.") aren't worth raising, and
  /// lines passed by hand were passed on purpose.
  public func forgotten(limit: Int = 5) -> [Int] {
    let f = focusUnit
    let candidates = (0..<f).filter { u in
      !isCovered(u) && !script.items[script.units[u].item].duringWait
        && script.units[u].tokenRange.filter { !script.tokens[$0].isStop }.count >= 2
    }
    return Array(candidates.suffix(limit))
  }
}
