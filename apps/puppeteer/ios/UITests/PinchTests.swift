import XCTest

/// A pinch zooms what's under the fingers: on the script, the text; on the screenshots, them.
/// Real two-finger pinches in the simulator:
///   xcodebuild test -project ios/Puppeteer.xcodeproj -scheme PuppeteerTouch \
///     -destination 'platform=iOS Simulator,name=iPad mini (A17 Pro)'
final class PinchTests: XCTestCase {
  let app = XCUIApplication()

  override func setUp() {
    continueAfterFailure = false
    // Start from normal sizes with screenshots showing, whatever an earlier run left saved.
    app.launchArguments = ["-scale", "1", "-screenScale", "1", "-showImages", "YES"]
    app.launch()
  }

  var screenshots: XCUIElement { app.otherElements["screenshots"] }
  var script: XCUIElement { app.scrollViews["script"] }
  var firstLine: XCUIElement { app.staticTexts["Hi, I'm Joseph."] }

  func testPinchingTheScreenshotsResizesThemAndNotTheText() {
    XCTAssertTrue(screenshots.waitForExistence(timeout: 10))
    let pane = screenshots.frame.height, text = firstLine.frame.height
    screenshots.pinch(withScale: 0.5, velocity: -1)
    XCTAssertLessThan(screenshots.frame.height, pane - 20, "the screenshots got smaller")
    XCTAssertEqual(firstLine.frame.height, text, accuracy: 0.5, "the text kept its size")
  }

  func testPinchingTheScriptResizesTheTextAndNotTheScreenshots() {
    XCTAssertTrue(script.waitForExistence(timeout: 10))
    let image = screenshots.images.firstMatch.frame.height, text = firstLine.frame.height
    script.pinch(withScale: 1.6, velocity: 1)
    XCTAssertGreaterThan(firstLine.frame.height, text + 4, "the text got bigger")
    XCTAssertEqual(screenshots.images.firstMatch.frame.height, image, accuracy: 0.5, "the screenshots kept their size")
  }
}
