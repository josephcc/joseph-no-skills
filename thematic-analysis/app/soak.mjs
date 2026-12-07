// Five people at once, on a fixture (plans/2026-12-07-shared-session.plan.md §6).
//
//   node app/soak.mjs [--ops 40] [--keep]
//
// A daemon of its own (port 0, its own pidfile, log and home) on a fresh tests/make_fixture.py
// folder; the host talks to it directly, four guests through app/fake-tunnel.mjs. Each person
// behaves like a page: an event stream, a sync whenever it hears a rev it does not hold, a
// transcript and a collation kept open by etag. Then each fires its operations with no pauses,
// some aimed at the same extract and the same definition.
//
// It passes when every answer is applied or a clean refusal with a reason; `ta.py validate` and
// `ta.py verify` are clean afterwards; the applied log holds exactly the applied operations,
// each with the right `who` and no id twice; every stream ends on its audience's rev; each
// person's copy, assembled from their syncs, equals GET /api/data; and no derived GET (a
// transcript, a collation) was answered with anything but 200 or 304. Exits 1 on any failure.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { performance } from 'node:perf_hooks';
import { startFakeTunnel } from './fake-tunnel.mjs';
import { assembleBundle, hashInput, splitBundle } from './parts.mjs';
import {
  appliedRows,
  daemonEnv,
  makeFixture,
  merge,
  openStream,
  readJsonl,
  request,
  scratch,
  sleep,
  startDaemon,
  ta,
  withoutGenerated,
} from './test/harness.mjs';

const argv = process.argv.slice(2);
const OPS = Number(argv[argv.indexOf('--ops') + 1]) > 0 && argv.includes('--ops') ? Number(argv[argv.indexOf('--ops') + 1]) : 40;
const KEEP = argv.includes('--keep');
const PUBLIC_HOST = 'soak.example.test';
const GUESTS = ['Maya', 'Ravi', 'Ana', 'Kai'];
const HOST = 'Joseph';

const failures = [];
const fail = (msg) => {
  failures.push(msg);
  console.error(`FAIL ${msg}`);
};
const check = (cond, msg) => {
  if (!cond) fail(msg);
  return !!cond;
};

// A small seeded generator, so a failing run can be repeated exactly.
function rng(seed) {
  let s = seed >>> 0;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 2 ** 32;
  };
}
const pct = (xs, p) => {
  if (!xs.length) return 0;
  const s = [...xs].sort((a, b) => a - b);
  return s[Math.min(s.length - 1, Math.floor((p / 100) * s.length))];
};

async function main() {
  const root = scratch('ta-soak-');
  const env = daemonEnv(root);
  const t0 = performance.now();
  let daemon = null;
  let tunnel = null;
  const actors = [];
  try {
    const dir = await makeFixture(path.join(root, 'fx'));
    daemon = await startDaemon(env);
    tunnel = await startFakeTunnel({ to: daemon.port });
    console.log(`soak: daemon on ${daemon.port}, fake tunnel on ${tunnel.port}, fixture ${dir}`);

    const share = await request(daemon.port, { method: 'POST', path: '/api/share', headers: { origin: 'http://localhost' }, body: { analysis: dir, host: HOST } });
    if (share.status !== 200) throw new Error(`could not open the share: ${share.text}`);
    const token = share.json.token;

    // ---------- the five people ----------
    const makeActor = (name, guest, seed) => ({
      name,
      guest,
      random: rng(seed),
      port: guest ? tunnel.port : daemon.port,
      analysis: guest ? 'shared' : dir,
      cookie: null,
      held: { parts: {}, manifest: {}, rev: null, bundle: null },
      flight: null,
      again: false,
      derived: new Map(), // key -> { url, etag, payload, flight, again }
      stream: null,
      applied: [], // { id, op }
      refused: [], // { op, status, error }
      other: { comments: 0, rejected: 0 },
      times: [],
      derivedBad: [],
      texts: [],
      syncs: 0,
    });
    const host = makeActor(HOST, false, 7);
    actors.push(host, ...GUESTS.map((n, i) => makeActor(n, true, 101 + i * 31)));

    const headersOf = (a, extra = {}) =>
      a.guest
        ? { host: PUBLIC_HOST, origin: `http://${PUBLIC_HOST}`, 'accept-encoding': 'gzip', ...(a.cookie ? { cookie: `ta_s=${a.cookie}` } : {}), ...extra }
        : { origin: 'http://localhost', 'accept-encoding': 'gzip', ...extra };
    const call = async (a, opts) => {
      const r = await request(a.port, { ...opts, headers: headersOf(a, opts.headers) });
      if (a.guest) a.texts.push(r.text);
      return r;
    };
    const q = (p, params) => `${p}?${new URLSearchParams(params)}`;

    for (const a of actors.filter((x) => x.guest)) {
      const j = await call(a, { path: `/join/${token}` });
      a.cookie = /ta_s=([^;]+)/.exec([j.headers['set-cookie']].flat()[0] ?? '')?.[1];
      if (j.status !== 302 || !a.cookie) throw new Error(`${a.name} could not join: ${j.status}`);
      const n = await call(a, { method: 'POST', path: '/api/me', body: { name: a.name } });
      if (n.status !== 200) throw new Error(`${a.name} could not take their name: ${n.text}`);
    }

    // ---------- a page's sync: one at a time, a request meanwhile runs it once more ----------
    const sync = (a) => {
      if (a.flight) {
        a.again = true;
        return a.flight;
      }
      a.flight = (async () => {
        do {
          a.again = false;
          a.syncs++;
          const r = await call(a, { method: 'POST', path: '/api/sync', body: { analysis: a.analysis, have: a.held.manifest } });
          if (r.status !== 200) {
            fail(`${a.name}: sync answered ${r.status} ${r.text.slice(0, 200)}`);
            return;
          }
          let next = merge(a.held, r.json, assembleBundle);
          if (!next) {
            const all = await call(a, { method: 'POST', path: '/api/sync', body: { analysis: a.analysis, have: {} } });
            next = merge({ parts: {}, manifest: {} }, all.json, assembleBundle);
          }
          if (!next) {
            fail(`${a.name}: the daemon sent parts that do not fit together`);
            return;
          }
          a.held = next;
        } while (a.again);
      })().finally(() => (a.flight = null));
      return a.flight;
    };
    // a derived view held open: fetch with the etag held; a 304 keeps the payload
    const fetchDerived = (a, key) => {
      const d = a.derived.get(key);
      if (d.flight) {
        d.again = true;
        return d.flight;
      }
      d.flight = (async () => {
        do {
          d.again = false;
          const r = await call(a, { path: d.url, headers: d.etag ? { 'if-none-match': `"${d.etag}"` } : {} });
          if (r.status === 304) continue;
          if (r.status !== 200) {
            a.derivedBad.push(`${key}: ${r.status} ${r.text.slice(0, 120)}`);
            continue;
          }
          d.etag = String(r.headers.etag ?? '').replace(/^W\//, '').replace(/"/g, '') || null;
          d.payload = r.json;
        } while (d.again);
      })().finally(() => (d.flight = null));
      return d.flight;
    };

    for (const a of actors) {
      a.stream = await openStream(a.port, { path: q('/api/events', { analysis: a.analysis }), headers: headersOf(a) });
      if (a.stream.status !== 200) throw new Error(`${a.name}: the event stream answered ${a.stream.status}`);
      a.derived.set('transcript:T-01', { url: q('/api/transcript', { analysis: a.analysis, t: 'T-01' }), etag: null, payload: null, flight: null, again: false });
      a.derived.set('collate:trust', { url: q('/api/collate', { analysis: a.analysis, target: 'trust' }), etag: null, payload: null, flight: null, again: false });
      // what the page does when the stream opens: sync, and fetch its open views
      await sync(a);
      await Promise.all([...a.derived.keys()].map((k) => fetchDerived(a, k)));
      // and what it does on each event
      let seen = 0;
      a.pump = setInterval(() => {
        const evs = a.stream.events.slice(seen);
        seen += evs.length;
        for (const e of evs) {
          if (e.event === 'change' && e.data.rev !== a.held.rev) sync(a);
          if (e.event === 'derived') {
            for (const [key, d] of a.derived) if (e.data.etags[key] !== d.etag) fetchDerived(a, key);
          }
          if (e.event === 'gone') fail(`${a.name}: the stream said gone during the soak`);
        }
      }, 5);
    }

    // ---------- the operations ----------
    const pick = (a, xs) => xs[Math.floor(a.random() * xs.length)];
    const codesOf = (a) => (a.held.bundle?.codes ?? []).filter((c) => c.status !== 'retired' && !c.merged_into).map((c) => c.id);
    const extractsOf = (a) => a.held.bundle?.extracts_all ?? [];
    const inboxOf = (a) => a.held.bundle?.inbox ?? [];
    const recodeArgs = (a, e) => {
      const codes = codesOf(a);
      const has = e.codes ?? [];
      const c = pick(a, codes);
      if (has.includes(c)) return has.length > 1 ? { remove: [c] } : { add: [pick(a, codes.filter((x) => x !== c)) ?? c] };
      return { add: [c] };
    };
    function nextOp(a, i) {
      const xs = extractsOf(a);
      const shared = xs.find((e) => e.id === 'E-0001') ?? xs[0];
      switch (i % 8) {
        case 0: {
          // everyone rewords the same definition, against what their page shows
          const code = (a.held.bundle?.codes ?? []).find((c) => c.id === 'trust');
          return { kind: 'do', op: { op: 'set-field', target: 'trust', args: { field: 'definition', value: `Trust, as ${a.name} put it (${i}).`, old: code?.definition ?? '' } } };
        }
        case 1:
          return { kind: 'do', op: { op: 'set-note', target: shared.id, args: { note: `${a.name} ${i}` } } };
        case 2:
          return { kind: 'do', op: { op: 'recode', target: shared.id, args: recodeArgs(a, shared) } };
        case 3:
          return { kind: 'stage', op: { op: 'comment', target: pick(a, xs).id, args: { text: `${a.name} asks ${i}` } } };
        case 4: {
          const e = pick(a, xs);
          return { kind: 'do', op: { op: 'recode', target: e.id, args: recodeArgs(a, e) } };
        }
        case 5: {
          if (!a.guest) {
            const e = pick(a, xs);
            return { kind: 'stage', op: { op: 'recode', target: e.id, args: { add: [pick(a, codesOf(a))] }, by: 'agent', note: `proposal ${i}` } };
          }
          const proposal = inboxOf(a).find((o) => o.by === 'agent' && o.op !== 'comment' && o.op !== 'reply' && (o.status ?? 'pending') === 'pending');
          if (proposal) return a.random() < 0.5 ? { kind: 'accept', id: proposal.id } : { kind: 'reject', id: proposal.id };
          const thread = inboxOf(a).find((o) => o.op === 'comment');
          if (thread) return { kind: 'stage', op: { op: 'reply', target: thread.id, args: { text: `${a.name} replies ${i}` } } };
          return { kind: 'stage', op: { op: 'comment', target: shared.id, args: { text: `${a.name} ${i}` } } };
        }
        case 6:
          return { kind: 'do', op: { op: 'set-kind', target: pick(a, xs).id, args: { kind: pick(a, ['said', 'did', 'intent']) } } };
        default: {
          const thread = inboxOf(a).find((o) => o.op === 'comment');
          if (thread) return { kind: 'resolve', id: thread.id, status: thread.status === 'resolved' ? 'pending' : 'resolved' };
          return { kind: 'do', op: { op: 'set-note', target: pick(a, xs).id, args: { note: `${a.name} again ${i}` } } };
        }
      }
    }
    const cleanRefusal = (r) => r.status >= 400 && r.status !== 503 && typeof r.json?.error === 'string' && r.json.error.trim() && !/Traceback/.test(r.json.error);

    async function act(a, i) {
      const step = nextOp(a, i);
      const t = performance.now();
      let r;
      if (step.kind === 'do') r = await call(a, { method: 'POST', path: '/api/do', body: { analysis: a.analysis, op: step.op } });
      else if (step.kind === 'stage') r = await call(a, { method: 'POST', path: '/api/inbox', body: { analysis: a.analysis, op: step.op } });
      else if (step.kind === 'accept') r = await call(a, { method: 'POST', path: '/api/accept', body: { analysis: a.analysis, id: step.id } });
      else if (step.kind === 'reject') r = await call(a, { method: 'DELETE', path: '/api/inbox', body: { analysis: a.analysis, id: step.id } });
      else r = await call(a, { method: 'PATCH', path: '/api/inbox', body: { analysis: a.analysis, id: step.id, status: step.status } });
      a.times.push(performance.now() - t);
      const label = step.op ? `${step.kind} ${step.op.op} ${step.op.target}` : `${step.kind} ${step.id}`;
      if (r.status === 200) {
        if (step.kind === 'do') for (const row of r.json.applied ?? []) a.applied.push({ id: row.id, op: row.op, who: row.who });
        else if (step.kind === 'accept') {
          for (const row of r.json.accepted ?? []) a.applied.push({ id: row.id, op: row.op, who: row.who });
          for (const [id, why] of Object.entries(r.json.failed ?? {})) a.refused.push({ label: `accept ${id}`, status: 200, error: why });
        } else if (step.kind === 'reject') a.other.rejected++;
        else a.other.comments++;
      } else if (cleanRefusal(r)) {
        a.refused.push({ label, status: r.status, error: r.json.error });
      } else {
        fail(`${a.name}: ${label} answered ${r.status} ${r.text.slice(0, 300)}`);
      }
      await sync(a); // as the page does after its own gesture
    }

    console.log(`soak: ${actors.length} people, ${OPS} operations each, no pauses`);
    const tStart = performance.now();
    await Promise.all(
      actors.map(async (a) => {
        for (let i = 0; i < OPS; i++) await act(a, i);
      }),
    );
    const tOps = performance.now() - tStart;

    // ---------- quiet: no new events for 1.5 s, and nothing in flight ----------
    let last = -1;
    for (let i = 0; i < 200; i++) {
      const n = actors.reduce((s, a) => s + a.stream.events.length, 0);
      const busy = actors.some((a) => a.flight || [...a.derived.values()].some((d) => d.flight));
      if (n === last && !busy) break;
      last = n;
      await sleep(1500);
    }

    // ---------- the checks ----------
    for (const a of actors) {
      clearInterval(a.pump);
      await sync(a);
    }
    const data = {
      host: await call(host, { path: q('/api/data', { analysis: dir }) }),
      guest: await call(actors[1], { path: q('/api/data', { analysis: 'shared' }) }),
    };
    const finalRev = {};
    for (const a of actors) {
      const aud = a.guest ? 'guest' : 'host';
      // part by part, under the rule the hashes use: a top-level `generated` inside a part (cooccur's
      // timestamp) is not data, and a page rightly keeps the copy it already held
      const want = splitBundle(withoutGenerated(data[aud].json));
      const have = splitBundle(a.held.bundle ?? {});
      const names = [...new Set([...Object.keys(want), ...Object.keys(have)])];
      const differ = names.filter((n) => !deepEqual(hashInput(have[n]), hashInput(want[n])));
      check(differ.length === 0, `${a.name}: the copy assembled from syncs differs from GET /api/data in ${differ.join(', ')}`);
      const lastChange = a.stream.events.filter((e) => e.event === 'change').at(-1);
      finalRev[aud] ??= a.held.rev;
      check(a.held.rev === finalRev[aud], `${a.name}: ends on rev ${a.held.rev}, others of the same audience on ${finalRev[aud]}`);
      check(lastChange?.data.rev === a.held.rev, `${a.name}: the stream's last change says ${lastChange?.data.rev}, the sync ${a.held.rev}`);
      check(a.derivedBad.length === 0, `${a.name}: derived GETs answered badly: ${a.derivedBad.join('; ')}`);
      check(!a.stream.ended, `${a.name}: the event stream ended`);
    }

    const logged = appliedRows(dir);
    const ids = logged.map((o) => o.id);
    check(new Set(ids).size === ids.length, `an id appears twice in the applied log: ${ids.filter((x, i) => ids.indexOf(x) !== i)}`);
    const answered = actors.flatMap((a) => a.applied.map((x) => ({ ...x, by: a.name })));
    const answeredIds = answered.map((x) => x.id);
    check(new Set(answeredIds).size === answeredIds.length, 'two answers carried the same applied id');
    check(
      JSON.stringify([...ids].sort()) === JSON.stringify([...answeredIds].sort()),
      `the applied log (${ids.length}) is not exactly the applied answers (${answeredIds.length})`,
    );
    const byId = new Map(logged.map((o) => [o.id, o]));
    for (const x of answered) {
      const row = byId.get(x.id);
      check(row?.who === x.by, `${x.id} (${x.op}) is signed ${row?.who}, but ${x.by} did it`);
      check(row?.by === 'user', `${x.id} is by ${row?.by}`);
    }
    const rejected = fs.existsSync(path.join(dir, 'reviews'))
      ? fs
          .readdirSync(path.join(dir, 'reviews'))
          .filter((f) => f.endsWith('-rejected.jsonl'))
          .flatMap((f) => readJsonl(path.join(dir, 'reviews', f)))
      : [];
    const everyId = [...ids, ...rejected.map((o) => o.id), ...readJsonl(path.join(dir, 'inbox.jsonl')).map((o) => o.id)];
    check(new Set(everyId).size === everyId.length, `an operation id was handed out twice across the inbox and the logs`);

    const validate = JSON.parse(await ta(dir, ['validate', '--json'], env).catch((e) => e.stdout || '{}'));
    const verify = JSON.parse(await ta(dir, ['verify', '--json'], env).catch((e) => e.stdout || '{}'));
    check(Array.isArray(validate.errors) && validate.errors.length === 0, `ta.py validate: ${JSON.stringify(validate.errors ?? validate)}`);
    check(Array.isArray(verify.errors) && verify.errors.length === 0, `ta.py verify: ${JSON.stringify(verify.errors ?? verify)}`);

    const secrets = [os.homedir(), dir, root];
    for (const a of actors.filter((x) => x.guest)) {
      for (const t of [...a.texts, a.stream.raw]) {
        const leak = secrets.find((s) => t.includes(s));
        if (leak) {
          fail(`${a.name} received a path (${leak}): ${t.slice(0, 200)}`);
          break;
        }
      }
    }

    const usage = (await request(daemon.port, { path: '/api/usage' })).json;

    // ---------- the summary ----------
    const all = actors.flatMap((a) => a.times);
    console.log('');
    console.log('person    applied  refused  staged/resolved  rejected  syncs  p50 ms  p95 ms');
    for (const a of actors) {
      console.log(
        `${a.name.padEnd(9)} ${String(a.applied.length).padStart(7)}  ${String(a.refused.length).padStart(7)}  ${String(a.other.comments).padStart(15)}  ${String(a.other.rejected).padStart(8)}  ${String(a.syncs).padStart(5)}  ${pct(a.times, 50).toFixed(0).padStart(6)}  ${pct(a.times, 95).toFixed(0).padStart(6)}`,
      );
    }
    const reasons = new Map();
    const reasonOf = (e) => e.replace(/op-\d+/g, 'op-N').replace(/'[^']*'/g, '…').split(/\. |; /)[0].slice(0, 80);
    for (const a of actors) for (const r of a.refused) reasons.set(reasonOf(r.error), (reasons.get(reasonOf(r.error)) ?? 0) + 1);
    if (reasons.size) {
      console.log('\nrefusals, by reason:');
      for (const [k, v] of [...reasons].sort((x, y) => y[1] - x[1])) console.log(`  ${String(v).padStart(3)}  ${k}`);
    }
    console.log(`\ngestures: ${all.length} in ${(tOps / 1000).toFixed(1)} s; p50 ${pct(all, 50).toFixed(0)} ms, p95 ${pct(all, 95).toFixed(0)} ms, max ${Math.max(...all).toFixed(0)} ms`);
    console.log(`applied log: ${ids.length} rows; rejected log: ${rejected.length}; final rev host ${finalRev.host}, guest ${finalRev.guest}`);
    console.log(`through the (fake) tunnel, as the meter counted: ${usage.requests} requests, ${(usage.bytes / 1024).toFixed(0)} KB`);
    console.log(`derived GETs answered other than 200/304: ${actors.reduce((s, a) => s + a.derivedBad.length, 0)}`);
    console.log(`total ${((performance.now() - t0) / 1000).toFixed(1)} s`);
  } catch (e) {
    fail(`the soak could not run: ${e?.stack ?? e}`);
  } finally {
    for (const a of actors) {
      clearInterval(a.pump);
      a.stream?.close();
    }
    await tunnel?.close();
    await daemon?.stop();
    if (KEEP || failures.length) console.log(`kept ${root} (daemon log: ${env.TA_WORKBENCH_LOG})`);
    else fs.rmSync(root, { recursive: true, force: true });
  }
  if (failures.length) {
    console.error(`\nsoak FAILED: ${failures.length} problem(s)`);
    process.exit(1);
  }
  console.log('\nsoak passed');
}

function deepEqual(a, b) {
  if (a === b) return true;
  if (typeof a !== typeof b || a === null || b === null || typeof a !== 'object') return false;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  const ka = Object.keys(a);
  if (ka.length !== Object.keys(b).length) return false;
  return ka.every((k) => Object.hasOwn(b, k) && deepEqual(a[k], b[k]));
}

main();
