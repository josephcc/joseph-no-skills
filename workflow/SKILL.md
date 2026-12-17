---
name: workflow
description: Build software as a graph of steps that parallel Claude Code sessions implement in git worktrees, each step audited by Codex, with a live status page and an audit of every Claude and Codex token. Plans the graph as an interactive plan, checks it, runs it detached for a time budget, watches it (gates, open choices, Codex out of credits), and reviews the round with a report and a reflection, then plans the next round. Use it whenever the user wants a design, plan or feature list implemented by several agents in parallel, asks to split work into steps or lanes with a dependency graph, to start, watch, stop or resume a run of the work graph or orchestrator, to approve a step that waits on them or tell it how their part went (a sign-in, something to try, an open choice), to see how a round went or where the tokens went, or to brainstorm the next round. Not for the built-in Workflow tool's scripts, for mapping a scientist's workflow, or for a single Codex audit.
---

# Workflow: a work graph built by parallel sessions

A **round** is a graph of steps. Each step is built by a `claude -p` session in its lane's git
worktree, must pass its checks, and is then audited by Codex in the background. Lanes meet on the
round's feature branch. The engine runs it all, keeps a per-turn ledger of Claude's and Codex's
tokens, and serves a live status page.

`<skill>` below is this skill's base directory, given when it loads. The engine is
`<skill>/scripts/workflow.py`; run it from the repo, and add `--round <name>` when the repo has
more than one round. The user can run the same lines from their own terminal:
`python3 ~/.claude/skills/workflow/scripts/workflow.py <command>`. Give them the exact line.

In a repo that uses it:

```text
tools/workflow/config.toml        the repo's settings: rules, design, checks, protected paths, lane_env
tools/workflow/prompts/           prompt overrides, if any (the defaults are in <skill>/scripts/prompts/)
tools/workflow/<round>/plan.md    the round's plan, an interactive plan the user reviewed
tools/workflow/<round>/graph.toml the round's steps and settings
.workflow/<round>/                the records, ignored by git: state, events, usage ledger, transcripts
```

## What the user expects, every time

These come from the rounds this skill was built from. Hold to them unless the user says otherwise
for this round.

- **Nothing runs without their go.** Plan, check and show the graph, then wait. Real runs spend
  their subscription and Codex credits. When they say go, use the sessions, time budget and model
  they named.
- **Nothing is pushed.** Sessions never push, and the engine sets git up so they can't. When a
  round ends, ask whether to push `workflow/<round>`, and push only on a yes, each time. Their base
  branch is never changed: merging the feature branch is theirs, or yours when they ask.
- **It runs on their plan.** Costs are shown at API list prices, as use, not as a bill. Extra usage
  (billed beyond the plan) only with `--api-billing` or a spend goal they asked for.
- **Opus 5.5 builds.** Fable can be named for a round, a step or a run, and the engine warns how
  much more of the five-hour window it takes. Fable at `xhigh` is the last try before anything
  stops for the user.
- **Codex audits never block.** Two Codex calls per audit by default, on the model one tier below
  OpenAI's strongest. If Codex is out of credits, audits wait and the build goes on; the user is
  asked once, only after every step is built.
- **It stops for the user only when it must**, in the three cases in "Gates and open choices",
  and otherwise goes on and tells them. With a time budget, it uses the whole time.
- **Plans are interactive plans.** Everything the user reviews (the round's plan, the reflection,
  the next round's brainstorm, open choices) is written in the interactive-plan format and opened in
  its viewer. Load the interactive-plan skill before writing one.
- **Sessions are never given more permission.** They run in auto mode; never use
  `bypassPermissions` or `--dangerously-skip-permissions`, and the engine refuses settings that
  would. Codex runs read-only. The status page listens on 127.0.0.1 only.

## The five phases

```text
1 Plan  ->  2 Check  ->  (the user says go)  ->  3 Run  ->  4 Watch  ->  5 Review  ->  next round: 1
```

Find where the user is. "Implement this design in parallel" starts at 1; "start the run" at 3 if
the round exists; "how's it going" is 4; "how did it go" or "where did the tokens go" is 5;
"what should we build next" is the next round.

### 1. Plan the graph

Read `references/planning.md` before cutting anything, and `references/graph-file.md` for the
graph file's fields. In short:

1. Read the design and the repo's rules (CLAUDE.md). If the repo has no `tools/workflow/config.toml`,
   start one from `<skill>/assets/config.example.toml`: its checks, setup, protected paths and
   per-lane variables are what make sessions independent.
2. Write `tools/workflow/<round>/plan.md` from `<skill>/assets/plan.example.md`: the steps, lanes,
   needs and "done when" of each, and the mermaid graph, with the user's request verbatim in its
   brief. Then `graph.toml` beside it, from `<skill>/assets/graph.example.toml`.
3. Lint the plan, open it in the viewer, and let the user review it in passes. Offer a Codex audit
   of the plan on OpenAI's strongest model (the codex-audit skill) before it's final.

### 2. Check it

```bash
python3 <skill>/scripts/workflow.py --round <round> graph            # validate; lanes, levels, critical path, run order
python3 <skill>/scripts/workflow.py --round <round> graph --mermaid  # the graph, for the plan
python3 <skill>/scripts/workflow.py --round <round> checks           # setup and every check, once, on the base
python3 <skill>/scripts/workflow.py --round <round> run --dry-run    # what would start first, where work lands
```

`graph` refuses a graph with a cycle, a missing need, a lane that isn't a chain, a step with no
checks, or settings that loosen permissions. Fix every warning it prints: a check that selects tests
by `Q1` also selects `Q10`'s. `checks` runs in a throwaway worktree; a check may fail there because
the step adds what it tests, but one that can't run at all must be fixed now, not after sessions
are paid for. It also names each step whose checks all pass already: those checks can't tell a
built step from an empty one. Give such a step a check of its own that fails until it is built, or
tell the user why it doesn't need one (it only reshapes code). Show the user the run order and the
critical path, and wait for their go.

### 3. Run

Only on the user's go. Read `references/running.md` first. Launch it detached, so it outlives this
conversation, with the sessions and time budget they named:

```bash
mkdir -p .workflow/<round> && nohup caffeinate -is python3 <skill>/scripts/workflow.py --round <round> \
  run --for 5h --sessions 3 > .workflow/<round>/console-$(date +%Y%m%d-%H%M%S).log 2>&1 < /dev/null &
```

The engine builds the sessions' environment itself (none of this conversation's variables reach
them) and checks the login is their subscription before it starts. Add `--model`, `--codex-budget`,
`--api-billing` or `--spend-goal ... --by ...` only when the user asked. Then give them the status
page's address (the first lines of the console log, or `.workflow/<round>/dashboard.json`) and the
command they'd use to start it themselves.

### 4. Watch

While the run goes, keep the user informed without making them ask:

- Watch `.workflow/<round>/events.jsonl` with the Monitor tool. Every event the user should hear
  about carries `"notify": true`; send each to their phone with PushNotification and say it in the
  chat in a line. The engine also shows them as macOS notifications.
- "Status?" gets a short answer from `status`, not a guess.
- A step that waits on them, an open choice, Codex out of credits, a step that stopped, time up:
  each has its own handling in `references/running.md`. Walk them through it, then run the command
  the event names (`approve`, `retry`, `audits`).
- Never stop the run, kill its sessions or edit its records unless they ask. `stop` lets running
  turns finish; a run that is killed resumes where it was at the next `run`.

### 5. Review

When the run ends, or whenever they ask how it went, read `references/reviewing.md` and follow it:
the report (`review --artifact`), the figures from the records only, the reflection as an
interactive plan, and the report published as a private artifact. When the round's steps are all
done, ask whether to push its feature branch (see above).

### The next round

It starts as an interactive plan, not a graph: the ideas ranked in a check-table (at least 30 when
they ask for a brainstorm), the forks as questions, their request verbatim in the brief. Review
passes until they say it's ready; only then cut it into a new round's graph and go back to phase 2.
`references/planning.md`, "The next round", has the details.

## Gates and open choices

A step stops for the user in three cases only:

| Case | How | What the user does |
|---|---|---|
| They asked to weigh in before it starts | `gate = "before"` on the step; its `notes` say what to decide | `approve <step> --note "..."`; the note goes into the step's brief |
| It needs them to do something (sign in, try it, look it over) | `gate = "after"`; the step builds and passes its checks, then waits; its session wrote `docs/steps/<id>-instructions.md` | Follow the instructions, then `approve <step> --note "what you found"`; a finishing turn uses the note |
| A session met an open choice nothing settles | The session reports it; Fable at `xhigh`, read-only, decides it if it can, and the session goes on | Only if Fable leaves it open: answer it in `.workflow/<round>/choices.md` (open it in the viewer), then `approve <step> --note "your answer"` |

While a step waits on the user it holds no session, and everything that doesn't depend on it goes
on. Fable's calls are in `choices.md` as decisions the user can overturn; pass an overturned call to
the step or a later one. A step whose checks keep failing isn't a gate: it goes to a fix, a fresh
session at `max`, then Fable, and stops only if Fable can't fix it.

## Commands

| Command | Does |
|---|---|
| `rounds` | The repo's rounds, newest first, and how far each got |
| `graph [--mermaid]` | Validate the round's graph; print lanes, levels, critical path, run order |
| `checks` | The setup and each distinct check once on the base, in a throwaway worktree |
| `run [--for 5h] [--sessions N] [--model M] [--codex-budget N] [--api-billing] [--spend-goal USD --by WHEN [--max-sessions N]] [--only A,B] [--dry-run]` | Run until done, the time budget's end, or `stop` |
| `status` | Budgets, Codex, the goal, then one line per step |
| `dashboard [--no-open]` | The live page, also right for a finished run |
| `approve <step> --note "..."` | Let a step that waits on the user go on |
| `retry <step> [--fresh]` | Try a stopped step, audit or P0 fix again; `--fresh` starts a step over |
| `audits wait\|claude\|leave` | While Codex is out of credits: keep audits waiting, have Opus audit them read-only once every step is built, or leave them |
| `stop` | Start nothing new; running turns finish |
| `log <step>` | A step's transcripts, checks, audits and merges |
| `review [--artifact] [--open]` | The round's report, rounds side by side, the token audit |
| `ledger [--rebuild [--force]]` | Usage by model, role, billing and step; rebuild it from transcripts for an old round |
| `eject [--force]` | Copy the engine into `tools/workflow/engine/` for a repo that must patch it |

## What to read when

| When | Read |
|---|---|
| Cutting a design into steps, setting up a repo, the next round | `references/planning.md` |
| Writing or changing `graph.toml` or `config.toml` | `references/graph-file.md` |
| Starting, watching, unsticking or ending a run | `references/running.md` |
| After a run: the report, costs, the reflection, the artifact | `references/reviewing.md` |
| Changing what sessions are told | `<skill>/scripts/prompts/`; override one by copying it to `tools/workflow/prompts/` (or `tools/workflow/<round>/prompts/`) |
