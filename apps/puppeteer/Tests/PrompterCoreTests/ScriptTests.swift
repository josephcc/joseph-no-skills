import Foundation
import Testing
@testable import PrompterCore

@Suite struct ScriptParsing {
  let s = fixtureScript()

  @Test func stepsAreNumberedAndTitled() {
    #expect(s.steps.map(\.number) == [1, 2, 3, 4])
    #expect(s.steps[2].title == "Build the canvas from two themes")
  }

  @Test func eachQuotedLineIsOneUnit() {
    #expect(s.units.count == 11)
    #expect(s.units[0].text == "Hi, I'm Joseph.")
    #expect(s.units[4].text == "The agent read about 2,700 papers, and extracted about 2,000 concepts.")
    #expect(s.units.map(\.step) == [0, 0, 0, 1, 1, 2, 2, 2, 2, 2, 3])
    #expect(s.steps[2].units == 5..<10)
  }

  @Test func itemsKeepScriptOrder() {
    let kinds = s.items.prefix(8).map(\.kind)
    #expect(kinds == [.step, .image, .note, .action, .say, .say, .say, .step])
  }

  @Test func paragraphsAndWaitBlocksAreMarked() {
    let says = s.items.filter { $0.kind == .say }
    #expect(says.map(\.paragraphStart) == [true, false, true, true, false, true, true, false, true, false, true])
    #expect(says.map(\.duringWait) == [false, false, false, false, false, false, true, true, false, false, false])
  }

  @Test func actionsKnowTheLineThatFollowsThem() {
    let actions = s.items.filter { $0.kind == .action }
    #expect(actions.count == 5)
    #expect(actions[3].text == "**Paste**, don't type: `Help me build out my canvas`")
    #expect(actions.map(\.nextUnit) == [0, 3, 5, 5, 8])
  }

  @Test func imagesResolveAgainstTheScriptFolder() {
    let img = s.items.first { $0.kind == .image }
    #expect(img?.imagePath == "/tmp/demo/snaps/one.jpg")
    #expect(img?.text == "Video 0:04.0: the empty canvas \"start\"")
  }

  @Test func waitLabelAndNotesAreKept() {
    #expect(s.items.contains { $0.kind == .wait && $0.text == "Wait line (about 20 s in practice 1)" })
    #expect(s.items.contains { $0.kind == .note && $0.text == "Open: <https://example.com/?job=one>" })
    #expect(!s.items.contains { $0.text.contains("Intro text") })
    #expect(!s.items.contains { $0.text.contains("Don't add material") })
  }

  @Test func checkpointsComeFromTheTable() {
    #expect(s.checkpoints == [
      Checkpoint(step: 1, label: "Step 2, the summary", expected: 60, cutAfter: 120),
      Checkpoint(step: 3, label: "Close", expected: 180, cutAfter: 270),
    ])
  }

  @Test func lateCutsJoinContinuationLines() {
    #expect(s.lateCuts.count == 2)
    #expect(s.lateCuts[1] == "If the agent is slow in steps 2 to 3, stop waiting and jump to step 4.")
  }

  @Test func tokensCoverEveryUnit() {
    #expect(s.tokens.count == s.tokenUnit.count)
    #expect(s.units.allSatisfy { !$0.tokenRange.isEmpty })
    #expect(s.units[10].tokenRange.upperBound == s.tokens.count)
  }

  @Test func rareWordsWeighMoreThanCommonOnes() throws {
    let r = s.units[5].tokenRange
    let w = Dictionary(r.map { (s.tokens[$0].norm, s.weights[$0]) }, uniquingKeysWith: { a, _ in a })
    let mito = try #require(w["mitochondria"]), the = try #require(w["to"])
    #expect(mito > 1.5)
    #expect(the < 0.5)
    let agent = try #require(s.units[6].tokenRange.map { s.tokens[$0] }.firstIndex { $0.norm == "agent" })
    #expect(s.weights[s.units[6].tokenRange.lowerBound + agent] < mito)
  }

  @Test func parsesTheRealScriptIfPresent() throws {
    let url = URL(fileURLWithPath: "/Users/josephc/git/s2/science-kg/plan/presentations/demos/script-v2.md")
    guard let md = try? String(contentsOf: url, encoding: .utf8) else { return }
    let real = Script.parse(md, baseDir: url.deletingLastPathComponent())
    // 17 steps since Local Agent (the old step 17) was cut on 3 Dec and the close renumbered.
    #expect(real.steps.count == 17)
    #expect(real.steps.map(\.number) == Array(1...17))
    #expect(real.units.count > 80)
    #expect(real.checkpoints.count == 9)
    #expect(real.checkpoints.last?.step == 16)   // "Close" resolves to the last step's index
    #expect(real.lateCuts.count == 5)
    #expect(real.items.filter { $0.kind == .action }.count > 25)
  }
}

@Suite struct Normalising {
  @Test func wordsAreLowercasedWithoutPunctuation() {
    #expect(TextNorm.heardWords("Hi, I'm Joseph.") == ["hi", "im", "joseph"])
  }

  @Test func numbersMatchWhetherWrittenOrSpoken() {
    #expect(TextNorm.heardWords("about 2,700 papers") == ["about", "2700", "papers"])
    #expect(TextNorm.heardWords("Seven hypotheses, three to five themes") == ["7", "hypotheses", "3", "to", "5", "themes"])
  }

  @Test func symbolsAndHyphens() {
    #expect(TextNorm.heardWords("amyloid-β") == ["amyloid", "beta"])
    #expect(TextNorm.heardWords("Command-F") == ["command", "f"])
    #expect(TextNorm.heardWords("GluN3A-containing") == ["glun3a", "containing"])
  }

  @Test func fillersAreDropped() {
    #expect(TextNorm.heardWords("um so uh the canvas") == ["so", "the", "canvas"])
  }

  @Test func tokensRememberWhereTheyAreInTheLine() {
    let line = "Hi, I'm Joseph."
    let t = TextNorm.tokens(line)
    let chars = Array(line)
    #expect(t.map { String(chars[$0.start..<$0.end]) } == ["Hi", "I'm", "Joseph"])
  }

  @Test func stemsMatchAcrossWordForms() {
    #expect(TextNorm.stem("added") == TextNorm.stem("add"))
    #expect(TextNorm.stem("building") == TextNorm.stem("build"))
    #expect(TextNorm.stem("nested") == TextNorm.stem("nesting"))
    #expect(TextNorm.stem("hypotheses") == TextNorm.stem("hypothesis"))
    #expect(TextNorm.stem("canvases") == TextNorm.stem("canvas"))
    #expect(TextNorm.stem("triples") == TextNorm.stem("triple"))
  }

  @Test func soundAlikesShareACode() {
    #expect(TextNorm.soundex("jason") == TextNorm.soundex("json"))
    #expect(TextNorm.soundex("crab") == TextNorm.soundex("creb"))
    #expect(TextNorm.soundex("green") == TextNorm.soundex("grin"))
    #expect(TextNorm.soundex("campus") == TextNorm.soundex("canvas"))
    #expect(TextNorm.soundex("canvas") != TextNorm.soundex("graph"))
    #expect(TextNorm.soundex("glun3a") == "", "words with digits have no sound code")
  }

  @Test func onlyJargonCarriesASoundCode() {
    let t = TextNorm.tokens("Export as JSON or check CREB later")
    #expect(t.filter { !$0.sound.isEmpty }.map(\.norm) == ["json", "creb"])
  }

  @Test func nearMissesAreFuzzyMatches() {
    #expect(TextNorm.fuzzy("mitochondria", "mitochondrial"))
    #expect(TextNorm.fuzzy("excitotoxicity", "excitotoxicty"))
    #expect(!TextNorm.fuzzy("canvas", "campus"))
    #expect(!TextNorm.fuzzy("add", "and"))
    #expect(!TextNorm.fuzzy("liter", "later"), "short words that differ early are different words")
  }
}

@Suite struct Pacing {
  let s = fixtureScript()

  @Test func expectedTimeFollowsTheCheckpoints() throws {
    let pace = try #require(Pace(script: s))
    let endOfStep2 = s.units[4].tokenRange.upperBound - 1
    #expect(pace.expected(atToken: -1) == 0)
    #expect(abs(pace.expected(atToken: endOfStep2) - 60) < 0.001)
    #expect(abs(pace.expected(atToken: s.tokens.count - 1) - 180) < 0.001)
    let mid = pace.expected(atToken: s.units[7].tokenRange.lowerBound)
    #expect(mid > 60 && mid < 180)
  }

  @Test func projectedFinishCarriesTheCurrentLateness() throws {
    let pace = try #require(Pace(script: s))
    let endOfStep2 = s.units[4].tokenRange.upperBound - 1
    #expect(abs(pace.projectedFinish(elapsed: 90, position: endOfStep2) - 210) < 0.001)
    #expect(pace.level(projected: 200) == .onTime)
    #expect(pace.level(projected: 250) == .tight)
    #expect(pace.level(projected: 280) == .over)
  }

  @Test func suggestsTheFirstCutStillAhead() throws {
    let pace = try #require(Pace(script: s))
    #expect(pace.suggestedCut(currentStep: 1)?.hasPrefix("Skip step 3") == true)
    #expect(pace.suggestedCut(currentStep: 3) == nil)
  }

  @Test func nextCheckpointIsTheFirstNotYetPassed() throws {
    let pace = try #require(Pace(script: s))
    #expect(pace.nextCheckpoint(currentStep: 0)?.label == "Step 2, the summary")
    #expect(pace.nextCheckpoint(currentStep: 2)?.label == "Close")
  }
}

@Suite struct HeardWords {
  @Test func partialResultsReplaceEachOther() {
    var b = HeardBuffer()
    b.update(text: "hi I am", isFinal: false)
    b.update(text: "hi I'm Joseph", isFinal: false)
    #expect(b.tail(10) == ["hi", "im", "joseph"])
    #expect(b.total == 3)
  }

  @Test func aTranscriptThatStartsOverKeepsTheOldWords() {
    // Apple's on-device recogniser starts a fresh transcript after a pause, with no final result.
    var b = HeardBuffer()
    b.update(text: "then the agent generates hypotheses grounded in this evidence on your canvas", isFinal: false)
    b.update(text: "Step", isFinal: false)
    b.update(text: "Step two your graphs", isFinal: false)
    #expect(b.tail(6) == ["your", "canvas", "step", "2", "your", "graphs"])
    #expect(b.total == 12 + 4)
  }

  @Test func revisionsAreNotMistakenForAFreshStart() {
    var b = HeardBuffer()
    b.update(text: "hi I am Joseph so we", isFinal: false)
    b.update(text: "hi I'm Joseph so we heard", isFinal: false)
    #expect(b.total == 6)
  }

  @Test func finishedTasksAreKeptAcrossRestarts() {
    var b = HeardBuffer()
    b.update(text: "hi I'm Joseph", isFinal: true)
    b.update(text: "so we heard", isFinal: false)
    #expect(b.tail(4) == ["joseph", "so", "we", "heard"])
    #expect(b.total == 6)
    b.finishTask()
    b.update(text: "a lot", isFinal: false)
    #expect(b.total == 8)
  }
}
