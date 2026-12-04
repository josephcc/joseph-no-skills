import Foundation
import Testing
@testable import PrompterCore

/// The run clock behind the timer in the header. It counts only while the mic is listening:
/// stopping the mic freezes it, and listening again carries on rather than starting over.
@Suite struct RunClockTiming {
  let t0 = Date(timeIntervalSinceReferenceDate: 0)
  func at(_ s: TimeInterval) -> Date { t0.addingTimeInterval(s) }

  @Test func itDoesNotRunBeforeTheFirstListen() {
    let c = RunClock()
    #expect(c.elapsed(now: at(30)) == 0)
    #expect(!c.hasStarted)
    #expect(!c.isRunning)
  }

  @Test func listeningStartsIt() {
    var c = RunClock()
    c.start(now: at(0))
    #expect(c.isRunning)
    #expect(c.hasStarted)
    #expect(c.elapsed(now: at(10)) == 10)
  }

  @Test func stoppingTheMicFreezesTheClock() {
    var c = RunClock()
    c.start(now: at(0))
    c.pause(now: at(10))
    #expect(!c.isRunning)
    // A minute passes with the mic off and the clock does not move.
    #expect(c.elapsed(now: at(70)) == 10)
  }

  @Test func listeningAgainResumesRatherThanRestarting() {
    var c = RunClock()
    c.start(now: at(0))
    c.pause(now: at(10))
    c.start(now: at(70))          // 60 s off the mic, not counted
    #expect(c.elapsed(now: at(75)) == 15)
  }

  @Test func severalPausesAccumulate() {
    var c = RunClock()
    c.start(now: at(0))
    c.pause(now: at(10))
    c.start(now: at(100)); c.pause(now: at(105))
    c.start(now: at(200)); c.pause(now: at(207))
    #expect(c.elapsed(now: at(500)) == 22)
  }

  @Test func clockStaysPutWhileStillPaused() {
    var c = RunClock()
    c.start(now: at(0))
    c.pause(now: at(10))
    #expect(c.hasStarted)         // it HAS run, it just isn't running now
    #expect(c.elapsed(now: at(11)) == c.elapsed(now: at(999)))
  }

  @Test func startingWhileAlreadyRunningChangesNothing() {
    var c = RunClock()
    c.start(now: at(0))
    c.start(now: at(5))           // a stray start must not restart the segment
    #expect(c.elapsed(now: at(10)) == 10)
  }

  @Test func pausingWhileAlreadyPausedChangesNothing() {
    var c = RunClock()
    c.start(now: at(0))
    c.pause(now: at(10))
    c.pause(now: at(50))
    #expect(c.elapsed(now: at(99)) == 10)
  }

  @Test func resetZeroesIt() {
    var c = RunClock()
    c.start(now: at(0))
    c.pause(now: at(10))
    c.reset(now: at(20), running: false)
    #expect(!c.hasStarted)
    #expect(c.elapsed(now: at(80)) == 0)
  }

  @Test func resetWhileListeningStartsAgainAtOnce() {
    var c = RunClock()
    c.start(now: at(0))
    c.reset(now: at(20), running: true)
    #expect(c.isRunning)
    #expect(c.elapsed(now: at(25)) == 5)
  }
}
