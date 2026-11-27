# Using `paper-trim`

You are over a word limit. The agent makes a careful pass of small cuts and proposes harder ones.
`paper-trim` lets you judge all of them **in the paper**, the way a reader will meet them, not as a
list of fragments in a chat.

The viewer renders the whole paper, appendix included, and marks every change where it sits:

| You see | It means |
|---|---|
| ~~struck red~~ | text that leaves the paper |
| green | text a cut put in |
| blue | original text you brought back by reverting a cut |
| yellow | text a proposal would cut (undecided) |
| dashed box | what a proposal would put there instead (undecided) |

A meter at the top shows the count now, the count with your decisions, and the limit. It counts
with `texcount`, the way the paper's own count is made, so text moved into an uncounted appendix
counts as a saving.

`SKILL.md` in this folder is written for the agent. This file is written for you.

---

## The loop

```
you, in chat ──▶ "cut the paper to 12,000 words; I'll do a second pass"
                     │
                     ▼
the agent        makes a careful pass · imports it as cuts to review
                 proposes harder cuts · opens the viewer
                     │
                     ▼
you, in the      read the paper · keep or revert each cut · accept or reject each proposal
viewer           every click is saved; nothing touches the .tex files yet
                     │
                     ▼
you              "Write to paper" (or ask the agent to apply)
                     │
                     ▼
the agent        rebuilds · recounts · commits when you ask
```

Every decision is reversible, including after it has been written. Reverting a cut puts the
original text back. Rejecting an accepted proposal restores the passage, along with any cuts made
inside it.

## The page

- **Left**: every decision in paper order. Filters: *To decide*, *Proposals*, *Made cuts*,
  *Not written* (decided, not yet in the `.tex` files), *All*.
- **Middle**: the paper. Click any marked text to select its decision.
- **Right**: the selected decision: what it changes, why, how many words, the file and line
  (click to open it in your editor), and the buttons. A rewrite also gets a word-level
  **Changed** line above the full before and after texts, so you read only what moved.
- **Top**: the meter, **Changes / Final** (the paper with the changes marked, or as it will
  read), **Next to decide**, **Keep all unreviewed**, and **Write N to paper**.

Keys: `j`/`k` walk the list, `n` jumps to the next undecided, `y` keeps or accepts and moves on,
`x` reverts or rejects and moves on, `u` undoes your last decision (a bulk keep included), `f`
toggles the final view.

## Commands

```bash
T=~/.claude/skills/paper-trim/scripts/trim.py
python3 $T -d R init --paper P --budget 12000 --title T
python3 $T -d R import-edits --file F --edits EDITS.json --base GITREV
python3 $T -d R import-diff --base GITREV
python3 $T -d R propose --json PROPOSALS.json
python3 $T -d R status
python3 $T -d R decide A012 A013 keep        # or revert / accept / reject / clear
python3 $T -d R apply [--dry-run]
python3 $T -d R verify
node ~/.claude/skills/paper-trim/app/server.mjs R    # the viewer; --status, --stop
```

## Requirements

python3 3.10+ (standard library only), `texcount` (TeX Live) for word counts, `pdftoppm`
(poppler) to show PDF figures, and bun or npm plus node for the viewer. The first launch installs
the viewer's dependencies and builds it.

## Tests

```bash
cd ~/.claude/skills/paper-trim && uv run --with pytest python -m pytest tests -q
cd app && bunx vitest run && bunx tsc -b
```
