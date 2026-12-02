import Foundation

/// One word of a script line, normalised for matching, with where it sits in the line.
public struct Token: Sendable, Equatable {
  public let norm: String
  public let stem: String
  public let isStop: Bool
  /// Character offsets of the word in its line, `start..<end`.
  public let start: Int
  public let end: Int
  /// Soundex code for jargon (written with inner capitals or digits), "" otherwise: lets a misheard
  /// "Jason" still hint at "JSON" without letting "liter" pass for "later".
  public let sound: String
  public var isNumber: Bool { norm.first?.isNumber ?? false }
}

/// Turns script lines and recognised speech into comparable words. Both sides go through the
/// same functions, so "2,700" and "two thousand seven hundred"-as-"2700" or "Seven" and "7" meet.
public enum TextNorm {
  static let numberWords: [String: String] = [
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
    "seven": "7", "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12",
    "thirteen": "13", "fourteen": "14", "fifteen": "15", "sixteen": "16", "seventeen": "17",
    "eighteen": "18", "nineteen": "19", "twenty": "20", "thirty": "30", "forty": "40",
    "fifty": "50", "sixty": "60", "seventy": "70", "eighty": "80", "ninety": "90",
    "hundred": "100", "thousand": "1000",
  ]

  /// Dropped from what was heard before matching.
  public static let fillers: Set<String> = ["um", "uh", "uhm", "umm", "erm", "er", "hmm", "mm", "ah", "eh"]

  /// Words too common to say anything about where in the script the speaker is.
  public static let stopwords: Set<String> = [
    "a", "an", "the", "and", "or", "but", "so", "if", "then", "than", "of", "to", "in", "on", "at",
    "by", "for", "with", "from", "into", "onto", "about", "as", "up", "down", "out", "over", "under",
    "again", "also", "just", "very", "really", "too", "not", "no", "yes", "ok", "okay", "yeah",
    "i", "im", "ive", "ill", "id", "me", "my", "mine", "we", "were", "us", "our", "ours", "weve",
    "well", "you", "youre", "youll", "youve", "youd", "your", "yours", "he", "she", "it", "its",
    "itll", "they", "them", "their", "theyre", "this", "that", "thats", "these", "those", "there",
    "theres", "here", "heres", "what", "whats", "which", "who", "whom", "whose", "when", "where",
    "why", "how", "is", "are", "was", "be", "been", "being", "am", "do", "does", "did", "done",
    "dont", "doesnt", "didnt", "isnt", "arent", "wasnt", "have", "has", "had", "having", "can",
    "cant", "could", "will", "wont", "would", "should", "shall", "may", "might", "must", "let",
    "lets", "get", "got", "go", "going", "gonna", "want", "wanna", "like", "kind", "sort", "thing",
    "things", "1", "some", "any", "all", "each", "every", "more", "most", "other", "such", "only",
    "own", "same", "now", "right", "see", "look", "way", "much", "many", "lot", "bit", "little",
    "something", "anything", "everything", "actually", "basically", "maybe", "still", "even",
    "because", "while", "both", "either", "after", "before", "first", "next", "back", "through",
  ]

  /// Plurals that a suffix rule cannot undo.
  static let irregular: [String: String] = [
    "hypotheses": "hypothesis", "analyses": "analysis", "theses": "thesis", "data": "datum",
    "mice": "mouse", "children": "child",
  ]

  /// The words of `line`, normalised, with their character offsets.
  public static func tokens(_ line: String) -> [Token] {
    let chars = Array(line)
    var out: [Token] = []
    var i = 0
    func isWord(_ c: Character) -> Bool { c.isLetter || c.isNumber }
    while i < chars.count {
      guard isWord(chars[i]) else { i += 1; continue }
      let start = i
      var raw = ""
      while i < chars.count {
        let c = chars[i]
        if isWord(c) { raw.append(c); i += 1; continue }
        // Keep "I'm", "Alzheimer's" and "2,700" whole.
        if i > start, i + 1 < chars.count {
          let prev = chars[i - 1], next = chars[i + 1]
          if (c == "'" || c == "’") && prev.isLetter && next.isLetter { i += 1; continue }
          if c == "," && prev.isNumber && next.isNumber { i += 1; continue }
        }
        break
      }
      let norm = normalise(raw)
      let stop = stopwords.contains(norm)
      // Jargon (JSON, CREB, GluN3A): the words a recogniser replaces with sound-alikes.
      let jargon = raw.dropFirst().contains { $0.isUppercase || $0.isNumber }
      out.append(Token(norm: norm, stem: stem(norm), isStop: stop, start: start, end: i,
                       sound: jargon && !stop ? soundex(norm) : ""))
    }
    return out
  }

  /// Recognised speech as a list of normalised words, fillers dropped.
  public static func heardWords(_ text: String) -> [String] {
    tokens(text).map(\.norm).filter { !fillers.contains($0) }
  }

  static func normalise(_ raw: String) -> String {
    let w = raw.lowercased().replacingOccurrences(of: "β", with: "beta")
    return numberWords[w] ?? w
  }

  /// A light suffix-stripper: enough that "added" meets "add" and "triples" meets "triple".
  public static func stem(_ word: String) -> String {
    let w = irregular[word] ?? word
    guard w.count > 3, let f = w.first, f.isLetter else { return w }
    var s = w
    if s.hasSuffix("ies"), s.count > 4 {
      s = String(s.dropLast(3)) + "y"
    } else if s.hasSuffix("ing"), s.count > 5 {
      s = String(s.dropLast(3))
    } else if s.hasSuffix("ed"), s.count > 4 {
      s = String(s.dropLast(2))
    } else if s.hasSuffix("es"), s.count > 4, let p = s.dropLast(2).last, "sxzh".contains(p) {
      s = String(s.dropLast(2))
      if s.hasSuffix("s"), !s.hasSuffix("ss") { s = String(s.dropLast()) }
    } else if s.hasSuffix("s"), !s.hasSuffix("ss"), !s.hasSuffix("is"), !s.hasSuffix("us"), s.count > 3 {
      s = String(s.dropLast())
    }
    if s.hasSuffix("e"), s.count > 4 { s = String(s.dropLast()) }
    // "add"+"ed", "nest"+"ing", "stopp"+"ed": undouble a final consonant left by the suffix.
    if s.count > 3, let l = s.last, l == s.dropLast().last, !"aeiouls".contains(l) { s = String(s.dropLast()) }
    return s
  }

  /// American Soundex (first letter + three digits), or "" for words under four letters or with
  /// digits. Recognisers turn jargon into sound-alikes: JSON → "Jason", CREB → "crab", GRIN → "green".
  public static func soundex(_ word: String) -> String {
    let w = Array(word.lowercased())
    guard w.count >= 4, w.allSatisfy({ $0.isLetter && $0.isASCII }) else { return "" }
    func code(_ c: Character) -> Character? {
      switch c {
      case "b", "f", "p", "v": return "1"
      case "c", "g", "j", "k", "q", "s", "x", "z": return "2"
      case "d", "t": return "3"
      case "l": return "4"
      case "m", "n": return "5"
      case "r": return "6"
      case "h", "w": return nil
      default: return "0"
      }
    }
    // Unlike standard Soundex, the second letter is never merged into the first, so "JSON" and
    // "Jason" both come out J250.
    var out = String(w[0]).uppercased()
    var last: Character? = nil
    for c in w.dropFirst() {
      guard let d = code(c) else { continue }
      if d != last && d != "0" { out.append(d) }
      last = d
      if out.count == 4 { break }
    }
    return out.padding(toLength: 4, withPad: "0", startingAt: 0)
  }

  /// Near-misses from the recogniser: a dropped letter, a plural it misheard, a prefix.
  public static func fuzzy(_ a: String, _ b: String) -> Bool {
    let n = min(a.count, b.count)
    guard n >= 5 else { return false }
    if a.hasPrefix(b) || b.hasPrefix(a) { return abs(a.count - b.count) <= 3 }
    if n < 8, a.prefix(2) != b.prefix(2) { return false }
    let limit = n >= 8 ? 2 : 1
    return editDistance(Array(a), Array(b), limit: limit) <= limit
  }

  static func editDistance(_ a: [Character], _ b: [Character], limit: Int) -> Int {
    if abs(a.count - b.count) > limit { return limit + 1 }
    var prev = Array(0...b.count)
    var cur = prev
    for i in 1...max(1, a.count) where !a.isEmpty {
      cur[0] = i
      var rowMin = cur[0]
      for j in 1...max(1, b.count) where !b.isEmpty {
        cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] == b[j - 1] ? 0 : 1))
        rowMin = min(rowMin, cur[j])
      }
      if rowMin > limit { return limit + 1 }
      swap(&prev, &cur)
    }
    return a.isEmpty ? b.count : prev[b.count]
  }
}
