**Status:** approach settled by your three answers (2026-12-07); revised for the free ngrok plan and for one link with a name box. Stages 1–4 were built and checked overnight and are in the working tree, uncommitted; the live dry run over a real tunnel (§6, k1–k12) is yours, and stages 5–7 follow the session. [§8](#8-what-was-built) records what was built, how it was checked, where it differs from this plan, and what to run this morning. An outside audit by Codex followed in the morning; what it found and what was changed is in [the audit record](#codex-audit--2026-12-07), and the figures in §8.3 are from the tree after those fixes.
**Date:** 2026-12-07
**Scope:** the review workbench, served through a tunnel on ngrok's free plan, used by five people at once on one analysis folder: who may connect and what they may do, how every change is signed, how a change reaches the other four screens inside 1 GB and 20,000 requests a month, and how to get back from a wrong click.
**Inputs:** `app/server.mjs` (the daemon, its localhost guard, the per-folder queue, the per-tab event stream) · `app/src/store.ts`, `api.ts`, `app.tsx`, `agent-panel.tsx`, `threads.tsx`, `pending.tsx`, the inspectors and views · `scripts/ta.py` (`run_op`, `cmd_exec`, `cmd_accept`, `cmd_changes`, the two locks, `Analysis.code`, `bundle_json`, `cooccur_json`) · measurements taken 2026-12-07 on a scratch copy of `long-horizon-agent-reading-group/interviews/analysis` (8 transcripts, 611 extracts, 102 codes) · ngrok 3.34.1 on this machine, and ngrok's [free plan limits](https://ngrok.com/docs/pricing-limits/free-plan-limits)
**Related plans:** [the review workbench](2026-09-02-review-workbench.plan.md) · [themes](2026-09-04-theme-definition-and-claims.plan.md) · [embedded Claude](2026-11-14-embedded-claude.plan.md) · [origin](origin.md)

# Five people in one workbench

## 1. The answer first

**You will not race each other on writes.** The files cannot be corrupted, half-written, or silently overwritten by a second person, and that already holds today:

- The daemon runs one gesture at a time per analysis folder, in arrival order (`queued`, `app/server.mjs:490`).
- `ta.py` takes `.apply.lock` for every command that writes, and re-reads the files after taking it (`scripts/ta.py:5348`). The agent's commands in a terminal go through the same lock, so the agent and five browsers cannot interleave either.
- Operation ids are handed out under `.inbox.lock` and never reused.
- A reworded definition or theme field carries the text it was edited against, and the script refuses a stale one (`op_set_field`, `scripts/ta.py:3235`).

What would go wrong today is something else, in this order:

1. **The page will not load through ngrok.** The daemon answers 403 to any request whose `Host` is not localhost.
2. **Loosening that guard exposes everything.** Any analysis folder on your Mac by path, the route that opens your editor, the route that stops the daemon, and the transcripts and frames of your participants, to anyone holding the URL.
3. **The free plan runs out inside the session.** Every click by anyone costs each open tab 1.3 MB, uncompressed: about 5 MB through the tunnel per click, so 1 GB is gone in about 200 clicks. The plan also meters requests: 20,000 a month.
4. **Nobody can see who did what:** the applied log calls all five of you `user`.
5. **The one true collision loses work.** Two people rewording the same definition: the script catches it, and the workbench throws away the second person's text.

What this plan builds, and what you run today:

- **One command, one link.** `ta.py share` opens a share session and prints a single secret link. Whoever opens it types a name on first load (your comment on F-6); that name signs everything they do.
- **A guest is held to the shared folder** and to the gestures of the workbench; your editor, your other folders, the daemon's controls and the Agent panel stay yours.
- **A change is computed once and sent as the parts that moved, compressed.** A recode costs each guest about 40 KB and one request instead of 1.3 MB and two. A two-hour session lands at roughly a quarter of each monthly cap (§4.5), and the daemon counts what it sends so you can see it.
- **A checkpoint every five minutes** while you share, and a one-line restore.
- The script stays the only writer of the data files; none of that changes.

## 2. What happens today

<finding id="F-1" title="Through a tunnel, every request is refused" severity="p0" status="open" effort="small">
`app/server.mjs:310` allows a request only when `Host` is `localhost` or `127.0.0.1` and `Origin` is absent or local. ngrok forwards the public hostname as `Host`, so a guest gets `403 cross-origin blocked` on the first request. Starting ngrok with `--host-header=rewrite` gets the page to load, and then every POST fails on the `Origin` check, so nobody but you could act.
</finding>

<finding id="F-2" title="There is no notion of a guest" severity="p0" status="open" effort="medium">
The guard is the whole trust boundary. Behind it, `?analysis=` accepts any absolute path that holds a `study.yaml` (`validateAnalysis`, `app/server.mjs:65`), `/api/open` spawns your editor (`:594`), `/api/shutdown` stops the daemon (`:359`), `/api/status` lists every folder it has served, and `/api/frame` serves screen recordings. Interview transcripts are participant data: the tunnel needs people to be let in before anything is sent, and guests held to the one folder you shared.
</finding>

<finding id="F-3" title="Each change is recomputed per tab and sent whole, uncompressed" severity="p1" status="open" effort="medium">
Measured on the long-horizon folder: `ta.py bundle` takes 1.7 s and returns 872 KB of JSON (180 KB gzipped); `ta.py transcript T-01 --json` takes 1.4 s and returns 399 KB (79 KB gzipped). The daemon sends both uncompressed.

- `getBundle` (`app/server.mjs:144`) stores its result only when the run finishes, so five tabs asking at once on a cold cache start five Python runs.
- Each event stream has its own file watchers, and each one drops the cache when it fires (`:629`). The watcher is on the whole folder, so creating and deleting `.inbox.lock` and `.apply.lock` count as changes.
- The page ignores which files moved and refetches the bundle, the open transcript and the open collation on every event (`app/src/store.ts:78`).

One click with five tabs on the same transcript: 5 × (872 + 399) KB = 6.4 MB, of which 5.1 MB goes to the four guests through the tunnel.
</finding>

<finding id="F-4" title="88% of the bundle's time is one linear lookup" severity="p1" status="open" effort="small">
`Analysis.code()` (`scripts/ta.py:217`) scans the codebook list for an id. One bundle calls it 608,529 times through `resolve_code`. I tried a dictionary index on a scratch copy of the script against the same folder: bundle 1.7 s → 0.55 s, transcript 1.44 s → 0.44 s, same data out. Every gesture gets faster too, since `exec` resolves codes the same way.
</finding>

<finding id="F-5" title="The bundle is not the same twice" severity="p2" status="open" effort="small">
Two runs of the unmodified script on unchanged files differ in 27 places: tied facets in `cooccur.splits` come out in set order, which Python randomises per process (`scripts/ta.py:1338`), plus two `generated` timestamps (`:1366`, `:2542`). Today that means a split card's facets can reshuffle after any change. With five screens it means "the third facet down" is a different code on each. It also makes a part of the bundle look changed when it is not, which §4.4 would pay for in bytes on every gesture.
</finding>

<finding id="F-6" title="Every row is signed 'user'" severity="p1" status="open" effort="small">
The daemon writes `by: 'user'` for every gesture, comment and resolution (`app/server.mjs:466`, `:504`, `:580`), and `ta.py` records the same (`scripts/ta.py:4200`, `:4244`). With five people the applied log, the comment threads and `ta.py changes` cannot say who recoded an extract, who accepted the agent's proposal, or who asked the question the agent is answering. A proposal rejected in the drawer leaves no record at all: `DELETE /api/inbox` removes the line (`:530`). <user-highlight comment="c1"></user-highlight>
</finding>

<finding id="F-7" title="A refused rewording discards the text" severity="p1" status="open" effort="small">
`EditableField` closes the editor and drops the draft at the click, before the answer is back (`app/src/inspector/code.tsx:48`; `Field` in `inspector/theme.tsx` does the same). When the script refuses because someone else reworded the field meanwhile, the reason shows as a toast for 3.2 s (`app/src/store.ts:131`) and the paragraph you wrote is gone. An extract's `context` and `note` save on blur with no guard at all, so the last person to click away wins silently (`inspector/extract.tsx:151`).
</finding>

<finding id="F-8" title="A multi-step gesture can be cut in two by someone else" severity="p2" status="open" effort="small">
Retiring a code that still has extracts sends one request per extract and then the retirement (`app/src/inspector/code.tsx:303`). The daemon queues requests, not gestures, so another person's recode can land in the middle; the last step is then refused ("still codes 1 extract") with every earlier step already applied. `ta.py exec` already accepts a list and runs it in one process under one lock (`scripts/ta.py:4195`).
</finding>

<finding id="F-9" title="Nothing shows who is here or what they are doing" severity="p2" status="open" effort="medium">
Another person's change arrives as a silent re-render; the toast is only for your own. There is no list of who is connected, where they are, or that someone has a definition open for rewording.
</finding>

<finding id="F-10" title="The Agent panel would start on a guest's machine" severity="p2" status="open" effort="small">
Every tab calls the connector's `connect()`, which looks for a webmcp daemon on the visitor's own loopback ports (`app/src/agent-panel.tsx:47`). For a guest that is a local-network permission prompt from their browser, or, if they run the bridge themselves, their own Claude Code handed this page's tools and `ta.py` commands that name paths on your Mac.
</finding>

<finding id="F-11" title="No way back from a wrong click" severity="p2" status="open" effort="small">
A merge, a retirement or a dropped theme by any of five people applies at once, and nothing snapshots the folder. The folder I measured is untracked in its repository (`git status` shows `?? interviews/analysis/`), so today not even git holds an earlier state of it.
</finding>

<finding id="F-12" title="The agent's commands give up after one second" severity="p3" status="open" effort="small">
A writing command from the terminal waits 1 s for `.apply.lock`; only `exec` waits 20 s (`scripts/ta.py:5354`). With five people gesturing during a hand-back, the agent's `apply` and `changes --ack` will meet "held by another apply" far more often than they do now.
</finding>

<finding id="F-13" title="The free plan meters requests as well as bytes, and puts a page in front of the first visit" severity="p1" status="open" effort="medium">
From ngrok's limits page: 1 GB of data out and 20,000 HTTP requests a month, resetting on the 1st; the page does not say what happens past either. With today's page a 600-gesture session with four guests is about 3 GB and 6,000 to 9,000 requests, so the byte cap goes first, by a factor of three, in the first forty minutes.

The free plan also shows a "You are about to visit" page on a browser's first GET to the tunnel. Clicking through sets a cookie that suppresses it for seven days. A `fetch` can skip it by sending the header `ngrok-skip-browser-warning`; an `EventSource` and an image cannot send headers and rely on the cookie.
</finding>

<finding id="F-14" title="The daemon rewrites the inbox in place, and a reader can see a file mid-write" severity="p2" status="open" effort="small">
`writeJsonl` (`app/server.mjs:272`) truncates `inbox.jsonl` and writes it again; `ta.py` writes the same file through a temporary file and a rename. `ta.py`'s own saves of the four data files are also plain rewrites, one file after another. A `bundle` that runs while any of that is in progress can read a short inbox, or new extracts beside an old codebook. Today the next watcher event covers it up a moment later; with five screens, each mixed read is a state four people briefly act on.
</finding>

<finding id="F-15" title="A request can sign as the agent, and stage any operation" severity="p1" status="open" effort="small">
`POST /api/inbox` takes `by` from the request body (`app/server.mjs:466`) and accepts any operation name. That is right for the host's page, where the embedded agent stages its proposals. From a guest it would let anyone write a row signed `agent`, or queue a merge for the agent's next `apply` under no name at all.
</finding>

## 3. What you decided

<decision id="D-8" title="Everyone's gestures are decisions" status="locked" date="2026-12-07" from="Q-1">
All five act directly. Each gesture runs at once and is signed with the name of the person who made it. Turn-taking stays social, as it is in the meeting.
<rationale>Your answer to Q-1 ("In a shared session, whose gestures are decisions?"). Passed over: one pen that people hand around, with everyone else's gestures becoming proposals; and a split by reach, where codebook-wide gestures need the pen. Both stay buildable on this base (§4.7) if the session shows that collisions on the codebook are real.</rationale>
</decision>

<decision id="D-9" title="One secret link, and a name typed on first load" status="locked" date="2026-12-07" from="Q-2">
A single link for everybody. The page asks each person for a name before it shows anything, and that name signs their rows and appears in the roster. Your comment on F-6 says the same thing from the other side.
<rationale>Your answer to Q-2 ("How do the four get in, and how does the page know who they are?"), against my recommendation of a personal link each. What it costs, as the option said: anyone holding the link is whoever they say they are. What this plan does about it: the link is 128 random bits and dies when you stop sharing; a name already in use by someone connected is refused, so two people cannot sign as one by accident; reserved names (`agent`, `user`, `host`, `claude`, …) are refused; and a new link is one flag away (`share --new-link`). Passed over: personal links; ngrok's own Google sign-in, which the free plan caps at three people a month.</rationale>
</decision>

<decision id="D-10" title="The session is today: stages 1–4 now, the rest after" status="locked" date="2026-12-07" from="Q-3">
Getting in, names, the transport that fits the free plan, and checkpoints are built before the session. Presence and the kept-draft editors follow it. For this one session you cover them by sharing your screen and saying out loud when you reword a definition.
<rationale>Your answer to Q-3 ("Which Monday?"). The name box and a plain roster of who is connected moved into stage 1, because one link cannot work without them.</rationale>
</decision>

## 4. Design

### 4.1 The shape of the change

Three tracks touch disjoint files and meet at the contracts written in this section.

| Track | Files | What it builds |
|---|---|---|
| **Script** | `scripts/ta.py`, `tests/test_ta.py`, `tests/make_fixture.py` | the code index, stable facet order, `who`, `recent_applied`, `reject`, `checkpoint`, `share`, the longer lock wait, the environment overrides |
| **Daemon** | `app/server.mjs`, `app/share.mjs` (new), `app/hub.mjs` (new), `app/parts.mjs` (new), `app/meter.mjs` (new), `app/fake-tunnel.mjs` (new), `app/test/` (new) | classification, sessions, the share routes, redaction, the hub, sync, conditional GETs, compressed static files, the meter |
| **Page** | `app/src/` | `me` and the name box, the guest page, sync and the event stream, `who` on screen, the roster, other people's changes, the session-ended screen |

Rules that hold across all three, and that every test in §6 is a case of:

1. **The script is the only writer of the four data files and the applied logs.** The daemon writes `inbox.jsonl` (under `.inbox.lock`, now through a temporary file and a rename) and files under its own home, nothing else.
2. **A guest never names a path and never receives one.** Their `analysis` is the literal `shared`.
3. **A name comes from the session, never from a request body.**
4. **Nothing is derived twice.** The page shows what `ta.py` computed; the sync protocol replaces whole parts of that output by content hash and never patches inside one.
5. **Without a share session the daemon behaves as it does today** towards anything that is not localhost: `403 cross-origin blocked`.
6. **The solo workbench keeps working.** The same page and the same transport serve you alone; nothing here needs a share session to be open.

Environment overrides, read by both `server.mjs` and `ta.py`, so tests and dry runs never touch your real daemon:

| Variable | Default | Holds |
|---|---|---|
| `TA_WORKBENCH_PORT` | `47821` | the daemon's port (`0` asks the kernel for one) |
| `TA_WORKBENCH_PIDFILE` | `/tmp/ta-workbench.json` | port, pid, start time |
| `TA_WORKBENCH_LOG` | `/tmp/ta-workbench.log` | the daemon's log |
| `TA_WORKBENCH_HOME` | `~/.ta-workbench` | `share.json`, `usage.json`, `checkpoints/` (directory mode 0700, files 0600) |

### 4.2 Getting in

#### The command

Written out in full, as the skill will show it:

```bash
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d <analysis> share
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d <analysis> share --as Joseph
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d <analysis> share --status
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d <analysis> share --new-link
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d <analysis> share --no-frames
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d <analysis> share --url https://example.trycloudflare.com
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d <analysis> share --stop
```

`share` is not a writing command (it takes no lock itself). In order:

1. Run the same preflight `open` runs; stop on errors unless `--force`.
2. Make sure the daemon is up on this folder (`node server.mjs <analysis> --no-open`, the path `serve` already takes) and read its port from the pidfile.
3. Take a checkpoint, why `share start` (§4.6).
4. `POST /api/share` with `{ analysis, host, frames }`. `host` is `--as`, else the name the daemon already remembers, else the first word of `git config user.name` run in the analysis folder, else `Host`.
5. Find the tunnel. `--url` wins. Otherwise ask ngrok's local API, `http://127.0.0.1:4040/api/tunnels` and ports 4041–4043 after it, for a tunnel whose `config.addr` ends in `:<daemon port>` and whose `public_url` starts with `https://`. If there is none and `ngrok` is on `PATH`, start `ngrok http <daemon port> --log stdout --log-format json` detached (its own session, output to `/tmp/ta-workbench-ngrok.log`) and poll the local API for up to 15 s. **Never pass `--host-header`.** If there is still no URL, leave the share session open and print how to rerun with `--url`.
6. `PATCH /api/share` with `{ url, ngrok_pid }` (`ngrok_pid` only when this command started it).
7. Print the link, what the first visit looks like, the month's count, and the two commands that matter next:

```
Sharing interviews/analysis as Joseph.

  The link, for everyone:   https://<tunnel-host>/join/<token>
  You stay on:              http://localhost:47821/?analysis=<analysis>

Each person types their name on first load. The first visit shows ngrok's
"You are about to visit" page: click Visit Site, once.

Through the tunnel this month, as this daemon counted it: 0 of 20,000 requests, 0 MB of 1,024 MB.
Checkpoint taken: 2026-12-07T09-41-03 (every 5 minutes while you share).

  who is here   uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d <analysis> share --status
  stop          uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d <analysis> share --stop
```

It also says so when the analysis folder has uncommitted or untracked files in its git repository, and prints the `git add` and `git commit` to run before the session.

- `share` again while sharing the same folder prints the same link (idempotent). On another folder it refuses: one share session at a time.
- `--new-link` makes a new token and drops every session; old tabs see the ended screen.
- `--status` prints the link, each person with `online` or `away`, and the month's count.
- `--stop` ends the session (`DELETE /api/share`): the daemon takes a last checkpoint, tells every guest tab, forgets the token and the sessions. The command then stops ngrok if `share` started it, after checking that the pid's command name contains `ngrok`.

All of the script's calls to the daemon go to `http://127.0.0.1:<port>` with the header `Origin: http://localhost`, as `server.mjs --stop` does today.

#### The share session in the daemon

One object, in memory and mirrored to `$TA_WORKBENCH_HOME/share.json` on every change (temporary file, then rename):

```json
{
  "version": 1,
  "host": "Joseph",
  "active": true,
  "dir": "/abs/path/to/analysis",
  "token": "9f2c…32 hex chars",
  "frames": true,
  "started_at": "2026-12-07T09:41:03",
  "url": "https://example.ngrok-free.app",
  "ngrok_pid": 4242,
  "sessions": {
    "kq3…24 url-safe chars": { "name": "Maya", "joined_at": "2026-12-07T10:02:11" }
  }
}
```

- The daemon loads it at start. An active session whose `dir` still validates is resumed, so restarting the daemon mid-meeting does not kill the link or anyone's name.
- After `--stop` the file keeps only `version`, `host` and `active: false`. The host's name is remembered so your rows stay signed when you work alone (§4.3).
- `token`: `randomBytes(16).toString('hex')`. Session id: `randomBytes(18).toString('base64url')`.

Routes, host only:

| Route | Body | Answer |
|---|---|---|
| `POST /api/share` | `{ analysis, host?, frames?, rotate? }` | the share object below; `409` when another folder is shared |
| `GET /api/share` | | the share object (`{ active: false, host }` when not sharing) |
| `PATCH /api/share` | `{ url?, ngrok_pid?, frames? }` | the share object |
| `DELETE /api/share` | | `{ stopped: true, ngrok_pid, checkpoint }` |

The share object the host gets: `{ active, dir, host, token, url, link, frames, started_at, ngrok_pid, people, usage }`, where `link` is `<url>/join/<token>` or `null` without a URL, `people` is the roster below, and `usage` is §4.5's meter.

#### Who is asking

The guard at `app/server.mjs:310` becomes a classification, in `app/share.mjs` as pure functions over `(method, path, headers, share)` so it can be tested without a server.

```js
// app/share.mjs
export const FORWARDING = ['x-forwarded-for', 'x-forwarded-host', 'x-forwarded-proto', 'forwarded', 'x-real-ip'];
export function isLocal(headers)          // Host's hostname is localhost or 127.0.0.1 AND none of FORWARDING is present
export function classify({ headers, share })
//  -> { actor: 'host' }
//   | { actor: 'guest', sid, name }      // name is null until they typed one
//   | { actor: 'stranger' }              // not local, a share is open, no valid session cookie
//   | { actor: 'blocked', status: 403, error: 'cross-origin blocked' }
export function sameOrigin(headers)       // Origin present, and its hostname equals the hostname of (x-forwarded-host ?? host)
export function cookieOf(headers, 'ta_s') // parses the Cookie header; no dependency
export function cleanName(raw)            // -> { name } | { error }
export function tokenMatches(given, token) // constant time; false on any length mismatch
```

| The request | Is |
|---|---|
| local, and `Origin` absent or itself localhost / 127.0.0.1 | the host |
| local, with any other `Origin` | blocked, `403 cross-origin blocked` (today's rule, unchanged) |
| not local, no share session open | blocked, `403 cross-origin blocked` (today's rule, unchanged) |
| not local, share open, cookie `ta_s` names a live session | a guest |
| not local, share open, anything else | a stranger |

The forwarding-header test is what keeps a tunnel started with `--host-header=rewrite` from making every guest look local: ngrok adds `X-Forwarded-For`, `X-Forwarded-Host` and `X-Forwarded-Proto` to every request and a guest cannot remove them. Their presence can only take privilege away, so forging them gains nothing.

What each actor may reach. Anything not listed for an actor is refused with the status shown.

| Route | Host | Named guest | Unnamed guest | Stranger |
|---|---|---|---|---|
| `GET /join/<token>` | redirect to its own folder URL | yes | yes | yes |
| `GET /api/me` | yes | yes | yes | `401` |
| `POST /api/me` | `400` (the host's name is `share --as`) | yes | yes | `401` |
| static files and the page | yes | yes | yes | `401` page |
| `POST /api/sync`, `GET /api/data`, `transcript`, `collate`, `mermaid`, `frame`, `events` | yes | yes, shared folder | `403 name-required` | `401` |
| `POST /api/do`, `accept`, `inbox`; `PATCH`, `DELETE /api/inbox` | yes | yes, as below | `403 name-required` | `401` |
| `GET /api/status`, `config`, `audit`, `usage`; `POST /api/register`, `shutdown`, `open`; `/api/share` (all methods) | yes | `403 host only` | `403` | `401` |

Rules inside "yes" for a guest:

- **Folder.** `analysis` (query or body) must be the string `shared`; the daemon resolves it to the share's `dir`. Anything else is `403 guests work in the shared folder only`. (The host may also say `shared` while a share is open; useful in tests.)
- **Origin.** Every method other than GET and HEAD must pass `sameOrigin`. `403 cross-origin blocked` otherwise.
- **`POST /api/inbox`.** Only `comment` and `reply`; `by` is forced to `user` (F-15). The host may still stage any operation and may sign `agent`, as the embedded agent's page tools do today.
- **`DELETE /api/inbox`.** A row or thread the guest wrote (`who` equals their name, `by: user`), or an agent's proposal, which is a rejection and goes through `ta.py reject` (§4.3). Someone else's thread: `403`.
- **`/api/frame`.** `403` when the share was opened with `--no-frames`.

Every error body is JSON `{ error, code? }`, and for anyone but the host the text passes through the same path scrubber as the data (below). A stranger asking for a page (not `/api/`) gets a small self-contained HTML page with status 401: "This link is not valid any more. Ask the host for the current one."

<decision id="D-1" title="The host is localhost with no forwarding headers; everyone else needs a session" status="proposed" date="2026-12-07">
A request is the host's only when it is addressed to localhost and carries no forwarding header. Every other request needs a cookie minted by `/join/<token>` during an open share session, and is a guest.
<rationale>The daemon binds 127.0.0.1 and the tunnel agent connects from 127.0.0.1, so the socket address cannot tell you from a guest; the headers can. This also keeps today's protection against a malicious web page reaching the daemon through your own browser: such a page has no cookie for the hostname it uses, and without a share session nothing non-local is answered. One limit to know: a tunnel that rewrites `Host` to localhost **and** adds no forwarding header would make its visitors look like you. ngrok and cloudflared do not behave that way; a bare reverse proxy configured that way would.</rationale>
</decision>

#### Joining

`GET /join/<token>`:

1. No open share, or `tokenMatches` is false: the 401 page.
2. The host (a local request): `302` to `/?analysis=<encoded dir>`. No session.
3. A request that already carries a live `ta_s`: keep it.
4. Otherwise mint a session `{ name: null, joined_at }`. Before minting, if there are 50 sessions, drop sessions with no name that are older than ten minutes; if there are still 50, answer `429` with a page that says the session is full. (A link pasted into Slack is fetched by Slack's preview bot, which lands here and takes a session it never names.)
5. `Set-Cookie: ta_s=<sid>; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400`, plus `; Secure` when `x-forwarded-proto` is `https`. `Lax`, because a `Strict` cookie is not sent on the redirect that follows a link clicked in another app.
6. `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, `302` to `/?analysis=shared`.

#### The name

`POST /api/me` with `{ name }`, guests only. `cleanName`:

1. `String(raw).normalize('NFKC')`; delete control and format characters (`\p{Cc}`, `\p{Cf}`); collapse runs of whitespace to one space; trim.
2. One to 24 code points, else `400 a name is 1 to 24 characters`.
3. Compared case-insensitively against the reserved list `user`, `agent`, `host`, `shared`, `claude`, `researcher`, `the researcher`, `you`, `system`, `everyone`: `409 that name is reserved; pick another`.
4. Compared case-insensitively against the host's name, and against every other session that is **connected right now** (has an open event stream): `409 someone here is already called Maya; add an initial`.

A name held only by a session that is not connected may be taken: that is the same person coming back in another browser, and it is the case that would otherwise lock them out of their own name. Setting your own current name again is a no-op. A guest may change their name later through the same route (the page offers it only on first load); earlier rows keep the name they were signed with.

`GET /api/me`, and the answer to `POST /api/me`:

```json
{ "role": "guest", "name": "Maya", "analysis": "shared",
  "share": { "active": true, "frames": true,
             "people": [ { "name": "Joseph", "role": "host", "online": true },
                         { "name": "Maya", "role": "guest", "online": true } ] } }
```

For the host: `{ "role": "host", "name": "Joseph" | null, "share": { "active", "dir", "link", "frames", "people" }, "usage": { … } }`. `people` lists the host and every named session; `online` means at least one open event stream (for the host: one on the shared folder). Whenever the roster changes (a name set, a stream opened or closed) the hub of the shared folder sends `event: people` with `{ people }` to every stream.

#### What a guest receives

Two layers, both applied by the daemon before anything is hashed, cached or sent to a guest:

1. **Known fields.** In the bundle: `root` becomes `""`; each `transcript_files[tid]` becomes `{ abs_path: null, frames_dir: "frames" | null }` (the page only tests it for truth; `null` when the share has no frames). In a transcript payload: `transcript.abs_path` becomes `null`; `frames.dir` becomes `"frames"` or `null`, and with `--no-frames`, `frames.frames` becomes `[]`.
2. **A scrubber over the serialised text.** Every occurrence of the analysis folder's real path becomes `<analysis>`, then every occurrence of your home directory becomes `~`. It runs on the JSON text, with the paths JSON-escaped the same way, so it catches a path wherever it turns up: an error message, a memo, a result line in the applied log.

A test asserts that no guest response in the whole suite contains the home directory.

#### The guest's page

The page asks `GET /api/me` before anything else and holds the workbench back until it knows who it is.

- **401 or 403 from `/api/me`:** the "link is not valid any more" screen.
- **A guest with no name:** one centred box. "Your name, as the others will see it", a text input (focused, `maxlength` 24, `autocomplete="given-name"`), and Join. Enter submits. A 400 or 409 shows its sentence under the input and keeps what was typed. Nothing else loads until it succeeds.
- **A guest:** no Agent button, panel or hand-off banner, and `useAgentPage` is never enabled, so `connect()` never runs (F-10). `useAgentPage` gets an `enabled` argument that is false until `me.role === 'host'` is known; it must not connect and then disconnect. No "open in editor", no terminal hint in the drawer (the `apply` command names your path), no "ask the agent to review my feedback". Places that print a path (`views/study.tsx:29`, the frames tooltip at `views/transcript.tsx:245`) print nothing when it is empty.
- **Everyone, while a share is open on this folder:** a roster in the header, one small chip per person with a dot for online, the host first. The host's page also shows the usage chip (§4.5). Stage 5 turns these chips into presence.
- **When the share stops,** or a request answers 401: a full-page "The session has ended." The event stream is closed and nothing retries.

<decision id="D-2" title="The agent stays with the host; guests reach it through signed threads" status="proposed" date="2026-12-07">
Only the host's tab has the Agent panel and the "ask the agent to review my feedback" button. A guest asks the agent something the way the workbench already allows: a comment thread on the extract, code or theme, now carrying their name. The agent's proposals appear in everyone's drawer, and under D-8 any of the five can accept or reject one.
<rationale>The agent is your local Claude Code with your files and your permissions. Relaying four other people's prompts into it would make them operators of your machine. Threads are already the asynchronous channel to the agent, already in the inbox, and already what `ta.py inbox` reads.</rationale>
</decision>

### 4.3 A name on every row

A new field, `who`, sits beside `by` on every operation row. `by` keeps its two values (`user`, `agent`), because the script's logic reads it: `changes` selects `by: user`, an accepted proposal records `proposed_by`. `who` is the display name of the person, and the daemon takes it from the session: a guest's name, or the host's remembered name (`share.json`'s `host`), or nothing when the daemon knows no name.

| Where | Today | With this plan |
|---|---|---|
| a gesture (`/api/do` → `ta.py exec`) | `by: user` | the JSON `exec` receives carries `who`; `cmd_exec` passes it to `run_op`; `run_op` copies it to the applied row |
| accepting a proposal (`/api/accept` → `ta.py accept <id> --who Maya`) | `by: user, proposed_by: agent` | the same, plus `who: Maya` |
| a comment or reply (`POST /api/inbox`) | `by: user` | plus `who` (only when `by` is `user`) |
| resolving a thread (`PATCH`) | `resolved_by: user` | plus `resolved_who`, cleared with it on reopening |
| rejecting a proposal (`DELETE` on an agent's row that is not a thread) | the line disappears | the daemon runs `ta.py reject <id> --who Maya --json` in the gesture queue. Under `.inbox.lock` the script takes the row out of the inbox and appends it to `reviews/<date>-rejected.jsonl` with `status: rejected`, `rejected_at`, `rejected_by: user`, `who`. A row that is not there, is a thread, or is mid-`apply` is refused with the same messages `accept` uses. A discarded thread is still just discarded. |
| the agent's own commands | `by: agent` | unchanged, no `who` |

In the script:

- `clean_who(v)`: a string, whitespace collapsed and trimmed, 1 to 40 characters, else `None`. Applied wherever `who` enters (`exec`'s JSON, `--who`).
- `run_op` passes through `who` and `proposed_who` beside `proposed_by` and `accepted_at` (`scripts/ta.py:4159`). `validate_op` only reads `args`, so the extra key is tolerated.
- `cmd_accept`: `--who NAME`. If the staged row already carried a `who` (a person's proposal, when stage "later" brings those), it moves to `proposed_who`.
- Printing: `op_one_line` shows `[Maya]` where it showed `[user]` (`who or by`); `cmd_changes` puts the name at the start of each line; `cmd_inbox` shows who wrote each note in a thread. `--json` output already carries the whole row.
- **`recent_applied`,** a new key in the bundle: the last 30 applied rows across the applied logs, oldest first, each `{ id, at, by, who, op, target, result, proposed_by }` with `at` the row's `applied_at` and `result` cut to 200 characters. It is what the page's History view and the "someone else changed something" notice read.

Rows written before this plan have no `who`, and everything that prints a row treats a missing one as before (`user`, `you`).

On the page: `Op` gains `who?`, `resolved_who?`, `proposed_who?`. Thread cards show `who ?? by` and "resolved by Maya" (`threads.tsx`); the drawer's rows show `who ?? by` (`pending.tsx`); History gains "Recent changes", the `recent_applied` rows newest first: name, time, result. When a sync brings rows newer than the last one this tab has seen, and they are not this person's own, the page shows them in a small stack at the bottom left ("Maya · E-0412: +trust-calibration"), three at most, six seconds each. It is a separate element from the toast, so it can never cover the reason for a refusal of your own gesture.

<decision id="D-3" title="`who` beside `by`, stamped by the daemon from the session" status="proposed" date="2026-12-07">
Add `who`; do not widen `by`.
<rationale>`by` answers "the researchers or the agent", which is the distinction the method cares about and the code branches on. `who` answers "which researcher", which is new information and must not be able to change how an operation is treated. Taking it from the session rather than the request means a guest cannot sign as someone else by editing a request.</rationale>
</decision>

### 4.4 Compute once, send what moved

#### Parts

The bundle has 33 top-level keys; one gesture changes a handful. `app/parts.mjs` (plain ES module, no Node imports, typed for the page by `app/parts.d.mts`) splits a bundle into named parts and puts it back together:

```js
export function splitBundle(bundle)    // -> { [part]: value }
export function assembleBundle(parts)  // -> bundle, or null when the parts do not fit together
export function hashInput(value)       // the value with volatile keys removed, for hashing
```

- Every top-level key except `extracts_all` and `generated` is a part under its own name.
- `extracts_all` becomes `x:order` (the list of extract ids, in order) and one part `x:<transcript id>` per transcript, holding that transcript's extracts in order. An extract with no `transcript` goes to `x:_`.
- `assembleBundle` rebuilds `extracts_all` by walking `x:order` through an id index of every `x:` part. A missing id, or an extract no order entry names, returns `null`.
- `hashInput`: if the value is a plain object with a `generated` key, a shallow copy without it. That is what stops `cooccur` (13.7 KB gzipped) from looking changed on every gesture because of its timestamp.

Measured on the long-horizon bundle, gzipped: `codes` 19.5 KB, `themes` 14.9 KB, `cooccur` 13.7 KB, `memos` 17.6 KB, `cells` 6.5 KB, each `x:<tid>` 8 to 19 KB, `x:order` 1.1 KB. What a gesture changes: a recode 42 KB (`codes`, `cooccur`, one `x:`, `transcripts`, `applied_logs`), a note 23 KB, a comment under 1 KB, a theme field 15 KB, a reworded definition 42 KB.

#### The hub

`app/hub.mjs` holds one hub per analysis folder, created on first use and kept for the life of the daemon. It replaces `getBundle`, `getTranscript`, `invalidate` and the per-stream watchers.

```js
export function createHub({ dir, run, busy, scrub, shareView, log })
// run(args, { json })  -> Promise          the daemon's runTa, bound to dir
// busy()               -> boolean          true while the gesture queue for dir is not empty
// scrub(text)          -> text             the guest path scrubber
// shareView()          -> { frames }       what the current share allows guests

hub.current()                 // -> Promise<Snapshot>, computing only if the files moved
hub.refresh()                 // -> Promise<Snapshot> from a run that started after this call
hub.derived(key, audience)    // -> Promise<{ etag, json, gz }>   key: 'transcript:<tid>' | 'collate:<target>' | 'mermaid'
hub.subscribe(audience, send) // -> unsubscribe; send(event, data)
hub.broadcast(event, data, audience?)
hub.online()                  // -> { host: n, guest: n } open streams
```

A snapshot: `{ stamp, bundle, views: { host: View, guest: View } }`. A view: `{ rev, manifest: { [part]: hash }, json: { [part]: text }, full: lazily built text and gzip of the whole bundle }`. The guest view is built from the bundle after §4.2's two layers; the host view from the bundle as it came. A part's hash is the first 16 hex characters of the sha1 of `JSON.stringify(hashInput(value))`; `rev` is the first 16 hex characters of the sha1 of the manifest's `part:hash` lines, sorted.

**Stamps.** `stampOf()` returns a map from name to `"<mtimeMs>:<size>"` (or `-` when missing) for: the six data files; `log:<file>` for each `reviews/*-applied.jsonl`; and `t:<tid>` for each transcript path the last kept bundle named. Two stamps are equal when they have the same keys and values.

**The loop.** One run of `ta.py bundle` at a time; everyone who asks meanwhile shares it; a run that overlapped a write is thrown away.

```js
let gen = 0;        // demand: ++ on refresh(), on a watcher or poll that finds the stamp moved, on a discarded run
let built = -1;     // the value gen had when the run behind `snap` (or the last real failure) started
let snap = null;    // the last published snapshot; kept through failures
let loop = null;
let waiters = [];   // { want, resolve, reject }

const wait = (want) => new Promise((resolve, reject) => { waiters.push({ want, resolve, reject }); kick(); });
const refresh = () => wait(++gen);
function current() {
  if (snap && built === gen && same(snap.stamp, stampOf())) return Promise.resolve(snap);
  if (built === gen) gen++;                 // the files moved and nothing pending covers them
  return wait(gen);
}
function kick() {
  if (loop) return;
  loop = spin()
    .catch((e) => { built = gen; settle(gen, null, e); })     // a bug in build(): fail the waiters, do not spin hot
    .finally(() => { loop = null; if (built < gen) kick(); });
}
async function spin() {
  let discards = 0;
  while (built < gen) {
    for (let t = 0; busy() && t < 2000; t += 25) await sleep(25);   // let queued gestures land first
    const g = gen, started = Date.now(), s0 = stampOf();
    let bundle = null, err = null;
    try { bundle = await run(['bundle']); } catch (e) { err = e; }
    if (!same(stampOf(), s0)) {             // a write landed while Python was reading: it may have seen a mix
      gen++; discards++;
      await sleep(Math.min(100 * discards, 1000));
      continue;
    }
    discards = 0; built = g;
    if (err) { settle(g, null, err); continue; }
    const prev = snap;
    snap = build(bundle);                   // adopts the bundle's transcript paths, then snap.stamp = stampOf()
    if (movedSince(s0, snap.stamp, started)) gen++;   // see below
    publish(prev, snap);
    settle(g, snap, null);
  }
}
function settle(g, value, err) {
  const due = waiters.filter((w) => w.want <= g);
  waiters = waiters.filter((w) => w.want > g);
  for (const w of due) (err ? w.reject(err) : w.resolve(value));
}
```

- `movedSince(s0, s1, started)`: true when an entry present in `s0` differs in `s1`, or a transcript entry that is new in `s1` has an `mtimeMs` at or after `started`. It closes the gap between the run reading a transcript and the hub first stamping it.
- This is why reads need no lock (F-14): a kept run is one during which no stamped file changed size or mtime, so it read one consistent state. A run that fails because it read a half-written file is, by the same test, discarded and retried rather than reported.
- A real failure (the stamp did not move and `ta.py` still failed, as with a hand-edited YAML that will not parse) rejects whoever waited and leaves `snap` as it was. Pages keep what they have and show the error.
- **Watchers,** one set per hub: `fs.watch` on the folder, on `reviews/` when it exists (checked again after every kept run), and on each transcript file. Any event starts a 120 ms debounce; when it fires, and every 3 s while any stream is subscribed, the hub compares `stampOf()` with `covered`, the stamp the newest started run was taken at (`spin` sets it beside `s0`). On a difference it sets `covered` to the new stamp, does `gen++` and, **only if someone is subscribed**, `kick()`. Comparing with the newest *started* run rather than the last published one matters: the watcher fires about 120 ms after a gesture's writes, while the run that the gesture's own `refresh()` started is still in flight, and would otherwise order a second, useless run for every gesture. Lock files and `inbox.jsonl.tmp` move no stamp, so they cost nothing. With nobody subscribed the next `current()` computes on demand, which is how the agent's coding pass with no tab open stays free.
- **`publish(prev, next)`,** per audience: `changed` is every part name added, removed, or with a different hash; `files` is every stamp entry that differs, as `extracts.jsonl`, `log`, `t:<tid>` (never a path). When `changed` is not empty or `files` holds a `t:` entry, send `event: change` with `{ rev, changed, files }`. Then start the derived pass below.

**The gesture path.** The daemon's own writes do not wait for a watcher:

```js
// server.mjs — every route that changes the folder: /api/do, /api/accept, POST/PATCH/DELETE /api/inbox
queued(dir, () => runTa(dir, ['exec', '--op', JSON.stringify(payload), '--json']))
  .then(async (out) => { await hub(dir).refresh().catch(() => {}); res.json(out); })
  .catch(fail(res));
```

- `queued` counts what is queued or running per folder; `busy()` reads that count. The refresh is deliberately **outside** the queue: five gestures arriving together run back to back at about 0.25 s each and share one bundle run at the end, instead of each paying for its own.
- The answer goes out only after a snapshot that contains the write is published, so the acting tab's next sync finds it, and the other tabs hear `change` at the same moment.
- The inbox routes keep doing their own file work under `.inbox.lock`, now with `writeJsonl` going through a temporary file and a rename.

#### Sync

`POST /api/sync` with `{ analysis, have }`, where `have` is the manifest the page holds (`{}` on first load). The answer is `{ rev, manifest, parts }`, where `parts` holds the value of every part whose hash in `manifest` differs from `have`. It is assembled from the view's stored text (no second `JSON.stringify` of the data) and gzipped when the request accepts it. A POST, because ngrok's interstitial only ever applies to GETs.

`GET /api/data` stays and returns the whole bundle for the audience, gzipped: the tests use it, and so does anything older than this plan.

#### Derived payloads: a transcript, a collation, the map

These are separate `ta.py` runs whose output depends on files in ways the daemon should not guess at. So the daemon does not guess: it recomputes the ones somebody is looking at and tells the pages their new hashes.

- `hub.derived(key, audience)` keeps an entry per key: `{ args, touched, stamp, value: { host, guest } }`, each value `{ etag, json, gz }`. A call marks the entry touched. If its stamp still equals `stampOf()` it answers from memory; otherwise one run per key at a time (callers share it), under the same before-and-after stamp test as the bundle: each try first waits while `busy()` (2 s at most), and a moved stamp is retried up to eight times with a growing pause before the answer is `503 busy`. The page keeps what it shows through a failed refetch and tries again, so a view someone is reading is never replaced by an error. At most three derived runs at once across the hub. A run that fails is not kept. The registry holds 64 entries, least recently touched out first.
- `etag` is the first 16 hex characters of the sha1 of the audience's text (after redaction, with a top-level `generated` removed if the payload has one).
- `GET /api/transcript`, `/api/collate`, `/api/mermaid` answer `ETag: "<etag>"` and `Cache-Control: no-store`, and `304` with no body when `If-None-Match` matches. The transcript run keeps today's arguments (`transcript <tid> --json`).
- **The derived pass.** After every `publish`, the hub recomputes each entry touched in the last ten minutes, then sends each audience `event: derived` with `{ etags: { [key]: etag } }` for every entry it now holds fresh. It is sent after every publish while anyone is subscribed, even when the map is empty.

The page's rule for an open derived view, which is correct whatever the daemon knows about who is looking: on a `derived` event, a key listed with the etag the page holds needs nothing; **a key listed with another etag, or not listed at all, is fetched again.**

#### The event stream

`GET /api/events?analysis=…`: `Content-Type: text/event-stream`, `Cache-Control: no-cache, no-transform`, `Connection: keep-alive`, `X-Accel-Buffering: no`; never compressed. `: connected` at once, `: ka` every 25 s.

| Event | Data | The page |
|---|---|---|
| (the stream opens, first time or again) | | syncs, and fetches its open derived views again |
| `change` | `{ rev, changed, files }` | syncs if it does not hold `rev` |
| `derived` | `{ etags }` | the rule above |
| `people` | `{ people }` | redraws the roster |
| `gone` | `{ reason }` | shows the ended screen and closes the stream |

On `DELETE /api/share` or `--new-link` the daemon sends `gone` to every guest stream and ends those responses.

#### The page's store

`app/src/api.ts`: every `fetch` sends `ngrok-skip-browser-warning: 1`. A response with status 401 raises an error the store recognises (`code: 'gone'`). New calls: `getMe`, `setName`, `postSync(dir, have)`, `getDerived(url, etag)` (sends `If-None-Match`, `cache: 'no-store'`; returns `{ status: 304 }` or `{ status: 200, etag, payload }`), and `watch(dir, handlers)` with one handler per event above.

`app/src/store.ts`:

```ts
// one sync at a time; a request made while one is running makes it run once more, and waits for that
const held = useRef<{ parts: Record<string, unknown>; manifest: Record<string, string>; rev: string | null }>(…);
function sync(): Promise<void> {
  if (flight.current) { again.current = true; return flight.current; }
  flight.current = (async () => {
    do {
      again.current = false;
      let next = merge(held.current.parts, await postSync(dir, held.current.manifest));
      if (!next) next = merge({}, await postSync(dir, {}));          // what we held did not fit: start over once
      if (!next) throw new Error('the daemon sent a bundle that does not fit together');
      held.current = next.held;
      setBundle(next.bundle);
      setError(null);
    } while (again.current);
  })().catch(report).finally(() => { flight.current = null; });
  return flight.current;
}
// merge(parts, r): for each part in r.manifest take r.parts[part], else the held one;
// a part in neither, or assembleBundle(...) === null, returns null.
```

- `reload` becomes `sync`. This also fixes a bug that exists today: two overlapping reloads (your gesture's and the event's) can resolve out of order and leave the older bundle on screen.
- The optimistic edits to `bundle.inbox` after staging, undoing and resolving stay, and each is followed by `sync()`; the daemon has already refreshed before it answered.
- A gesture still does `await execOp(…); await sync();` before its placeholder goes, so a card never flickers back.
- `useTranscript` and `useCollate` (and the map) become one hook over a key and a URL: one fetch at a time per hook with the same run-again flag; it fetches when the key changes, when the stream opens, after this tab's own gesture has synced, and by the `derived` rule. A 304 keeps the payload. `wb.version` goes away with the callers that only used it to refetch.
- A 401 from any call, or `gone`, sets `ended` and stops everything.

<decision id="D-11" title="Whole parts by content hash, requested by POST; no patches inside a part" status="proposed" date="2026-12-07" supersedes="D-4">
The stream stays one-way server-sent events. A change is announced with the names of the parts that moved; each page asks for the parts it lacks and replaces them whole.
<rationale>D-4 said to keep sending the whole compressed bundle and wait with deltas until after the first session. The free plan does not allow that: 180 KB to each guest per change is about 430 MB for a 600-gesture session before transcripts. Replacing whole top-level parts is the smallest step that fits, and it keeps the property D-4 was protecting: a page cannot drift, because it never computes anything, it only swaps a piece of the script's output for a newer piece with a different hash, and falls back to the whole bundle the moment the pieces do not fit. A generic patch inside a part would cut a recode from 42 KB to under 8 KB and is the next step if sessions become weekly (§7), together with pushing parts down the stream to save the request.</rationale>
</decision>

<decision id="D-4" title="Keep server-sent events; no WebSocket, no deltas yet" status="superseded" date="2026-12-07">
The stream stays one-way SSE with small POSTs going the other way. Each tab still downloads the whole compressed bundle when it changes.
<rationale>Superseded by D-11 once the tunnel turned out to be metered: the first half (SSE, no WebSocket) stands; the second half (whole bundle per change) does not fit 1 GB a month.</rationale>
</decision>

### 4.5 Fitting the free plan

**Static files.** `express.static` is replaced by a small handler: files under `dist/assets/` (Vite's hashed names) are gzipped once at start and served with `Cache-Control: public, max-age=31536000, immutable`; `index.html` with `Cache-Control: no-cache`. First load for a guest: 216 KB of script and 8 KB of styles instead of 776 KB, once.

**Frames.** `Cache-Control: private, max-age=604800, immutable`. A frame is 17 to 53 KB and one request, lazily loaded as a transcript scrolls, paid once per guest. A guest who reads two transcripts end to end with frames costs about 400 requests and 14 MB. `share --no-frames` turns frames off for guests when the month is tight; you still have them.

**The meter.** `app/meter.mjs` counts, for every request that is not the host's, one request and the bytes written to the socket for it (`socket.bytesWritten` after minus before; for an event stream, each write as it happens). Totals are kept per month in `$TA_WORKBENCH_HOME/usage.json`, flushed at most every 10 s and at exit. `GET /api/usage`, `share --status` and the host's header chip show `{ month, requests, bytes, limits }`; the chip turns amber at 70% of either limit and red at 90%. The limits default to the free plan's (20,000 and 1 GiB) and can be changed or removed with `tunnelLimits` in `app/config.json`. It is this daemon's count, and says so wherever it is shown: requests ngrok answers itself (the interstitial) are not in it, and ngrok's dashboard is the authority.

**What a session costs** after stage 3, four guests, per gesture by anyone:

| | Today | After stage 3 |
|---|---|---|
| Python runs | up to 10, in parallel | 1 `exec`, 1 `bundle`, 1 per transcript or collation someone has open |
| to each guest, bundle | 872 KB | 1 to 75 KB (measured after the build: a recode 73 KB, a note or a reworded definition about 20 KB, a comment under 1 KB) |
| to each guest on the same transcript | 399 KB | 47 to 79 KB, only when it changed (measured: 76 KB) |
| tunnel requests | 8 or more | 4 syncs, plus 1 per guest whose open view changed |
| others see it after | about 3 s | about 1.3 s (the gesture itself answers in 0.8 s locally; the tunnel's share was not measured) |

A 600-gesture session: 110 to 175 MB of parts (the higher figure if every gesture is a recode), 110 to 180 MB of transcripts, 2 MB of first loads per guest, plus frames; 250 to 360 MB and 5,000 to 7,000 requests. A quarter to a third of each monthly cap, so the free plan carries two such sessions a month, and the meter tells you where you are. If a cap is ever reached mid-session, the fallback is the one you already planned around: your screen, shared. (The first draft of this section put a recode at 42 KB; the build measured 73 KB, because a recode moves five of the large parts at once. The figures here are the measured ones.)

The largest remaining cost is the transcript payload, which carries the whole codebook with per-code counts (119 KB of its 228 KB) and therefore changes on every recode anywhere. Sending it without the live codes, which the bundle already holds, would halve the session's bytes; it needs the transcript view to tolerate a code it has not been told about yet, so it is in §7 and not in today's build.

### 4.6 Checkpoints, and the script's own changes

**Checkpoints.**

```bash
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d <analysis> checkpoint
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d <analysis> checkpoint --why "before merging the trust codes"
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d <analysis> checkpoint --list
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d <analysis> checkpoint --restore 2026-12-07T14-35-00
```

- `checkpoint` is in `WRITING_COMMANDS`, so it holds `.apply.lock` and can never catch a data file half-written; it also holds `.inbox.lock` while it copies, which covers the daemon's inbox writes. All forms take `--json`; `--who NAME` signs a restore.
- **Where:** `$TA_WORKBENCH_HOME/checkpoints/<name>-<8 hex of sha1(real path)>/<YYYY-MM-DDTHH-MM-SS>/`, where `<name>` is the folder's last three path components joined with `-`, anything outside `[A-Za-z0-9._-]` replaced by `_`, cut to 60 characters. A second checkpoint in the same second gets `-2`.
- **What:** each of the six data files that exists, and `meta.json`: `{ root, at, why, files: { name: { size, sha1 } }, counts: { extracts, codes, themes } }`.
- **Skipped** when every file's sha1 equals the newest checkpoint's: prints "nothing changed since <stamp>" and exits 0 (`--json`: `{ "skipped": true, "latest": "<stamp>" }`).
- **Kept:** the newest 100 per folder; older ones are deleted (about 60 MB for the folder I measured).
- **`--list`:** stamp, why, counts; newest first.
- **`--restore STAMP`:** (1) reserve the next operation id; (2) take a checkpoint of the present, why `before restoring <STAMP>` (the skip rule applies); (3) copy each file of the checkpoint back through a temporary file and a rename, and remove any of the six data files that exists now but not in the checkpoint; (4) append one row to today's applied log: `op: restore`, `view: any`, `by: user`, `who`, `target: <STAMP>`, `args: { from, saved }`, `status: applied`, `result: "restored the folder to the checkpoint of <STAMP>; the state before it is checkpoint <saved>"`. The applied log is never rewound: it stays the record of what was done, and the restore is one more line in it, which `ta.py changes` then shows the agent. Every tab reloads through the ordinary sync.
- **The daemon's schedule,** while a share is open: every five minutes, if the shared folder's `rev` is not the one at the last checkpoint, `queued(dir, () => runTa(dir, ['checkpoint', '--why', 'auto', '--json']))`; and once more on `DELETE /api/share`, before it answers.

<decision id="D-5" title="Checkpoints live outside the analysis folder" status="proposed" date="2026-12-07">
Under `~/.ta-workbench/`, not under `reviews/`.
<rationale>Twenty-four copies of the data per two-hour session do not belong in the repository that holds the analysis, and the share token must not be anywhere near it either. One home for both.</rationale>
</decision>

**The code index (F-4).** `Analysis.code()` keeps a dictionary from id to the code's dict, built by walking the list once and keeping the first code for each id.

```python
def code(self, cid):
    codes = self.codebook["codes"]
    if self._code_index is None or self._code_index_for is not codes or self._code_index_len != len(codes):
        self._index_codes(codes)
    c = self._code_index.get(cid)
    if c is not None and c.get("id") == cid:
        return c
    # a miss, or an entry whose id was changed in place (rename-code): answer as before, and re-index if it was stale
    c = next((x for x in codes if x.get("id") == cid), None)
    if c is not None:
        self._index_codes(codes)
    return c
```

A hit is verified against the dict it returns; a miss falls back to the scan the function is today, so no rename, new code, merge or split inside one process can be answered from a stale index. `reload()` clears it.

**Stable order (F-5).** `scripts/ta.py:1338`: facets sorted by count descending, then by code id, instead of `most_common()` over a counter filled in set order. The test runs `bundle` twice as subprocesses under different `PYTHONHASHSEED` values and requires equal output once the `generated` keys are removed; if it finds another unordered spot, that one gets a sort too.

**The lock wait (F-12).** Writing commands from the terminal wait 10 s for `.apply.lock` instead of 1 s; `exec` keeps its 20 s.

<decision id="D-7" title="The script stays the only writer of the data files" status="proposed" date="2026-12-07">
Everything new that touches the analysis folder is a `ta.py` command the daemon calls: `exec` with `who`, `accept --who`, `reject`, `checkpoint`. The daemon still writes only the inbox.
<rationale>It is the reason five people can be let in at all: one lock, one set of handlers, one applied log that is the complete history whoever acted.</rationale>
</decision>

### 4.7 After the session: seeing each other, and collisions that keep their work

Unchanged from the first draft in substance; it is what stages 5 and 6 build.

**Presence.** Each tab POSTs `/api/presence` with `{ tab, view, t, e, c, th, editing }` when its navigation changes or a field opens or closes for editing, debounced by 300 ms. No heartbeat: a tab is present while its event stream is open. The hub broadcasts the list on `people`. On the page: the roster chips say where each person is and go there on a click; a small coloured initial marks the transcript tab, extract chip, code row or theme card someone has selected; a field someone has open says "Maya is rewording this" beside its pencil (a notice, not a lock); "call everyone here" sends every screen a link to your view. Significant changes (a merge, rename, split, re-parenting or retirement of a code, a merged or dropped theme) stay on screen until dismissed, with a "show me". Each request here is one more against the 20,000, which is why presence sends on navigation only.

**Collisions.**

- **A refused rewording keeps the text** (F-7). `EditableField`, the theme inspector's `Field`, the framing editor and the Study view's editors wait for the answer before closing. On a refusal the editor stays open with your draft, shows the wording now on disk and who wrote it, and offers three ways out: keep editing against the new wording, save mine over theirs (`force`), or discard mine. `store.stage` gains a result that carries the refusal's reason.
- **`context` and `note` get the same guard.** `op_set_context` and `op_set_note` accept `old` and refuse a stale edit; the blur-save sends it.
- **A multi-step gesture is one request** (F-8). Retiring a code with its extracts, and "accept all", go to the daemon as one list, which `ta.py exec` already runs in one process under one lock.
- **A proposal someone else already handled** says so: "Maya accepted this a moment ago".
- **A selection that disappears** says where it went: a dropped extract, a code merged into another.
- **A reload must not disturb a gesture in progress:** an open code picker, a trim being dragged, a card in the air over the theme board, a scroll position.

<decision id="D-6" title="One person edits a field at a time; no merging of keystrokes" status="proposed" date="2026-12-07">
No character-level co-editing of definitions or theme fields. Presence says who has a field open; the `old` guard catches the overlap that happens anyway; the loser keeps their text and chooses.
<rationale>A definition is a rule a second coder applies. Two people typing into one at the same moment is a conversation to have aloud, not a merge for software to resolve. Merged text libraries would also put a second writer beside the script.</rationale>
</decision>

### 4.8 What the agent is told

- `SKILL.md` gets a short section on shared sessions: the commands of §4.2 and §4.6 written out, that `changes` now names the person on each line and a decision by any of the researchers is a decision, that a reply in a thread addresses the person who asked, and that `apply` and a coding pass hold the lock while four people wait, so the agent says so before starting one during a session.
- `references/data-model.md` documents `who`, `resolved_who`, `proposed_who`, the rejected log, the `restore` row, and where checkpoints live.
- Stage 5 adds the session to the context line attached to each of your prompts: who is connected.

## 5. Stages

Each stage leaves a working tool. Stages 1–4 are today's build; the three tracks of §4.1 run side by side across them.

| # | Stage | Closes | Size | When |
|---|---|---|---|---|
| 1 | **Getting in.** Classification, the share session and its routes, `/join`, the name box, guest scope and redaction, `/api/me`, the roster, the `share` command with ngrok discovery, the guest page without editor and Agent panel. | F-1, F-2, F-10, F-15 | M | now |
| 2 | **Names.** `who` through the daemon, `exec`, `accept`, `reject`, the inbox routes; `recent_applied`; printed by `changes` and `inbox`; drawn in threads, drawer and History; other people's changes on screen. | F-6 | S | now |
| 3 | **Speed and the free plan.** Code index, stable facets, lock wait; parts, the hub, sync, derived payloads, the event stream, the page's store; compressed static files, frame caching, the meter. | F-3, F-4, F-5, F-12, F-13, F-14 | L | now |
| 4 | **Checkpoints.** `checkpoint`, `--list`, `--restore`; the daemon's schedule; the git reminder in `share`. | F-11 | S | now |
| 5 | **Seeing each other.** Presence, markers, follow, "call everyone here", sticky notices for codebook-wide changes, the agent's context line. | F-9 | L | after the session |
| 6 | **Collisions.** Kept drafts and the three ways out, the guard on `context` and `note`, one-request composites, handled-already and gone-selection messages, reload stability. | F-7, F-8 | M | after the session |
| 7 | **Dry run and words.** The live checklist in §6 over a real tunnel; `README.md`, the help panel. (`SKILL.md` and `references/data-model.md` get their sections with stages 1–4, since the agent needs them today.) | | S | the dry run is yours, this morning |
| later | The pen, if the session shows D-8 needs it. A slim transcript payload, patches inside a part, and parts pushed down the stream, if sessions become regular. | | | |

Traps for whoever builds this:

- **The skill is live.** `~/.claude/skills/thematic-analysis` is a symlink to this repo, `app/dist` is ignored by git and `ensureBuilt` only builds it when it is missing, and the daemon is long-running. After changing anything under `app/`: `bun run build` in `app/`, then `node server.mjs --stop`; the next `ta.py open` or `share` starts the new daemon. A new page talking to an old daemon fails on `/api/me`.
- **`server.mjs` runs `main()` on import.** Tests of the daemon start it as a child process with the four environment overrides; pure logic lives in `share.mjs`, `hub.mjs`, `parts.mjs`, `meter.mjs`, which import nothing from `server.mjs`.
- **`express` is imported lazily** inside `runServer()` because the file runs before dependencies are installed. The new modules must not import `express` at the top level either.
- **Vitest collects every `*.test.*` file under `app/`.** Fast unit tests may be `app/test/*.test.mjs`; anything that starts a daemon or Python is `*.itest.mjs` and runs with `node --test`.
- **zsh.** Quote globs (`--include='*.tsx'`), and do not chain `cd … &&` in commands the skill prints.
- **Never run a test against a real analysis folder.** Fixtures come from `tests/make_fixture.py`.

## 6. How we will know it works

**Automated.**

`app/test/share.test.mjs` (vitest, pure):
- `classify`: each row of the table in §4.2; `Host: localhost` with `X-Forwarded-For` is not the host; `Host: 127.0.0.1:47821` with `Origin: https://evil.example` is blocked; a cookie for a session that was dropped is a stranger; no share open and a public `Host` is blocked with 403.
- `sameOrigin`: equal hostnames with different ports pass; a missing `Origin` fails; `x-forwarded-host` wins over `host`.
- `cleanName`: trims and collapses; rejects empty, 25 code points, control characters only, each reserved name in any case; accepts non-Latin names and counts code points, not UTF-16 units.
- `tokenMatches`: equal, unequal, different lengths, empty.
- The scrubber: home and analysis paths replaced inside nested JSON strings, including ones with characters JSON escapes.

`app/test/parts.test.mjs` (vitest): `assembleBundle(splitBundle(b))` deep-equals `b` without `generated`, on a recorded fixture bundle and on edge cases (no extracts, an extract with no transcript, a transcript with no extracts); a missing `x:` part, a missing order entry and an extra extract each give `null`; `hashInput` ignores `generated` and nothing else.

`app/test/hub.test.mjs` (vitest, with a fake `run` and a fake stamp):
- ten `current()` calls at once start one run;
- `refresh()` during a run resolves with the next run's snapshot, not the one in flight;
- a stamp that moves during a run discards it, and waiters get the run after;
- a failing run on a quiet stamp rejects its waiters and leaves the previous snapshot in place; the next change recovers;
- `busy()` delays a run, for at most 2 s;
- `publish` sends `change` only to an audience whose `rev` moved, with exactly the parts that differ;
- a derived entry is computed once for five callers, recomputed after a publish, listed in `derived`, and dropped from the list ten minutes after its last touch.

`tests/test_ta.py` additions:
- `who` reaches the applied row from `exec` and from `accept --who`; a `who` of 41 characters or of the wrong type is dropped; `changes` and `inbox` print the name;
- `reject` moves an agent's proposal to the rejected log with the name, and refuses a thread, a missing id and a row mid-apply;
- `recent_applied` holds the last 30 rows in order with the fields of §4.3;
- the code index answers correctly after `rename-code`, `new-code`, `merge-code` and `split-code` inside one process, and after `reload()`; a lookup of an unknown id is `None`;
- two `bundle` subprocess runs with different `PYTHONHASHSEED` are equal without their `generated` keys;
- `checkpoint` then a change then `--restore` returns the six files byte for byte, writes the `restore` row with a fresh id, and leaves a checkpoint of the state before; an unchanged folder is skipped; the 101st prunes the oldest; a file created after the checkpoint is removed by the restore;
- `TA_WORKBENCH_HOME` and `TA_WORKBENCH_PIDFILE` are honoured.

`app/test/daemon.itest.mjs` (`node --test`; a real daemon on a fixture folder, port 0, its own home and pidfile; requests made with `node:http` so `Host` and the forwarding headers can be set freely):
- with no share: a tunnel-shaped request gets 403; a local one works as today;
- `POST /api/share`, then `/join/<wrong>` is 401; `/join/<token>` sets `ta_s` with `HttpOnly`, `SameSite=Lax`, `Secure` only under `x-forwarded-proto: https`, and redirects to `/?analysis=shared`;
- an unnamed guest gets `403 name-required` on `/api/sync`; naming works; a second session cannot take a connected person's name and can take a disconnected one's; reserved names are refused;
- a named guest: `analysis=<absolute path>` is 403; each host-only route is 403; a POST without `Origin`, and one with another site's `Origin`, are 403; staging `merge-code` through `/api/inbox` is 403, and a comment sent with `by: agent` is stored as `by: user` with their `who`;
- a guest's gesture lands in the applied log with their `who`; the host's with the host's name; accept and reject carry `who`; a guest cannot delete another person's thread;
- sync: `have: {}` returns every part and assembles to what `GET /api/data` returns; after one recode, a sync with the old manifest returns only parts whose hash changed, and a comment returns `inbox` and little else; a repeat returns none;
- two event streams (host and guest) both receive `change` with the same `changed` after a gesture by either, and a `derived` event; `GET /api/transcript` with the listed etag answers 304;
- no guest response body anywhere in the file contains the home directory or the fixture's real path;
- `DELETE /api/share`: the guest stream receives `gone` and closes; the old cookie and the old link answer 401; a checkpoint exists;
- restarting the daemon with the same home resumes the share: the same cookie still works;
- static: `/assets/*` is gzipped with the immutable header for a guest; a stranger gets the 401 page;
- the meter counted the guest's requests and none of the host's.

`app/soak.mjs` (run by hand and at the end of every stage): the daemon on a fixture, one host and four guests through `app/fake-tunnel.mjs`, each firing forty valid operations with no pauses, some aimed at the same extract and the same definition. It passes when every response is either applied or a clean refusal with a reason; `ta.py validate` and `ta.py verify` are clean afterwards; the applied log holds exactly the applied operations, each with the right `who` and no id twice; all five streams end on the same `rev`; and each page-side copy, assembled from its syncs, equals `GET /api/data`.

`app/fake-tunnel.mjs` is a forty-line local reverse proxy that does to a request what ngrok does: sets `X-Forwarded-For`, `X-Forwarded-Proto` and `X-Forwarded-Host`, and keeps the public `Host`. It lets a real browser be a guest on this machine with no tunnel and no data leaving it.

The existing suites stay green: vitest and pytest (115 tests at the start of this work).

**Live, once, over the real tunnel**, on a copy of the folder you will share, with your laptop, a second browser profile and a phone. This is the part I cannot do for you: it opens a public URL on your account.

<check id="k1" status="todo">`share` prints one link; opening it on the phone shows ngrok's one-time page, then the name box, then the workbench under the name typed.</check>
<check id="k2" status="todo">The bare tunnel URL, with no link, shows the "not valid any more" page and sends no data.</check>
<check id="k3" status="todo">A guest's page has no Agent button and no "open in editor"; the browser asks for no local-network permission.</check>
<check id="k4" status="todo">A recode on the phone appears on the laptop in under two seconds, with the name in the bottom-left stack and in `ta.py changes`.</check>
<check id="k5" status="todo">(Stage 6.) Two people reword the same definition; the second to save keeps their draft and sees the first one's wording beside it.</check>
<check id="k6" status="todo">With a second client changing something every two seconds: an open code picker stays open, a trim in progress completes, a dragged theme card lands, and the transcript does not scroll.</check>
<check id="k7" status="todo">One person merges a code while another has it selected; the second sees the change named in the stack and the page does not break.</check>
<check id="k8" status="todo">The event stream survives five minutes idle and a laptop lid closed and opened; the page catches up without a reload.</check>
<check id="k9" status="todo">`checkpoint --restore` to the session's first stamp brings every screen back to the starting state.</check>
<check id="k10" status="todo">`share --stop`: every guest tab shows the session has ended; the old link answers 401; ngrok is gone.</check>
<check id="k11" status="todo">ngrok's usage page after the dry run agrees, roughly, with the header chip; multiplied out to a real session it fits the month.</check>
<check id="k12" status="todo">A second person typing a name someone connected already has is told so and keeps what they typed; the same person reopening the link in another browser after closing the first can take their name back.</check>

## 7. Not in this plan

- **Independent coding and agreement statistics.** Five people coding the same transcripts blind to each other and comparing afterwards is a different method (and Braun and Clarke argue against the statistic for reflexive analysis). This plan is one shared codebook worked on together.
- **Hosting.** The data stays on your Mac and the session exists while your laptop is open. A deployed, always-on workbench is another project with its own questions about where participant data may live.
- **Per-person permissions** beyond host and guest, accounts that outlast a session, and removing one person (stop and share again gives a new link).
- **An analysts roster in `study.yaml`.** The applied log already says who did what; if the paper's method section wants the list of coders in the study file, that is one field to add later.
- **A slim transcript payload, patches inside a part, parts pushed down the stream.** The three next steps on bytes and requests (§4.5, D-11), each worth doing only if sessions become regular.
- **A faster script process.** After stage 3 a gesture is about a quarter of a second of Python start-up and file loading. A long-lived worker would remove most of it and is not needed for five people.

## 8. What was built

**Stages 1–4 are in the working tree, uncommitted** (built overnight, 2026-12-07). Three Opus agents built the three tracks of §4.1 from this plan, one each for the script, the daemon and the page. I wrote `app/parts.mjs` and `tests/make_fixture.py` first so the three shared one contract, then put the tracks together, checked them, and fixed what the checks found. Nothing was committed or pushed. No real tunnel was opened: every check ran on fixture data or on a scratch copy of a real folder, through `app/fake-tunnel.mjs`, so the path through ngrok itself is the one thing nobody has run yet.

### 8.1 This morning

The two workbench daemons from before this change (pid 36016 on port 47821, pid 39213 on port 60535) are stopped: you stopped them during the first live run, since I was not permitted to. Stopping them is what exposed the lost-record problem in [§8.7](#87-the-first-run-over-a-real-tunnel), which is fixed.

Then, with the folder you will share in place of the path:

```bash
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d /path/to/analysis share
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d /path/to/analysis share --status
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d /path/to/analysis share --stop
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d /path/to/analysis checkpoint --list
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d /path/to/analysis checkpoint --restore 2026-12-07T09-00-00
```

`share` prints the one link for everyone and the address you stay on. It starts ngrok itself; if that fails, run `ngrok http` on the port it names in another terminal and run `share` again (it finds a tunnel that is already up), or pass `--url` with the public address. `share --no-frames` keeps screenshots off the tunnel.

Before the meeting, run the checklist in [§6](#6-how-we-will-know-it-works) once on data that is nobody's. This makes a throwaway folder with two fake interviews and shares it:

```bash
uv run ~/.claude/skills/thematic-analysis/tests/make_fixture.py /tmp/ta-dryrun
uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d /tmp/ta-dryrun/analysis share
```

k1, k2, k4, k10 and k12 are the five that matter most, and take about ten minutes with a phone. k5 is stage 6 and will not pass yet.

### 8.2 What landed

| Track | Files | What it holds |
|---|---|---|
| Script | `scripts/ta.py`, `tests/test_ta.py`, `references/data-model.md` | `share` with `--status` and `--stop`; `checkpoint` with `--list` and `--restore`; `reject`; `who`, `proposed_who` and `resolved_who` on rows; `recent_applied` in the bundle; the code index; facets in a fixed order; the longer lock wait |
| Daemon | `app/server.mjs` (rewritten), `app/share.mjs`, `app/hub.mjs`, `app/meter.mjs`, `app/parts.mjs` | classification of every request, the share session and `/join`, names, guest scope and redaction, sync by parts, derived payloads with ETags, the event stream, compressed static files, frame caching, the meter, the checkpoint schedule |
| Page | `app/src/` (`store.ts`, `api.ts`, `app.tsx`, new `sync.ts`, `session.ts`, `gate.tsx`, `people.tsx`, and the views) | the name box, the roster, the usage chip, other people's changes bottom-left, single-flight sync, the guest page without Agent panel, editor links or paths, the "session has ended" screen, History's recent changes |
| Tests and tools | `app/test/`, `app/soak.mjs`, `app/fake-tunnel.mjs`, `tests/make_fixture.py` | below |
| Words | `SKILL.md`, `README.md` | what the agent is told about a shared session (§4.8); "Coding together, live" |

### 8.3 How it was checked

All on the final tree, run again after the audit's fixes:

| Suite | Result |
|---|---|
| `tests/test_ta.py` (pytest) | 147 passed (102 before this work) |
| `app` unit tests (vitest; includes `share`, `parts`, `hub`, `sync`, `session`, `md`, `api`) | 191 passed (51 before) |
| `app/test/daemon.itest.mjs` (a real daemon on a fixture, tunnel-shaped requests) | 17 of 17 |
| `app/soak.mjs` (one host and four guests, 40 operations each, no pauses) | passed: 200 gestures in 21 s, p50 458 ms, p95 692 ms, no id twice, every copy equal to `GET /api/data`, no derived request answered other than 200 or 304 |
| typecheck and build | clean |

**At real size.** On a scratch copy of the 611-extract analysis (the real folder was never written to):

| | Measured |
|---|---|
| `bundle` | 0.54 s, was 1.91 s |
| two `bundle` runs under different hash seeds | identical |
| old output against new | the same, apart from which facet wins a tie and the new `recent_applied` |
| a gesture, request to answer | 0.76 to 0.82 s (a comment 0.59 s) |
| a guest's first load | 175 KB gzipped |
| sync after a recode | 73 KB (7 to 9 parts) |
| sync after a note / a reworded definition / a comment | 20 KB / 21 KB / 0.8 KB |
| a transcript payload | 76 KB; unchanged, a 304 in 2 ms |
| home or analysis path in anything a guest received | none |

**In a browser**, a host tab and a guest in a separate profile through the fake tunnel, on the fixture: the name box; `Agent` refused as a name; a name the host already has refused with what was typed kept; the guest's page with no Agent button, no editor link, no path anywhere in the page and no request to another origin; a change by either person on the other's screen with the name in the bottom-left stack; a thread left by the guest in the host's drawer under her name; History's recent changes with a name on each row; `ta.py changes` and `ta.py inbox` printing the names; `share --status`; `share --stop` turning the guest's tab to "The session has ended." and the old link to the "not valid any more" page; the roster gone and the Agent panel still there for the host afterwards.

After the audit's fixes, a second pass in the browser on a fresh fixture: a picture in a comment drawn as a link, with no request leaving for the address it names; the bin on a guest's own thread, and gone once the host had replied to it; a guest who opens the tunnel's bare address taken to the shared folder; screenshots fetched with the share's id in their address; a name taken from a second browser while the first was away, and the first asked for a name again when it came back; `share --stop` ending it and the old link answering "not valid any more".

### 8.4 Where it differs from this plan

- **A recode costs a guest 73 KB, not 42.** §4.5 now carries the measured figures. The session still fits the free plan, with room for two a month and not three.
- **A refusal by the script is still an HTTP 500 with the reason**, as before this work, and the page shows the reason. The new refusals have their own codes (§4.2).
- **Rejecting an agent's proposal answers `{ removed, rejected }`**, and the daemon reads the rejected logs when it picks the next id, so an id is never reused.
- **A fetch of a transcript or collation retries eight times while a write is in progress** before answering `503 busy`, and the page keeps what it shows if a refetch fails. The watcher skips a run the last gesture already covered.
- **Three small things were added that this plan did not ask for**, each found while checking:
  - the daemon touches its pidfile every hour and puts it back if it has gone. macOS sweeps `/tmp` of files untouched for three days, which is how two daemons came to be running with no record of either;
  - a thread is stamped in local time, as every row the script writes is. Threads left before today keep the UTC stamp they were given;
  - a guest is offered the bin only on a thread they wrote, and only while every reply on it is theirs. The daemon refuses any other (`not-yours`, `has-replies`).
- **The audit changed a few behaviours** beyond what §4 says; [the record](#codex-audit--2026-12-07) lists them. The ones a person meets: a name taken while its holder is away sends the earlier browser back to the name box; `checkpoint --restore` refuses a checkpoint whose `meta.json` is gone; a guest sees no folder for a transcript and only the file name of a paper draft; a picture in a comment is a link.

### 8.5 Known edges

None of these loses work; each is worth knowing before the meeting.

- **Two people rewording the same definition:** the second save is refused with the reason. Keeping their draft beside the other wording is stage 6.
- **`note` and `context` are last-writer-wins** until stage 6 puts the guard on them. Recodes by two people on one extract both apply.
- **A restore brings back proposals that were decided after the checkpoint.** Accepting one again writes its id a second time in the applied log; History draws both. It also rewinds what the agent has seen, so `changes` lists some rows again.
- **An automatic checkpoint is skipped** if an `apply` holds the lock for more than 20 s. It is logged and taken at the next tick.
- **A first load, and a stream that reopens, send one sync and one derived fetch too many.** They come back empty or 304: a few requests per guest per session.
- **Memos are still signed `(user)`**, not with a name.
- **The usage chip** shows the count as of the last event, not the instant.
- **Each guest meets ngrok's one-time warning page** before the name box, and clicks through it. That is the free plan.
- **The meter is this daemon's count.** What the account had already used this month before today is on ngrok's dashboard only.

### 8.6 Not done

- The live dry run over a real tunnel (k1–k12). It opens a public address on your account, so it waits for you.
- Stages 5 to 7: presence and follow, kept drafts and guards, the help panel.
- A commit. The working tree holds 20 changed files and 23 new ones under `thematic-analysis/`.
- What the audit found and this plan leaves for later, each in [the record](#codex-audit--2026-12-07): a transcript view that can draw one revision's bundle beside another's transcript for a moment, server-side expiry of a guest's session, a lock that keeps two daemons off one workbench home, and telling a reused process id from the ngrok this command started.

### 8.7 The first run over a real tunnel

2026-12-07, late morning, on the throwaway fixture (`/tmp/ta-dryrun`), with you on the second client. `share` started ngrok itself and printed the link with no manual step.

| Through real ngrok | Result |
|---|---|
| The tunnel's address with no link, a wrong link, an API call with no session | 401, the "not valid any more" page |
| The link in a real browser | ngrok's page once, then the name box, then the workbench |
| The session cookie | `Secure` and `HttpOnly` |
| The guest's page | no Agent button, no "open the file", no tunnel chip |
| A recode by the host on the guest's screen | 330 ms, with the name in the bottom-left stack |
| A recode by the guest on the host's screen | 283 ms, with the name |
| `ta.py changes` | both rows signed |
| A third client asking for a name someone has, the host's name, `Agent` | refused each time |
| A POST with another site's `Origin` | 403 |
| The daemon's meter against ngrok's own count | 34 against 33 requests |
| A guest's tab left open, with nothing happening for nine minutes, then a host change | arrived in 334 ms, no reload |
| `checkpoint --restore` to the session's first checkpoint, run in a terminal | both screens back to the starting state in about 330 ms, with the restore named bottom-left |
| `share --stop` with a tab that had just joined | "The session has ended." in 169 ms; ngrok stopped; the address answers ngrok's own 404 |
| Your phone | joined as a second guest and showed in the roster; no change was logged from it, and it went away before the restore |

**What it found: a live daemon can lose its record, and then nothing can stop its share.** The two daemons from before this work were stopped mid-session. The old code deletes `/tmp/ta-workbench.json` on its way out whoever it belongs to, so the new daemon's record went with them. The session went on, but `share --status` said "Not sharing: the workbench daemon is not running" and `share --stop` would have said there was nothing to stop, with the tunnel open. The daemon put its record back only once an hour. Three changes, so that any one of them is enough:

- `ta.py` finds the daemon by the open share's own record (`share.json` holds the port) when the pidfile has gone, and takes it only if the daemon there answers with that same share. `share --status` and `share --stop` work with no pidfile at all.
- The launcher (`node server.mjs`, behind `open` and `share`) looks at the same port before starting a daemon, and writes the pidfile back from the daemon's own answer. A second daemon is not started beside a sharing one.
- The daemon looks for its record every 15 seconds, not every hour, and puts it back when the file has gone or names a process that is no longer running. `TA_WORKBENCH_PIDFILE_CHECK_MS` shortens that for tests.

One test in each suite pins it: `test_a_sharing_daemon_is_found_without_its_pidfile` and "a sharing daemon whose pidfile has gone is still found, and puts its record back".

**What it found second: a tab can sit on a dead stream and never know.** The first `share --stop` did not reach the guest tab that had been open all along. That tab was on this laptop, and the lid had been closed for three and a half minutes shortly before: its stream came back looking open and delivered nothing, so the tab never heard that the session had ended and stayed on a page that would never change, retrying quietly. A tab that had just joined got the same stop in 169 ms. Three changes:

- **The stream says it is alive, and the page listens.** The daemon's keepalive is now an event (`ka`, every 20 seconds; it was a comment the page could not hear). A page that hears nothing for 50 seconds takes the stream for dead, closes it and opens another, which brings it up to date or tells it the session is over. After a sleep the first look sees the clock has jumped, so it is immediate. A daemon that never sends `ka` is left alone.
- **The page says when it has lost the host.** While the stream is gone and the daemon does not answer, a line under the header reads "Lost contact with the host's computer. It may be asleep or offline, or the session may have ended…" and the page keeps trying. Checked in a browser through the stand-in tunnel: the line appeared 50 seconds after the tunnel was cut, went 3 seconds after it came back, and the next change arrived as usual.
- **`share --stop` waits a second and a half before ending ngrok** when a guest is connected, so the goodbye is not cut off behind it. The fresh tab above got it with 100 ms to spare, which is not a margin to rely on for someone on a phone network.

Tests: `src/api.test.ts` (ten, on the stream and its silence rule), the daemon suite's check that a stream beats, and `test_share_stop_lets_the_goodbye_reach_a_connected_guest_before_ending_the_tunnel`.

Not checked: the phone half of k8. Your phone joined and then went away, and nothing after that came from it, so whether a locked phone catches up on unlock is still yours to see. The silence rule is what should make it so.

**The skill file now says how to start a session.** `SKILL.md` already had the three commands. It lacked the words that make the skill load on "start a collaborative session with 4 people", what to do with a list of names (one link for everyone; the names are who to expect, checked against `share --status`), and what to tell you when there is no tunnel (ngrok not installed, ngrok exiting, another tunnel through `--url`, a daemon from before shared sessions). All of that is in it now, and the README's section has the first-time ngrok setup.

## Codex audit — 2026-12-07

An outside review of the uncommitted tree by the Codex CLI, read-only, on `gpt-6.2-sol` at its highest reasoning setting (one tier below Codex's flagship, as asked), in three calls. The first two ran side by side on the two halves of the change, the daemon and the page with the script, and returned twenty findings each. The third read only the fixes made in answer. Every finding was checked against the code before anything was changed; Codex never wrote to the tree.

**Codex verdict:** its `review` mode answers with a summary and a list rather than the `VERDICT:` line the brief asks for. The summaries, as written:

- Daemon: "The static review found that revoked guest authorization can carry into a later share, guest responses can expose local paths, and some accepted inputs can delete other authors' work or leave an edit without an audit record. The patch also does not reliably preserve the public link across a port change or capture all admitted writes in the final checkpoint."
- Page and script: "An interrupted restore can leave the analysis inconsistent, and the page can silently retain stale data or expose host paths to guests."
- The fixes: "Static inspection found that revocation can fail or be reported as durable when it is not, and a reconnected guest tab can show cached screenshots from the previous study. The patch also leaves concrete gaps in write consistency, checkpoint recovery, and input validation."

**Issue counts (Codex's):** daemon P1:6 P2:13 P3:1 · page and script P1:7 P2:11 P3:2 · the fixes P1:3 P2:9 P3:3

**Changes made in response:**

*Who may do what*

- `app/server.mjs` (the middleware after the body parser): a guest is classified again once the body has arrived, and goes on only as the same session of the share open now. A slow body could outlive the share that admitted it.
- `app/server.mjs` (`DELETE /api/inbox`), `app/src/session.ts` `mayDiscard`, `app/src/threads.tsx`: a guest cannot discard a thread someone else has replied to (`has-replies`), with or without `withReplies`; the page offers the bin only when the thread and every reply are theirs.
- `app/share.mjs` `setName`, `POST /api/me`: a name claimed again is taken from the away session that held it, which is asked for a name once more. No two sessions sign as one person.
- `app/share.mjs` `rotate`, `stop`; `DELETE /api/share`: ending a share or replacing its link cannot fail on a disk that will not take the change. The session closes in memory, the saved copy is removed if it cannot be rewritten, and the answer (and `share --stop`) says so.

*What a guest can see*

- `app/share.mjs` `redactBundle`, `redactTranscript`: a transcript's `path` is emptied, a paper draft is its file name only, and `abs` is null. The text scrubber only knows the analysis folder and the home directory; a relative path or another volume is neither.
- `app/share.mjs` `pathless`, `app/server.mjs` `fail`: an error shown to a guest keeps only the file name of any path in it. The script words a failure with the file it could not read, and a transcript's folder is often a participant's name.
- `app/src/md.tsx`: a Markdown image in a comment is drawn as a link. Before, one person's text made every reader's browser fetch an address of the writer's choosing.
- `app/server.mjs` `shareId`, `app/src/api.ts` `frameUrl`: frame addresses carry a short id of the share, so a browser that was in one study's session does not draw its cached screenshot in the next.
- `app/src/app.tsx`: a guest who opens any address other than the shared folder is taken to it.

*Text and types the files cannot hold*

- `app/share.mjs` `wellFormedText`, `cleanName`; `app/server.mjs`; `scripts/ta.py` `validate_op`, `writable_text`, `clean_who`: half of a character (a lone surrogate) is refused in any request body and dropped from names, and the script refuses it too. Before, the script saved the change and then failed to write its row in the log.
- `scripts/ta.py` `TEXT_ARGS`, `validate_op`: a prose or id argument that is not text is refused before anything is saved.
- `scripts/ta.py` `Analysis.code`, `_index_codes`: an id that cannot be a dictionary key no longer breaks every other lookup.

*Checkpoints and restore*

- `scripts/ta.py` `restore_checkpoint`: refuses a checkpoint with no readable `meta.json`; writes every file beside its place (exclusive, synced, with the mode of the file it replaces) before renaming any; an interrupted rename pass says which command finishes it.
- `scripts/ta.py` `take_checkpoint`, `_checkpoint_intact`: "nothing changed since the newest" skips the copy only when the newest still holds every file it recorded.
- `app/server.mjs`: the checkpoint schedule starts knowing nothing rather than assuming the script's starting checkpoint succeeded. `share --json` reports the starting checkpoint or why there is none.

*Staying in step*

- `app/src/store.ts`, `app/src/sync.ts`: a sync that fails is tried again by itself, five times over about three quarters of a minute. Before, the tab stayed stale until the next change by anyone.
- `app/src/store.ts`: a derived event that arrives while a fetch is in the air triggers one more fetch; the host's tab reads `/api/me` again when its stream reopens.
- `scripts/ta.py` `recent_applied`, `app/src/session.ts` `rowKey`, `unseenFromOthers`, `app/src/app.tsx`: recent changes are in the order they took effect, and the notice of someone else's change tells rows apart by id and time. Before, a proposal staged long ago and accepted now was never announced.
- `app/server.mjs` (the hub's `busy`): a read waits while the script's `.apply.lock` exists, so a pass run in a terminal is not read between two of its saves.
- `app/hub.mjs` `ensure`: a derived key the script cannot answer is forgotten instead of being recomputed on every publish.

*The tunnel*

- `app/share.mjs`, `app/server.mjs`: the share records the port it was opened on, and a restarted daemon listens there again, because that is where the tunnel points.
- `scripts/ta.py` `share_start`: an ngrok this command started is stopped if the daemon was never told its pid. `--url` refuses a query, a fragment or a user name.
- `scripts/ta.py` `share_stop`: asks what is shared before stopping it, so a stop whose answer is lost still ends the tunnel, and reports the failure.
- `app/server.mjs` `acceptsGzip`: `gzip;q=0` is honoured.

*From the third call, on the fixes themselves*

- `app/server.mjs` (`POST /api/share`), `app/share.mjs` `rotate`: a new link is made before anything that can fail. The first fix still saved the host's name and the frames setting first, and a disk that refused that write left the old link working.
- `app/share.mjs` `saveRevocation`, `app/server.mjs`, `scripts/ta.py` `share_stop`: when the saved session can be neither rewritten nor removed, the answer says so (`resumable`, with the file), and `share --stop` fails and names the file to delete. Before, it reported the copy as removed.
- `app/src/app.tsx`: a guest's tab whose stream reopens asks who it is again, and starts over if it has woken inside another share (the tunnel's address is the same from one session to the next, so the cookie can be a newer one).
- `app/server.mjs` `announce`: the recorded port stays the tunnel's. A daemon that moves for one run no longer takes the record with it; `share` run again is what moves it.
- `scripts/ta.py` `share_stop`: an answer cut off part way, or a 200 that is not the daemon's, counts as a stop that went unanswered, and the tunnel is ended by the pid read beforehand.
- `scripts/ta.py` `_checkpoint_under_lock`: a checkpoint that cannot be written (a full disk) is reported and the share still starts. `_checkpoint_holds`: a newest checkpoint with a damaged manifest is replaced by a fresh one, where it used to stop the next from being taken.
- `scripts/ta.py` `TEXT_ARGS`, `validate_op`: `context`, `group` and `notes` must be text too, and the whole row is checked for half characters, `by` included.
- `scripts/ta.py` `restore_checkpoint`: a temporary file is tracked for removal only once this run has created it.
- `app/src/store.ts`: a new reason to sync (an event, the stream reopening) has its own five tries; before, a tab that had used them up got none until a sync succeeded.
- `app/src/md.tsx`: a picture inside a link is that link's label, so the link keeps its own address.

Tests added over the three rounds: 9 in `tests/test_ta.py`, 18 in the `app` unit suites, and new cases in five of the daemon suite's tests (the share id, the half character, a name displaced, `has-replies`, paths gone from a guest's bundle and transcript, the restart on the recorded port and the record that `share` moves). The fixes from the third call have not themselves been read by Codex: the three calls were the budget.

**Deferred / not actioned:**

- A transcript view can show one revision's bundle beside another's transcript payload for a moment (page and script, P1 by Codex, P2 by me). Real, and older than this work: the two arrive by separate requests. The script checks every operation against the files, so nothing wrong can be saved. Left for stage 6.
- A guest's session does not expire on the server after 24 hours (P2). Sessions end with the share or a new link (`share --new-link`). Deferred.
- No lock keeps two daemons off one workbench home (P2). Needs two launches inside the same instant with no pidfile; deferred.
- `share --stop` cannot tell a reused process id from the ngrok it started (P2). It only signals a process named ngrok. Deferred.
- `reject` writes two files in sequence, as `apply` always has (P2). A crash between them leaves a row that the next `reject` or `accept` clears. Not changed.
- A share starts even when its starting checkpoint fails (P2). It warns, the JSON says why, and the daemon's first scheduled tick takes one. Not changed further.
- Gestures a guest queued are not cancelled in the page when the session ends (P2). The daemon refuses them. Not changed.
- A snapshot that fails the stamp check after the build is published before its retry (P2). The retry replaces it within the same second. Not changed.
- Inbox writes already admitted are not drained before the last checkpoint (P2). The files keep them; only that one copy can miss a comment. Not changed.
- The meter can count bytes twice for pipelined requests on one connection (P2). It is advisory, and ngrok's dashboard is the authority. Not changed.
- A transcript whose id is `order` would collide with a reserved part name (P2). False positive in practice: transcript ids are generated as `T-NN` by `init` (`scripts/ta.py`, `cmd_init`).
- Route patterns for transcript and code ids are stricter than the script (P2). False positive: the patterns are the same as before this work, and ids are short ASCII kebab-case by the script's own rule.

- From the third call: a read can still fall between two saves of a pass that runs in a terminal for more than two seconds (P2). The wait on `.apply.lock` is bounded, as every wait in the hub is; an unbounded one would freeze five screens behind a lock left by a crashed run. The pass's next save triggers a fresh read, so a mixed view lasts until the pass ends. Narrowed, not closed.
- From the third call: within one `apply`, `mark-reviewed` runs last but is logged in the order it was staged (P3 by me), so Recent changes can show it out of place inside its own batch. Not changed.
- From the third call: two rows for one id inside the same second would share a notice key (P3). It takes an accept, a restore and a second accept within a second. Not changed.

Codex's full final messages are saved at `/tmp/codex-audit-20261207-092111-daemon-report.md`, `/tmp/codex-audit-20261207-092111-client-report.md` and `/tmp/codex-audit-20261207-100848-fixes-report.md` (these three runs).

## Brief (verbatim)

Chat message, 2026-12-07, in a Claude Code session in this repo:

> Ok, we have somewhat of a hard task here. On Monday, I'm planning to share a thematic coding session with 4 other people LIVE using ngrok on the same data.
>
> How can we support this? I'm guessing with our current setup we will just keep racing each other on writes? I can loosely take turn in the meeting, but i dont think it will be clean switches.
>
> Help me come up with an improvement plan to support this new usage scenario. Once we're happy with the approach and plan we will implement with opus

Addendum, chat message, 2026-12-07, after you answered the three questions and commented on F-6 in the viewer:

> ok review and reivse the plan based on my feedback. Note that my ngrok is free plan. Plan out enough details so opus could implement the solution bug free

Addendum, chat message, 2026-12-07, while the revision was being written:

> continue, and start implementing end to end at the end of planning since im going to bed. see you in the morning in 7 hours

Addendum, chat message, 2026-12-07, in the morning, after the report on the night's work:

> do a codex audit first, 3 call budget, use their second most expensive model and not the most expensive one

Addendum, chat message, 2026-12-07, after the audit's report:

> ok how can i test this before the meeting

Addendum, chat message, 2026-12-07, after the steps for the dry run:

> you do it, i'll test the second client on my phone

Addendum, chat message, 2026-12-07, during the dry run:

> did you update the skill file to include instructions for future agent when ask things like 'start a collaboative session with N users: [list of names]' and then it should give me links, ok if just one link and we prompt others to enter their names, good if the agent can start ngrok too, or at least tell me what to do to setup the tunnel


<comment id="c1" status="open" kind="clarify">
  <note by="user" at="2026-12-07T09:34">let them enter their names on first load, so we know who's who</note>
  <note by="agent" at="2026-12-07T10:40">Done, and it is now how the whole entry works (D-9, §4.2 "The name"): one link, a name box before anything loads, and that name signs every row they write (§4.3) and shows in the header roster. Two things I added so the names stay trustworthy with one shared link: a name someone connected already has is refused, and `agent`, `user`, `host` and a few others are reserved. You can resolve this if that covers it.</note>
</comment>
