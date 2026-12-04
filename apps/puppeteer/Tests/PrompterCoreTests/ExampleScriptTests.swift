import Foundation
import Testing
@testable import PrompterCore

/// The shipped example script, parsed. It is the app's default script and the worked example for
/// the `puppeteer-script` skill, so what it parses to is pinned here: an edit that changes its
/// shape should be a deliberate one.
@Suite struct TheExampleScript {
  let s = Example.script

  @Test func hasSixStepsNumberedInOrder() {
    #expect(s.steps.count == 6)
    #expect(s.steps.map(\.number) == Array(1...6))
    #expect(s.steps.first?.title == "Open")
    #expect(s.steps.last?.title == "Close")
  }

  @Test func everyQuotedLineIsALineToSay() {
    #expect(s.units.count == 18)
    #expect(s.steps.map { $0.units.count } == [3, 3, 3, 4, 3, 2])
    // Nothing above "# The script" is in it: the preamble's bullets are not lines to say.
    #expect(!s.units.contains { $0.text.contains("Quoted lines are what you say") })
  }

  @Test func theWaitBlockIsTheOnlyFiller() {
    let waiting = s.units.filter { s.items[$0.item].duringWait }
    #expect(waiting.count == 3)
    #expect(waiting.allSatisfy { s.steps[$0.step].number == 4 })
    #expect(s.items.contains { $0.kind == .wait })
  }

  @Test func aBlankQuoteStartsAParagraph() {
    let starts = s.units.filter { s.items[$0.item].paragraphStart }.map(\.index)
    // The first line of each step, and each line after a bare ">".
    #expect(starts.contains(0))
    #expect(starts.count == 11)
  }

  @Test func actionsAndNotesAreNotSaid() {
    #expect(s.items.filter { $0.kind == .action }.count == 6)
    #expect(s.items.filter { $0.kind == .note }.count == 1)
    #expect(s.items.first { $0.kind == .note }?.text.hasPrefix("The app reloads") == true)
  }

  @Test func theScreenshotResolvesToAFileThatIsThere() throws {
    let images = s.items.filter { $0.kind == .image }
    #expect(images.count == 1)
    let img = try #require(images.first)
    #expect(img.text == "The Puppeteer icon: a marionette in a speech bubble")
    let path = try #require(img.imagePath)
    #expect(FileManager.default.fileExists(atPath: path), "missing screenshot: \(path)")
  }

  @Test func theClockCheckpointsComeOutOfTheNotes() throws {
    #expect(s.checkpoints.count == 4)
    let first = try #require(s.checkpoints.first)
    #expect(first.step == 1)  // "Step 2, …" is the second step
    #expect(first.expected == 70)
    #expect(first.cutAfter == 95)
    #expect(s.checkpoints.last?.step == 5)  // "Close" is the last step
    #expect(s.checkpoints.last?.expected == 195)
  }

  @Test func theRunningLateCutsComeOutOfTheNotes() throws {
    #expect(s.lateCuts.count == 3)
    // A cut that wraps onto an indented line is one cut, not two.
    #expect(try #require(s.lateCuts.last).hasSuffix("go to step 5."))
    #expect(try #require(s.lateCuts.first).hasPrefix("In step 3"))
  }

  @Test func rareWordsWeighMoreThanCommonOnes() throws {
    let marionette = try #require(weight(of: "teleprompter"))
    let the = try #require(weight(of: "the"))
    #expect(marionette > the * 2)
  }

  private func weight(of word: String) -> Double? {
    s.tokens.indices.first { s.tokens[$0].norm == word }.map { s.weights[$0] }
  }
}

/// The same checks that hold for *any* script, run against yours when `PUPPETEER_SCRIPT` points at
/// one. This is the cheapest way to find out whether a script you just wrote parses the way you
/// meant: `PUPPETEER_SCRIPT=~/talks/keynote.md swift test`.
@Suite(.enabled(if: YourScript.isPresent)) struct YourOwnScript {
  let s = YourScript.script ?? Script()

  @Test func parsesIntoStepsAndLinesToSay() {
    #expect(!s.steps.isEmpty)
    #expect(!s.units.isEmpty)
    #expect(s.steps.map(\.number) == Array(1...s.steps.count), "steps aren't numbered 1…n")
  }

  @Test func everyCheckpointNamesARealStepAndLeavesRoomToCut() {
    for c in s.checkpoints {
      #expect(s.steps.indices.contains(c.step), "checkpoint \"\(c.label)\" has no step")
      #expect(c.cutAfter > c.expected, "checkpoint \"\(c.label)\" cuts before it is due")
    }
    #expect(s.checkpoints.map(\.expected) == s.checkpoints.map(\.expected).sorted(), "checkpoints go backwards")
  }

  @Test func everyScreenshotIsThere() {
    for item in s.items where item.kind == .image {
      let path = item.imagePath ?? ""
      #expect(FileManager.default.fileExists(atPath: path), "missing screenshot: \(path)")
    }
  }
}
