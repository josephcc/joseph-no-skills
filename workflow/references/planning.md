# Planning a round

Read this before cutting a design or a feature list into a round's graph, when setting a repo up
for its first round, and when the user asks what to build next. The aim is a graph that several
sessions can build at once without stepping on each other, and that each session can finish alone.

## Contents

1. Before you start
2. Setting a repo up (its first round)
3. Cutting the work into steps and lanes
4. The round's plan
5. The graph file, and checking it
6. Review passes
7. The next round

## 1. Before you start

- Read the repo's rules (CLAUDE.md), the design, and whatever the user pointed at.
- `rounds` lists the repo's earlier rounds. If there are any, read the last one's
  `tools/workflow/<round>/review.md` (the reflection) and its known issues: what held it up and what
  it carried forward belong in this plan.
- Name the round: lowercase letters, digits and hyphens (`first`, `qol`, `sync-v2`). Its branches,
  refs, ports and records all carry the name, so rounds never meet.

## 2. Setting a repo up (its first round)

A repo keeps its settings in `tools/workflow/config.toml`; start from
`<skill>/assets/config.example.toml` and fill in, with the user, what makes sessions independent.
`graph-file.md` has every setting. The ones that matter most:

- **`project`, `rules`, `design`:** how prompts name the project, and the docs every session reads
  first. A step names the design decisions it builds (`design = ["D3", "D7"]`).
- **`checks`:** the commands every step must pass (`pnpm check`, `pytest -q`). A step adds its own,
  usually its tests selected by its id: `pnpm e2e --grep "Q5:"`. A step is done when its checks pass,
  so a round needs at least one, and checks are the only thing that makes "done" mean something.
- **`setup`, `setup_when`:** what a fresh worktree needs before its checks run
  (`pnpm install --prefer-offline`, once `package.json` exists).
- **`protected`:** paths only foundation and meeting steps may change, typically the shared
  contracts or interfaces. Other lanes build against them and leave them alone.
- **`lane_env`:** variables that keep lanes apart at run time: a port block per lane
  (`PORT_BASE = "{port}"`), a data directory per lane (`APP_DATA = "{lane_dir}/data"`). Without
  them, two lanes' tests fight over one port or one database.
- **`.gitignore`:** add `.workflow/`. The records hold transcripts and logs.

Settings in config.toml hold for every round; a round's `graph.toml` can override any of them in its
`[defaults]`.

## 3. Cutting the work into steps and lanes

These are the rules that made the first rounds work. Explain them to the user when a cut departs
from one.

- **A contracts step first.** A `kind = "foundation"` (or `"milestone"`) step defines the shared
  interfaces, each with a fake, before any lane starts. Every lane then builds against the contract
  alone, and lanes rarely conflict.
- **Meeting steps own shared changes.** Where lanes meet (`kind = "meeting"` or `"milestone"`), a
  step merges them onto the feature branch and is the only kind besides a foundation step allowed
  to change the protected paths. A lane that needs a contract changed says so in its handoff note;
  the next meeting step makes the change.
- **Risky unknowns become spikes, early.** A `kind = "spike"` step answers one question (does the
  API allow this, is this fast enough) with a small experiment, writes `docs/spikes/<id>.md`, and
  says which design decisions it confirms, puts at risk or overturns. Put spikes at the front, so an
  overturned decision changes the plan before much is built on it.
- **Steps that need the user go first.** A step with a gate starts as early as its needs allow (the
  engine also favours it), so the user's part overlaps other work instead of holding up the end.
- **A lane is a chain.** Each step in a lane needs the one before it, and the lane's steps share one
  worktree and branch. Steps that don't depend on each other go in different lanes. `graph` refuses
  a lane that isn't a chain.
- **A step is one session's work.** Something a session can build, test and document in one sitting,
  with a "done when" its checks can verify. If you can't write the check, the step is too vague; if
  the "done when" has five unrelated parts, it's two steps.
- **Ids in tests and commits.** Each step's tests are named with its id and a colon
  (`test('Q5: a pin survives a restart')`), and its checks select them by `"Q5:"`, so `Q1`'s check
  doesn't also run `Q10`'s tests. Commits start with the id too. `graph` warns when a check would
  select another step's tests.
- **Handoff notes.** Each step writes `docs/steps/<id>.md`: what it built, how to run it, what is
  stubbed, what the next steps should know. The steps after it read it first.
- **A target.** If the round is for one outcome (the milestone at the end), set `target` to it: the
  steps it needs start before the ones it doesn't.
- **Width.** The most lanes that can run at once bounds how many sessions help. Note it in the plan;
  the run's calibration later says whether the session count was right.

### When a step stops for the user

Only in the three cases the user settled on, and only these:

- **`gate = "before"`:** the user asked to weigh in before the step starts. Its `notes` say what to
  decide; their `approve --note` goes into its brief.
- **`gate = "after"`:** the step needs the user to do something: sign in, try it by hand, look at a
  result. It builds what it can and passes its checks, writes `docs/steps/<id>-instructions.md`, then
  waits. Its `notes` say what the user will do.
- **An open choice**, met while building, which nothing settles: the session reports it, Fable at
  `xhigh` decides it if it can, and only a choice Fable leaves open waits for the user. Nothing in the
  graph marks these; they come up at run time.

Don't add a gate to be careful. A step that might go wrong gets better checks, not a gate: failing
checks already go to a fix, a fresh session at `max` effort, then Fable, before anything stops.

## 4. The round's plan

Write `tools/workflow/<round>/plan.md` in the interactive-plan format (load that skill), starting from
`<skill>/assets/plan.example.md`. It holds:

- the preamble (**Status**, **Date**, **Branch**: the base and the feature branch, **Inputs**,
  **Scope**);
- the round's own decisions, as `<decision>` tags, that steps can name in `design`;
- the steps, grouped by lane, in tables: the step's id and title, what it builds (concrete: the
  screens, calls, files and behaviours), the design decisions, what it needs, and "done when";
- the graph in mermaid, with a line on the width and the critical path;
- "For every step": the rules that hold across steps (where tests run, what never to touch);
- what isn't in this round, so the user sees what was left out;
- the user's request, verbatim, in `## Brief (verbatim)` at the end, with later instructions as
  dated addenda.

Each step's entry in the plan is what its session reads to know what to build. Write it for a
capable engineer who has read the design and nothing else.

## 5. The graph file, and checking it

Write `tools/workflow/<round>/graph.toml` from the plan (`graph-file.md` has every field;
`<skill>/assets/graph.example.toml` is a start). Set `plan` to the plan's path. Then:

```bash
python3 <skill>/scripts/workflow.py --round <round> graph
python3 <skill>/scripts/workflow.py --round <round> graph --mermaid
```

Fix what `graph` refuses and every warning it prints. Paste `graph --mermaid`'s output into the
plan's graph section, so the picture the user reviews is the one that runs. If the user named a
model other than Opus for building, show them the Fable warning `graph --model` prints.

## 6. Review passes

Lint the plan, open it in the viewer, give the user the link, and wait for them to say they've
given feedback. On each pass: read every answer, comment and check-table pick; turn answered
questions into decisions; reply to comments (the user resolves them); keep the graph file in step
with the plan. Before the plan is final, offer a Codex audit of the whole plan on OpenAI's strongest
model, through the codex-audit skill.

When the user says it's ready, go on to phase 2 in SKILL.md: `checks`, then their go.

## 7. The next round

After a round's review, or when the user asks what to build next, the next round starts as an
interactive plan, not a graph. Don't write a graph until the user says the plan is ready.

1. **Write the brainstorm** as `tools/workflow/<new-round>/next.md` (or where the user wants it), in
   the interactive-plan format:
   - the ideas in a `<check-table>`, ranked, at least 30 when the user asks for a brainstorm, with
     columns such as rank, feature, area, what the user gets, effort (relative to steps they know)
     and what it needs first; nothing pre-ticked unless you say so in the prose;
   - what the last round carried forward: P0s still open, audits left unaudited, decisions the
     sessions overturned, notes from gates the build didn't act on, and the reflection's findings;
   - the forks as `<open-question>`s;
   - their request verbatim in the brief.
2. **Review passes** until the user says it's ready. Read the picks back with the interactive-plan
   skill's `bun run checked` script, not by eye.
3. **Cut the picks into a round:** the new round's `plan.md` and `graph.toml`, by the rules above.
   Its base is usually the last round's feature branch if that isn't merged yet, else the main
   branch; ask if it isn't clear. Then review that plan like any other.
4. **The run starts on the user's go**, as always.
