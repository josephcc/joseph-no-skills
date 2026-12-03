import Testing
@testable import PrompterCore

/// A swipe or scroll over the screenshots is one press of ↓ or ↑. Deltas follow the content:
/// negative when it moves up (a finger swiping up, scrolling down a page), which is the next line.
@Suite struct SwipeSteps {
  @Test func aShortMoveDoesNothing() {
    var swipe = SwipeStep(threshold: 24)
    swipe.begin()
    #expect(swipe.move(by: -10) == 0)
    #expect(swipe.move(by: -10) == 0)
  }

  @Test func swipingUpIsTheNextLineOncePerSwipe() {
    var swipe = SwipeStep(threshold: 24)
    swipe.begin()
    #expect(swipe.move(by: -15) == 0)
    #expect(swipe.move(by: -15) == 1)
    // However far the same swipe goes on, it was one press.
    #expect(swipe.move(by: -200) == 0)
    #expect(swipe.move(by: 400) == 0)
  }

  @Test func swipingDownIsThePreviousLine() {
    var swipe = SwipeStep(threshold: 24)
    swipe.begin()
    #expect(swipe.move(by: 30) == -1)
  }

  @Test func aWobbleCountsOnlyWhereItEndsUp() {
    var swipe = SwipeStep(threshold: 24)
    swipe.begin()
    #expect(swipe.move(by: -20) == 0)
    #expect(swipe.move(by: 15) == 0)
    #expect(swipe.move(by: -15) == 0)  // net -20
    #expect(swipe.move(by: -5) == 1)
  }

  @Test func eachSwipeIsAnotherPress() {
    var swipe = SwipeStep(threshold: 24)
    swipe.begin()
    #expect(swipe.move(by: -30) == 1)
    swipe.begin()
    #expect(swipe.move(by: -30) == 1)
    swipe.begin()
    #expect(swipe.move(by: 30) == -1)
  }

  @Test func aWheelNotchIsOnePress() {
    var swipe = SwipeStep(threshold: 24)
    #expect(swipe.notch(-0.1) == 1)
    #expect(swipe.notch(3) == -1)
    #expect(swipe.notch(0) == 0)
  }
}
