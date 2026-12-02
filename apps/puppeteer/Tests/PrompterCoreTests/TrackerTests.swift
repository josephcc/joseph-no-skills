import Foundation
import Testing
@testable import PrompterCore

@Suite struct Following {
  let s = fixtureScript()

  @Test func startsOnTheFirstLine() {
    let t = Tracker(script: s)
    #expect(t.focusUnit == 0)
    #expect(t.position == -1)
  }

  @Test func readingTheScriptMovesLineByLineAndNeverBack() {
    var sp = Speaker(s)
    for (k, u) in s.units.enumerated() {
      sp.say(u.text)
      #expect(sp.focus == min(k + 1, s.units.count - 1), "after line \(k)")
    }
    #expect(zip(sp.focusLog, sp.focusLog.dropFirst()).allSatisfy { $0 <= $1 })
  }

  @Test func adLibsHoldThePlace() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say(s.units[1].text)
    #expect(sp.focus == 2)
    sp.say("you know honestly this took me a long time to figure out and I was really surprised by how well it works")
    #expect(sp.focus == 2)
  }

  @Test func paraphraseStillAdvances() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say("I want to show you what the system looks like in a short demo")
    #expect(sp.tracker.position >= s.units[1].tokenRange.lowerBound)
    sp.say("so step one is coming up with a query about some pathway")
    let u = s.tokenUnit[sp.tracker.position]
    #expect(u == 2)
    sp.say(s.units[3].text)
    #expect(sp.focus >= 3)
  }

  @Test func skippingALineIsFollowed() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say(s.units[2].text)
    #expect(s.tokenUnit[sp.tracker.position] == 2)
  }

  @Test func commonWordsDoNotPullItFarAhead() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say("the agent the triples the agent")
    #expect(sp.focus <= 2)
  }

  @Test func oneWordFromTheEndOfTheLineDoesNotFinishIt() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say(s.units[1].text)
    #expect(sp.focus == 2)
    // "query" is near the end of line 2; an aside that mentions it hasn't said the line.
    sp.say("honestly it's all about the query you know")
    #expect(sp.focus == 2)
    #expect(sp.tracker.saidPrefix(ofUnit: 2) == 0)
    // Saying the line itself still moves through it.
    sp.say("so the first step of using the system")
    #expect(sp.tracker.saidPrefix(ofUnit: 2) > 0)
  }

  @Test func repeatingALineDoesNotMoveIt() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say(s.units[1].text)
    sp.say(s.units[1].text)
    #expect(sp.focus == 2)
  }

  @Test func noNewWordsMeansNoMove() {
    var sp = Speaker(s)
    sp.say("hi I'm Joseph I'm here to show you")
    let p = sp.tracker.position
    for _ in 0..<5 { sp.tracker.update(heard: sp.heard, total: sp.heard.count) }
    #expect(sp.tracker.position == p)
  }

  @Test func afterLongOffScriptTalkItSearchesFurther() {
    let ending = s.units[9].text + " " + s.units[10].text
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say(ending)
    #expect(sp.focus <= 2, "a far jump needs a long stretch with no match first")
    sp.say("you know honestly this took me a long time to figure out and I was really surprised by how well it works for people in the lab")
    let lostBefore = sp.tracker.lost
    #expect(lostBefore)
    sp.say(ending)
    #expect(sp.focus >= 9)
    let lostAfter = sp.tracker.lost
    #expect(!lostAfter)
  }

  @Test func manualControls() {
    var t = Tracker(script: s)
    t.nextUnit()
    #expect(t.focusUnit == 1)
    t.nextStep()
    #expect(t.focusUnit == 3)
    t.nextStep()
    #expect(t.focusUnit == 5)
    t.prevStep()
    #expect(t.focusUnit == 3)
    t.nextUnit()
    t.prevStep()
    #expect(t.focusUnit == 3, "the first press goes back to the start of the step")
    t.prevUnit()
    #expect(t.focusUnit == 2)
    t.jump(toUnit: 10)
    #expect(t.focusUnit == 10)
    t.nextUnit()
    #expect(t.focusUnit == 10)
    t.reset()
    #expect(t.focusUnit == 0 && t.position == -1)
  }

  @Test func trackingContinuesFromAManualJump() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.tracker.jump(toUnit: 5)
    sp.say(s.units[5].text)
    sp.say(s.units[6].text)
    #expect(sp.focus == 7)
  }

  @Test func misheardJargonStillCountsALittle() throws {
    let md = """
    # The script
    ## 1. Export
    > You can export as JSON, to keep working with it in your own tools.
    > Or you can export as a PDF.
    """
    let sc = Script.parse(md, baseDir: nil)
    let t = Tracker(script: sc)
    let json = try #require(sc.tokens.firstIndex { $0.norm == "json" })
    let heard = Tracker.Heard("jason")
    let s = t.similarity(heard, sc.tokens[json], sc.weights[json])
    #expect(s > 0 && s < sc.weights[json])
    var sp = Speaker(sc)
    sp.say("you can export it in Jason to keep working with it")
    #expect(sp.tracker.position >= json)
  }

  @Test func spokenWordsInTheFocusLineAreCounted() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say("I'm here to show you")
    #expect(sp.focus == 1)
    let said = sp.tracker.saidPrefix(ofUnit: 1)
    #expect(said > 0 && said < s.units[1].text.count)
    // Small words alone ("you") don't move the highlight; the last content word does.
    #expect(s.units[1].text.prefix(said).hasSuffix("show"))
  }
}

@Suite struct Cues {
  let s = fixtureScript()
  var actions: [Item] { s.items.filter { $0.kind == .action } }

  @Test func theFirstActionIsDueBeforeAnythingIsSaid() {
    let t = Tracker(script: s)
    #expect(t.actionState(actions[0]) == .now)
    #expect(t.actionState(actions[1]) == .later)
  }

  @Test func anActionIsDoneOnceTheLineAfterItStarts() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    #expect(sp.tracker.actionState(actions[0]) == .done)
  }

  @Test func theActionAfterTheCurrentLineIsNextThenNow() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say(s.units[1].text)
    sp.say("So the first step of using the system")
    #expect(sp.focus == 2)
    #expect(sp.tracker.actionState(actions[1]) == .next, "comes right after the line being said")
    sp.say("is to come up with a query about a pathway")
    #expect(sp.focus == 3)
    #expect(sp.tracker.actionState(actions[1]) == .now, "the line before it is finished")
    sp.say("This is one of our bigger graphs")
    #expect(sp.tracker.actionState(actions[1]) == .done)
  }

  @Test func severalActionsBeforeOneLineAreAllDueTogether() {
    var t = Tracker(script: s)
    t.jump(toUnit: 4)
    #expect(t.actionState(actions[2]) == .next)
    #expect(t.actionState(actions[3]) == .next)
    t.jump(toUnit: 5)
    #expect(t.actionState(actions[2]) == .now)
    #expect(t.actionState(actions[3]) == .now)
  }

  @Test func linesArePastCurrentNextOrLater() {
    var t = Tracker(script: s)
    t.jump(toUnit: 4)
    #expect([3, 4, 5, 6].map(t.lineState) == [.past, .current, .next, .later])
  }
}

@Suite struct Coverage {
  let s = fixtureScript()

  @Test func readingInOrderCoversEveryLine() {
    var sp = Speaker(s)
    for u in s.units { sp.say(u.text) }
    #expect(s.units.indices.allSatisfy { sp.tracker.isCovered($0) })
  }

  @Test func aLineJumpedOverIsSkippedNotPast() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say(s.units[2].text)
    #expect(sp.tracker.lineState(0) == .past)
    #expect(sp.tracker.lineState(1) == .skipped)
    #expect(sp.tracker.skipped == [1])
  }

  @Test func goingBackToASkippedLineCoversItWithoutMovingBack() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say(s.units[2].text)
    let focus = sp.focus
    sp.say(s.units[1].text)
    #expect(sp.tracker.isCovered(1))
    #expect(sp.tracker.skipped.isEmpty)
    #expect(sp.focus == focus, "carries on from where you'd got to")
    sp.say(s.units[3].text)
    #expect(sp.focus >= 3)
  }

  @Test func aParaphraseCountsAsSaid() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say("I want to show you what the system looks like in a short demo")
    sp.say(s.units[2].text)
    #expect(sp.tracker.isCovered(1))
  }

  @Test func adLibsDoNotCoverTheLinesAhead() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say("the agent the triples the agent the demo")
    #expect(!(2..<s.units.count).contains { sp.tracker.isCovered($0) })
  }

  @Test func nextIsTheFirstLineNotYetSaid() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say(s.units[1].text)
    sp.say(s.units[2].text)
    sp.tracker.jump(toUnit: 1)
    #expect(sp.tracker.lineState(1) == .current)
    #expect(sp.tracker.lineState(2) == .past, "already said, though it's ahead")
    #expect(sp.tracker.lineState(3) == .next)
  }

  @Test func restartForgetsWhatWasSaid() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.tracker.reset()
    #expect(!sp.tracker.isCovered(0))
  }
}

@Suite struct SkippedOnlyInTheCurrentStep {
  let s = fixtureScript()

  @Test func onceInTheNextStepEarlierSkipsStopNagging() {
    var sp = Speaker(s)
    sp.say(s.units[0].text)
    sp.say(s.units[2].text)
    #expect(sp.tracker.skipped == [1])
    sp.say(s.units[3].text)
    sp.say(s.units[4].text)
    #expect(sp.tracker.skipped.isEmpty)
    #expect(sp.tracker.lineState(1) == .past)
    #expect(!sp.tracker.isCovered(1), "still recorded as not said")
  }
}
