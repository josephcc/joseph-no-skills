// swift-tools-version: 6.0
import PackageDescription

let package = Package(
  name: "Puppeteer",
  platforms: [.macOS(.v15), .iOS(.v18)],
  products: [
    .library(name: "PrompterUI", targets: ["PrompterUI"]),
    .executable(name: "Puppeteer", targets: ["Puppeteer"]),
    .executable(name: "prompter-eval", targets: ["prompter-eval"]),
  ],
  targets: [
    // Script parsing, word matching, the tracker, coverage, pace and the trigger phrases:
    // Foundation only, fully unit-tested, the same on every platform.
    .target(name: "PrompterCore"),
    // The app itself, for Mac, iPhone and iPad: the model, every view, speech recognition and the
    // commands. Platform.swift holds the few differences; MacShell and TouchShell the window chrome.
    .target(
      name: "PrompterUI",
      dependencies: ["PrompterCore"],
      swiftSettings: [.swiftLanguageMode(.v5)]
    ),
    // The Mac app's entry point (the iPhone/iPad one is ios/Sources/App.swift).
    .executableTarget(
      name: "Puppeteer",
      dependencies: ["PrompterUI"],
      swiftSettings: [.swiftLanguageMode(.v5)]
    ),
    // Replays a recorded word stream through the tracker and prints where it followed.
    .executableTarget(name: "prompter-eval", dependencies: ["PrompterCore"]),
    .testTarget(name: "PrompterCoreTests", dependencies: ["PrompterCore"]),
    .testTarget(
      name: "PrompterUITests",
      dependencies: ["PrompterUI"],
      swiftSettings: [.swiftLanguageMode(.v5)]
    ),
  ]
)
