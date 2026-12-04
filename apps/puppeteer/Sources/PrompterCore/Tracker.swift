import Foundation

public struct TrackerConfig: Sendable {
  /// How many of the most recent heard words are matched against the script.
  public var tail = 14
  /// How many lines past the current one it will look for the speaker.
  public var lookahead = 6
  /// After this many heard words with no match, it widens the search.
  public var lostAfter = 24
  public var lostLookahead = 30
  /// Evidence needed to move, by how many lines ahead the match is (0 = within the current line).
  public var thresholds: [Double] = [0.9, 1.8, 3.0, 4.0, 4.0, 5.5]
  /// Distinct content words that must match past the current place, by lines ahead as above:
  /// one rare word may move it a line, never further.
  public var minMatches: [Int] = [1, 1, 2, 2, 2, 3]
  /// A match may skip over unsaid content words of its line only if at least that many words were
  /// heard since the last move: you can't have said four words of a line in two. A paraphrase
  /// reaches a keyword after plenty of its own words; an aside straight after a line ("basically the
  /// evidence you've curated") doesn't. Applies from this many skipped words.
  public var skipNeedsWordsFrom = 2
  /// Evidence needed for a match beyond `lookahead`, once lost.
  public var lostThreshold = 6.0
  public var lostMinMatches = 3
  /// A move this many lines ahead or more is only taken once the next words carry the match further
  /// along the same place, within `confirmWithin` heard words.
  public var confirmFrom = 2
  public var confirmWithin = 8
  /// The match must end within this many of the latest heard words.
  public var maxTrailing = 5
  public var trailingPenalty = 0.15
  public var gapHeardContent = 0.3
  public var gapHeardStop = 0.1
  public var gapScriptContent = 0.2
  public var gapScriptStop = 0.05
  public var mismatch = 0.3
  public var fuzzy = 0.7
  /// A sound-alike match ("Jason" for "JSON") counts this much of the word's weight.
  public var phonetic = 0.5
  /// A line counts as said once this share of its content words (by weight) has been heard, in order...
  public var coverFraction = 0.35
  /// ...among this many most recent words...
  public var coverRecent = 24
  /// ...while it is within this many lines behind the current one.
  public var coverWindow = 12
  /// Record which heard words matched which script words on each move (for tuning).
  public var explain = false
  public init() {}
}

/// Follows a speaker through a script from the words they say.
///
/// Each update aligns the latest heard words against the next few lines (a local alignment where
/// rare words count for more than common ones, and extra or skipped words cost a little), and moves
/// forward only when the evidence is strong enough for how far ahead the match is. Ad-libs match
/// nothing, so the place holds; silence brings no words, so it holds too.
public struct Tracker: Sendable {
  public let script: Script
  public var config: TrackerConfig
  /// The last script token matched, or -1 before the first.
  public private(set) var position = -1
  /// True after many heard words with no match: the search is wider until the next match.
  public private(set) var lost = false
  public private(set) var lastScore = 0.0
  /// With `config.explain`: the matched pairs behind the last move, as "heard=script" words.
  public private(set) var lastExplanation = ""
  private var totalAtMove = 0
  private var lastTotal = 0
  /// `contentBefore[j]`: how many content words come before token `j`.
  private let contentBefore: [Int]
  /// A far match waiting for the next words to confirm it.
  private var pending: (j: Int, unit: Int, total: Int)? = nil
  /// Lines said (or passed by hand). A line passed by a jump without being said is "skipped".
  private var covered: [Bool]

  public init(script: Script, config: TrackerConfig = TrackerConfig()) {
    self.script = script
    self.config = config
    covered = Array(repeating: false, count: script.units.count)
    var prefix = [0]
    for t in script.tokens { prefix.append(prefix.last! + (t.isStop ? 0 : 1)) }
    contentBefore = prefix
  }

  // MARK: - What has been said

  public func isCovered(_ u: Int) -> Bool { covered.indices.contains(u) && covered[u] }

  /// Marks a line said or not said, from the checklist when you ask what you forgot.
  public mutating func setCovered(_ u: Int, _ said: Bool) {
    if covered.indices.contains(u) { covered[u] = said }
  }


  /// The step you're speaking in: of the last line said, so a step you've just finished stays
  /// "current" while you do the next step's actions, until you start speaking it.
  var speakingStep: Int {
    guard !script.units.isEmpty else { return 0 }
    return position >= 0 ? script.units[script.tokenUnit[position]].step : script.units[focusUnit].step
  }

  /// Lines of the step you're speaking in, before the current line, that you moved past unsaid.
  /// Earlier steps are behind you, so their unsaid lines aren't raised again.
  public var skipped: [Int] {
    guard !script.units.isEmpty else { return [] }
    let f = focusUnit, r = script.steps[speakingStep].units
    return (r.lowerBound..<min(f, r.upperBound)).filter { !covered[$0] }
  }

  /// The first line after the current one not yet said.
  public func nextUnsaid(after f: Int) -> Int? {
    (f + 1 < covered.count) ? (f + 1..<covered.count).first { !covered[$0] } : nil
  }

  /// Marks lines said when enough of their content words were heard recently *in their order*,
  /// matched against that line alone. A paraphrase that keeps the key words still counts, and a line
  /// said out of order is caught when you come back to it; but words a neighbouring line happens to
  /// share, scattered through what you said, don't add up to saying it.
  mutating func updateCoverage(_ heard: [String]) {
    guard !script.units.isEmpty else { return }
    let recent = heard.suffix(config.coverRecent).map(Heard.init)
    guard !recent.isEmpty else { return }
    let f = focusUnit
    for u in max(0, f - config.coverWindow)...f where !covered[u] {
      let r = script.units[u].tokenRange
      let contentCount = r.filter { !script.tokens[$0].isStop }.count
      if contentCount == 0 { covered[u] = u < f; continue }
      let total = r.reduce(0.0) { $0 + (script.tokens[$1].isStop ? 0 : script.weights[$1]) }
      let m = lineMatch(u, recent)
      if m.weight >= config.coverFraction * total, m.count >= min(2, contentCount) { covered[u] = true }
    }
  }

  /// The best in-order (local alignment) match of `heard` against line `u` alone: the content weight
  /// and number of content words on the matching path.
  func lineMatch(_ u: Int, _ heard: [Heard]) -> (weight: Double, count: Int) {
    let r = script.units[u].tokenRange
    let n = r.count, m = heard.count
    guard n > 0, m > 0 else { return (0, 0) }
    var prevV = [Double](repeating: 0, count: n + 1), curV = prevV
    var prevW = prevV, curW = prevV
    var prevC = [Int](repeating: 0, count: n + 1), curC = prevC
    var best = (v: 0.0, w: 0.0, c: 0)
    for i in 1...m {
      curV[0] = 0; curW[0] = 0; curC[0] = 0
      let h = heard[i - 1]
      let gapH = h.stop ? config.gapHeardStop : config.gapHeardContent
      for jj in 1...n {
        let j = r.lowerBound + jj - 1
        let tok = script.tokens[j]
        let s = similarity(h, tok, script.weights[j])
        let hit = s > 0 && !tok.isStop
        let diag = prevV[jj - 1] + s
        let up = prevV[jj] - gapH
        let left = curV[jj - 1] - (tok.isStop ? config.gapScriptStop : config.gapScriptContent)
        var v = 0.0, w = 0.0, c = 0
        if diag > v { v = diag; w = prevW[jj - 1] + (hit ? script.weights[j] : 0); c = prevC[jj - 1] + (hit ? 1 : 0) }
        if up > v { v = up; w = prevW[jj]; c = prevC[jj] }
        if left > v { v = left; w = curW[jj - 1]; c = curC[jj - 1] }
        curV[jj] = v; curW[jj] = w; curC[jj] = c
        if v > best.v { best = (v, w, c) }
      }
      swap(&prevV, &curV); swap(&prevW, &curW); swap(&prevC, &curC)
    }
    return (best.w, best.c)
  }

  /// The line to look at: the one being said, or the next one once only small words of it remain.
  public var focusUnit: Int {
    guard !script.units.isEmpty else { return 0 }
    guard position >= 0 else { return 0 }
    let u = script.tokenUnit[position]
    let rest = (position + 1)..<script.units[u].tokenRange.upperBound
    if rest.allSatisfy({ script.tokens[$0].isStop }) { return min(u + 1, script.units.count - 1) }
    return u
  }

  /// How many characters of a line's text have been said.
  public func saidPrefix(ofUnit u: Int) -> Int {
    guard u >= 0, u < script.units.count else { return 0 }
    let r = script.units[u].tokenRange
    if position >= r.upperBound { return script.units[u].text.count }
    if position < r.lowerBound { return 0 }
    return script.tokens[position].end
  }

  /// `heard`: recent normalised words (only the tail is used). `total`: how many words have been
  /// heard in all, so it can tell new words from ones it has already seen.
  @discardableResult
  public mutating func update(heard: [String], total: Int) -> Bool {
    let moved = align(heard: heard, total: total)
    updateCoverage(heard)
    return moved
  }

  private mutating func align(heard: [String], total: Int) -> Bool {
    lastTotal = total
    guard !script.tokens.isEmpty else { return false }
    let h = Array(heard.suffix(config.tail))
    guard !h.isEmpty else { return false }
    lost = total - totalAtMove > config.lostAfter
    let focus = focusUnit
    let ahead = lost ? config.lostLookahead : config.lookahead
    let lastUnit = min(script.units.count - 1, focus + ahead)
    // The alignment also covers what was already said, so the line being said keeps the credit for
    // its earlier words; only matches past `position` can move it.
    let from = max(0, position - 3 * config.tail)
    let to = script.units[lastUnit].tokenRange.upperBound
    guard position + 1 < to else { return false }

    let hs = h.map(Heard.init)
    let m = hs.count, n = to - from
    // Index into `h` of the first word heard since the last move.
    let firstNew = m - max(0, min(m, total - totalAtMove))
    // v: best local alignment score ending here. b: the part of it earned at or before `position`,
    // so v - b is the new evidence a move rests on.
    var prevV = [Double](repeating: 0, count: n + 1), curV = prevV
    var prevB = prevV, curB = prevV
    // c: content words matched past `position` along the alignment.
    var prevC = [Int](repeating: 0, count: n + 1), curC = prevC
    var best: (j: Int, value: Double, gain: Double, i: Int)? = nil
    // With `explain`: 0 stop, 1 diag, 2 up, 3 left, for a traceback of the chosen move.
    var dir = config.explain ? [[UInt8]](repeating: [UInt8](repeating: 0, count: n + 1), count: m + 1) : []
    for i in 1...m {
      curV[0] = 0; curB[0] = 0; curC[0] = 0
      let gapH = hs[i - 1].stop ? config.gapHeardStop : config.gapHeardContent
      let trailing = Double(m - i)
      let canEnd = m - i <= config.maxTrailing && i - 1 >= firstNew
      for jj in 1...n {
        let j = from + jj - 1
        let tok = script.tokens[j]
        let s = similarity(hs[i - 1], tok, script.weights[j])
        let gapS = tok.isStop ? config.gapScriptStop : config.gapScriptContent
        let diag = prevV[jj - 1] + s, up = prevV[jj] - gapH, left = curV[jj - 1] - gapS
        let hit = s > 0 && !tok.isStop && !tok.isNumber && j > position ? 1 : 0
        var v = 0.0, b = 0.0, c = 0, d0: UInt8 = 0
        if diag > v { v = diag; b = prevB[jj - 1]; c = prevC[jj - 1] + hit; d0 = 1 }
        if up > v { v = up; b = prevB[jj]; c = prevC[jj]; d0 = 2 }
        if left > v { v = left; b = curB[jj - 1]; c = curC[jj - 1]; d0 = 3 }
        if j <= position { b = v; c = 0 }
        curV[jj] = v; curB[jj] = b; curC[jj] = c
        if config.explain { dir[i][jj] = d0 }
        // A move ends on a content word: small words can't carry it into the next line.
        guard s > 0, !tok.isStop, canEnd, j > position else { continue }
        let value = diag - trailing * config.trailingPenalty
        let gain = diag - prevB[jj - 1] - trailing * config.trailingPenalty
        let matches = prevC[jj - 1] + hit
        let d = max(0, script.tokenUnit[j] - focus)
        let k = min(d, config.thresholds.count - 1)
        let far = d > config.lookahead
        let need = far ? config.lostThreshold : config.thresholds[k]
        let needMatches = far ? config.lostMinMatches : config.minMatches[min(d, config.minMatches.count - 1)]
        guard gain >= need, matches >= needMatches else { continue }
        // Unsaid content words this match would skip over within its own line, against the words
        // heard since the last move before the matched one.
        let lineStart = script.units[script.tokenUnit[j]].tokenRange.lowerBound
        let skipped = max(0, contentBefore[j + 1] - contentBefore[max(lineStart, position + 1)] - matches)
        if skipped >= config.skipNeedsWordsFrom, (i - 1) - firstNew < skipped { continue }
        if best.map({ value > $0.value + 1e-9 || (abs(value - $0.value) <= 1e-9 && j > $0.j) }) ?? true {
          best = (j, value, gain, i)
        }
      }
      swap(&prevV, &curV); swap(&prevB, &curB); swap(&prevC, &curC)
    }
    if let p = pending, total - p.total > config.confirmWithin { pending = nil }
    guard let b = best else { return false }
    if script.tokenUnit[b.j] - focus >= config.confirmFrom {
      let u = script.tokenUnit[b.j]
      guard let p = pending, b.j > p.j, u <= p.unit + 1, total > p.total else {
        if pending.map({ b.j <= $0.j }) != true { pending = (b.j, u, total) }
        return false
      }
    }
    pending = nil
    if config.explain {
      var pairs: [String] = []
      var i = b.i, jj = b.j - from + 1
      let last = script.tokens[b.j]
      pairs.append("\(h[i - 1])\(TextNorm.stem(h[i - 1]) == last.stem ? "=" : "~")\(last.norm)")
      i -= 1; jj -= 1
      while i > 0, jj > 0, dir[i][jj] != 0 {
        switch dir[i][jj] {
        case 1:
          let t = script.tokens[from + jj - 1]
          if h[i - 1] == t.norm || TextNorm.stem(h[i - 1]) == t.stem { pairs.append("\(h[i - 1])=\(t.norm)") }
          else { pairs.append("\(h[i - 1])~\(t.norm)") }
          i -= 1; jj -= 1
        case 2: pairs.append("+\(h[i - 1])"); i -= 1
        default: pairs.append("-\(script.tokens[from + jj - 1].norm)"); jj -= 1
        }
      }
      lastExplanation = pairs.reversed().joined(separator: " ")
    }
    position = b.j
    lastScore = b.gain
    totalAtMove = total
    lost = false
    return true
  }

  /// A heard word, prepared for matching.
  struct Heard {
    let stem: String
    let stop: Bool
    let sound: String
    let length: Int
    init(_ word: String) {
      stem = TextNorm.stem(word)
      stop = TextNorm.stopwords.contains(word)
      sound = stop ? "" : TextNorm.soundex(word)
      length = word.count
    }
  }

  func similarity(_ h: Heard, _ t: Token, _ w: Double) -> Double {
    if h.stem == t.stem { return w }
    guard !h.stop, !t.isStop else { return -config.mismatch }
    if TextNorm.fuzzy(h.stem, t.stem) { return config.fuzzy * w }
    if !h.sound.isEmpty, h.sound == t.sound, abs(h.length - t.norm.count) <= 2 { return config.phonetic * w }
    return -config.mismatch
  }

  // MARK: - Manual control

  /// Puts the speaker at the start of line `u`. Moving forward by hand marks the lines passed as done:
  /// that's a decision, not something to remind you of.
  public mutating func jump(toUnit u: Int) {
    guard !script.units.isEmpty else { return }
    let c = min(max(0, u), script.units.count - 1)
    let f = focusUnit
    if c > f { for i in f..<c { covered[i] = true } }
    position = script.units[c].tokenRange.lowerBound - 1
    totalAtMove = lastTotal
    lost = false
    pending = nil
  }

  public mutating func nextUnit() { jump(toUnit: min(focusUnit + 1, script.units.count - 1)) }
  public mutating func prevUnit() { jump(toUnit: focusUnit - 1) }

  public mutating func nextStep() {
    guard !script.units.isEmpty else { return }
    let s = script.units[focusUnit].step
    if let next = script.steps[(s + 1)...].first(where: { !$0.units.isEmpty }) { jump(toUnit: next.units.lowerBound) }
  }

  /// Back to the start of this step, or to the previous step if already at its start.
  public mutating func prevStep() {
    guard !script.units.isEmpty else { return }
    let f = focusUnit
    let s = script.units[f].step
    let start = script.steps[s].units.lowerBound
    if f > start || position >= script.units[start].tokenRange.lowerBound { jump(toUnit: start); return }
    if let prev = script.steps[..<s].last(where: { !$0.units.isEmpty }) { jump(toUnit: prev.units.lowerBound) }
  }

  public mutating func reset() {
    pending = nil
    covered = Array(repeating: false, count: script.units.count)
    position = -1
    totalAtMove = lastTotal
    lost = false
  }
}

public enum LineState: Sendable { case past, skipped, current, next, later }
public enum ActionState: Sendable { case done, now, next, later }

extension Tracker {
  /// `.past` is said (even if ahead, said out of order); `.skipped` is behind and not said; `.next`
  /// is the first line after the current one not yet said.
  public func lineState(_ unit: Int) -> LineState {
    let f = focusUnit
    if unit == f { return .current }
    if isCovered(unit) { return .past }
    if unit < f { return script.units[unit].step == speakingStep ? .skipped : .past }
    return unit == nextUnsaid(after: f) ? .next : .later
  }

  /// What an action is to the speaker now: `.now` when the line it comes before is up next and not
  /// yet started, `.next` when it comes straight after the line being said, `.done` once the line
  /// after it has started.
  public func actionState(_ item: Item) -> ActionState {
    let f = focusUnit
    guard let nu = item.nextUnit else {
      return script.units.isEmpty || f < script.units.count - 1 ? .later : .now
    }
    let started = saidPrefix(ofUnit: f) > 0
    if nu < f || (nu == f && started) { return .done }
    if nu == f { return .now }
    if nu == f + 1 { return .next }
    return .later
  }
}
