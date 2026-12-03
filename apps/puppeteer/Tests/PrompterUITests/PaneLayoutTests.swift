import CoreGraphics
import Testing
@testable import PrompterUI

/// The screenshot pane is exactly as tall as its screenshots and captions, so no space is left
/// empty under them: as wide as the pane, unless that would pass the height it may take.
@Suite struct PaneLayoutSizes {
  let fixedPerScreen: CGFloat = PaneLayout.spacing + PaneLayout.gap + 30  // spacing, gap, caption
  let fixedOnce: CGFloat = 2 * PaneLayout.padding + 20  // padding and label

  @Test func oneScreenFillsTheWidthAndThePaneEndsUnderIt() {
    let p = PaneLayout(count: 1, width: 378, maxHeight: 450, scale: 1)
    #expect(abs(p.imageHeight - (378 - 2 * PaneLayout.padding) / PaneLayout.aspect) < 0.01)
    #expect(abs(p.height - (fixedOnce + fixedPerScreen + p.imageHeight)) < 0.01)
    #expect(p.height < 450)
  }

  @Test func twoScreensShrinkToFitTheHeightAllowed() {
    let p = PaneLayout(count: 2, width: 378, maxHeight: 300, scale: 1)
    #expect(abs(p.height - 300) < 0.01)
    #expect(p.imageHeight < (378 - 2 * PaneLayout.padding) / PaneLayout.aspect)
  }

  @Test func largerTextLeavesLessForTheScreens() {
    let normal = PaneLayout(count: 2, width: 378, maxHeight: 300, scale: 1)
    let large = PaneLayout(count: 2, width: 378, maxHeight: 300, scale: 1.5)
    #expect(large.imageHeight < normal.imageHeight)
    #expect(abs(large.height - 300) < 0.01)
  }
}
