import Foundation
@testable import PrompterCore

/// The example script in `examples/`: the one script every test can count on. It ships with the
/// app, is what the app opens when you haven't opened one of your own, and exercises every part of
/// the dialect, so the tests that pin the parser read it rather than a string in a test file.
enum Example {
  /// Found from this file's own path, so it works from any checkout and in any build directory.
  static let url = URL(fileURLWithPath: #filePath)  // Tests/PrompterCoreTests/Scripts.swift
    .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    .appendingPathComponent("examples/example-script.md")

  static let script = read(url) ?? Script()
}

/// The script you actually give talks from, if `PUPPETEER_SCRIPT` points at one. A real talk script
/// is yours and lives outside this repo, so the tests that want one run only when you say where it
/// is: `PUPPETEER_SCRIPT=~/talks/keynote.md swift test`.
enum YourScript {
  static let url: URL? = ProcessInfo.processInfo.environment["PUPPETEER_SCRIPT"]
    .flatMap { $0.isEmpty ? nil : URL(fileURLWithPath: ($0 as NSString).expandingTildeInPath) }

  static let script: Script? = url.flatMap(read)
  static var isPresent: Bool { script != nil }
}

private func read(_ url: URL) -> Script? {
  (try? String(contentsOf: url, encoding: .utf8)).map {
    Script.parse($0, baseDir: url.deletingLastPathComponent())
  }
}
