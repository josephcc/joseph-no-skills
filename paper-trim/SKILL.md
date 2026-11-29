---
name: paper-trim
description: "Cut a LaTeX paper to a word limit with the author in control. Every cut already made and every further cut you propose is shown in a local viewer that renders the whole paper, with each change marked where it sits, so the author confirms or reverts each cut and accepts or rejects each proposal in context instead of reading fragments. A budget meter counts with texcount, as the paper's own count does. Every decision is reversible, and only the script writes the .tex files. Use when the user is trimming a paper to a word or page limit, asks to see, confirm or revert cuts that were made, wants proposals for more cuts to decide on, or asks how far a draft is over its limit, even if they don't name the tool."
argument-hint: [paper folder, plus what to do: import the cuts I made / propose more cuts / open the viewer / apply my decisions]
allowed-tools: Read, Write, Edit, Grep, Glob, Bash(python3:*), Bash(uv:*), Bash(bun:*), Bash(node:*), Bash(texcount:*), Bash(git:*), Bash(ls:*), Bash(wc:*), Bash(grep:*)
---

# Trimming a paper, with every cut reviewable

You help an author get a LaTeX paper under a word limit. **The author decides what goes.** You
make careful cuts and propose harder ones, but each one is theirs to keep or undo, and they judge
it in the paper as a reader will meet it, not as a fragment in a chat.

The work lives in a **review folder** (`review.json`, `edits.jsonl`, `groups.json`,
`inbox.jsonl`). `scripts/trim.py` is the only thing that writes the paper's `.tex` files or those
data files. The viewer (`app/server.mjs`) reads them, and each click runs `trim.py decide`,
which appends one operation to `inbox.jsonl`.

## The model, in one paragraph

An **edit** is two texts at one anchor, `old` and `new`, and `side` says which one is in the file
right now. A **group** is one decision, made of one or more edits. An **applied** group is a cut
already made (a trim pass). It starts on `new`, and the author **keeps** or **reverts** it. A
**proposed** group is a cut you suggest. It starts on `old`, and the author **accepts** or
**rejects** it. A decision only chooses a side, so every decision can be undone, including after
`apply` has written it. The latest decision per group wins. An applied edit inside an accepted
proposal is hidden with it (`inside`), and comes back when the proposal is rejected.

## Git is the record of what changed

**Never describe a change from recollection of having made it.** What a pass intended and what
landed in the files are different things, and the review's own data is a *derived* artifact: it
is proved against a revision once, at import, and nothing re-checks it afterwards. It drifts —
the folder gets rebuilt from sources, text arrives from a shared editor, a file is fixed by hand.

So the working order is:

1. **Make the cuts in the files**, and keep a list of them as you go: one entry per intended
   edit, each with a `why`. A `why` on every edit is what makes a decision take three seconds
   instead of thirty, and 200 of them is the difference between an evening and a week.
2. **Commit, and do not push.** The commit is the restore point and the thing every later claim
   is checked against. Pushing sends unreviewed prose to co-authors — and in an Overleaf-bridged
   clone they may pull it before the author has seen a word of it. Push after the review, not
   before. (If the author is the only person editing that project, this is a weaker rule — the
   cost is a revert, not a collision.)
3. **Import against that commit's parent.** `import-edits --base <rev>` replays the list and
   refuses unless the result is byte-identical to the files now, so the records are *proved*
   against git rather than trusted.
4. **`reconcile --base <rev>` before reporting anything** — a word count, an audit, a summary of
   what a pass did. It reverse-applies every applied cut and checks the result is the base, byte
   for byte. It is the only thing standing between "what the records say" and "what git says".
5. The author decides, then **push**.

Use the word-level diff for *auditing* and the group for *deciding*. A rewritten sentence is
several word-level changes but one thought: reverting half of "interactively progress from
exploring existing ideas from the literature **and**" → "move from exploring ideas in the
literature **to**" leaves ungrammatical text. Hence `import-diff --base <rev>`, which makes one
edit per word-level change, is the fallback for when no intent list exists — never the default.

## 1. Set up a review folder

```bash
T=~/.claude/skills/paper-trim/scripts/trim.py
python3 $T -d <paper>/trim init --paper <paper> --budget 12000 --title "Short name"
```

Put the folder next to the paper (or anywhere: `review.json` stores a relative path). If the paper
is a git clone of a shared editor (Overleaf), do not commit the folder without asking. It is
working state.

## 2. Import cuts that were already made

Two ways, both checked:

- **From the edit lists the pass used** (best: one decision per intended edit, with its reason).
  Each list is a JSON array of `[old, new]` or `{"old", "new", "why"}`, applied in order:
  ```bash
  python3 $T -d R import-edits --file 400-system.tex --edits pass1-system.json --base <git-rev> [--skip-missing]
  ```
  The script replays the list on the file at `<git-rev>` and refuses to import unless the result
  is byte-identical to the file now. An edit made inside an earlier edit's new text is composed
  into it. `--skip-missing` replays a pass that skipped an edit it could not place.
- **From git** when no lists exist: `import-diff --base <git-rev>` makes one applied edit per
  word-level change in every input file.

Word deltas come from `texcount` with the paper's `%TC:` directives. A file the paper's own count
never reads (an appendix inside `%TC:ignore`) counts zero, so text moved there is a saving.

## 3. A later round links to the one before it

```bash
python3 $T -d R2 init --paper <paper> --budget 12000 --title "trim 2" --previous R1
```

A round is a **new folder**: the previous round's groups are all decided, and
mixing new proposals into them makes the list unreadable. `--previous` is what
carries the author's judgement forward — without it the next pass starts blind
and will propose what they already turned down.

## 4. Read what the author already decided

```bash
python3 $T -d R history                       # every decision, in the order it was made
python3 $T -d R history --only revert,reject  # just where they overruled you
python3 $T -d R history --json                # the same, for a script
```

**Do this before proposing anything.** `--only revert,reject` is the record of
their judgement: the cut, the wording you had, and their reason where they gave
one. Proposing again what they have already turned down is the main way a
second pass wastes their time, and their reasons generalise — "the hedge was
load-bearing" is a rule about hedges, not a note about one sentence.

`history --chain` walks back through every linked round, oldest first.

The author attaches a reason from the viewer after a revert or a reject (it is
optional, and never stands between them and the next decision), or you can
write one with `note GROUP --text "..."`. The decision itself is in
`inbox.jsonl`, append-only, so a mind changed later is in the record too.

**`propose` enforces this, it is not advice.** A proposal whose `old` text the
author restored or refused in an earlier round is refused outright, naming the
decision it would overturn. Whitespace is flattened for the comparison, so a
re-wrapped paragraph still matches.

### Asking again

Sometimes the right thing really is to ask again — the budget moved, or the
section was rewritten around it. Then set `"reconsider": true` on the proposal
with a `"why"` saying **what changed since**:

```json
[{"title": "§1: the worked example, again", "reconsider": true,
  "why": "the Discussion now carries this point, so the example is the second telling",
  "edits": [{"file": "100-intro.tex", "old": "<exact live text>", "new": ""}]}]
```

`propose` refuses a reconsider with no `why`, and holds reconsiders to **8% of
what the round proposes** — a rate, not a count, so a pass over a whole paper
may fairly revisit more than a pass over one section. It is counted over the
WHOLE round, not one `propose` call, or the limit is dodged by proposing one
reconsider at a time. Roughly: 13 proposals carry 1, 25 carry 2, 200 carry 16.

The rate is the point: reopening everything is the first pass again, and it
teaches the author their decisions do not stick. If a pass is too small to
carry the reconsider you want, that is the rule working — bring more genuinely
new cuts, or let it go.

The viewer shows such a proposal as **"Asked again"** — an amber banner naming
the round they settled it in and quoting their own reason back, and an `again`
chip on its row in the list. They never meet it as if it were new.

## 5. Propose further cuts

Write proposals as JSON and load them with `python3 $T -d R propose --json proposals.json`:

```json
[{"title": "§5.2: move the worked examples to an appendix", "category": "move",
  "why": "One line on what is lost, and anything elsewhere that leans on it.",
  "edits": [
    {"file": "500-eval.tex", "old": "<exact live text>", "new": "<a pointer sentence, or empty>"},
    {"file": "999-appendix.tex", "before": "\\section{Prompts}", "insert": "\\section{Examples}\n\\label{app:examples}\n<the moved text>\n\n"}
  ]}]
```

- `old` must match exactly one place in the live (uncommented) text. Slice it from the file with
  a script, never retype it. An edit is `{old, new}`, or `{after|before, insert}` for an insertion.
- A proposal may contain applied edits but may not cut through one. If a pass-1 edit ends inside
  your span, widen the span to contain it (and restate its new text in your `new`).
- Keep the paper building. A cut that removes a `\label` someone `\ref`s must also edit the `\ref`
  in the same group, and a figure or table must still be referenced from the text. Keep a label
  in place when you shorten the text around it.
- Prefer moves to an uncounted appendix over deletions when the content matters. Insert new
  appendix sections after any that the author's other documents cite by letter.
- Respect the project's frozen content (tables, numbers, sections its CLAUDE.md says not to touch).
- If the project has a voice checker, run it on every `new` text before proposing.
- `why` is one or two sentences: what the paper loses, and what elsewhere depends on it.
- Order proposals as they appear in the paper. Offer more than the gap, so the author can choose.

## 6. Open the viewer

```bash
node ~/.claude/skills/paper-trim/app/server.mjs <review-folder>
```

The first run installs and builds the app with bun. One daemon on port 47831 serves every review
folder (`--status`, `--stop`). Tell the author:

- the whole paper is rendered, the appendix too, with captions and footnotes marked as uncounted;
- struck red is text leaving the paper, green is text the cut put in, yellow is what a proposal
  would cut, and a dashed box is what it would put there instead;
- click any change or a row on the left. Keys: `y`/`x` decide and move on, `n` jumps to the next
  undecided, `u` undoes the last decision, `f` shows the paper as it will read. The panel on the
  right shows a rewrite word by word above its full before and after;
- **Write to paper** runs `apply` on the `.tex` files. Nothing reaches the paper before that.

**Agent** in the header (with a count when threads are open) opens a panel
carrying **your own local Claude**, connected through this repo's
webmcp-bridge, with three tools on the page: `get_state` (budget, counts, open
threads, what is selected), `list_threads` (the comments waiting on you) and
`open_group` (scroll the author to one decision). So the author can answer a
proposal by talking to you in the page rather than switching to a terminal. If
the panel says the page is waiting to be approved, the daemon opened a tab
asking; it connects by itself once they allow it there.

The panel's header names the **model** answering there and offers the ones the
adapter supports, so the author can drop to a cheaper one for a mechanical
pass without starting a new chat. The choice lasts for that thread: a reload
opens a new one and returns to the default.

## 7. After they decide, and what they say back

```bash
python3 $T -d R status              # counts, decisions, words now and projected
python3 $T -d R apply --dry-run     # what apply would change
python3 $T -d R apply               # the page's "Write to paper" does the same
python3 $T -d R verify              # edits whose text changed outside the review
python3 $T -d R reconcile --base X  # do the records still match what git says changed?
```

The author does not only keep and revert. Three things come back at you, and
the review is only as good as your answers to them.

**They reword a cut.** "Use my wording…" on any edit replaces what your cut
says with their own text — raw LaTeX, because a span can carry `\cite` and
`\ref`. It is not a third option on the side: their wording *becomes* the
edit's new side, so it stays one decision and reverting still restores the
paper's original rather than their amendment. Your text is kept in `new_was`,
which is how `history` can still show what you proposed against what they
wrote. `amend EDIT --text "..."` does the same from the shell. An edit hidden
inside an accepted proposal cannot be amended until that proposal is rejected —
its text is not in the paper to change.

An amendment is queued, not written: the page shows it at once (marked queued),
but it reaches the paper, and the word count, only on `apply`. `amend` refuses
wording that would break the paper — a bare `%`, a citation number as the PDF
prints it (`[34]` where the span has a `\cite`), braces that no longer balance —
and gives the wording the whitespace at the edges of the span it replaces. Those
failures all come from copying the rendered page, so for a cut that deletes its
span the box starts from the original's LaTeX rather than empty. To reword a
proposal yourself, amend it: `propose` refuses a second proposal over the same
span, even a rejected one.

**They comment on a proposal**, and that is a thread waiting on you:

```bash
python3 $T -d R threads                                  # what they asked for
python3 $T -d R reply <thread-id> --text "..." --resolve # what you did about it
```

Read `threads` whenever you come back to a review. A comment changes no text,
so `apply` deliberately leaves it open — it is owed an answer, not a decision.
Revising a proposal that is **already accepted and written into the paper is a
reject-and-re-propose**: reject it, `apply` so the paper goes back to what it
said, and only then propose the new wording. Never rewrite accepted text in
place; the author agreed to the words they read, not to whatever replaced them.
Resolve the thread only once the new proposal exists, and name it in the reply.

**They say why**, after a revert or a reject — see §4; those notes are what a
later round reads.

`verify` and `reconcile` answer different questions. `verify` asks whether each edit can still
be found where it says it is. `reconcile` asks whether the records, taken together, account for
the *whole* difference from a revision — it catches text that changed with no edit to explain
it, which `verify` cannot see. Run it before you report a number or write an audit; it exits
non-zero and names the first differing character when the records fall short.

It compares the trim pass against `--base`, so it refuses while an accepted proposal is applied
(that text is in no revision of the base) and skips cuts the author reverted (those already hold
the base text).

`apply` refuses to write while any edit it needs is **stale**, meaning its text changed
outside the review (an edit pulled from Overleaf). `verify` lists them. Then rebuild the paper,
recount (`texcount -inc -sum main.tex` from the paper folder), and commit only when asked.

## Seams worth knowing

- Positions are character offsets kept current by `apply`. Each edit also stores 40 characters of
  context on each side, so an edit re-anchors after unrelated changes to its file.
- `render` parses the LaTeX itself: sections, lists, figures, tables, `\cite` and `\ref` numbers
  from `main.aux`, macros defined with `\newcommand` in the main file, `%TC:macro … [ignore]` notes.
  A `\ref` to a label that is not built yet shows `??` until the paper is compiled again.
- The daemon only reads, and runs the script for every change. Locks follow thematic-analysis's
  protocol (`.inbox.lock`, `.apply.lock`), and `apply` only marks the operations it read as applied.
