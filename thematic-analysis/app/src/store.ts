// One place that owns the data: the bundle from ta.py, the pending inbox, and the calls that
// change things. Everything else in the app reads from here, so a gesture and a live reload
// move every view at once.
//
// Two kinds of gesture leave this file. A *thread* (a comment or a reply) is a conversation
// with the agent, so it is staged in the inbox for the agent to answer. Everything else the
// researcher does is a decision, and a decision is carried out at once: the daemon runs the
// same `ta.py` handler `apply` would use, under the same lock, and the applied log records it
// as theirs. The agent's proposals are the other thing in the inbox, and the only thing the
// researcher accepts (by leaving them) or rejects (by undoing them).
//
// The bundle arrives in parts (plans/2026-12-07-shared-session.plan.md §4.4): the page holds each
// part with its hash, a sync asks for the ones whose hash moved, and the event stream says when to
// ask. With five people on one folder through a metered tunnel, that is the difference between
// 40 KB and 1.3 MB per gesture per screen.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  acceptOp, collateUrl, deleteThreadOp, execOp, getDerived, getMe, isGone, isNameRequired, postSync, reportTrouble, setThreadStatus,
  stageOp, transcriptUrl, undoOp, watch,
} from './api';
import type { Applied } from './api';
import type { Bundle, Collate, Op, Person, TranscriptPayload } from './types';
import type { Draft } from './ops';
import { describe, isPending, isThread } from './ops';
import { pendingPatch } from './overlay';
import { afterFailure, derivedNeedsFetch, DERIVED_RETRY_MS, EMPTY_HELD, merge, SYNC_RETRY_MS } from './sync';
import type { Held } from './sync';

/** What the open derived views listen for: the stream opened (anything may have been missed), the
 *  daemon announced the derived payloads' etags, or this tab's own gesture has synced. */
export type LiveEvent = { type: 'open' } | { type: 'own' } | { type: 'derived'; etags: Record<string, string> };
export interface Live {
  on: (fn: (e: LiveEvent) => void) => () => void;
}
function makeLive(): Live & { emit: (e: LiveEvent) => void } {
  const fns = new Set<(e: LiveEvent) => void>();
  return {
    on: (fn) => {
      fns.add(fn);
      return () => {
        fns.delete(fn);
      };
    },
    emit: (e) => {
      for (const fn of [...fns]) fn(e);
    },
  };
}

export interface Workbench {
  bundle: Bundle | null;
  error: string | null;
  pending: Op[];
  inbox: Op[];
  patch: ReturnType<typeof pendingPatch>;
  toast: string | null;
  say: (msg: string | null) => void;
  /** Bring the bundle up to date: one sync at a time; a call during one makes it run once more,
   *  and resolves when that has landed. */
  sync: () => Promise<void>;
  /** For the derived views (`useDerived`): the stream's openings, its `derived` events, and this
   *  tab's own gestures once synced. */
  live: Live;
  /** `lost` while the stream is gone and the daemon does not answer (the host's machine asleep or
   *  offline, the tunnel closed); `ok` again when a stream opens. The page keeps trying meanwhile. */
  contact: 'ok' | 'lost';
  /** Carry out a gesture: a thread is staged for the agent; anything else is applied at once. */
  stage: (d: Draft) => Promise<Applied | null>;
  undo: (id: string) => Promise<void>;
  /** Accept a proposal: carried out now as the researcher's decision, and gone from the inbox.
   *  Resolves to the applied row (with `created` when the proposal made something), `true`
   *  when the script reported nothing, `false` when it was refused. */
  accept: (id: string) => Promise<Applied | boolean>;
  thread: (id: string, status: 'resolved' | 'pending') => Promise<void>;
  deleteThread: (id: string) => Promise<void>;
  reply: (threadId: string, text: string) => Promise<void>;
}

export interface WorkbenchHooks {
  /** The stream opened, the first time or again after a drop: what was said meanwhile was missed. */
  onOpen?: () => void;
  /** The roster changed (`event: people`). */
  onPeople?: (people: Person[]) => void;
  /** The daemon said the share is over (`event: gone`). The stream is closed. */
  onGone?: (reason?: string) => void;
}

/** `dir` null holds everything still: no sync, no stream. The app passes null until it knows who
 *  this tab is, and again once the session has ended, so nothing runs or retries behind a screen
 *  that says so. */
export function useWorkbench(dir: string | null, hooks: WorkbenchHooks = {}): Workbench {
  const [bundle, setBundle] = useState<Bundle | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  // Whether the daemon can be reached: `lost` from the moment the stream is gone and the daemon
  // does not answer, until a stream opens again.
  const [contact, setContact] = useState<'ok' | 'lost'>('ok');
  // Gestures the daemon is carrying out right now. They are drawn as if staged until the file
  // comes back changed, so a card lands where it was dropped without waiting for the round trip.
  const [inflight, setInflight] = useState<Op[]>([]);
  const timer = useRef<number | null>(null);
  const seq = useRef(0);
  // Gestures run one at a time, in the order they were made. A composite gesture (retire a code:
  // recode each extract, then retire) fires several in a row, and the script holds one lock —
  // unqueued they would race for it and half-apply.
  const queue = useRef<Promise<unknown>>(Promise.resolve());
  const hooksRef = useRef(hooks);
  hooksRef.current = hooks;
  const live = useMemo(() => makeLive(), []);

  const say = useCallback((msg: string | null) => {
    setToast(msg);
    if (timer.current) window.clearTimeout(timer.current);
    if (msg) timer.current = window.setTimeout(() => setToast(null), 3200);
  }, []);

  // What this page holds of the bundle, by part and hash. One sync at a time: a gesture's sync and
  // the stream's could otherwise resolve out of order and leave the older bundle on screen (which
  // two overlapping reloads could do before this). A call made during a flight sets `again` and
  // waits for the same promise, which loops until no further call arrived.
  const held = useRef<Held>(EMPTY_HELD);
  const flight = useRef<Promise<void> | null>(null);
  const again = useRef(false);
  // A sync that failed (the tunnel hiccuped, the daemon was busy) is tried again by itself: the
  // `change` that asked for it will not be sent twice, and with nobody editing there may be no
  // other for a long while. A few tries, further apart each time, then it waits for the next
  // event or the stream reopening like everything else.
  const syncFailures = useRef(0);
  const syncRetry = useRef<number | null>(null);
  const syncRetrying = useRef(false);
  const syncRef = useRef<() => Promise<void>>(() => Promise.resolve());

  const sync = useCallback((): Promise<void> => {
    if (!dir) return Promise.resolve();
    // Asked for by anything but the retry timer (an event, the stream reopening, a gesture): a new
    // reason to sync has its own tries, and takes the place of a retry still waiting.
    const retrying = syncRetrying.current;
    syncRetrying.current = false;
    if (!retrying) {
      syncFailures.current = 0;
      if (syncRetry.current !== null) window.clearTimeout(syncRetry.current);
      syncRetry.current = null;
    }
    if (flight.current) {
      again.current = true;
      return flight.current;
    }
    again.current = true;
    const run = (async () => {
      let retry = false;
      try {
        while (again.current) {
          again.current = false;
          let next = merge(held.current, await postSync(dir, held.current.manifest));
          // What we held did not fit what was sent: start over, once.
          if (!next) next = merge(EMPTY_HELD, await postSync(dir, {}));
          if (!next) throw new Error('the daemon sent a bundle that does not fit together');
          held.current = next.held;
          setBundle(next.bundle);
          setError(null);
        }
        syncFailures.current = 0;
      } catch (e) {
        // A 401 or a missing name has already reached the app through api's trouble channel, and
        // ends what this tab can do; anything else is worth another try.
        setError((e as Error).message);
        retry = !isGone(e) && !isNameRequired(e);
      } finally {
        // Cleared in the same step that saw no further call, so a call can never join a flight
        // that has already decided to stop.
        flight.current = null;
      }
      if (retry && syncRetry.current === null && syncFailures.current < SYNC_RETRY_MS.length) {
        syncRetry.current = window.setTimeout(() => {
          syncRetry.current = null;
          syncRetrying.current = true;
          void syncRef.current();
        }, SYNC_RETRY_MS[syncFailures.current++]);
      }
    })();
    flight.current = run;
    return run;
  }, [dir]);
  syncRef.current = sync;

  useEffect(() => {
    void sync();
    return () => {
      // another folder, or the session over: nothing of this one is tried again
      if (syncRetry.current !== null) window.clearTimeout(syncRetry.current);
      syncRetry.current = null;
      syncFailures.current = 0;
    };
  }, [sync]);

  // The event stream. A second tab on the same folder therefore sees this tab's gesture, and an
  // `apply` in the terminal refreshes every open view. The browser reconnects a dropped stream by
  // itself (a lid closed and opened); `open` then syncs and refetches the derived views. A stream it
  // gave up on (an answer that was not a stream) is asked about: a 401 there is the session ending,
  // which api reports to the app; anything else is tried again, more slowly each time.
  useEffect(() => {
    if (!dir) return;
    let stop: (() => void) | null = null;
    let retry: number | null = null;
    let dead = false;
    let delay = 2000;
    const later = () => {
      if (dead || retry !== null) return;
      retry = window.setTimeout(() => {
        retry = null;
        start();
      }, delay);
      delay = Math.min(delay * 2, 30_000);
    };
    const start = () => {
      if (dead) return;
      stop = watch(dir, {
        open: () => {
          delay = 2000;
          setContact('ok');
          void sync();
          live.emit({ type: 'open' });
          hooksRef.current.onOpen?.();
        },
        change: (d) => {
          if (!d.rev || d.rev !== held.current.rev) void sync();
        },
        derived: (d) => live.emit({ type: 'derived', etags: d.etags ?? {} }),
        people: (d) => hooksRef.current.onPeople?.(Array.isArray(d.people) ? d.people : []),
        gone: (d) => {
          stop = null;
          hooksRef.current.onGone?.(d.reason);
          // A guest's app answers by holding everything still (dir null), which ends this effect
          // before the timer fires. Anyone else keeps a stream.
          later();
        },
        closed: () => {
          stop?.();
          stop = null;
          if (dead) return;
          getMe().then(
            (m) => {
              // An unnamed guest may ask who they are, but not for the stream: the daemon forgot the name.
              if (m.role === 'guest' && !m.name) reportTrouble('name-required');
              else later();
            },
            (e: unknown) => {
              if (isGone(e) || isNameRequired(e)) return;
              // No stream, and no answer to "who am I" either: the daemon cannot be reached (the
              // host's machine asleep or offline, the tunnel closed). The page says so while it
              // keeps trying; `open` takes it back.
              setContact('lost');
              later();
            },
          );
        },
      });
    };
    start();
    return () => {
      dead = true;
      stop?.();
      if (retry !== null) window.clearTimeout(retry);
    };
  }, [dir, sync, live]);

  const inbox = bundle?.inbox ?? [];
  const pending = useMemo(() => inbox.filter(isPending), [inbox]);
  const patch = useMemo(() => pendingPatch([...inbox, ...inflight], bundle?.extracts_all ?? []), [inbox, inflight, bundle?.extracts_all]);

  const stage = useCallback(
    async (d: Draft): Promise<Applied | null> => {
      if (!dir) return null;
      if (isThread(d) || d.by === 'agent') {
        try {
          const op = await stageOp(dir, d as unknown as Record<string, unknown>);
          // Show it at once; the sync confirms it from the file. A sync from the stream may have
          // brought it already, and a row drawn twice is two cards with one key.
          setBundle((b) => (b ? { ...b, inbox: b.inbox.some((o) => o.id === op.id) ? b.inbox : [...b.inbox, op] } : b));
          say(`Staged ${op.id}: ${describe(op)}`);
          void sync();
          return op;
        } catch (e) {
          say(`Could not stage that: ${(e as Error).message}`);
          return null;
        }
      }
      const temp: Op = {
        id: `inflight-${++seq.current}`,
        at: '',
        by: 'user',
        view: d.view ?? 'any',
        op: d.op,
        target: d.target ?? null,
        args: d.args ?? {},
        note: d.note ?? null,
        status: 'pending',
      };
      setInflight((l) => [...l, temp]);
      const run = async (): Promise<Applied | null> => {
        try {
          const { applied } = await execOp(dir, d as unknown as Record<string, unknown>);
          // Sync before the placeholder goes, so a card never flickers back to where it was. The
          // daemon answered only after publishing the new state, so this sync sees it.
          await sync();
          setInflight((l) => l.filter((o) => o.id !== temp.id));
          live.emit({ type: 'own' });
          const row = applied[0];
          say(row?.result ? `Applied: ${row.result}` : `Applied: ${describe(temp)}`);
          return row ?? null;
        } catch (e) {
          setInflight((l) => l.filter((o) => o.id !== temp.id));
          // The reason is the script's — a recode that would leave no codes, a definition that
          // moved — and it arrives now, not as a failed row found a pass later. Callers get
          // `null`, and must not announce success on it.
          say(`Could not apply that: ${(e as Error).message}`);
          return null;
        }
      };
      const next = queue.current.then(run, run);
      queue.current = next;
      return next;
    },
    [dir, say, sync, live],
  );

  const undo = useCallback(
    async (id: string) => {
      if (!dir) return;
      try {
        await undoOp(dir, id);
        setBundle((b) => (b ? { ...b, inbox: b.inbox.filter((o) => o.id !== id) } : b));
        void sync();
      } catch (e) {
        say(`Could not undo ${id}: ${(e as Error).message}`);
      }
    },
    [dir, say, sync],
  );

  const accept = useCallback(
    async (id: string): Promise<Applied | boolean> => {
      if (!dir) return false;
      // Accepting is a gesture, so it takes its turn in the same queue as the others.
      const run = async (): Promise<Applied | boolean> => {
        try {
          const { accepted, failed } = await acceptOp(dir, id);
          await sync();
          live.emit({ type: 'own' });
          const why = failed[id];
          if (why) {
            say(`Could not accept ${id}: ${why}`);
            return false;
          }
          const row = accepted[0];
          say(row?.result ? `Accepted ${id}: ${row.result}` : `Accepted ${id}`);
          return row ?? true;
        } catch (e) {
          say(`Could not accept ${id}: ${(e as Error).message}`);
          return false;
        }
      };
      const next = queue.current.then(run, run);
      queue.current = next;
      return next;
    },
    [dir, say, sync, live],
  );

  const thread = useCallback(
    async (id: string, status: 'resolved' | 'pending') => {
      if (!dir) return;
      try {
        const row = await setThreadStatus(dir, id, status);
        setBundle((b) => (b ? { ...b, inbox: b.inbox.map((o) => (o.id === id ? row : o)) } : b));
        void sync();
      } catch (e) {
        say(`Could not update the thread: ${(e as Error).message}`);
      }
    },
    [dir, say, sync],
  );

  // Distinct from resolving: resolve keeps the conversation as part of the record, this
  // throws it away. Sometimes a question turns out not to be worth asking.
  const deleteThread = useCallback(
    async (id: string) => {
      if (!dir) return;
      try {
        const { removed } = await deleteThreadOp(dir, id);
        const gone = new Set(removed);
        setBundle((b) => (b ? { ...b, inbox: b.inbox.filter((o) => !gone.has(o.id)) } : b));
        void sync();
        say(`Discarded the thread${removed.length > 1 ? ` and its ${removed.length - 1} repl${removed.length === 2 ? 'y' : 'ies'}` : ''}.`);
      } catch (e) {
        say(`Could not discard that thread: ${(e as Error).message}`);
      }
    },
    [dir, say, sync],
  );

  const reply = useCallback(
    async (threadId: string, text: string) => {
      await stage({ op: 'reply', target: threadId, args: { text }, view: 'any', by: 'user' });
    },
    [stage],
  );

  return { bundle, error, pending, inbox, patch, toast, say, sync, live, contact, stage, undo, accept, thread, deleteThread, reply };
}

/**
 * A derived payload (a transcript, a collation, the map) for one key, kept current. One fetch at a
 * time per hook, with the same run-again flag as `sync`. It fetches when the key changes (clearing
 * what it showed first), when the stream opens, after this tab's own gesture has synced, and on a
 * `derived` event that lists the key with another etag or not at all. A 304 keeps the payload; a
 * result for a key that is no longer the hook's is dropped.
 *
 * A failed refetch never takes a view away from someone who has it on screen: the payload stays,
 * no error is set, it tries once more after a pause, and then waits for the next trigger. Only a
 * first load, with nothing to show, reports the error.
 */
export function useDerived<T>(live: Live, key: string | null, url: string | null): { payload: T | null; error: string | null } {
  const [state, setState] = useState<{ key: string | null; payload: T | null; error: string | null }>({ key: null, payload: null, error: null });
  const want = useRef({ key, url });
  want.current = { key, url };
  // The etag of the payload held, and for which key. Set only by a 200, so it also says "holding".
  const held = useRef<{ key: string; etag: string | null } | null>(null);
  const flight = useRef<Promise<void> | null>(null);
  const again = useRef(false);
  const retried = useRef(false);
  const retryTimer = useRef<number | null>(null);
  const alive = useRef(true);
  const fetchRef = useRef<(retry?: boolean) => Promise<void>>(() => Promise.resolve());

  const fetchNow = useCallback((retry = false): Promise<void> => {
    if (!retry) {
      // A fresh trigger: it earns its own retry, and makes a pending one moot.
      retried.current = false;
      if (retryTimer.current !== null) {
        window.clearTimeout(retryTimer.current);
        retryTimer.current = null;
      }
    }
    if (flight.current) {
      again.current = true;
      return flight.current;
    }
    again.current = true;
    const run = (async () => {
      // Yield first, so `flight` is set before this can finish: a flight that ended synchronously
      // (no key, an unmounted hook) would otherwise leave a settled promise there for good, and
      // every later trigger would join it and fetch nothing.
      await Promise.resolve();
      try {
        while (again.current && alive.current) {
          again.current = false;
          const { key: k, url: u } = want.current;
          if (!k || !u) break;
          const etag = held.current?.key === k ? held.current.etag : null;
          try {
            const r = await getDerived<T>(u, etag);
            if (want.current.key !== k || !alive.current) continue;
            if (r.status === 200) {
              held.current = { key: k, etag: r.etag };
              setState({ key: k, payload: r.payload, error: null });
            }
          } catch (e) {
            if (want.current.key !== k || !alive.current) continue;
            // The session ended, or the name was lost: the app is about to say so. Nothing retries.
            if (isGone(e) || isNameRequired(e)) break;
            const next = afterFailure(held.current?.key === k, retried.current);
            if (next === 'error') setState({ key: k, payload: null, error: (e as Error).message });
            // A trigger that arrived meanwhile is about to fetch again at once: that is the retry.
            else if (next === 'retry' && !again.current && retryTimer.current === null) {
              retried.current = true;
              retryTimer.current = window.setTimeout(() => {
                retryTimer.current = null;
                void fetchRef.current(true);
              }, DERIVED_RETRY_MS);
            }
          }
        }
      } finally {
        flight.current = null;
      }
    })();
    flight.current = run;
    return run;
  }, []);
  fetchRef.current = fetchNow;

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      if (retryTimer.current !== null) window.clearTimeout(retryTimer.current);
      retryTimer.current = null;
    };
  }, []);

  // A new key: forget what was held and show nothing of the old one while the new one loads.
  useEffect(() => {
    held.current = null;
    retried.current = false;
    if (retryTimer.current !== null) {
      window.clearTimeout(retryTimer.current);
      retryTimer.current = null;
    }
    setState({ key, payload: null, error: null });
    if (key && url) void fetchNow();
  }, [key, url, fetchNow]);

  useEffect(
    () =>
      live.on((ev) => {
        const k = want.current.key;
        if (!k) return;
        // With a fetch in the air the etag held is not the whole story: the answer on its way may be
        // one the daemon has since moved past (a rename, then its undo). Ask once more after it; a
        // payload that is current costs a 304.
        if (ev.type === 'derived' && !flight.current && !derivedNeedsFetch(ev.etags, k, held.current?.key === k ? held.current.etag : null)) return;
        void fetchNow();
      }),
    [live, fetchNow],
  );

  return state.key === key ? { payload: state.payload, error: state.error } : { payload: null, error: null };
}

export function useTranscript(wb: Pick<Workbench, 'live'>, dir: string | null, tid: string | null) {
  const { payload, error } = useDerived<TranscriptPayload>(wb.live, dir && tid ? `transcript:${tid}` : null, dir && tid ? transcriptUrl(dir, tid) : null);
  return { payload, error };
}

export function useCollate(wb: Pick<Workbench, 'live'>, dir: string | null, target: string | null) {
  const { payload, error } = useDerived<Collate>(wb.live, dir && target ? `collate:${target}` : null, dir && target ? collateUrl(dir, target) : null);
  return { collate: payload, error };
}
