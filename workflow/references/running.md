# Running a round

Read this before starting a run, and when watching one, unsticking one, or ending one. Every
command here is `python3 <skill>/scripts/workflow.py --round <round> <command>`, run from the repo.

## Contents

1. Before the go
2. Starting the run
3. Time, sessions and Claude's windows
4. Billing and spend goals
5. Models
6. Codex
7. Watching
8. Gates and open choices
9. When something stops
10. Stopping, and starting again
11. When the round ends
12. A repo that must patch the engine

## 1. Before the go

A run spends the user's subscription and Codex credits, so it starts only when the user says go.
Before asking for it, have these done:

- the round's plan reviewed in the viewer, and `graph` clean, warnings included;
- `checks` run, and anything that can't run at all fixed;
- `run --dry-run` shown: which steps start first, where the worktrees go, which branch the work
  lands on (`workflow/<round>`, cut from the base);
- `claude auth status` on their subscription (the engine checks this too and refuses an API key
  unless the run has `--api-billing`), and Codex logged in (`codex login status`).

When they say go, use what they named: sessions, time budget, model, spend goal. Don't add options
they didn't ask for.

## 2. Starting the run

Start it detached, so it outlives this conversation, and under `caffeinate` so the Mac doesn't
sleep through it:

```bash
mkdir -p .workflow/<round> && nohup caffeinate -is python3 <skill>/scripts/workflow.py --round <round> \
  run --for 5h --sessions 3 > .workflow/<round>/console-$(date +%Y%m%d-%H%M%S).log 2>&1 < /dev/null &
```

- The engine builds each session's environment itself, from a clean one: this conversation's
  `CLAUDE_CODE_*` variables and the user's API keys don't reach the sessions. `env_pass` names any
  variable they do need.
- Read the console log's first lines: they say which branch the work goes on, the status page's
  address, and what starts. A refusal (the login, a port clash with another round, a bad graph) is
  there too, and the process will have exited.
- Give the user the status page's address and the line to start it themselves from a terminal
  (the same command, with the skill's path spelled out: `~/.claude/skills/workflow/scripts/workflow.py`).
- One run per round at a time: a second `run` refuses while one is going.

`run`'s options:

| Option | Does |
|---|---|
| `--for 5h` | A time budget (`90m`, `1h30m`, `2 hours`). The run uses the whole of it: it waits out usage limits, and while steps wait on the user it does whatever else can go on. At the deadline nothing new starts, and work under way has `deadline_grace_minutes` (15) to finish before it is stopped; the next run resumes it |
| (no `--for`) | Runs until nothing more can go on. If all that's left waits on the user, it ends, and the next run goes on from there |
| `--sessions N` | Claude sessions at once (default: the round's `sessions`, 5) |
| `--model M` | Builds the steps that name no model on M |
| `--codex-budget N` | Codex calls per audit, for steps that set none |
| `--api-billing` | Lets the sessions bill an API key, and lets them go on into extra usage |
| `--spend-goal USD --by WHEN [--max-sessions N]` | A spend goal (section 4) |
| `--only A,B` | Only these steps (and their audits) |
| `--dry-run` | Says what would start, and starts nothing |

## 3. Time, sessions and Claude's windows

- **Sessions share the five-hour window.** At Claude's usage limit, no new turn starts until the
  window resets; turns under way finish, and Codex audits go on. The run says when it resets.
- **Extra usage is off by default.** If Claude Code goes on to extra usage (billed beyond the plan),
  new turns wait for the window's reset, unless the run has `--api-billing` or a spend goal.
- **Calibration.** For each five-hour window the run used, the summary gives a verdict: about right,
  too many sessions, room for more, or the graph held it back (sessions idle with no step ready).
  `reviewing.md` explains them. Carry the suggested `--sessions` into the next run.
- **Priority.** A session already under way goes ahead of new ones. Among new ones, gated steps go
  first, then those with the longest chain still ahead of them, then the target's.

## 4. Billing and spend goals

Costs are shown at API list prices whatever the billing, split into on the plan, as extra usage,
and on an API key. Codex is shown at OpenAI's list prices beside Claude's, as what the same tokens
would cost on the API.

A spend goal is for when the user wants to use credit up by a time ("use up my extra credit before
5"). `run --spend-goal 210 --by 17:00 --max-sessions 6`:

- extra usage is allowed for that run;
- the run tracks its pace against the goal and adds a session (every ten minutes at most, while work
  waits for one) while it's behind, up to `--max-sessions` (default twice the starting sessions);
- it's a goal, not a cap: nothing stops when it's reached;
- the calibration judges the run by the goal instead of the window.

## 5. Models

Steps build on Opus 5.5 at `high`, `xhigh` for foundation, spike, meeting and milestone steps. The
user can name another model for the round (`model`), a step (`model` on the step) or a run
(`--model`). Fable builds at about twice Opus's price per token and takes longer turns, so `graph`
and `run` warn with the factor; pass the warning on before the go.

When a step's checks keep failing: the session is resumed to fix them twice, then a fresh session
at `max` effort takes over, then Fable at `xhigh`. Only if Fable can't fix them does the step stop
for the user. A turn that hits an error or a timeout is resumed, then handed to a fresh session, then
to Fable, before it stops.

## 6. Codex

- **Audits run behind the build.** When a step is done, its audit is queued; Codex reviews the
  step's diff read-only, a Claude session triages the report in the audit's own worktree, fixes what
  is real, and the fixes are merged onto the feature branch. A P0 the triage leaves open is
  recorded in the known issues, and a spare session tries to fix it.
- **The model** is resolved at run start from Codex's model list: one tier below the strongest by
  default. The run's first lines name it.
- **Codex at its limit:** audits wait for the reset it names (or `codex_retry_minutes`), and the
  build goes on.
- **Codex out of credits:** one notification, and the audits wait while the build goes on. Every
  `codex_credits_retry_minutes` (2 hours) one audit quietly tries again; when one succeeds, the user
  is told and the audits go on. Once every step is built, the user is asked once what to do with the
  audits still waiting:
  - `audits wait`: keep waiting for credits;
  - `audits claude`: a fresh Opus session audits each, read-only, in Codex's place;
  - `audits leave`: leave them unaudited (the review lists them).

  Without a time budget the run ends on the question, and the next run does what they chose. They
  can answer before they're asked; Claude still audits only once every step is built.

## 7. Watching

- **The status page** (`dashboard`, or the address in the console log) shows the graph, each step's
  state, time and cost, Claude's window and Codex, what needs the user, and the events. It stays
  right for a finished run.
- **`status`** prints the same in the terminal. Answer "how's it going?" from it, in a few lines:
  steps done of all, what's running, anything waiting on the user, time left, cost so far.
- **Pass on what matters.** Every event the user should hear about is written to
  `.workflow/<round>/events.jsonl` with `"notify": true`. Watch for them with the Monitor tool:

  ```bash
  tail -n 0 -F .workflow/<round>/events.jsonl | grep --line-buffered '"notify": true'
  ```

  For each line, send it to the user's phone with PushNotification (step, event and detail in a
  sentence), and say it in the chat. The engine also shows them as macOS notifications.

| Event | What to do |
|---|---|
| `needs you before it starts`, `needs you`, `needs you: an open choice` | Section 8 |
| `stopped: it needs you`, `its audit needs you`, `the P0 fixes need you` | Section 9 |
| `Codex is out of credits`, then the question about the audits | Section 6; give them the three answers |
| `a design decision is overturned` | Tell them which; the steps after it build to the change in the design-changes doc. Ask whether the plan should change |
| `lanes met here: try it on ...` | A milestone landed: tell them what they can try, and on which branch |
| `Claude Code went on to extra usage` | New turns wait for the reset; ask whether they want `--api-billing` for the next run |
| `time's up`, `over`, `stopped` | The run has ended: go to section 11 |

Don't stop the run, kill its sessions, or edit `.workflow/` while it runs, unless the user asks.

## 8. Gates and open choices

While a step waits on the user it holds no session, and everything that doesn't depend on it goes
on. Pass the user's words on as they gave them.

- **`gate = "before"`:** tell them what the step's `notes` ask them to decide. Their answer goes in
  with `approve <step> --note "..."`, and becomes part of the step's brief.
- **`gate = "after"`:** the step has built what it can and passed its checks. Open its
  `docs/steps/<id>-instructions.md` (in the lane's worktree, which the event names) and walk them
  through it: what to sign in to, what to run, what to look at. When they're done,
  `approve <step> --note "what you found"`; a finishing turn records their results. If they ran it on
  their own accounts, only counts and timings are kept, never what was recorded.
- **An open choice Fable left to them:** open `.workflow/<round>/choices.md` in the interactive-plan
  viewer. The question has the options the session saw, what each costs, which it leans to, and what
  Fable says they should weigh. They answer there, or tell you; pass the answer with
  `approve <step> --note "..."` (a note is required). The step's session goes on with it.
- **Fable's calls** are in the same file as decisions. If the user overturns one, tell them what it
  changes: the step may already be built on it. Pass the new call to the step (if it is still
  running, at its next gate or as a `retry`) or to a later step's plan entry.

`approve` works on a running round (the run picks it up) or between runs (the next one does).

## 9. When something stops

A step stops only after the whole ladder (fixes, a fresh session at `max`, Fable) failed. Read why
before saying anything: `status` gives the reason, `log <step>` the transcripts and the last check
output.

- `retry <step>` tries it again from where it stopped; `retry <step> --fresh` starts it over from
  the commit it started on, dropping what it built (a step only). Both work on a running round or
  for the next run.
- An audit that stopped: `retry <step>` (an audit is named by its step). A P0 fix that stopped:
  `retry fix-<step>`. `status` names each.
- A worktree or branch kept "with uncommitted changes" is left for the user to look at; nothing is
  deleted that isn't merged.

## 10. Stopping, and starting again

- **`stop`:** nothing new starts; turns under way finish, then the run ends. The next `run` goes on.
- **A killed run** (Ctrl-C, a reboot) resumes at the next `run`: each session's unfinished turn is
  resumed in the same session, a merge half done is redone, and processes left over are stopped.
  An interrupted run writes where each of its tasks was waiting to `.workflow/<round>/runs/stacks-*.txt`.
- **Changing course:** to change a step's plan entry or checks, stop the run, edit the plan and
  `graph.toml`, run `graph`, and start again. A step already done isn't rebuilt; `retry --fresh`
  rebuilds one that stopped.

## 11. When the round ends

When every step is merged, the lanes' worktrees and branches are removed, and the work is on the
round's feature branch, `workflow/<round>`. The base branch is untouched.

1. Read the run's last events: what's done, what's left (audits, P0 fixes, steps waiting on the
   user), and the window verdicts.
2. Do the review (`reviewing.md`).
3. Ask whether to push `workflow/<round>`. Push only on a yes, and ask again next time.
4. Merging it into the base is the user's, or yours when they ask.

If steps are left, say which and why, and what the next `run` would do.

## 12. A repo that must patch the engine

`eject` copies the engine, its page, report and prompts into `tools/workflow/engine/`. From then on
the skill's engine hands every command in that repo to the copy (`WORKFLOW_SKILL_ENGINE=1` runs the
skill's own). Prefer a prompt override in `tools/workflow/prompts/` when wording is all that needs to
change; eject only for a change to the engine itself, and tell the user the copy no longer gets the
skill's fixes.
