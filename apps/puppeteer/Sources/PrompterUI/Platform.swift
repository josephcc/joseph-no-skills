import AVFoundation
import Foundation
import SwiftUI

// The few things that differ between the Mac and iPhone/iPad. Everything else is shared.

#if os(macOS)
import AppKit
typealias PlatformImage = NSImage
extension Image {
  init(platformImage: NSImage) { self.init(nsImage: platformImage) }
}
#else
import UIKit
typealias PlatformImage = UIImage
extension Image {
  init(platformImage: UIImage) { self.init(uiImage: platformImage) }
}
#endif

enum Platform {
  static func copy(_ text: String) {
    #if os(macOS)
    NSPasteboard.general.clearContents()
    NSPasteboard.general.setString(text, forType: .string)
    #else
    UIPasteboard.general.string = text  // reaches the Mac too, through Universal Clipboard
    #endif
  }

  /// The script to open when none was chosen: the demo script in the repo on the Mac, the copy
  /// bundled at build time on iPhone and iPad.
  static var defaultScript: URL {
    #if os(macOS)
    URL(fileURLWithPath: "/Users/josephc/git/s2/science-kg/plan/presentations/demos/script-v2.md")
    #else
    Bundle.main.url(forResource: "script-v2", withExtension: "md")
      ?? URL(fileURLWithPath: "/nonexistent/script-v2.md")
    #endif
  }

  /// The value after `name` on the command line (or in the simulator's launch arguments).
  static func argument(_ name: String) -> String? {
    let args = CommandLine.arguments
    guard let i = args.firstIndex(of: name), i + 1 < args.count else { return nil }
    return args[i + 1]
  }

  static var isMac: Bool {
    #if os(macOS)
    true
    #else
    false
    #endif
  }
}

/// Gets a recording into a form AVFoundation can play. On the Mac, screen recordings (.mkv, .webm)
/// are converted once with ffmpeg to a WAV in ~/Library/Caches/dev.local.prompter and reused.
enum AudioPrep {
  struct Failure: Error, CustomStringConvertible { let description: String }

  /// Blocks while converting; call it off the main thread.
  static func playable(_ url: URL) throws -> URL {
    if (try? AVAudioFile(forReading: url)) != nil { return url }
    #if os(macOS)
    guard let ffmpeg = ["/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"].first(where: FileManager.default.isExecutableFile) else {
      throw Failure(description: "\(url.lastPathComponent) needs converting and ffmpeg isn't installed")
    }
    let fm = FileManager.default
    let cache = fm.urls(for: .cachesDirectory, in: .userDomainMask)[0].appendingPathComponent("dev.local.prompter")
    try fm.createDirectory(at: cache, withIntermediateDirectories: true)
    let size = (try? fm.attributesOfItem(atPath: url.path)[.size] as? Int) ?? 0
    let out = cache.appendingPathComponent("\(url.deletingPathExtension().lastPathComponent)-\(size).wav")
    if fm.fileExists(atPath: out.path) { return out }
    let tmp = cache.appendingPathComponent(UUID().uuidString + ".wav")
    let p = Process()
    p.executableURL = URL(fileURLWithPath: ffmpeg)
    p.arguments = ["-nostdin", "-v", "error", "-y", "-i", url.path, "-vn", "-ac", "1", "-ar", "16000", tmp.path]
    try p.run()
    p.waitUntilExit()
    guard p.terminationStatus == 0 else {
      try? fm.removeItem(at: tmp)
      throw Failure(description: "ffmpeg couldn't read \(url.lastPathComponent)")
    }
    try fm.moveItem(at: tmp, to: out)
    return out
    #else
    throw Failure(description: "\(url.lastPathComponent) isn't a format this device can play")
    #endif
  }
}
