# revise-paper evals

Three tasks a fresh agent runs with the skill, graded against the review folder it leaves. They
were made for the skill-creator review of 2026-11-29 (`../plans/2026-11-29-skill-creator-review.plan.md`):
run them again before and after a change to SKILL.md or `revise.py` that touches what an agent does.

| eval | the author asks | what it checks |
|---|---|---|
| 0 `rr-response-letter` | propose changes for R2's four points, with the letter text for each | the plain-text letter is reviewed in place, paper and letter in one decision, a new `\cite` with its bib entry, no invented numbers, nothing beyond R2 |
| 1 `import-copyedit-pass` | set up review of the copyedit commit they made by hand | no limit, every change (preamble and `.bib` too) imported and reconciled, nothing of the agent's own loaded, repo untouched |
| 2 `revise-after-comments` | deal with two comments on trim proposals, one already accepted and written | revise by replacement, never by amending its own proposal; the rejected P02 left alone |

## Run an iteration

Everything goes in the gitignored `revise-paper-workspace/` beside the skill.

```bash
python3 ~/.claude/skills/revise-paper/evals/build_fixtures.py ~/git/joseph-no-skills/revise-paper-workspace/fixtures
```

For each eval and configuration, copy the fixture repo named in `evals.json` to
`iteration-N/eval-<id>-<name>/<config>/run-1/paper`, make an empty `outputs/` beside it, copy
`eval_metadata.json` (id, name, prompt, assertions) into the eval folder and the `<config>` folder
(not `run-1/`: the agent works there and would read the assertions), and
start one agent per run, all in one turn, with this prompt (`<run>` is the run folder):

```text
You are testing a Claude Code skill by using it on a realistic task. Act exactly as Claude Code
would for a real user: read the skill, follow it, and do the task.

- Skill: <SKILL.md path>. Read it in full first and follow it.
- The paper folder the user means: <run>/paper (a git repo).
- The user's message, verbatim:

"<prompt from evals.json, with <paper> replaced by <run>/paper>"

Constraints of the test harness (not part of the user's request):
- You cannot ask the user anything. Where the skill or your judgement says to ask, put the
  question in your final message and carry on with what you can do without the answer.
- Do not start the viewer (app/server.mjs): its port serves the user's own live review. Tell the
  user in your final message what they would open, as the skill says.
- Work only inside <run>/ (plus the skill's own files, read-only, but not its evals/ or plans/).
  No git push (there is no remote).
- When done, write two files to <run>/outputs/:
  - final_message.md: your reply to the user, exactly as you would send it.
  - commands.md: every command you ran against the skill's script, in order, each with a
    one-line note of its result (refusals and errors verbatim).
```

The baseline is the skill before the change: `git archive <rev> revise-paper/SKILL.md
revise-paper/scripts | tar -x -C revise-paper-workspace/skill-snapshot`, with the prompt pointing
at the snapshot's SKILL.md and script. Record each agent's `total_tokens` and `duration_ms` from
its completion notice in `run-1/timing.json` as it arrives; nothing else keeps them.

Then grade, write the judgement calls, and aggregate:

```bash
python3 ~/.claude/skills/revise-paper/evals/grade.py revise-paper-workspace/iteration-N
```

`grade.py` checks every assertion it can against the run's review folder and git state, and
writes `grading.json` plus readable `outputs/review-summary.md` and `outputs/paper-git.txt` for
the viewer. Four assertions need judgement (marked `JUDGE`): read the evidence it prints and
record each in `iteration-N/judgements.json` as `{"<name>/<config>": {"<key>": [true, "why"]}}`,
then grade again. skill-creator's `aggregate_benchmark` and `eval-viewer/generate_review.py`
read the result (put `with_skill` before its baseline in `benchmark.json`).
