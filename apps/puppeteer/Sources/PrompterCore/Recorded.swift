import Foundation

/// Recognised speech recorded earlier, for replaying through the tracker: either whisper.cpp word
/// timings (`whisper-cli -ml 1 -sow -oj`, one word per event) or the JSONL of Apple partial results
/// that `Prompter --replay` writes.
public struct HeardEvent: Sendable {
  public let t: Double
  public let text: String
  public let isFinal: Bool
  public let task: Int
  /// A single word to add, rather than a whole revised transcript.
  public let isWord: Bool

  public init(t: Double, text: String, isFinal: Bool, task: Int, isWord: Bool) {
    self.t = t
    self.text = text
    self.isFinal = isFinal
    self.task = task
    self.isWord = isWord
  }
}

public enum Recorded {
  public static func load(_ path: String) throws -> [HeardEvent] {
    let data = try Data(contentsOf: URL(fileURLWithPath: path))
    if path.hasSuffix(".jsonl") {
      return String(decoding: data, as: UTF8.self).split(separator: "\n").compactMap { line in
        guard let o = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any] else { return nil }
        return HeardEvent(t: o["t"] as? Double ?? 0, text: o["text"] as? String ?? "",
                          isFinal: o["final"] as? Bool ?? false, task: o["task"] as? Int ?? 0, isWord: false)
      }
    }
    let o = try JSONSerialization.jsonObject(with: data) as? [String: Any]
    let words = o?["transcription"] as? [[String: Any]] ?? []
    return words.map { w in
      let off = w["offsets"] as? [String: Any]
      return HeardEvent(t: Double(off?["to"] as? Int ?? 0) / 1000, text: w["text"] as? String ?? "",
                        isFinal: true, task: 0, isWord: true)
    }
  }
}

/// Applies heard events to a buffer the way the live recogniser does.
public struct HeardFeed: Sendable {
  public private(set) var buffer = HeardBuffer()
  private var lastTask = 0

  public init() {}

  public mutating func apply(_ e: HeardEvent) {
    if e.isWord {
      buffer.update(text: e.text, isFinal: true)
      return
    }
    if e.task != lastTask { buffer.finishTask(); lastTask = e.task }
    buffer.update(text: e.text, isFinal: e.isFinal)
  }

  public mutating func taskEnded() { buffer.finishTask() }
}
