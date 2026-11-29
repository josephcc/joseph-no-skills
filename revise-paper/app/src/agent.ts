// What the embedded agent sees of the review, as pure functions: the state
// snapshot that rides with every prompt (and that `get_state` returns), and the
// system-prompt addition for a thread started in the browser. Nothing here
// touches React or the daemon, so it is testable and the same text reaches
// terminal Claude through the plugin hook.
import type { ConfigOption } from 'webmcp-connector';

import type { State, Thread } from './types';

export const REVISE = 'python3 ~/.claude/skills/revise-paper/scripts/revise.py -d';
/** Share of a round's proposals that may reopen a settled decision. Mirrors RECONSIDER_RATE in revise.py. */
export const RECONSIDER_RATE = 0.08;

export const PAGE_TOOLS = ['get_state', 'list_threads', 'open_group'] as const;

/**
 * A `?daemon=` pin is honoured only for a loopback WebSocket: a crafted link
 * must not point the page's state and chat at a remote socket.
 */
export function loopbackDaemonUrl(value: string | null | undefined): string | undefined {
  if (!value) return undefined;
  try {
    const u = new URL(value);
    const host = u.hostname.replace(/^\[|\]$/g, '');
    if (
      (u.protocol === 'ws:' || u.protocol === 'wss:') &&
      (host === '127.0.0.1' || host === 'localhost' || host === '::1') &&
      !u.username &&
      !u.password
    )
      return `${u.protocol}//${u.host}`;
  } catch {
    /* not a URL */
  }
  return undefined;
}

/** One line of plain text: no control characters, bounded. */
export function plainName(value: unknown, max = 120): string {
  const s = String(value ?? '')
    .replace(/[\u0000-\u001f\u007f]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  return s.length > max ? `${s.slice(0, max - 1)}…` : s;
}

export interface ThreadRow {
  id: string;
  group: string;
  kind: string;
  title: string;
  by: string;
  text: string;
  resolved: boolean;
  replies: { by: string; text: string }[];
}

/** The open comment threads, flattened for the agent: what it has to answer. */
export function threadRows(state: State | null, titles: Record<string, string>, kinds: Record<string, string>): ThreadRow[] {
  if (!state) return [];
  const rows: ThreadRow[] = [];
  for (const [gid, g] of Object.entries(state.groups)) {
    for (const t of (g as { threads?: Thread[] }).threads ?? []) {
      rows.push({
        id: t.id,
        group: gid,
        kind: kinds[gid] ?? g.kind,
        title: titles[gid] ?? '',
        by: t.by,
        text: t.text,
        resolved: t.resolved,
        replies: t.replies.map((r) => ({ by: r.by, text: r.text })),
      });
    }
  }
  // Open ones first, so the thing waiting on the agent reads first.
  return rows.sort((a, b) => Number(a.resolved) - Number(b.resolved) || a.id.localeCompare(b.id));
}

export interface ReviewSnapshot {
  review: string;
  title: string;
  budget: number | null;
  words_now: number | null;
  projected: number | null;
  /** The projection (every decision written) minus the limit, as the meter shows it; null without a limit. */
  over_by: number | null;
  counts: State['counts'];
  open_threads: number;
  selected: string | null;
  page_tools: readonly string[];
}

export function snapshot(dir: string, state: State | null, selected: string | null): ReviewSnapshot {
  const words = state?.words_now ?? null;
  const projected = state?.projected ?? null;
  const budget = state?.budget ?? null;
  // The same gap the meter shows: where the author's decisions leave the paper.
  const basis = projected ?? words;
  return {
    review: dir,
    title: plainName(state?.title ?? '', 80),
    budget,
    words_now: words,
    projected,
    over_by: basis != null && budget != null ? basis - budget : null,
    counts: state?.counts ?? { applied: { total: 0, unreviewed: 0, kept: 0, reverted: 0, hidden: 0 }, proposed: { total: 0, undecided: 0, accepted: 0, rejected: 0 } },
    open_threads: threadRows(state, {}, {}).filter((t) => !t.resolved).length,
    selected,
    page_tools: PAGE_TOOLS,
  };
}

/** The one-paragraph state that rides along with every prompt. */
export function formatContext(s: ReviewSnapshot): string {
  // A review without a limit says nothing about one.
  let words = '';
  if (s.words_now != null) {
    words = `${s.words_now} words now, ${s.projected ?? '?'} with the author's decisions`;
    if (s.budget != null && s.over_by != null)
      words += `, against a limit of ${s.budget} — ${s.over_by > 0 ? `${s.over_by} over` : `${-s.over_by} under`}`;
    words += '.';
  }
  return [
    `Review ${s.review}${s.title ? ` (${s.title})` : ''}.`,
    words,
    `Made changes: ${s.counts.applied.total} (${s.counts.applied.unreviewed} unreviewed, ${s.counts.applied.kept} kept, ${s.counts.applied.reverted} reverted).`,
    `Proposals: ${s.counts.proposed.total} (${s.counts.proposed.undecided} undecided, ${s.counts.proposed.accepted} accepted, ${s.counts.proposed.rejected} rejected).`,
    `${s.open_threads} open comment thread(s) waiting on you.`,
    s.selected ? `The author is looking at ${s.selected}.` : 'Nothing is selected.',
  ]
    .filter(Boolean)
    .join(' ');
}

export function summaryFor(dir: string): string {
  return `Reviewing a revision of a LaTeX paper, change by change; review folder ${dir}.`;
}

/**
 * Appended to Claude Code's own system prompt for a thread started in the
 * browser. It has to say the revise protocol out loud: a proposal is revised
 * by replacing it, after it is rejected (and the rejection written, if it was
 * accepted), so the paper goes back to what it said before the new wording
 * arrives as its own decision.
 */
export function instructionsFor(dir: string): string {
  const t = `${REVISE} ${dir}`;
  return [
    'You are helping the author review a revision of a LaTeX paper — a trim to a word limit, an R&R, a copyedit pass, the response letter — inside the page they are reading it in.',
    'First, unless this thread already loaded it, load the `revise-paper` skill with the Skill tool and follow it.',
    `Every data command is \`${t} <command>\`; write it out in full each time.`,
    'The author decides. You make changes and propose more; they keep, revert, accept, reject, or replace your wording with their own.',
    '',
    `BEFORE you propose anything, read \`${t} history --chain --only revert,reject\`. That is every change they overruled, with their reason where they gave one. Proposing again what they already turned down is the main way this wastes their time — and their reasons generalise, so treat them as rules for the whole pass, not notes about one sentence.`,
    `propose REFUSES to change text they restored or kept before, and to add text they refused to add. If you genuinely should ask again, set "reconsider": true with a "why" saying what CHANGED since — not why you still like the change. No more than ${Math.round(RECONSIDER_RATE * 100)}% of what the round proposes may be a reconsider — counted across the whole round, not one call — so a small pass carries none and a pass over the whole paper carries more. Spend them on the strongest few. The viewer shows these as "Asked again", with their own earlier reason beside them.`,
    '',
    'When they leave a comment on a decision, that is a thread waiting on you:',
    `1. \`${t} threads\` — read what they asked for.`,
    `2. Revise a proposal by REPLACING it: \`${t} decide <gid> reject --by agent --note "replaced at the author's request"\`; if it had been accepted, \`${t} apply\` so the paper goes back to what it said; then \`${t} propose --json <file>\` with "replaces": "<gid>" on the new proposal. The old one closes and its thread moves to the new one. Never rewrite accepted text in place, and never amend your own proposal: amend is the author's wording. To redo a change already made, propose over its span.`,
    `3. \`${t} reply <thread-id> --text "..." --resolve\` — tell them what you did, naming the new proposal id.`,
    '',
    `Before you report what a pass changed, run \`${t} reconcile --base <rev>\`: the review's records are derived, and git is what actually changed.`,
    'Never write a file of the paper yourself. revise.py apply is the only thing that writes the paper and the documents beside it.',
  ].join('\n');
}

/**
 * Which agent setting is the model.
 *
 * The ACP adapter reports its settings as `configOptions` — permission mode,
 * model, effort level — and the author wants to see and change the model
 * without leaving the page. Matching on the id alone is too brittle across
 * adapters, so fall back to the name, and insist on a setting that is
 * actually a choice between values: a boolean "model" is not a picker.
 */
export function modelOption(options: ConfigOption[] | undefined | null): ConfigOption | null {
  if (!options?.length) return null;
  const usable = (o: ConfigOption) => o.type === 'select' && !!o.options?.length;
  return (
    options.find((o) => usable(o) && o.id.toLowerCase() === 'model') ??
    options.find((o) => usable(o) && /\bmodel\b/i.test(o.id)) ??
    options.find((o) => usable(o) && /\bmodel\b/i.test(o.name)) ??
    null
  );
}

/** The current model's display name, or the raw value when the agent offers no name for it. */
export function modelLabel(option: ConfigOption | null): string {
  if (!option) return '';
  const v = String(option.currentValue ?? '');
  return option.options?.find((o) => o.value === v)?.name ?? v;
}
