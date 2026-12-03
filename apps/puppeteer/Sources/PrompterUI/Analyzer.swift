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

  private var analyzer: SpeechAnalyzer?
  private var results: Task<Void, Never>?
  private var transcript = VolatileTranscript()
  private let lock = NSLock()
  private var input: AsyncStream<AnalyzerInput>.Continuation?
  private var format: AVAudioFormat?
  /// Used on the audio thread only.
  private var converter: AVAudioConverter?

  func begin(ready: @escaping () -> Void) {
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
    results = Task { [weak self] in
      do {
        for try await result in transcriber.results {
          let text = String(result.text.characters)
          let isFinal = result.isFinal
          await MainActor.run { self?.deliver(text, isFinal: isFinal) }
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
    }
  }

  @MainActor private func deliver(_ text: String, isFinal: Bool) {
    onResult?(transcript.apply(text, isFinal: isFinal), false, 1)
  }

  func append(_ buffer: AVAudioPCMBuffer) {
    lock.lock()
    let input = input, format = format
    lock.unlock()
    guard let input, let converted = convert(buffer, to: format) else { return }
    input.yield(AnalyzerInput(buffer: converted))
  }

  func end() {
    lock.lock()
    let input = input
    self.input = nil
    lock.unlock()
    input?.finish()
    Task { @MainActor in
      try? await self.analyzer?.finalizeAndFinishThroughEndOfInput()
      await self.results?.value
      self.onResult?(self.transcript.text, true, 1)
      self.onTaskEnded?(1)
    }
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
