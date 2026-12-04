import AVFoundation
import Foundation
import PrompterCore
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

  /// The script to open when none was chosen and none was opened before.
  static var defaultScript: URL {
    resolveScript(
      env: ProcessInfo.processInfo.environment,
      bundled: Bundle.main.url(forResource: "script", withExtension: "md", subdirectory: "Script"),
      near: URL(fileURLWithPath: CommandLine.arguments.first ?? "").resolvingSymlinksInPath(),
      exists: { FileManager.default.fileExists(atPath: $0.path) })
      ?? URL(fileURLWithPath: "examples/example-script.md")  // named in the app's "can't read" error
  }

  /// Where that comes from, in order: `PUPPETEER_SCRIPT`, which is how you point the app at the
  /// script you give talks from (it lives outside this repo); the copy the build bundled, which is
  /// the example unless `make-app.sh` / `make-ios.sh` were given one; and, for a `swift run` out of
  /// a checkout, the example beside the executable. A path that is set but missing is still
  /// returned, so the app names the file it can't read instead of quietly opening another one.
  static func resolveScript(
    env: [String: String], bundled: URL?, near executable: URL, exists: (URL) -> Bool
  ) -> URL? {
    if let path = env["PUPPETEER_SCRIPT"], !path.isEmpty {
      return URL(fileURLWithPath: (path as NSString).expandingTildeInPath)
    }
    if let bundled { return bundled }
    var dir = executable.deletingLastPathComponent()
    for _ in 0..<4 {  // .build/release/Puppeteer -> the package root
      let candidate = dir.appendingPathComponent("examples/example-script.md")
      if exists(candidate) { return candidate }
      dir = dir.deletingLastPathComponent()
    }
    return nil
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

extension View {
  /// Swipes up and down over this view become line steps, like ↓ and ↑ (see `SwipeStep`): `step`
  /// gets +1 for the next line, -1 for the previous one.
  func onSwipeLines(_ step: @escaping (Int) -> Void) -> some View { modifier(SwipeLines(step: step)) }
}

#if os(macOS)
/// On the Mac a swipe arrives as scroll events: two fingers on the trackpad, or a mouse wheel. They
/// reach the panel even while another app is in front.
struct SwipeLines: ViewModifier {
  let step: (Int) -> Void
  func body(content: Content) -> some View { content.overlay(ScrollCatcher(step: step)) }
}

struct ScrollCatcher: NSViewRepresentable {
  let step: (Int) -> Void
  func makeNSView(context: Context) -> CatcherView { CatcherView() }
  func updateNSView(_ view: CatcherView, context: Context) { view.step = step }

  /// Takes the scroll events over the view it covers and lets clicks through to what's under it.
  final class CatcherView: NSView {
    var step: (Int) -> Void = { _ in }
    private var swipe = SwipeStep()

    override func hitTest(_ point: NSPoint) -> NSView? {
      NSApp.currentEvent?.type == .scrollWheel ? super.hitTest(point) : nil
    }

    override func scrollWheel(with e: NSEvent) {
      if !e.momentumPhase.isEmpty { return }  // the glide after the fingers lift
      let dy = Double(e.scrollingDeltaY)
      let n: Int
      if e.phase.isEmpty {
        n = swipe.notch(dy)  // a mouse wheel
      } else {
        if e.phase.contains(.began) { swipe.begin() }
        n = swipe.move(by: dy)
      }
      if n != 0 { step(n) }
    }
  }
}
#else
/// On iPhone and iPad, a finger.
struct SwipeLines: ViewModifier {
  let step: (Int) -> Void
  @State private var swipe = SwipeStep(threshold: 30)
  /// How far the finger had moved at the last update, while it's down.
  @State private var last: CGFloat?

  func body(content: Content) -> some View {
    content
      .contentShape(Rectangle())
      .gesture(
        DragGesture(minimumDistance: 10)
          .onChanged { g in
            if last == nil {
              swipe.begin()
              last = 0
            }
            let n = swipe.move(by: Double(g.translation.height - (last ?? 0)))
            last = g.translation.height
            if n != 0 { step(n) }
          }
          .onEnded { _ in last = nil }
      )
  }
}
#endif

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
