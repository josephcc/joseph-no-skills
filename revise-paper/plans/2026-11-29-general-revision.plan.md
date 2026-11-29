**Status:** implemented and verified 2026-11-29 (§8): three commits, 1c4fc39 · 0d53db0 · ffef368, nothing pushed; pytest 105, vitest 54, tsc clean. The skill is `revise-paper/` now; paths below that name `paper-trim/` and `scripts/trim.py` are as they were when this was written.
**Date:** 2026-11-29
**Scope:** audit `paper-trim` for everything that assumes a revision is a cut; fix what the audit finds, so the skill confirms any revision (a trim, an R&R, a copyedit pass, citation fixes, the response letter); then rename it `revise-paper`.
**Inputs:** the whole skill, read in full: `SKILL.md`, `README.md`, `scripts/trim.py`, `app/server.mjs`, `app/src/*`, `tests/test_trim.py` · its last real use, the R&R review at `science-kg/paper/reviews-and-revision-plan/letter-review/` (40 made changes, 22 proposals, the `sources/` scripts, `main-with-letter.tex`) · the probes in §1.3
**How to review:** answer [Q-1](#Q-1) to [Q-5](#Q-5), and comment on any finding or proposed decision. A proposed decision you leave alone becomes locked on the next pass.

# paper-trim → revise-paper: a general revision tool

## 1. What the audit looked at

### 1.1 The engine is already general

An edit is two texts and a side. A decision picks a side, `apply` moves the paper to it, and a later round remembers what the author refused. Nothing in that knows what a cut is: a rewording, an added paragraph, a fixed citation and a move all pass through it unchanged. The trim assumptions sit in five places:

1. **The words.** The page, the CLI, the agent's instructions and SKILL.md all say *cut* ([F-7](#F-7), [F-8](#F-8)).
2. **A few defaults.** The category defaults to "cut", and texcount is mandatory ([F-8](#F-8), [F-9](#F-9)).
3. **The don't-ask-again rule.** It only remembers text the author kept, so it is blind to additions ([F-2](#F-2)).
4. **The renderer.** It knows one paper's macros by name and mishandles the standard ways of marking a revision ([F-4](#F-4)).
5. **The file boundary.** Only `.tex` files reached from `main.tex` can be edited or shown ([F-3](#F-3), [F-5](#F-5), [F-6](#F-6)).

One bug is not about generality but sits at the centre of revising: the documented way to revise a proposal after a comment is refused ([F-1](#F-1)).

### 1.2 The R&R review was the field test

You used the tool for the Asterism R&R last night, and it held up, but these workarounds show where it assumed a trim:

- **The made changes were letter fixes.** A001–A040 are edits to the response letter (stale line numbers, missing answers). The page and the agent's state line counted them as "Cuts: 40".
- **Most proposals were not cuts.** The 22 are categorised letter, fix, typo, move and add. P18, a rewording, is labelled "cut" only because that is the default.
- **The letter had to be smuggled in.** The agent converted `rebuttal.txt` to LaTeX (`sources/letter_tex.py`). It then copied `main.tex` into a 465-line `main-with-letter.tex` that `\input`s the letter inside `%TC:ignore`. Decisions land in `letter.tex`, and someone has to carry them back to `rebuttal.txt` by hand.
- **Two citation fixes needed a `.bib` entry**, which trim.py cannot write (op-0061, op-0064).
- **The agent revised P05 and P16 after your comments by amending them as `claude`** (op-0061, op-0062). Re-proposing over the same span is refused ([F-1](#F-1)). The inspector now shows "The agent had: …" above wording the agent also wrote.

### 1.3 Probes

Each probe asserts the behaviour as it is today, on a copy of `tests/fixtures/paper`. Each becomes a regression test in the implementation.

| Probe | What it does | Today |
|---|---|---|
| P1 | accept a proposal, apply, reject it, apply, propose new wording over the same span | refused: `overlaps proposal P01` |
| P1b | reject an undecided proposal, propose new wording over the same span | refused: `overlaps proposal P01` |
| P2 | reject an inserted sentence, start round 2 with `--previous`, propose the same sentence | accepted, no warning |
| P3 | change a `\newcommand` and add a macro in the preamble, `import-diff`, `reconcile` | the preamble edits are dropped; reconcile exits 1 |
| P4 | a CRLF file, one change, `import-diff`, `reconcile` | reconcile exits 1 |
| P5 | `propose` with no texcount on PATH | exits: "texcount is not on PATH" |
| P6 | propose an edit to `refs.bib` | refused: "not a .tex file" |
| P8 | propose without a category | category `"cut"` |
| render | `\textcolor{blue}{hello}`, `\colorbox{yellow}{x}`, `\deleted{old}`, `\replaced{new}{old}`, `\sout{gone}`, `\DIFdel{b}` | "bluehello", "yellowx", "old", "newold", "gone", "b" |

## 2. Findings

<finding id="F-1" title="Revising a proposal the documented way is refused" severity="p1" status="open" effort="medium">
SKILL.md §7 and the page's agent instructions (`app/src/agent.ts:146`) say to reject the proposal, apply, then propose the new wording. But `propose` refuses any new proposal that overlaps an existing one, decided or not (`scripts/trim.py:1908-1910`). So new wording over the same span always fails: probes P1 (accepted, then rejected and written) and P1b (undecided, rejected) both return `overlaps proposal P01`.

The uncommitted SKILL.md text (lines 241-242) already concedes this and says "amend it". Eleven lines later, §7 still says reject-and-re-propose. In letter-review the agent fell back to amending as `claude` (§1.2). A revision tool runs on this loop: you comment, the agent revises, you decide again. Fix: [D-5](#D-5), shaped by [Q-3](#Q-3).
</finding>

<finding id="F-2" title="A refused addition comes back the next round" severity="p1" status="open" effort="small">
`prior_verdicts` keys a verdict on the text the author kept (`old`), and skips edits whose `old` is empty (`scripts/trim.py:2213-2214`). An insertion has nothing in `old`. So rejecting an added sentence, or reverting one the agent added, leaves no trace for the next round. Probe P2 re-proposes the exact sentence you rejected, and `propose` takes it. A trim rarely adds text, but most of a revision is additions (P01, P16, A015). Fix: [D-4](#D-4).
</finding>

<finding id="F-3" title="Preamble changes are dropped from an import, and reconcile then fails" severity="p1" status="open" effort="small">
`import-diff` keeps only the edits inside `main.tex`'s document body (`scripts/trim.py:1833-1835`), because "a change in the preamble never prints". Those edits vanish from the record, so `reconcile` can never reproduce the base for `main.tex` (probe P3, exit 1). An R&R nearly always touches the preamble. Your Asterism one added the six revision colours and the `\defrevision` macros, plus `%TC:macro` lines for annotation macros. Fix: [D-6](#D-6).
</finding>

<finding id="F-4" title="The renderer prints colour names as text, shows deleted text as live, and knows one paper's macros by name" severity="p1" status="open" effort="medium">
xcolor is not handled:

- `\textcolor{blue}{hello}` renders as "bluehello", and `\colorbox{yellow}{x}` as "yellowx".
- `{\color{red} x}` is not coloured.

The standard ways of marking a revision render as if the deleted text were still in the paper:

- the changes package: `\deleted{old}` → "old", `\replaced{new}{old}` → "newold"
- ulem/soul: `\sout{gone}` → "gone"
- latexdiff: `\DIFdel{b}` → "b"

For a tool whose job is showing what the paper now says, that is a wrong reading.

Meanwhile the renderer knows the Asterism paper's macros by name: `\cpt`, `\relup`, `\reldn`, `\edgeup`/`\edgedn`/`\edgeneu` and `\triple` (`scripts/trim.py:844-845`, `scripts/trim.py:1275-1283`). It also knows `\rev` and `\revone`–`\revsix` (`scripts/trim.py:1264`, `app/src/paper.tsx:15`), with colours fixed in `app/src/styles.css:627-648`. Those colours are already stale: the paper moved to a colour-blind-safe palette (`main.tex:118-131`), and the page still draws the old one. Another paper's `\revone` would be drawn in Asterism's purple. Fix: [D-9](#D-9).
</finding>

<finding id="F-5" title="Only .tex files can be edited" severity="p2" status="open" effort="small">
`Review.path` refuses anything but `.tex` (`scripts/trim.py:381-386`; probe P6). A citation fix that needs a new entry in `references.bib` cannot be one decision. In letter-review, P05's Linnaeus citation was accepted with the bib entry still missing (op-0064). Fix: [D-7](#D-7).
</finding>

<finding id="F-6" title="The response letter had to be smuggled in as part of the paper" severity="p2" status="open" effort="medium">
The page renders only `main.tex` and what it `\input`s. To review the letter, the agent built four pieces:

- `letter_tex.py`, which converts plain text to LaTeX
- `letter.tex`
- `main-with-letter.tex`, a 465-line copy of `main.tex` that includes the letter
- `build_letter_edits.py`

The copy of `main.tex` drifts from the real one. The decisions land in `letter.tex`, not in `rebuttal.txt`, the file the co-authors edit. Fix: [D-8](#D-8), shaped by [Q-2](#Q-2).
</finding>

<finding id="F-7" title="Every label says cut" severity="p2" status="open" effort="small">
- **Page:** the header logo `paper-trim` and its count "Made cuts" (`app/src/app.tsx:390`, `app/src/app.tsx:396`); the filter "Made cuts" (`app/src/sidebar.tsx:10`); the button "Keep the cut" (`app/src/inspector.tsx:313`).
- **Page messages:** "Mark all N unreviewed cuts as kept?", "Kept N cuts", "Undid the decision on N cuts", and the apply summary "N restored as cut" (`app/src/app.tsx:226`, `app/src/app.tsx:232`, `app/src/app.tsx:272`, `app/src/app.tsx:48`).
- **Inspector notes:** "This cut sits inside proposal …" (`app/src/inspector.tsx:356`). The word tooltip "Words this decision removes from the counted text" (`app/src/inspector.tsx:321`) is wrong for an addition.
- **CLI:** `status` says "applied cuts", `words` "applied total", `history` "kept the cut", `reconcile` "the trim pass", the reconsider refusal "bring more genuinely new cuts", and `amend --help` "a cut's new wording".
- **README:** the legend's "green: text a cut put in".

Fix: [D-2](#D-2), shaped by [Q-1](#Q-1).
</finding>

<finding id="F-8" title="The agent is told every review is a trim" severity="p2" status="open" effort="small">
- **The page's agent instructions** open with "You are helping the author trim a LaTeX paper to a word budget" (`app/src/agent.ts:136`). They tell the agent to read "every cut they overruled".
- **The summary** a terminal session gets is "Trimming a paper to a word budget" (`app/src/agent.ts:124`).
- **The state line** says "Cuts: 40", and "words against a budget of ? — unknown" when there is no budget (`app/src/agent.ts:115-116`).
- **The page title** is "Paper trim · …" (`app/src/agent-panel.tsx:56`), and the tool descriptions speak of cuts (`app/src/agent-panel.tsx:71`, `app/src/agent-panel.tsx:99`).
- **SKILL.md and README describe only trimming.** §5's guidance is trim guidance stated as the rule for every proposal: prefer moves to an uncounted appendix, offer more than the gap, a `why` says "what the paper loses".
- **A proposal's category defaults to "cut"** (`scripts/trim.py:1921`).

Fix: [D-1](#D-1).
</finding>

<finding id="F-9" title="Counting is mandatory, and 'not counted' is guessed from \appendix" severity="p2" status="open" effort="small">
- **No texcount is fatal.** `propose` and both imports exit (`scripts/trim.py:418-419`; probe P5), even for a revision with no limit.
- **"Not counted" is guessed.** The page marks everything after `\appendix` "not counted toward the limit" (`app/src/paper.tsx:230`), whatever the venue counts and whether or not the review has a limit. Each edit already carries texcount's own per-file `counted`.
- **The agent and the meter disagree.** The agent's gap is computed from words now (`app/src/agent.ts:102`), the meter's from the projection (`app/src/app.tsx:21`), so with decisions pending they give different numbers.

Fix: [D-3](#D-3).
</finding>

<finding id="F-10" title="Only proposals can be commented on" severity="p3" status="open" effort="small">
The Comments box appears only on proposals (`app/src/inspector.tsx:358`), though `comment` accepts any decision. In a trim, a made cut was cheap to revert. In a revision, a made change is often substantive (A015, the stub for the letter's 3.1), and "redo this" is the natural answer. The engine already supports the reply: a proposal over exactly an applied edit hides it when accepted (`tests/test_trim.py:337`). Fix: [D-5](#D-5).
</finding>

<finding id="F-11" title="reconcile fails on CRLF files" severity="p3" status="open" effort="small">
`reconcile` reads the file in text mode (`scripts/trim.py:2378`), which turns `\r\n` into `\n`, while `git show` keeps it, so the file never reproduces the base (probe P4). Fix: [D-10](#D-10).
</finding>

<finding id="F-12" title="The page is never rebuilt after a source change" severity="p3" status="open" effort="small">
`server.mjs` builds `dist/` only when it is missing (`app/server.mjs:510`). After a source change (this plan, or a pull), the daemon serves the old page until someone deletes `dist/`. After the rename, the header would still say `paper-trim`. Fix: [D-10](#D-10).
</finding>

<finding id="F-13" title="The old name in machine paths" severity="p3" status="open" effort="small">
- `/tmp/paper-trim.json` and `/tmp/paper-trim.log` (`app/server.mjs:29-30`)
- `paper-trim-assets` (`app/server.mjs:174`) and `paper-trim-wc-` (`scripts/trim.py:420`)
- the localStorage key `paper-trim.sidebar` (`app/src/app.tsx:339`)
- the npm package name, the `index.html` title and the stylesheet's header comment
- `install.sh`, the repo README's table and section, and `.gitignore` with `paper-trim-workspace/`

All of these are covered by §5.
</finding>

## 3. Questions for you

<open-question id="Q-1" title="What a change already made is called" status="answered">
A trim made *cuts*. A revision makes changes of every kind before you see them. What should the page and the CLI call one?

<options select="single">
  <option id="change">**change** (recommended). The header reads "Made changes 40: 37 kept, 2 reverted", and the buttons are **Keep** / **Revert**. Proposals stay proposals. *Edit* keeps its meaning in the data: one span inside a decision, as in P05.1.
  </option>
  <option id="edit">**edit**. Shorter, but it collides with the data model's edit (one span, several to a decision) and with the ids the page shows.
  </option>
  <option id="revision">**revision**. Reads well in an R&R, but it also names the whole round ("the revision"), so "3 revisions reverted" is ambiguous.
  </option>
</options>

<answer by="user" at="2026-11-29T09:29" chose="change">

</answer>
</open-question>

<open-question id="Q-2" title="The response letter, and other documents beside the paper" status="answered">
Should a document that is not part of the paper be reviewed in the same page, with its own decisions?

<options select="single">
  <option id="companion">**First-class companion documents** (recommended).
  - **Setup:** `review.json` lists them, for example `init --document reviews-and-revision-plan/rebuttal.txt --document-title "Response letter"`.
  - **Display:** they render after the paper under their own banner. Plain text renders as paragraphs, and `.tex` as LaTeX. They are never counted.
  - **Writing:** edits and proposals land in the file itself, so `rebuttal.txt` is the record and nothing is carried back by hand.
  - **Cost:** medium. Matching and the amendment checks become aware of the file type, and the renderer gains a plain-text path.

  Today's letter-review keeps working as it is; the next review would use the companion document.
  </option>
  <option id="recipe">**A documented recipe for today's workaround.** SKILL.md describes the wrapper `main` and a converter. Cheap, but it keeps the copy of `main.tex` and the hand sync.
  </option>
  <option id="out">**Leave the letter out.** Review it in the chat or in the editor.
  </option>
</options>

<answer by="user" at="2026-11-29T09:30" chose="companion">

</answer>
</open-question>

<open-question id="Q-3" title="How the agent revises its own proposal after you comment" status="answered">
On 2026-11-26 you ruled that an accepted proposal is never rewritten in place: reject it, write the rejection, then propose the new wording. The mechanism for that is missing ([F-1](#F-1)). What should the rule be for every proposal?

<options select="single">
  <option id="replace">**Always a replacement** (recommended).
  - **How:** `propose` takes `"replaces": "P01"`. P01 must be rejected first, with the rejection written if it had been accepted.
  - **What happens to P01:** it is closed. It leaves the list of decisions, stays in the record as "replaced by P18", and P18 may sit over the same span.
  - **What the page shows:** "replaces P01" on P18, with your comment thread carried over.
  - **Amend:** it stays your own wording only, so "The agent had:" always means what it says.
  </option>
  <option id="amend">**Amend while undecided, replace once accepted.** Lighter for a small fix, and it is what the agent did for P05 and P16. But the inspector cannot then tell the agent's amendment from yours unless it learns who made each one.
  </option>
</options>

<answer by="user" at="2026-11-29T09:30" chose="replace">

</answer>
</open-question>

<open-question id="Q-4" title="Checking the new description triggers" status="answered">
The description changes from "cut a paper to a word limit" to revising one. How should its triggering be checked?

<options select="single">
  <option id="rerun">**Rewrite it, and rerun the trigger eval once** (recommended). Add about ten revision queries to the 20 trim ones: an R&R, the response letter, "show me what changed since the submission", a typo pass, citation fixes. It runs in the eval workspace, renamed `revise-paper-workspace/`, and costs a few minutes of `claude -p`.
  </option>
  <option id="hand">**Rewrite it by hand**, with no eval.
  </option>
</options>

<answer by="user" at="2026-11-29T09:31" chose="rerun">

</answer>
</open-question>

<open-question id="Q-5" title="How this lands in git" status="answered">
Nothing is pushed in any case.

<options select="single">
  <option id="three">**Three commits** (recommended).
  1. The amendment work already in the tree, unchanged. It is finished: `amend` refuses a bare `%`, a printed citation number and unbalanced braces, and pytest 84 / vitest 48 pass.
  2. The generality changes.
  3. The rename, as `git mv`, so history follows the files.
  </option>
  <option id="one">**One commit** for everything.
  </option>
  <option id="none">**Leave it uncommitted**, for you to commit.
  </option>
</options>

<answer by="user" at="2026-11-29T09:31" chose="three">

</answer>
</open-question>

### Your answers, 2026-11-29

<decision id="D-13" title="A made change is a change" status="locked" date="2026-11-29" from="Q-1">
"Made changes", **Keep** / **Revert**; proposals stay proposals; *edit* keeps its meaning in the data.
</decision>

<decision id="D-14" title="Companion documents are first-class" status="locked" date="2026-11-29" from="Q-2">
`review.json` lists them; they render after the paper, plain text or LaTeX, never counted, and decisions land in the file itself ([D-8](#D-8)).
</decision>

<decision id="D-15" title="The agent revises by replacing, always" status="locked" date="2026-11-29" from="Q-3">
`"replaces": "P01"` closes P01 (rejected first, the rejection written if it was accepted) and moves its threads to the replacement; `amend` is only ever the author's wording ([D-5](#D-5)).
</decision>

<decision id="D-16" title="Rewrite the description and rerun the trigger eval once" status="locked" date="2026-11-29" from="Q-4">
About ten revision queries added to the twenty trim ones, run in `revise-paper-workspace/`.
</decision>

<decision id="D-17" title="Three commits, nothing pushed" status="locked" date="2026-11-29" from="Q-5">
The amendment work (1c4fc39), then the generality changes, then the rename as `git mv`.
</decision>

## 4. Proposed changes

### 4.1 What the skill says it is

<decision id="D-1" title="A revision review, with trimming as one kind of pass" status="locked" date="2026-11-29">
SKILL.md and README describe reviewing any revision of a LaTeX paper, with a section for each kind of pass:

- **Trim to a limit.** Today's guidance moves here: the budget, moves into an uncounted appendix, offer more than the gap.
- **Revise for reviewers.** What letter-review did becomes the default, so it is never asked again:
  - one decision per reviewer point
  - a title that names the section and the reviewer ("§6.4.2: … (miss #6; R2, AC)")
  - the letter as a companion document, per [Q-2](#Q-2)
  - line numbers re-measured from the build
- **Copyedit and fix.** Typos, citation fixes, consistency, each its own small decision.

Other details:

- **Categories:** free text with a suggested set: cut, move, rewrite, add, fix, typo, letter. There is no default; a proposal without a category shows no tag.
- **The agent's instructions and page summary:** they say "reviewing a revision of a LaTeX paper", name the pass from the review's title, and mention the budget only when the review has one.
- **The description:** it triggers on revising, checking changes, an R&R, a response letter, and trimming to a limit.
<rationale>The engine already handles every kind of change. Only the framing tells the agent and the author that this is a trimming tool.</rationale>
</decision>

<decision id="D-2" title="One word for a made change, everywhere" status="locked" date="2026-11-29">
The word chosen in [Q-1](#Q-1) replaces "cut" in every place [F-7](#F-7) and [F-8](#F-8) list, and the buttons read **Keep** / **Revert** and **Accept** / **Reject**. The data does not change: the kinds `applied`/`proposed` and the choices keep/revert/accept/reject stay as they are, so existing review folders open unchanged.
</decision>

<decision id="D-3" title="The budget is optional throughout; texcount is optional" status="locked" date="2026-11-29">
- **Without a budget:** the meter shows words now and with your decisions, with no limit or gap. The agent's state line drops the budget sentence.
- **The "not counted" notes** on the appendix banner, captions and footnotes show only when there is a budget.
- **Counted or not** comes from texcount's per-file `counted`, which is already computed, not from `\appendix`.
- **The agent's gap** uses the projection, like the meter, and the state line gives both numbers.
- **Without texcount:** word deltas stay empty, with one warning, and nothing refuses.
</decision>

### 4.2 The engine

<decision id="D-4" title="Refused additions are remembered too" status="locked" date="2026-11-29">
A reverted or rejected insertion (empty `old`) is keyed by its file and its inserted text, whitespace flattened. `propose` refuses the same insertion in a later round, naming the decision it would overturn. The `reconsider` escape and the 8% rate apply as for a refused cut. A refused replacement stays keyed on its `old`, as now.
</decision>

<decision id="D-5" title="Revising after a comment works, on every kind of decision" status="locked" date="2026-11-29">
- **The mechanism** follows [Q-3](#Q-3). Under *replace*, a closed proposal keeps its edits in the record but drops out of locate, apply, the counts and the projection. `decide` on it is refused with "replaced by P18". The open threads on it move to the replacement.
- **Comments on any decision:** the Comments box appears on every decision, not only proposals. For a made change, the agent answers with a proposal over its span; accepting it hides the change inside, as it does today.
- **SKILL.md:** lines 241-242 and §7 become one rule.
</decision>

<decision id="D-6" title="Edits the page cannot draw are imported and shown as source" status="locked" date="2026-11-29">
- **Import:** `import-diff` keeps preamble edits.
- **Flag:** `render` marks every edit the paper view cannot draw as `source`: one in the preamble, or in a file no `\input` reaches, such as a `.bib`.
- **List:** source edits come after the paper's decisions, with a `source` chip and the file name.
- **Inspector:** it shows both sides as raw LaTeX, with the word-level diff above them.
- **Result:** `reconcile` passes for an import that touched the preamble (probe P3).
</decision>

<decision id="D-7" title="Any text file in the paper folder can be edited" status="locked" date="2026-11-29">
- **Paths:** `Review.path` accepts any text file inside the paper folder and refuses binaries.
- **`%` as a comment:** comment-aware matching and the amendment's `%` check apply to `.tex` files only. A `%` in a `.bib` URL or a plain-text letter is just a character.
- **Display:** `.bib` edits show as source ([D-6](#D-6)).
- **Writing:** `apply` writes them like any other file, so a citation fix and its bib entry can be one decision.
</decision>

<decision id="D-8" title="Companion documents, if Q-2 says so" status="locked" date="2026-11-29">
Under *companion*:

- **review.json:** `"documents": [{"file": "…/rebuttal.txt", "title": "Response letter"}]`, with paths inside the paper folder.
- **Rendering:** after the paper, a banner per document.
  - A `.tex` document is parsed like the paper (its document body if it has one).
  - Plain text is split into paragraphs on blank lines. Single line breaks are kept, a line of `=` or `-` becomes a rule, and in `.md` a `#` line becomes a heading.
- **Counting:** never counted.
- **Ids:** the decisions keep the same ids and the same list.

Under *recipe*, the same idea is a SKILL.md section describing the wrapper `main`. Under *out*, nothing.
</decision>

### 4.3 The renderer

<decision id="D-9" title="Standard revision markup built in; a paper's own macros in review.json" status="locked" date="2026-11-29">
**Built in:**

- **xcolor:** `\textcolor`, `\color` and `\colorbox`, with colours from the preamble's `\definecolor` (HTML, rgb, RGB) and xcolor's named colours.
- **soul and ulem:** `\hl`, `\sout` and `\st`.
- **changes:** `\added`, `\deleted` and `\replaced`.
- **latexdiff:** `\DIFadd` and `\DIFdel`; its begin and end markers are dropped.

Text that revision markup deletes is drawn struck in grey in the Changes view, distinct from the review's own red, and is left out in the Final view, as the PDF leaves it out.

**Your own macros:** a `\newcommand` with arguments is expanded when its body uses only commands the renderer knows, so `\newcommand\DW[1]{\textcolor{red}{#1}}` renders red with no rule. Anything else a paper needs goes in a `macros` block in `review.json`. The agent writes it at `init`, after reading the preamble:

```json
"macros": {
  "rev": {"color": "#636CC7"}, "revone": {"color": "#67308A"},
  "cpt": {"style": "chip"}, "edgeup": {"style": "chip", "color": "#15803D"},
  "triple": {"body": "\\cpt{#1} #2 \\cpt{#3}"}
}
```

- `style` is one of chip, code, em, b, sc, u, plain, hide, struck.
- `color` is any CSS colour.
- `body` is a replacement the renderer parses, with `#1`–`#9` filled in.
- `show` names which argument is the text (the default is the last).

**Asterism:** its names leave `trim.py`, `paper.tsx` and `styles.css`. The equivalent block, with the paper's current colours, goes into the `review.json` of trim, trim-2, trim-3 and letter-review in science-kg, so those pages look as they do today. Those files are tracked there, so that is four uncommitted changes in that repo for you to commit.
<rationale>The `\defrevision` macros are generated through `\csname`, which no parser reads honestly. A rule the agent writes after reading the preamble is general and auditable; the alternative is a growing list of other people's macro names in the code.</rationale>
</decision>

### 4.4 Small fixes and compatibility

<decision id="D-10" title="CRLF in reconcile, and rebuild a stale page" status="locked" date="2026-11-29">
- **CRLF:** `reconcile` reads files the way `Review.text` does, with `newline=""` ([F-11](#F-11)).
- **Stale page:** `server.mjs` rebuilds `dist/` when any file in `src/`, or `index.html`, is newer than `dist/index.html` ([F-12](#F-12)).
</decision>

<decision id="D-11" title="No data migration" status="locked" date="2026-11-29">
No field is renamed. The new fields are optional:

- in `review.json`: `documents` and `macros`
- on a group: `replaces` and `replaced_by`
- on a rendered edit: `source`

Every existing review folder, and its chain of rounds, opens unchanged. The one exception is the `macros` block in [D-9](#D-9), which keeps today's look.
</decision>

## 5. The rename

<decision id="D-12" title="paper-trim becomes revise-paper, script and all" status="locked" date="2026-11-29">
**What moves:**

- `git mv paper-trim revise-paper`
- `scripts/trim.py` → `scripts/revise.py`, and `tests/test_trim.py` → `tests/test_revise.py`
- `SKILL.md` gets `name: revise-paper` and the new description
- every path in SKILL.md, README, `agent.ts` (`TRIM` → `REVISE`) and `server.mjs`
- the machine paths:
  - `/tmp/revise-paper.json` and `/tmp/revise-paper.log`
  - `revise-paper-assets` and `revise-paper-wc-`
  - the localStorage key
- the npm package name `revise-paper-viewer`, the `index.html` title, and the page title "Revise paper · …"
- `install.sh`, the repo README's table and section, `.gitignore`, and `paper-trim-workspace/` → `revise-paper-workspace/`

**What stays:**

- **Port 47831**, so the address you have open keeps working.
- **No shim named `trim.py`.** Its only callers are this skill's own text, its page, and the instructions the page generates, and all of them move together. A terminal session started before the rename keeps the old instructions, so it needs a new session.
- **The comment in science-kg's `paper/.gitignore`** that names paper-trim. It is in another repo; say if you want it changed.
</decision>

**The live cutover.** The daemon serving letter-review right now runs code from the old path, so the rename has an order:

1. Stop it: `node /Users/josephc/git/joseph-no-skills/paper-trim/app/server.mjs --stop`.
2. Move the files and commit.
3. Remove the dangling `~/.claude/skills/paper-trim` symlink, then run `install.sh`, which links `revise-paper`.
4. Build, then start the viewer on letter-review with `--no-open`.
5. You reload the tab. The webmcp-bridge page instructions regenerate with the new paths when the page reconnects.

## 6. Order of work, and how it is checked

1. Commit per [Q-5](#Q-5).
2. Engine: [D-4](#D-4), [D-5](#D-5), [D-6](#D-6), [D-7](#D-7) and [D-10](#D-10). Each probe in §1.3 becomes a test that fails first and then passes.
3. Renderer and documents: [D-9](#D-9) and [D-8](#D-8), with tests for each markup case and for a plain-text document.
4. Words, framing, agent instructions, SKILL.md and README: [D-1](#D-1), [D-2](#D-2) and [D-3](#D-3). The vitest snapshots of the agent's text are updated.
5. Full suites, `tsc`, build. Open letter-review and compare with today: the same 62 decisions, the same counts and the same projected 13,179, with the revision colours from the new `macros` block.
6. The rename (§5) and its commit, then the cutover.
7. The trigger eval, per [Q-4](#Q-4).

## 7. Not in this plan

- **Proposals linked to reviewer comments as data** (`"addresses": ["R2.3"]`), with a checklist of what the letter promises. Today the titles carry this ("miss #2; R2, AC"). It deserves its own plan if you want it.
- **A paper in another format** (Word, Markdown, Typst).
- **Building the PDF**, or measuring line numbers from the build.
- **Moving letter-review's `letter.tex` decisions onto `rebuttal.txt`.**

## 8. What was done

<check id="k-1" status="done">Commit 1 (1c4fc39): the amendment work that was in the tree, unchanged.</check>
<check id="k-2" status="done">Commit 2 (0d53db0): [D-1](#D-1)–[D-11](#D-11), [D-13](#D-13)–[D-15](#D-15). The 21 new tests, one per probe plus the renderer and document cases, fail on the committed script and pass now; one more guards against the new rule over-blocking.</check>
<check id="k-3" status="done">The four science-kg reviews (trim, trim-2, trim-3, letter-review) give the same status under the old and the new script: counts, 13,179 words now and projected, the same stale set. letter-review renders the same text and the same marks; with the `macros` block (written into their `review.json`, **uncommitted in science-kg**) its colours are the paper's current palette, where the page had kept an older one (revone #6e3596 → #67308A).</check>
<check id="k-4" status="done">Checked in a headless browser on a demo review: the paper's own `\revone`, `\deleted` and `\textcolor`; the citation fix and its `.bib` entry as one decision, the `.bib` half shown as source; the preamble change with a `source` chip; a plain-text letter after the paper with its framed heading and line breaks, `81%` intact; "Revises P02" with the comment moved; the Final view without the `\deleted` text.</check>
<check id="k-5" status="done">Commit 3 (ffef368): the rename, 35 files as renames. The old daemon stopped first, `~/.claude/skills/paper-trim` removed, `install.sh` linked `revise-paper`, the daemon restarted from the new path on 47831.</check>
<check id="k-6" status="done">Trigger eval ([D-16](#D-16)). The skill-creator runner scored 0/20 positives and 13/13 negatives, and so did every iteration of the 2026-11-28 run on the old description, including its aggressive rewrite. It counts a trigger only when Claude picks the runner's own temporary copy (`revise-paper-skill-<id>`), while eight identical copies sit side by side and the real skill, with the same description, is installed too; picking any other one scores as a miss. So the description was checked directly instead: `claude -p` from a neutral folder on 14 of the 33 queries, stopped at its first tool call. All 11 positives (4 trim, 7 revision: R&R, the letter, typos, citations, a later round) loaded `revise-paper`; the 3 negatives did not (`write-like-joseph` for the abstract, Bash for the git diff and for the reviewer reply). Results in `revise-paper-workspace/`.</check>

**Found on the way, not changed.** letter-review has 27 stale edits (A001–A036, P01.1, P02.1, P16.1), under the old script as under the new: `letter.tex` was restructured at 23:21 on 2026-11-28 (science-kg cd2894c, section headings) after those decisions were written. They are all decided and written, so this matters only if you want to revert one of them; then re-import the letter against cd2894c.

## Brief (verbatim)

Chat message, 2026-11-29, in a Claude Code session in this repo:

> Our paper-trim skill is built for verifying cuts, but it should be a general revision confirmation tool. Let's do a deep audit to make sure it is general, in fact we should change its name to paper-revision at the end

Addendum, the next message in the same thread (correcting the new name):

> *revise-paper
