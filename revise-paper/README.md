# Using `revise-paper`

You are revising a paper: trimming it to a limit, answering reviewers, copyediting it, fixing its
citations, writing the response letter. The agent makes the changes it is sure of and proposes the
rest. `revise-paper` lets you judge all of them **in the paper**, the way a reader will meet them,
not as a list of fragments in a chat.

The viewer renders the whole paper, appendix included, then any document you review beside it
(the response letter), and marks every change where it sits:

| You see | It means |
|---|---|
| ~~struck red~~ | text that leaves the paper |
| green | text a change put in |
| blue | original text you brought back by reverting a change |
| yellow | text a proposal would replace or remove (undecided) |
| dashed box | what a proposal would put there instead (undecided) |
| grey strike-through | the paper's own revision markup (`\deleted`, `\DIFdel`, `\sout`), hidden in the Final view |
| `source` in the list | a change the page cannot draw in the paper (the preamble, a `.bib`), shown as written |

When the paper has a word limit, a meter at the top shows the count now, the count with your
decisions, and the limit. It counts with `texcount`, the way the paper's own count is made, so text
moved into an uncounted appendix counts as a saving. Without a limit the meter just counts.

`SKILL.md` in this folder is written for the agent. This file is written for you.

---

## The loop

```
you, in chat ──▶ "address R2's comments and fix the letter's line numbers"
                     │
                     ▼
the agent        makes the changes it is sure of · imports them as changes to review
                 proposes the rest · opens the viewer
                     │
                     ▼
you, in the      read the paper and the letter · keep or revert each change ·
viewer           accept or reject each proposal · reword any of them · comment on one
                 to have the agent revise it · nothing touches the files yet
                     │
                     ▼
you              "Write to paper" (or ask the agent to apply)
                     │
                     ▼
the agent        rebuilds · recounts · commits when you ask
```

Every decision is reversible, including after it has been written. Reverting a change puts the
original text back. Rejecting an accepted proposal restores the passage, along with any changes
made inside it. When you comment on a proposal, the agent answers with a new proposal that
replaces it; the old one closes, and your comment moves with it.

## The page

- **Left**: every decision in paper order, then the letter, then source. Filters: *To decide*,
  *Proposals*, *Made changes*, *Not written* (decided, not yet in the files), *All*.
- **Middle**: the paper, and any document beside it. Click any marked text to select its decision.
- **Right**: the selected decision: what it changes, why, how many words, the file and line
  (click to open it in your editor), the buttons, and a comment box for the agent. A rewrite also
  gets a word-level **Changed** line above the full before and after texts, so you read only what
  moved.
- **Top**: the meter, **Changes / Final** (the paper with the changes marked, or as it will
  read), **Next to decide**, **Keep all unreviewed**, **Agent**, and **Write N to paper**.

Keys: `j`/`k` walk the list, `n` jumps to the next undecided, `y` keeps or accepts and moves on,
`x` reverts or rejects and moves on, `u` undoes your last decision (a bulk keep included), `f`
toggles the final view.

## Commands

```bash
T=~/.claude/skills/revise-paper/scripts/revise.py
python3 $T -d R init --paper P --title T [--budget 12000] [--document letter.txt --document-title "Response letter"]
python3 $T -d R add-document letter.txt --title "Response letter"
python3 $T -d R import-edits --file F --edits EDITS.json --base GITREV
python3 $T -d R import-diff --base GITREV
python3 $T -d R propose --json PROPOSALS.json
python3 $T -d R status
python3 $T -d R decide A012 A013 keep        # or revert / accept / reject / clear
python3 $T -d R apply [--dry-run]
python3 $T -d R verify
python3 $T -d R reconcile --base GITREV       # do the records account for everything git says changed?
python3 $T -d R history --chain --only revert,reject
node ~/.claude/skills/revise-paper/app/server.mjs R    # the viewer; --status, --stop
```

## Requirements

python3 3.10+ (standard library only), `texcount` (TeX Live) for word counts (optional: without it
the deltas are left empty), `pdftoppm` (poppler) to show PDF figures, and bun or npm plus node for
the viewer. The first launch installs the viewer's dependencies and builds it.

## Tests

```bash
cd ~/.claude/skills/revise-paper && uv run --with pytest python -m pytest tests -q
cd app && bunx vitest run && bunx tsc -b
```

`evals/` holds three tasks a fresh agent runs with the skill (an R&R letter, a hand-made copyedit
pass, comments on trim proposals), the script that builds their test papers, and the grader.
[evals/README.md](evals/README.md) says how to run them against an earlier version.
