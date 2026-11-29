# revise-paper: skill-creator review

**Status:** answered 2026-11-29; F-1 to F-4, F-6 to F-8 and F-11 fixed, rerun done (§4)
**Date:** 2026-11-29
**Scope:** revise-paper at 6e38166, reviewed the way skill-creator reviews an existing skill: its frontmatter validator, a read of SKILL.md against skill-creator's writing guide, and three test tasks run with the current skill and with the version from before this morning's audit (paper-trim at 1c4fc39).
**Inputs:** [SKILL.md](../SKILL.md) · eval set, fixtures and grader in `revise-paper-workspace/` (gitignored) · results viewer at http://127.0.0.1:3117/ (round 2, with round 1 as previous) · eval set now in [evals/](../evals/README.md)

## 1. What the test runs showed

Three tasks, each run once by a fresh agent with the current skill and once with the pre-audit one, on a small CHI-style paper built for the test (`revise-paper-workspace/fixtures/`). Every assertion is checked by `revise-paper-workspace/grade.py` against the review folder the run left, except four judgement calls recorded with their evidence in `iteration-1/judgements.json`.

| Task | Current skill | Pre-audit skill |
|---|---|---|
| **R&R letter:** propose changes for R2's four points, with the letter text for each | 7 / 7 | 4 / 7 |
| **Copyedit import:** the author committed a copyedit pass; set it up to keep or revert each change | 5 / 5 | 3 / 5 |
| **Revise after comments:** two comments on trim proposals, one already accepted and written | 6 / 6 | 2 / 6 |
| Mean time, tokens | 347 s, 110k | 345 s, 122k |

Every failure of the pre-audit skill is something the audit added, so the audit did what it set out to do:
- It could not put the letter in the review, so the letter text lived only in its chat reply. The Threddy bib entry was also only offered in chat.
- It dropped the preamble and `.bib` changes of the copyedit commit, and `reconcile` still passed (see [F-2](#F-2)).
- It answered both comments by amending its own proposals, the P05/P16 failure from letter-review. The current skill rejected, applied, proposed with `replaces` and named the new proposals in its replies.

Read this as a direction, not a number. It is one run per configuration, and 7 of the 18 assertions pass under both versions: they guard against regressions without measuring the audit. In the viewer, the Outputs tab shows each run's reply to the author, the commands it ran, the review it left and the paper's git state. The Benchmark tab has the table above with the analyst notes.

## 2. Findings

### Bugs in the script the runs found

Each one was reproduced by hand before being listed here.

<finding id="F-1" title="Every \cite shows [?] in a paper built without hyperref or natbib" severity="p1" status="fixed" effort="small">
`_read_aux` (`scripts/revise.py:1085`) matches only `\bibcite{key}{{4}{2021}…}`, the form hyperref and natbib write. Plain LaTeX writes `\bibcite{key}{4}`, which is what the test paper's `main.aux` has. Every citation in the viewer then reads `[?]`. The tests never caught it because the fixture's `main.aux` was written by hand in the hyperref form.

**Fix:** accept both forms, and add a fixture `main.aux` from a real plain-LaTeX build.
</finding>

<finding id="F-2" title="reconcile passes when a whole changed file has no record" severity="p1" status="fixed" effort="small">
`reconcile` reverse-applies the made changes file by file, but only for files that have at least one. A file git changed with nothing recorded for it is never compared. In the pre-audit copyedit run, `main.tex` (the microtype line) and `refs.bib` went unrecorded, and `reconcile --base HEAD~1` printed "4 file(s) reproduce HEAD~1 exactly, 0 do not" and exited 0. SKILL.md promises it "catches text that changed with no edit to explain it", which is true only inside files that have a record. The current script imports those files, so the gap no longer shows in this task, but it hides any file left out, by `--files`, by hand or by a pass that skipped one.

**Fix:** also compare every file of the paper (rendered files, documents, `.bib`) that `git diff --name-only <base>` lists and that has no made change, and fail naming each one.
</finding>

<finding id="F-3" title="import-diff splits one rewording into two decisions and misplaces an inserted line" severity="p2" status="fixed" effort="medium">
On the copyedit commit, `import-diff --base HEAD~1` produced:
- `only → just` and `much → many contested claims` as two decisions, from one rewording of one clause ("not only how much they found" → "not just how many contested claims they found");
- the added `\usepackage{microtype}` line as `'' → '}\n\usepackage{microtype'`, a span that starts inside the line above it.

Both runs avoided `import-diff` and wrote the intent list from the diff by hand. That is the better route, but SKILL.md doesn't say to take it (see [F-6](#F-6)).

**Fix:** merge word changes separated by at most two unchanged words within one sentence into one edit; snap a pure insertion of whole lines to line boundaries.
</finding>

<finding id="F-4" title="A paragraph between two rules in a plain-text letter renders as a heading" severity="p2" status="fixed" effort="small">
The test letter opens with a title block, a `==========` rule, the paragraph "We thank the reviewers…", then the next section's rule. `parse_plain` treats anything framed by two rules as a heading, blank lines included, so the whole thank-you paragraph renders as a level-1 heading. It is common shape for a plain-text letter.

**Fix:** a heading is one line with a rule directly above or below it, with no blank line between them; a framed paragraph stays a paragraph.
</finding>

<finding id="F-5" title="reconcile refuses whenever an accepted proposal is written" severity="p3" status="deferred" effort="medium">
Both comment runs hit this. P04 had been accepted and written, so `reconcile` refused, and each agent checked by hand instead. Accepted proposals are written routinely in the middle of a review, so the check is unavailable exactly when an agent is about to report.

**Fix:** reverse the written proposals first (they are the outermost layer), then the made changes, then compare with the base.
</finding>

### SKILL.md, read against skill-creator's guide

<finding id="F-6" title="Nothing says what to do when the author made the changes by hand" severity="p2" status="fixed" effort="small">
"Git is the record of what changed" is written for changes the agent made: keep a list as you go, commit, import the list. When the author made the pass, as in the copyedit task, there is no list. SKILL.md then offers `import-diff` as "the fallback… never the default", without saying whether to write a list from the diff instead. Both runs worked out on their own that they should, and spent most of their time on it (the current one took 6.8 minutes).

**Fix:** a short paragraph in §2: when the author made the changes, write the list from `git diff`, one entry per thought, sliced by script, and import it with `import-edits`. Use `import-diff` only when the pass is too large to list.
</finding>

<finding id="F-7" title="Commands use $T, against your write-it-out convention" severity="p2" status="fixed" effort="small">
SKILL.md sets `T=~/.claude/skills/revise-paper/scripts/revise.py` once and writes `python3 $T` in 14 commands. Shell variables do not carry over from one Bash call to the next, and `T=…` isn't covered by `allowed-tools`. The runs got by: two wrote the full path every time, and one set `T` inside a single compound command. I hit the same zsh problem building the fixtures. Your skill-building convention (saved in memory) is to write commands out in full.

**Fix:** write the full path in every command.
</finding>

<finding id="F-8" title="The skill invites proposals nobody asked for" severity="p2" status="fixed" effort="small">
The opening says "You make changes and propose more". In the copyedit task the author asked to click through *their* changes, and the current skill also loaded six proposals of its own: four British spellings it said the pass had missed, and two CHI venue names. Each had a sound `why`, but they arrive mixed in with the author's pass. The R&R and comment runs did the opposite: they offered the typos they noticed as a question in their reply. See [Q-2](#Q-2).
</finding>

<finding id="F-9" title="Description is 917 of 1,024 characters" severity="p3" status="deferred" effort="small">
The trigger check this morning was correct on 14 of 14 sampled queries, so the description works. But it is 167 words, and the next clause added will hit the limit. It could lose the sentence on mechanics ("The author can reword any change or comment to have you revise it, every decision is reversible, and only the script writes the files") without hurting triggering. Those are body facts, not trigger cues.
</finding>

<finding id="F-10" title="quick_validate rejects argument-hint" severity="p3" status="wontfix" effort="small">
skill-creator's validator allows only name, description, license, allowed-tools, metadata and compatibility. Claude Code reads `argument-hint`, and your other skills use it. This matters only if the skill is packaged as a `.skill` file for claude.ai. Leave it.
</finding>

<finding id="F-11" title="SKILL.md is 422 lines; the macros section is read once per review" severity="p3" status="fixed" effort="small">
That is under skill-creator's 500-line guide. Still, "Drawing the paper's own macros" (35 lines) is needed only when a colour or macro doesn't draw, and the two paragraphs on the agent panel's model picker tell the author something the agent never acts on. See [Q-3](#Q-3).
</finding>

## 3. Questions

<open-question id="Q-1" title="Which findings to fix now" status="answered">
All eleven findings are listed in §2. Which should I fix in this round?

<options select="single">
  <option id="p1p2">**Every p1 and p2: F-1 to F-4 and F-6 to F-8** (recommended). F-5 and the p3s wait. Each script fix comes with a test that fails on the code before it.
  </option>
  <option id="all">Everything open, the p3s included.
  </option>
  <option id="p1">Only F-1 and F-2, the two bugs that give a wrong answer silently.
  </option>
</options>

<answer by="user" at="2026-11-29T19:04" chose="p1p2">

</answer>
</open-question>

<open-question id="Q-2" title="Proposals beyond what the author asked for" status="answered">
When the author asks to review their own changes, or for a fix to particular points, should the agent load further proposals of its own?

<options select="single">
  <option id="offer">**Offer them in the reply and load nothing unasked** (recommended). A line in SKILL.md: what the author asked for is the review; what you noticed beyond it goes in your reply as a list they can say yes to. That is what the R&R and comment runs did.
  </option>
  <option id="load-marked">Load them, but in their own category (`beyond`), so the author can reject them all at once.
  </option>
  <option id="as-is">Leave it as it is.
  </option>
</options>

<answer by="user" at="2026-11-29T19:04" chose="offer">

</answer>
</open-question>

<open-question id="Q-3" title="Move the reference material out of SKILL.md" status="answered">


<options select="single">
  <option id="macros">**Move "Drawing the paper's own macros" to `references/macros.md` and cut the model-picker paragraphs** (recommended). SKILL.md keeps a two-line pointer saying when to read the file. That brings it to about 380 lines.
  </option>
  <option id="more">Also move "Seams worth knowing" and §5.1–5.3 into references, one file per kind of pass.
  </option>
  <option id="keep">Keep it as one file.
  </option>
</options>

<answer by="user" at="2026-11-29T19:04" chose="macros">

</answer>
</open-question>

<open-question id="Q-4" title="Where the eval set lives" status="answered">
The fixtures (three small git repos), `evals.json` and `grade.py` are in the gitignored workspace, so they are lost with it.

<options select="single">
  <option id="commit">**Commit them as `revise-paper/evals/`** (recommended). The fixture repos are built by a script rather than committed with their `.git`, so the next change to the skill can be benchmarked against this one.
  </option>
  <option id="workspace">Keep them in the workspace.
  </option>
</options>

<answer by="user" at="2026-11-29T19:04" chose="commit">

</answer>
</open-question>

<open-question id="Q-5" title="Rerun after the fixes" status="answered">
Each run takes 3 to 8 minutes and about 110k tokens.

<options select="single">
  <option id="once">**Rerun the three tasks once with the fixed skill, against this round's results** (recommended): three agents. The viewer then shows this round's output beside the next.
  </option>
  <option id="three">Three runs per task and version (18 agents), for a pass rate with a spread.
  </option>
  <option id="none">No rerun; the unit tests cover the script fixes.
  </option>
</options>

<answer by="user" at="2026-11-29T19:04" chose="once">

</answer>
</open-question>

## 3a. Decisions

<decision id="D-1" title="Fix every p1 and p2 now: F-1 to F-4, F-6 to F-8; F-5 and the p3s wait" status="locked" date="2026-11-29" from="Q-1">
Each script fix comes with a test that fails on the code before it.
</decision>

<decision id="D-2" title="What the author asked for is the review; anything else goes in the reply" status="locked" date="2026-11-29" from="Q-2">
SKILL.md says so under the opening: what the agent notices beyond the ask is a short list in its reply, loaded only when the author says yes.
</decision>

<decision id="D-3" title="Macros section to references/macros.md; model-picker paragraphs cut" status="locked" date="2026-11-29" from="Q-3">
SKILL.md §1 says what the renderer reads by itself and when to open the file.
</decision>

<decision id="D-4" title="The eval set lives in revise-paper/evals/" status="locked" date="2026-11-29" from="Q-4">
`fixture-paper/` (sources and a plain-LaTeX `main.aux`), `build_fixtures.py` (builds the three repos), `evals.json`, `grade.py`, and a README with the run prompt.
</decision>

<decision id="D-5" title="Rerun the three tasks once with the fixed skill, against round 1" status="locked" date="2026-11-29" from="Q-5">
</decision>

You can also leave comments on any run in the viewer's Outputs tab and press **Submit All Reviews**. I'll read them with your answers.

## 4. What was done

<check id="k-1" status="done">**F-1** `_read_aux` reads `\bibcite{key}{n}` as well as the natbib/hyperref form. Test: `test_F1_citation_numbers_from_a_plain_latex_build`.</check>
<check id="k-2" status="done">**F-2** `reconcile` also compares every file of the revision with no made change (rendered files, documents, `.bib`) with the base, and names each that changed; it shares `revision_files()` with `import-diff`. Tests: `test_F2_reconcile_fails_on_a_changed_file_with_no_record`, `test_F2_reconcile_checks_the_bib_too`.</check>
<check id="k-3" status="done">**F-3** `import-diff` merges changes at most two words apart in one clause (no newline, no `.;:!?` between), and slides a pure insertion or deletion of whole lines to a line start. Tests: `test_F3_import_diff_keeps_a_rewording_as_one_decision`, `test_F3_an_added_preamble_line_is_recorded_as_a_whole_line`, and `test_F3_import_diff_keeps_changes_in_two_sentences_apart` as the guard against over-merging.</check>
<check id="k-4" status="done">**F-4** A plain-text heading is one line framed directly by two rules, or underlined by one. Test: `test_F4_a_letter_paragraph_between_two_rules_is_not_a_heading`.</check>
<check id="k-5" status="done">Six of the seven new tests fail on 6e38166 (the seventh is the over-merge guard). 112 pass. The four science-kg reviews render and report status byte for byte as before.</check>
<check id="k-6" status="done">**SKILL.md**: every command written out in full (F-7); "When the author made the changes" in "Git is the record" (F-6); "What they asked for is the review" under the opening (F-8, D-2); `reconcile` described as covering files with no record; the plain-text heading rule; macros moved to `references/macros.md` and the model-picker paragraphs cut (D-3). 422 → 399 lines.</check>
<check id="k-7" status="done">**evals/** committed (D-4). README gains the `reconcile` command and a pointer to the evals.</check>
<check id="k-8" status="done">**Round 2** (D-5), one run per task with the fixed skill: 8/8, 6/6, 6/6. Round 1's current-skill runs, regraded with the added assertion `nothing-beyond-the-ask`, score 8/8, 5/6, 6/6. The copyedit run now follows the new paragraph: it wrote the list from the diff, kept the reworded clause as one decision, listed the British spellings and venue names in its reply instead of loading them, and `reconcile` checked all 9 files. It took 4.6 minutes against 6.8.</check>

Found during round 2 and fixed in the harness, not the skill:
- The assertions were in `run-1/eval_metadata.json`, inside the folder the agent works in; one agent read them after finishing. They now sit in the config folder, and the evals README says why.
- The trim fixture's proposal titles said §5.2 and §6, where the built paper says §4.2 and §5. One agent noticed it and flagged it in its reply. Fixed in `build_fixtures.py`.

Noticed, not acted on:
- An agent's reply quoting LaTeX (an opening quote is two backticks) lost the quote, because the shell ran the backticks inside the double-quoted `--text`. Text with backticks needs single quotes. That's a note for a later round, not a fix in this one.
- [F-5](#F-5) (reconcile refuses while an accepted proposal is written) was hit again by the comments run, which checked by hand instead.

## Brief (verbatim)

> review the skill with create skill skill

Chat message, 2026-11-29, after the revise-paper rename was committed.

**Addendum, 2026-11-29:** "i gave my feedbacks in the plan" (every question answered with the recommended option, no comments).
