import AVFoundation
import Foundation
import Speech

/// One stream of speech recognition, restarted whenever a task ends, so it can run for a whole talk.
/// Results arrive on the main queue. Recognition runs on this Mac only (`requiresOnDeviceRecognition`).
final class RecognitionSession {
  var onResult: ((_ text: String, _ isFinal: Bool, _ task: Int) -> Void)?
  var onTaskEnded: ((_ task: Int) -> Void)?
  var onFatal: ((_ message: String) -> Void)?
  var contextualStrings: [String] = []

  private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
  private var request: SFSpeechAudioBufferRecognitionRequest?
  private var task: SFSpeechRecognitionTask?
  private let lock = NSLock()
  private(set) var taskID = 0
  private(set) var active = false
  private var failures = 0
  private var startedAt = Date()

  var onDeviceSupported: Bool { recognizer?.supportsOnDeviceRecognition ?? false }

  func begin() {
    active = true
    failures = 0
    newTask()
  }

  /// Stops after the audio already given is recognised.
  func end() {
    active = false
    lock.lock(); let r = request; request = nil; lock.unlock()
    r?.endAudio()
  }

  /// Called from the audio thread.
  func append(_ buffer: AVAudioPCMBuffer) {
    lock.lock(); request?.append(buffer); lock.unlock()
  }

  private func newTask() {
    guard let recognizer else { onFatal?("No English speech recogniser on this Mac."); return }
    guard recognizer.supportsOnDeviceRecognition else {
      onFatal?("On-device speech isn't available. Turn on Dictation in System Settings → Keyboard, let it download, then relaunch.")
      return
    }
    let req = SFSpeechAudioBufferRecognitionRequest()
    req.shouldReportPartialResults = true
    req.requiresOnDeviceRecognition = true
    req.taskHint = .dictation
    req.addsPunctuation = false
    req.contextualStrings = contextualStrings
    lock.lock(); request = req; lock.unlock()
    taskID += 1
    let id = taskID
    startedAt = Date()
    task = recognizer.recognitionTask(with: req) { [weak self] result, error in
      let text = result?.bestTranscription.formattedString
      let isFinal = result?.isFinal ?? false
      let failed = error != nil
      DispatchQueue.main.async { self?.handle(id: id, text: text, isFinal: isFinal, failed: failed) }
    }
  }

  private func handle(id: Int, text: String?, isFinal: Bool, failed: Bool) {
    guard id == taskID else { return }
    if let text { onResult?(text, isFinal, id) }
    guard isFinal || failed else { return }
    onTaskEnded?(id)
    guard active else { return }
    // A task that fails at once, repeatedly, means recognition is broken; one that ran a while
    // just ended (silence, or a length limit) and is restarted.
    failures = failed && Date().timeIntervalSince(startedAt) < 2 ? failures + 1 : 0
    if failures >= 5 {
      active = false
      onFatal?("Speech recognition keeps failing. Check System Settings → Privacy & Security → Speech Recognition.")
      return
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + (failures > 0 ? 1 : 0)) { [weak self] in
      if self?.active == true { self?.newTask() }
    }
  }
}

/// The microphone feeding a recognition session, with a level meter.
final class MicListener {
  let session = RecognitionSession()
  var onLevel: ((Float) -> Void)?
  private let engine = AVAudioEngine()
  private(set) var running = false

  static func authorize(_ done: @escaping (String?) -> Void) {
    SFSpeechRecognizer.requestAuthorization { status in
      DispatchQueue.main.async {
        guard status == .authorized else {
          done("Speech recognition isn't allowed: System Settings → Privacy & Security → Speech Recognition.")
          return
        }
        AVCaptureDevice.requestAccess(for: .audio) { granted in
          DispatchQueue.main.async {
            done(granted ? nil : "The microphone isn't allowed: System Settings → Privacy & Security → Microphone.")
          }
        }
      }
    }
  }

  func start() throws {
    guard !running else { return }
    let input = engine.inputNode
    let format = input.outputFormat(forBus: 0)
    input.removeTap(onBus: 0)
    input.installTap(onBus: 0, bufferSize: 2048, format: format) { [weak self] buffer, _ in
      guard let self else { return }
      self.session.append(buffer)
      let level = Self.level(buffer)
      DispatchQueue.main.async { self.onLevel?(level) }
    }
    engine.prepare()
    try engine.start()
    running = true
    session.begin()
  }

  func stop() {
    guard running else { return }
    running = false
    session.end()
    engine.stop()
    engine.inputNode.removeTap(onBus: 0)
    onLevel?(0)
  }

  /// 0…1 from the buffer's loudness (-60 dB … 0 dB).
  static func level(_ buffer: AVAudioPCMBuffer) -> Float {
    guard let data = buffer.floatChannelData?[0], buffer.frameLength > 0 else { return 0 }
    var sum: Float = 0
    for i in 0..<Int(buffer.frameLength) { sum += data[i] * data[i] }
    let rms = (sum / Float(buffer.frameLength)).squareRoot()
    let db = 20 * log10(max(rms, 1e-6))
    return max(0, min(1, (db + 60) / 60))
  }
}

/// `Prompter --replay AUDIO --out PARTIALS.jsonl [--speed N]`: runs a recording through the same
/// recognition session the live prompter uses, N times faster than real time, and writes every
/// partial result with the audio time it was available at. `prompter-eval` reads the file.
final class Replayer {
  let session = RecognitionSession()
  let audio: URL
  let out: URL
  let speed: Double
  private var pushed = 0.0
  private var handle: FileHandle?
  private var finished = false

  init(audio: URL, out: URL, speed: Double) {
    self.audio = audio
    self.out = out
    self.speed = speed
  }

  func run() {
    SFSpeechRecognizer.requestAuthorization { status in
      DispatchQueue.main.async {
        guard status == .authorized else { Self.fail("speech recognition not authorised (\(status.rawValue))") }
        self.start()
      }
    }
  }

  static func fail(_ msg: String) -> Never {
    FileHandle.standardError.write("replay: \(msg)\n".data(using: .utf8)!)
    exit(3)
  }

  private func start() {
    FileManager.default.createFile(atPath: out.path, contents: nil)
    handle = try? FileHandle(forWritingTo: out)
    session.onResult = { [weak self] text, isFinal, task in
      guard let self else { return }
      let line: [String: Any] = ["t": (self.pushed * 100).rounded() / 100, "text": text, "final": isFinal, "task": task]
      if let d = try? JSONSerialization.data(withJSONObject: line) { self.handle?.write(d + Data("\n".utf8)) }
      if self.finished && isFinal { self.done() }
    }
    session.onFatal = { msg in Self.fail(msg) }
    session.begin()
    let file: AVAudioFile
    do { file = try AVAudioFile(forReading: try AudioPrep.playable(audio)) } catch { Self.fail("can't read \(audio.path): \(error)") }
    let speed = self.speed
    DispatchQueue.global(qos: .userInitiated).async { [weak self] in
      let chunk = AVAudioFrameCount(file.processingFormat.sampleRate / 10)
      while true {
        guard let buf = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: chunk) else { break }
        do { try file.read(into: buf, frameCount: chunk) } catch { break }
        if buf.frameLength == 0 { break }
        self?.session.append(buf)
        let t = Double(file.framePosition) / file.processingFormat.sampleRate
        DispatchQueue.main.async { self?.pushed = t }
        Thread.sleep(forTimeInterval: 0.1 / speed)
      }
      DispatchQueue.main.async {
        self?.finished = true
        self?.session.end()
        DispatchQueue.main.asyncAfter(deadline: .now() + 15) { self?.done() }
      }
    }
  }

  private func done() {
    try? handle?.close()
    FileHandle.standardError.write("replay: wrote \(out.path)\n".data(using: .utf8)!)
    exit(0)
  }
}
