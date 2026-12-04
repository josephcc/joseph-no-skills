import Foundation

/// The words heard so far, from a recogniser whose partial results revise themselves.
///
/// Each partial result is the whole transcript of the current recognition task, so it replaces the
/// last one. When a task ends (a final result, or a restart), its words are kept and a new task
/// starts from nothing.
public struct HeardBuffer: Sendable {
  var committed: [String] = []
  var committedCount = 0
  var current: [String] = []
  let keep = 200

  public init() {}

  public mutating func update(text: String, isFinal: Bool) {
    let words = TextNorm.heardWords(text)
    // Apple's on-device recogniser starts a fresh transcript after a pause without a final result.
    // A revision keeps roughly the same words; a fresh start is much shorter or begins differently.
    let freshStart = words.count + 3 < current.count
      || (current.count >= 6 && words.count < current.count && words.first != current.first)
    if freshStart { finishTask() }
    current = words
    if isFinal { finishTask() }
  }

  /// The current task ended without a final result (an error, or a restart): keep its words.
  public mutating func finishTask() {
    committed += current
    committedCount += current.count
    current = []
    if committed.count > keep { committed.removeFirst(committed.count - keep) }
  }

  public func tail(_ k: Int) -> [String] {
    Array((committed + current).suffix(k))
  }

  public var total: Int { committedCount + current.count }

  /// The latest words, for showing what it heard.
  public func recentText(_ k: Int) -> String { tail(k).joined(separator: " ") }
}
