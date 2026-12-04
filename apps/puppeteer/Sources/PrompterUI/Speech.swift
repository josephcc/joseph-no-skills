import AVFoundation
import Foundation
import Speech

/// What a recogniser offers the rest of the app: audio in, the transcript so far out, on the main
/// queue. `RecognitionSession` is Apple's original recogniser; `AnalyzerSession` the iOS/macOS 26 one.
protocol SpeechSession: AnyObject {
  var onResult: ((_ text: String, _ isFinal: Bool, _ task: Int) -> Void)? { get set }
  var onTaskEnded: ((_ task: Int) -> Void)? { get set }
  var onFatal: ((_ message: String) -> Void)? { get set }
  /// Words from the script to listen out for (jargon). Only the original recogniser uses them.
  var contextualStrings: [String] { get set }
  /// Starts; `ready` is called once audio can be appended (the new recogniser may first download
  /// its model).
  func begin(ready: @escaping () -> Void)
  /// Called from the audio thread.
  func append(_ buffer: AVAudioPCMBuffer)
  /// Stops after the audio already given is recognised.
  func end()
}

/// Which recogniser to use.
enum SpeechEngine: String {
  /// SFSpeechRecognizer, on device: every Mac, iPhone and iPad we support.
  case apple
  /// SpeechAnalyzer with SpeechTranscriber: iOS/macOS 26 on newer hardware only.
  case analyzer

  /// Nil when this device can't run it.
  func makeSession() -> SpeechSession? {
    switch self {
    case .apple: return RecognitionSession()
    case .analyzer:
      if #available(macOS 26.0, iOS 26.0, *), SpeechTranscriber.isAvailable { return AnalyzerSession() }
      return nil
    }
  }
}

/// One stream of speech recognition, restarted whenever a task ends, so it can run for a whole talk.
/// Results arrive on the main queue. Recognition runs on this device only (`requiresOnDeviceRecognition`).
final class RecognitionSession: SpeechSession {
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

  func begin(ready: @escaping () -> Void) {
    begin()
    ready()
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
  var onResult: ((_ text: String, _ isFinal: Bool, _ task: Int) -> Void)?
  var onTaskEnded: ((_ task: Int) -> Void)?
  var onFatal: ((_ message: String) -> Void)?
  var onLevel: ((Float) -> Void)?
  var contextualStrings: [String] = [] {
    didSet { lock.withLock { session }.contextualStrings = contextualStrings }
  }
  /// The recogniser in use: the newer one where this device can run it, else the original. If the
  /// newer one fails (say its model can't be downloaded), it falls back to the original for good.
  private(set) var speechEngine: SpeechEngine
  private var session: SpeechSession
  /// The audio thread reads `session` while a fallback may replace it.
  private let lock = NSLock()
  private let engine = AVAudioEngine()
  private(set) var running = false

  /// The newer recogniser where this device can run it: on the iPhone Air it got more words right
  /// (202 vs 194 of 212) at about the same delay (README, "Comparing recognisers").
  init() {
    if let newer = SpeechEngine.analyzer.makeSession() {
      session = newer
      speechEngine = .analyzer
    } else {
      session = RecognitionSession()
      speechEngine = .apple
    }
    wire(session)
  }

  private func wire(_ s: SpeechSession) {
    s.contextualStrings = contextualStrings
    s.onResult = { [weak self] text, isFinal, task in self?.onResult?(text, isFinal, task) }
    s.onTaskEnded = { [weak self] task in self?.onTaskEnded?(task) }
    s.onFatal = { [weak self] msg in self?.failed(msg) }
  }

  private func failed(_ message: String) {
    guard speechEngine == .analyzer else { onFatal?(message); return }
    let original = RecognitionSession()
    wire(original)
    lock.withLock { session = original }
    speechEngine = .apple
    if running { original.begin(ready: {}) }
  }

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
    #if os(iOS)
    // Record from the built-in (or headset) mic, and let other audio carry on quietly.
    let audio = AVAudioSession.sharedInstance()
    try audio.setCategory(.record, mode: .measurement, options: [.duckOthers])
    try audio.setActive(true, options: .notifyOthersOnDeactivation)
    #endif
    let input = engine.inputNode
    let format = input.outputFormat(forBus: 0)
    input.removeTap(onBus: 0)
    input.installTap(onBus: 0, bufferSize: 2048, format: format) { [weak self] buffer, _ in
      guard let self else { return }
      self.lock.withLock { self.session }.append(buffer)
      let level = Self.level(buffer)
      DispatchQueue.main.async { self.onLevel?(level) }
    }
    engine.prepare()
    try engine.start()
    running = true
    // The newer recogniser takes a second or two to start; it keeps the audio until then.
    session.begin(ready: {})
  }

  func stop() {
    guard running else { return }
    running = false
    session.end()
    engine.stop()
    engine.inputNode.removeTap(onBus: 0)
    onLevel?(0)
    #if os(iOS)
    try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    #endif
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
