# Puppeteer

Puppeteer is a floating teleprompter that listens. Give it your talk as one markdown file and it
works out where in it you are from what you say, showing the line you're on, what to do next and
what to say next. Speech is recognised on this Mac (Apple's on-device recogniser); no audio leaves
it or is saved.

```bash
bash support/make-app.sh          # builds it and installs /Applications/Puppeteer.app
open /Applications/Puppeteer.app  # or: open /Applications/Puppeteer.app --args --script talk.md
```

**The script.** `examples/example-script.md` is the format, and is itself a short talk about
Puppeteer — the app opens it until you open one of your own. Write yours anywhere you like
(a talk script is yours, and this repo is public): the app remembers the last one you opened,
`--script PATH` overrides for one launch, and `PUPPETEER_SCRIPT` is what the build scripts and
tests read. The `puppeteer-script` skill in this repo writes and checks these files.

```bash
export PUPPETEER_SCRIPT=~/talks/keynote.md
bash support/make-app.sh                           # bundles it as the app's default
python3 ../../puppeteer-script/scripts/check_script.py "$PUPPETEER_SCRIPT"   # parse + timing report
```

The bundle ids are still `dev.local.prompter` (Mac) and `dev.local.prompter.touch` (iPhone/iPad)
from before the rename, so the permissions you granted carry over. The code keeps the `Prompter`
module names (`PrompterCore`, `PrompterUI`); only the app is called Puppeteer.

The icon is `support/icon/icon.svg`. After editing it, `bash support/icon/make-icon.sh` renders the
Mac `.icns` and the iOS `AppIcon.png`; both are committed, so builds don't need that step.

## iPhone and iPad

The same app, full screen, for an iPhone or iPad propped beside the laptop or under the camera.

```bash
bash support/make-ios.sh          # build and install on the connected iPhone/iPad (unlock it first)
bash support/make-ios.sh iPhone   # pick a device by its model ("iPhone", "iPad") or name
```

A device new to your developer account is registered with it on its first build.

Or open it in Xcode: `xcodegen generate --spec ios/project.yml`, open `ios/Puppeteer.xcodeproj`,
pick your device and Run. It is signed for your team; the bundle id is `dev.local.prompter.touch`.

- **The script is built in**, with its screenshots, so rerun `make-ios.sh` after editing it. Which
  one travels is `PUPPETEER_SCRIPT`, or the example; `support/stage-script.sh` copies it and the
  screenshots it references into `ios/Script/` (gitignored) just before the build. To use another
  script without rebuilding, ⋯ → *Open a script…* picks a `.md` from Files (screenshots don't come
  with it).
- **The control bar** does what the Mac's ⌃⌥ hotkeys do: start of step, previous line, listen,
  next line, next step, and the "did I forget anything?" checklist; ⋯ has copy prompt, restart,
  text size and screenshots. A paired keyboard's arrows and space work too. Copy prompt reaches the
  Mac through Universal Clipboard.
- **The screen stays on** while the app is open.
- **To try it without talking**, play the practice recording on the Mac near the phone and tap
  the mic: it follows the recording through the phone's microphone.

## Apple Watch

The iPhone app brings a watch app that taps your wrist on pace. As you pass each clock checkpoint,
it taps three times if you're more than 30 s behind its time, once if more than 30 s ahead, and not
at all if on time (`PaceNudge`). It also shows the pace readout.

- **Only an iPhone can reach its watch.** With the iPad as your prompter, run Puppeteer on the
  iPhone as well and start both mics together; the iPhone follows you on its own and does the
  tapping.
- **Open Puppeteer on the watch before the talk** and leave it in front (don't press the crown): it
  keeps running with the screen off for up to an hour. Turn on Silent Mode so the taps make no sound.
- **⋯ → Test the watch** on the iPhone: three taps after 5 s, then one 7 s later.
- **Installing:** `make-ios.sh iPhone` puts it on the watch too when the Mac can reach the watch
  (raise it, or put it on its charger, which keeps it on Wi-Fi). Otherwise install it from the
  iPhone's Watch app (My Watch → Puppeteer); raise `CFBundleVersion` in `ios/project.yml` first so
  the watch takes it as an update, and if that install never finishes, delete the app from the
  watch and install again.
- The watch logs each tap, and whether its screen was on, to `Documents/watch.log`
  (`xcrun devicectl device copy from --domain-type appDataContainer --domain-identifier
  dev.local.prompter.touch.watchkitapp --source Documents/watch.log …`).

## How the code is laid out

- `PrompterCore`: script parsing, the tracker, coverage, pace and the trigger phrases. Foundation
  only, the same on every platform, and where all the tests are.
- `PrompterUI`: the app for every platform: the model, all the views, speech recognition, and the
  `Command` list every key, hotkey, menu item and button maps onto. `Platform.swift` holds the few
  differences (images, clipboard, the default script, audio conversion). `MacShell.swift` (the
  floating panel, hotkeys, menu, command line) and `TouchShell.swift` (full screen, control bar,
  Files) are the only platform-specific UI.
- `Sources/Puppeteer/main.swift` and `ios/Sources/App.swift`: one-line entry points.

## Using it

- **⌃⌥P starts listening.** The clock starts the first time you do. These shortcuts work from any app,
  so you never have to click into Puppeteer during the demo.
- **What you see:** every line is the same size, so nothing reflows. The line you're on has a teal
  bar, and the words you've said in it turn teal. The script rolls up smoothly as you speak: the
  reading line, about a third of the way down, moves through the current line as you say it, so the
  next line is already in place when you reach it. Below are the next action (amber, **DO** when
  it's time) and the next line. Lines for an agent wait have a blue bar. The screen pane (along the
  bottom of a tall window, down the side of a wide one) shows the screenshot for your next action.
  Along the bottom it is only as tall as its screenshots and captions, up to 42% of the window, and
  the script gets the rest.
- **Out of order:** it keeps track of which lines you've said, paraphrase included. A line you move
  past without saying keeps an amber bar and stays bright, and the header shows "N skipped". Go back
  and say it, and it's ticked off while the highlight stays where you'd got to. The amber marks only
  cover the step you're speaking in, so a finished step stops nagging. Moving forward by hand (⌃⌥↓,
  ⌃⌥→) counts the lines passed as done.
- **"Did I forget to cover anything?"** Ask that out loud (or "did I miss anything", "have I
  forgotten anything", the same with "we", or press ⌃⌥F) and a card lists the five lines you most recently moved past
  without saying, with their steps (wait-line filler, one-word asides and lines you skipped by hand
  are left out). Tick a line off once you've covered it, or to drop it; Continue closes the card,
  and so does a click or tap anywhere off it, or 10 seconds without moving the mouse over it or
  clicking.
- **When it's wrong:** ⌃⌥↓ / ⌃⌥↑ move a line, ⌃⌥→ goes to the next step, ⌃⌥← to the start of the
  step. Clicking any line also jumps there, and it carries on following you from there. Swiping up
  or down on the screenshots moves a line too, like ↓ and ↑: a finger on iPhone and iPad, two
  fingers on the Mac trackpad or a mouse-wheel notch, even while another app is in front. One
  swipe is one line, however long it is.
- **Text size:** pinch the script (on the Mac, on the trackpad), or ⌃⌥= / ⌃⌥− from any app; on an
  iPhone or iPad, ⋯ → Larger/Smaller text also works, and the menu stays open between taps. It
  ranges from 60% to 220% and is remembered.
- **Screenshot size:** pinch the screenshots, or on an iPhone or iPad ⋯ → Larger/Smaller
  screenshots (beside Screenshots on/off). It sets how much of the window the pane may take, from
  half to 1.75× the normal 42% of the height (or a third of the width, beside the script). On an
  upright iPhone one screenshot already fills the width, so only smaller shows a change there.
  Where you pinch decides what changes: the script's text or the screenshots, never both.
- **⌃⌥C copies the next prompt to paste** (the `code` in the next action), so steps 8, 9 and 15 are
  paste, not type.
- **The clock:** elapsed time, how far ahead or behind the script's checkpoints you are, when you'll
  finish at this rate, and the next checkpoint. If the projected finish passes 12:00 it turns amber,
  and the first running-late cut from the script that's still ahead appears.
- **Editing the script:** save the file and it reloads within a second, keeping your place.
  Quoted `>` lines are what it follows; `▸` lines are actions; `*Wait line…*` marks a wait block.
- **Screen sharing:** the window asks macOS to keep it out of screen captures (View → Visible in
  Screen Sharing turns that off). Check it with your actual call app before relying on it, or share
  only the browser window.

## Playing a recording into it

Run the app's binary from the repo root with `--play`:

```bash
P=/Applications/Puppeteer.app/Contents/MacOS/Puppeteer
$P --play ~/recordings/practice1.mkv                        # normal speed
$P --play ~/recordings/practice1.mkv --speed 1.5 --from 6:30
```

It plays the recording and feeds the prompter what Apple's recogniser heard in it, in time with the
audio, as if you were saying it live. While it plays (click the prompter window first):

| Key | |
| --- | --- |
| Space | pause / resume |
| `[` `]` | slower / faster, 0.5× to 4× in steps of 0.25, pitch kept |
| `,` `.` | back / ahead 10 s (going back rewinds the prompter too) |

- `--speed` and `--from` (seconds or `M:SS`) set where it starts; the keys change it from there.
- It needs a record of what was heard: `NAME-apple.jsonl` (or `NAME-words.json`), beside the
  recording or in `testdata/` (gitignored — a recording of a talk is yours). For a new recording,
  make one with `$P --replay RECORDING --out testdata/NAME-apple.jsonl` (about a third of the
  recording's length).
- `.mkv` and `.webm` screen recordings are converted once with ffmpeg and cached in
  `~/Library/Caches/dev.local.prompter`; the first start takes a few seconds longer.
- `--heard FILE` on its own (no `--play`) replays silently; `--heard` with `--play` picks the record.

## How it follows you

`Sources/PrompterCore/Tracker.swift`. Each new word, it aligns your last 14 words against the next
six lines, giving rare words more weight than common ones. It moves forward only when the new evidence
is strong enough for how far ahead the match is: one distinctive word moves it to the next line; a
jump of two or more lines needs several words and is only taken once the next words confirm it. Ad-libs
match nothing and silence brings no words, so it holds its place. After about 24 words with no match,
it searches further ahead.

## Testing

```bash
swift test                                                   # parser, tracker, pace
PUPPETEER_SCRIPT=~/talks/keynote.md swift test               # …and the suites that need a real talk script
.build/release/prompter-eval ~/talks/keynote.md testdata/practice1-apple.jsonl   # score the tracker
/Applications/Puppeteer.app/Contents/MacOS/Puppeteer --replay AUDIO --out PARTIALS.jsonl --speed 3
xcodebuild test -project ios/Puppeteer.xcodeproj -scheme PuppeteerTouch \
  -destination 'platform=iOS Simulator,name=iPad mini (A17 Pro)'   # real pinches (ios/UITests)
```

`prompter-eval` takes whisper.cpp word timings (`whisper-cli -ml 1 -sow -oj`) or the JSONL that
`--replay` writes from Apple's recogniser, and prints each move with the words that caused it. Run
`--replay` with `open -W -n /Applications/Puppeteer.app --args …` so macOS attributes the speech permission to
the app.

### Comparing recognisers

`--engine analyzer` replays through Apple's newer recogniser (SpeechAnalyzer with
SpeechTranscriber; iOS/macOS 26 on newer hardware) instead of the original one (`--engine apple`,
the default, which the live app uses). Replay at `--speed 1`; faster replays inflate the delay. On
an iPhone or iPad the replay runs from launch arguments, with paths in the app's Documents folder:

```bash
D=<device udid>; B=dev.local.prompter.touch
xcrun devicectl device copy to --device $D --domain-type appDataContainer --domain-identifier $B --source clip.wav --destination Documents/clip.wav
xcrun devicectl device process launch --device $D --terminate-existing $B --replay clip.wav --out analyzer.jsonl --engine analyzer --speed 1
# when Documents/analyzer.jsonl.done appears, copy the results back:
xcrun devicectl device copy from --device $D --domain-type appDataContainer --domain-identifier $B --source Documents/analyzer.jsonl --destination .
python3 support/compare-recognisers.py 88 apple.jsonl analyzer.jsonl
```

On the iPhone Air (iOS 27.2, 2 Dec 2026), on 90 s of practice 1: the original recogniser got 194 of
212 words with a median delay of 0.72 s; the new one 202 of 212 at 0.82 s: more accurate, about as
fast. So the live mic uses the new one wherever the device can run it (the iPhone Air; not this Mac
on macOS 15, and probably not the iPad mini 6), and the original everywhere else. "Listening (new
recogniser)…" shows which. If the new one fails to start, it falls back to the original.
