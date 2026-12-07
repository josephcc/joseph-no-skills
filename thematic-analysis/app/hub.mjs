// One hub per analysis folder: compute the bundle once, tell every open tab what moved, and keep
// the derived payloads (a transcript, a collation, the map) fresh for whoever is looking
// (plans/2026-12-07-shared-session.plan.md §4.4).
//
// It replaces the daemon's old per-tab caches and watchers. Every `ta.py` run goes through `run`,
// the files are compared through `stampOf`, and time through `sleep` / `now`, all injectable, so
// test/hub.test.mjs drives the loop deterministically with fakes.
//
// Reads take no lock (F-14). A run is kept only when no stamped file changed size or mtime while
// Python was reading, so a kept run saw one consistent state; a run that overlapped a write is
// thrown away and tried again rather than reported.
//
// No express here, and nothing from server.mjs.
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { promisify } from 'node:util';
import { gzip as gzipCb } from 'node:zlib';
import { diffManifest, hashInput, splitBundle } from './parts.mjs';
import { redactBundle, redactTranscript } from './share.mjs';

const gzipAsync = promisify(gzipCb);

export const DATA_FILES = ['study.yaml', 'codebook.yaml', 'extracts.jsonl', 'themes.yaml', 'inbox.jsonl', 'memos.md'];
/** How long a derived entry stays on the list after anyone last asked for it. */
export const DERIVED_TTL_MS = 10 * 60_000;
const DERIVED_MAX = 64;
const DERIVED_PARALLEL = 3;
const DERIVED_TRIES = 8;
const BUSY_WAIT_MS = 2000;

export const sha16 = (text) => createHash('sha1').update(text).digest('hex').slice(0, 16);

/** Two stamps are equal when they have the same keys and the same values. */
export function same(a, b) {
  if (a === b) return true;
  if (!a || !b) return false;
  const ka = Object.keys(a);
  if (ka.length !== Object.keys(b).length) return false;
  for (const k of ka) if (!Object.hasOwn(b, k) || a[k] !== b[k]) return false;
  return true;
}

const statKey = (file) => {
  try {
    const s = fs.statSync(file);
    return `${s.mtimeMs}:${s.size}`;
  } catch {
    return '-';
  }
};

/** name -> "<mtimeMs>:<size>" (or "-" when missing): the six data files; `log:<file>` for each
 *  reviews/*-applied.jsonl; `t:<tid>` for each transcript path the last kept bundle named. Lock
 *  files and inbox.jsonl.tmp are not in it, so taking a lock moves nothing. */
export function fsStamp(dir, transcripts = {}) {
  const out = {};
  for (const f of DATA_FILES) out[f] = statKey(path.join(dir, f));
  let logs = [];
  try {
    logs = fs.readdirSync(path.join(dir, 'reviews')).filter((f) => f.endsWith('-applied.jsonl'));
  } catch {
    /* no reviews folder yet */
  }
  for (const f of logs.sort()) out[`log:${f}`] = statKey(path.join(dir, 'reviews', f));
  for (const [tid, p] of Object.entries(transcripts)) out[`t:${tid}`] = p ? statKey(p) : '-';
  return out;
}

const mtimeOf = (v) => {
  const n = Number.parseFloat(String(v ?? '').split(':')[0]);
  return Number.isFinite(n) ? n : null;
};

/** True when an entry present in `s0` differs in `s1` (a transcript the new bundle no longer names
 *  is not a change), or an entry new in `s1` is a file written while the run was going: a new log,
 *  or a transcript whose mtime is at or after `started`. It closes the gap between the run reading
 *  a transcript and the hub first stamping it. */
export function movedSince(s0, s1, started) {
  for (const [k, v] of Object.entries(s0 ?? {})) {
    if (Object.hasOwn(s1 ?? {}, k)) {
      if (s1[k] !== v) return true;
    } else if (!k.startsWith('t:')) return true;
  }
  for (const [k, v] of Object.entries(s1 ?? {})) {
    if (Object.hasOwn(s0 ?? {}, k)) continue;
    if (!k.startsWith('t:')) return true;
    const m = mtimeOf(v);
    if (m !== null && m >= started) return true;
  }
  return false;
}

/** The stamp entries that differ between two stamps, as the page may see them: a data file by its
 *  name, `log` for any applied log, `t:<tid>` for a transcript. Never a path. Sorted. */
export function changedFiles(a, b) {
  const out = new Set();
  const keys = new Set([...Object.keys(a ?? {}), ...Object.keys(b ?? {})]);
  for (const k of keys) {
    if ((a ?? {})[k] === (b ?? {})[k]) continue;
    out.add(k.startsWith('log:') ? 'log' : k);
  }
  return [...out].sort();
}

/** A view of one bundle for one audience: each part's stored JSON text (sent as is by sync, never
 *  stringified twice), its hash (over the value without volatile keys), and the rev over all of
 *  them. `source` is the (redacted) bundle, kept for the lazily built whole-bundle text. */
export function makeView(source, scrub = (t) => t) {
  const parts = splitBundle(source);
  const json = {};
  const manifest = {};
  for (const [name, value] of Object.entries(parts)) {
    const text = scrub(JSON.stringify(value) ?? 'null');
    const hi = hashInput(value);
    json[name] = text;
    manifest[name] = sha16(hi === value ? text : scrub(JSON.stringify(hi)));
  }
  const rev = sha16(
    Object.keys(manifest)
      .sort()
      .map((k) => `${k}:${manifest[k]}`)
      .join('\n'),
  );
  let fullText = null;
  let fullGz = null;
  return {
    rev,
    manifest,
    json,
    full: {
      text: () => (fullText ??= scrub(JSON.stringify(source))),
      gz: () => (fullGz ??= gzipAsync(Buffer.from(fullText ?? (fullText = scrub(JSON.stringify(source))), 'utf8'))),
    },
  };
}

function specOf(key) {
  if (key === 'mermaid') return { kind: 'mermaid', args: ['theme', 'mermaid'], json: false };
  let m = /^transcript:(.+)$/.exec(key);
  if (m) return { kind: 'transcript', args: ['transcript', m[1], '--json'], json: true };
  m = /^collate:(.+)$/.exec(key);
  if (m) return { kind: 'collate', args: ['collate', m[1], '--json'], json: true };
  return null;
}

const packValue = (value, scrub) => {
  const json = scrub(JSON.stringify(value) ?? 'null');
  const hi = hashInput(value);
  const etag = sha16(hi === value ? json : scrub(JSON.stringify(hi)));
  let gz = null;
  return { etag, json, gz: () => (gz ??= gzipAsync(Buffer.from(json, 'utf8'))) };
};

/**
 * createHub({ dir, run, busy, scrub, shareView, log })
 *   run(args, { json }) -> Promise     ta.py, bound to dir
 *   busy()              -> boolean     true while the gesture queue for dir is not empty
 *   scrub(text)         -> text        the guest path scrubber
 *   shareView()         -> { frames } | null   what the share allows guests (null: not shared)
 * Injectable for tests: stampOf(transcripts) -> stamp, sleep(ms), now(), watch (fs watchers on/off),
 * pollMs, debounceMs.
 */
export function createHub({
  dir,
  run,
  busy = () => false,
  scrub = (t) => t,
  shareView = () => null,
  log = () => {},
  stampOf = (transcripts) => fsStamp(dir, transcripts),
  sleep = (ms) => new Promise((r) => setTimeout(r, ms)),
  now = () => Date.now(),
  watch = true,
  pollMs = 3000,
  debounceMs = 120,
}) {
  let transcripts = {}; // tid -> abs path, from the last kept host bundle
  const stamp = () => stampOf(transcripts);

  // ---------- the loop (§4.4, as the plan writes it) ----------
  let gen = 0; // demand: ++ on refresh(), on a notice that finds new files, on a discarded run
  let built = -1; // the value gen had when the run behind `snap` (or the last real failure) started
  let snap = null; // the last published snapshot; kept through failures
  let loop = null;
  let waiters = []; // { want, resolve, reject }
  // The stamp the newest started run was taken at. A watcher or the poll that finds exactly these
  // files does not ask for another run: one already started from them (the coordinator's
  // refinement; without it every gesture paid for a second, useless bundle run).
  let covered = null;
  let runs = 0;

  const wait = (want) =>
    new Promise((resolve, reject) => {
      waiters.push({ want, resolve, reject });
      kick();
    });
  const refresh = () => wait(++gen);
  function current() {
    if (snap && built === gen && same(snap.stamp, stamp())) return Promise.resolve(snap);
    if (built === gen) gen++; // the files moved and nothing pending covers them
    return wait(gen);
  }
  function kick() {
    if (loop) return;
    loop = spin()
      .catch((e) => {
        // a bug in build() or publish(): fail the waiters, do not spin hot
        built = gen;
        settle(gen, null, e);
        log(`hub ${path.basename(dir)}: ${e?.message ?? e}`);
      })
      .finally(() => {
        loop = null;
        if (built < gen) kick();
      });
  }
  async function spin() {
    let discards = 0;
    while (built < gen) {
      for (let t = 0; busy() && t < BUSY_WAIT_MS; t += 25) await sleep(25); // let queued gestures land first
      const g = gen;
      const started = now();
      const s0 = stamp();
      covered = s0;
      let bundle = null;
      let err = null;
      runs++;
      try {
        bundle = await run(['bundle'], { json: true });
      } catch (e) {
        err = e;
      }
      if (!same(stamp(), s0)) {
        // a write landed while Python was reading: it may have seen a mix
        gen++;
        discards++;
        await sleep(Math.min(100 * discards, 1000));
        continue;
      }
      discards = 0;
      built = g;
      if (err) {
        settle(g, null, err);
        continue;
      }
      const prev = snap;
      snap = build(bundle);
      if (movedSince(s0, snap.stamp, started)) gen++;
      publish(prev, snap);
      settle(g, snap, null);
    }
  }
  function settle(g, value, err) {
    const due = waiters.filter((w) => w.want <= g);
    waiters = waiters.filter((w) => w.want > g);
    for (const w of due) (err ? w.reject(err) : w.resolve(value));
  }

  // ---------- snapshots and views ----------
  const shareKey = () => JSON.stringify(shareView() ?? null);
  function build(bundle) {
    if (!bundle || typeof bundle !== 'object' || Array.isArray(bundle)) throw new Error('ta.py bundle did not return an object');
    const tf = bundle.transcript_files && typeof bundle.transcript_files === 'object' ? bundle.transcript_files : {};
    transcripts = Object.fromEntries(Object.entries(tf).map(([tid, f]) => [tid, typeof f?.abs_path === 'string' ? f.abs_path : null]));
    syncWatchers();
    const s = { stamp: stamp(), bundle, views: { host: makeView(bundle) }, guestMemo: null };
    // The guest view is built on first use and again whenever the share's terms change (frames
    // on or off): one bundle, two audiences, different text and hashes.
    Object.defineProperty(s.views, 'guest', { enumerable: true, get: () => guestOf(s) });
    return s;
  }
  function guestOf(s) {
    const key = shareKey();
    if (!s.guestMemo || s.guestMemo.key !== key) {
      const view = shareView() ?? null;
      s.guestMemo = { key, view: makeView(redactBundle(s.bundle, view), scrub) };
    }
    return s.guestMemo.view;
  }
  const viewOf = (s, audience) => (audience === 'guest' ? s.views.guest : s.views.host);

  // ---------- subscribers ----------
  const subs = new Set(); // { audience, send, sid }
  const safeSend = (sub, event, data) => {
    try {
      sub.send(event, data);
    } catch (e) {
      log(`hub ${path.basename(dir)}: a stream write failed: ${e?.message ?? e}`);
    }
  };
  const audiencesOnline = () => new Set([...subs].map((s) => s.audience));
  function subscribe(audience, send, meta = {}) {
    const sub = { audience: audience === 'guest' ? 'guest' : 'host', send, sid: meta.sid ?? null };
    subs.add(sub);
    if (subs.size === 1) startWatching();
    return () => {
      if (subs.delete(sub) && subs.size === 0) stopWatching();
    };
  }
  function broadcast(event, data, audience) {
    for (const s of [...subs]) if (!audience || s.audience === audience) safeSend(s, event, data);
  }
  function online() {
    const out = { host: 0, guest: 0 };
    for (const s of subs) out[s.audience]++;
    return out;
  }

  function publish(prev, next) {
    const files = changedFiles(prev?.stamp, next.stamp);
    const transcriptMoved = files.some((f) => f.startsWith('t:'));
    for (const audience of audiencesOnline()) {
      // What the tabs of this audience were last told: the view of `prev` as it was built then
      // (for guests, the memo, whatever the share's terms are now).
      const before = !prev ? null : audience === 'guest' ? prev.guestMemo?.view ?? prev.views.guest : prev.views.host;
      const after = viewOf(next, audience);
      const changed = diffManifest(before?.manifest ?? {}, after.manifest);
      if (changed.length || transcriptMoved) broadcast('change', { rev: after.rev, changed, files }, audience);
    }
    derivedPass().catch((e) => log(`hub ${path.basename(dir)}: derived pass: ${e?.message ?? e}`));
  }

  /** The share's terms changed (frames on or off): rebuild the guest view of the current snapshot,
   *  tell guest tabs what moved, and re-announce the derived etags. No Python run. */
  function reshare() {
    if (!snap) return;
    const before = snap.guestMemo?.view ?? null;
    const after = snap.views.guest;
    if (before && subs.size) {
      const changed = diffManifest(before.manifest, after.manifest);
      if (changed.length) broadcast('change', { rev: after.rev, changed, files: [] }, 'guest');
    }
    derivedPass().catch((e) => log(`hub ${path.basename(dir)}: derived pass: ${e?.message ?? e}`));
  }

  // ---------- watchers and the poll ----------
  const watchers = new Map(); // key -> { path, w }
  let poll = null;
  let debounce = null;
  function noticed() {
    const s = stamp();
    if (covered && same(s, covered)) return; // a run already started from exactly these files
    covered = s;
    gen++;
    if (subs.size > 0) kick();
  }
  const poke = () => {
    clearTimeout(debounce);
    debounce = setTimeout(noticed, debounceMs);
    debounce.unref?.();
  };
  function syncWatchers() {
    if (!watch || subs.size === 0) return;
    const want = new Map([['dir', dir]]);
    const reviews = path.join(dir, 'reviews');
    if (fs.existsSync(reviews)) want.set('reviews', reviews);
    for (const p of Object.values(transcripts)) if (p && fs.existsSync(p)) want.set(`t:${p}`, p);
    for (const [k, entry] of [...watchers]) {
      if (want.get(k) === entry.path) continue;
      try {
        entry.w.close();
      } catch {
        /* ignore */
      }
      watchers.delete(k);
    }
    for (const [k, p] of want) {
      if (watchers.has(k)) continue;
      try {
        // persistent: false, so a watcher never keeps the process alive on its own
        const w = fs.watch(p, { persistent: false }, poke);
        w.on('error', () => {
          try {
            w.close();
          } catch {
            /* ignore */
          }
          watchers.delete(k);
        });
        watchers.set(k, { path: p, w });
      } catch {
        /* vanished meanwhile; the poll still covers it */
      }
    }
  }
  function startWatching() {
    syncWatchers();
    if (!poll && pollMs > 0) {
      poll = setInterval(noticed, pollMs);
      poll.unref?.();
    }
  }
  function stopWatching() {
    clearInterval(poll);
    poll = null;
    clearTimeout(debounce);
    debounce = null;
    for (const { w } of watchers.values()) {
      try {
        w.close();
      } catch {
        /* ignore */
      }
    }
    watchers.clear();
  }

  // ---------- derived payloads ----------
  const entries = new Map(); // key -> { key, kind, args, json, touched, stamp, host, guest, flight }
  let slots = 0;
  const slotWaiters = [];
  const acquire = async () => {
    while (slots >= DERIVED_PARALLEL) await new Promise((r) => slotWaiters.push(r));
    slots++;
  };
  const release = () => {
    slots--;
    slotWaiters.shift()?.();
  };
  let derivedRuns = 0;

  async function compute(e) {
    for (let attempt = 1; attempt <= DERIVED_TRIES; attempt++) {
      for (let t = 0; busy() && t < BUSY_WAIT_MS; t += 25) await sleep(25);
      await acquire();
      let out;
      let err = null;
      const s0 = stamp();
      try {
        derivedRuns++;
        out = await run(e.args, { json: e.json });
      } catch (x) {
        err = x;
      } finally {
        release();
      }
      if (!same(stamp(), s0)) {
        await sleep(Math.min(150 * attempt, 1000));
        continue;
      }
      if (err) throw err; // a real failure is not kept
      const value = e.kind === 'mermaid' ? { mermaid: String(out ?? '') } : out;
      e.host = packValue(value, (t) => t);
      e.guest = null;
      e.stamp = s0;
      return e;
    }
    throw Object.assign(new Error('busy'), { status: 503, code: 'busy' });
  }
  function ensure(e) {
    if (e.host && same(e.stamp, stamp())) return Promise.resolve(e);
    if (!e.flight) {
      e.flight = compute(e)
        .catch((err) => {
          // A key the script cannot answer (an id that never existed, a code merged away while a
          // tab still showed it) is forgotten, or every publish for the next ten minutes would
          // start Python for it again. `busy` is different: the payload exists, the folder was
          // being written, and the next pass will get it.
          if (err?.code !== 'busy' && entries.get(e.key) === e) entries.delete(e.key);
          throw err;
        })
        .finally(() => (e.flight = null));
    }
    return e.flight;
  }
  function valueFor(e, audience) {
    if (audience !== 'guest') return e.host;
    const key = shareKey();
    if (!e.guest || e.guest.key !== key || e.guest.from !== e.host) {
      const view = shareView() ?? null;
      let value = JSON.parse(e.host.json);
      if (e.kind === 'transcript') value = redactTranscript(value, view);
      e.guest = { key, from: e.host, value: packValue(value, scrub) };
    }
    return e.guest.value;
  }
  function evict() {
    while (entries.size > DERIVED_MAX) {
      let oldest = null;
      for (const e of entries.values()) if (!e.flight && (!oldest || e.touched < oldest.touched)) oldest = e;
      if (!oldest) return;
      entries.delete(oldest.key);
    }
  }
  /** A derived payload for one audience: `{ etag, json, gz() }`. Marks the entry touched; answers
   *  from memory while its stamp holds; otherwise one run per key at a time, callers sharing it. */
  async function derived(key, audience = 'host') {
    const spec = specOf(key);
    if (!spec) throw Object.assign(new Error(`bad derived key ${key}`), { status: 400 });
    let e = entries.get(key);
    if (!e) {
      e = { key, ...spec, touched: now(), stamp: null, host: null, guest: null, flight: null };
      entries.set(key, e);
      evict();
    }
    e.touched = now();
    // The transcripts' stamps come from a kept bundle; make sure there is a current one.
    await current();
    await ensure(e);
    return valueFor(e, audience);
  }
  const fresh = (cutoff, s) => [...entries.values()].filter((e) => e.touched >= cutoff && e.host && same(e.stamp, s));

  let passes = 0;
  /** After every publish: recompute each entry touched in the last ten minutes, then tell each
   *  audience the etag of every entry it holds fresh. Sent even when the map is empty, as long as
   *  someone is subscribed. A pass overtaken by a newer one leaves the telling to it. */
  async function derivedPass() {
    const mine = ++passes;
    const cutoff = now() - DERIVED_TTL_MS;
    const live = [...entries.values()].filter((e) => e.touched >= cutoff);
    await Promise.all(live.map((e) => ensure(e).catch(() => {})));
    if (mine !== passes || subs.size === 0) return;
    const s = stamp();
    const list = fresh(now() - DERIVED_TTL_MS, s);
    for (const audience of audiencesOnline()) {
      const etags = {};
      for (const e of list) {
        try {
          etags[e.key] = valueFor(e, audience).etag;
        } catch {
          /* not listed: the page fetches it again, which is always correct */
        }
      }
      broadcast('derived', { etags }, audience);
    }
  }

  return {
    dir,
    current,
    refresh,
    derived,
    subscribe,
    broadcast,
    online,
    reshare,
    /** The view of a snapshot for an audience ('host' | 'guest'). */
    view: viewOf,
    /** The latest published snapshot, or null; never computes. */
    peek: () => snap,
    /** For tests and the soak: how many bundle / derived runs were started. */
    stats: () => ({ runs, derivedRuns, gen, built, entries: entries.size, subscribers: subs.size, watchers: watchers.size }),
    /** Called by the watcher debounce and the poll; exposed so tests can drive it. */
    noticed,
    close() {
      subs.clear();
      stopWatching();
    },
  };
}
