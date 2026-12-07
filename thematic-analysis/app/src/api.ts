// Thin client over the workbench daemon. Every call carries the analysis folder, so
// one daemon serves many studies (keyed by ?analysis=<abs>). A guest's page carries the
// literal `shared` instead, which the daemon resolves to the folder the host shared: a guest
// never names a path (plans/2026-12-07-shared-session.plan.md §4.2).
import type { Bundle, Me, Op, Person, Usage } from './types';
import { bareEtag, streamSilent } from './sync';

export const param = (k: string): string | null => new URLSearchParams(window.location.search).get(k);
export const analysisDir = (): string | null => param('analysis');

// ngrok's free plan puts a "You are about to visit" page in front of a browser's first GET to the
// tunnel; a fetch that sends this header skips it (F-13). Harmless on localhost.
const SKIP = { 'ngrok-skip-browser-warning': '1' };

/** A non-2xx answer. `status` 401 means the share session is over; 403 with `code: 'name-required'`
 *  means a guest who has not typed a name (or whose name the daemon forgot). */
export class ApiError extends Error {
  status: number;
  code?: string;
  constructor(message: string, status: number, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

/** The answers that end what this tab can do, from whichever call met them first. */
export type Trouble = 'gone' | 'name-required';
const troubleListeners = new Set<(t: Trouble) => void>();
/** The app listens here once: any 401, from any call, is the session ending; a 403 `name-required`
 *  puts the name box back. Returns the unsubscribe. */
export function onTrouble(fn: (t: Trouble) => void): () => void {
  troubleListeners.add(fn);
  return () => {
    troubleListeners.delete(fn);
  };
}
const emitTrouble = (t: Trouble) => {
  for (const fn of [...troubleListeners]) fn(t);
};
/** For what learns of trouble without an error status: a stream refused, then `/api/me` saying a
 *  guest has no name. */
export const reportTrouble = emitTrouble;

export const isGone = (e: unknown): boolean => e instanceof ApiError && e.status === 401;
export const isNameRequired = (e: unknown): boolean => e instanceof ApiError && e.status === 403 && e.code === 'name-required';

async function failure(r: Response): Promise<ApiError> {
  const body = (await r.json().catch(() => ({}))) as { error?: string; code?: string };
  const err = new ApiError(body.error ?? `${r.status}`, r.status, body.code);
  if (isGone(err)) emitTrouble('gone');
  else if (isNameRequired(err)) emitTrouble('name-required');
  return err;
}

async function get<T>(url: string): Promise<T> {
  const r = await fetch(url, { headers: SKIP });
  if (!r.ok) throw await failure(r);
  return r.json() as Promise<T>;
}

async function send<T>(method: string, url: string, body: unknown): Promise<T> {
  const r = await fetch(url, { method, headers: { ...SKIP, 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!r.ok) throw await failure(r);
  return r.json() as Promise<T>;
}

const q = (dir: string, extra: Record<string, string> = {}) =>
  new URLSearchParams({ analysis: dir, ...extra }).toString();

/** Who this tab is, and the share session as this tab may see it. Asked before anything else. */
export const getMe = () => get<Me>('/api/me');
/** A guest's name, typed in the name box. 400 / 409 carry the sentence to show under the input. */
export const setName = (name: string) => send<Me>('POST', '/api/me', { name });
/** The host's tunnel meter (host only). */
export const getUsage = () => get<Usage>('/api/usage');

/** The answer to a sync: every part's hash, and the value of each part whose hash differs from `have`. */
export interface SyncAnswer {
  rev: string;
  manifest: Record<string, string>;
  parts: Record<string, unknown>;
}
/** Ask for the parts of the bundle this page lacks. A POST, because ngrok's interstitial only
 *  ever applies to GETs. */
export const postSync = (dir: string, have: Record<string, string>) => send<SyncAnswer>('POST', '/api/sync', { analysis: dir, have });

/** The whole bundle in one answer. The page syncs by parts instead; kept for anything older. */
export const loadBundle = (dir: string) => get<Bundle>(`/api/data?${q(dir)}`);

// The derived payloads: separate `ta.py` runs the daemon recomputes for whoever is looking, and
// announces by etag. Keys are the daemon's (`transcript:<tid>`, `collate:<target>`, `mermaid`).
export const transcriptUrl = (dir: string, t: string) => `/api/transcript?${q(dir, { t })}`;
export const collateUrl = (dir: string, target: string) => `/api/collate?${q(dir, { target })}`;
export const mermaidUrl = (dir: string) => `/api/mermaid?${q(dir)}`;

export type Derived<T> = { status: 304 } | { status: 200; etag: string | null; payload: T };
/** A derived payload, conditionally: with the etag this page holds, the daemon answers 304 and no
 *  body when nothing moved. `no-store`, so the browser's own cache never answers in its place. */
export async function getDerived<T>(url: string, etag: string | null): Promise<Derived<T>> {
  const headers: Record<string, string> = { ...SKIP };
  if (etag) headers['If-None-Match'] = `"${etag}"`;
  const r = await fetch(url, { headers, cache: 'no-store' });
  if (r.status === 304) return { status: 304 };
  if (!r.ok) throw await failure(r);
  return { status: 200, etag: bareEtag(r.headers.get('ETag')), payload: (await r.json()) as T };
}

export const loadAudit = (dir: string) =>
  get<{ validate: { errors: string[]; warnings: string[] }; verify: { checked: number; errors: string[]; warnings: string[] } }>(
    `/api/audit?${q(dir)}`,
  );

/** Stage one operation. The browser writes nothing else, ever. */
export const stageOp = (dir: string, op: Omit<Op, 'id' | 'at' | 'status'> | Record<string, unknown>) =>
  send<Op>('POST', '/api/inbox', { analysis: dir, op });
export const undoOp = (dir: string, id: string) => send<{ removed: string[] }>('DELETE', '/api/inbox', { analysis: dir, id });
export type Applied = Op & { result?: string; created?: string };
/** Carry out one of the researcher's gestures at once: the daemon runs `ta.py exec` — the same
 *  handler `apply` uses, under the same lock — and the applied log records it as theirs. */
export const execOp = (dir: string, op: Record<string, unknown>) => send<{ applied: Applied[] }>('POST', '/api/do', { analysis: dir, op });
/** Accept a staged proposal: `ta.py accept` runs it now as the researcher's decision and clears it. */
export const acceptOp = (dir: string, id: string) => send<{ accepted: Applied[]; failed: Record<string, string> }>('POST', '/api/accept', { analysis: dir, id });
/** Discard a whole thread — the root and every reply on it. Resolving keeps it; this does not. */
export const deleteThreadOp = (dir: string, id: string) =>
  send<{ removed: string[] }>('DELETE', '/api/inbox', { analysis: dir, id, withReplies: true });
export const setThreadStatus = (dir: string, id: string, status: 'resolved' | 'pending') =>
  send<Op>('PATCH', '/api/inbox', { analysis: dir, id, status });
/** The host's editor. Never offered on a guest's page: the daemon refuses it, and it is your machine. */
export const openInEditor = (dir: string, t: string, line: number) =>
  send<{ ok: boolean }>('POST', '/api/open', { analysis: dir, t, line });

// A guest's frame addresses are the same for every study (`analysis=shared`, a transcript id, a
// time), and a frame is cached for a week. The share's id in the address keeps a browser that was in
// last week's session from drawing that study's screenshot in this one. The daemon ignores it.
let frameTag: string | null = null;
export const setFrameTag = (v: string | null | undefined): void => {
  frameTag = v || null;
};
export const frameUrl = (dir: string, t: string, at: { file?: string; at?: string }) =>
  `/api/frame?${q(dir, { t, ...(at.file ? { file: at.file } : {}), ...(at.at ? { at: at.at } : {}), ...(frameTag ? { v: frameTag } : {}) })}`;

/** What the daemon says on the event stream (§4.4 "The event stream"). */
export interface StreamHandlers {
  /** The stream opened, the first time or again after a drop: whatever was missed meanwhile is unknown. */
  open: () => void;
  change: (d: { rev: string; changed: string[]; files: string[] }) => void;
  derived: (d: { etags: Record<string, string> }) => void;
  people: (d: { people: Person[] }) => void;
  /** The share stopped, or the link was replaced. The stream is already closed. */
  gone: (d: { reason?: string }) => void;
  /** The browser gave up on the stream (an answer that was not a 200 event stream) and will not
   *  reconnect by itself. A dropped connection is not this: the browser retries that on its own. */
  closed: () => void;
}

/** Whether this daemon's streams say `ka`. Learned from the first one heard and kept for the
 *  life of the page: a stream opened later that never gets as far as its first beat is the very
 *  case the silence rule is for. */
let daemonBeats = false;

/** The event stream. An EventSource cannot send headers: through the tunnel it relies on the
 *  cookie ngrok sets when the guest clicked through its warning page once (F-13).
 *
 *  A stream that goes quiet for longer than the daemon's beats allow is closed and reported as
 *  `closed`, exactly as one the browser gave up on: whoever holds it asks who they are and opens
 *  another. Without that, a tab whose machine slept (or whose tunnel lost one direction) sits on a
 *  connection nothing will arrive on, shows a page that is no longer true, and says nothing. */
export function watch(dir: string, h: StreamHandlers, opts: { silenceMs?: number; checkMs?: number } = {}): () => void {
  const es = new EventSource(`/api/events?${q(dir)}`);
  let heard = Date.now();
  let done = false;
  const finish = () => {
    done = true;
    clearInterval(guard);
    es.close();
  };
  const guard = setInterval(() => {
    if (done || !streamSilent(heard, Date.now(), daemonBeats, opts.silenceMs)) return;
    finish();
    h.closed();
  }, opts.checkMs ?? 5000);
  const on = <T,>(name: string, fn: (d: T) => void, fallback?: T) =>
    es.addEventListener(name, (e) => {
      heard = Date.now();
      let d: T;
      try {
        d = JSON.parse((e as MessageEvent).data) as T;
      } catch {
        if (fallback === undefined) return;
        d = fallback;
      }
      fn(d);
    });
  es.addEventListener('open', () => {
    heard = Date.now();
    h.open();
  });
  es.addEventListener('ka', () => {
    daemonBeats = true;
    heard = Date.now();
  });
  // A change the page cannot read is still a change: an empty rev never matches the one held.
  on('change', h.change, { rev: '', changed: [], files: [] });
  on('derived', h.derived);
  on('people', h.people);
  on<{ reason?: string }>(
    'gone',
    (d) => {
      finish();
      h.gone(d);
    },
    {},
  );
  es.addEventListener('error', () => {
    if (done || es.readyState !== EventSource.CLOSED) return;
    finish();
    h.closed();
  });
  return finish;
}

/** For tests: forget whether the daemon was heard to beat. */
export const forgetBeats = (): void => {
  daemonBeats = false;
};
