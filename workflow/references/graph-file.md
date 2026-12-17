# The graph file and the repo's settings

Read this when writing or changing a round's `graph.toml` or the repo's `config.toml`.

## Contents

1. Where settings come from
2. A step's fields
3. Every setting
4. A small example
5. What `graph` checks

## 1. Where settings come from

From lowest to highest, each overriding the one before:

1. the engine's defaults (below);
2. the repo's `tools/workflow/config.toml`, its settings at the top level;
3. the round's `tools/workflow/<round>/graph.toml`, its settings under `[defaults]`;
4. a step's own field, for the few settings a step can set (`model`, `effort`, `checks`,
   `codex_budget`);
5. the run's flags: `run --model`, `--sessions`, `--codex-budget`, for that run only. A step's own
   `model` or `codex_budget` still wins over the run's.

Tables such as `lane_env` and `kind_effort` merge key by key across layers. A setting the engine
doesn't know is kept and warned about (`graph` prints "unknown setting ... (a typo?)"). Two names from
the first harness are read as their new ones: `main_branch` is `base`, `integration_branch` is
`branch`. `state_dir` is ignored: a round's records are always in `.workflow/<round>/`.

The round's name is its folder's (`tools/workflow/<round>/graph.toml`), or `round` under
`[defaults]`. Lowercase letters, digits and hyphens.

## 2. A step's fields

Each step is a `[[step]]` table, in the order the plan lists them.

| Field | Required | Means |
|---|---|---|
| `id` | yes | Unique; short and capitalised by convention (`C0`, `Q5`, `M1`). Tests and commits carry it as `<id>:` |
| `lane` | yes | The lane it builds in. A lane is a chain: each step needs the one before it in the same lane |
| `title` | no | A few words; the page and the prompts use it |
| `needs` | no | Step ids that must be finished first. Within a lane, the previous step; across lanes, the steps whose work it builds on (their lanes are merged into its worktree) |
| `kind` | no | `step` (default), `foundation` (defines shared interfaces; may change `protected`), `spike` (an experiment that writes `docs/spikes/<id>.md` with verdicts on design decisions), `meeting` or `milestone` (where lanes meet: merged onto the feature branch at once; may change `protected`) |
| `design` | no | The design decisions it builds, by id, from the `design` doc or the plan |
| `checks` | no | Its own checks, replacing the round's; usually the round's plus its tests by id: `["pnpm check", "pnpm e2e --grep \"Q5:\""]` |
| `effort` | no | `low` to `max`; default `kind_effort` for its kind, else `effort` |
| `model` | no | Builds this step on another model, such as `claude-fable-5-2` for one hard step; `graph` and `run` warn about Fable's cost |
| `codex_budget` | no | Codex calls for this step's audit; 3 for a hard step, 0 for none |
| `gate` | no | `"before"`: waits for the user's note before it starts. `"after"`: builds, passes its checks, then waits for the user to do something (`"you"`, the old name, means `"after"`). See SKILL.md, "Gates and open choices" |
| `notes` | no | Anything its session must know that its plan entry doesn't say. For a gated step: what the user will decide or do |

## 3. Every setting

### What sessions are told

| Setting | Default | Means |
|---|---|---|
| `project` | the repo's name | How prompts name the project |
| `rules` | `"CLAUDE.md"` | The project's rules, read first by every session; `""` for none |
| `design` | `""` | The design doc whose decisions steps name in `design` |
| `plan` | `""` | The round's plan; each step's entry in it says what to build |
| `frozen` | `[]` | More docs sessions must not edit (the design and the plan never are) |
| `protected` | `[]` | Paths only foundation, meeting and milestone steps may change |
| `preferences` | `""` | A doc of the user's standing preferences, which Fable reads to decide open choices |
| `step_notes` | `"docs/steps"` | Where each step writes `<id>.md`, its handoff note (and `<id>-instructions.md` for a gate) |
| `spikes` | `"docs/spikes"` | Where each spike writes `<id>.md` |
| `design_changes` | `"docs/design-changes.md"` | Where spikes record decisions they overturned, and the change |
| `known_issues` | `"docs/known-issues.md"` | Where audits record the P0s they left open |
| `audits` | `"docs/audits"` | Where each audit's triage writes `<key>.md` |

### Checks

| Setting | Default | Means |
|---|---|---|
| `checks` | `[]` | Shell commands every step must pass; a step may set its own. A round needs at least one |
| `setup` | `[]` | Run before the checks in a worktree, such as `pnpm install --prefer-offline` |
| `setup_when` | `""` | Run the setup only once this file exists, such as `package.json` |
| `check_timeout_minutes` | `30` | Per command |

### Claude

| Setting | Default | Means |
|---|---|---|
| `model` | `"claude-opus-5-5"` | Builds steps; a step or `run --model` overrides it |
| `effort` | `"high"` | For steps of kind `step` |
| `kind_effort` | `xhigh` for foundation, spike, meeting, milestone | Per kind |
| `sessions` | `5` | Claude sessions at once; `run --sessions` overrides it |
| `session_timeout_minutes` | `180` | A turn longer than this is resumed once, then handed to a fresh session |
| `fix_rounds` | `2` | Times the session is resumed to fix failing checks |
| `rescue_effort` | `"max"` | Then a fresh session on the same model at this effort |
| `escalate_model` | `"claude-fable-5-2"` | Then this model, before anything stops for the user; it also decides open choices. `""` turns both off |
| `escalate_effort` | `"xhigh"` | |
| `permission_mode` | `"auto"` | Sessions' permission mode. Looser modes are refused |
| `mcp_isolation` | `true` | Sessions get none of the user's MCP servers |
| `claude_args` | `[]` | More flags for `claude -p`; flags that loosen permissions are refused |

### Codex

| Setting | Default | Means |
|---|---|---|
| `codex_model` | `"below"` | `"strongest"`, `"below"` (one tier below OpenAI's strongest, from Codex's model list at run start), or a model's name |
| `codex_effort` | `"ultra"` | Or the most the model supports |
| `codex_budget` | `2` | Codex calls per audit; a step or `run --codex-budget` overrides it |
| `codex_parallel` | `2` | Audits at once |
| `codex_retry_minutes` | `30` | When Codex fails and names no reset time |
| `codex_credits_retry_minutes` | `120` | Out of credits: one audit quietly tries again this often |
| `codex_timeout_minutes` | `45` | Per call |
| `codex_prices` | `{}` | `"model" = [input, cached input, output]` in dollars per million tokens, for a model the engine has no price for |
| `fix_open_p0s` | `true` | A spare session tries to fix the P0s an audit left open |

### Git and lanes

| Setting | Default | Means |
|---|---|---|
| `base` | the main checkout's branch | The branch the round starts from. It is never changed |
| `branch` | `"workflow/<round>"` | The round's feature branch, where lanes, audit fixes and P0 fixes land |
| `worktree_root` | `"../<repo>.worktrees/<round>"` | Where the lanes', audits' and fixes' worktrees go |
| `port_base` | the round's own | Lane i gets ports from `port_base + i * port_block`. Unset, a block worked out from the repo and the round; if a round running in any repo on this machine holds it, the run moves to a free block and says so. Set, a clash stops the run |
| `port_block` | `100` | |
| `lane_env` | `{}` | Variables each lane's sessions and checks get: `NAME = "value"`, with `{port}`, `{lane_dir}`, `{lane}`, `{step}` and `{round}` filled in |
| `env_pass` | `[]` | Names of more variables passed through from the user's environment (sessions otherwise get a clean one, with no API keys unless `--api-billing`) |

### The run

| Setting | Default | Means |
|---|---|---|
| `target` | `""` | A step: the steps it needs start before the ones it doesn't |
| `deadline_grace_minutes` | `15` | After `run --for`'s deadline, work under way gets this long |
| `dashboard_port` | the round's own | The status page's port, on 127.0.0.1; unset, worked out from the repo and the round, or any free port if that one is taken |
| `notify` | `true` | macOS notifications |
| `poll_seconds` | `10` | |

## 4. A small example

`<skill>/assets/graph.example.toml` is a complete one. Its shape:

```toml
[defaults]
plan = "tools/workflow/sync/plan.md"
checks = ["pnpm check"]
target = "M1"

[[step]]
id = "C0"
title = "Contracts for sync"
lane = "contracts"
kind = "foundation"
checks = ["pnpm check", "pnpm test --grep \"C0:\""]

[[step]]
id = "S1"
title = "Push changes to the server"
lane = "push"
needs = ["C0"]
design = ["D3"]
checks = ["pnpm check", "pnpm test --grep \"S1:\""]

[[step]]
id = "K1"
title = "Sign in to the test account"
lane = "auth"
needs = ["C0"]
kind = "spike"
gate = "after"
notes = "The user signs in with their own test account; the spike records whether tokens refresh."

[[step]]
id = "M1"
title = "Sync end to end"
lane = "push"
needs = ["S1", "K1"]
kind = "milestone"
checks = ["pnpm check", "pnpm e2e --grep \"M1:\""]
```

## 5. What `graph` checks

It refuses the file, saying why, when:

- a step has no id or lane, or an id is used twice;
- a step needs one that isn't a step, or the needs form a cycle;
- a lane isn't a chain (a step doesn't need the one before it in its lane);
- a step has no checks;
- `kind` or `gate` has a value it doesn't know, or `sessions`, `codex_parallel` or `codex_budget`
  isn't a whole number;
- `target` isn't a step;
- `permission_mode` or `claude_args` would loosen what sessions may do.

It warns, and the round still runs, when a setting is unknown, when a check that selects tests by a
step's id would also select another step's (`Q1` and `Q10`: select `"Q1:"`), and when any step
builds on Fable. Fix the warnings before a run.
