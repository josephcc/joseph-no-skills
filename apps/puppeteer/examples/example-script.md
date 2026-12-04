# Puppeteer — the example script

A short talk about Puppeteer, written in the format Puppeteer reads. It is what the app opens when
you haven't opened a script of your own, and it is the worked example for the `puppeteer-script`
skill. Copy it and write over it.

- **Quoted lines are what you say. `▸` lines are what you do.**
- **A line is one step of tracking.** Break a long sentence across two lines wherever you want the
  app to move with you; just leave each line a couple of distinctive words of its own, or it has
  nothing to recognise it by.
- *Wait lines* are elastic: stop as soon as the thing you are waiting for lands.
- **2:00 of written script, about 3:15 as spoken. Budget 3:30, hard stop 4:00** — you say about
  1.6× what is written, so the slack is for what you add on your feet, not for more material.
  `check_script.py` works this out for you, and says which checkpoints you can't reach.

---

# The script (steps 1–6)

## 1. Open

▸ **Prop the phone beside the laptop**, Puppeteer open on this script, and tap ▶ to listen.

> Hi. I want to show you a teleprompter that listens.
> It follows where you are in a script by what you say, so there is no pedal, and no timer to chase.
>
> Everything you are about to see runs on this device. No audio leaves it, and none of it is kept.

## 2. What it shows you

<img src="images/puppeteer-icon.png" alt="The Puppeteer icon: a marionette in a speech bubble" style="width:30%">

<sub>The app icon — a marionette, because the script pulls the strings.</sub>

▸ Point at the line in the middle of the panel, then at the box under it.

> The line you are on sits in the middle, and the words you have already said turn teal as you say them.
> Underneath it is the next thing to do — switch a window, click a button, paste a prompt.
>
> The script rolls as you talk, so the line you want is always where your eyes already are.

## 3. What a script is

▸ Open this file in an editor beside the app, so both are visible.

> A script is one markdown file: a heading starts a step, and a quoted line is a line to say.
> The app follows you a line at a time, which is why each line here is a single thought.
>
> An arrow line is a stage direction. It is never matched against your voice.

The app reloads the file about a second after you save it, and keeps your place.

## 4. Waiting for something slow

▸ Say the next line, then **start the build** and leave it running.

> Every demo has a moment where you press a thing and wait for a machine.

*Wait line (about 20 s on this laptop):*

> While that runs — the lines under a wait line are the ones you say into the gap.
> You stop as soon as the thing lands, wherever in them you have got to.
> The app knows they are filler, so stopping early is never held against you.

▸ When the build finishes, point at it and carry on.

## 5. When you drift

> If you say something that is not in the script, nothing moves: the app waits for you to come back.
>
> And if you skip a line, it remembers it.
> Ask out loud — did I forget to cover anything? — and it shows what you have not said, ranked by how much it carries.

▸ Say *"did I forget to cover anything?"* to open the checklist, then dismiss it.

## 6. Close

> The whole thing is one markdown file, a Swift package, and about three seconds of setup.
> Thanks — the link is on the last slide.

---

# Notes: timing and the room

## Timing

Checkpoints are read from the table below: the step you should have finished, when you should have
finished it, and when you are late enough to start cutting. The watch taps you three times when you
pass one behind, once when you pass one ahead.

### Clock checkpoints

The last column is when you would run past the 4:00 hard stop unless you cut something.

| When you finish | Expected | Cut if later than |
| --- | --- | --- |
| Step 2, the panel explained | 1:10 | 1:35 |
| Step 4, the build is done | 2:25 | 2:55 |
| Step 5, the checklist shown | 3:00 | 3:30 |
| Close | 3:15 | 3:45 |

### If you are running late

1. In step 3, cut the editor and say the two lines over the app (saves about 15 s).
2. Skip the drift demo in step 5 — say the sentence, don't show it (saves about 20 s).
3. If the build in step 4 has not landed by a minute, stop waiting: say you'll show it afterwards
   and go to step 5.

### If you are running early

Don't add material. The slack is for the machine being slow, and for what you say off-script.

## Before every run

- The app open on this script, listening, with the mic permission already granted.
- The build ready to start in step 4, and its window already in place.
- The phone on its charger, screen awake.
