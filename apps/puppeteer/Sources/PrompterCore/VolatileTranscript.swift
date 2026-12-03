import Foundation

/// The iOS/macOS 26 speech analyser (SpeechTranscriber) sends finished stretches of text, which never
/// change, and a guess at what follows, which the next guess replaces. Joined, they read like the
/// older recogniser's growing transcript, which is what `HeardBuffer` and the tracker follow.
public struct VolatileTranscript {
  private var finished = ""
  private var guess = ""

  public init() {}

  public var text: String { Self.join(finished, guess) }

  /// Takes one result and returns the whole transcript so far.
  public mutating func apply(_ result: String, isFinal: Bool) -> String {
    if isFinal {
      finished = Self.join(finished, result)
      guess = ""
    } else {
      guess = result
    }
    return text
  }

  private static func join(_ a: String, _ b: String) -> String {
    let a = a.trimmingCharacters(in: .whitespaces), b = b.trimmingCharacters(in: .whitespaces)
    return a.isEmpty ? b : b.isEmpty ? a : a + " " + b
  }
}
