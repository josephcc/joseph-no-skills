import AVFoundation
import Foundation

/// Gets a recording into a form AVFoundation can play. Screen recordings (.mkv, .webm) are converted
/// once with ffmpeg to a WAV in ~/Library/Caches/dev.local.prompter and reused after that.
enum AudioPrep {
  struct Failure: Error, CustomStringConvertible { let description: String }

  /// Blocks while converting; call it off the main thread.
  static func playable(_ url: URL) throws -> URL {
    if (try? AVAudioFile(forReading: url)) != nil { return url }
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
  }
}
