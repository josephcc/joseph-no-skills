// Prompter: a floating teleprompter that listens and follows your place in a script-v2.md style
// script, reminding you of the next thing to say and do.
//
//   Prompter [--script PATH]
//   Prompter --play AUDIO [--heard STREAM] [--speed 1.5] [--from 6:30]
//       plays a recording with what the recogniser heard in it (found beside the audio or in
//       testdata/ as NAME-apple.jsonl), as if it were said live. Space pauses, [ ] change speed,
//       , . jump 10 s.
//   Prompter --replay AUDIO --out PARTIALS.jsonl [--speed 3]
//       runs a recording through Apple's recogniser and writes what it heard, for --play.
import AppKit
import Foundation

let args = CommandLine.arguments
func arg(_ name: String) -> String? {
  guard let i = args.firstIndex(of: name), i + 1 < args.count else { return nil }
  return args[i + 1]
}

if let audio = arg("--replay") {
  guard let out = arg("--out") else { Replayer.fail("--replay needs --out PARTIALS.jsonl") }
  let r = Replayer(audio: URL(fileURLWithPath: audio), out: URL(fileURLWithPath: out),
                   speed: arg("--speed").flatMap(Double.init) ?? 3)
  r.run()
  withExtendedLifetime(r) { RunLoop.main.run() }
} else {
  let app = NSApplication.shared
  let delegate = MainActor.assumeIsolated { AppDelegate() }
  MainActor.assumeIsolated {
    delegate.scriptArg = arg("--script").map { URL(fileURLWithPath: $0) }
    delegate.startLine = arg("--line").flatMap(Int.init)
    delegate.playAudio = arg("--play").map { URL(fileURLWithPath: $0) }
    delegate.playHeard = arg("--heard").map { URL(fileURLWithPath: $0) }
    delegate.playSpeed = arg("--speed").flatMap(Double.init) ?? 1
    // --from accepts seconds or M:SS.
    delegate.playFrom = arg("--from").map { v in
      v.split(separator: ":").reduce(0.0) { $0 * 60 + (Double($1) ?? 0) }
    } ?? 0
  }
  app.delegate = delegate
  app.setActivationPolicy(.regular)
  app.run()
}
