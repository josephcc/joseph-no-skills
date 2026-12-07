// Who is asking, and what they may see: the trust boundary of a shared workbench
// (plans/2026-12-07-shared-session.plan.md §4.2).
//
// The daemon binds 127.0.0.1 and a tunnel agent connects from 127.0.0.1, so the socket address
// cannot tell the host from a guest; the headers can. A request is the host's only when it is
// addressed to localhost and carries no forwarding header. Everyone else needs a cookie minted by
// `/join/<token>` while a share session is open.
//
// Everything that decides is a pure function over headers and the share object, so each row of
// the plan's tables is a unit test (test/share.test.mjs). The share store at the bottom is the one
// stateful piece; it touches only files under the workbench's own home.
//
// No express here, and nothing from server.mjs (which runs main() on import).
import { randomBytes, timingSafeEqual } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

/** Headers a tunnel adds to every request; a guest cannot remove them, so their presence can only
 *  take privilege away. This is what stops `--host-header=rewrite` from making guests look local. */
export const FORWARDING = ['x-forwarded-for', 'x-forwarded-host', 'x-forwarded-proto', 'forwarded', 'x-real-ip'];
const LOCAL_HOSTNAMES = new Set(['localhost', '127.0.0.1']);
export const COOKIE = 'ta_s';
export const RESERVED = ['user', 'agent', 'host', 'shared', 'claude', 'researcher', 'the researcher', 'you', 'system', 'everyone'];
export const MAX_SESSIONS = 50;
export const UNNAMED_TTL_MS = 10 * 60_000;
// randomBytes(18).toString('base64url') is always 24 characters of this alphabet.
const SID_RE = /^[A-Za-z0-9_-]{24}$/;
const TOKEN_RE = /^[0-9a-f]{32}$/;

const header = (headers, name) => {
  const v = headers?.[name];
  return Array.isArray(v) ? v[0] : v;
};

/** The hostname of a Host header value, lower-cased, without its port. An IPv6 literal comes back
 *  bracketed (`[::1]`), which is deliberately not a local name: only the two spellings the page is
 *  ever opened at count. Anything unparseable is '' (never local). */
export function hostnameOf(value) {
  if (typeof value !== 'string') return '';
  const v = value.trim().toLowerCase();
  if (!v) return '';
  if (v.startsWith('[')) {
    const end = v.indexOf(']');
    return end > 0 ? v.slice(0, end + 1) : '';
  }
  const i = v.indexOf(':');
  return i >= 0 ? v.slice(0, i) : v;
}

/** An Origin header's hostname, lower-cased; null when it does not parse (including `null`). */
export function originHostname(origin) {
  if (typeof origin !== 'string' || !origin) return null;
  try {
    const h = new URL(origin).hostname.toLowerCase();
    return h || null;
  } catch {
    return null;
  }
}

/** Addressed to localhost or 127.0.0.1, and no forwarding header present (even an empty one). */
export function isLocal(headers) {
  if (FORWARDING.some((h) => headers?.[h] !== undefined)) return false;
  return LOCAL_HOSTNAMES.has(hostnameOf(header(headers, 'host')));
}

/** Origin present, and its hostname equals the hostname the request was addressed to: the
 *  tunnel's public name (`x-forwarded-host`, first value) when there is one, else `Host`. Ports are
 *  not compared: a tunnel terminates TLS on 443 and talks to the daemon on another. */
export function sameOrigin(headers) {
  const oh = originHostname(header(headers, 'origin'));
  if (!oh) return false;
  const xfh = header(headers, 'x-forwarded-host');
  const target = typeof xfh === 'string' && xfh.trim() ? hostnameOf(xfh.split(',')[0]) : hostnameOf(header(headers, 'host'));
  return !!target && oh === target;
}

/** One cookie's value from the Cookie header; no dependency. Null when absent. */
export function cookieOf(headers, name) {
  const raw = header(headers, 'cookie');
  if (typeof raw !== 'string') return null;
  for (const piece of raw.split(';')) {
    const i = piece.indexOf('=');
    if (i < 0 || piece.slice(0, i).trim() !== name) continue;
    let v = piece.slice(i + 1).trim();
    if (v.length >= 2 && v.startsWith('"') && v.endsWith('"')) v = v.slice(1, -1);
    try {
      return decodeURIComponent(v);
    } catch {
      return v;
    }
  }
  return null;
}

const blocked = (reason) => ({ actor: 'blocked', status: 403, error: 'cross-origin blocked', reason });

/**
 * The plan's table, row by row:
 *   local, Origin absent or localhost / 127.0.0.1      -> host
 *   local, any other Origin                             -> blocked (today's rule)
 *   not local, no share open                            -> blocked (today's rule)
 *   not local, share open, ta_s names a live session    -> guest { sid, name }
 *   not local, share open, anything else                -> stranger
 * `reason` on a blocked answer ('origin' | 'no-share') lets the daemon answer a former guest's
 * cookie or an old link with 401 instead of 403; it never lets anything through.
 */
export function classify({ headers, share }) {
  if (isLocal(headers)) {
    const origin = header(headers, 'origin');
    if (!origin) return { actor: 'host' };
    const h = originHostname(origin);
    return h && LOCAL_HOSTNAMES.has(h) ? { actor: 'host' } : blocked('origin');
  }
  if (!share?.active) return blocked('no-share');
  const sid = cookieOf(headers, COOKIE);
  const sessions = share.sessions;
  if (sid && SID_RE.test(sid) && sessions && typeof sessions === 'object' && Object.hasOwn(sessions, sid)) {
    const s = sessions[sid];
    return { actor: 'guest', sid, name: typeof s?.name === 'string' && s.name ? s.name : null };
  }
  return { actor: 'stranger' };
}

// ---------- what each actor may reach ----------
const CLASSES = {
  me: ['GET /api/me', 'POST /api/me'],
  data: ['POST /api/sync', 'GET /api/data', 'GET /api/transcript', 'GET /api/collate', 'GET /api/mermaid', 'GET /api/frame', 'GET /api/events'],
  gesture: ['POST /api/do', 'POST /api/accept', 'POST /api/inbox', 'PATCH /api/inbox', 'DELETE /api/inbox'],
  host: ['GET /api/status', 'GET /api/config', 'GET /api/audit', 'GET /api/usage', 'POST /api/register', 'POST /api/shutdown', 'POST /api/open'],
};
const ROUTE_CLASS = new Map(Object.entries(CLASSES).flatMap(([cls, routes]) => routes.map((r) => [r, cls])));

/** 'join' | 'page' | 'me' | 'data' | 'gesture' | 'host' | 'unknown'. Paths are compared exactly (the
 *  daemon turns on case-sensitive, strict routing to match), so a spelling the table does not know
 *  is 'unknown' and refused to anyone but the host: this fails closed. */
export function routeClass(method, p) {
  const m = method === 'HEAD' ? 'GET' : String(method ?? '').toUpperCase();
  const pathname = String(p ?? '');
  if (pathname === '/api/share') return 'host';
  if (pathname.startsWith('/join/')) return 'join';
  if (pathname !== '/api' && !pathname.startsWith('/api/')) return 'page';
  return ROUTE_CLASS.get(`${m} ${pathname}`) ?? 'unknown';
}

/**
 * The plan's second table. Null when the request may go on to its route; otherwise what to answer:
 * `{ status, error, code? }`, with `page: true` when a stranger asked for a page (the 401 HTML).
 * The folder rule (a guest's `analysis` is the literal `shared`) is applied where the folder is
 * resolved, in the daemon's need().
 */
export function gate(who, method, pathname, headers) {
  const cls = routeClass(method, pathname);
  const api = cls !== 'page' && cls !== 'join';
  let actor = who.actor;
  // A former guest (their cookie) or an old link, after the share stopped: say the link is no
  // longer valid rather than "cross-origin blocked". Nothing is served either way.
  if (actor === 'blocked' && who.reason === 'no-share' && (cls === 'join' || cookieOf(headers, COOKIE))) actor = 'stranger';
  if (actor === 'host') return null;
  if (actor === 'blocked') return { status: 403, error: 'cross-origin blocked' };
  if (actor === 'stranger') {
    if (cls === 'join') return null;
    return api ? { status: 401, error: 'this link is not valid any more; ask the host for the current one', code: 'no-session' } : { status: 401, page: true };
  }
  // a guest
  if (cls === 'join' || cls === 'page') return null;
  const m = String(method ?? '').toUpperCase();
  if (m !== 'GET' && m !== 'HEAD' && !sameOrigin(headers)) return { status: 403, error: 'cross-origin blocked' };
  if (cls === 'me') return null;
  if (cls === 'host') return { status: 403, error: 'host only', code: 'host-only' };
  if (cls === 'unknown') return { status: 404, error: 'no such route' };
  if (!who.name) return { status: 403, error: 'type your name first', code: 'name-required' };
  return null;
}

// ---------- names, tokens ----------
/** Half of a surrogate pair on its own (an emoji cut in two, or `"\ud800"` in a JSON body). JSON
 *  and JavaScript carry one without complaint; the script cannot write it to a UTF-8 file, and
 *  finds that out after it has saved the change the text came with. */
const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;

/** True when no string anywhere in a JSON value (keys included) holds a lone surrogate. */
export function wellFormedText(value) {
  if (typeof value === 'string') return !LONE_SURROGATE.test(value);
  if (Array.isArray(value)) return value.every(wellFormedText);
  if (value && typeof value === 'object') return Object.entries(value).every(([k, v]) => !LONE_SURROGATE.test(k) && wellFormedText(v));
  return true;
}

const nameShape = (raw) =>
  (typeof raw === 'string' || typeof raw === 'number' ? String(raw) : '')
    .replace(new RegExp(LONE_SURROGATE, 'g'), '')
    .normalize('NFKC')
    .replace(/[\p{Cc}\p{Cf}]/gu, '')
    .replace(/\s+/gu, ' ')
    .trim();

/** A guest's name: NFKC; control and format characters deleted; whitespace runs collapsed;
 *  trimmed; 1 to 24 code points; not a reserved word in any case. `status` is the HTTP answer the
 *  daemon gives for the error. Anything that is not a string (or a number) is empty: a missing
 *  `name` must not become the name "undefined". */
export function cleanName(raw) {
  const name = nameShape(raw);
  const n = [...name].length;
  if (n < 1 || n > 24) return { error: 'a name is 1 to 24 characters', status: 400, code: 'name-invalid' };
  if (RESERVED.includes(name.toLowerCase())) return { error: 'that name is reserved; pick another', status: 409, code: 'name-reserved' };
  return { name };
}

/** The host's name (`share --as`): the same shaping, 1 to 40 code points (ta.py's clean_who), and no
 *  reserved list, since `Host` is the script's own last-resort default. */
export function cleanHostName(raw) {
  const name = nameShape(raw);
  const n = [...name].length;
  if (n < 1 || n > 40) return { error: "the host's name is 1 to 40 characters", status: 400 };
  return { name };
}

/** Constant time over equal lengths; false on any length mismatch, on empty, on non-strings. */
export function tokenMatches(given, token) {
  if (typeof given !== 'string' || typeof token !== 'string' || !given || !token) return false;
  const a = Buffer.from(given, 'utf8');
  const b = Buffer.from(token, 'utf8');
  if (a.length !== b.length) return false;
  return timingSafeEqual(a, b);
}

// ---------- what a guest receives ----------
const jsonEscaped = (s) => JSON.stringify(String(s)).slice(1, -1);

/**
 * The path scrubber, over serialised JSON text: the analysis folder's real path becomes
 * `<analysis>`, then the home directory becomes `~`. The paths are JSON-escaped the same way the
 * text was, so a path is caught wherever it turns up (an error, a memo, a result line). `home` may
 * be a list (os.homedir() and its realpath, when they differ). A home of `/` is ignored.
 */
export function makeScrubber({ dir, home }) {
  const pairs = [];
  if (typeof dir === 'string' && dir.length > 1) pairs.push([jsonEscaped(dir), '<analysis>']);
  // the longest spelling first: `/private/Users/me` must not become `/private~`
  const homes = [...new Set([home].flat())].filter((h) => typeof h === 'string' && h.length > 1).sort((a, b) => b.length - a.length);
  for (const h of homes) pairs.push([jsonEscaped(h), '~']);
  return (text) => {
    let t = String(text);
    for (const [from, to] of pairs) if (t.includes(from)) t = t.split(from).join(to);
    return t;
  };
}

const baseName = (p) => String(p ?? '').split(/[\\/]/).filter(Boolean).pop() ?? '';

/** An error's text for a guest: any path of two or more folders keeps its last name only. The
 *  script words a failure with the file it could not read, and a transcript's folder (often a
 *  participant's name) is under neither the analysis folder nor, on another volume, the home
 *  directory, so the scrubber leaves it. A path starts at `/`, `~/`, `./`, `../` or `<analysis>/`
 *  with nothing wordlike before it: `said/did/observed` and `http://host/a/b` are left alone. */
export function pathless(text) {
  return String(text).replace(/(?<![\w.:/~>])(?:~|<analysis>|\.{1,2})?\/(?:[^\s/'"`]+\/)+[^\s/'"`]+/g, (m) => baseName(m.replace(/[)\].,;:]+$/, '')) + (/[)\].,;:]+$/.exec(m)?.[0] ?? ''));
}

/** Known fields in the bundle: `root` is emptied; a transcript's `path` is emptied (the folder it
 *  sits in is often a participant's name); a paper draft keeps its file name only; each
 *  transcript_files entry keeps only whether frames exist, and only when the share allows frames.
 *  The text scrubber cannot do this: it knows the analysis folder and the home directory, and a
 *  relative path or one on another volume is neither. A shallow copy; the input is not touched. */
export function redactBundle(bundle, view) {
  if (!bundle || typeof bundle !== 'object') return bundle;
  const out = { ...bundle, root: '' };
  if (Array.isArray(bundle.transcripts)) {
    out.transcripts = bundle.transcripts.map((t) => (t && typeof t === 'object' && 'path' in t ? { ...t, path: '' } : t));
  }
  if (Array.isArray(bundle.paper)) {
    out.paper = bundle.paper.map((p) => (p && typeof p === 'object' ? { ...p, path: baseName(p.path), abs: null } : p));
  }
  const tf = bundle.transcript_files;
  if (tf && typeof tf === 'object') {
    out.transcript_files = Object.fromEntries(
      Object.entries(tf).map(([tid, f]) => [tid, { abs_path: null, frames_dir: view?.frames && f?.frames_dir ? 'frames' : null }]),
    );
  }
  return out;
}

/** Known fields in a transcript payload: no absolute path; the frames folder only as "frames"; and
 *  no frame list at all when the share was opened with --no-frames. */
export function redactTranscript(payload, view) {
  if (!payload || typeof payload !== 'object') return payload;
  const out = { ...payload };
  if (payload.transcript && typeof payload.transcript === 'object') {
    out.transcript = { ...payload.transcript, abs_path: null, ...('path' in payload.transcript ? { path: '' } : {}) };
  }
  if (payload.frames && typeof payload.frames === 'object') {
    out.frames = { ...payload.frames, dir: view?.frames && payload.frames.dir ? 'frames' : null };
    if (!view?.frames) out.frames.frames = [];
  }
  return out;
}

// ---------- the 401 / 429 pages ----------
const smallPage = (title, text) =>
  `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">` +
  `<meta name="referrer" content="no-referrer"><title>${title}</title><style>body{font:16px/1.5 system-ui,sans-serif;color:#222;` +
  `display:flex;min-height:90vh;align-items:center;justify-content:center;margin:0}main{max-width:28em;padding:2em;text-align:center}` +
  `h1{font-size:1.25em;font-weight:600}</style></head><body><main><h1>${title}</h1><p>${text}</p></main></body></html>`;
export const NOT_VALID_PAGE = smallPage('This link is not valid any more', 'Ask the host for the current one.');
export const FULL_PAGE = smallPage('This session is full', 'Too many people have opened this link. Ask the host for a new one.');

// ---------- the share session ----------
/** `2026-12-07T09:41:03`, local time: the format the script writes, and one Date.parse reads back
 *  as local time. */
export function localStamp(d = new Date()) {
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/** Write a file under the workbench home: a fresh temporary file (0600) and a rename, so a reader
 *  never sees half of it and a crash never leaves a truncated share.json. The home is made 0700. */
export function writePrivate(home, file, text) {
  fs.mkdirSync(home, { recursive: true, mode: 0o700 });
  try {
    fs.chmodSync(home, 0o700);
  } catch {
    /* not ours to change; the files are still 0600 */
  }
  const tmp = `${file}.tmp-${process.pid}-${randomBytes(4).toString('hex')}`;
  fs.writeFileSync(tmp, text, { mode: 0o600, flag: 'wx' });
  try {
    fs.renameSync(tmp, file);
  } catch (e) {
    try {
      fs.unlinkSync(tmp);
    } catch {
      /* ignore */
    }
    throw e;
  }
}

/**
 * The one share session, in memory and mirrored to `<home>/share.json` on every change.
 * `validate(dir)` is the daemon's validateAnalysis: a resumed session must still point at a folder
 * with a study.yaml. Session ids and the token are never logged.
 */
export function createShareStore({ home, validate = (d) => d, now = () => Date.now(), log = () => {} }) {
  const file = path.join(home, 'share.json');
  let state = { version: 1, host: null, active: false };

  // What the disk does not hold of the last stop or new link: null, or `{ why, left }`. Any later
  // save that succeeds clears it, since the file then says what memory says.
  let unsaved = null;
  const save = () => {
    writePrivate(home, file, JSON.stringify(state, null, 2) + '\n');
    unsaved = null;
  };
  // Taking access away must not depend on the disk. The session is already closed (or its link
  // replaced) in memory when this runs; if that cannot be written, the saved copy is removed, so a
  // restart finds no session rather than the old link and its cookies. If even that fails, the
  // old session is still on disk and a restart would open it again: `left` says so, and the host
  // is told to delete the file.
  const saveRevocation = () => {
    try {
      save();
    } catch (e) {
      const why = String(e?.message ?? e);
      log(`share.json could not be rewritten (${why}); removing it so the old link cannot resume`);
      let left = false;
      try {
        fs.unlinkSync(file);
      } catch (e2) {
        if (e2?.code !== 'ENOENT') {
          left = true;
          log(`share.json could not be removed either (${e2?.message ?? e2}); delete ${file} by hand`);
        }
      }
      unsaved = { why, left };
    }
  };
  const inactive = (host) => ({ version: 1, host: typeof host === 'string' && host ? host : null, active: false });

  function load() {
    let raw;
    try {
      raw = JSON.parse(fs.readFileSync(file, 'utf8'));
    } catch {
      return state;
    }
    if (!raw || typeof raw !== 'object' || raw.version !== 1) return state;
    const host = typeof raw.host === 'string' && raw.host ? raw.host : null;
    if (!raw.active) {
      state = inactive(host);
      return state;
    }
    const dir = validate(raw.dir);
    if (!dir || typeof raw.token !== 'string' || !TOKEN_RE.test(raw.token)) {
      log('the saved share session does not resume (its folder no longer validates); it is closed');
      state = inactive(host);
      save();
      return state;
    }
    const sessions = {};
    if (raw.sessions && typeof raw.sessions === 'object') {
      for (const [sid, s] of Object.entries(raw.sessions)) {
        if (!SID_RE.test(sid) || !s || typeof s !== 'object') continue;
        sessions[sid] = { name: typeof s.name === 'string' && s.name ? s.name : null, joined_at: typeof s.joined_at === 'string' ? s.joined_at : localStamp(new Date(now())) };
      }
    }
    state = {
      version: 1,
      host,
      active: true,
      dir,
      token: raw.token,
      frames: raw.frames !== false,
      started_at: typeof raw.started_at === 'string' ? raw.started_at : localStamp(new Date(now())),
      url: typeof raw.url === 'string' ? raw.url : null,
      ngrok_pid: Number.isInteger(raw.ngrok_pid) ? raw.ngrok_pid : null,
      // the port the daemon was listening on, which is where the tunnel still points after a restart
      port: Number.isInteger(raw.port) && raw.port > 0 && raw.port < 65536 ? raw.port : null,
      sessions,
    };
    return state;
  }

  const newToken = () => randomBytes(16).toString('hex');

  return {
    get state() {
      return state;
    },
    load,
    save,
    /** Open a share on `dir`. The caller has already refused a second folder (409). */
    start({ dir, host, frames, port = null }) {
      state = {
        version: 1,
        host: host ?? state.host ?? null,
        active: true,
        dir,
        token: newToken(),
        frames: frames ?? true,
        started_at: localStamp(new Date(now())),
        url: null,
        ngrok_pid: null,
        port: Number.isInteger(port) && port > 0 ? port : null,
        sessions: {},
      };
      save();
    },
    /** Change what an open share says about itself. Only the keys given move. */
    update(fields) {
      if (!state.active) return;
      for (const [k, v] of Object.entries(fields)) if (v !== undefined) state[k] = v;
      save();
    },
    /** A new link: a new token, and every session dropped. Returns the dropped session ids. Never
     *  throws: `unsaved` (see saveRevocation) says what the disk does not hold, or is null.
     *  `fields` are settings that change in the same step (as `update` would set them): they are
     *  written with the new token, so no save that can fail stands between the request and it. */
    rotate(fields = {}) {
      const dropped = Object.keys(state.sessions ?? {});
      for (const [k, v] of Object.entries(fields)) if (v !== undefined) state[k] = v;
      state.token = newToken();
      state.sessions = {};
      saveRevocation();
      return dropped;
    },
    /** End the session; only the host's name is kept, so their rows stay signed when alone. Never
     *  throws, for the same reason. */
    stop() {
      const was = state;
      state = inactive(state.host);
      saveRevocation();
      return was;
    },
    /** What the disk does not hold of the last stop or new link: `{ why, left }`, where `left`
     *  means the old session's file is still there. Null when the disk agrees with memory. */
    get unsaved() {
      return unsaved;
    },
    /** Where the session is kept, for a message that asks the host to delete it. */
    file,
    /** Remember the host's name outside a share (POST /api/share sets it; it outlives the share). */
    setHost(name) {
      state.host = name;
      save();
    },
    /** A new unnamed session, or null when the session is full (50) even after dropping unnamed
     *  sessions older than ten minutes (a link preview bot takes one it never names). */
    mint() {
      if (!state.active) return null;
      const t = now();
      if (Object.keys(state.sessions).length >= MAX_SESSIONS) {
        for (const [sid, s] of Object.entries(state.sessions)) {
          const joined = Date.parse(s.joined_at);
          if (!s.name && !(t - joined < UNNAMED_TTL_MS)) delete state.sessions[sid];
        }
        if (Object.keys(state.sessions).length >= MAX_SESSIONS) {
          save();
          return null;
        }
      }
      const sid = randomBytes(18).toString('base64url');
      state.sessions[sid] = { name: null, joined_at: localStamp(new Date(t)) };
      save();
      return sid;
    },
    session(sid) {
      return state.active && sid && Object.hasOwn(state.sessions, sid) ? state.sessions[sid] : null;
    },
    /** Name a session. Any other session holding that name (in any case) loses it: the daemon has
     *  already refused the name if one of them is connected, so those left are the same person's
     *  earlier browser, or someone who typed the same name a moment before and has not connected
     *  yet. Either is asked for a name again, and no two sessions ever sign as one. Returns the
     *  session ids that lost the name, or false when `sid` is not a session. */
    setName(sid, name) {
      const s = this.session(sid);
      if (!s) return false;
      const lower = String(name).toLowerCase();
      const displaced = [];
      for (const [other, o] of Object.entries(state.sessions)) {
        if (other !== sid && typeof o.name === 'string' && o.name.toLowerCase() === lower) {
          o.name = null;
          displaced.push(other);
        }
      }
      s.name = name;
      save();
      return displaced;
    },
  };
}
