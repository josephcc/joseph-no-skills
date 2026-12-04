import Foundation
import Testing
@testable import PrompterUI

/// Text size: the Mac's ⌃⌥= / ⌃⌥− and menu, the iPhone/iPad ⋯ menu, and pinching on either.
@MainActor
@Suite struct TextSize {
  let model: PrompterModel
  let range = PrompterModel.scaleRange

  init() throws {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent("textsize-\(UUID()).md")
    try "# The script\n\n## 1. Open\n\n> Hello there, everyone.\n".write(to: url, atomically: true, encoding: .utf8)
    model = PrompterModel(scriptURL: url)
    model.scale = 1
  }

  @Test func largerAndSmallerStepByATenth() {
    model.perform(.larger)
    #expect(abs(model.scale - 1.1) < 1e-6)
    model.perform(.smaller)
    model.perform(.smaller)
    #expect(abs(model.scale - 0.9) < 1e-6)
  }

  @Test func stepsStopAtTheLimits() {
    for _ in 0..<40 { model.perform(.larger) }
    #expect(model.scale == range.upperBound)
    for _ in 0..<40 { model.perform(.smaller) }
    #expect(model.scale == range.lowerBound)
  }

  @Test func pinchScalesFromTheSizeItStartedAt() {
    model.pinch(1.5, from: 1.2)
    #expect(abs(model.scale - 1.8) < 1e-6)
    // The same gesture, later: still measured from where it started, not compounded.
    model.pinch(0.75, from: 1.2)
    #expect(abs(model.scale - 0.9) < 1e-6)
  }

  @Test func pinchStopsAtTheLimits() {
    model.pinch(5, from: 1.2)
    #expect(model.scale == range.upperBound)
    model.pinch(0.1, from: 1.2)
    #expect(model.scale == range.lowerBound)
  }
}
