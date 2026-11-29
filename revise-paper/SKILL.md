---
name: revise-paper
description: "Review a revision of a LaTeX paper with the author in control, change by change, in a local viewer that renders the whole paper (and a response letter beside it) with every change marked where it sits. Changes already made, by a trim pass, an R&R revision, a copyedit or citation fixes, are kept or reverted, and further changes you propose are accepted or rejected in context instead of read as fragments in a chat. The author can reword any change or comment to have you revise it, every decision is reversible, and only the script writes the files. A texcount meter tracks a word limit when there is one. Use when the user is revising a paper: responding to reviewers, writing or checking a response letter, trimming to a word or page limit, asking to see, confirm or revert changes that were made, wanting proposed edits to decide on, or asking how far a draft is over its limit, even if they don't name the tool."
argument-hint: [paper folder, plus what to do: import the changes I made / propose changes / open the viewer / apply my decisions]
allowed-tools: Read, Write, Edit, Grep, Glob, Bash(python3:*), Bash(uv:*), Bash(bun:*), Bash(node:*), Bash(texcount:*), Bash(git:*), Bash(ls:*), Bash(wc:*), Bash(grep:*)
---

# Reviewing a revision of a paper, change by change

You help an author revise a LaTeX paper: trimming it to a limit, revising it for reviewers,
copyediting it, fixing its citations, writing the response letter. **The author decides what goes
in.** You make changes and propose more, but each one is theirs to keep or undo, and they judge it
in the paper as a reader will meet it, not as a fragment in a chat.

**What they asked for is the review.** Asked to set up their own pass, or to fix R2's points, load
exactly that. What you notice beyond it (a typo next door, spellings their pass missed, a venue
name to match) goes in your reply as a short list they can say yes to, and nothing of it goes
in the review until they do: a proposal they did not ask for, mixed into their pass, is one more
decision to make before they reach the ones they came for.

| The pass | What it is | Read |
|---|---|---|
| Trim to a limit | cuts, moves into an uncounted appendix, against a word budget | §5.1 |
| Revise for reviewers (R&R) | one change per reviewer point, and the response letter beside the paper | §5.2 |
| Copyedit and fix | typos, citations, consistency, each its own small decision | §5.3 |

A review may mix them; the machinery is the same.

The work lives in a **review folder** (`review.json`, `edits.jsonl`, `groups.json`,
`inbox.jsonl`). `scripts/revise.py` is the only thing that writes the paper's files or those data
files. The viewer (`app/server.mjs`) reads them, and each click runs `revise.py decide`, which
appends one operation to `inbox.jsonl`.

## The model, in one paragraph

An **edit** is two texts at one anchor, `old` and `new`, and `side` says which one is in the file
right now. A **group** is one decision, made of one or more edits, in one file or several. An
**applied** group is a change already made (a revision pass). It starts on `new`, and the author
**keeps** or **reverts** it. A **proposed** group is a change you suggest. It starts on `old`,
and the author **accepts** or **rejects** it. A decision only chooses a side, so every decision
can be undone, including after `apply` has written it. The latest decision per group wins. An
applied edit inside an accepted proposal is hidden with it (`inside`), and comes back when the
proposal is rejected. A proposal another one **replaces** is closed: it stays in the record and
leaves the decisions.

## Git is the record of what changed

**Never describe a change from recollection of having made it.** What a pass intended and what
landed in the files are different things, and the review's own data is a *derived* artifact: it
is proved against a revision once, at import, and nothing re-checks it afterwards. It drifts —
the folder gets rebuilt from sources, text arrives from a shared editor, a file is fixed by hand.

So the working order is:

1. **Make the changes in the files**, and keep a list of them as you go: one entry per intended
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
   what a pass did. It reverse-applies every made change and checks the result is the base, byte
   for byte, and checks that every other file of the revision is unchanged. It is the only thing
   standing between "what the records say" and "what git says".
5. The author decides, then **push**.

Use the word-level diff for *auditing* and the group for *deciding*. A rewritten sentence is
several word-level changes but one thought: reverting half of "interactively progress from
exploring existing ideas from the literature **and**" → "move from exploring ideas in the
literature **to**" leaves ungrammatical text.

**When the author made the changes** (by hand, in Overleaf, a commit they ask you to set up for
review), there is no list to import, so write one: read `git diff <base>`, make one entry per
thought (a reworded clause is one entry, two typos in a sentence are two), slice every `old` and
`new` from the two versions by script, give each a `why`, and import it with `import-edits`, one
file at a time. Start at step 3 above; their commit is the restore point. `import-diff --base
<rev>` does the same mechanically, one edit per change (changes a word or two apart in one clause
are merged), and is the fallback for a pass too large to list.

## 1. Set up a review folder

```bash
python3 ~/.claude/skills/revise-paper/scripts/revise.py -d <paper>/revision init --paper <paper> --title "Short name" [--budget 12000] \
  [--document reviews/rebuttal.txt --document-title "Response letter"]
```

- `--budget` only when the paper has a word limit; without it the page shows the count and no
  limit, and says nothing about what is counted.
- `--document` (repeatable, relative to the paper folder) is a document reviewed **beside the
  paper**: the response letter, a cover letter. It renders after the paper under its own banner,
  plain text or LaTeX, is never counted, and every decision on it is written into that file
  itself, so the file the co-authors edit stays the record. `add-document FILE --title T` adds one
  to an existing review. Do not convert a plain-text letter to LaTeX or wrap it in a copy of
  `main.tex`; the review reads it as it is.

Put the folder next to the paper (or anywhere: `review.json` stores a relative path). If the paper
is a git clone of a shared editor (Overleaf), do not commit the folder without asking. It is
working state.

Then **read the preamble and check the page draws the paper's own macros.** It reads xcolor,
soul/ulem, the changes package, latexdiff and any `\newcommand` built from those by itself; a
macro made with `\csname` or drawn with TikZ shows as plain text until you give it a rule in
`review.json`. When one does, read [references/macros.md](references/macros.md) for the rules. A
revision's colour macros are the commonest thing it cannot read for itself.

## 2. Import changes that were already made

Two ways, both checked:

- **From the edit lists the pass used** (best: one decision per intended edit, with its reason).
  Each list is a JSON array of `[old, new]` or `{"old", "new", "why"}`, applied in order:
  ```bash
  python3 ~/.claude/skills/revise-paper/scripts/revise.py -d R import-edits --file 400-system.tex --edits pass1-system.json --base <git-rev> [--skip-missing]
  ```
  The script replays the list on the file at `<git-rev>` and refuses to import unless the result
  is byte-identical to the file now. An edit made inside an earlier edit's new text is composed
  into it. `--skip-missing` replays a pass that skipped an edit it could not place. The file may
  be a `.bib` or the response letter as well as a `.tex` file.
- **From git**, for a pass too large to list (see "When the author made the changes" above):
  `import-diff --base <git-rev>` makes one applied edit per change in every file the paper
  renders, the documents beside it, and the `.bib` files it names (`--files` to choose).

Changes in the preamble and in the bibliography are imported too: they are part of the revision
(a new revision colour, a `%TC` line, a bib entry), and `reconcile` needs them in the record. The
paper view cannot draw them, so the page lists them after the paper with a `source` chip and the
inspector shows them as written.

Word deltas come from `texcount` with the paper's `%TC:` directives. A file the paper's own count
never reads (an appendix inside `%TC:ignore`) counts zero, so text moved there is a saving.
Without texcount the deltas stay empty and nothing refuses.

## 3. A later round links to the one before it

```bash
python3 ~/.claude/skills/revise-paper/scripts/revise.py -d R2 init --paper <paper> --title "R&R, round 2" --previous R1
```

A round is a **new folder**: the previous round's groups are all decided, and
mixing new proposals into them makes the list unreadable. `--previous` is what
carries the author's judgement forward — without it the next pass starts blind
and will propose what they already turned down.

## 4. Read what the author already decided

```bash
python3 ~/.claude/skills/revise-paper/scripts/revise.py -d R history                       # every decision, in the order it was made
python3 ~/.claude/skills/revise-paper/scripts/revise.py -d R history --only revert,reject  # just where they overruled you
python3 ~/.claude/skills/revise-paper/scripts/revise.py -d R history --json                # the same, for a script
```

**Do this before proposing anything.** `--only revert,reject` is the record of
their judgement: the change, the wording you had, and their reason where they
gave one. Proposing again what they have already turned down is the main way a
second pass wastes their time, and their reasons generalise — "the hedge was
load-bearing" is a rule about hedges, not a note about one sentence.

`history --chain` walks back through every linked round, oldest first.

The author attaches a reason from the viewer after a revert or a reject (it is
optional, and never stands between them and the next decision), or you can
write one with `note GROUP --text "..."`. The decision itself is in
`inbox.jsonl`, append-only, so a mind changed later is in the record too.

**`propose` enforces this, it is not advice.** A proposal whose `old` text the
author restored or kept in an earlier round is refused outright, naming the
decision it would overturn, and so is an insertion of text they refused to add.
Whitespace is flattened for the comparison, so a re-wrapped paragraph still
matches. A proposal that was replaced (§7) is not a verdict: its rejection was
a step in revising it.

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
new proposals, or let it go.

The viewer shows such a proposal as **"Asked again"** — an amber banner naming
the round they settled it in and quoting their own reason back, and an `again`
chip on its row in the list. They never meet it as if it were new.

## 5. Propose changes

Write proposals as JSON and load them with `python3 ~/.claude/skills/revise-paper/scripts/revise.py -d R propose --json proposals.json`:

```json
[{"title": "§5.2: move the worked examples to an appendix", "category": "move",
  "why": "One line on what changes for the reader, and anything elsewhere that leans on it.",
  "edits": [
    {"file": "500-eval.tex", "old": "<exact live text>", "new": "<a pointer sentence, or empty>"},
    {"file": "999-appendix.tex", "before": "\\section{Prompts}", "insert": "\\section{Examples}\n\\label{app:examples}\n<the moved text>\n\n"}
  ]}]
```

- `old` must match exactly one place in the live text (in LaTeX, outside comments). Slice it from
  the file with a script, never retype it. An edit is `{old, new}`, or `{after|before, insert}`
  for an insertion. A group's edits may sit in different files: a citation fix and its `.bib`
  entry, a paper change and the letter's account of it.
- A proposal may contain made changes but may not cut through one. If a made edit ends inside
  your span, widen the span to contain it (and restate its new text in your `new`).
- Keep the paper building. A change that removes a `\label` someone `\ref`s must also edit the
  `\ref` in the same group, and a figure or table must still be referenced from the text. A new
  `\cite` needs its bib entry, in the same group.
- Respect the project's frozen content (tables, numbers, sections its CLAUDE.md says not to
  touch). If a fix must touch frozen text, say so in the title ("(frozen section)") and change
  nothing the freeze protects.
- If the project has a voice checker, run it on every `new` text before proposing.
- `title` names where it is and what it does ("§6.4.2: 'was able to this level' (typo)").
  `why` is one or two sentences: what changes for the reader, and what elsewhere depends on it.
- `category` is free text, shown as a tag. Use one of: `cut`, `move`, `rewrite`, `add`, `fix`,
  `typo`, `letter`. Leave it out rather than guess; there is no default.
- Order proposals as they appear in the paper, then the letter.

### 5.1 Trimming to a limit

- Prefer moves to an uncounted appendix over deletions when the content matters. Insert new
  appendix sections after any that the author's other documents cite by letter.
- Offer more than the gap, so the author can choose.
- Keep a label in place when you shorten the text around it.
- The `why` says what the paper loses.

### 5.2 Revising for reviewers

What the Asterism R&R settled (2026-11-28), as the defaults:

- **The response letter is a document beside the paper** (`--document`), reviewed in the same
  page. Edits to it are ordinary edits; their category is `letter` and their title starts with
  the letter's section ("Letter 1.2: …", "Letter, R1 on the video: …").
- **One decision per reviewer point**, titled with where and who: "§6 and §9.1.1: say up front
  why the deployment has no comparison condition (R2, AC)". When an audit of the letter found
  the point, name it ("miss #1").
- **A paper change and the letter's account of it stand or fall together**: put both edits in one
  proposal, or say in the `why` which letter passage you will update if they accept.
- **Line numbers in the letter are measured from a build**, the build of the commit the letter
  describes, and a `why` says so ("Stale line number. Re-measured from the PDF built from
  de10bc1."). Never compute them from the source.
- **The paper's revision colours** (one macro per required change) must draw in their colours;
  check them in the viewer after `init` (see [references/macros.md](references/macros.md)).
- **The author's reasons go in their words.** When they answer a comment with their reason, use it
  and say in the reply where it went.

### 5.3 Copyedits and fixes

- One typo, one decision. A sentence the author reverted a wider rewrite of before is changed
  only where it must be, and the `why` says so ("You reverted a wider rewrite of this sentence in
  round 1 (A050); this changes one word").
- A citation fix names the wrong source and the right one, and carries its bib entry.
- "No words change" belongs in the `why` when it is true: the author is judging the budget too.

## 6. Open the viewer

```bash
node ~/.claude/skills/revise-paper/app/server.mjs <review-folder>
```

The first run installs and builds the app with bun, and it rebuilds whenever its source is newer
than the build. One daemon on port 47831 serves every review folder (`--status`, `--stop`). Tell
the author:

- the whole paper is rendered, the appendix too, and the documents beside it after it; with a
  limit, what texcount does not count (captions, footnotes, `%TC:ignore` regions) is marked;
- struck red is text leaving the paper, green is text a change put in, blue is original text a
  revert brought back, yellow is what a proposal would replace or remove, and a dashed box is
  what it would put there instead. Grey strike-through is the paper's *own* revision markup
  (`\deleted`, `\DIFdel`, `\sout`), left out of the Final view as the PDF leaves it out;
- rows marked `source` (the preamble, a `.bib`) have no place in the paper and are shown as
  written in the panel on the right;
- click any change or a row on the left. Keys: `y`/`x` decide and move on, `n` jumps to the next
  undecided, `u` undoes the last decision, `f` shows the paper as it will read. The panel on the
  right shows a rewrite word by word above its full before and after;
- **Write to paper** runs `apply` on the files. Nothing reaches the paper before that.

**Agent** in the header (with a count when threads are open) opens a panel
carrying **your own local Claude**, connected through this repo's
webmcp-bridge, with three tools on the page: `get_state` (counts, the limit when
there is one, open threads, what is selected), `list_threads` (the comments
waiting on you) and `open_group` (scroll the author to one decision). So the
author can answer a proposal by talking to you in the page rather than switching
to a terminal. If the panel says the page is waiting to be approved, the daemon
opened a tab asking; it connects by itself once they allow it there.

## 7. After they decide, and what they say back

```bash
python3 ~/.claude/skills/revise-paper/scripts/revise.py -d R status              # counts, decisions, words now and projected
python3 ~/.claude/skills/revise-paper/scripts/revise.py -d R apply --dry-run     # what apply would change
python3 ~/.claude/skills/revise-paper/scripts/revise.py -d R apply               # the page's "Write to paper" does the same
python3 ~/.claude/skills/revise-paper/scripts/revise.py -d R verify              # edits whose text changed outside the review
python3 ~/.claude/skills/revise-paper/scripts/revise.py -d R reconcile --base X  # do the records still match what git says changed?
```

The author does not only keep and revert. Three things come back at you, and
the review is only as good as your answers to them.

**They reword a change.** "Use my wording…" on any edit replaces what your
edit says with their own text — raw source (LaTeX in the paper), because a span
can carry `\cite` and `\ref`. It is not a third option on the side: their
wording *becomes* the edit's new side, so it stays one decision and reverting
still restores the paper's original rather than their amendment. Your text is
kept in `new_was`, which is how `history` can still show what you proposed
against what they wrote. `amend EDIT --text "..."` does the same from the shell.
An edit hidden inside an accepted proposal cannot be amended until that
proposal is rejected — its text is not in the paper to change. **Amend is the
author's wording only; never amend your own proposal.**

An amendment is queued, not written: the page shows it at once (marked queued),
but it reaches the paper, and the word count, only on `apply`. In a LaTeX file
`amend` refuses wording that would break the paper — a bare `%`, a citation
number as the PDF prints it (`[34]` where the span has a `\cite`), braces that
no longer balance — and gives the wording the whitespace at the edges of the
span it replaces. Those failures all come from copying the rendered page, so for
an edit that deletes its span the box starts from the original's source rather
than empty. In a `.bib` only the braces are checked; in a plain-text letter
nothing is.

**They comment on a decision**, and that is a thread waiting on you:

```bash
python3 ~/.claude/skills/revise-paper/scripts/revise.py -d R threads                                  # what they asked for
python3 ~/.claude/skills/revise-paper/scripts/revise.py -d R reply <thread-id> --text "..." --resolve # what you did about it
```

Read `threads` whenever you come back to a review. A comment changes no text,
so `apply` deliberately leaves it open — it is owed an answer, not a decision.

**You revise a proposal by replacing it**, whatever state it is in:

1. `decide <gid> reject --by agent --note "replaced at the author's request (thread op-…)"`.
2. If it had been accepted and written, `apply`, so the paper goes back to what it said. Never
   rewrite accepted text in place; the author agreed to the words they read, not to whatever
   replaced them.
3. Propose the new wording with `"replaces": "<gid>"`:
   ```json
   [{"title": "Letter 1.2: open by saying what the new Discussion does", "category": "letter",
     "replaces": "P01", "why": "As you asked in the comment on P01: …",
     "edits": [{"file": "reviews/rebuttal.txt", "old": "<exact live text>", "new": "…"}]}]
   ```
   `propose` refuses until the old one is rejected (and, if it was accepted, written). The old
   proposal closes: it leaves the list and the counts, `decide` on it is refused, and its threads
   move to the replacement, which the page shows as "Revises P01".
4. `reply <thread-id> --text "..." --resolve`, naming the new proposal.

A comment on a **change already made** is answered by a proposal over its span (accepting it hides
the change inside it); say so in the reply.

**They say why**, after a revert or a reject — see §4; those notes are what a
later round reads.

`verify` and `reconcile` answer different questions. `verify` asks whether each edit can still
be found where it says it is. `reconcile` asks whether the records, taken together, account for
the *whole* difference from a revision — it catches text that changed with no edit to explain
it, which `verify` cannot see, including a file of the revision (a section, a document, the
`.bib`) that changed with nothing recorded for it at all. Run it before you report a number or
write an audit; it exits non-zero and names each file and where the records fall short.

It compares the made changes against `--base`, so it refuses while an accepted proposal is applied
(that text is in no revision of the base) and skips changes the author reverted (those already
hold the base text).

`apply` refuses to write while any edit it needs is **stale**, meaning its text changed
outside the review (an edit pulled from Overleaf). `verify` lists them. Then rebuild the paper,
recount (`texcount -inc -sum main.tex` from the paper folder), and commit only when asked.

## Seams worth knowing

- Positions are character offsets kept current by `apply`. Each edit also stores 40 characters of
  context on each side, so an edit re-anchors after unrelated changes to its file.
- Any text file in the paper folder can be edited; binaries and build outputs (`.aux`, `.bbl`,
  `.log`, the PDF) cannot. `%` starts a comment only in LaTeX files: in a `.bib` or a plain-text
  letter it is a character.
- `render` parses the LaTeX itself: sections, lists, figures, tables, `\cite` and `\ref` numbers
  from `main.aux`, macros from the main file's preamble, `%TC:macro … [ignore]` notes,
  `%TC:ignore` regions. A `\ref` to a label that is not built yet shows `??` until the paper is
  compiled again. A plain-text document is laid out by line: blank lines end a paragraph, a line
  of `=====` is a rule, and a single line framed directly by two rules or underlined by one (or a
  markdown `#` line) is a heading.
- The daemon only reads, and runs the script for every change. Locks follow thematic-analysis's
  protocol (`.inbox.lock`, `.apply.lock`), and `apply` only marks the operations it read as applied.
