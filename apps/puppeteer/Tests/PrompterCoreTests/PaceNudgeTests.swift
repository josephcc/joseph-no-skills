import Testing
@testable import PrompterCore

/// The watch taps as the talk passes each clock checkpoint (the end of its step): three taps when
/// more than 30 s behind its time, one when more than 30 s ahead, none when on time.
@Suite struct PaceNudges {
  /// Step 1 should end at 1:30, step 3 at 2:55, step 5 at 3:50.
  let checkpoints = [
    Checkpoint(step: 1, label: "Step 2", expected: 90, cutAfter: 190),
    Checkpoint(step: 3, label: "Step 4", expected: 175, cutAfter: 275),
    Checkpoint(step: 5, label: "Step 6", expected: 230, cutAfter: 330),
  ]

  @Test func nothingUntilTheCheckpointsStepIsOverHoweverLate() {
    var n = PaceNudge()
    #expect(n.update(checkpoints: checkpoints, step: 0, elapsed: 60, running: true) == nil)
    #expect(n.update(checkpoints: checkpoints, step: 1, elapsed: 200, running: true) == nil)
  }

  @Test func behindWhenPassingACheckpointMoreThan30sLate() {
    var n = PaceNudge()
    #expect(n.update(checkpoints: checkpoints, step: 2, elapsed: 125, running: true) == .behind)
  }

  @Test func aheadWhenPassingACheckpointMoreThan30sEarly() {
    var n = PaceNudge()
    #expect(n.update(checkpoints: checkpoints, step: 2, elapsed: 55, running: true) == .ahead)
  }

  @Test func onTimeIsSilent() {
    var n = PaceNudge()
    #expect(n.update(checkpoints: checkpoints, step: 2, elapsed: 115, running: true) == nil)
    #expect(n.update(checkpoints: checkpoints, step: 2, elapsed: 65, running: true) == nil)
  }

  @Test func eachCheckpointNudgesOnce() {
    var n = PaceNudge()
    #expect(n.update(checkpoints: checkpoints, step: 2, elapsed: 130, running: true) == .behind)
    // Still in the same step and later still: the next say comes at the next checkpoint.
    #expect(n.update(checkpoints: checkpoints, step: 2, elapsed: 170, running: true) == nil)
    #expect(n.update(checkpoints: checkpoints, step: 3, elapsed: 200, running: true) == nil)
    #expect(n.update(checkpoints: checkpoints, step: 4, elapsed: 215, running: true) == .behind)
  }

  @Test func goingBackAndForwardAgainDoesNotRepeat() {
    var n = PaceNudge()
    #expect(n.update(checkpoints: checkpoints, step: 2, elapsed: 130, running: true) == .behind)
    #expect(n.update(checkpoints: checkpoints, step: 1, elapsed: 135, running: true) == nil)
    #expect(n.update(checkpoints: checkpoints, step: 2, elapsed: 140, running: true) == nil)
  }

  @Test func aJumpPastSeveralCheckpointsJudgesOnlyTheLastOne() {
    var n = PaceNudge()
    // 3:00 is 90 s behind step 1's time but on time for step 3's: on time.
    #expect(n.update(checkpoints: checkpoints, step: 4, elapsed: 180, running: true) == nil)
    #expect(n.update(checkpoints: checkpoints, step: 4, elapsed: 181, running: true) == nil)
  }

  @Test func checkpointsPassedWhileTheClockIsStoppedAreSkippedNotSavedForLater() {
    var n = PaceNudge()
    #expect(n.update(checkpoints: checkpoints, step: 2, elapsed: 130, running: false) == nil)
    #expect(n.update(checkpoints: checkpoints, step: 2, elapsed: 131, running: true) == nil)
  }

  @Test func resetStartsOver() {
    var n = PaceNudge()
    #expect(n.update(checkpoints: checkpoints, step: 2, elapsed: 130, running: true) == .behind)
    n.reset()
    #expect(n.update(checkpoints: checkpoints, step: 2, elapsed: 50, running: true) == .ahead)
  }

  @Test func tapsAreThreeForBehindAndOneForAhead() {
    #expect(PaceNudge.Kind.behind.taps == 3)
    #expect(PaceNudge.Kind.ahead.taps == 1)
  }
}
