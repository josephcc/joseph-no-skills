**Status:** draft, for your review
**Date:** 2026-12-16
**Branch:** steps branch from `main`; they meet on `workflow/sync`, which is never pushed without asking
**Inputs:** [the design](../../../docs/design.md)
**Scope:** sync between devices, as 5 steps in 3 lanes, for the workflow skill to build

# Round "sync": the notes sync between devices

This plan cuts sync into steps that sessions can build in parallel. Answer the questions, comment on
anything, and tell me when it's ready; nothing runs until you say go. The graph file beside it,
`graph.toml`, is what the run reads, and it matches the tables below.

## 1. This round's decisions

Steps name these in `design`, beside the design doc's own.

<decision id="SD1" title="Last write wins per field, not per note" status="proposed" date="2026-12-16">
Two devices editing one note keep both edits when they touched different fields.
<rationale>The design leaves conflicts open (D4); this is the smallest rule that loses no typing.</rationale>
</decision>

<open-question id="Q-offline" title="How long may a device stay offline?" status="open">
A device offline longer than this pulls a full copy instead of the changes since it left.
<options select="single">
  <option id="d7">7 days: the server keeps a week of changes.</option>
  <option id="d30">30 days: more storage on the server, fewer full pulls.</option>
</options>
</open-question>

## 2. The steps

Every step's tests are named with its id and a colon (`test('S1: ...')`) and selected by it, and every
step also passes `pnpm check`. Each step writes `docs/steps/<id>.md` for the steps after it.

### The contracts

| Step | What it builds | Design | Needs | Done when |
|---|---|---|---|---|
| **C0** Contracts for sync | In `packages/contracts`, each with a fake: `sync.push {changes}`, `sync.pull {since}`, the `Change` type (note id, field, value, device, time), and the `unavailable` answer for a server that isn't there yet. | D1, D2 | — | Unit tests for each call and its fake; the app builds against the fakes. |

### Push (lane `push`)

| Step | What it builds | Design | Needs | Done when |
|---|---|---|---|---|
| **S1** Push local changes | A queue of local edits, kept across restarts, sent with `sync.push` when online and retried with backoff. | D3 | C0 | An edit made offline reaches the fake server once it's back; the queue survives a restart. |
| **M1** Sync end to end | Push and pull together on two simulated devices, with the sign-in from K1. | D3, SD1 | S1, S2, K1 | End-to-end: an edit on one device appears on the other; two edits to different fields of one note both survive. |

### Pull (lane `pull`)

| Step | What it builds | Design | Needs | Done when |
|---|---|---|---|---|
| **S2** Pull and merge | `sync.pull` on start and every minute; merges by SD1; a full pull after the offline limit. | D3, D4, SD1 | C0 | Merging two edits of one note keeps both fields; a device past the limit gets a full copy. |

### Your part (lane `auth`)

| Step | What it builds | Design | Needs | Done when |
|---|---|---|---|---|
| **K1** Sign in to the test account (waits for you) | A small harness to sign in with your test account and watch the token; then you run it. | D2 | C0 | Its checks pass, then you sign in and report whether the token refreshed. |

## 3. The graph

```mermaid
graph LR
  C0 --> S1 --> M1
  C0 --> S2 --> M1
  C0 --> K1 --> M1
```

Three lanes start once C0 is in, so 3 sessions are enough. Every chain is three steps: C0, then S1,
S2 or K1, then M1. K1 waits for you once it's built; it starts with the others so your part overlaps
their work.

## 4. For every step

- Build to the design's decisions and the ones above. Where they say nothing, ask (an open choice)
  rather than pick.
- Tests run on the lane's own ports and data (`PORT_BASE`, `APP_DATA_DIR`).
- Don't change `packages/contracts` outside C0 and M1: say what you need in your handoff note.

## 5. Not in this round

Sharing notes between accounts, and end-to-end encryption.

## Brief (verbatim)

> (The user's request, word for word, with where and when it was given. Later instructions go below
> it as dated addenda; nothing above is ever edited.)
