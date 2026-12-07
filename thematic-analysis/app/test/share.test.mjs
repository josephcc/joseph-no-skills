// The trust boundary, row by row (plans/2026-12-07-shared-session.plan.md §4.2, §6).
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  FORWARDING,
  RESERVED,
  classify,
  cleanHostName,
  cleanName,
  cookieOf,
  createShareStore,
  gate,
  hostnameOf,
  isLocal,
  makeScrubber,
  pathless,
  redactBundle,
  redactTranscript,
  routeClass,
  sameOrigin,
  tokenMatches,
  wellFormedText,
} from '../share.mjs';

const SID = 'AAAAAAAAAAAAAAAAAAAAAAAA'; // 24 base64url characters, like randomBytes(18)
const SID2 = 'BBBBBBBBBBBBBBBBBBBBBBBB';
const share = (over = {}) => ({
  version: 1,
  active: true,
  dir: '/Users/someone/study/analysis',
  token: '0123456789abcdef0123456789abcdef',
  host: 'Joseph',
  frames: true,
  sessions: { [SID]: { name: 'Maya', joined_at: '2026-12-07T10:00:00' }, [SID2]: { name: null, joined_at: '2026-12-07T10:00:00' } },
  ...over,
});
const tunnel = (extra = {}) => ({
  host: 'example.ngrok-free.app',
  'x-forwarded-for': '203.0.113.9',
  'x-forwarded-host': 'example.ngrok-free.app',
  'x-forwarded-proto': 'https',
  ...extra,
});

describe('isLocal', () => {
  it('is localhost or 127.0.0.1, with or without a port, and nothing else', () => {
    expect(isLocal({ host: 'localhost' })).toBe(true);
    expect(isLocal({ host: 'localhost:47821' })).toBe(true);
    expect(isLocal({ host: '127.0.0.1:47821' })).toBe(true);
    expect(isLocal({ host: 'LOCALHOST:47821' })).toBe(true);
    expect(isLocal({ host: '[::1]:47821' })).toBe(false); // IPv6 literals are simply not local
    expect(isLocal({ host: 'example.ngrok-free.app' })).toBe(false);
    expect(isLocal({ host: 'localhost.evil.example' })).toBe(false);
    expect(isLocal({ host: '127.0.0.1.nip.io' })).toBe(false);
    expect(isLocal({})).toBe(false);
  });
  it('is never local with any forwarding header, even an empty one', () => {
    for (const h of FORWARDING) {
      expect(isLocal({ host: 'localhost:47821', [h]: '203.0.113.9' })).toBe(false);
      expect(isLocal({ host: '127.0.0.1', [h]: '' })).toBe(false);
    }
  });
  it('reads a hostname out of a Host value', () => {
    expect(hostnameOf('Example.COM:443')).toBe('example.com');
    expect(hostnameOf('[::1]:80')).toBe('[::1]');
    expect(hostnameOf('')).toBe('');
    expect(hostnameOf(undefined)).toBe('');
  });
});

describe('classify: the table in §4.2', () => {
  it('local, Origin absent -> the host', () => {
    expect(classify({ headers: { host: 'localhost:47821' }, share: null })).toEqual({ actor: 'host' });
    expect(classify({ headers: { host: '127.0.0.1:47821' }, share: share() })).toEqual({ actor: 'host' });
  });
  it('local, Origin itself localhost / 127.0.0.1 -> the host', () => {
    expect(classify({ headers: { host: 'localhost:47821', origin: 'http://localhost:47821' }, share: null }).actor).toBe('host');
    expect(classify({ headers: { host: 'localhost:47821', origin: 'http://localhost:5180' }, share: null }).actor).toBe('host');
    expect(classify({ headers: { host: '127.0.0.1:47821', origin: 'http://127.0.0.1:47821' }, share: share() }).actor).toBe('host');
  });
  it('local, any other Origin -> blocked 403 (Host: 127.0.0.1:47821 with Origin: https://evil.example)', () => {
    const r = classify({ headers: { host: '127.0.0.1:47821', origin: 'https://evil.example' }, share: share() });
    expect(r).toMatchObject({ actor: 'blocked', status: 403, error: 'cross-origin blocked' });
    expect(classify({ headers: { host: 'localhost', origin: 'null' }, share: null }).actor).toBe('blocked');
    expect(classify({ headers: { host: 'localhost', origin: 'http://[::1]:47821' }, share: null }).actor).toBe('blocked');
  });
  it('not local, no share session open -> blocked 403', () => {
    for (const s of [null, undefined, { version: 1, active: false, host: 'Joseph' }]) {
      const r = classify({ headers: tunnel({ cookie: `ta_s=${SID}` }), share: s });
      expect(r).toMatchObject({ actor: 'blocked', status: 403, error: 'cross-origin blocked' });
    }
    // a public Host with no forwarding headers at all is not local either
    expect(classify({ headers: { host: 'example.com' }, share: null }).actor).toBe('blocked');
  });
  it('Host: localhost with X-Forwarded-For is not the host', () => {
    expect(classify({ headers: { host: 'localhost:47821', 'x-forwarded-for': '203.0.113.9' }, share: null }).actor).toBe('blocked');
    expect(classify({ headers: { host: 'localhost:47821', 'x-forwarded-for': '203.0.113.9' }, share: share() }).actor).toBe('stranger');
  });
  it('not local, share open, ta_s names a live session -> a guest, with its name or null', () => {
    expect(classify({ headers: tunnel({ cookie: `ta_s=${SID}` }), share: share() })).toEqual({ actor: 'guest', sid: SID, name: 'Maya' });
    expect(classify({ headers: tunnel({ cookie: `other=1; ta_s=${SID2}` }), share: share() })).toEqual({ actor: 'guest', sid: SID2, name: null });
  });
  it('not local, share open, anything else -> a stranger', () => {
    expect(classify({ headers: tunnel(), share: share() })).toEqual({ actor: 'stranger' });
    // a cookie for a session that was dropped
    expect(classify({ headers: tunnel({ cookie: `ta_s=${SID}` }), share: share({ sessions: {} }) }).actor).toBe('stranger');
    // names that would hit the prototype are not sessions
    for (const bad of ['__proto__', 'constructor', 'toString', '', 'x'.repeat(25)])
      expect(classify({ headers: tunnel({ cookie: `ta_s=${bad}` }), share: share() }).actor).toBe('stranger');
  });
});

describe('sameOrigin', () => {
  it('equal hostnames with different ports pass', () => {
    expect(sameOrigin({ host: 'example.app:8080', origin: 'https://example.app' })).toBe(true);
    expect(sameOrigin({ host: '127.0.0.1:47821', 'x-forwarded-host': '127.0.0.1:9000', origin: 'http://127.0.0.1:9000' })).toBe(true);
  });
  it('a missing or unparseable Origin fails', () => {
    expect(sameOrigin({ host: 'example.app' })).toBe(false);
    expect(sameOrigin({ host: 'example.app', origin: '' })).toBe(false);
    expect(sameOrigin({ host: 'example.app', origin: 'null' })).toBe(false);
  });
  it('x-forwarded-host wins over host', () => {
    const h = { host: 'localhost:47821', 'x-forwarded-host': 'example.ngrok-free.app' };
    expect(sameOrigin({ ...h, origin: 'https://example.ngrok-free.app' })).toBe(true);
    expect(sameOrigin({ ...h, origin: 'http://localhost:47821' })).toBe(false);
  });
  it('another site fails', () => {
    expect(sameOrigin({ ...tunnel(), origin: 'https://evil.example' })).toBe(false);
  });
});

describe('cookieOf', () => {
  it('reads one cookie among several, with no dependency', () => {
    expect(cookieOf({ cookie: 'a=1; ta_s=xyz; b=2' }, 'ta_s')).toBe('xyz');
    expect(cookieOf({ cookie: 'ta_sx=1; ta_s="q"' }, 'ta_s')).toBe('q');
    expect(cookieOf({ cookie: 'a=1' }, 'ta_s')).toBe(null);
    expect(cookieOf({}, 'ta_s')).toBe(null);
  });
});

describe('cleanName', () => {
  it('trims and collapses whitespace, NFKC-normalised', () => {
    expect(cleanName('  Maya   Lee  ')).toEqual({ name: 'Maya Lee' });
    expect(cleanName('Ｍａｙａ')).toEqual({ name: 'Maya' }); // full-width letters
    expect(cleanName('Ma\u200Bya')).toEqual({ name: 'Maya' }); // a zero-width space is a format character
  });
  it('rejects empty, too long, and control characters only', () => {
    expect(cleanName('')).toMatchObject({ error: 'a name is 1 to 24 characters', status: 400 });
    expect(cleanName('   ')).toMatchObject({ status: 400 });
    expect(cleanName('a'.repeat(25))).toMatchObject({ status: 400 });
    expect(cleanName('a'.repeat(24))).toEqual({ name: 'a'.repeat(24) });
    expect(cleanName('\u0000\u0007\u001b\u007f')).toMatchObject({ status: 400 });
    expect(cleanName(undefined)).toMatchObject({ status: 400 });
    expect(cleanName(null)).toMatchObject({ status: 400 });
    expect(cleanName({ toString: () => 'Maya' })).toMatchObject({ status: 400 });
  });
  it('rejects each reserved name in any case', () => {
    for (const r of RESERVED) {
      for (const v of [r, r.toUpperCase(), r[0].toUpperCase() + r.slice(1), ` ${r} `]) {
        expect(cleanName(v)).toMatchObject({ error: 'that name is reserved; pick another', status: 409 });
      }
    }
  });
  it('accepts non-Latin names and counts code points, not UTF-16 units', () => {
    expect(cleanName('Zoë')).toEqual({ name: 'Zoë' });
    expect(cleanName('김민지')).toEqual({ name: '김민지' });
    const astral = '𝓜'.repeat(24); // 24 code points, 48 UTF-16 units
    expect(astral.length).toBe(48);
    expect(cleanName(astral).name).toBeTruthy();
    expect(cleanName('𝓜'.repeat(25))).toMatchObject({ status: 400 });
  });
  it("the host's name may be Host, and up to 40", () => {
    expect(cleanHostName('Host')).toEqual({ name: 'Host' });
    expect(cleanHostName('x'.repeat(40)).name).toBeTruthy();
    expect(cleanHostName('x'.repeat(41)).error).toBeTruthy();
  });
});

describe('text a file cannot hold', () => {
  it('finds half of a character anywhere in a JSON value, keys included', () => {
    expect(wellFormedText({ op: 'comment', args: { text: 'fine \ud83d\ude00' } })).toBe(true);
    expect(wellFormedText({ args: { text: 'cut \ud83d' } })).toBe(false);
    expect(wellFormedText({ args: { list: ['ok', '\ude00 tail'] } })).toBe(false);
    expect(wellFormedText({ ['k\ud83d']: 1 })).toBe(false);
    expect(wellFormedText([1, null, true, 'x'])).toBe(true);
    expect(wellFormedText('\ude00\ud83d')).toBe(false); // the two halves, the wrong way round
    expect(wellFormedText(undefined)).toBe(true);
  });
  it('a name drops it, rather than signing a row the script cannot write', () => {
    expect(cleanName('Maya\ud83d')).toEqual({ name: 'Maya' });
    expect(cleanName('\ud83d')).toMatchObject({ status: 400 });
    expect(cleanName('Maya \ud83d\ude00')).toEqual({ name: 'Maya \ud83d\ude00' });
    expect(cleanHostName('Jo\udc00seph')).toEqual({ name: 'Joseph' });
  });
});

describe('tokenMatches', () => {
  const t = '0123456789abcdef0123456789abcdef';
  it('equal, unequal, different lengths, empty', () => {
    expect(tokenMatches(t, t)).toBe(true);
    expect(tokenMatches('1123456789abcdef0123456789abcdef', t)).toBe(false);
    expect(tokenMatches(t.slice(1), t)).toBe(false);
    expect(tokenMatches(t + '0', t)).toBe(false);
    expect(tokenMatches('', t)).toBe(false);
    expect(tokenMatches('', '')).toBe(false);
    expect(tokenMatches(undefined, t)).toBe(false);
  });
});

describe('the scrubber', () => {
  it('replaces the analysis folder, then the home directory, inside nested JSON strings', () => {
    const scrub = makeScrubber({ dir: '/Users/me/study/analysis', home: '/Users/me' });
    const value = {
      root: '/Users/me/study/analysis',
      deep: { list: [{ msg: 'cannot read /Users/me/study/analysis/codebook.yaml' }, 'transcript at /Users/me/study/p1/t.md'] },
    };
    const out = JSON.parse(scrub(JSON.stringify(value)));
    expect(out).toEqual({ root: '<analysis>', deep: { list: [{ msg: 'cannot read <analysis>/codebook.yaml' }, 'transcript at ~/study/p1/t.md'] } });
  });
  it('matches paths with characters JSON escapes', () => {
    const dir = '/Users/me/My "Study"\\data\tx/analysis';
    const scrub = makeScrubber({ dir, home: ['/Users/me', '/private/Users/me'] });
    const text = JSON.stringify({ a: [`${dir}/x`, { b: `see ${dir}` }], c: '/private/Users/me/z' });
    expect(text).not.toContain(dir); // escaped in the text
    const out = JSON.parse(scrub(text));
    expect(out).toEqual({ a: ['<analysis>/x', { b: 'see <analysis>' }], c: '~/z' });
    expect(scrub(text)).not.toContain('/Users/me');
  });
  it('a home of / is ignored', () => {
    const scrub = makeScrubber({ dir: '/srv/a', home: '/' });
    expect(scrub('"/srv/a/x /etc/y"')).toBe('"<analysis>/x /etc/y"');
  });
});

describe('an error, as a guest reads it', () => {
  it('keeps the last name of any path, whatever it is under', () => {
    expect(pathless('cannot read /Volumes/study/p3-jane-doe/transcript.md: No such file')).toBe('cannot read transcript.md: No such file');
    expect(pathless('missing: ~/study/interviews/p3-jane-doe/transcript.md')).toBe('missing: transcript.md');
    expect(pathless("no file '../p1-maya-lee/video-snapshots/00-00-10.jpg'")).toBe("no file '00-00-10.jpg'");
    expect(pathless('(see <analysis>/reviews/2026-12-07-applied.jsonl).')).toBe('(see 2026-12-07-applied.jsonl).');
    expect(pathless('/a/b and /c/d/e, both')).toBe('b and e, both');
  });
  it('leaves what is not a path as it was', () => {
    for (const t of [
      'kind must be one of said/did/observed',
      'trust.definition changed since you edited it',
      'no extract E-0412',
      'open http://localhost:47821/a/b?analysis=shared',
      '3/4 of the codes, and/or the rest',
      '<analysis>/extracts.jsonl is locked by another process',
      '~/notes.md',
    ])
      expect(pathless(t)).toBe(t);
  });
  it('after the scrubber, nothing of an outside folder is left', () => {
    const scrub = makeScrubber({ dir: '/Users/me/study/analysis', home: '/Users/me' });
    const msg = "transcript T-03: cannot read '/Users/me/study/p3-jane-doe/transcript.md' (from /Users/me/study/analysis/study.yaml)";
    expect(pathless(scrub(msg))).toBe("transcript T-03: cannot read 'transcript.md' (from <analysis>/study.yaml)");
  });
});

describe('redaction of known fields', () => {
  const bundle = {
    root: '/Users/me/a',
    codes: [1],
    transcript_files: { 'T-01': { abs_path: '/Users/me/p1/t.md', frames_dir: '/Users/me/p1/video-snapshots' }, 'T-02': { abs_path: '/x', frames_dir: null } },
  };
  it('empties root, and keeps only whether frames exist when the share allows them', () => {
    expect(redactBundle(bundle, { frames: true })).toEqual({
      root: '',
      codes: [1],
      transcript_files: { 'T-01': { abs_path: null, frames_dir: 'frames' }, 'T-02': { abs_path: null, frames_dir: null } },
    });
    expect(redactBundle(bundle, { frames: false }).transcript_files['T-01']).toEqual({ abs_path: null, frames_dir: null });
    expect(bundle.root).toBe('/Users/me/a'); // the input is untouched
  });
  it('a transcript and a paper draft keep no folder: one outside the analysis folder is not the scrubber\'s to find', () => {
    const b = {
      root: '/Users/me/a',
      transcripts: [
        { id: 'T-01', path: '../p1-maya-lee/transcript.md', participant: 'P1' },
        { id: 'T-02', path: '/Volumes/study/p2/transcript.md' },
      ],
      paper: [
        { path: '/Volumes/drafts/chi/paper.tex', abs: '/Volumes/drafts/chi/paper.tex', exists: true, words: 9000 },
        { path: '../paper/sections/findings.tex', abs: '/Users/me/paper/sections/findings.tex', exists: false, words: null },
      ],
    };
    const out = redactBundle(b, { frames: true });
    expect(out.transcripts).toEqual([{ id: 'T-01', path: '', participant: 'P1' }, { id: 'T-02', path: '' }]);
    expect(out.paper).toEqual([
      { path: 'paper.tex', abs: null, exists: true, words: 9000 },
      { path: 'findings.tex', abs: null, exists: false, words: null },
    ]);
    expect(JSON.stringify(out)).not.toMatch(/Volumes|maya-lee|Users/);
    expect(b.transcripts[0].path).toBe('../p1-maya-lee/transcript.md'); // the input is untouched
    expect(b.paper[0].abs).toBe('/Volumes/drafts/chi/paper.tex');
    const t = redactTranscript({ transcript: { id: 'T-02', path: '/Volumes/study/p2/transcript.md', abs_path: '/Volumes/study/p2/transcript.md' } }, { frames: true });
    expect(t).toEqual({ transcript: { id: 'T-02', path: '', abs_path: null } });
  });
  it('a transcript payload loses its path, and its frames under --no-frames', () => {
    const p = { transcript: { id: 'T-01', abs_path: '/Users/me/p1/t.md' }, frames: { dir: '/Users/me/p1/video-snapshots', frames: [{ file: '00-00-01.jpg' }] } };
    expect(redactTranscript(p, { frames: true })).toEqual({ transcript: { id: 'T-01', abs_path: null }, frames: { dir: 'frames', frames: [{ file: '00-00-01.jpg' }] } });
    expect(redactTranscript(p, { frames: false })).toEqual({ transcript: { id: 'T-01', abs_path: null }, frames: { dir: null, frames: [] } });
  });
});

describe('gate: what each actor may reach', () => {
  const host = { actor: 'host' };
  const named = { actor: 'guest', sid: SID, name: 'Maya' };
  const unnamed = { actor: 'guest', sid: SID2, name: null };
  const stranger = { actor: 'stranger' };
  const same = tunnel({ origin: 'https://example.ngrok-free.app' });
  const data = [['POST', '/api/sync'], ['GET', '/api/data'], ['GET', '/api/transcript'], ['GET', '/api/collate'], ['GET', '/api/mermaid'], ['GET', '/api/frame'], ['GET', '/api/events']];
  const gestures = [['POST', '/api/do'], ['POST', '/api/accept'], ['POST', '/api/inbox'], ['PATCH', '/api/inbox'], ['DELETE', '/api/inbox']];
  const hostOnly = [
    ['GET', '/api/status'], ['GET', '/api/config'], ['GET', '/api/audit'], ['GET', '/api/usage'],
    ['POST', '/api/register'], ['POST', '/api/shutdown'], ['POST', '/api/open'],
    ['GET', '/api/share'], ['POST', '/api/share'], ['PATCH', '/api/share'], ['DELETE', '/api/share'],
  ];
  it('the host reaches everything', () => {
    for (const [m, p] of [...data, ...gestures, ...hostOnly, ['GET', '/api/me'], ['GET', '/'], ['GET', '/join/x']]) expect(gate(host, m, p, {})).toBe(null);
  });
  it('a named guest: data and gestures, not the host routes', () => {
    for (const [m, p] of [...data, ...gestures]) expect(gate(named, m, p, same)).toBe(null);
    for (const [m, p] of hostOnly) expect(gate(named, m, p, same)).toMatchObject({ status: 403, error: 'host only' });
  });
  it('an unnamed guest: name-required on data and gestures', () => {
    for (const [m, p] of [...data, ...gestures]) expect(gate(unnamed, m, p, same)).toMatchObject({ status: 403, code: 'name-required' });
    for (const [m, p] of hostOnly) expect(gate(unnamed, m, p, same)).toMatchObject({ status: 403 });
    expect(gate(unnamed, 'GET', '/api/me', same)).toBe(null);
    expect(gate(unnamed, 'POST', '/api/me', same)).toBe(null);
    expect(gate(unnamed, 'GET', '/', same)).toBe(null);
  });
  it('a stranger: 401 on every route, the page as 401, and /join allowed', () => {
    for (const [m, p] of [...data, ...gestures, ...hostOnly, ['GET', '/api/me'], ['POST', '/api/me'], ['GET', '/api/nope']])
      expect(gate(stranger, m, p, same)).toMatchObject({ status: 401, code: 'no-session' });
    expect(gate(stranger, 'GET', '/', same)).toEqual({ status: 401, page: true });
    expect(gate(stranger, 'GET', '/assets/index.js', same)).toEqual({ status: 401, page: true });
    expect(gate(stranger, 'GET', '/join/abc', same)).toBe(null);
  });
  it("a guest's writes need the same Origin", () => {
    const noOrigin = tunnel();
    const evil = tunnel({ origin: 'https://evil.example' });
    for (const [m, p] of [['POST', '/api/do'], ['POST', '/api/me'], ['DELETE', '/api/inbox'], ['POST', '/api/sync']]) {
      expect(gate(named, m, p, noOrigin)).toMatchObject({ status: 403, error: 'cross-origin blocked' });
      expect(gate(named, m, p, evil)).toMatchObject({ status: 403, error: 'cross-origin blocked' });
    }
    expect(gate(named, 'GET', '/api/data', noOrigin)).toBe(null);
  });
  it('unknown spellings fail closed', () => {
    for (const p of ['/api/Status', '/api/status/', '/api/%73tatus', '/api', '/api/sharex', '/api/data/']) {
      expect(routeClass('GET', p)).toBe('unknown');
      expect(gate(named, 'GET', p, same)).toMatchObject({ status: 404 });
      expect(gate(stranger, 'GET', p, same)).toMatchObject({ status: 401 });
    }
    expect(routeClass('GET', '//api/status')).toBe('page'); // never routed to the API by express either
  });
  it('after a share stopped, an old cookie or link gets 401, anything else 403', () => {
    const b = { actor: 'blocked', status: 403, error: 'cross-origin blocked', reason: 'no-share' };
    expect(gate(b, 'GET', '/api/me', tunnel({ cookie: `ta_s=${SID}` }))).toMatchObject({ status: 401 });
    expect(gate(b, 'GET', '/join/abc', tunnel())).toBe(null);
    expect(gate(b, 'GET', '/api/me', tunnel())).toMatchObject({ status: 403, error: 'cross-origin blocked' });
    const o = { ...b, reason: 'origin' };
    expect(gate(o, 'GET', '/join/abc', { host: 'localhost', origin: 'https://evil.example', cookie: `ta_s=${SID}` })).toMatchObject({ status: 403 });
  });
});

describe('the share store', () => {
  const homes = [];
  const home = () => {
    const h = fs.mkdtempSync(path.join(os.tmpdir(), 'ta-share-'));
    homes.push(h);
    return path.join(h, 'home');
  };
  afterEach(() => {
    for (const h of homes.splice(0)) fs.rmSync(h, { recursive: true, force: true });
  });

  it('writes share.json 0600 inside a 0700 home, and resumes it', () => {
    const h = home();
    const s = createShareStore({ home: h, validate: (d) => d });
    s.start({ dir: '/abs/analysis', host: 'Joseph', frames: true });
    expect(fs.statSync(h).mode & 0o777).toBe(0o700);
    expect(fs.statSync(path.join(h, 'share.json')).mode & 0o777).toBe(0o600);
    const sid = s.mint();
    expect(sid).toMatch(/^[A-Za-z0-9_-]{24}$/);
    s.setName(sid, 'Maya');
    expect(s.state.token).toMatch(/^[0-9a-f]{32}$/);
    const again = createShareStore({ home: h, validate: (d) => d });
    again.load();
    expect(again.state).toMatchObject({ active: true, dir: '/abs/analysis', host: 'Joseph', token: s.state.token });
    expect(again.session(sid)).toMatchObject({ name: 'Maya' });
    expect(fs.readdirSync(h).filter((f) => f.includes('.tmp'))).toEqual([]);
  });
  it('does not resume a share whose folder no longer validates', () => {
    const h = home();
    const s = createShareStore({ home: h, validate: (d) => d });
    s.start({ dir: '/abs/analysis', host: 'Joseph' });
    const again = createShareStore({ home: h, validate: () => null });
    again.load();
    expect(again.state).toEqual({ version: 1, host: 'Joseph', active: false });
  });
  it('after stop keeps only version, host and active: false', () => {
    const h = home();
    const s = createShareStore({ home: h });
    s.start({ dir: '/abs/analysis', host: 'Joseph' });
    s.mint();
    s.stop();
    expect(JSON.parse(fs.readFileSync(path.join(h, 'share.json'), 'utf8'))).toEqual({ version: 1, host: 'Joseph', active: false });
  });
  it('caps sessions at 50, dropping unnamed ones older than ten minutes first', () => {
    let t = Date.parse('2026-12-07T10:00:00');
    const s = createShareStore({ home: home(), now: () => t });
    s.start({ dir: '/abs/analysis', host: 'Joseph' });
    const named = s.mint();
    s.setName(named, 'Maya');
    for (let i = 0; i < 49; i++) expect(s.mint()).toBeTruthy();
    t += 5 * 60_000;
    expect(s.mint()).toBe(null); // full, and the unnamed ones are only five minutes old
    t += 6 * 60_000;
    expect(s.mint()).toBeTruthy(); // the old unnamed ones went; the named one stays
    expect(s.session(named)).toMatchObject({ name: 'Maya' });
    expect(Object.keys(s.state.sessions)).toHaveLength(2);
  });
  it('a name claimed again takes it from the session that held it, in any case', () => {
    const s = createShareStore({ home: home() });
    s.start({ dir: '/abs/analysis', host: 'Joseph' });
    const [a, b, c] = [s.mint(), s.mint(), s.mint()];
    expect(s.setName(a, 'Maya')).toEqual([]);
    expect(s.setName(c, 'Ravi')).toEqual([]);
    expect(s.setName(b, 'maya')).toEqual([a]);
    expect(s.session(a).name).toBe(null);
    expect(s.session(b).name).toBe('maya');
    expect(s.session(c).name).toBe('Ravi');
    expect(s.setName(b, 'maya')).toEqual([]); // their own name again displaces nobody
    expect(s.setName('nobody-holds-this-session-id', 'Ana')).toBe(false);
  });
  it('keeps the port the tunnel points at, and resumes with it', () => {
    const h = home();
    const s = createShareStore({ home: h });
    s.start({ dir: '/abs/analysis', host: 'Joseph', port: 51234 });
    expect(s.state.port).toBe(51234);
    const again = createShareStore({ home: h });
    expect(again.load().port).toBe(51234);
    fs.writeFileSync(path.join(h, 'share.json'), JSON.stringify({ ...s.state, port: 'eighty' }));
    expect(createShareStore({ home: h }).load().port).toBe(null);
    const other = createShareStore({ home: home() });
    other.start({ dir: '/abs/analysis', host: 'Joseph' });
    expect(other.state.port).toBe(null);
  });
  it('stopping and a new link take access away even when share.json cannot be rewritten', () => {
    const h = home();
    const logged = [];
    const s = createShareStore({ home: h, log: (m) => logged.push(m) });
    s.start({ dir: '/abs/analysis', host: 'Joseph' });
    const sid = s.mint();
    const t0 = s.state.token;
    const full = () => {
      throw new Error('ENOSPC: no space left on device');
    };
    // a new link: the disk is full, so the saved copy (old token, old sessions) is removed instead
    let spy = vi.spyOn(fs, 'writeFileSync').mockImplementation(full);
    try {
      expect(s.rotate()).toEqual([sid]);
    } finally {
      spy.mockRestore();
    }
    expect(s.unsaved).toEqual({ why: expect.stringMatching(/ENOSPC/), left: false });
    expect(s.state.token).not.toBe(t0);
    expect(s.session(sid)).toBe(null);
    expect(fs.existsSync(path.join(h, 'share.json'))).toBe(false);
    expect(createShareStore({ home: h }).load().active).toBe(false); // a restart resumes nothing
    expect(logged.join('\n')).toMatch(/could not be rewritten/);
    expect(logged.join('\n')).not.toContain(t0);

    // the next change saves again, and the disk agrees with memory once more; then a stop that
    // cannot be written leaves no session to resume
    const sid2 = s.mint();
    expect(JSON.parse(fs.readFileSync(path.join(h, 'share.json'), 'utf8')).token).toBe(s.state.token);
    expect(s.unsaved).toBe(null);
    spy = vi.spyOn(fs, 'writeFileSync').mockImplementation(full);
    try {
      expect(s.stop()).toMatchObject({ active: true, dir: '/abs/analysis' });
    } finally {
      spy.mockRestore();
    }
    expect(s.unsaved).toMatchObject({ left: false });
    expect(s.state).toEqual({ version: 1, host: 'Joseph', active: false });
    expect(s.session(sid2)).toBe(null);
    expect(createShareStore({ home: h }).load().active).toBe(false);

    // and when the disk takes it, there is nothing to report
    s.start({ dir: '/abs/analysis', host: 'Joseph' });
    s.stop();
    expect(s.unsaved).toBe(null);
  });
  it('says so when the old session could be neither rewritten nor removed: a restart would open it again', () => {
    const h = home();
    const logged = [];
    const s = createShareStore({ home: h, log: (m) => logged.push(m) });
    s.start({ dir: '/abs/analysis', host: 'Joseph' });
    const t0 = s.state.token;
    const no = (code) => () => {
      throw Object.assign(new Error(`${code}: read-only file system`), { code });
    };
    const w = vi.spyOn(fs, 'writeFileSync').mockImplementation(no('EROFS'));
    const u = vi.spyOn(fs, 'unlinkSync').mockImplementation(no('EROFS'));
    try {
      s.stop();
    } finally {
      w.mockRestore();
      u.mockRestore();
    }
    expect(s.state.active).toBe(false); // closed here and now, whatever the disk says
    expect(s.unsaved).toEqual({ why: expect.stringMatching(/EROFS/), left: true });
    expect(s.file).toBe(path.join(h, 'share.json'));
    expect(createShareStore({ home: h }).load()).toMatchObject({ active: true, token: t0 }); // which is why the host is told
    expect(logged.join('\n')).toMatch(/could not be removed either/);
  });
  it('a new link carries the settings that came with it, in the one save that cannot fail', () => {
    const h = home();
    const s = createShareStore({ home: h });
    s.start({ dir: '/abs/analysis', host: 'Joseph', frames: true, port: 5000 });
    const sid = s.mint();
    const t0 = s.state.token;
    const spy = vi.spyOn(fs, 'writeFileSync').mockImplementation(() => {
      throw new Error('ENOSPC: no space left on device');
    });
    try {
      expect(s.rotate({ host: 'Jo', frames: false, port: undefined })).toEqual([sid]);
    } finally {
      spy.mockRestore();
    }
    expect(s.state).toMatchObject({ host: 'Jo', frames: false, port: 5000 });
    expect(s.state.token).not.toBe(t0);
    expect(s.unsaved).toMatchObject({ left: false });
    // and when the disk takes it, the file holds all of it
    expect(s.rotate({ port: 6000 })).toEqual([]);
    expect(s.unsaved).toBe(null);
    expect(JSON.parse(fs.readFileSync(path.join(h, 'share.json'), 'utf8'))).toMatchObject({ host: 'Jo', frames: false, port: 6000, token: s.state.token });
  });
  it('rotate makes a new token and drops every session', () => {
    const s = createShareStore({ home: home() });
    s.start({ dir: '/abs/analysis', host: 'Joseph' });
    const t0 = s.state.token;
    const a = s.mint();
    expect(s.rotate()).toEqual([a]);
    expect(s.state.token).not.toBe(t0);
    expect(s.session(a)).toBe(null);
  });
});
