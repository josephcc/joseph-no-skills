import Foundation

public enum ItemKind: Sendable, Equatable {
  case step, action, note, wait, image, say
}

/// One displayed row of the script, in order.
public struct Item: Sendable, Identifiable {
  public let id: Int
  public let kind: ItemKind
  /// Markdown for actions, notes and wait labels; plain text for lines to say; the title for a step;
  /// the caption for an image.
  public let text: String
  /// Index into `Script.steps`.
  public let step: Int
  /// For `.say`: the unit this line is.
  public var unit: Int?
  /// The first line to say after this item (for actions: what follows once it's done).
  public var nextUnit: Int?
  public var imagePath: String?
  public var paragraphStart = false
  /// Said while waiting for the agent.
  public var duringWait = false
}

/// A line to say: the tracker's unit of position.
public struct Unit: Sendable {
  public let index: Int
  public let item: Int
  public let step: Int
  public let text: String
  public let tokenRange: Range<Int>
}

public struct Step: Sendable {
  public let number: Int
  public let title: String
  public let item: Int
  public var units: Range<Int>
}

public struct Checkpoint: Sendable, Equatable {
  /// Index into `Script.steps`: the step this time is for the end of.
  public let step: Int
  public let label: String
  public let expected: Double
  public let cutAfter: Double
}

/// A talk script in Puppeteer's markdown dialect (examples/example-script.md is one):
/// `## N. Title` steps, `▸` actions, `>` lines to say (a bare `>` breaks a paragraph),
/// `*Wait line…*` labels, `<img>` screenshots, and anything else as a note.
/// The script is the part under `# The script…`, up to the next top-level heading.
/// Clock checkpoints and running-late cuts are read from the notes.
public struct Script: Sendable {
  public var items: [Item] = []
  public var units: [Unit] = []
  public var steps: [Step] = []
  public var tokens: [Token] = []
  /// For each token, the unit it belongs to.
  public var tokenUnit: [Int] = []
  /// For each token, how much hearing it says about where the speaker is.
  public var weights: [Double] = []
  public var checkpoints: [Checkpoint] = []
  public var lateCuts: [String] = []

  public static let stopWeight = 0.2

  public init() {}

  public static func parse(_ markdown: String, baseDir: URL?) -> Script {
    var s = Script()
    let lines = markdown.components(separatedBy: "\n")
    let body = scriptBody(lines)
    var inSay = false
    var pendingWait = false
    var paragraphBreak = false

    func add(_ kind: ItemKind, _ text: String) {
      let step = max(0, s.steps.count - 1)
      s.items.append(Item(id: s.items.count, kind: kind, text: text, step: step))
    }

    for raw in lines[body] {
      let line = raw.trimmingCharacters(in: .whitespaces)
      let wasSay = inSay
      inSay = false
      if line.hasPrefix(">") {
        inSay = true
        var text = String(line.dropFirst())
        if text.hasPrefix(" ") { text.removeFirst() }
        text = text.trimmingCharacters(in: .whitespaces)
        if text.isEmpty { paragraphBreak = true; continue }
        guard !s.steps.isEmpty else { continue }
        add(.say, plain(text))
        s.items[s.items.count - 1].paragraphStart = !wasSay || paragraphBreak
        s.items[s.items.count - 1].duringWait = pendingWait
        paragraphBreak = false
        continue
      }
      if wasSay { pendingWait = false }
      paragraphBreak = false
      if line.isEmpty || line == "---" || line.hasPrefix("<sub>") { continue }
      if let (n, title) = stepHeading(line) {
        s.steps.append(Step(number: n ?? s.steps.count + 1, title: title, item: s.items.count, units: 0..<0))
        add(.step, title)
        pendingWait = false
        continue
      }
      guard !s.steps.isEmpty else { continue }
      if line.hasPrefix("▸") {
        add(.action, line.dropFirst().trimmingCharacters(in: .whitespaces))
        pendingWait = false
      } else if line.hasPrefix("<img") {
        add(.image, decodeEntities(attribute("alt", in: line) ?? ""))
        if let src = attribute("src", in: line) {
          s.items[s.items.count - 1].imagePath = baseDir.map { $0.appendingPathComponent(src).path } ?? src
        }
      } else if line.hasPrefix("<") {
        continue
      } else if line.lowercased().hasPrefix("*wait line") {
        var t = line.trimmingCharacters(in: CharacterSet(charactersIn: "*: "))
        if t.hasSuffix("*") { t.removeLast() }
        add(.wait, t.trimmingCharacters(in: CharacterSet(charactersIn: "*: ")))
        pendingWait = true
      } else if raw.hasPrefix(" ") || raw.hasPrefix("\t"), let last = s.items.last, last.kind == .action || last.kind == .note {
        s.items[s.items.count - 1] = Item(id: last.id, kind: last.kind, text: last.text + " " + line, step: last.step)
      } else {
        add(.note, line)
      }
    }
    s.buildUnits()
    s.checkpoints = parseCheckpoints(lines, steps: s.steps)
    s.lateCuts = parseLateCuts(lines)
    return s
  }

  public func unit(ofToken t: Int) -> Int? {
    t >= 0 && t < tokenUnit.count ? tokenUnit[t] : nil
  }

  // MARK: - Building

  mutating func buildUnits() {
    for i in items.indices where items[i].kind == .say {
      let toks = TextNorm.tokens(items[i].text)
      let r = tokens.count..<(tokens.count + toks.count)
      items[i].unit = units.count
      units.append(Unit(index: units.count, item: i, step: items[i].step, text: items[i].text, tokenRange: r))
      tokens += toks
      tokenUnit += Array(repeating: units.count - 1, count: toks.count)
    }
    var next: Int? = nil
    for i in items.indices.reversed() {
      if let u = items[i].unit { next = u }
      items[i].nextUnit = next
    }
    for si in steps.indices {
      let us = units.filter { $0.step == si }.map(\.index)
      let lo = us.first ?? (units.first { $0.step > si }?.index ?? units.count)
      steps[si].units = lo..<(us.last.map { $0 + 1 } ?? lo)
    }
    var df: [String: Int] = [:]
    for u in units {
      for stem in Set(tokens[u.tokenRange].filter { !$0.isStop }.map(\.stem)) { df[stem, default: 0] += 1 }
    }
    let n = Double(max(1, units.count))
    weights = tokens.map { t in
      // Numbers get said casually ("10 to 15 seconds"), so they count for less.
      t.isStop ? Self.stopWeight : min(t.isNumber ? 1.0 : 3.0, max(0.6, 0.3 + 0.6 * log(n / Double(df[t.stem] ?? 1))))
    }
  }

  // MARK: - Line parsing

  static func scriptBody(_ lines: [String]) -> Range<Int> {
    if let start = lines.firstIndex(where: { $0.hasPrefix("# ") && $0.lowercased().contains("the script") }) {
      let end = lines[(start + 1)...].firstIndex { $0.hasPrefix("# ") } ?? lines.count
      return (start + 1)..<end
    }
    let start = lines.firstIndex { $0.hasPrefix("## ") } ?? 0
    return start..<lines.count
  }

  static func stepHeading(_ line: String) -> (Int?, String)? {
    guard line.hasPrefix("## ") else { return nil }
    let rest = line.dropFirst(3).trimmingCharacters(in: .whitespaces)
    if let dot = rest.firstIndex(of: "."), let n = Int(rest[..<dot]) {
      return (n, rest[rest.index(after: dot)...].trimmingCharacters(in: .whitespaces))
    }
    return (nil, rest)
  }

  static func attribute(_ name: String, in tag: String) -> String? {
    guard let r = tag.range(of: "\(name)=\"") else { return nil }
    let rest = tag[r.upperBound...]
    guard let end = rest.firstIndex(of: "\"") else { return nil }
    return String(rest[..<end])
  }

  static func decodeEntities(_ s: String) -> String {
    s.replacingOccurrences(of: "&quot;", with: "\"").replacingOccurrences(of: "&amp;", with: "&")
      .replacingOccurrences(of: "&lt;", with: "<").replacingOccurrences(of: "&gt;", with: ">")
      .replacingOccurrences(of: "&#39;", with: "'")
  }

  /// A line to say, without markdown emphasis.
  static func plain(_ s: String) -> String {
    s.replacingOccurrences(of: "**", with: "").replacingOccurrences(of: "`", with: "")
  }

  // MARK: - Notes

  static func section(_ lines: [String], matching word: String) -> ArraySlice<String>? {
    guard let h = lines.firstIndex(where: { $0.hasPrefix("#") && $0.lowercased().contains(word) }) else { return nil }
    let end = lines[(h + 1)...].firstIndex { $0.hasPrefix("#") } ?? lines.count
    return lines[(h + 1)..<end]
  }

  static func parseCheckpoints(_ lines: [String], steps: [Step]) -> [Checkpoint] {
    guard let sec = section(lines, matching: "checkpoint") else { return [] }
    let re = try! NSRegularExpression(
      pattern: #"^\|\s*((?:Step\s+(\d+)|Close)[^|]*?)\s*\|\s*(\d+):(\d\d)\s*\|\s*(\d+):(\d\d)\s*\|"#,
      options: [.caseInsensitive])
    var out: [Checkpoint] = []
    for line in sec {
      let ns = line as NSString
      guard let m = re.firstMatch(in: line, range: NSRange(location: 0, length: ns.length)) else { continue }
      func g(_ i: Int) -> String? { m.range(at: i).location == NSNotFound ? nil : ns.substring(with: m.range(at: i)) }
      let stepIndex: Int?
      if let n = g(2).flatMap(Int.init) { stepIndex = steps.firstIndex { $0.number == n } } else { stepIndex = steps.indices.last }
      guard let si = stepIndex, let em = g(3).flatMap(Double.init), let es = g(4).flatMap(Double.init),
            let cm = g(5).flatMap(Double.init), let cs = g(6).flatMap(Double.init) else { continue }
      out.append(Checkpoint(step: si, label: g(1) ?? "", expected: em * 60 + es, cutAfter: cm * 60 + cs))
    }
    return out
  }

  static func parseLateCuts(_ lines: [String]) -> [String] {
    guard let sec = section(lines, matching: "running late") else { return [] }
    var out: [String] = []
    for raw in sec {
      let line = raw.trimmingCharacters(in: .whitespaces)
      if let dot = line.firstIndex(of: "."), let _ = Int(line[..<dot]), !raw.hasPrefix(" ") {
        out.append(line[line.index(after: dot)...].trimmingCharacters(in: .whitespaces))
      } else if !line.isEmpty, raw.hasPrefix(" "), !out.isEmpty {
        out[out.count - 1] += " " + line
      }
    }
    return out
  }
}
