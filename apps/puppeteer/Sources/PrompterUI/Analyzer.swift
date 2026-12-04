import AVFoundation
import Foundation
import PrompterCore
import Speech

/// The iOS/macOS 26 recogniser (SpeechAnalyzer with SpeechTranscriber) behind the same interface as
/// `RecognitionSession`. One long stream with no restarts. Early guesses arrive fast and are
/// replaced as more audio comes in (`VolatileTranscript` joins them). It ignores contextual strings.
@available(macOS 26.0, iOS 26.0, *)
final class AnalyzerSession: SpeechSession {
  var onResult: ((_ text: String, _ isFinal: Bool, _ task: Int) -> Void)?
  var onTaskEnded: ((_ task: Int) -> Void)?
  var onFatal: ((_ message: String) -> Void)?
  /// SpeechTranscriber can't use these (only DictationTranscriber, the original model, can).
  var contextualStrings: [String] = []

  private var analyzer: SpeechAnalyzer?
  /// Which `begin()` this is, passed on as the task, so results from a stopped run are ignored.
  private var run = 0
  private var results: Task<Void, Never>?
  private var transcript = VolatileTranscript()
  private let lock = NSLock()
  private var input: AsyncStream<AnalyzerInput>.Continuation?
  private var format: AVAudioFormat?
  /// Audio from the live mic while the recogniser starts, fed in once it's ready.
  private var pending: [AVAudioPCMBuffer] = []
  private var accepting = false
  private var converter: AVAudioConverter?

  func begin(ready: @escaping () -> Void) {
    run += 1
    transcript = VolatileTranscript()
    lock.withLock {
      accepting = true
      pending = []
    }
    Task { @MainActor in
      do {
        try await self.start()
        ready()
      } catch {
        self.onFatal?("The new speech recogniser couldn't start: \(error.localizedDescription)")
      }
    }
  }

  @MainActor private func start() async throws {
    // The preset for live use: early guesses as soon as possible, refined as audio comes in.
    let transcriber = SpeechTranscriber(locale: Locale(identifier: "en-US"), preset: .progressiveTranscription)
    // The model is downloaded on first use; do that before the talk.
    if let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
      try await request.downloadAndInstall()
    }
    let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [transcriber])
    let analyzer = SpeechAnalyzer(modules: [transcriber])
    try await analyzer.prepareToAnalyze(in: format)
    let (stream, continuation) = AsyncStream.makeStream(of: AnalyzerInput.self)
    let run = self.run
    results = Task { [weak self] in
      do {
        for try await result in transcriber.results {
          let text = String(result.text.characters)
          let isFinal = result.isFinal
          await MainActor.run { self?.deliver(text, isFinal: isFinal, run: run) }
        }
      } catch {
        await MainActor.run { self?.onFatal?("The new speech recogniser stopped: \(error.localizedDescription)") }
      }
    }
    try await analyzer.start(inputSequence: stream)
    self.analyzer = analyzer
    lock.withLock {
      input = continuation
      self.format = format
      for buffer in pending {
        if let converted = convert(buffer, to: format) { continuation.yield(AnalyzerInput(buffer: converted)) }
      }
      pending = []
    }
  }

  @MainActor private func deliver(_ text: String, isFinal: Bool, run: Int) {
    guard run == self.run else { return }
    onResult?(transcript.apply(text, isFinal: isFinal), false, run)
  }

  func append(_ buffer: AVAudioPCMBuffer) {
    lock.withLock {
      guard accepting else { return }
      guard let input else {
        // Still starting: keep up to about 10 s of audio.
        if pending.count < 250, let copy = Self.copy(buffer) { pending.append(copy) }
        return
      }
      if let converted = convert(buffer, to: format) { input.yield(AnalyzerInput(buffer: converted)) }
    }
  }

  func end() {
    let input = lock.withLock {
      let input = self.input
      self.input = nil
      accepting = false
      pending = []
      return input
    }
    input?.finish()
    let run = self.run
    Task { @MainActor in
      try? await self.analyzer?.finalizeAndFinishThroughEndOfInput()
      await self.results?.value
      guard run == self.run else { return }
      self.onResult?(self.transcript.text, true, run)
      self.onTaskEnded?(run)
    }
  }

  /// The mic's buffers may be reused once its callback returns, so the ones kept are copied.
  private static func copy(_ buffer: AVAudioPCMBuffer) -> AVAudioPCMBuffer? {
    guard let src = buffer.floatChannelData,
          let out = AVAudioPCMBuffer(pcmFormat: buffer.format, frameCapacity: buffer.frameLength),
          let dst = out.floatChannelData else { return nil }
    out.frameLength = buffer.frameLength
    let stride = buffer.format.isInterleaved ? Int(buffer.format.channelCount) : 1
    let channels = buffer.format.isInterleaved ? 1 : Int(buffer.format.channelCount)
    for c in 0..<channels {
      dst[c].update(from: src[c], count: Int(buffer.frameLength) * stride)
    }
    return out
  }

  /// The analyser takes one audio format; anything else silently produces nothing.
  private func convert(_ buffer: AVAudioPCMBuffer, to format: AVAudioFormat?) -> AVAudioPCMBuffer? {
    guard let format, buffer.format != format else { return buffer }
    if converter?.inputFormat != buffer.format || converter?.outputFormat != format {
      converter = AVAudioConverter(from: buffer.format, to: format)
    }
    guard let converter else { return nil }
    let capacity = AVAudioFrameCount(Double(buffer.frameLength) * format.sampleRate / buffer.format.sampleRate) + 1
    guard let out = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity) else { return nil }
    var given = false
    var error: NSError?
    converter.convert(to: out, error: &error) { _, status in
      if given {
        status.pointee = .noDataNow
        return nil
      }
      given = true
      status.pointee = .haveData
      return buffer
    }
    return error == nil ? out : nil
  }
}
