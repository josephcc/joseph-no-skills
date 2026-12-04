---
name: puppeteer-script
description: "Write, edit and check a talk script for Puppeteer, the voice-following teleprompter in this repo (apps/puppeteer). Turns a talk, demo or walkthrough into the markdown it reads — steps, lines to say, stage directions, wait lines, screenshots, clock checkpoints and running-late cuts — and checks that it parses into what you meant, with a per-step timing estimate against the time you actually have. Use when someone is writing or revising a talk or demo script for Puppeteer, wants one made from their notes or slides, asks to retime it, cut it to fit a slot, add or reorder steps, add screenshots, set its checkpoints, or asks why the prompter doesn't follow them through part of it."
argument-hint: [the script file, plus what to do: write one from these notes / cut it to 12 minutes / add a step / check it]
allowed-tools: Read, Write, Edit, Grep, Glob, Bash(python3:*), Bash(ls:*), Bash(bash:*), Bash(open:*)
---

# Writing a script Puppeteer can follow

Puppeteer (`apps/puppeteer`) is a teleprompter that listens: it follows where you are in a talk
from what you say. Its input is one markdown file. This skill writes those files, edits them, and
checks them — because every mistake in this format fails *quietly*. A script with no
`# The script` heading parses into one where your notes are steps. A checkpoint row with `1m`
instead of `1:00` doesn't error; the clock just loses that checkpoint. A line with no distinctive
words in it reads fine on the page and the tracker can never land on it.

**The whole format is in `apps/puppeteer/examples/example-script.md`** — a short talk about
Puppeteer, written in the dialect it documents. Read it before writing one. The parser it has to
satisfy is `apps/puppeteer/Sources/PrompterCore/Script.swift`.

---

## Step 0 — Preconditions

- **The script file.** One markdown file, anywhere. A talk script is the author's, and lives
  outside the repo if the repo is public; `PUPPETEER_SCRIPT` is how the app and its build scripts
  are pointed at it.
- **The checker**, which needs nothing but `python3`:
  ```bash
  python3 puppeteer-script/scripts/check_script.py path/to/talk.md
  ```
- **Ask for the time budget before writing anything** — the length of the slot, and whether it is
  hard (a session chair) or soft. Everything in Step 4 depends on it, and a script written without
  one is almost always too long.

## The format

Everything the app reads sits under a heading that says **the script** (`# The script (steps 1–6)`),
and ends at the next `#` heading. Everything above and below is notes for the speaker — except the
two tables in Step 4, which are read from the notes on purpose.

| You write | It becomes | Notes |
|---|---|---|
| `## 7. Let the agent work` | a **step** | Numbered 1…n, no gaps. Checkpoints find a step by its number. |
| `> One line to say.` | a **line to say** | The unit of tracking. One `>` line is one position in the talk. |
| `>` on its own | a paragraph break | Not a line. |
| `▸ Click **Build**, then wait.` | a **stage direction** | Shown in its own box, never matched against your voice. Markdown is kept. |
| `*Wait line (about 20 s):*` | a **wait label** | The `>` lines under it are filler for the gap: say as many as you need, stop when the thing lands. |
| `<img src="shots/x.jpg" alt="…">` | a **screenshot** | `src` is relative to the script file. `alt` is the caption. |
| anything else | a **note** | Visible in the panel, never said. An indented line continues the note or direction above it. |

Four rules that are not obvious from the table:

1. **Nothing before the first `##` step is ever shown.** Lines to say above it are dropped silently.
2. **`**bold**` and `` `code` `` are stripped from lines to say**, so write them for the ear, not the page.
3. **A line needs two distinctive words of its own.** The tracker moves on content words (it ignores
   about 180 common ones), so "I can add any of them from here." is a line it can never land on by
   itself. Fold a line like that into its neighbour.
4. **Neighbouring lines that are near-copies of each other** both track fine, but the app can no
   longer tell which one you said — so its "did I forget anything?" list stops being reliable there.

Breaking a long sentence across two `>` lines is fine and often right: it is how you make the
prompter move with you mid-sentence. Just leave each line something of its own to recognise.

## Step 1 — Get the shape of the talk first

Before any prose, agree the **steps**: one per thing the speaker does or shows, in order, with a
one-line title. For a demo, a step is usually "a window changes" or "a panel opens". 10–20 steps is
normal for a 15-minute demo. Write the step headings and the `▸` directions first, then fill in the
lines to say — directions are what the speaker is *doing*, and the words follow from them.

## Step 2 — Write the lines

- **Write what will be said out loud**, not what reads well. Contractions, short clauses, no
  parentheses, no bullet syntax inside a line.
- **One line per thought, and break where you want the prompter to move.** A line that takes more
  than ~8 seconds to say leaves the highlight sitting still too long.
- **Put the directions where they happen**, between the lines they sit between, so the panel shows
  the right "next action" at the right moment.
- **Wait lines** go wherever the speaker has to wait for a machine. Give each wait 2–4 filler lines
  and say in the label how long the wait really is (time it in a rehearsal; don't guess).
- **Screenshots** help the speaker recognise what should be on screen. Caption them with what they
  are, and keep the files beside the script — they are copied into the app at build time, by the
  path the script uses.

## Step 3 — Check it, every time

```bash
python3 puppeteer-script/scripts/check_script.py talk.md
```

It parses the file exactly as the app does and reports:

- **errors** — the app would read something you did not mean: lines above the first step, step
  numbers with a gap, a missing screenshot, a checkpoint row it can't read or one that names a step
  that isn't there, a checkpoint that cuts before it is due. **Fix every error.** Exit code is 1
  while any remain.
- **warnings** — lines the tracker can't land on, lines that are near-copies of each other, a wait
  with nothing to say into it, a step with nothing to say at all.
- **the timing table** — per step: lines, words, and an estimate; then every checkpoint with the
  time you would actually reach it.

Run it after every edit, and quote the per-step table back to the author when they ask what to cut:
it says where the time is.

## Step 4 — Time it, and set the clock

**You say about 1.6× what you wrote.** That is measured, not a guess: across real runs of a
15-minute demo, the spoken time came to 1.6–1.7× the written words at 150 wpm. The checker's
default is `--wpm 150 --expansion 1.6`; pass the author's own numbers if they have rehearsal data
(`--expansion 1.7` for someone who ad-libs).

Then write the two tables in the notes, which the app reads:

```markdown
### Clock checkpoints

| When you finish | Expected | Cut if later than |
| --- | --- | --- |
| Step 4, the triple is open | 3:40 | 4:40 |
| Close | 14:30 | 15:30 |

### If you are running late

1. Skip the recap at the close (saves about 15 s).
2. In step 11, zoom out and skip the Organize (saves about 15 s).
```

- A row is `| Step N, what is done | m:ss | m:ss |`, or `| Close … |` for the end. Anything else in
  that table is ignored silently — this is the single most common way to lose a checkpoint.
- **Expected** is where the speaker should be; **cut if later than** is when they would run past the
  hard stop. The watch taps three times when a checkpoint is passed more than 30 s late, once when
  more than 30 s early — so set these where the speaker *really* lands, or every checkpoint taps.
- The running-late list is shown in the app when the projected finish runs long. Each cut needs the
  step it is in and roughly what it saves.

## Editing a script that exists

- **Read the whole file first.** Step numbers, checkpoint rows and running-late cuts all name each
  other; changing one in isolation is what breaks scripts.
- **Adding or removing a step** means renumbering every step after it *and* every checkpoint and cut
  that names one. The checker catches the numbering; it cannot know a cut's prose is now wrong.
- **Cutting to fit:** cut whole lines, not words inside them — the written words are only 60% of
  the spoken time, so trimming adjectives saves almost nothing. The per-step table says which steps
  are expensive. Offer the author the two or three fattest steps and let them choose.
- **Retiming** after a rehearsal: put the real elapsed times into the checkpoint table rather than
  the planned ones, so the watch taps mean something.
- The Mac app reloads the file about a second after it is saved, keeping its place, so the author
  can edit while it is open. **iPhone and iPad builds carry the script**, so those need
  `bash support/make-ios.sh` again after an edit.

---

> Provenance: the format, and every rule above about what fails quietly, comes from the 17-step,
> 14-minute conference demo script Puppeteer was built for. The checker was written against it:
> it reports no errors there, and the one warning it does raise is a real line the tracker can't
> land on.
