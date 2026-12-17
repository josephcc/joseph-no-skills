# Reviewing a round

Read this when a run has ended and the user wants to know how it went, or asks for the review, the
report, the costs, or what to change next time. A review gives the user five things: the status page
(right for a finished run), a static report, every round side by side, a written reflection they can
comment on, and a private artifact of the report.

## 1. Make the report

```bash
python3 <skill>/scripts/workflow.py --round <round> review --artifact
```

It writes two files and prints a summary:

- `.workflow/<round>/report.html`: the round's report. It opens from disk with no server. It has
  the graph, each step (what its session said it did, its working time and waits, its cost, its
  audit, its handoff note and audit record read from the feature branch), Fable's calls and the
  user's answers at gates, the token audit, and every round in the repo side by side.
- `.workflow/<round>/report-artifact.html`: the same page without anything that could be code, a
  file's contents, a path on this machine or a command. This is the only one to publish.
- On the terminal: every round side by side, what held this round up (its waits, by kind), and the
  token audit's checks.

Open the report for the user (`review --open`, or give them the path). The live page, from
`dashboard`, also reads right for a finished run: it shows how long the run took and where it ended,
with no clock or projection.

## 2. Read the records before saying anything about them

Every figure you quote comes from the report, `review`'s output, `ledger` or `status`. Never estimate
a cost, a time or a count: if a figure isn't there, say so.

**The token audit's checks.** A `!` means a figure disagrees with the ledger, the per-turn record in
`.workflow/<round>/usage.jsonl` that every cost and token count is built from.

| Check says | On a round this engine ran | On a round from the old harness |
|---|---|---|
| Claude's ledger total differs from the status page's | A bug: tell the user, with both figures | Expected: the old page counted every resumed turn again |
| Codex tokens differ, or the page has 0 | A bug | Expected: the old harness recorded none |
| Codex calls finished without tokens | `CODEX_HOME` moved or was cleaned since the run | Run `ledger --rebuild --force` while Codex's session files still exist |
| Claude turns used tokens but have no cost | Claude Code's output changed: tell the user | Same |

Costs are at API list prices, as Claude Code reports them, whatever the billing. The billing line
splits them: on the plan, as extra usage (billed beyond it), and on an API key.

**Time.** A step's time is split into working and waiting: for Claude's usage limit, for a free
session, for the user, and for the next run. Rounds from before the split show each step's whole
time, marked with `*`. "Working" in the rounds table is summed over steps, so with sessions side by
side it can pass the run time.

**Calibration verdicts**, one per five-hour window the run used:

| Verdict | Means | Advice to carry forward |
|---|---|---|
| too early to tell | under 15 minutes of readings | none |
| about right | the window ran out near its reset | keep the session count |
| too many sessions | it ran out well before its reset | the suggested `--sessions` |
| room for more sessions | sessions were busy, and the window had room | the suggested `--sessions`, up to the graph's width |
| the graph held the run back | sessions sat idle with no step ready | more sessions won't help; a wider graph would |
| spending on purpose | the run had a spend goal or API billing | judge it by the goal's pace instead |

The window's use is the whole account's: anything else the user ran on Claude meanwhile counts too.
Claude's "other" usage scope is weekly; the verdict mentions it only when it is at least half used.

## 3. Write the reflection

Load the interactive-plan skill and write `tools/workflow/<round>/review.md` in its format, next to
the round's `graph.toml` and `plan.md`. Keep the user's request, verbatim, in its brief. It answers
three questions, each from the records:

1. **What held the run up.** Rank the causes by hours lost, with the figures: waits on the limit,
   for a session, on the user, between runs; Codex down or out of credits; checks that kept failing,
   rescues and Fable's calls; steps on the critical path that ran long. Name the steps.
2. **What it would change.** Sessions (from the verdicts), the time budget, a spend goal, and the
   graph's shape: a lane that ran its steps one after another though they didn't need each other, a
   gate that stopped work that didn't depend on it, a step too big for one session. Write each
   change you recommend as a `<finding>`; write each fork the user should decide as an
   `<open-question>` with the options.
3. **What to carry into the next round.** P0s still open (the round's known issues), audits left
   unaudited, design decisions the sessions overturned, and anything the user said at a gate that
   the build didn't act on.

Lint it, open it in the viewer, and give the user the link. Review it in passes when they ask, as
with any interactive plan.

## 4. Publish the artifact

The report goes up as an artifact, private to the user until they share it. Publish only
`report-artifact.html`, never `report.html`, which has handoff notes, paths and the event log.

- Before the session's first publish, read the artifact server's guide (its `pages` topic).
- Publish the file with `publish_files`: `as` is `index.html`, `path` is the absolute path of
  `.workflow/<round>/report-artifact.html`, the title is "Round <round>: review", the icon `chart`.
- Save what it returns (slug, version, URL) to `.workflow/<round>/artifact.json`. At the next review
  of the same round, read that file and republish to the slug with its version as `base_version`,
  so the user keeps one link per round.
- Don't change who can see it: sharing is the user's to do. Give them the link and say it is
  private to them.

## 5. Then, if they want, the next round

The next round starts as an interactive plan, not a graph: see `planning.md`, "The next round".
