---
name: interactive-plan
description: Author and review detailed spec/implementation plans in an interactive, taggable markdown format, then open a local web viewer to read, answer questions, pick options, and comment Google-Docs-style. Use this WHENEVER you are about to write or substantially update a plan / spec / design doc in the user's repo at their request — load it first so you author in the correct tagged syntax, and launch the viewer at the end so the user can review and give feedback.
argument-hint: [path to a plan .md to open in the viewer, or a plan to author]
allowed-tools: Read, Write, Edit, Bash(bun:*), Bash(bunx:*), Bash(node:*), Bash(git rev-parse:*), Bash(git diff:*)
---

# Interactive Plan — author, review, iterate

This skill is for the user's core workflow: iterating with you to build a **detailed plan/spec
before coding**, tracking **open questions** and **decisions** as first-class, then reviewing it in a
clean interactive web page instead of raw markdown.

**Always author plans in this format** (the user's standing decision). When the user asks you to
write or substantially revise a plan, spec, or design doc: load this skill, author in the tagged
syntax below, lint it, and launch the viewer so they can review. Keep the user's own instruction
quoted verbatim in a brief at the end of the plan (see "The brief" below).

Need a shareable copy for people who won't open the viewer? See
[Export a PDF to share](#export-a-pdf-to-share).

The skill lives at `~/.claude/skills/interactive-plan/`:
- `SPEC.md` — the **full** format specification. **Read it** before authoring if you need detail
  beyond the cheatsheet below (exact attributes, round-trip rules, edge cases).
- `app/` — the Vite+React viewer + Node file-API + the linter.
- `examples/` — worked fixtures (`interactive-plan-skill.plan.md`, `demo.plan.md`).

## Authoring cheatsheet (the seven tags)

Everything not in a tag is plain markdown, GitHub-flavored except that strikethrough needs `~~` (a lone `~`, as in LaTeX `Table~\ref{tab:x}`, stays literal; rendered with code-ref linkifying + syntax-highlighted code
blocks (name the language on the fence; add `start=N`, as in ```` ```python start=144 ````, to number an
excerpt's lines from N); the `**Status:** / **Date:** / ...` preamble becomes the header).
For long JSON or other code lines, add `wrap` after the language (for example, `json wrap` or
`jsonl wrap`). It wraps the display without reformatting the source; it also works with `start=N`.

Use an `assistant` fence for transcripts mixing prose, XML tool-call tags, and JSON arguments.
It highlights the tags and JSON in both the viewer and PDF, leaves prose plain, and wraps long
lines. Keep the original message text inside the fence; highlighting does not reformat it.
See [code-block examples](examples/code-blocks.plan.md) for ordinary languages, numbered excerpts,
and both XML-parameter and JSON-body tool calls.

**Plans interlink like a wiki.** A plain relative markdown link to another `.md` plan
(`[Pathway](../pathway/main.md)`, `[details](hci/main.md#status)`) is detected by the viewer and
rewritten to open that file **in a new viewer tab** (`?plan=<abs>`) — no special syntax, just a normal
link. Use this to build a portal/thread structure across many plan files. External URLs and
non-`.md` links are left as ordinary links.

**In-page links resolve and preview.** Headings carry GitHub-style ids (`## 2. Decisions` →
`[see decisions](#2-decisions)`), and a fragment naming a tagged element's id (`[the port
question](#Q-1)`, `#D-3`, `#T-papers`) lands on that block. Clicking scrolls there; resting the
pointer on the link for ¾ s pops up a scrollable peek of the target and the lines below it, so a
reader can check a cross-reference without leaving their place. Link freely between sections and
to questions/decisions by id — the reader never has to hunt.

**Wide-screen contents.** At viewport widths of 1680px or more, the viewer adds a sticky contents
panel to the left, preserving the document's existing width. It follows the current section and
uses the document's headings automatically; no extra markup is needed. Smaller windows keep the
existing layout. The panel is viewer navigation and is not added to PDF exports.

**Figures render from the plan's repo.** A plain markdown image (`![caption](out/figures/x.png)`,
relative to the plan file, or an absolute path) is served by the viewer through `/api/asset`, so
figures show in the browser without embedding. Only image types (png, jpg, gif, svg, webp) inside the
plan's repository (or its directory, outside a repo) are served; `http(s)` images work as usual.

**Mermaid diagrams render.** A ```` ```mermaid ```` fence is drawn as a diagram in the viewer —
flowcharts, pie, sequence, state, gantt, whatever mermaid supports. Use one when a shape carries
the point better than a table does; a funnel's outcomes as a pie, say, or a pipeline as a graph.

````
```mermaid
pie showData
  title Where the 30 ended up
  "came back and worked in their own graph" : 4
  "used it during the symposium only" : 17
```
````

Five things to know:

- **Every diagram can be flipped to its source.** A **Source** button on the figure swaps the
  drawing for the fence as written (Copy button included) and back again. The reader never has to
  take the picture's word for it.
- **A diagram too big for the column opens in a popup instead.** If fitting it to the prose column
  would make it taller than a screenful, or shrink its labels past reading, the viewer draws a card
  naming the diagram and its size; clicking it opens the diagram full size in a dialog that Esc,
  the Close button, or a backdrop click dismisses. Small diagrams — a pie, a short flowchart — are
  embedded as normal, which is the common case. Inline ones also get a small **Open** if you want
  a closer look.
- **The source stays visible if the diagram fails.** A fence that mermaid cannot parse keeps its
  text, gets a red rule down the left, and puts the parser's message in the element's `title`. It
  never silently disappears.
- **PDF export shows the source, not the diagram.** The print path renders without a browser, so a
  mermaid fence comes out as a code block there. Put the number in the prose too if the PDF is how
  it will be read.
- **Only plan prose, never comment text.** Diagrams are not rendered from comments or answers:
  those are user-authored and are escaped on the way in.

**Open question** — a fork awaiting the user. Options carry rich markdown; the viewer auto-adds an
"Other" choice + a freeform box, so list only real candidates.
```
<open-question id="Q-A" title="Short label" status="open">
The question, in prose.
<options select="single">   <!-- or select="multi"; omit <options> for a freeform question -->
  <option id="opt1">Rich **markdown** per option.</option>
  <option id="opt2">Another option.</option>
</options>
</open-question>
```

**Decision** — a settled (or proposed) choice. Renders as a compact, lockable row.
```
<decision id="D1" title="One-line summary" status="locked" date="YYYY-MM-DD" from="Q-A">
The decision.
<rationale>Why (collapsible).</rationale>
</decision>
```
`status`: `proposed` | `locked` | `superseded` | `wontfix`. `from` links the question it resolved —
**convert an answered question into a decision** with `from` on each review pass.

**Comment + highlight** — a Google-Docs thread anchored to a span. You may author these to flag
things for the user. **Either of you can reply; resolving is the user's role** — you reply and can
*suggest* resolving, but never set a thread to `resolved` yourself.
```
…prose with a <user-highlight comment="c1">highlighted span</user-highlight> in it…

<comment id="c1" status="open" kind="clarify">   <!-- kind: error|clarify|question|nit -->
  <note by="agent" at="2026-06-27T10:00">Your note.</note>
</comment>
```
An **empty** `<user-highlight comment="cN"></user-highlight>` (no inner text) is a **◆ target**: an
anchor for a whole structured element (decision/finding/check/question) or any phrase a span can't
pin to one occurrence. The viewer adds these via each element's ◆ affordance and as a fallback when
a prose span would be ambiguous; author one to attach a comment to an element. In the viewer the
user can edit their own notes and **delete** a thread (removes the `<comment>` + its anchor) as an
alternative to resolving it.

**Finding** — an audit/review item; renders as a filterable severity matrix.
```
<finding id="F-1" title="Issue summary" severity="p1" status="open" effort="small">
What's wrong, why, suggested fix (markdown, may contain code refs).
</finding>
```
`severity`: `p0`–`p3`. `status`: `open|fixed|wontfix|deferred|partial`.

**Check** — a checkable task item the user (or you) can tick off in the viewer; the click flips
`status` and saves back to the file. Use for tutorials, test scripts, acceptance/QA checklists — any
"tick as you go" list. Each is id-addressed (don't reuse a plain GFM `- [ ]` for a *persisted*
checklist — those render read-only). Consecutive checks render as one tight checklist; `done` shows
struck-through.
```
**✅ Expect**
<check id="k1" status="todo">A welcome modal opens with the **graph name** as its heading.</check>
<check id="k2" status="todo">The `Start Exploring` button is visible.</check>
```
`status`: `todo` | `done` (omit ⇒ `todo`). The label is inline markdown (code refs, `code`, bold).

**Check table**: a markdown table with a checkbox on every row, for when the user has to pick
rows out of a long list: papers by title, venue, year and citation count, files to migrate,
transcripts to code. In the viewer the user sorts by any column, filters by search text or by
ticked state, shift-clicks to tick a range, and ticks every row on screen from the header box
(with Undo). Each tick saves immediately.
```
<check-table id="T-papers" title="Candidates for related work" checked="p2">
What a tick means, in prose: "Tick the papers to keep for §2."

| id | Title | Venue | Year | Citations |
|----|-------|-------|-----:|----------:|
| p1 | Sensecape: Enabling Multilevel Exploration and Sensemaking with LLMs | UIST | 2023 | 152 |
| p2 | Threddy: An Interactive System for Thread-based Exploration of Literature | UIST | 2022 | 1,034 |
</check-table>
```
- **The first column is the row id.** Ids must be unique, with no spaces, commas or quotes; a
  Semantic Scholar corpus id or a DOI works. `checked` lists the ticked ids, and the viewer
  rewrites it in table order. Leave it out to start with nothing ticked. You may pre-tick rows
  as a proposal, but say so in the prose.
- Ticks are keyed by id, so you can re-sort, re-word, or extend the table between passes and
  they survive. Removing a row the user ticked is a lint error: keep the row, or raise it.
- Escape a `|` inside a cell as `\|`. Right-align number columns (`---:`). A column whose
  cells are all numbers (counts like `1,034` included) sorts numerically, largest first.
- Only the body's first table gets checkboxes. Prose above and below it renders as usual.
- **Read the pick back with the script** rather than matching ids against the table by eye:
  ```bash
  cd ~/.claude/skills/interactive-plan/app && bun run checked <abs-path-to-plan.md> [table-id] [--unchecked]
  ```
  With no table id it lists every table with its count of ticked rows. With an id it prints
  that table's ticked rows (or, with `--unchecked`, the rest) as JSON, one object per row keyed
  by column header, with each cell exactly as authored.

### The brief: keep the user's words

A plan starts from something the user typed: the request, a rough plan, a pasted list of
constraints, sometimes a whole design in their own words. **Preserve it verbatim in the plan.**
A paraphrase ("Your positions", a **Scope:** line) loses the wording the user will later want
to quote, and once the session ends the original survives only in a chat transcript nobody
reopens. This happened on 2026-09-06: the brief behind an intro-reframing plan had to be dug
out of a `.jsonl` transcript the next day.

- Every new plan ends with `## Brief (verbatim)`, after the main content and any appendices: the user's
  instruction word for word, blockquoted, with the date and where it came from (chat message,
  pasted doc, voice note). Fix nothing in it, not even typos.
- When moving an existing brief, preserve its heading and anchor so existing links keep working.
- Strip only what the editor appended, never what the user wrote: `<context ref=...>` attachment
  blocks, tool output, and pasted file bodies become a link to the file. Keep `@file` mentions as
  typed, re-pointed to a path that resolves from the plan.
- Later instructions in the same thread ("also do X", "no, drop Y") go under the same section as
  dated addenda. Never rewrite the earlier text.
- If you need a paraphrase for the argument, put it in the main content and label it as yours. The
  preamble's **Scope:** line is a summary, not a substitute.
- If the brief lives in a file the user wrote (notes, an email), link it under **Inputs:** and
  still quote the parts that drive the plan; linked files move, the plan is the record.

### Authoring rules
- The user's original instruction is quoted verbatim in the final brief section and never
  edited; later instructions are appended there as dated addenda (see The brief).
- Stable, unique ids; never renumber; never delete resolved/superseded items (they collapse).
- On a review pass, read every `<answer>`, open `<comment>`, and `<check-table>` pick (with
  `bun run checked`); update the plan; convert answered questions to decisions; **reply** to comments (leave *resolving* to the user) — **never silently
  drop the user's feedback.**
- Inside fenced code blocks, tags are literal text and are NOT parsed — fine to quote tags there.

## Lint before you launch

Validate that a plan will render correctly (balanced tags, unique ids, anchors resolve, no tags
parsed inside code fences):
```bash
cd ~/.claude/skills/interactive-plan/app && bun run lint:plan <abs-path-to-plan.md>
```
Fix any errors it reports before launching.

## Open the viewer

**One shared daemon serves every plan** (keyed by `?plan=<abs path>`), so you never spawn a second
server. Open a plan with:

```bash
node ~/.claude/skills/interactive-plan/app/server.mjs <abs-path-to-plan.md> [--no-open]
```
- First run installs deps + builds the viewer (~a minute); afterwards it's instant.
- If the daemon isn't running it starts one (kernel-assigned localhost port, recorded at
  `/tmp/interactive-plan-viewer.json`); if it's already running it just registers the new plan and
  prints its URL — same server, no duplicates.
- Pass `--no-open` to skip auto-opening the default browser (use this when you'll drive a controlled
  browser via MCP, then navigate to the printed `http://localhost:<port>/?plan=…` URL).
- The viewer **live-reloads** when you rewrite the plan and **warns on conflicts** if both you and
  the user edited it. Code refs (`file.ts:123`) open in the user's editor (default Zed; configurable
  in `~/.claude/skills/interactive-plan/config.json`).

### Open from Zed (keybinding + command palette)
The user can open the focused `.md` in the viewer from Zed without an extension: a Zed
**task** runs `server.mjs $ZED_FILE` (idempotent — reuses the shared daemon, never spawns a
duplicate), bound to a key and surfaced in the command palette. Zed has no webview/custom-UI
extension API, so the viewer can't render *inside* an editor tab and there's no right-click
menu item — keybinding + palette is the supported surface. Setup + copy-paste example configs:
[`docs/zed-integration.md`](docs/zed-integration.md).

## Export a PDF to share

When the plan needs to go to people who won't open the viewer — a summary for colleagues, a
decision record for a review — export it. **In the viewer** there's a **PDF ▾** button in the
header, beside the filename, with two choices: **Chosen answers only** (downloads `<plan>.pdf`)
and **All options, chosen marked** (downloads `<plan>.review.pdf`, for readers who should see
the alternatives). From the CLI:

```bash
cd ~/.claude/skills/interactive-plan/app && bun run pdf <abs-path-to-plan.md> [out.pdf]
```

The button calls `GET /api/pdf?plan=<abs>[&answered=chosen|all&comments=<mode>&no-comments=1&no-questions=1&no-checks=1]`,
which runs the same renderer and streams the result back as a download. It needs `bun` on `PATH`
(already true if you lint or test this app) and says so plainly if it's missing.

This does **not** print the viewer. The viewer is built for interaction and has no print
stylesheet, so printing it yields a mess. `bun run pdf` renders the same parsed plan through a
print-first presentation (`app/src/print.ts`): the preamble becomes a header card, decisions and
findings become callouts with their status/severity badges, checklists keep their tick state, and
an answered question shows **just the chosen option** by default — a settled question shouldn't read
as an open menu — or, under `--answered=all`, every option with the chosen one marked, so reviewers
can weigh what was passed over.

Flags, for trimming a working document into something shareable:
- `--comments=<mode>` — how comment threads travel; see [Comments become PDF comments](#comments-become-pdf-comments)
- `--answered=chosen|all` — answered questions print only the chosen option (default) or all options with the chosen one marked
- `--no-questions` — drop *unanswered* questions (answered ones stay, as decisions-in-progress)
- `--no-comments` — drop comment threads
- `--no-checks` — drop `<check>` checklists (check tables stay: they are content)
- `--html` — emit the styled HTML instead of a PDF (useful to tweak CSS, or to print by hand)

Needs a headless browser; it tries chromium, Brave, Edge, then Chrome, and if none is present it
writes the HTML and tells the user to print it. **Prefer chromium**: Chrome's
`--headless=new --print-to-pdf` hangs indefinitely on some macOS builds where chromium renders the
same page in seconds (`brew install --cask chromium`).

Two things to know if you touch `pdf.ts`: the browser's output must go to `/dev/null` rather than
be captured (it writes enough to stderr to fill a pipe, and nothing drains it until exit, which
deadlocks the render), and it may write the PDF correctly yet never exit — so the CLI polls until
the file stops growing and then kills it, instead of waiting on exit.

**Always look at the result** — `Read` the generated `.pdf` (the Read tool renders PDF pages, and
needs no extra Bash allowance). Layout bugs here are invisible in the HTML and obvious in the
render: a wrapped header line spilling out of its card, markdown showing up as literal
`**asterisks**`, a callout stranded on its own page.

### What the export covers

All seven tags render, plus the preamble, tables, and code blocks:

| construct | in the PDF |
|---|---|
| preamble | header card |
| `<decision>` | callout with status badge, date, `from`/`supersedes` |
| `<finding>` | callout with severity badge, status, effort |
| `<check>` | checklist, consecutive checks grouped, `done` struck through |
| `<check-table>` | the table with a ✓ column; once any row is ticked, **only the ticked rows** print, under a "2 of 40 checked · unchecked rows omitted" line (every row, ticks marked, under `--answered=all`) |
| `<open-question>` | open → question + options; answered → question + **only the chosen option** + the answer (or every option with the chosen one marked, under `--answered=all`) |
| `<comment>` | a real PDF comment on its anchored span — see below; or a note callout under `--comments=inline` |
| `<user-highlight>` | highlighted span; dropped entirely under `--no-comments`, since there is then nothing to point at |

Three deliberate differences from the viewer, so nobody reports them as bugs:
- **Findings keep source order** rather than being severity-sorted like the viewer's matrix —
  reordering a document's content under the reader would be worse than a mismatched sort.
- **Code refs** (`file.ts:12`) print as code text, not editor links; **inter-plan links** stay
  relative rather than being rewritten to `?plan=…`, since neither target works from a PDF.
- **Resolved comments are exported like open ones** (dimmed, marked `resolved`) instead of
  collapsing behind a "Show N resolved" toggle.

### Comments become PDF comments

By default a `<comment>` is not printed into the document — it becomes a **PDF annotation**: a
`/Highlight` over the exact words its `<user-highlight>` wraps, the first `<note>` as the comment,
and every later note chained to it as a threaded reply. Open the result in Preview, Acrobat, or
any reviewer with a comments sidebar and the plan's review is *in* the file, in the same shape it
had in the viewer. `kind` picks the colour (error/question/clarify/nit), `by` becomes the author,
`at` the timestamp, and a resolved thread is dimmed and says so in its subject.

Pick a mode with `--comments=` (or `&comments=` on the route):

| mode | what a recipient gets |
|---|---|
| `annotations` *(default)* | real PDF comments; nothing extra in the flow of the document |
| `inline` | note callouts printed in the document, as before annotations existed |
| `both` | annotations *and* the callouts — for a plan that will be printed on paper |
| `none` | no comments at all (same as `--no-comments`) |

Worth knowing before you send one:
- **Reader support varies.** Preview and Acrobat show a proper comments sidebar. Chrome's
  built-in viewer draws the highlights but not the popups, and some readers ignore threading and
  list replies flat. Nothing is ever *lost* — every note's text is in the file either way.
- **Paper loses the text.** Printing a PDF prints highlights, not popups. Use `--comments=both`
  when the destination is a printer.
- **A thread with no anchor can't be placed**, and the CLI says so by id rather than dropping it
  quietly. That means an anchor an agent forgot to add, or one written inside a code fence.

How it works, since the mechanism is not obvious: Chrome's `--print-to-pdf` emits **no** markup
annotations, and nothing in the DOM knows where a paragraph lands once the browser has paginated
it. But Chrome *does* emit a `/Link` annotation per line box, with the rectangle it laid that
fragment out in. So `print.ts` wraps each highlight in a link to a `.invalid` URL carrying the
comment id (`src/anchor.ts`), and `src/annotate.ts` reads those rectangles back with `pdf-lib`,
strips the links, and writes the annotations in their place. The browser does the layout; we only
re-label its output. Two consequences fall out of that: a highlight containing a link has to be
split around it (`<a>` cannot nest — `unnestAnchors`), and under `annotations` the CSS highlight
fill is dropped in favour of a thin underline, so the annotation's own colour isn't multiplied
with a yellow already on the page.

If annotating fails, the CLI keeps the rendered PDF and warns — a document without its comments
still beats no document.

Two fields are treated as **untrusted** and escaped + link-scrubbed, matching the viewer:
freeform answer text and comment notes. Everything else is plan prose, so intentional inline
HTML in a plan still renders.

### Manage the daemon
```bash
node ~/.claude/skills/interactive-plan/app/server.mjs --status   # JSON: running?, port, pid, open plans
node ~/.claude/skills/interactive-plan/app/server.mjs --stop     # stop the daemon, remove the pidfile
```
There is at most one daemon and it stays alive across sessions — tell the user so it doesn't read as
a leak. Run `--status` if you've lost the port (or `curl -s http://localhost:<port>/api/status`), and
`--stop` to spin it down when the user asks (it removes the `/tmp` pidfile).

## Maintaining the viewer

Follow an installation's symlink to its source checkout when making changes. Edit `app/src/` and
update `SPEC.md` when authoring behavior changes.
`app/dist/` is generated: run `bun run test` and `bun run build` from `app/` after source changes.
The code-block fixture in `examples/code-blocks.plan.md` is exercised through the viewer and PDF
renderers by `app/src/codeBlocks.test.ts`. A running daemon serves the rebuilt files; refresh the
browser tab to load them.

## The loop

1. Author/update the plan in this format, keeping the verbatim brief at the end → 2. lint → 3. launch the viewer → 4. the user answers
questions, picks options, ticks table rows, and comments (saved back into the same `.md`) → 5. they tell you to
"review my feedback on plan X" → you read the answers + open comments, revise, convert answered
questions to decisions, and **reply** to comments (the user resolves them) → 6. repeat until the
plan is ready to implement.

Review in **batches, when the user asks** — not by watching the file live. Don't edit the plan while
the user is actively reviewing it in the viewer: concurrent writes from both sides race against each
other. Wait until they hand the pass back to you.
