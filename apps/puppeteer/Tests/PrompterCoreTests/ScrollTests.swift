import Foundation
import Testing
@testable import PrompterCore

/// Where the script rolls to. Normally the line being said sits on the reading line, a third of
/// the way down. The case these cover is a long `▸` action block between that line and the next
/// one to say: left alone it fills the rest of the screen and the words to say next are below
/// the fold, which is no use to someone reading ahead.
@Suite struct ScriptScrolling {
  // A 1000pt-tall screen, a 40pt line, reading line at a third.
  let view = 1000.0

  @Test func theLineBeingSaidSitsOnTheReadingLine() {
    let y = scriptScrollTop(currentTop: 500, currentHeight: 40, progress: 0,
                            nextBottom: nil, viewport: view)
    #expect(y == 500 - 320)
  }

  @Test func theLineRollsThroughTheReadingLineAsYouSayIt() {
    let a = scriptScrollTop(currentTop: 500, currentHeight: 40, progress: 0,
                            nextBottom: nil, viewport: view)
    let b = scriptScrollTop(currentTop: 500, currentHeight: 40, progress: 1,
                            nextBottom: nil, viewport: view)
    #expect(b - a == 40)
  }

  @Test func aNextLineAlreadyOnScreenChangesNothing() {
    // Reading line puts the viewport at 180...1180; the next line ends well inside it.
    let plain = scriptScrollTop(currentTop: 500, currentHeight: 40, progress: 0,
                               nextBottom: nil, viewport: view)
    let withNext = scriptScrollTop(currentTop: 500, currentHeight: 40, progress: 0,
                                   nextBottom: 700, viewport: view)
    #expect(withNext == plain)
  }

  @Test func aTallActionBlockPullsTheNextLineIntoView() {
    // The next line to say ends at 1400 — past the bottom edge (1180) of the plain target.
    let y = scriptScrollTop(currentTop: 500, currentHeight: 40, progress: 0,
                            nextBottom: 1400, viewport: view)
    #expect(y + view >= 1400)
  }

  @Test func pullingUpNeverPushesTheLineBeingSaidOffTheTop() {
    // An action block so tall the next line cannot be reached without losing the current line.
    let y = scriptScrollTop(currentTop: 500, currentHeight: 40, progress: 0,
                            nextBottom: 9000, viewport: view)
    #expect(y <= 500)              // the line being said is still on screen
    #expect(500 - y >= 0)
  }

  @Test func itNeverScrollsAboveTheTopOfTheScript() {
    let y = scriptScrollTop(currentTop: 10, currentHeight: 40, progress: 0,
                            nextBottom: nil, viewport: view)
    #expect(y == 0)
  }

  @Test func itOnlyEverRollsForward() {
    // Pulling the next line in must not scroll backwards past the plain target.
    let plain = scriptScrollTop(currentTop: 500, currentHeight: 40, progress: 1,
                                nextBottom: nil, viewport: view)
    let pulled = scriptScrollTop(currentTop: 500, currentHeight: 40, progress: 1,
                                 nextBottom: 1400, viewport: view)
    #expect(pulled >= plain)
  }
}
