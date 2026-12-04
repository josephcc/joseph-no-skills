// Replays a recorded word stream through the tracker and prints where it followed the speaker.
//
//   prompter-eval SCRIPT.md STREAM [--quiet]
//
// STREAM is either whisper.cpp JSON with word timings (whisper-cli -ml 1 -sow -oj), or the JSONL of
// partial results that `Puppeteer --replay` writes from Apple's recogniser.
import Foundation
import PrompterCore

func clock(_ t: Double) -> String { String(format: "%d:%04.1f", Int(t) / 60, t.truncatingRemainder(dividingBy: 60)) }

let args = CommandLine.arguments
guard args.count >= 3 else {
  FileHandle.standardError.write("usage: prompter-eval SCRIPT.md STREAM [--quiet]\n".data(using: .utf8)!)
  exit(2)
}
let quiet = args.contains("--quiet")
let scriptURL = URL(fileURLWithPath: args[1])
let script = Script.parse(try String(contentsOf: scriptURL, encoding: .utf8), baseDir: scriptURL.deletingLastPathComponent())
let events = try Recorded.load(args[2])

var cfg = TrackerConfig()
cfg.explain = true
if let i = args.firstIndex(of: "--cover"), i + 1 < args.count, let f = Double(args[i + 1]) { cfg.coverFraction = f }
if let i = args.firstIndex(of: "--skip-words-from"), i + 1 < args.count, let n = Int(args[i + 1]) { cfg.skipNeedsWordsFrom = n }
var tracker = Tracker(script: script, config: cfg)
var feed = HeardFeed()
var focus = tracker.focusUnit
var visited = Set([focus])
var stepEntered: [Int: Double] = [script.units.first?.step ?? 0: 0]
var bigJumps = 0
var lostEpisodes = 0
var wasLost = false
var maxSkipped = 0
var lastSkipped = 0

for e in events {
  feed.apply(e)
  tracker.update(heard: feed.buffer.tail(40), total: feed.buffer.total)
  if args.contains("--skips"), tracker.skipped.count != lastSkipped {
    print("\(clock(e.t))  skipped \(tracker.skipped.map { "u\($0)" }.joined(separator: " "))  (focus u\(tracker.focusUnit))")
  }
  lastSkipped = tracker.skipped.count
  maxSkipped = max(maxSkipped, tracker.skipped.count)
  if tracker.lost && !wasLost { lostEpisodes += 1 }
  wasLost = tracker.lost
  let f = tracker.focusUnit
  guard f != focus else { continue }
  let jump = f - focus
  if jump >= 3 { bigJumps += 1 }
  let u = script.units[f]
  if stepEntered[u.step] == nil { stepEntered[u.step] = e.t }
  visited.insert(f)
  if !quiet {
    let mark = jump >= 3 ? " <<jump" : jump < 0 ? " <<back" : ""
    print("\(clock(e.t))  s\(script.steps[u.step].number)  u\(f)  +\(jump)  \(String(format: "%.1f", tracker.lastScore))  \(u.text.prefix(70))\(mark)")
    if jump >= 2 { print("           [\(tracker.lastExplanation)]") }
  }
  focus = f
}

print("\n=== \(args[2].split(separator: "/").last ?? "")")
print("lines visited: \(visited.count) of \(script.units.count); jumps of 3+ lines: \(bigJumps); lost episodes: \(lostEpisodes)")
print("ended on step \(script.steps[script.units[focus].step].number), line \(focus) of \(script.units.count - 1)")
print("step entered at: " + script.steps.indices.map { i in
  "\(script.steps[i].number)@\(stepEntered[i].map(clock) ?? "—")"
}.joined(separator: "  "))
let missed = script.units.indices.filter { !visited.contains($0) }
print("never in focus (\(missed.count)): " + missed.map { "u\($0)/s\(script.steps[script.units[$0].step].number)" }.joined(separator: " "))
let unsaid = script.units.indices.filter { !tracker.isCovered($0) }
print("never counted as said (\(unsaid.count)); most shown as skipped at once: \(maxSkipped)")
if args.contains("--unsaid") {
  for u in unsaid { print("  u\(u)/s\(script.steps[script.units[u].step].number)  \(script.units[u].text.prefix(90))") }
}
