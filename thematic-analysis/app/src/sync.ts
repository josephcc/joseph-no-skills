// The page's half of the sync protocol (plans/2026-12-07-shared-session.plan.md §4.4), as pure
// functions: putting the parts the daemon sent beside the parts this page already held, and the
// rules the derived payloads (a transcript, a collation, the map) follow on the event stream.
//
// The page never computes anything here. It swaps a whole part of the script's output for a newer
// one with a different hash, and the moment the pieces do not fit together it asks for everything
// again — so it cannot drift from what `ta.py` wrote.
import { assembleBundle } from '../parts.mjs';
import type { SyncAnswer } from './api';
import type { Bundle } from './types';

/** What the page holds between syncs. */
export interface Held {
  /** The bundle split into parts, each the value the daemon last sent for it. */
  parts: Record<string, unknown>;
  /** Each part's hash: what the next sync sends as `have`. */
  manifest: Record<string, string>;
  rev: string | null;
  /** The bundle assembled from `parts`, so a sync that moved nothing hands back this same object. */
  bundle: Bundle | null;
}

export const EMPTY_HELD: Held = { parts: {}, manifest: {}, rev: null, bundle: null };

const has = (o: Record<string, unknown> | undefined | null, k: string) => !!o && Object.prototype.hasOwnProperty.call(o, k);
const isX = (k: string) => k.startsWith('x:');

/** True when the two part sets hold the very same `x:` parts (the extracts and their order). */
function sameExtractParts(a: Record<string, unknown>, b: Record<string, unknown>): boolean {
  const ax = Object.keys(a).filter(isX);
  const bx = Object.keys(b).filter(isX);
  return ax.length === bx.length && bx.every((k) => has(a, k) && a[k] === b[k]);
}

/**
 * Put a sync answer together with what the page held. For every part the manifest names: the value
 * the daemon sent, else the held one — but only if the held one carries the hash the manifest names.
 * A part in neither, or parts that do not assemble, give null, and the caller asks for everything.
 *
 * A part that did not move keeps its object identity, and so does `extracts_all` when no `x:` part
 * moved, and the whole bundle when nothing moved: the views memoise on those, and a sync that
 * replaced them with equal copies would redraw every view for nothing.
 */
export function merge(held: Held, r: SyncAnswer): { held: Held; bundle: Bundle } | null {
  if (!r || typeof r !== 'object' || !r.manifest || typeof r.manifest !== 'object') return null;
  const parts: Record<string, unknown> = {};
  const names = Object.keys(r.manifest);
  for (const name of names) {
    if (has(r.parts, name)) parts[name] = r.parts[name];
    else if (has(held.parts, name) && held.manifest[name] === r.manifest[name]) parts[name] = held.parts[name];
    else return null;
  }
  const manifest = { ...r.manifest };
  const rev = typeof r.rev === 'string' ? r.rev : null;
  const unchanged =
    held.bundle !== null &&
    names.length === Object.keys(held.parts).length &&
    names.every((n) => has(held.parts, n) && held.parts[n] === parts[n]);
  if (unchanged && held.bundle) return { held: { parts, manifest, rev, bundle: held.bundle }, bundle: held.bundle };
  const assembled = assembleBundle(parts);
  if (!assembled) return null;
  const sameExtracts = held.bundle !== null && sameExtractParts(held.parts, parts);
  const bundle = {
    ...assembled,
    extracts_all: sameExtracts && held.bundle ? held.bundle.extracts_all : assembled.extracts_all,
  } as unknown as Bundle;
  return { held: { parts, manifest, rev, bundle }, bundle };
}

/** An etag as the daemon means it: the 16 hex characters, without quotes or a weak `W/` that a
 *  proxy may have put around them. */
export function bareEtag(v: string | null | undefined): string | null {
  if (v == null) return null;
  const s = String(v).trim().replace(/^W\//i, '');
  const m = /^"(.*)"$/.exec(s);
  const out = m ? m[1] : s;
  return out || null;
}

/** Two etags name the same payload. Nothing equals a missing one. */
export function sameEtag(a: string | null | undefined, b: string | null | undefined): boolean {
  const x = bareEtag(a);
  return x !== null && x === bareEtag(b);
}

/**
 * The rule for an open derived view on a `derived` event (§4.4): a key listed with the etag the page
 * holds needs nothing; a key listed with another etag, or not listed at all, is fetched again. Right
 * whatever the daemon knows about who is looking: an entry it dropped is simply not listed.
 */
export function derivedNeedsFetch(etags: Record<string, string> | null | undefined, key: string, held: string | null): boolean {
  const listed = etags && has(etags, key) ? etags[key] : undefined;
  if (listed == null) return true;
  return !sameEtag(listed, held);
}

/**
 * What a derived view does after a fetch failed (not a 401: the session has ended, and the app shows
 * that). A view already on screen is never taken away: keep it, try once more after a pause, and if
 * that fails too wait for the next trigger (a `derived` event, the stream reopening, this tab's next
 * gesture). Only a first load, with nothing to show, shows the error.
 */
export type AfterFailure = 'error' | 'retry' | 'wait';
export function afterFailure(holding: boolean, retried: boolean): AfterFailure {
  if (!holding) return 'error';
  return retried ? 'wait' : 'retry';
}
/** The pause before that one retry. */
export const DERIVED_RETRY_MS = 1500;

/** The pauses before a bundle sync that failed is tried again by itself: five tries over about
 *  three quarters of a minute. After that it waits for the next event, or the stream reopening. */
export const SYNC_RETRY_MS: readonly number[] = [1500, 3000, 6000, 12_000, 24_000];

/** How long an open event stream may say nothing before the page takes it for dead. The daemon
 *  sends a `ka` event every 20 s, so this is two missed beats and some slack. */
export const STREAM_SILENCE_MS = 50_000;

/** Whether a stream has been quiet for too long. A stream can die without either end being told
 *  (the laptop slept; a tunnel dropped one direction), and an EventSource then waits for ever on
 *  a connection nothing will arrive on. `beats` is whether the daemon has ever been heard to send
 *  `ka` at all: one from before it did says nothing while nothing changes, and is left alone. */
export function streamSilent(heardAt: number, now: number, beats: boolean, limitMs: number = STREAM_SILENCE_MS): boolean {
  return beats && now - heardAt > limitMs;
}
