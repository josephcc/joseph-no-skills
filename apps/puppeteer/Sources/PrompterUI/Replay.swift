import AVFoundation
import Foundation
import Speech

/// `--replay AUDIO --out PARTIALS.jsonl [--speed N] [--engine apple|analyzer]`: runs a recording
/// through a recogniser, N times faster than real time, and writes every result with the audio time
/// it was available at. `prompter-eval` reads the file. At 1× the times show the recogniser's real
/// delay; faster replays inflate it. On the Mac it runs from the command line; on iPhone and iPad
/// from launch arguments, with paths in the app's Documents folder.
final class Replayer {
  let audio: URL
  let out: URL
  let speed: Double
  let engine: SpeechEngine
  /// Audio seconds given to the recogniser so far.
  private(set) var pushed = 0.0
  private var session: SpeechSession?
  private var handle: FileHandle?
  private var finished = false
  private var done: ((_ error: String?) -> Void)?

  init(audio: URL, out: URL, speed: Double, engine: SpeechEngine) {
    self.audio = audio
    self.out = out
    self.speed = speed
    self.engine = engine
  }

  /// `done` gets nil when the file is written, or what went wrong.
  func run(done: @escaping (_ error: String?) -> Void) {
    self.done = done
    SFSpeechRecognizer.requestAuthorization { status in
      DispatchQueue.main.async {
        guard status == .authorized else { return self.finish("speech recognition not authorised (\(status.rawValue))") }
        self.start()
      }
    }
  }

  private func start() {
    guard let session = engine.makeSession() else { return finish("the \(engine.rawValue) recogniser isn't available here") }
    self.session = session
    // The same hints the live app gives the original recogniser (the new one can't take any).
    if let original = session as? RecognitionSession {
      original.contextualStrings = MainActor.assumeIsolated {  // start() runs on the main queue
        PrompterModel.vocabulary(PrompterModel.read(PrompterModel.defaultScript).script)
      }
    }
    let file: AVAudioFile
    do { file = try AVAudioFile(forReading: try AudioPrep.playable(audio)) } catch { return finish("can't read \(audio.path): \(error)") }
    FileManager.default.createFile(atPath: out.path, contents: nil)
    handle = try? FileHandle(forWritingTo: out)
    session.onResult = { [weak self] text, isFinal, task in
      guard let self else { return }
      let line: [String: Any] = ["t": (self.pushed * 100).rounded() / 100, "text": text, "final": isFinal, "task": task]
      if let d = try? JSONSerialization.data(withJSONObject: line) { self.handle?.write(d + Data("\n".utf8)) }
      if self.finished && isFinal { self.finish(nil) }
    }
    session.onFatal = { [weak self] msg in self?.finish(msg) }
    // Audio starts only once the recogniser is ready, so a model download doesn't count as delay.
    session.begin { [weak self] in self?.feed(file) }
  }

  private func feed(_ file: AVAudioFile) {
    let speed = self.speed
    DispatchQueue.global(qos: .userInitiated).async { [weak self] in
      let chunk = AVAudioFrameCount(file.processingFormat.sampleRate / 10)
      while true {
        guard let buf = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: chunk) else { break }
        do { try file.read(into: buf, frameCount: chunk) } catch { break }
        if buf.frameLength == 0 { break }
        self?.session?.append(buf)
        let t = Double(file.framePosition) / file.processingFormat.sampleRate
        DispatchQueue.main.async { self?.pushed = t }
        Thread.sleep(forTimeInterval: 0.1 / speed)
      }
      DispatchQueue.main.async {
        self?.finished = true
        self?.session?.end()
        DispatchQueue.main.asyncAfter(deadline: .now() + 15) { self?.finish(nil) }
      }
    }
  }

  private func finish(_ error: String?) {
    guard let done else { return }
    self.done = nil
    try? handle?.close()
    if error == nil { FileManager.default.createFile(atPath: out.path + ".done", contents: nil) }
    done(error)
  }
}
