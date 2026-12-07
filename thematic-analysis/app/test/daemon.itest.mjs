// A real daemon on a fixture folder, its own port, pidfile, log and home; requests made with
// node:http so Host and the forwarding headers can be set freely
// (plans/2026-12-07-shared-session.plan.md §6).
//
//   node --test app/test/daemon.itest.mjs
//
// The tests run in order and share one daemon (and restart it once, to see the share resume).
// Every guest response body and every guest event stream is kept, and the last test checks that
// none of them carries the home directory or the fixture's real path.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { after, before, describe, it } from 'node:test';
import { assembleBundle, diffManifest } from '../parts.mjs';
import {
  LOCAL,
  SERVER,
  appliedRows,
  daemonEnv,
  makeFixture,
  openStream,
  readJsonl,
  request,
  run,
  scratch,
  sleep,
  startDaemon,
  ta,
  tunnelHeaders,
  withoutGenerated,
} from './harness.mjs';

const T = { timeout: 90_000 };
const root = scratch('ta-itest-');
const env = daemonEnv(root, { TA_WORKBENCH_CHECKPOINT_MS: '1500' });
let dir;
let daemon;
let port;
let token;
let sidA; // Maya, joined over https
let sidB; // the second guest, joined over http
let nonLocal = 0; // every tunnel-shaped request this file made: the meter must count exactly these
const guestTexts = []; // every body and stream a non-host received
const streams = [];

// a tunnel-shaped request (counted, and its body kept for the leak check)
async function g(opts, { cookie, origin = true, proto = 'https' } = {}) {
  nonLocal++;
  const r = await request(port, { ...opts, headers: { 'accept-encoding': 'gzip', ...tunnelHeaders({ cookie, origin, proto }), ...(opts.headers ?? {}) } });
  guestTexts.push(r.text);
  return r;
}
async function gStream(p, cookie) {
  nonLocal++;
  const s = await openStream(port, { path: p, headers: tunnelHeaders({ cookie, origin: false }) });
  s.guest = true;
  streams.push(s);
  return s;
}
// the host: a local request, with the page's own Origin
const h = (opts) => request(port, { ...opts, headers: { ...LOCAL, ...(opts.headers ?? {}) } });
async function hStream(p) {
  const s = await openStream(port, { path: p, headers: {} });
  streams.push(s);
  return s;
}
const q = (p, params) => `${p}?${new URLSearchParams(params)}`;
const cookieFrom = (r) => {
  const c = [r.headers['set-cookie'] ?? []].flat().find((x) => x.startsWith('ta_s='));
  return c ? /^ta_s=([^;]+)/.exec(c)[1] : null;
};
const inbox = () => readJsonl(path.join(dir, 'inbox.jsonl'));
const stage = async (op) => {
  const r = await h({ method: 'POST', path: '/api/inbox', body: { analysis: dir, op } });
  assert.equal(r.status, 200, r.text);
  return r.json;
};
const extractIds = async () => (await h({ path: q('/api/data', { analysis: dir }) })).json.extracts_all.map((e) => e.id);

before(async () => {
  const fx = path.join(root, 'fx');
  dir = await makeFixture(fx);
  // a frame grid beside the first transcript, so /api/frame has something to serve
  const frames = path.join(fx, 'p1', 'video-snapshots');
  fs.mkdirSync(frames);
  fs.writeFileSync(path.join(frames, '00-00-10.jpg'), Buffer.from([0xff, 0xd8, 0xff, 0xd9]));
  daemon = await startDaemon(env);
  port = daemon.port;
});

after(async () => {
  for (const s of streams) s.close();
  await daemon?.stop();
  if (process.env.TA_KEEP) console.log(`kept ${root}`);
  else fs.rmSync(root, { recursive: true, force: true });
});

describe('the daemon, shared', { concurrency: false }, () => {
  it('without a share: a tunnel-shaped request is 403; local requests work as today', T, async () => {
    for (const p of ['/api/me', q('/api/data', { analysis: dir }), '/', '/join/whatever-it-is']) {
      const r = await g({ path: p });
      if (p.startsWith('/join/')) {
        // an old link after a share stopped says so, rather than "cross-origin blocked"
        assert.equal(r.status, 401, p);
      } else {
        assert.equal(r.status, 403, p);
        assert.deepEqual(r.json, { error: 'cross-origin blocked' });
      }
    }
    // Host: localhost but a forwarding header: not the host
    const fwd = await request(port, { path: '/api/status', headers: { 'x-forwarded-for': '203.0.113.9' } });
    nonLocal++;
    guestTexts.push(fwd.text);
    assert.equal(fwd.status, 403);
    // a page on another site, through the host's own browser
    assert.equal((await request(port, { path: '/api/status', headers: { origin: 'https://evil.example' } })).status, 403);

    const status = await h({ path: '/api/status' });
    assert.equal(status.status, 200);
    assert.equal(status.json.running, true);
    const data = await h({ path: q('/api/data', { analysis: dir }) });
    assert.equal(data.status, 200);
    assert.equal(data.json.root, dir);
    assert.equal(data.json.extracts_all.length, 7);
    assert.equal((await h({ method: 'POST', path: '/api/register', body: { analysis: dir } })).json.analysis, dir);
    const me = await h({ path: '/api/me' });
    assert.deepEqual(me.json.share, { active: false, dir: null, link: null, frames: false, people: [] });
    assert.equal(me.json.role, 'host');
    assert.equal((await h({ path: q('/api/data', { analysis: '/etc' }) })).status, 400);
    const page = await h({ path: '/' });
    assert.equal(page.status, 200);
    assert.match(page.headers['content-type'], /text\/html/);
    assert.equal(page.headers['cache-control'], 'no-cache');
    assert.equal((await h({ method: 'POST', path: '/api/me', body: { name: 'Joseph' } })).status, 400);
  });

  it('share: one folder at a time; a wrong link is 401; the link mints an HttpOnly Lax cookie, Secure only over https', T, async () => {
    const r = await h({ method: 'POST', path: '/api/share', body: { analysis: dir, host: 'Joseph' } });
    assert.equal(r.status, 200, r.text);
    assert.equal(r.json.active, true);
    assert.equal(r.json.dir, dir);
    assert.equal(r.json.host, 'Joseph');
    assert.match(r.json.token, /^[0-9a-f]{32}$/);
    assert.equal(r.json.link, null);
    assert.deepEqual(r.json.people, [{ name: 'Joseph', role: 'host', online: false }]);
    assert.ok(r.json.usage && r.json.usage.limits);
    token = r.json.token;
    const again = await h({ method: 'POST', path: '/api/share', body: { analysis: dir } });
    assert.equal(again.json.token, token, 'sharing the same folder again is idempotent');
    const other = await makeFixture(path.join(root, 'fx2'));
    const conflict = await h({ method: 'POST', path: '/api/share', body: { analysis: other } });
    assert.equal(conflict.status, 409);
    const patched = await h({ method: 'PATCH', path: '/api/share', body: { url: 'https://share.example.test/' } });
    assert.equal(patched.json.link, `https://share.example.test/join/${token}`);
    assert.equal((await h({ path: '/api/share' })).json.link, patched.json.link);

    const wrong = await g({ path: `/join/${'0'.repeat(32)}` });
    assert.equal(wrong.status, 401);
    assert.match(wrong.text, /not valid any more/);
    assert.equal(cookieFrom(wrong), null);
    assert.equal((await g({ path: `/join/${token.slice(1)}` })).status, 401);

    const joined = await g({ path: `/join/${token}` });
    assert.equal(joined.status, 302);
    assert.equal(joined.headers.location, '/?analysis=shared');
    assert.equal(joined.headers['referrer-policy'], 'no-referrer');
    assert.equal(joined.headers['cache-control'], 'no-store');
    const cookie = [joined.headers['set-cookie']].flat()[0];
    assert.match(cookie, /^ta_s=[A-Za-z0-9_-]{24}; Path=\/; HttpOnly; SameSite=Lax; Max-Age=86400; Secure$/);
    sidA = cookieFrom(joined);

    const plain = await g({ path: `/join/${token}` }, { proto: 'http' });
    const cookieB = [plain.headers['set-cookie']].flat()[0];
    assert.match(cookieB, /HttpOnly; SameSite=Lax; Max-Age=86400$/);
    assert.doesNotMatch(cookieB, /Secure/);
    sidB = cookieFrom(plain);
    assert.notEqual(sidA, sidB);

    // a guest who already holds a live session keeps it
    const kept = await g({ path: `/join/${token}` }, { cookie: sidA });
    assert.equal(kept.status, 302);
    assert.equal(cookieFrom(kept), null);
    // the host following the link goes to its folder, and gets no session
    const hostJoin = await h({ path: `/join/${token}` });
    assert.equal(hostJoin.status, 302);
    assert.equal(hostJoin.headers.location, `/?analysis=${encodeURIComponent(dir)}`);
    assert.equal(cookieFrom(hostJoin), null);
  });

  it('names: name-required before one; reserved names; not a connected person\'s name, but a disconnected one\'s', T, async () => {
    const before = await g({ method: 'POST', path: '/api/sync', body: { analysis: 'shared', have: {} } }, { cookie: sidA });
    assert.equal(before.status, 403);
    assert.equal(before.json.code, 'name-required');
    assert.equal((await g({ path: q('/api/events', { analysis: 'shared' }) }, { cookie: sidA })).status, 403);
    const me = await g({ path: '/api/me' }, { cookie: sidA });
    assert.equal(me.status, 200);
    // `id` names this share to the page (it keeps one study's cached frames out of the next); it is
    // made from the token and gives none of it away
    const shareId = me.json.share.id;
    assert.match(shareId, /^[0-9a-f]{8}$/);
    assert.ok(!token.includes(shareId));
    assert.deepEqual(me.json, { role: 'guest', name: null, analysis: 'shared', share: { active: true, id: shareId, frames: true, people: [{ name: 'Joseph', role: 'host', online: false }] } });

    for (const bad of ['user', 'Agent', ' the researcher ', 'EVERYONE']) {
      const r = await g({ method: 'POST', path: '/api/me', body: { name: bad } }, { cookie: sidA });
      assert.equal(r.status, 409, bad);
      assert.equal(r.json.error, 'that name is reserved; pick another');
    }
    for (const bad of ['', '   ', 'x'.repeat(25), '\u0007']) {
      const r = await g({ method: 'POST', path: '/api/me', body: { name: bad } }, { cookie: sidA });
      assert.equal(r.status, 400, JSON.stringify(bad));
      assert.equal(r.json.error, 'a name is 1 to 24 characters');
    }
    // half of a character (a cut emoji) travels through JSON and cannot be written to a file: the
    // daemon refuses it wherever it sits in a body, before any handler sees it
    const half = await g({ method: 'POST', path: '/api/me', body: '{"name":"Maya\\ud83d"}' }, { cookie: sidA });
    assert.equal(half.status, 400, half.text);
    assert.equal(half.json.code, 'bad-text');
    const host = await g({ method: 'POST', path: '/api/me', body: { name: 'joseph' } }, { cookie: sidA });
    assert.equal(host.status, 409);
    assert.match(host.json.error, /already called Joseph/);

    const named = await g({ method: 'POST', path: '/api/me', body: { name: '  Maya ' } }, { cookie: sidA });
    assert.equal(named.status, 200, named.text);
    assert.equal(named.json.name, 'Maya');
    assert.deepEqual(named.json.share.people.map((p) => p.name), ['Joseph', 'Maya']);

    // Maya connected: nobody else may be Maya
    const sA = await gStream(q('/api/events', { analysis: 'shared' }), sidA);
    assert.equal(sA.status, 200);
    const taken = await g({ method: 'POST', path: '/api/me', body: { name: 'maya' } }, { cookie: sidB });
    assert.equal(taken.status, 409);
    assert.equal(taken.json.error, 'someone here is already called Maya; add an initial');
    // Maya's tab closes: the same person in another browser may take the name back
    sA.close();
    for (let i = 0; i < 50; i++) {
      const p = (await h({ path: '/api/share' })).json.people.find((x) => x.name === 'Maya');
      if (p && !p.online) break;
      await sleep(50);
    }
    const back = await g({ method: 'POST', path: '/api/me', body: { name: 'Maya' } }, { cookie: sidB });
    assert.equal(back.status, 200, back.text);
    // ...and the browser that held it is asked for a name again: no two sessions sign as one person
    assert.equal((await g({ path: '/api/me' }, { cookie: sidA })).json.name, null);
    const displaced = await g({ method: 'POST', path: '/api/sync', body: { analysis: 'shared', have: {} } }, { cookie: sidA });
    assert.equal(displaced.status, 403);
    assert.equal(displaced.json.code, 'name-required');
    assert.deepEqual((await h({ path: '/api/me' })).json.share.people.map((p) => p.name), ['Joseph', 'Maya']);
    // setting your own name again is a no-op; then B becomes someone else for the rest, and A is Maya again
    assert.equal((await g({ method: 'POST', path: '/api/me', body: { name: 'Maya' } }, { cookie: sidB })).status, 200);
    assert.equal((await g({ method: 'POST', path: '/api/me', body: { name: 'Ravi' } }, { cookie: sidB })).json.name, 'Ravi');
    assert.equal((await g({ method: 'POST', path: '/api/me', body: { name: 'Maya' } }, { cookie: sidA })).json.name, 'Maya');
    const people = (await h({ path: '/api/me' })).json.share.people;
    assert.deepEqual(people.map((p) => p.name), ['Joseph', 'Maya', 'Ravi']);
  });

  it('a named guest is held to the shared folder and to the workbench\'s gestures', T, async () => {
    const abs = await g({ path: q('/api/data', { analysis: dir }) }, { cookie: sidA });
    assert.equal(abs.status, 403);
    assert.equal(abs.json.code, 'shared-only');
    assert.equal((await g({ method: 'POST', path: '/api/sync', body: { analysis: dir, have: {} } }, { cookie: sidA })).status, 403);
    assert.equal((await g({ path: q('/api/events', { analysis: dir }) }, { cookie: sidA })).status, 403);
    assert.equal((await g({ path: q('/api/frame', { analysis: dir, t: 'T-01', file: '00-00-10.jpg' }) }, { cookie: sidA })).status, 403);
    assert.equal((await g({ path: q('/api/transcript', { analysis: '../analysis', t: 'T-01' }) }, { cookie: sidA })).status, 403);

    const hostOnly = [
      ['GET', '/api/status'],
      ['GET', '/api/config'],
      ['GET', q('/api/audit', { analysis: 'shared' })],
      ['GET', '/api/usage'],
      ['POST', '/api/register', { analysis: 'shared' }],
      ['POST', '/api/shutdown', {}],
      ['POST', '/api/open', { analysis: 'shared', t: 'T-01', line: 1 }],
      ['GET', '/api/share'],
      ['POST', '/api/share', { analysis: 'shared', rotate: true }],
      ['PATCH', '/api/share', { url: 'https://evil.example' }],
      ['DELETE', '/api/share', {}],
    ];
    for (const [method, p, body] of hostOnly) {
      const r = await g({ method, path: p, body }, { cookie: sidA });
      assert.equal(r.status, 403, `${method} ${p}`);
      assert.equal(r.json.error, 'host only');
    }
    assert.equal((await h({ path: '/api/status' })).status, 200, 'the daemon is still up');
    assert.equal((await g({ path: '/api/nope' }, { cookie: sidA })).status, 404);

    const op = { analysis: 'shared', op: { op: 'recode', target: 'E-0001', args: { add: ['trust'] } } };
    const noOrigin = await g({ method: 'POST', path: '/api/do', body: op }, { cookie: sidA, origin: false });
    assert.equal(noOrigin.status, 403);
    assert.equal(noOrigin.json.error, 'cross-origin blocked');
    const evil = await g({ method: 'POST', path: '/api/do', body: op, headers: { origin: 'https://evil.example' } }, { cookie: sidA });
    assert.equal(evil.status, 403);

    const merge = await g({ method: 'POST', path: '/api/inbox', body: { analysis: 'shared', op: { op: 'merge-code', target: 'trust', args: { into: 'control' } } } }, { cookie: sidA });
    assert.equal(merge.status, 403);
    assert.equal(merge.json.code, 'guest-op');
    const forged = await g(
      { method: 'POST', path: '/api/inbox', body: { analysis: 'shared', op: { op: 'comment', target: 'E-0001', args: { text: 'is this trust?' }, by: 'agent', who: 'Joseph' } } },
      { cookie: sidA },
    );
    assert.equal(forged.status, 200, forged.text);
    assert.equal(forged.json.by, 'user');
    assert.equal(forged.json.who, 'Maya');
    const row = inbox().find((o) => o.id === forged.json.id);
    assert.equal(row.by, 'user');
    assert.equal(row.who, 'Maya');
  });

  it('every row is signed: guest and host gestures, accept and reject; a guest discards only their own threads', T, async () => {
    const gd = await g({ method: 'POST', path: '/api/do', body: { analysis: 'shared', op: { op: 'recode', target: 'E-0001', args: { add: ['trust'] } } } }, { cookie: sidA });
    assert.equal(gd.status, 200, gd.text);
    assert.equal(gd.json.applied[0].who, 'Maya');
    assert.equal(appliedRows(dir).at(-1).who, 'Maya');

    const hd = await h({ method: 'POST', path: '/api/do', body: { analysis: dir, op: { op: 'recode', target: 'E-0002', args: { add: ['trust'] } } } });
    assert.equal(hd.status, 200, hd.text);
    assert.equal(hd.json.applied[0].who, 'Joseph');
    assert.equal(appliedRows(dir).at(-1).who, 'Joseph');

    // the agent's proposal, accepted by a guest
    const p1 = await stage({ op: 'recode', target: 'E-0003', args: { add: ['trust'] }, by: 'agent' });
    assert.equal(p1.by, 'agent');
    assert.equal(p1.who, undefined, 'the agent signs nothing');
    const acc = await g({ method: 'POST', path: '/api/accept', body: { analysis: 'shared', id: p1.id } }, { cookie: sidA });
    assert.equal(acc.status, 200, acc.text);
    assert.equal(acc.json.accepted[0].who, 'Maya');
    assert.equal(acc.json.accepted[0].proposed_by, 'agent');
    const accRow = appliedRows(dir).find((o) => o.id === p1.id);
    assert.equal(accRow.who, 'Maya');
    assert.equal(accRow.by, 'user');
    assert.equal((await g({ method: 'POST', path: '/api/accept', body: { analysis: 'shared', id: 'op-9999' } }, { cookie: sidA })).status, 404);

    // the agent's proposal, rejected by a guest: recorded, with the name
    const p2 = await stage({ op: 'recode', target: 'E-0004', args: { add: ['trust'] }, by: 'agent' });
    const rej = await g({ method: 'DELETE', path: '/api/inbox', body: { analysis: 'shared', id: p2.id } }, { cookie: sidA });
    assert.equal(rej.status, 200, rej.text);
    assert.deepEqual(rej.json.removed, [p2.id]);
    assert.equal(rej.json.rejected[0].id, p2.id);
    assert.ok(!inbox().some((o) => o.id === p2.id));
    const rejected = fs
      .readdirSync(path.join(dir, 'reviews'))
      .filter((f) => f.endsWith('-rejected.jsonl'))
      .flatMap((f) => readJsonl(path.join(dir, 'reviews', f)));
    const rr = rejected.find((o) => o.id === p2.id);
    assert.ok(rr, 'the rejection is in reviews/<date>-rejected.jsonl');
    assert.equal(rr.who, 'Maya');
    assert.equal(rr.status, 'rejected');

    // the host's rejection is recorded too
    const p3 = await stage({ op: 'recode', target: 'E-0005', args: { add: ['trust'] }, by: 'agent' });
    const hr = await h({ method: 'DELETE', path: '/api/inbox', body: { analysis: dir, id: p3.id } });
    assert.equal(hr.status, 200, hr.text);
    assert.equal(hr.json.rejected[0].id, p3.id);
    // a rejected proposal's number is spent: the next row the daemon stages gets a higher one
    const num = (id) => Number(/^op-(\d+)$/.exec(id)[1]);
    const after = await g({ method: 'POST', path: '/api/inbox', body: { analysis: 'shared', op: { op: 'comment', target: 'E-0003', args: { text: 'after a rejection' } } } }, { cookie: sidA });
    assert.equal(after.status, 200, after.text);
    assert.ok(num(after.json.id) > num(p3.id), `${after.json.id} must come after the rejected ${p3.id}`);

    // threads: the host's is not Maya's to discard; her own is; anyone may resolve
    const hc = await stage({ op: 'comment', target: 'E-0001', args: { text: 'look again' } });
    assert.equal(hc.who, 'Joseph');
    const notYours = await g({ method: 'DELETE', path: '/api/inbox', body: { analysis: 'shared', id: hc.id, withReplies: true } }, { cookie: sidA });
    assert.equal(notYours.status, 403);
    assert.equal(notYours.json.code, 'not-yours');
    const ravis = await g({ method: 'POST', path: '/api/inbox', body: { analysis: 'shared', op: { op: 'comment', target: 'E-0002', args: { text: 'mine' } } } }, { cookie: sidB });
    assert.equal(ravis.json.who, 'Ravi');
    assert.equal((await g({ method: 'DELETE', path: '/api/inbox', body: { analysis: 'shared', id: ravis.json.id } }, { cookie: sidA })).status, 403);
    const own = await g({ method: 'DELETE', path: '/api/inbox', body: { analysis: 'shared', id: ravis.json.id, withReplies: true } }, { cookie: sidB });
    assert.equal(own.status, 200, own.text);
    assert.deepEqual(own.json.removed, [ravis.json.id]);
    // once someone else has replied, the thread is not its author's alone to discard: the bin would
    // take the reply with it. With or without `withReplies`; their own replies do not count.
    const say = (cookie, op) => g({ method: 'POST', path: '/api/inbox', body: { analysis: 'shared', op } }, { cookie });
    const rooted = (await say(sidB, { op: 'comment', target: 'E-0002', args: { text: 'is this one trust?' } })).json;
    assert.equal((await say(sidB, { op: 'reply', target: rooted.id, args: { text: 'on reflection, yes' } })).status, 200);
    const mayaReply = (await say(sidA, { op: 'reply', target: rooted.id, args: { text: 'I read it as control' } })).json;
    assert.equal(mayaReply.who, 'Maya');
    for (const withReplies of [true, false]) {
      const kept = await g({ method: 'DELETE', path: '/api/inbox', body: { analysis: 'shared', id: rooted.id, withReplies } }, { cookie: sidB });
      assert.equal(kept.status, 403, kept.text);
      assert.equal(kept.json.code, 'has-replies');
    }
    assert.ok(inbox().some((o) => o.id === mayaReply.id), "Maya's reply is still there");
    // Maya takes her reply back; now every word on the thread is Ravi's, and it is his to discard
    assert.equal((await g({ method: 'DELETE', path: '/api/inbox', body: { analysis: 'shared', id: mayaReply.id } }, { cookie: sidA })).status, 200);
    const whole = await g({ method: 'DELETE', path: '/api/inbox', body: { analysis: 'shared', id: rooted.id, withReplies: true } }, { cookie: sidB });
    assert.equal(whole.status, 200, whole.text);
    assert.equal(whole.json.removed.length, 2);
    const resolved = await g({ method: 'PATCH', path: '/api/inbox', body: { analysis: 'shared', id: hc.id, status: 'resolved' } }, { cookie: sidA });
    assert.equal(resolved.status, 200, resolved.text);
    assert.equal(resolved.json.resolved_who, 'Maya');
    assert.equal(resolved.json.resolved_by, 'user');
    const reopened = await h({ method: 'PATCH', path: '/api/inbox', body: { analysis: dir, id: hc.id, status: 'pending' } });
    assert.equal(reopened.json.resolved_who, null);
    // the host still discards any thread
    assert.equal((await h({ method: 'DELETE', path: '/api/inbox', body: { analysis: dir, id: hc.id, withReplies: true } })).status, 200);
  });

  it('sync: every part first, then only the parts whose hash moved', T, async () => {
    for (const who of ['guest', 'host']) {
      const call = (body) =>
        who === 'guest'
          ? g({ method: 'POST', path: '/api/sync', body: { analysis: 'shared', ...body } }, { cookie: sidA })
          : h({ method: 'POST', path: '/api/sync', body: { analysis: dir, ...body }, headers: { 'accept-encoding': 'gzip' } });
      const data = who === 'guest' ? await g({ path: q('/api/data', { analysis: 'shared' }) }, { cookie: sidA }) : await h({ path: q('/api/data', { analysis: dir }) });
      const first = await call({ have: {} });
      assert.equal(first.status, 200, first.text);
      assert.ok(first.gzipped, 'gzipped when the request accepts it');
      assert.match(String(first.headers.vary), /Accept-Encoding/);
      assert.deepEqual(Object.keys(first.json.parts).sort(), Object.keys(first.json.manifest).sort());
      assert.deepEqual(assembleBundle(first.json.parts), withoutGenerated(data.json), `${who}: the parts assemble to GET /api/data`);
      if (who === 'guest') {
        assert.equal(first.json.parts.root, '');
        assert.equal(data.json.root, '');
        assert.ok(data.json.transcripts.length > 0);
        assert.ok(data.json.transcripts.every((t) => t.path === ''), 'no transcript says which folder it is in');
        assert.ok((data.json.paper ?? []).every((p) => p.abs === null && !/[\\/]/.test(p.path)), 'a draft is a file name');
      } else {
        assert.ok(data.json.transcripts.every((t) => t.path), 'the host sees each transcript\'s path');
      }
      const plain = who === 'guest' ? null : await request(port, { method: 'POST', path: '/api/sync', body: { analysis: dir, have: {} } });
      if (plain) assert.equal(plain.gzipped, false);

      // one recode: only what moved
      const old = first.json.manifest;
      const ids = await extractIds();
      const target = ids[ids.length - 1];
      const flip = (await h({ path: q('/api/data', { analysis: dir }) })).json.extracts_all.find((e) => e.id === target).codes.includes('trust') ? { remove: ['trust'], add: ['control'] } : { add: ['trust'] };
      assert.equal((await h({ method: 'POST', path: '/api/do', body: { analysis: dir, op: { op: 'recode', target, args: flip } } })).status, 200);
      const second = await call({ have: old });
      const moved = diffManifest(old, second.json.manifest);
      assert.deepEqual(Object.keys(second.json.parts).sort(), moved);
      assert.ok(moved.includes('codes'), `a recode moves codes: ${moved}`);
      assert.ok(moved.some((p) => p.startsWith('x:')), `a recode moves one x: part: ${moved}`);
      assert.ok(moved.length < Object.keys(old).length / 2, `and not most of the bundle: ${moved}`);

      // a comment: the inbox, and little else
      await stage({ op: 'comment', target: 'E-0001', args: { text: `a note from ${who}` } });
      const third = await call({ have: second.json.manifest });
      const commented = Object.keys(third.json.parts);
      assert.ok(commented.includes('inbox'), `a comment moves the inbox: ${commented}`);
      assert.ok(!commented.some((p) => p.startsWith('x:')), `and no extracts: ${commented}`);
      assert.ok(commented.length <= 3, `and little else: ${commented}`);

      // nothing moved: nothing sent
      const fourth = await call({ have: third.json.manifest });
      assert.deepEqual(fourth.json.parts, {});
      assert.equal(fourth.json.rev, third.json.rev);
    }
  });

  it('events: host and guest both hear the same change, and derived; the listed etag answers 304', T, async () => {
    const hs = await hStream(q('/api/events', { analysis: dir }));
    const gs = await gStream(q('/api/events', { analysis: 'shared' }), sidA);
    for (const s of [hs, gs]) {
      assert.equal(s.status, 200);
      assert.equal(s.headers['content-type'], 'text/event-stream');
      assert.equal(s.headers['cache-control'], 'no-cache, no-transform');
      assert.equal(s.headers['x-accel-buffering'], 'no');
      assert.equal(s.headers['content-encoding'], undefined);
    }
    // the roster: Maya's stream opening reached the host's
    await hs.waitFor((e) => e.event === 'people' && e.data.people.some((p) => p.name === 'Maya' && p.online));

    // both look at T-01, so the hub keeps it fresh for them
    const ht = await h({ path: q('/api/transcript', { analysis: dir, t: 'T-01' }) });
    const gt = await g({ path: q('/api/transcript', { analysis: 'shared', t: 'T-01' }) }, { cookie: sidA });
    assert.equal(ht.status, 200);
    assert.equal(gt.status, 200);
    assert.equal(gt.json.transcript.abs_path, null);
    // nor where the file sits relative to the folder: that is often a participant's name
    assert.ok(ht.json.transcript.path, 'the host still sees where the transcript is');
    assert.equal(gt.json.transcript.path, '');
    assert.equal(gt.json.frames.dir, 'frames');
    assert.match(String(ht.headers.etag), /^"[0-9a-f]{16}"$/);
    assert.equal(ht.headers['cache-control'], 'no-store');
    assert.notEqual(ht.headers.etag, gt.headers.etag, 'two audiences, two etags');
    assert.equal((await h({ path: q('/api/transcript', { analysis: dir, t: 'T-01' }), headers: { 'if-none-match': ht.headers.etag } })).status, 304);

    for (const actor of ['guest', 'host']) {
      const from = { h: hs.events.length, g: gs.events.length };
      const target = 'E-0001';
      const now = (await h({ path: q('/api/data', { analysis: dir }) })).json.extracts_all.find((e) => e.id === target).codes;
      const args = now.includes('control.rerun') ? { remove: ['control.rerun'] } : { add: ['control.rerun'] };
      const r =
        actor === 'guest'
          ? await g({ method: 'POST', path: '/api/do', body: { analysis: 'shared', op: { op: 'recode', target, args } } }, { cookie: sidA })
          : await h({ method: 'POST', path: '/api/do', body: { analysis: dir, op: { op: 'recode', target, args } } });
      assert.equal(r.status, 200, r.text);
      const hc = await hs.waitFor((e) => e.event === 'change', { from: from.h });
      const gc = await gs.waitFor((e) => e.event === 'change', { from: from.g });
      assert.deepEqual(hc.data.changed, gc.data.changed, `${actor}'s gesture: the same parts moved for both`);
      assert.ok(hc.data.changed.includes('codes'));
      assert.ok(hc.data.files.includes('extracts.jsonl'));
      assert.notEqual(hc.data.rev, gc.data.rev);
      const hd = await hs.waitFor((e) => e.event === 'derived' && e.data.etags['transcript:T-01'], { from: from.h });
      const gd = await gs.waitFor((e) => e.event === 'derived' && e.data.etags['transcript:T-01'], { from: from.g });
      const hn = await h({ path: q('/api/transcript', { analysis: dir, t: 'T-01' }), headers: { 'if-none-match': `"${hd.data.etags['transcript:T-01']}"` } });
      assert.equal(hn.status, 304);
      assert.equal(hn.text, '');
      const gn = await g({ path: q('/api/transcript', { analysis: 'shared', t: 'T-01' }), headers: { 'if-none-match': `"${gd.data.etags['transcript:T-01']}"` } }, { cookie: sidA });
      assert.equal(gn.status, 304);
      // and the rev a change announced is the one a sync answers
      const sync = await g({ method: 'POST', path: '/api/sync', body: { analysis: 'shared', have: {} } }, { cookie: sidA });
      assert.equal(sync.json.rev, gs.events.filter((e) => e.event === 'change').at(-1).data.rev);
    }
    // collate and the map are derived payloads too
    const col = await g({ path: q('/api/collate', { analysis: 'shared', target: 'trust' }) }, { cookie: sidA });
    assert.equal(col.status, 200, col.text);
    assert.equal((await g({ path: q('/api/collate', { analysis: 'shared', target: 'trust' }), headers: { 'if-none-match': col.headers.etag } }, { cookie: sidA })).status, 304);
    const map = await g({ path: q('/api/mermaid', { analysis: 'shared' }) }, { cookie: sidA });
    assert.equal(map.status, 200, map.text);
    assert.equal(typeof map.json.mermaid, 'string');
    hs.close();
    gs.close();
  });

  it('frames: served with the week-long immutable header; --no-frames is 403 for guests only', T, async () => {
    const hf = await h({ path: q('/api/frame', { analysis: dir, t: 'T-01', file: '00-00-10.jpg' }) });
    assert.equal(hf.status, 200);
    assert.equal(hf.headers['cache-control'], 'private, max-age=604800, immutable');
    const gf = await g({ path: q('/api/frame', { analysis: 'shared', t: 'T-01', at: '00:00:12' }) }, { cookie: sidA });
    assert.equal(gf.status, 200);
    assert.equal(gf.raw.length, 4);
    assert.equal((await g({ path: q('/api/frame', { analysis: 'shared', t: 'T-01', file: '../transcript.md' }) }, { cookie: sidA })).status, 400);

    const gs = await gStream(q('/api/events', { analysis: 'shared' }), sidA);
    const from = gs.events.length;
    const off = await h({ method: 'PATCH', path: '/api/share', body: { frames: false } });
    assert.equal(off.json.frames, false);
    const ch = await gs.waitFor((e) => e.event === 'change' && e.data.changed.includes('transcript_files'), { from });
    assert.ok(ch);
    const denied = await g({ path: q('/api/frame', { analysis: 'shared', t: 'T-01', file: '00-00-10.jpg' }) }, { cookie: sidA });
    assert.equal(denied.status, 403);
    assert.equal(denied.json.code, 'no-frames');
    assert.equal((await h({ path: q('/api/frame', { analysis: dir, t: 'T-01', file: '00-00-10.jpg' }) })).status, 200, 'the host keeps them');
    const t = await g({ path: q('/api/transcript', { analysis: 'shared', t: 'T-01' }) }, { cookie: sidA });
    assert.deepEqual(t.json.frames, { ...t.json.frames, dir: null, frames: [] });
    const s = await g({ method: 'POST', path: '/api/sync', body: { analysis: 'shared', have: {} } }, { cookie: sidA });
    assert.equal(s.json.parts.transcript_files['T-01'].frames_dir, null);
    await h({ method: 'PATCH', path: '/api/share', body: { frames: true } });
    assert.equal((await g({ path: q('/api/frame', { analysis: 'shared', t: 'T-01', file: '00-00-10.jpg' }) }, { cookie: sidA })).status, 200);
    gs.close();
  });

  it('static: assets gzipped and immutable for a guest; a stranger gets the 401 page; no way out of dist', T, async () => {
    const page = await g({ path: '/?analysis=shared' }, { cookie: sidA });
    assert.equal(page.status, 200);
    assert.equal(page.headers['cache-control'], 'no-cache');
    const asset = /\/assets\/[^"']+\.js/.exec(page.text)?.[0];
    assert.ok(asset, 'index.html names a script under /assets/');
    const js = await g({ path: asset }, { cookie: sidA });
    assert.equal(js.status, 200);
    assert.equal(js.headers['content-encoding'], 'gzip');
    assert.equal(js.headers['cache-control'], 'public, max-age=31536000, immutable');
    assert.match(js.headers['content-type'], /^text\/javascript/);
    assert.ok(Number(js.headers['content-length']) < js.text.length, 'smaller than the file');
    const unzipped = await g({ path: asset, headers: { 'accept-encoding': 'identity' } }, { cookie: sidA });
    assert.equal(unzipped.headers['content-encoding'], undefined);
    assert.equal(unzipped.text, js.text);
    assert.equal((await g({ path: '/assets/nope.js' }, { cookie: sidA })).status, 404);
    for (const p of ['/assets/../server.mjs', '/assets/%2e%2e/%2e%2e/server.mjs', '/../server.mjs', '/%2e%2e/share.mjs']) {
      const r = await g({ path: p }, { cookie: sidA });
      assert.ok(!/runServer|createShareStore/.test(r.text), `${p} must not serve source`);
    }

    for (const p of ['/', '/?analysis=shared', asset, '/join', `/join/${token}/`, `/join/${token}/x`, '/index.html']) {
      const r = await g({ path: p });
      assert.equal(r.status, 401, p);
      assert.match(r.headers['content-type'], /text\/html/);
      assert.match(r.text, /not valid any more/);
    }
    const api = await g({ path: '/api/me' });
    assert.equal(api.status, 401);
    assert.equal(api.json.code, 'no-session');
    // a cookie for a session that does not exist is a stranger's
    assert.equal((await g({ path: '/api/me' }, { cookie: 'A'.repeat(24) })).status, 401);
  });

  it('checkpoints: while sharing, the schedule takes one after a change', T, async () => {
    const ckRoot = path.join(env.TA_WORKBENCH_HOME, 'checkpoints');
    const metas = () =>
      fs.existsSync(ckRoot)
        ? fs.readdirSync(ckRoot).flatMap((f) =>
            fs.readdirSync(path.join(ckRoot, f)).flatMap((s) => {
              try {
                return [JSON.parse(fs.readFileSync(path.join(ckRoot, f, s, 'meta.json'), 'utf8'))];
              } catch {
                return [];
              }
            }),
          )
        : [];
    const n0 = metas().filter((m) => m.why === 'auto').length;
    await h({ method: 'POST', path: '/api/do', body: { analysis: dir, op: { op: 'set-note', target: 'E-0006', args: { note: `checkpoint ${Date.now()}` } } } });
    let n = n0;
    for (let i = 0; i < 100 && n === n0; i++) {
      await sleep(100);
      n = metas().filter((m) => m.why === 'auto').length;
    }
    assert.ok(n > n0, 'an automatic checkpoint was taken');
    const dirMode = fs.statSync(env.TA_WORKBENCH_HOME).mode & 0o777;
    assert.equal(dirMode, 0o700);
    assert.equal(fs.statSync(path.join(env.TA_WORKBENCH_HOME, 'share.json')).mode & 0o777, 0o600);
  });

  it('restarting the daemon with the same home resumes the share: the same cookie still works', T, async () => {
    const tokenBefore = (await h({ path: '/api/share' })).json.token;
    const opened = port; // where the share was opened, and so where its tunnel points
    await daemon.stop();
    daemon = await startDaemon(env);
    port = daemon.port;
    const share = await h({ path: '/api/share' });
    assert.equal(share.json.active, true);
    assert.equal(share.json.token, tokenBefore);
    const me = await g({ path: '/api/me' }, { cookie: sidA });
    assert.equal(me.status, 200);
    assert.equal(me.json.name, 'Maya');
    const d = await g({ method: 'POST', path: '/api/do', body: { analysis: 'shared', op: { op: 'set-note', target: 'E-0001', args: { note: 'after the restart' } } } }, { cookie: sidA });
    assert.equal(d.status, 200, d.text);
    assert.equal(d.json.applied[0].who, 'Maya');

    // The tunnel points at the port the share was opened on, and the record keeps that port. That
    // restart was told its port (0: any), so the daemon moved; the record did not. A restart told
    // nothing comes back on the recorded port, wherever the usual one is.
    const saved = () => JSON.parse(fs.readFileSync(path.join(env.TA_WORKBENCH_HOME, 'share.json'), 'utf8')).port;
    assert.notEqual(port, opened);
    assert.equal(saved(), opened, 'a daemon that moved for one run does not take the tunnel\'s port with it');
    await daemon.stop();
    daemon = await startDaemon(env, { savedPort: true });
    port = daemon.port;
    assert.equal(port, opened, 'the daemon is back where the tunnel points');
    assert.equal((await g({ path: '/api/me' }, { cookie: sidA })).json.name, 'Maya');

    // `share` run again is what moves the record: it finds or starts the tunnel for the daemon as it is now
    await daemon.stop();
    daemon = await startDaemon(env);
    port = daemon.port;
    assert.equal(saved(), opened);
    const again = await h({ method: 'POST', path: '/api/share', body: { analysis: dir } });
    assert.equal(again.json.token, tokenBefore);
    assert.equal(again.json.unsaved, undefined);
    assert.equal(saved(), port);
    await daemon.stop();
    daemon = await startDaemon(env, { savedPort: true });
    assert.equal(daemon.port, port, 'and the next restart follows it');
    assert.equal((await g({ path: '/api/me' }, { cookie: sidA })).json.name, 'Maya');
  });

  it('a sharing daemon whose pidfile has gone is still found, and puts its record back', T, async () => {
    // 2026-12-07, in the first session over a real tunnel: two daemons from before this code were
    // stopped, each deleted /tmp/ta-workbench.json on its way out, and `share --status` said "not
    // sharing" with the tunnel open. Three things now find the daemon: ta.py, the launcher, itself.
    const pidfile = env.TA_WORKBENCH_PIDFILE;
    const record = () => {
      try {
        return JSON.parse(fs.readFileSync(pidfile, 'utf8'));
      } catch {
        return null;
      }
    };
    const cli = (args) => run(process.execPath, [SERVER, ...args], { env: { ...process.env, ...env } });
    const settle = async (want, ms = 3000) => {
      for (let i = 0; i < ms / 50 && !want(record()); i++) await sleep(50);
      return record();
    };

    // a daemon that looks for its record only every ten minutes, so what finds it here is not itself
    await daemon.stop();
    daemon = await startDaemon({ ...env, TA_WORKBENCH_PIDFILE_CHECK_MS: '600000' }, { savedPort: true });
    port = daemon.port;
    fs.unlinkSync(pidfile);
    assert.match(await ta(dir, ['share', '--status'], env), /^Sharing /, 'ta.py reaches it by the share\'s own record');
    assert.equal(record(), null, 'and asking wrote nothing');
    const status = JSON.parse((await cli(['--status'])).stdout);
    assert.equal(status.running, true);
    assert.deepEqual(record(), { port, pid: daemon.pid, startedAt: status.startedAt }, 'the launcher found it and put the record back');
    fs.unlinkSync(pidfile);
    await cli([dir, '--no-open']);
    const after = record();
    if (after && after.pid !== daemon.pid) process.kill(after.pid); // a second daemon: the failure this test is for
    assert.equal(after?.pid, daemon.pid, 'opening a folder reuses the daemon instead of starting a second one');

    // the daemon itself, within its own interval
    await daemon.stop();
    daemon = await startDaemon({ ...env, TA_WORKBENCH_PIDFILE_CHECK_MS: '100', TA_WORKBENCH_KEEPALIVE_MS: '150' }, { savedPort: true });
    port = daemon.port;
    // an open stream says it is alive at an interval, as an event the page can hear (it takes
    // silence as a dead stream and opens another)
    const beating = await gStream(q('/api/events', { analysis: 'shared' }), sidA);
    for (let i = 0; i < 40 && beating.beats < 2; i++) await sleep(50);
    assert.ok(beating.beats >= 2, `the stream beat ${beating.beats} time(s) in two seconds`);
    assert.match(beating.raw, /event: ka\ndata: 1\n\n/);
    beating.close();
    fs.unlinkSync(pidfile);
    assert.deepEqual(await settle((r) => r?.pid === daemon.pid), { port, pid: daemon.pid, startedAt: record()?.startedAt });
    // a record naming a daemon that is no longer running is taken back
    const gone = spawnSync(process.execPath, ['-e', '']).pid;
    fs.writeFileSync(pidfile, JSON.stringify({ port: 1, pid: gone }));
    assert.equal((await settle((r) => r?.pid === daemon.pid))?.port, port);
    // one naming a process that is running is another daemon's, and is left alone
    fs.writeFileSync(pidfile, JSON.stringify({ port: 1, pid: process.pid }));
    await sleep(400);
    assert.deepEqual(record(), { port: 1, pid: process.pid });
    fs.unlinkSync(pidfile);
    assert.equal((await settle((r) => r?.pid === daemon.pid))?.port, port);
    assert.match(fs.readFileSync(env.TA_WORKBENCH_LOG, 'utf8'), /the pidfile had gone; put back/);
    assert.equal((await g({ path: '/api/me' }, { cookie: sidA })).json.name, 'Maya', 'and the session went on through all of it');
  });

  it('a new link drops every session: their streams hear gone, their cookies are strangers\'', T, async () => {
    const gs = await gStream(q('/api/events', { analysis: 'shared' }), sidB);
    const r = await h({ method: 'POST', path: '/api/share', body: { analysis: dir, rotate: true } });
    assert.notEqual(r.json.token, token);
    const gone = await gs.waitFor((e) => e.event === 'gone');
    assert.deepEqual(gone.data, { reason: 'new-link' });
    assert.ok(await gs.waitEnd());
    assert.equal((await g({ path: '/api/me' }, { cookie: sidB })).status, 401);
    assert.equal((await g({ path: `/join/${token}` })).status, 401, 'the old link');
    token = r.json.token;
    const j = await g({ path: `/join/${token}` });
    sidA = cookieFrom(j);
    assert.equal((await g({ method: 'POST', path: '/api/me', body: { name: 'Maya' } }, { cookie: sidA })).status, 200);
  });

  it('DELETE /api/share: guest streams hear gone and close; the old cookie and link answer 401; a checkpoint exists', T, async () => {
    const gs = await gStream(q('/api/events', { analysis: 'shared' }), sidA);
    const hs = await hStream(q('/api/events', { analysis: dir }));
    await hs.waitFor((e) => e.event === 'people' && e.data.people.some((p) => p.name === 'Maya' && p.online));
    const from = hs.events.length;
    const r = await h({ method: 'DELETE', path: '/api/share' });
    assert.equal(r.status, 200, r.text);
    assert.equal(r.json.stopped, true);
    assert.equal(r.json.ngrok_pid, null);
    assert.match(String(r.json.checkpoint), /^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}/, `the last checkpoint: ${r.text}`);
    const gone = await gs.waitFor((e) => e.event === 'gone');
    assert.deepEqual(gone.data, { reason: 'stopped' });
    assert.ok(await gs.waitEnd(), 'the guest stream closed');
    await hs.waitFor((e) => e.event === 'people' && e.data.people.length === 0, { from });
    assert.equal(hs.ended, false, 'the host stream stays open');

    const old = await g({ path: '/api/me' }, { cookie: sidA });
    assert.equal(old.status, 401);
    assert.equal((await g({ method: 'POST', path: '/api/sync', body: { analysis: 'shared', have: {} } }, { cookie: sidA })).status, 401);
    const link = await g({ path: `/join/${token}` });
    assert.equal(link.status, 401);
    assert.equal((await g({ path: '/api/me' })).status, 403, 'and anything else non-local is blocked, as before sharing');
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(env.TA_WORKBENCH_HOME, 'share.json'), 'utf8')), { version: 1, host: 'Joseph', active: false });
    const ck = JSON.parse(await ta(dir, ['checkpoint', '--list', '--json'], env));
    assert.ok(JSON.stringify(ck).includes(r.json.checkpoint), 'the checkpoint is on the list');
    // alone again, the host's rows stay signed
    const me = await h({ path: '/api/me' });
    assert.equal(me.json.name, 'Joseph');
    assert.equal(me.json.share.active, false);
    const d = await h({ method: 'POST', path: '/api/do', body: { analysis: dir, op: { op: 'set-note', target: 'E-0002', args: { note: 'alone' } } } });
    assert.equal(d.json.applied[0].who, 'Joseph');
    assert.deepEqual((await h({ method: 'DELETE', path: '/api/share' })).json, { stopped: false, ngrok_pid: null, checkpoint: null });
    hs.close();
  });

  it('the meter counted every guest request and none of the host\'s', T, async () => {
    await sleep(200); // the last responses' close handlers
    const u = await h({ path: '/api/usage' });
    assert.equal(u.status, 200);
    assert.match(u.json.month, /^\d{4}-\d{2}$/);
    assert.equal(u.json.requests, nonLocal);
    assert.ok(u.json.bytes > 10_000, `bytes counted: ${u.json.bytes}`);
    assert.deepEqual(u.json.limits, { requests: 20000, bytes: 1073741824 });
    for (let i = 0; i < 5; i++) await h({ path: q('/api/data', { analysis: dir }) });
    const u2 = await h({ path: '/api/usage' });
    assert.equal(u2.json.requests, nonLocal);
    assert.equal(u2.json.bytes, u.json.bytes);
  });

  it('no guest response, body or stream, contains the home directory or the fixture\'s real path', T, async () => {
    const secrets = [os.homedir(), fs.realpathSync(os.homedir()), dir, root, path.join(root, 'fx')];
    const texts = [...guestTexts, ...streams.filter((s) => s.guest).map((s) => s.raw)];
    assert.ok(texts.length > 100, `checked ${texts.length} responses`);
    assert.ok(streams.some((s) => s.guest && s.raw.includes('event: change')), 'guest streams carried events');
    for (const t of texts) for (const s of secrets) assert.ok(!t.includes(s), `a guest response contains ${s}: ${t.slice(0, 300)}`);
  });

  it('the CLI honours the four overrides', T, async (t) => {
    if (!fs.existsSync(path.join(path.dirname(SERVER), 'dist', 'index.html'))) return t.skip('no built page (dist/) to serve');
    const root2 = scratch('ta-cli-');
    const env2 = { ...process.env, ...daemonEnv(root2) };
    try {
      const { stdout } = await run(process.execPath, [SERVER, dir, '--no-open'], { env: env2 });
      const pf = JSON.parse(fs.readFileSync(env2.TA_WORKBENCH_PIDFILE, 'utf8'));
      assert.ok(pf.port > 0 && pf.port !== 47821);
      assert.ok(stdout.includes(`http://localhost:${pf.port}/?analysis=${encodeURIComponent(dir)}`), stdout);
      const st = JSON.parse((await run(process.execPath, [SERVER, '--status'], { env: env2 })).stdout);
      assert.equal(st.running, true);
      assert.equal(st.port, pf.port);
      await run(process.execPath, [SERVER, '--stop'], { env: env2 });
      assert.ok(!fs.existsSync(env2.TA_WORKBENCH_PIDFILE));
      let alive = true;
      for (let i = 0; i < 50 && alive; i++) {
        try {
          process.kill(pf.pid, 0);
          await sleep(50);
        } catch {
          alive = false;
        }
      }
      assert.equal(alive, false, 'the daemon stopped');
    } finally {
      try {
        const pf = JSON.parse(fs.readFileSync(env2.TA_WORKBENCH_PIDFILE, 'utf8'));
        process.kill(pf.pid, 'SIGTERM');
      } catch {
        /* stopped */
      }
      fs.rmSync(root2, { recursive: true, force: true });
    }
  });
});
