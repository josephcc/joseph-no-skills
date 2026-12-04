import Foundation
@testable import PrompterCore

/// A small script in the same markdown dialect as examples/example-script.md.
let fixtureMarkdown = """
# A demo script

Intro text that is not part of the script.

---

# The script (steps 1–4)

## 1. Open

<img src="snaps/one.jpg" alt="Video 0:04.0: the empty canvas &quot;start&quot;" style="width:80%">

<sub>Video 0:04.0 — the empty canvas.</sub>

Open: <https://example.com/?job=one>

▸ Start on the empty canvas with the tutorial card showing.

> Hi, I'm Joseph.
> I'm here to show you what using the system looks like with a quick demo.
>
> So the first step of using the system is to come up with a query about a pathway.

## 2. What a large graph looks like

▸ Click the counts under the title to open **Graph Summary**.

> This is one of our bigger graphs, the upper end of what the system builds today.
> The agent read about 2,700 papers, and extracted about 2,000 concepts.

▸ Close the summary.

## 3. Build the canvas from two themes

▸ **Paste**, don't type: `Help me build out my canvas`

> I'll ask it to build out two of them: calcium to mitochondria, and amyloid beta upstream.

*Wait line (about 20 s in practice 1):*

> Because the agent can see every extracted triple,
> it proposes the specific triples that fit what I asked for.

▸ Click **Add** on each card as it lands.

> I'll just add everything here for the demo.
> But you can imagine you might be a little more selective.

## 4. Close

> That's the demo. Thanks, and I hope you'll try it today.

---

# Notes: timing

### Clock checkpoints

| When you finish | Expected | Cut if later than |
| --- | --- | --- |
| Step 2, the summary | 1:00 | 2:00 |
| Close | 3:00 | 4:30 |

### If you are running late

1. Skip step 3's second card (saves about 10 s).
2. If the agent is slow in steps 2 to 3, stop waiting
   and jump to step 4.

### If you are running early

Don't add material.
"""

func fixtureScript() -> Script {
  Script.parse(fixtureMarkdown, baseDir: URL(fileURLWithPath: "/tmp/demo"))
}

/// Feeds `text` to the tracker one heard word at a time, the way partial speech results arrive.
struct Speaker {
  var tracker: Tracker
  var heard: [String] = []
  var focusLog: [Int] = []

  init(_ script: Script, config: TrackerConfig = TrackerConfig()) {
    tracker = Tracker(script: script, config: config)
  }

  mutating func say(_ text: String) {
    for w in TextNorm.heardWords(text) {
      heard.append(w)
      tracker.update(heard: heard, total: heard.count)
      focusLog.append(tracker.focusUnit)
    }
  }

  var focus: Int { tracker.focusUnit }
}
