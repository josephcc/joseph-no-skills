// swift-tools-version: 6.0
import PackageDescription

let package = Package(
  name: "Prompter",
  platforms: [.macOS(.v15)],
  targets: [
    // Script parsing, word matching, the tracker and pace: no AppKit, fully unit-tested.
    .target(name: "PrompterCore"),
    // The menu-less floating prompter window, microphone and speech recognition.
    .executableTarget(
      name: "Prompter",
      dependencies: ["PrompterCore"],
      swiftSettings: [.swiftLanguageMode(.v5)]
    ),
    // Replays a recorded word stream through the tracker and prints where it followed.
    .executableTarget(name: "prompter-eval", dependencies: ["PrompterCore"]),
    .testTarget(name: "PrompterCoreTests", dependencies: ["PrompterCore"]),
  ]
)
