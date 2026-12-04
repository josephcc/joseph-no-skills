import AVFoundation
import Foundation
import PrompterCore
import SwiftUI

enum PrompterKey { case up, down, left, right, space, leftBracket, rightBracket, comma, period }

struct RecallCard: Equatable {
  var lines: [Int]
  var checked: Set<Int>
}

struct PlaybackState: Equatable {
  var name: String
  var rate: Double
  var playing: Bool
  var duration: Double
}

enum ListenState: Equatable {
  case off
  case listening
  case unavailable(String)
}


@MainActor
final class PrompterModel: ObservableObject {
  @Published private(set) var script: Script
  @Published private(set) var tracker: Tracker
  @Published private(set) var scriptURL: URL
  @Published private(set) var loadError: String?
  @Published private(set) var listenState: ListenState = .off
  @Published private(set) var level: Float = 0
  @Published private(set) var heardText = ""
  /// Counts only while the mic is listening; stopping the mic freezes it. See `RunClock`.
  @Published private(set) var clock = RunClock()
  @Published private(set) var now = Date()
  /// Text size, 1 = normal. Every font and fixed height in the views is multiplied by it.
  @Published var scale: CGFloat = UserDefaults.standard.object(forKey: "scale") as? CGFloat ?? 1.0 {
    didSet { UserDefaults.standard.set(scale, forKey: "scale") }
  }
  static let scaleRange: ClosedRange<CGFloat> = 0.6...2.2
  /// Screenshot size, 1 = normal: scales the share of the window the screenshot pane may take.
  @Published var screenScale: CGFloat = UserDefaults.standard.object(forKey: "screenScale") as? CGFloat ?? 1.0 {
    didSet { UserDefaults.standard.set(screenScale, forKey: "screenScale") }
  }
  static let screenScaleRange: ClosedRange<CGFloat> = 0.5...1.75
  @Published var showImages: Bool = UserDefaults.standard.object(forKey: "showImages") as? Bool ?? true {
    didSet { UserDefaults.standard.set(showImages, forKey: "showImages") }
  }
  /// Brief feedback in the status line ("Copied the prompt").
  @Published private(set) var flash: String?

  private(set) var pace: Pace?
  /// When the Apple Watch taps (see `PaceNudge` and `WatchLink`).
  private var nudge = PaceNudge()
  private var feed = HeardFeed()
  /// The "did I forget anything?" checklist, while it's open.
  @Published private(set) var recall: RecallCard?
  private var recallTrigger = RecallTrigger()
  private var recallIdle: DispatchWorkItem?
  /// True while skipping through a recording, when an old question shouldn't open the checklist.
  private var fastForwarding = false
  /// A message that stays in the status line until it's replaced (e.g. converting audio).
  @Published private(set) var notice: String?
  /// Playing back a recording (`--play`), with what the recogniser heard in it.
  @Published private(set) var playback: PlaybackState?
  private var recording: [HeardEvent] = []
  private var recordingNext = 0
  private var player: AVPlayer?
  private var pendingSeek: Double?
  /// Without audio, the recording's clock: `silentBase` seconds in at `silentAnchor`.
  private var silentBase = 0.0
  private var silentAnchor = Date()
  private let mic = MicListener()
  private var fileDate: Date?
  private var timers: [Timer] = []
  private var thumbnails: [String: PlatformImage] = [:]
  /// iPhone/iPad: the Files picker for opening another script is showing.
  @Published var importing = false

  static var defaultScript: URL { Platform.defaultScript }

  init(scriptURL: URL?) {
    let saved = UserDefaults.standard.string(forKey: "scriptPath").map { URL(fileURLWithPath: $0) }
    let url = scriptURL
      ?? saved.flatMap { FileManager.default.fileExists(atPath: $0.path) ? $0 : nil }
      ?? Self.defaultScript
    self.scriptURL = url
    let s = Self.read(url)
    script = s.script
    loadError = s.error
    tracker = Tracker(script: s.script)
    pace = Pace(script: s.script)
    fileDate = Self.modified(url)
    mic.contextualStrings = Self.vocabulary(s.script)
    mic.onResult = { [weak self] text, isFinal, task in self?.heard(text, isFinal: isFinal, task: task) }
    mic.onTaskEnded = { [weak self] _ in self?.feed.taskEnded() }
    mic.onFatal = { [weak self] msg in
      self?.mic.stop()
      self?.listenState = .unavailable(msg)
    }
    mic.onLevel = { [weak self] l in self?.level = l }
    timers.append(Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in
      MainActor.assumeIsolated {
        self?.now = Date()
        self?.checkPace()
      }
    })
    timers.append(Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
      MainActor.assumeIsolated { self?.reloadIfChanged() }
    })
  }

  // MARK: - Script

  static func read(_ url: URL) -> (script: Script, error: String?) {
    guard let md = try? String(contentsOf: url, encoding: .utf8) else {
      return (Script(), "Can't read \(url.path)")
    }
    let s = Script.parse(md, baseDir: url.deletingLastPathComponent())
    return (s, s.units.isEmpty ? "No lines to say (\"> …\") found in \(url.lastPathComponent)" : nil)
  }

  static func modified(_ url: URL) -> Date? {
    (try? FileManager.default.attributesOfItem(atPath: url.path))?[.modificationDate] as? Date
  }

  /// Names and jargon from the script, to bias the recogniser towards them.
  static func vocabulary(_ s: Script) -> [String] {
    var seen = Set<String>(), out: [String] = []
    for u in s.units {
      for t in TextNorm.tokens(u.text) {
        let raw = String(Array(u.text)[t.start..<t.end])
        let unusual = raw.dropFirst().contains { $0.isUppercase || $0.isNumber } || (raw.count >= 10 && !t.isStop)
        if unusual, seen.insert(raw.lowercased()).inserted { out.append(raw) }
      }
    }
    return Array(out.prefix(100))
  }

  func open(_ url: URL) {
    if url == Self.defaultScript {
      UserDefaults.standard.removeObject(forKey: "scriptPath")
    } else {
      UserDefaults.standard.set(url.path, forKey: "scriptPath")
    }
    scriptURL = url
    load(keepPlace: false)
  }

  private func reloadIfChanged() {
    let d = Self.modified(scriptURL)
    if d != fileDate { load(keepPlace: true) }
  }

  /// Re-reads the script. With `keepPlace`, the line in focus is found again in the new text.
  func load(keepPlace: Bool) {
    fileDate = Self.modified(scriptURL)
    let old = script, oldFocus = tracker.focusUnit
    let s = Self.read(scriptURL)
    script = s.script
    loadError = s.error
    pace = Pace(script: s.script)
    mic.contextualStrings = Self.vocabulary(s.script)
    var t = Tracker(script: s.script)
    if keepPlace, !old.units.isEmpty, !s.script.units.isEmpty, tracker.position >= 0 {
      t.jump(toUnit: Self.match(old.units[oldFocus], in: s.script, near: oldFocus))
    }
    tracker = t
  }

  /// The unit in `s` most like `u`: same text if possible, else the most shared words near `near`.
  static func match(_ u: PrompterCore.Unit, in s: Script, near: Int) -> Int {
    if let same = s.units.firstIndex(where: { $0.text == u.text }) { return same }
    let words = Set(TextNorm.heardWords(u.text))
    let scored = s.units.indices.map { i -> (Int, Double) in
      let shared = Set(TextNorm.heardWords(s.units[i].text)).intersection(words).count
      return (i, Double(shared) - Double(abs(i - near)) * 0.1)
    }
    return scored.max { $0.1 < $1.1 }?.0 ?? min(near, s.units.count - 1)
  }

  // MARK: - Listening

  func toggleListening() {
    if mic.running { stopListening() } else { startListening() }
  }

  func startListening() {
    MicListener.authorize { [weak self] problem in
      guard let self else { return }
      if let problem { self.listenState = .unavailable(problem); return }
      do {
        try self.mic.start()
        self.listenState = .listening
        self.clock.start(now: Date())
      } catch {
        self.listenState = .unavailable("Microphone: \(error.localizedDescription)")
      }
    }
  }

  func stopListening() {
    mic.stop()
    feed.taskEnded()
    listenState = .off
    clock.pause(now: Date())
  }

  private func heard(_ text: String, isFinal: Bool, task: Int) {
    take(HeardEvent(t: 0, text: text, isFinal: isFinal, task: task, isWord: false))
  }

  private func take(_ e: HeardEvent) {
    feed.apply(e)
    heardText = feed.buffer.recentText(12)
    tracker.update(heard: feed.buffer.tail(40), total: feed.buffer.total)
    if recallTrigger.check(heard: feed.buffer.tail(12), total: feed.buffer.total), !fastForwarding {
      showRecall()
    }
  }

  // MARK: - "Did I forget anything?"

  /// Opens the checklist of the most important lines you moved past without saying.
  func showRecall() {
    recall = RecallCard(lines: tracker.forgotten(), checked: [])
    recallActivity()
  }

  /// How long the checklist stays open with no mouse movement or clicks on it.
  static let recallIdleSeconds = 10.0

  /// Restarts the checklist's idle countdown.
  func recallActivity() {
    recallIdle?.cancel()
    let close = DispatchWorkItem { [weak self] in self?.recall = nil }
    recallIdle = close
    DispatchQueue.main.asyncAfter(deadline: .now() + Self.recallIdleSeconds, execute: close)
  }

  /// Ticking a line counts it as said (or as fine to drop); unticking undoes that.
  func toggleRecall(_ u: Int) {
    guard var r = recall else { return }
    let tick = !r.checked.contains(u)
    if tick { r.checked.insert(u) } else { r.checked.remove(u) }
    tracker.setCovered(u, tick)
    recall = r
    recallActivity()
  }

  func dismissRecall() {
    recallIdle?.cancel()
    recall = nil
  }

  // MARK: - Playing a recording

  /// `--play AUDIO` (and/or `--heard STREAM`): plays a recording and feeds the prompter what the
  /// recogniser heard in it, in time with the audio, as if it were said live.
  func startPlayback(audio: URL?, heard: URL?, rate: Double, from: Double) {
    guard let heardURL = heard ?? audio.flatMap(Self.heardFile) else {
      notice = "No record of what was heard in \(audio?.lastPathComponent ?? "the recording"). Pass --heard FILE, or make one with --replay."
      return
    }
    guard let events = try? Recorded.load(heardURL.path), !events.isEmpty else {
      notice = "Can't read \(heardURL.path)"
      return
    }
    guard let audio else {
      begin(events, audio: nil, duration: events.last?.t ?? 0, rate: rate, from: from, name: heardURL.lastPathComponent)
      return
    }
    notice = "Preparing \(audio.lastPathComponent)…"
    DispatchQueue.global(qos: .userInitiated).async {
      let playable = try? AudioPrep.playable(audio)
      DispatchQueue.main.async { [weak self] in
        guard let self else { return }
        guard let playable, let file = try? AVAudioFile(forReading: playable) else {
          self.notice = "Can't play \(audio.lastPathComponent) (for .mkv/.webm, ffmpeg must be installed)."
          return
        }
        self.notice = nil
        let duration = Double(file.length) / file.processingFormat.sampleRate
        self.begin(events, audio: playable, duration: duration, rate: rate, from: from, name: audio.lastPathComponent)
      }
    }
  }

  /// The recognised-speech file for a recording: `NAME-apple.jsonl` or `NAME-words.json`, beside it
  /// or in the prompter's testdata folder.
  static func heardFile(for audio: URL) -> URL? {
    let base = audio.deletingPathExtension().lastPathComponent
    let testdata = Bundle.main.bundleURL.deletingLastPathComponent().deletingLastPathComponent()
      .appendingPathComponent("testdata")
    for dir in [audio.deletingLastPathComponent(), testdata] {
      for suffix in ["-apple.jsonl", "-words.json"] {
        let f = dir.appendingPathComponent(base + suffix)
        if FileManager.default.fileExists(atPath: f.path) { return f }
      }
    }
    return nil
  }

  private func begin(_ events: [HeardEvent], audio: URL?, duration: Double, rate: Double, from: Double, name: String) {
    recording = events
    recordingNext = 0
    playback = PlaybackState(name: name, rate: Self.clampRate(rate), playing: true, duration: duration)
    clock.reset(now: Date(), running: true)
    listenState = .listening
    if let audio {
      let item = AVPlayerItem(url: audio)
      item.audioTimePitchAlgorithm = .spectral
      player = AVPlayer(playerItem: item)
    }
    seek(to: from)
    silentAnchor = Date()
    player?.playImmediately(atRate: Float(playback?.rate ?? 1))
    timers.append(Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [weak self] _ in
      MainActor.assumeIsolated { self?.tick() }
    })
  }

  /// Seconds into the recording.
  var playTime: Double {
    guard let pb = playback else { return 0 }
    if let pendingSeek { return pendingSeek }
    if let player {
      let t = player.currentTime().seconds
      return t.isFinite ? t : silentBase
    }
    return pb.playing ? min(pb.duration, silentBase + Date().timeIntervalSince(silentAnchor) * pb.rate) : silentBase
  }

  private func tick() {
    guard let pb = playback else { return }
    let t = playTime
    while recordingNext < recording.count, recording[recordingNext].t <= t {
      take(recording[recordingNext])
      recordingNext += 1
    }
    if pb.playing, t >= pb.duration - 0.05 {
      // Whatever was heard in the last moment still counts, and the clock stays at the end.
      while recordingNext < recording.count {
        take(recording[recordingNext])
        recordingNext += 1
      }
      silentBase = pb.duration
      playback?.playing = false
      say("End of the recording · , to go back")
    }
  }

  /// Jumps the recording to `t`. Going back replays what was heard up to there from the start, so
  /// the prompter is where it would have been.
  private func seek(to time: Double) {
    guard let pb = playback else { return }
    let t = min(max(0, time), pb.duration)
    if recordingNext > 0, t < recording[recordingNext - 1].t {
      feed = HeardFeed()
      tracker = Tracker(script: script)
      recallTrigger = RecallTrigger()
      heardText = ""
      recordingNext = 0
    }
    fastForwarding = true
    while recordingNext < recording.count, recording[recordingNext].t <= t {
      take(recording[recordingNext])
      recordingNext += 1
    }
    fastForwarding = false
    silentBase = t
    silentAnchor = Date()
    if let player {
      pendingSeek = t
      player.seek(to: CMTime(seconds: t, preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: .zero) { [weak self] _ in
        DispatchQueue.main.async { self?.pendingSeek = nil }
      }
    }
  }

  func togglePause() {
    guard var pb = playback else { return }
    if pb.playing {
      silentBase = playTime
      player?.pause()
    } else {
      if playTime >= pb.duration - 0.1 { seek(to: 0) }
      silentAnchor = Date()
      player?.playImmediately(atRate: Float(pb.rate))
    }
    pb.playing.toggle()
    playback = pb
  }

  /// Faster or slower by `delta`, between 0.5× and 4×, the pitch kept.
  func changeRate(by delta: Double) {
    guard var pb = playback else { return }
    silentBase = playTime
    silentAnchor = Date()
    pb.rate = Self.clampRate(pb.rate + delta)
    if pb.playing { player?.rate = Float(pb.rate) }
    playback = pb
  }

  func skip(_ seconds: Double) { seek(to: playTime + seconds) }

  static func clampRate(_ r: Double) -> Double { min(4, max(0.5, (r * 4).rounded() / 4)) }

  // MARK: - Commands

  /// Everything a key, a hotkey, a menu item or a button can ask for. The Mac and iPhone/iPad
  /// shells map their own inputs onto these, so the behaviour behind them is written once.
  enum Command {
    case nextLine, prevLine, nextStep, prevStep
    case toggleListening, copyPrompt, restart, recall
    case larger, smaller, toggleScreens, largerScreens, smallerScreens, openScript, useBuiltInScript
    case togglePause, slower, faster, back10, ahead10
  }

  /// Plain keys, from the Mac keyboard or one paired with an iPhone/iPad. While a recording plays,
  /// space and [ ] , . control it; otherwise space moves on a line.
  func command(for key: PrompterKey) -> Command? {
    if playback != nil {
      switch key {
      case .space: return .togglePause
      case .leftBracket: return .slower
      case .rightBracket: return .faster
      case .comma: return .back10
      case .period: return .ahead10
      default: break
      }
    }
    switch key {
    case .down, .space: return .nextLine
    case .up: return .prevLine
    case .right: return .nextStep
    case .left: return .prevStep
    default: return nil
    }
  }

  func perform(_ c: Command) {
    switch c {
    case .nextLine: nextLine()
    case .prevLine: prevLine()
    case .nextStep: nextStep()
    case .prevStep: prevStep()
    case .toggleListening: toggleListening()
    case .copyPrompt: copyNextPrompt()
    case .restart: restart()
    case .recall: showRecall()
    case .larger: setScale(scale + 0.1)
    case .smaller: setScale(scale - 0.1)
    case .toggleScreens: showImages.toggle()
    case .largerScreens: setScreenScale(screenScale + 0.25)
    case .smallerScreens: setScreenScale(screenScale - 0.25)
    case .openScript: importing = true
    case .useBuiltInScript: open(Self.defaultScript)
    case .togglePause: togglePause()
    case .slower: changeRate(by: -0.25)
    case .faster: changeRate(by: 0.25)
    case .back10: skip(-10)
    case .ahead10: skip(10)
    }
  }

  /// A pinch: `magnification` is relative to the size the gesture started at, `base`.
  func pinch(_ magnification: CGFloat, from base: CGFloat) { setScale(base * magnification) }

  private func setScale(_ s: CGFloat) {
    scale = min(Self.scaleRange.upperBound, max(Self.scaleRange.lowerBound, s))
  }

  /// A pinch on the screenshots, like `pinch` for the text.
  func pinchScreens(_ magnification: CGFloat, from base: CGFloat) { setScreenScale(base * magnification) }

  private func setScreenScale(_ s: CGFloat) {
    screenScale = min(Self.screenScaleRange.upperBound, max(Self.screenScaleRange.lowerBound, s))
  }

  // MARK: - Moving by hand

  func nextLine() { tracker.nextUnit() }
  func prevLine() { tracker.prevUnit() }
  func nextStep() { tracker.nextStep() }
  func prevStep() { tracker.prevStep() }
  func jump(toUnit u: Int) { tracker.jump(toUnit: u) }

  func tapped(_ item: Item) {
    if let u = item.unit { tracker.jump(toUnit: u); return }
    if let u = item.nextUnit { tracker.jump(toUnit: u) }
  }

  /// Back to the top, with the clock reset (it restarts at once if listening).
  func restart() {
    tracker.reset()
    nudge.reset()
    clock.reset(now: Date(), running: mic.running)
  }

  /// Copies the prompt (the first `code` span) of the action to do now or next.
  func copyNextPrompt() {
    guard let item = script.items.first(where: { $0.kind == .action && [.now, .next].contains(actionState($0)) && Self.code(in: $0.text) != nil }),
          let code = Self.code(in: item.text) else {
      say("No prompt to copy here")
      return
    }
    copy(code)
  }

  func copy(_ text: String) {
    Platform.copy(text)
    say("Copied: \(text.prefix(48))…")
  }

  private func say(_ text: String) {
    flash = text
    DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) { [weak self] in
      if self?.flash == text { self?.flash = nil }
    }
  }

  static func code(in markdown: String) -> String? {
    guard let a = markdown.firstIndex(of: "`") else { return nil }
    let rest = markdown[markdown.index(after: a)...]
    guard let b = rest.firstIndex(of: "`") else { return nil }
    return String(rest[..<b])
  }

  // MARK: - What to show

  var focus: Int { script.units.isEmpty ? 0 : min(tracker.focusUnit, script.units.count - 1) }

  /// How far through the current line you are, 0…1, by characters said.
  var focusProgress: CGFloat {
    guard !script.units.isEmpty else { return 0 }
    let n = script.units[focus].text.count
    return n > 0 ? CGFloat(tracker.saidPrefix(ofUnit: focus)) / CGFloat(n) : 0
  }

  var focusItem: Int { script.units.isEmpty ? 0 : script.units[focus].item }

  var currentStep: Int { script.units.isEmpty ? 0 : script.units[focus].step }

  func lineState(_ unit: Int) -> LineState { tracker.lineState(unit) }

  func actionState(_ item: Item) -> ActionState { tracker.actionState(item) }

  /// Whether the script has screenshots that can be found (a script opened on its own from Files
  /// on iPhone comes without them).
  var hasScreens: Bool {
    script.items.contains { $0.kind == .image && $0.imagePath.map(FileManager.default.fileExists) == true }
  }

  /// The screenshots for what you do next: those before the current line if you haven't started it,
  /// else those before the next line. With none there, the screen you should be on now.
  var screens: (label: String, items: [Item]) {
    let images = script.items.filter { $0.kind == .image && $0.imagePath != nil }
    guard !images.isEmpty, !script.units.isEmpty else { return ("", []) }
    let target = tracker.saidPrefix(ofUnit: focus) > 0 ? focus + 1 : focus
    let next = images.filter { $0.nextUnit == target }
    if !next.isEmpty { return ("NEXT SCREEN", Array(next.prefix(2))) }
    if let now = images.last(where: { ($0.nextUnit ?? Int.max) <= focus }) { return ("ON SCREEN NOW", [now]) }
    return ("", [])
  }

  /// An image's caption without its "Video 1:47.5:" prefix.
  static func caption(_ alt: String) -> String {
    alt.replacingOccurrences(of: #"^Video [0-9:.]+:\s*"#, with: "", options: .regularExpression)
  }

  func thumbnail(_ path: String) -> PlatformImage? {
    if let img = thumbnails[path] { return img }
    let img = PlatformImage(contentsOfFile: path)
    thumbnails[path] = img
    return img
  }

  // MARK: - Clock and pace

  var elapsed: TimeInterval {
    if playback != nil { return playTime }
    return clock.elapsed(now: now)
  }

  static func clock(_ t: Double) -> String {
    let s = Int(max(0, t).rounded())
    return String(format: "%d:%02d", s / 60, s % 60)
  }

  var stepLabel: String {
    guard !script.steps.isEmpty else { return scriptURL.lastPathComponent }
    let st = script.steps[currentStep]
    return "Step \(st.number)/\(script.steps.last?.number ?? 0) · \(st.title)"
  }

  /// "+0:40 · ends ≈ 10:40 · next: Step 9 by 6:15", coloured by how close the projected end is to the hard stop.
  var paceInfo: (text: String, color: Color)? {
    guard let pace else { return nil }
    let cp = pace.nextCheckpoint(currentStep: currentStep)
    let next = cp.map { " · \(Self.short($0.label)) by \(Self.clock($0.expected))" } ?? ""
    guard clock.hasStarted else { return ("plan \(Self.clock(pace.expectedClose))" + next, .white.opacity(0.5)) }
    let delta = elapsed - pace.expected(atToken: tracker.position)
    let projected = pace.projectedFinish(elapsed: elapsed, position: tracker.position)
    let sign = delta >= 0 ? "+" : "−"
    let color: Color = switch pace.level(projected: projected) {
    case .onTime: Color(red: 0.45, green: 0.85, blue: 0.5)
    case .tight: .orange
    case .over: Color(red: 1, green: 0.4, blue: 0.35)
    }
    return ("\(sign)\(Self.clock(abs(delta))) · ends ≈ \(Self.clock(projected))" + next, color)
  }

  static func short(_ label: String) -> String {
    String(label.split(separator: ",").first ?? Substring(label))
  }

  var cutSuggestion: String? {
    guard let pace, clock.hasStarted else { return nil }
    let projected = pace.projectedFinish(elapsed: elapsed, position: tracker.position)
    guard pace.level(projected: projected) != .onTime else { return nil }
    return pace.suggestedCut(currentStep: currentStep)
  }

  /// Taps the watch as each clock checkpoint passes, if behind or ahead, and keeps its readout current.
  private func checkPace() {
    WatchLink.shared.setPace(paceInfo?.text)
    guard let kind = nudge.update(checkpoints: script.checkpoints, step: currentStep, elapsed: elapsed,
                                  running: listenState == .listening) else { return }
    WatchLink.shared.nudge(kind)
  }

  /// ⋯ → Test the watch: three taps in 5 s, then one 7 s later, so there's time to lower the wrist.
  func testWatch() {
    if let problem = WatchLink.shared.problem { return say(problem) }
    say("Watch: 3 taps in 5 s, then 1")
    DispatchQueue.main.asyncAfter(deadline: .now() + 5) { WatchLink.shared.nudge(.behind) }
    DispatchQueue.main.asyncAfter(deadline: .now() + 12) { WatchLink.shared.nudge(.ahead) }
  }

  var statusLine: String {
    if let flash { return flash }
    if let notice { return notice }
    if let loadError { return loadError }
    switch listenState {
    case .unavailable(let msg): return msg
    case .off: return Platform.isMac ? "Not listening · ⌃⌥P to listen" : "Not listening · tap the mic to listen"
    case .listening:
      guard heardText.isEmpty else { return "…" + heardText }
      return mic.speechEngine == .analyzer ? "Listening (new recogniser)…" : "Listening…"
    }
  }
}
