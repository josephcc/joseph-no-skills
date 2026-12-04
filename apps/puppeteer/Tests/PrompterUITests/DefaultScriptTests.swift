import Foundation
import Testing
@testable import PrompterUI

/// Which script the app opens when you haven't opened one yourself and didn't pass `--script`.
/// A talk script is yours and lives outside this repo, so the app has to be told where it is —
/// `PUPPETEER_SCRIPT`, or the copy the build put in the bundle — and falls back to the example.
@Suite struct DefaultScript {
  let anywhere: (URL) -> Bool = { _ in true }
  let nowhere: (URL) -> Bool = { _ in false }
  let bundled = URL(fileURLWithPath: "/Applications/Puppeteer.app/Contents/Resources/script.md")
  let executable = URL(fileURLWithPath: "/repo/.build/release/Puppeteer")

  @Test func theEnvironmentWinsOverWhatTheBuildBundled() {
    let url = Platform.resolveScript(
      env: ["PUPPETEER_SCRIPT": "/talks/keynote.md"], bundled: bundled, near: executable, exists: anywhere)
    #expect(url?.path == "/talks/keynote.md")
  }

  @Test func aTildeInTheEnvironmentIsYourHomeDirectory() {
    let url = Platform.resolveScript(
      env: ["PUPPETEER_SCRIPT": "~/talks/keynote.md"], bundled: nil, near: executable, exists: anywhere)
    #expect(url?.path == NSHomeDirectory() + "/talks/keynote.md")
  }

  /// Set but empty is the same as unset: `PUPPETEER_SCRIPT= open …` shouldn't open nothing.
  @Test func anEmptyEnvironmentVariableIsIgnored() {
    let url = Platform.resolveScript(
      env: ["PUPPETEER_SCRIPT": ""], bundled: bundled, near: executable, exists: anywhere)
    #expect(url == bundled)
  }

  /// A path that is set but wrong is returned anyway, so the app can say which file it can't read
  /// instead of silently opening the example and leaving you to wonder why your edits do nothing.
  @Test func aScriptThatIsNotThereIsStillWhatYouAskedFor() {
    let url = Platform.resolveScript(
      env: ["PUPPETEER_SCRIPT": "/talks/typo.md"], bundled: bundled, near: executable, exists: nowhere)
    #expect(url?.path == "/talks/typo.md")
  }

  @Test func withoutOneItOpensWhatTheBuildBundled() {
    let url = Platform.resolveScript(env: [:], bundled: bundled, near: executable, exists: anywhere)
    #expect(url == bundled)
  }

  /// `swift run Puppeteer` has no bundle: it finds the example by walking up out of `.build`.
  @Test func runningFromACheckoutFindsTheExampleBesideIt() {
    var seen: [String] = []
    let url = Platform.resolveScript(env: [:], bundled: nil, near: executable, exists: {
      seen.append($0.path)
      return $0.path == "/repo/examples/example-script.md"
    })
    #expect(url?.path == "/repo/examples/example-script.md")
    #expect(seen.first == "/repo/.build/release/examples/example-script.md")
  }

  @Test func withNothingToOpenItSaysSoRatherThanGuessing() {
    #expect(Platform.resolveScript(env: [:], bundled: nil, near: executable, exists: nowhere) == nil)
  }
}
