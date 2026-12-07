// The hub's loop, views, publish and derived payloads, with a fake `run`, a fake stamp and a
// virtual clock (plans/2026-12-07-shared-session.plan.md §4.4, §6).
import { describe, expect, it } from 'vitest';
import { changedFiles, createHub, movedSince, same } from '../hub.mjs';
import { makeScrubber } from '../share.mjs';

const tick = () => new Promise((r) => setImmediate(r));
const flush = async (n = 20) => {
  for (let i = 0; i < n; i++) await tick();
};
async function until(cond, what = 'condition') {
  for (let i = 0; i < 20000 && !cond(); i++) await tick();
  if (!cond()) throw new Error(`timed out waiting for ${what}`);
}

const bundle = (n, over = {}) => ({
  root: '/x/analysis',
  codes: [{ id: 'trust', n }],
  cooccur: { generated: `2026-12-07T10:00:0${n % 10}`, pairs: [] },
  transcript_files: { 'T-01': { abs_path: '/x/p1/transcript.md', frames_dir: '/x/p1/video-snapshots' } },
  extracts_all: [{ id: 'E-0001', transcript: 'T-01', codes: ['trust'] }],
  generated: `g${n}`,
  ...over,
});
const transcriptPayload = (n, over = {}) => ({
  transcript: { id: 'T-01', abs_path: '/x/p1/transcript.md' },
  frames: { dir: '/x/p1/video-snapshots', frames: [{ file: '00-00-01.jpg' }] },
  n,
  generated: `t${n}`,
  ...over,
});

function harness({ busy = () => false, onRun = null, frames = true } = {}) {
  let clock = 1_000_000;
  const files = { 'study.yaml': '1:1', 'codebook.yaml': '1:1', 'extracts.jsonl': '1:1' };
  const calls = []; // every run, in order: { args, resolve, reject }
  const run = (args) =>
    new Promise((resolve, reject) => {
      const call = { args, resolve, reject };
      calls.push(call);
      onRun?.(call, files);
    });
  const sleep = (ms) => {
    clock += ms;
    return tick();
  };
  const events = [];
  const hub = createHub({
    dir: '/x/analysis',
    run,
    busy: () => busy(clock),
    scrub: makeScrubber({ dir: '/x/analysis', home: '/x' }),
    shareView: () => ({ frames }),
    stampOf: () => ({ ...files }),
    sleep,
    now: () => clock,
    watch: false,
    pollMs: 0,
  });
  const listen = (audience) => hub.subscribe(audience, (event, data) => events.push({ audience, event, data }));
  const of = (kind) => calls.filter((c) => c.args[0] === kind);
  return {
    hub,
    calls,
    files,
    events,
    listen,
    of,
    advance: (ms) => (clock += ms),
    get clock() {
      return clock;
    },
  };
}

// The first snapshot, built from bundle(1).
async function primed(h, b = bundle(1)) {
  const p = h.hub.current();
  await until(() => h.of('bundle').length === 1, 'the first run');
  h.of('bundle')[0].resolve(b);
  return p;
}

describe('stamps', () => {
  it('same() compares keys and values', () => {
    expect(same({ a: '1' }, { a: '1' })).toBe(true);
    expect(same({ a: '1' }, { a: '2' })).toBe(false);
    expect(same({ a: '1' }, { a: '1', b: '-' })).toBe(false);
    expect(same(null, { a: '1' })).toBe(false);
  });
  it('movedSince: a changed entry, or a transcript new in s1 written after the run started', () => {
    expect(movedSince({ a: '1:1' }, { a: '1:1' }, 5)).toBe(false);
    expect(movedSince({ a: '1:1' }, { a: '2:1' }, 5)).toBe(true);
    expect(movedSince({ a: '1:1', 't:T-01': '1:1' }, { a: '1:1' }, 5)).toBe(false); // the new bundle no longer names it
    expect(movedSince({ a: '1:1' }, { a: '1:1', 't:T-02': '4:10' }, 5)).toBe(false); // written before the run
    expect(movedSince({ a: '1:1' }, { a: '1:1', 't:T-02': '5:10' }, 5)).toBe(true); // at or after
    expect(movedSince({ a: '1:1' }, { a: '1:1', 'log:x-applied.jsonl': '1:1' }, 5)).toBe(true);
  });
  it('changedFiles names files, never paths', () => {
    expect(changedFiles({ 'extracts.jsonl': '1:1', 'log:2026-12-07-applied.jsonl': '1:1', 't:T-01': '1:1' }, { 'extracts.jsonl': '2:2', 'log:2026-12-07-applied.jsonl': '2:2', 'log:2026-12-08-applied.jsonl': '1:1', 't:T-01': '1:1' })).toEqual(['extracts.jsonl', 'log']);
  });
});

describe('the loop', () => {
  it('ten current() calls at once start one run', async () => {
    const h = harness();
    const ps = Array.from({ length: 10 }, () => h.hub.current());
    await until(() => h.calls.length === 1);
    await flush();
    expect(h.calls.length).toBe(1);
    h.calls[0].resolve(bundle(1));
    const snaps = await Promise.all(ps);
    expect(new Set(snaps).size).toBe(1);
    // nothing moved: an eleventh answers from memory
    expect(await h.hub.current()).toBe(snaps[0]);
    expect(h.calls.length).toBe(1);
  });

  it('refresh() during a run resolves with the next run, not the one in flight', async () => {
    const h = harness();
    const p1 = h.hub.current();
    await until(() => h.calls.length === 1);
    const p2 = h.hub.refresh();
    h.calls[0].resolve(bundle(1));
    const s1 = await p1;
    expect(s1.bundle.codes[0].n).toBe(1);
    await until(() => h.calls.length === 2, 'the second run');
    let settled = false;
    p2.then(() => (settled = true));
    await flush();
    expect(settled).toBe(false);
    h.calls[1].resolve(bundle(2));
    const s2 = await p2;
    expect(s2).not.toBe(s1);
    expect(s2.bundle.codes[0].n).toBe(2);
  });

  it('a stamp that moves during a run discards it, and waiters get the run after', async () => {
    const h = harness();
    const p = h.hub.current();
    await until(() => h.calls.length === 1);
    h.files['extracts.jsonl'] = '2:2'; // a write landed while Python was reading
    h.calls[0].resolve(bundle(1));
    await until(() => h.calls.length === 2, 'the retry');
    h.calls[1].resolve(bundle(2));
    const s = await p;
    expect(s.bundle.codes[0].n).toBe(2);
    expect(h.hub.peek()).toBe(s);
  });

  it('a failing run on a quiet stamp rejects its waiters and keeps the previous snapshot; the next change recovers', async () => {
    const h = harness();
    const s1 = await primed(h);
    h.files['codebook.yaml'] = '2:2';
    const p = h.hub.current();
    await until(() => h.calls.length === 2);
    h.calls[1].reject(new Error('codebook.yaml will not parse'));
    await expect(p).rejects.toThrow('will not parse');
    expect(h.hub.peek()).toBe(s1);
    await flush();
    expect(h.calls.length).toBe(2); // no hot spin after a real failure
    h.files['codebook.yaml'] = '3:3';
    const p3 = h.hub.current();
    await until(() => h.calls.length === 3);
    h.calls[2].resolve(bundle(3));
    expect((await p3).bundle.codes[0].n).toBe(3);
  });

  it('busy() delays a run, for at most 2 s', async () => {
    const h = harness({ busy: (t) => t < 1_000_500 });
    h.hub.current();
    await until(() => h.calls.length === 1);
    expect(h.clock).toBe(1_000_500);

    const stuck = harness({ busy: () => true });
    stuck.hub.current();
    await until(() => stuck.calls.length === 1);
    expect(stuck.clock).toBe(1_002_000);
  });

  it('a refresh() followed by a watcher notice with an unchanged stamp is exactly one run', async () => {
    const h = harness();
    await primed(h);
    h.listen('host');
    h.files['extracts.jsonl'] = '2:2'; // the gesture's write
    const p = h.hub.refresh();
    await until(() => h.calls.length === 2);
    h.hub.noticed(); // the watcher's debounce, ~120 ms after the write: the run already covers it
    await flush();
    h.calls[1].resolve(bundle(2));
    await p;
    await flush();
    expect(h.of('bundle').length).toBe(2);
    expect(h.hub.stats().runs).toBe(2);
    // the 3 s poll on unchanged files costs nothing either
    h.hub.noticed();
    await flush();
    expect(h.of('bundle').length).toBe(2);
    // and a notice that does find new files starts one
    h.files['themes.yaml'] = '9:9';
    h.hub.noticed();
    await until(() => h.of('bundle').length === 3, 'the noticed run');
    h.calls[2].resolve(bundle(3));
    await flush();
    expect(h.hub.peek().bundle.codes[0].n).toBe(3);
  });

  it('with nobody subscribed, a notice runs nothing; the next current() computes', async () => {
    const h = harness();
    await primed(h);
    h.files['extracts.jsonl'] = '2:2';
    h.hub.noticed();
    await flush();
    expect(h.calls.length).toBe(1);
    const p = h.hub.current();
    await until(() => h.calls.length === 2);
    h.calls[1].resolve(bundle(2));
    expect((await p).bundle.codes[0].n).toBe(2);
  });
});

describe('views and publish', () => {
  it('the guest view is redacted and scrubbed; the host view is the bundle as it came', async () => {
    const h = harness();
    const s = await primed(h);
    const host = s.views.host;
    const guest = s.views.guest;
    expect(JSON.parse(host.json.root)).toBe('/x/analysis');
    expect(JSON.parse(guest.json.root)).toBe('');
    expect(JSON.parse(guest.json.transcript_files)).toEqual({ 'T-01': { abs_path: null, frames_dir: 'frames' } });
    for (const text of Object.values(guest.json)) expect(text).not.toContain('/x/');
    expect(guest.rev).not.toBe(host.rev);
    expect(Object.keys(guest.manifest).sort()).toEqual(Object.keys(host.manifest).sort());
    expect(JSON.parse(await host.full.text())).toEqual(s.bundle);
  });

  it('publish sends change only to an audience whose rev moved, with exactly the parts that differ', async () => {
    const h = harness();
    await primed(h);
    h.listen('host');
    h.listen('guest');
    const changes = () => h.events.filter((e) => e.event === 'change');

    // only the host can see this one: guests see root as ""; cooccur's timestamp moves nothing
    h.files['study.yaml'] = '2:2';
    let p = h.hub.refresh();
    await until(() => h.calls.length === 2);
    h.calls[1].resolve(bundle(2, { codes: [{ id: 'trust', n: 1 }], root: '/x/moved' }));
    await p;
    await flush();
    expect(changes()).toEqual([{ audience: 'host', event: 'change', data: { rev: h.hub.peek().views.host.rev, changed: ['root'], files: ['study.yaml'] } }]);

    // a recode both see: codes and one x: part
    h.events.length = 0;
    h.files['extracts.jsonl'] = '2:2';
    p = h.hub.refresh();
    await until(() => h.calls.length === 3);
    h.calls[2].resolve(bundle(3, { root: '/x/moved', extracts_all: [{ id: 'E-0001', transcript: 'T-01', codes: ['trust', 'control'] }] }));
    const s3 = await p;
    await flush();
    expect(changes()).toEqual([
      { audience: 'host', event: 'change', data: { rev: s3.views.host.rev, changed: ['codes', 'x:T-01'], files: ['extracts.jsonl'] } },
      { audience: 'guest', event: 'change', data: { rev: s3.views.guest.rev, changed: ['codes', 'x:T-01'], files: ['extracts.jsonl'] } },
    ]);
    // a derived event went to both after each publish, even with nothing to list
    expect(h.events.filter((e) => e.event === 'derived').map((e) => [e.audience, e.data])).toEqual([
      ['host', { etags: {} }],
      ['guest', { etags: {} }],
    ]);

    // nothing moved at all: no change event
    h.events.length = 0;
    p = h.hub.refresh();
    await until(() => h.calls.length === 4);
    h.calls[3].resolve(bundle(3, { root: '/x/moved', extracts_all: [{ id: 'E-0001', transcript: 'T-01', codes: ['trust', 'control'] }] }));
    await p;
    await flush();
    expect(changes()).toEqual([]);
  });

  it('online() counts open streams, and unsubscribing removes them', async () => {
    const h = harness();
    const a = h.listen('host');
    const b = h.listen('guest');
    const c = h.listen('guest');
    expect(h.hub.online()).toEqual({ host: 1, guest: 2 });
    b();
    c();
    c(); // twice is harmless
    expect(h.hub.online()).toEqual({ host: 1, guest: 0 });
    a();
    expect(h.hub.stats().subscribers).toBe(0);
  });
});

describe('derived payloads', () => {
  it('computed once for five callers, recomputed after a publish, listed in derived, dropped ten minutes after its last touch', async () => {
    const h = harness();
    await primed(h);
    h.listen('host');
    h.listen('guest');
    const ds = Array.from({ length: 5 }, () => h.hub.derived('transcript:T-01', 'host'));
    await until(() => h.of('transcript').length === 1, 'the transcript run');
    await flush();
    expect(h.of('transcript').length).toBe(1);
    expect(h.of('transcript')[0].args).toEqual(['transcript', 'T-01', '--json']);
    h.of('transcript')[0].resolve(transcriptPayload(1));
    const vals = await Promise.all(ds);
    expect(new Set(vals.map((v) => v.etag)).size).toBe(1);
    const hostTag = vals[0].etag;

    // the guest's copy: no path, frames as "frames", its own etag; no second run
    const g = await h.hub.derived('transcript:T-01', 'guest');
    expect(h.of('transcript').length).toBe(1);
    expect(JSON.parse(g.json)).toMatchObject({ transcript: { abs_path: null }, frames: { dir: 'frames' } });
    expect(g.json).not.toContain('/x/');
    expect(g.etag).not.toBe(hostTag);

    // a publish: the entry is recomputed and announced with its new etag, per audience
    h.events.length = 0;
    h.files['extracts.jsonl'] = '2:2';
    const p = h.hub.refresh();
    await until(() => h.of('bundle').length === 2);
    h.of('bundle')[1].resolve(bundle(2));
    await p;
    await until(() => h.of('transcript').length === 2, 'the recompute');
    h.of('transcript')[1].resolve(transcriptPayload(2));
    await until(() => h.events.some((e) => e.event === 'derived'), 'the derived event');
    await flush();
    const host2 = await h.hub.derived('transcript:T-01', 'host');
    const guest2 = await h.hub.derived('transcript:T-01', 'guest');
    expect(h.of('transcript').length).toBe(2);
    expect(host2.etag).not.toBe(hostTag);
    expect(h.events.filter((e) => e.event === 'derived').map((e) => [e.audience, e.data])).toEqual([
      ['host', { etags: { 'transcript:T-01': host2.etag } }],
      ['guest', { etags: { 'transcript:T-01': guest2.etag } }],
    ]);

    // ten minutes untouched: not recomputed, not listed
    h.events.length = 0;
    h.advance(10 * 60_000 + 1);
    h.files['extracts.jsonl'] = '3:3';
    const q = h.hub.refresh();
    await until(() => h.of('bundle').length === 3);
    h.of('bundle')[2].resolve(bundle(3));
    await q;
    await until(() => h.events.some((e) => e.event === 'derived'), 'the derived event');
    await flush();
    expect(h.of('transcript').length).toBe(2);
    expect(h.events.filter((e) => e.event === 'derived').map((e) => e.data)).toEqual([{ etags: {} }, { etags: {} }]);
  });

  it('the etag ignores a top-level `generated`', async () => {
    const h = harness();
    await primed(h);
    const a = h.hub.derived('collate:trust', 'host');
    await until(() => h.of('collate').length === 1);
    h.of('collate')[0].resolve({ target: 'trust', rows: [1], generated: 'a' });
    const v1 = await a;
    h.files['inbox.jsonl'] = '2:2';
    const b = h.hub.derived('collate:trust', 'host');
    await until(() => h.of('bundle').length === 2);
    h.of('bundle')[1].resolve(bundle(1));
    await until(() => h.of('collate').length === 2);
    h.of('collate')[1].resolve({ target: 'trust', rows: [1], generated: 'b' });
    const v2 = await b;
    expect(v2.etag).toBe(v1.etag);
    expect(v2.json).not.toBe(v1.json);
  });

  it('the map is wrapped as { mermaid }', async () => {
    const h = harness();
    await primed(h);
    const p = h.hub.derived('mermaid', 'host');
    await until(() => h.of('theme').length === 1);
    expect(h.of('theme')[0].args).toEqual(['theme', 'mermaid']);
    h.of('theme')[0].resolve('graph TD\n');
    expect(JSON.parse((await p).json)).toEqual({ mermaid: 'graph TD\n' });
  });

  it('waits while gestures are queued (at most 2 s) before each try', async () => {
    let gate = 0;
    const h = harness({ busy: (t) => t < gate });
    await primed(h);
    gate = h.clock + 300;
    const p = h.hub.derived('transcript:T-01', 'host');
    await until(() => h.of('transcript').length === 1);
    expect(h.clock).toBeGreaterThanOrEqual(gate);
    h.of('transcript')[0].resolve(transcriptPayload(1));
    await p;
  });

  it('a stamp that keeps moving: eight tries with backoff, then 503 busy; a real failure is not kept', async () => {
    const h = harness({
      onRun: (call, files) => {
        if (call.args[0] === 'transcript') {
          files['extracts.jsonl'] = `${Math.random()}:1`; // someone is always writing
          setImmediate(() => call.resolve(transcriptPayload(1)));
        }
      },
    });
    await primed(h);
    const t0 = h.clock;
    await expect(h.hub.derived('transcript:T-01', 'host')).rejects.toMatchObject({ status: 503, code: 'busy' });
    expect(h.of('transcript').length).toBe(8);
    // backoff 150 ms x attempt, capped at 1 s
    expect(h.clock - t0).toBe(150 + 300 + 450 + 600 + 750 + 900 + 1000 + 1000);

    const quiet = harness();
    await primed(quiet);
    const f = quiet.hub.derived('transcript:T-99', 'host');
    await until(() => quiet.of('transcript').length === 1);
    quiet.of('transcript')[0].reject(new Error('no transcript T-99'));
    await expect(f).rejects.toThrow('no transcript T-99');
    const again = quiet.hub.derived('transcript:T-99', 'host');
    await until(() => quiet.of('transcript').length === 2, 'a fresh try, not a kept failure');
    quiet.of('transcript')[1].resolve(transcriptPayload(1));
    await again;
  });

  it('a key the script cannot answer is forgotten: later publishes do not start Python for it again', async () => {
    const h = harness();
    await primed(h);
    h.listen('host');
    const good = h.hub.derived('transcript:T-01', 'host');
    await until(() => h.of('transcript').length === 1);
    h.of('transcript')[0].resolve(transcriptPayload(1));
    await good;
    // a tab still showing a transcript that was removed
    const gone = h.hub.derived('transcript:T-99', 'host');
    await until(() => h.of('transcript').length === 2);
    h.of('transcript')[1].reject(new Error('no transcript T-99'));
    await expect(gone).rejects.toThrow('no transcript T-99');

    // a publish: the good key is recomputed, the failed one is not asked for again
    h.files['extracts.jsonl'] = '2:2';
    const p = h.hub.refresh();
    await until(() => h.of('bundle').length === 2);
    h.of('bundle')[1].resolve(bundle(2));
    await p;
    await until(() => h.of('transcript').length === 3, 'the recompute of the good key');
    h.of('transcript')[2].resolve(transcriptPayload(2));
    await until(() => h.events.some((e) => e.event === 'derived'), 'the derived event');
    await flush();
    expect(h.of('transcript').map((c) => c.args[1])).toEqual(['T-01', 'T-99', 'T-01']);
    expect(Object.keys(h.events.find((e) => e.event === 'derived').data.etags)).toEqual(['transcript:T-01']);
  });

  it('a bad key is refused', async () => {
    const h = harness();
    await expect(h.hub.derived('../etc', 'host')).rejects.toMatchObject({ status: 400 });
  });
});
