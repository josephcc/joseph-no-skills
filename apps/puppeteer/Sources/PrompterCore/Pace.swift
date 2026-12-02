import Foundation

/// Where the talk should be by now, from the script's clock checkpoints.
///
/// Between checkpoints, expected time grows with the number of words said, so "how late am I"
/// is measured wherever the speaker is, not only at a checkpoint.
public struct Pace: Sendable {
  public enum Level: Sendable { case onTime, tight, over }

  public let script: Script
  /// (words said, seconds), increasing.
  let anchors: [(words: Int, time: Double)]
  public let expectedClose: Double
  public let hardStop: Double
  /// Projected finishes after this are "tight": the last 30 s before the hard stop.
  public var limit: Double { hardStop - 30 }

  public init?(script: Script) {
    guard let last = script.checkpoints.last else { return nil }
    self.script = script
    var a: [(Int, Double)] = [(0, 0)]
    for c in script.checkpoints.sorted(by: { $0.step < $1.step }) {
      let r = script.steps[c.step].units
      let words = r.isEmpty ? (a.last?.0 ?? 0) : script.units[r.upperBound - 1].tokenRange.upperBound
      if words > (a.last?.0 ?? 0) { a.append((words, c.expected)) }
    }
    anchors = a
    expectedClose = last.expected
    hardStop = last.cutAfter
  }

  /// Seconds into the talk the speaker should be when they have just said token `position`.
  public func expected(atToken position: Int) -> Double {
    let x = position + 1
    guard x > 0 else { return 0 }
    for k in 1..<anchors.count where x <= anchors[k].words {
      let (x0, t0) = anchors[k - 1], (x1, t1) = anchors[k]
      return t0 + (t1 - t0) * Double(x - x0) / Double(x1 - x0)
    }
    return anchors.last?.time ?? 0
  }

  /// When the talk will end if the speaker stays this far ahead or behind.
  public func projectedFinish(elapsed: Double, position: Int) -> Double {
    expectedClose + (elapsed - expected(atToken: position))
  }

  public func level(projected: Double) -> Level {
    projected <= limit ? .onTime : projected <= hardStop ? .tight : .over
  }

  /// The first checkpoint at or after the step the speaker is in (`currentStep` is a step index).
  public func nextCheckpoint(currentStep: Int) -> Checkpoint? {
    script.checkpoints.first { $0.step >= currentStep }
  }

  /// The first running-late cut that still lies ahead: one whose steps (ignoring a "jump to step N"
  /// destination) are not all behind the speaker.
  public func suggestedCut(currentStep: Int) -> String? {
    let number = script.steps.indices.contains(currentStep) ? script.steps[currentStep].number : currentStep + 1
    return script.lateCuts.first { cut in
      guard let last = Self.stepsMentioned(cut).max() else { return false }
      return number <= last
    }
  }

  static func stepsMentioned(_ text: String) -> [Int] {
    let t = text.replacingOccurrences(of: #"jump to step \d+"#, with: "", options: [.regularExpression, .caseInsensitive])
    let re = try! NSRegularExpression(pattern: #"steps?\s+(\d+)(?:\s*(?:to|and|-|–)\s*(\d+))?"#, options: [.caseInsensitive])
    let ns = t as NSString
    var out: [Int] = []
    for m in re.matches(in: t, range: NSRange(location: 0, length: ns.length)) {
      for g in 1...2 where m.range(at: g).location != NSNotFound {
        if let n = Int(ns.substring(with: m.range(at: g))) { out.append(n) }
      }
    }
    return out
  }
}
