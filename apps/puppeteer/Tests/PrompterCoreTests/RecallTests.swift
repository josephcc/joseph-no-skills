import Foundation
import Testing
@testable import PrompterCore

@Suite struct AskingWhatWasForgotten {
  func fires(_ phrase: String) -> Bool {
    var r = RecallTrigger()
    let words = ["so", "that", "was", "the", "export"] + TextNorm.heardWords(phrase)
    var fired = false
    for i in 1...words.count where r.check(heard: Array(words.prefix(i)), total: i) { fired = true }
    return fired
  }

  @Test func theWaysYouMightAskAreRecognised() {
    #expect(fires("did I forget to cover anything"))
    #expect(fires("did I forget anything"))
    #expect(fires("have I forgotten anything"))
    #expect(fires("did I miss something"))
    #expect(fires("did I skip anything important"))
    #expect(fires("is there anything I missed"))
    #expect(fires("um did I forget to mention anything"))
  }

  @Test func askingAsWeWorksToo() {
    #expect(fires("did we miss anything"))
    #expect(fires("did we forget anything"))
    #expect(fires("have we forgotten anything"))
    #expect(fires("is there anything we missed"))
    #expect(!fires("we forgot the coffee"))
  }

  @Test func ordinaryTalkIsNot() {
    #expect(!fires("I forgot my coffee this morning"))
    #expect(!fires("did I mention the agent reads the papers"))
    #expect(!fires("you can skip anything you don't need"))
  }

  @Test func itFiresOncePerQuestionAndAgainLater() {
    var r = RecallTrigger()
    var words: [String] = []
    var count = 0
    func hear(_ text: String) {
      for w in TextNorm.heardWords(text) {
        words.append(w)
        if r.check(heard: words, total: words.count) { count += 1 }
        // A partial result often repeats the same words before the next one arrives.
        if r.check(heard: words, total: words.count) { count += 1 }
      }
    }
    hear("did I forget to cover anything")
    #expect(count == 1)
    hear("no I think we covered it all so let's move on to the next part of the demo")
    #expect(count == 1)
    hear("okay did I miss anything")
    #expect(count == 2)
  }
}

@Suite struct ForgottenLines {
  let s = fixtureScript()

  @Test func skippedLinesFromEarlierStepsAreStillRemembered() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say(s.units[2].text)
    sp.say(s.units[3].text)
    sp.say(s.units[4].text)
    #expect(sp.tracker.skipped.isEmpty, "no longer nagged in the script")
    #expect(sp.tracker.forgotten() == [1], "but still there when you ask")
  }

  @Test func waitFillerIsNotWorthRaising() {
    var sp = Speaker(s)
    sp.tracker.jump(toUnit: 5)
    sp.say(s.units[5].text)
    sp.say(s.units[8].text)
    #expect(!sp.tracker.isCovered(6) && !sp.tracker.isCovered(7))
    #expect(sp.tracker.forgotten().isEmpty)
  }

  @Test func linesPassedByHandAreNotForgotten() {
    var t = Tracker(script: s)
    t.nextStep()
    t.nextStep()
    #expect(t.forgotten().isEmpty)
  }

  @Test func theMostRecentComeFirstFillerLeftOut() {
    let md = """
    # The script
    ## 1. One
    > Okay.
    > Calcium overload drives mitochondrial apoptosis through calpain cleavage.
    > So, moving on.
    > Amyloid beta oligomers trigger receptor internalisation.
    > Here we go.
    """
    let sc = Script.parse(md, baseDir: nil)
    var t = Tracker(script: sc)
    t.jump(toUnit: 4)
    for u in 0..<4 { t.setCovered(u, false) }
    #expect(t.forgotten(limit: 2) == [1, 3], "Okay. and So, moving on. are filler")
    #expect(t.forgotten(limit: 1) == [3], "the one you skipped most recently")
  }

  @Test func checkingALineOffCountsItAsSaid() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say(s.units[2].text)
    sp.tracker.setCovered(1, true)
    #expect(sp.tracker.forgotten().isEmpty)
    #expect(sp.tracker.skipped.isEmpty)
    sp.tracker.setCovered(1, false)
    #expect(sp.tracker.forgotten() == [1])
  }
}
