import Foundation
import Testing
@testable import PrompterUI

/// Screenshot size: ⋯ → Larger/Smaller screenshots on iPhone and iPad, or pinching the screenshots.
/// It scales the share of the window the screenshot pane may take.
@MainActor
@Suite struct ScreenSize {
  let model: PrompterModel
  let range = PrompterModel.screenScaleRange

  init() throws {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent("screensize-\(UUID()).md")
    try "# The script\n\n## 1. Open\n\n> Hello there, everyone.\n".write(to: url, atomically: true, encoding: .utf8)
    model = PrompterModel(scriptURL: url)
    model.screenScale = 1
    model.scale = 1
  }

  @Test func largerAndSmallerStepByAQuarter() {
    model.perform(.largerScreens)
    #expect(abs(model.screenScale - 1.25) < 1e-6)
    model.perform(.smallerScreens)
    model.perform(.smallerScreens)
    #expect(abs(model.screenScale - 0.75) < 1e-6)
  }

  @Test func stepsStopAtTheLimits() {
    for _ in 0..<20 { model.perform(.largerScreens) }
    #expect(model.screenScale == range.upperBound)
    for _ in 0..<20 { model.perform(.smallerScreens) }
    #expect(model.screenScale == range.lowerBound)
  }

  @Test func pinchingTheScreenshotsScalesThemNotTheText() {
    model.pinchScreens(1.4, from: 1)
    #expect(abs(model.screenScale - 1.4) < 1e-6)
    #expect(model.scale == 1)
    model.pinchScreens(10, from: 1)
    #expect(model.screenScale == range.upperBound)
  }

  @Test func thePaneTakesAShareOfTheWindowThatGrowsWithTheSize() {
    #expect(abs(PaneLayout.bottomShare(1) - 0.42) < 1e-6)
    #expect(abs(PaneLayout.sideShare(1) - 0.34) < 1e-6)
    #expect(PaneLayout.bottomShare(range.upperBound) > PaneLayout.bottomShare(1))
    #expect(PaneLayout.bottomShare(range.upperBound) < 0.8)  // the script always keeps some room
    #expect(PaneLayout.sideShare(range.lowerBound) < PaneLayout.sideShare(1))
  }
}
