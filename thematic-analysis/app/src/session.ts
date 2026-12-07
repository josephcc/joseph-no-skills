// The share session on the page, as pure functions (plans/2026-12-07-shared-session.plan.md §4.2,
// §4.3, §4.5): whose change a row is, which rows the bottom-left stack announces, the roster's
// order, the host's tunnel meter as one line, and the name box's own tidying. Nothing here touches
// React or the daemon, so it is tested on its own.
import type { Person, RecentApplied, Usage } from './types';

/** A row of the applied log, named: its id and the moment it took effect. The id alone will not do.
 *  A proposal accepted today keeps the id it was staged under last week, and a restore followed by
 *  a second accept writes one id twice. */
export const rowKey = (r: Pick<RecentApplied, 'id' | 'at'>): string => `${r.id}@${r.at ?? ''}`;

/** A row this person made: signed by a person (not the agent) with this tab's name. A host the
 *  daemon knows no name for has unsigned rows, and those are theirs. */
export function isMine(r: Pick<RecentApplied, 'by' | 'who'>, me: string | null): boolean {
  return r.by !== 'agent' && (r.who ?? null) === (me ?? null);
}

/** Who is looking at a thread: a guest, and by what name. The host is `{ guest: false }`. */
export interface Viewer {
  guest: boolean;
  name: string | null;
}

/** Whether to offer the bin on a thread. The host may discard any. A guest may discard one they
 *  wrote themselves, and only while every reply on it is theirs too: the bin takes the replies with
 *  it, and those are other people's words. Both are the daemon's rules (`not-yours`, `has-replies`). */
export function mayDiscard(
  root: { by?: string; who?: string | null },
  viewer: Viewer,
  replies: readonly { by?: string; who?: string | null }[] = [],
): boolean {
  if (!viewer.guest) return true;
  const theirs = (o: { by?: string; who?: string | null }) => o.by === 'user' && !!viewer.name && o.who === viewer.name;
  return theirs(root) && replies.every(theirs);
}

/** Rows this tab has not been shown, and not this person's own: what someone else just did. `seen`
 *  holds the keys of the list as it last arrived. Rows are told apart by key, not by "a newer id":
 *  the list is in the order things took effect, and an accepted proposal's id is as old as the
 *  day it was staged. */
export function unseenFromOthers(rows: readonly RecentApplied[], seen: ReadonlySet<string>, me: string | null): RecentApplied[] {
  return rows.filter((r) => !seen.has(rowKey(r)) && !isMine(r, me));
}

/** Who a row is by, in words: the name, else the agent, else nobody we can name. */
export function whoSaid(r: Pick<RecentApplied, 'by' | 'who'>): string {
  if (r.who) return r.who;
  return r.by === 'agent' ? 'the agent' : 'someone';
}

/** What a row did, in words. `result` is the script's own sentence, and the only words there are for
 *  an operation the page has never heard of (`restore`). */
export function whatHappened(r: Pick<RecentApplied, 'op' | 'target' | 'result'>): string {
  if (r.result && String(r.result).trim()) return String(r.result);
  return `${r.op}${r.target ? ` ${r.target}` : ''}`;
}

export interface Notice {
  key: string;
  who: string;
  text: string;
  agent: boolean;
}

/** The bottom-left stack shows three at most. A burst of more (an agent's `apply`, a restore) is
 *  the newest two and a line that says how many more, rather than three of thirty with no word of
 *  the rest. Rows come oldest first; so do the notices. */
export function noticesFor(rows: readonly RecentApplied[], max = 3): Notice[] {
  const one = (r: RecentApplied): Notice => ({ key: rowKey(r), who: whoSaid(r), text: whatHappened(r), agent: r.by === 'agent' && !r.who });
  if (rows.length <= max) return rows.map(one);
  const keep = rows.slice(-(max - 1));
  const more = rows.length - keep.length;
  return [
    { key: `more:${rows[0].id}:${rows[rows.length - 1].id}`, who: `${more} more change${more === 1 ? '' : 's'}`, text: 'History → Recent changes lists them', agent: false },
    ...keep.map(one),
  ];
}

/** The roster as the header draws it: the host first, then the guests in the daemon's order. */
export function rosterOrder(people: readonly Person[] | null | undefined): Person[] {
  const list = [...(people ?? [])];
  return [...list.filter((p) => p.role === 'host'), ...list.filter((p) => p.role !== 'host')];
}

/** The host's page shows the roster only on the folder being shared. A guest's `analysis` is always
 *  `shared`, and the host may use that alias too. */
export function isSharedFolder(pageDir: string | null, sharedDir: string | null | undefined): boolean {
  if (!pageDir) return false;
  if (pageDir === 'shared') return true;
  if (!sharedDir) return false;
  const norm = (p: string) => p.replace(/\/+$/, '');
  return norm(pageDir) === norm(sharedDir);
}

const MIB = 1024 * 1024;
const count = (n: number) => Math.round(n).toLocaleString('en-US');
const mb = (bytes: number) => {
  const v = bytes / MIB;
  if (v === 0) return '0';
  return v < 10 ? v.toFixed(1) : count(v);
};

export interface UsageChip {
  text: string;
  /** amber at 70% of either limit, red at 90%. */
  level: 'ok' | 'warn' | 'high';
  title: string;
}

/** The host's tunnel meter as one header chip: `tunnel 1,234 / 20,000 req · 45 / 1,024 MB`. None when
 *  there are no limits to measure against and nothing is shared. */
export function usageChip(u: Usage | null | undefined, sharing: boolean): UsageChip | null {
  if (!u) return null;
  const lim = u.limits ?? null;
  if (!lim && !sharing) return null;
  // Working alone, in a month in which nothing has gone through a tunnel, the chip would be a
  // row of zeros about a feature that is not in use. After a session it stays, as the month's tally.
  if (!sharing && u.requests === 0 && u.bytes === 0) return null;
  const req = lim?.requests != null && lim.requests > 0 ? `${count(u.requests)} / ${count(lim.requests)} req` : `${count(u.requests)} req`;
  const bytes = lim?.bytes != null && lim.bytes > 0 ? `${mb(u.bytes)} / ${mb(lim.bytes)} MB` : `${mb(u.bytes)} MB`;
  const shares = [
    lim?.requests != null && lim.requests > 0 ? u.requests / lim.requests : 0,
    lim?.bytes != null && lim.bytes > 0 ? u.bytes / lim.bytes : 0,
  ];
  const worst = Math.max(...shares);
  return {
    text: `tunnel ${req} · ${bytes}`,
    level: worst >= 0.9 ? 'high' : worst >= 0.7 ? 'warn' : 'ok',
    title:
      `What went through the tunnel in ${u.month}, as this daemon counted it (your own requests are not in it). ` +
      `ngrok's dashboard is the authority: requests ngrok answers itself, such as its warning page, are not counted here.`,
  };
}

/** What the page says while it cannot reach the daemon. A guest reaches it through the host's
 *  machine and a tunnel, and either may be what went; the host's own page reaches it directly. The
 *  page keeps trying by itself either way, and what is on screen may be out of date meanwhile. */
export function lostContactText(guest: boolean): string {
  return guest
    ? "Lost contact with the host's computer. It may be asleep or offline, or the session may have ended. " +
        'This page keeps trying and carries on by itself when it is back; until then what you see may be out of date, and a change you make will not be saved.'
    : 'The workbench daemon is not answering. This page keeps trying and carries on by itself when it is back; ' +
        'until then what you see may be out of date, and a change you make will not be saved.';
}

/** The name box's own tidying before it asks: whitespace collapsed and trimmed. The daemon cleans the
 *  name properly (NFKC, control characters, 1 to 24 code points); this only saves a request on a
 *  name that is all spaces. */
export function typedName(raw: string): string {
  return String(raw ?? '').replace(/\s+/g, ' ').trim();
}
