// thematic-analysis review workbench — one long-running local daemon serving many
// analysis folders, keyed by ?analysis=<abs path>.
//
//   node server.mjs <analysis-dir> [--params "view=transcript&t=T-07"] [--no-open]
//   node server.mjs --status        JSON status of the running daemon
//   node server.mjs --stop          stop the daemon, remove the pidfile
//   node server.mjs --serve         [internal] run the daemon
//
// Environment overrides, read here and by ta.py, so tests and dry runs never touch the real
// daemon: TA_WORKBENCH_PORT (default 47821; 0 asks the kernel), TA_WORKBENCH_PIDFILE
// (/tmp/ta-workbench.json), TA_WORKBENCH_LOG (/tmp/ta-workbench.log), TA_WORKBENCH_HOME
// (~/.ta-workbench: share.json, usage.json, checkpoints/). Tests also shorten three intervals:
// TA_WORKBENCH_CHECKPOINT_MS, TA_WORKBENCH_PIDFILE_CHECK_MS and TA_WORKBENCH_KEEPALIVE_MS.
//
// The browser never writes a data file. Every gesture it makes is one operation
// appended to <analysis>/inbox.jsonl, and `ta.py apply` is the only thing that
// touches study.yaml / codebook.yaml / extracts.jsonl / themes.yaml. Everything the
// page displays that is *computed* comes from `ta.py --json`, so a number is never
// derived twice.
//
// A share session (plans/2026-12-07-shared-session.plan.md) lets four guests in through a tunnel:
// who is asking is decided in share.mjs, the bundle is computed once per folder and sent as the
// parts that moved by hub.mjs, and what goes through the tunnel is counted by meter.mjs.
//
// `express` is imported lazily inside runServer(): on a first run this file executes
// *before* the dependencies are installed (installing them is one of its jobs), and a
// top-level import of a missing package fails the whole module. The modules imported below use
// only Node's own.
import { execFile, execFileSync, spawn } from 'node:child_process';
import { createHash, randomBytes } from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { gzip as gzipCb } from 'node:zlib';
import { createHub } from './hub.mjs';
import { createMeter, limitsFrom } from './meter.mjs';
import {
  COOKIE,
  FULL_PAGE,
  NOT_VALID_PAGE,
  classify,
  cleanHostName,
  cleanName,
  createShareStore,
  gate,
  isLocal,
  makeScrubber,
  pathless,
  tokenMatches,
  wellFormedText,
} from './share.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SKILL_ROOT = path.resolve(__dirname, '..');
const TA = path.join(SKILL_ROOT, 'scripts', 'ta.py');
const CONFIG_PATH = path.join(SKILL_ROOT, 'app', 'config.json');
const ENV = process.env;
const PIDFILE = ENV.TA_WORKBENCH_PIDFILE || '/tmp/ta-workbench.json';
const LOGFILE = ENV.TA_WORKBENCH_LOG || '/tmp/ta-workbench.log';
const HOME = ENV.TA_WORKBENCH_HOME || path.join(os.homedir(), '.ta-workbench');
// A fixed default so a review document can link to the workbench without knowing a
// kernel-assigned port; if it is taken we fall back and record what we actually got.
const DEFAULT_PORT = 47821;
const PORT = (() => {
  const v = ENV.TA_WORKBENCH_PORT;
  if (v === undefined || v === '') return DEFAULT_PORT;
  const n = Number(v);
  return Number.isInteger(n) && n >= 0 && n < 65536 ? n : DEFAULT_PORT;
})();
// While a share is open, a checkpoint every five minutes when the shared folder moved (§4.6).
// The override exists so the integration test can see the schedule fire.
const CHECKPOINT_MS = Number(ENV.TA_WORKBENCH_CHECKPOINT_MS) > 0 ? Number(ENV.TA_WORKBENCH_CHECKPOINT_MS) : 5 * 60_000;
// how often an open event stream says it is alive (the page allows for two and a half of these)
const KEEPALIVE_MS = Number(ENV.TA_WORKBENCH_KEEPALIVE_MS) > 0 ? Number(ENV.TA_WORKBENCH_KEEPALIVE_MS) : 20_000;
// A read (bundle, transcript, collate, map) that has not answered in two minutes is wedged; a
// gesture is never given a timeout, since killing a writer mid-save is the one thing worse.
const READ_TIMEOUT_MS = 120_000;
const FRAME_RE = /^(?:exact-)?\d{2}-\d{2}-\d{2}\.(?:jpg|jpeg|png|webp)$/i;
const LOCK_STALE_MS = 10_000;
// Mirrors CLAIM_STALE_MINUTES in ta.py: after this, a claim from a dead `apply` is one the
// researcher may discard from the drawer.
const CLAIM_STALE_MS = 15 * 60_000;
const gzipAsync = promisify(gzipCb);

const readConfig = () => {
  try {
    return JSON.parse(fs.readFileSync(CONFIG_PATH, 'utf8'));
  } catch {
    return { editorCommand: 'zed {path}:{line}:{col}' };
  }
};
const readPidfile = () => {
  try {
    return JSON.parse(fs.readFileSync(PIDFILE, 'utf8'));
  } catch {
    return null;
  }
};
const clearPidfile = () => {
  try {
    fs.unlinkSync(PIDFILE);
  } catch {
    /* ignore */
  }
};
// written whole (a temporary file and a rename): a test or the CLI polling for it never reads half
const writePidfile = (rec) => {
  const tmp = `${PIDFILE}.tmp-${process.pid}`;
  fs.writeFileSync(tmp, JSON.stringify(rec));
  fs.renameSync(tmp, PIDFILE);
};
/** Whether a process with this pid exists. One we may not signal (EPERM) exists all the same. */
const pidAlive = (pid) => {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return e?.code === 'EPERM';
  }
};
const log = (msg) => console.log(`[ta-workbench] ${new Date().toISOString()} ${msg}`);

// ---------- trust boundary ----------
// An analysis folder is one that holds study.yaml. Symlinks are resolved first, so a
// link pointing somewhere else cannot smuggle a different directory past the check.
function validateAnalysis(p) {
  if (typeof p !== 'string' || !p) return null;
  try {
    const real = fs.realpathSync(path.resolve(p));
    if (!fs.statSync(real).isDirectory()) return null;
    if (!fs.existsSync(path.join(real, 'study.yaml'))) return null;
    return real;
  } catch {
    return null;
  }
}

// A file the daemon may read on behalf of a page: it must sit inside `dir` after both
// paths are resolved. Used for transcripts, frame images and the built page.
function insideDir(dir, file) {
  try {
    const base = fs.realpathSync(dir);
    const target = fs.realpathSync(path.resolve(base, file));
    return target === base || target.startsWith(base + path.sep) ? target : null;
  } catch {
    return null;
  }
}

// ---------- ta.py ----------
let runner = null; // 'uv' | 'python3', decided once and reused
function taArgv(dir, args) {
  if (runner === 'python3') return ['python3', [TA, '-d', dir, ...args]];
  return ['uv', ['run', '--quiet', TA, '-d', dir, ...args]];
}

function taSyncProbe() {
  for (const cand of ['uv', 'python3']) {
    try {
      execFileSync(cand, ['--version'], { stdio: 'ignore' });
      return cand;
    } catch {
      /* next */
    }
  }
  return null;
}

function runTa(dir, args, { json = true, timeout = 0 } = {}) {
  if (runner === null) {
    runner = taSyncProbe();
    if (runner === null) return Promise.reject(new Error('neither uv nor python3 is on PATH; the workbench needs one to run ta.py'));
  }
  const [bin, argv] = taArgv(dir, args);
  return new Promise((resolve, reject) => {
    execFile(bin, argv, { maxBuffer: 64 * 1024 * 1024, cwd: dir, timeout }, (err, stdout, stderr) => {
      // ta.py exits non-zero to report findings (validate/verify/apply), so a non-zero
      // exit with usable stdout is a result, not a failure.
      if (err && !stdout) return reject(new Error((stderr || String(err)).trim().slice(0, 4000)));
      if (!json) return resolve(stdout);
      try {
        resolve(JSON.parse(stdout));
      } catch (e) {
        reject(new Error(`ta.py ${args[0]} did not return JSON: ${(stderr || stdout || String(e)).slice(0, 2000)}`));
      }
    });
  });
}

// ---------- the inbox: the one file the browser can change ----------
// The same create-exclusive lockfile protocol ta.py uses — same filename, same
// {pid, token, at} contents, same two rules — so the daemon and the script can never
// interleave a read-modify-write on the inbox: a lock is stolen only when it is stale AND
// its owner is gone, and released only by the process whose token is in the file.
// Tolerates a lockfile written by the first version of this protocol (a bare pid).
const lockHolder = (file) => {
  let text;
  try {
    text = fs.readFileSync(file, 'utf8').trim();
  } catch {
    return {};
  }
  try {
    const parsed = JSON.parse(text || '{}');
    if (typeof parsed === 'number') return { pid: parsed };
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return /^\d+$/.test(text) ? { pid: Number(text) } : {};
  }
};

const alive = (pid) => {
  if (!pid || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (e) {
    return e.code === 'EPERM'; // someone else's process, but it exists
  }
};

async function withInboxLock(dir, fn) {
  const lock = path.join(dir, '.inbox.lock');
  const token = randomBytes(8).toString('hex');
  const deadline = Date.now() + 5000;
  for (;;) {
    try {
      fs.writeFileSync(lock, JSON.stringify({ pid: process.pid, token, at: new Date().toISOString() }), { flag: 'wx' });
      break;
    } catch (e) {
      if (e.code !== 'EEXIST') throw e;
      let age = Infinity;
      try {
        age = Date.now() - fs.statSync(lock).mtimeMs;
      } catch (err) {
        if (err.code === 'ENOENT') continue; // vanished between the two calls; try again
      }
      const holder = lockHolder(lock);
      if (age > LOCK_STALE_MS && !alive(Number(holder.pid))) {
        // Rename, don't unlink: renaming is atomic, so of two contenders that both saw the
        // stale file only one wins, and the loser cannot delete the winner's fresh lock.
        const aside = `${lock}.stale-${token}`;
        try {
          fs.renameSync(lock, aside);
          fs.unlinkSync(aside);
        } catch {
          /* someone else won the rename */
        }
        continue;
      }
      if (Date.now() > deadline)
        throw new Error(`the inbox is locked by another process${holder.pid ? ` (pid ${holder.pid})` : ''}; try again in a moment`);
      await new Promise((r) => setTimeout(r, 40));
    }
  }
  try {
    return await fn();
  } finally {
    const holder = fs.existsSync(lock) ? lockHolder(lock) : null;
    if (!holder || holder.token === token) {
      try {
        fs.unlinkSync(lock);
      } catch {
        /* ignore */
      }
    }
  }
}

// A line that will not parse is kept as `{__raw}` rather than dropped: the daemon rewrites
// this file on undo and on resolve, and a hand-edited or truncated line must survive that so
// `ta.py inbox` can still report it. Mirrors read_inbox/write_inbox in the script.
const readJsonl = (file) => {
  try {
    return fs
      .readFileSync(file, 'utf8')
      .split('\n')
      .filter((l) => l.trim())
      .map((l) => {
        try {
          return JSON.parse(l);
        } catch {
          return { __raw: l };
        }
      });
  } catch {
    return [];
  }
};

const serializeRow = (o) => (o && typeof o.__raw === 'string' ? o.__raw : JSON.stringify(o));
// Through a temporary file and a rename, as ta.py's write_inbox does (same name, and both write
// only under .inbox.lock): a `bundle` reading meanwhile sees the old inbox or the new one, never
// half of it (F-14).
const writeJsonl = (file, rows) => {
  const tmp = `${file}.tmp`;
  fs.writeFileSync(tmp, rows.map(serializeRow).join('\n') + (rows.length ? '\n' : ''), 'utf8');
  fs.renameSync(tmp, file);
};

// Mirrors ta.py's next_op_id: the highest op-N across the inbox, every applied log and every
// rejected log (a rejected proposal leaves the inbox for reviews/<date>-rejected.jsonl, and its
// number is spent). Ids are never reused, so this also reads the raw text of a line that would
// not parse, since a truncated `{"id":"op-0042"...` still spent that number.
function nextOpId(dir) {
  let top = 0;
  const pools = [readJsonl(path.join(dir, 'inbox.jsonl'))];
  const reviews = path.join(dir, 'reviews');
  try {
    for (const f of fs.readdirSync(reviews))
      if (f.endsWith('-applied.jsonl') || f.endsWith('-rejected.jsonl')) pools.push(readJsonl(path.join(reviews, f)));
  } catch {
    /* no reviews dir yet */
  }
  for (const pool of pools) {
    for (const o of pool) {
      const m = /^op-(\d+)$/.exec(String(o.id ?? ''));
      if (m) top = Math.max(top, Number(m[1]));
      if (typeof o.__raw === 'string') {
        for (const raw of o.__raw.matchAll(/op-(\d+)/g)) top = Math.max(top, Number(raw[1]));
      }
    }
  }
  return `op-${String(top + 1).padStart(4, '0')}`;
}

// Local time to the minute, which is how the script stamps its own rows (`applied_at`, a proposal's
// `at`). A thread stamped in UTC read hours off beside them on anyone's screen.
const nowStamp = () => {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
};

// An error with the HTTP answer it should get; fail() reads `status` and `code`.
const httpError = (status, message, code) => Object.assign(new Error(message), { status, code });

// ===================================================================
// DAEMON
// ===================================================================
async function runServer() {
  const { default: express } = await import('express');
  const app = express();
  // Paths are matched exactly, so the access table in share.mjs (which compares exact paths)
  // and the router can never disagree about which route a request reaches.
  app.set('case sensitive routing', true);
  app.set('strict routing', true);
  app.set('etag', false);
  app.disable('x-powered-by');

  const store = createShareStore({ home: HOME, validate: validateAnalysis, log });
  store.load();
  const meter = createMeter({ home: HOME, limits: () => limitsFrom(readConfig()), log });

  // The guest path scrubber, per shared folder: that folder becomes <analysis>, then the home
  // directory becomes ~ (both spellings, when the home is behind a symlink).
  const homes = (() => {
    const h = os.homedir();
    try {
      const real = fs.realpathSync(h);
      return real === h ? [h] : [h, real];
    } catch {
      return [h];
    }
  })();
  const scrubbers = new Map();
  const scrubberFor = (dir) => {
    const key = dir ?? '';
    if (!scrubbers.has(key)) scrubbers.set(key, makeScrubber({ dir, home: homes }));
    return scrubbers.get(key);
  };
  const sharedDir = () => (store.state.active ? store.state.dir : null);

  // ---------- answers ----------
  // Anything sent to someone other than the host passes through the scrubber, errors included.
  const reply = (req, res, status, body) => {
    if (res.headersSent) return;
    if (req.ta?.actor === 'host') return res.status(status).json(body);
    // the folder this request was resolved against, so a share stopping mid-request changes nothing
    res.status(status).type('application/json').send(scrubberFor(req.taDir ?? sharedDir())(JSON.stringify(body)));
  };
  const sendPage = (res, status, html) => {
    res.status(status);
    res.set('Cache-Control', 'no-store');
    res.set('Referrer-Policy', 'no-referrer');
    res.type('text/html').send(html);
  };
  // `gzip;q=0` is a client declining it
  const acceptsGzip = (req) => /\bgzip\b(?!\s*;\s*q=0(\.0*)?\s*(,|$))/i.test(String(req.headers['accept-encoding'] ?? ''));
  // JSON text already serialised (and scrubbed) by the hub: gzipped when the request allows it.
  const sendJsonText = async (req, res, text, gz) => {
    if (res.headersSent) return;
    res.set('Content-Type', 'application/json; charset=utf-8');
    res.set('Vary', 'Accept-Encoding');
    if (!res.get('Cache-Control')) res.set('Cache-Control', 'no-store');
    if (acceptsGzip(req)) {
      const body = await (gz ? gz() : gzipAsync(Buffer.from(text, 'utf8')));
      if (res.headersSent) return;
      res.set('Content-Encoding', 'gzip');
      res.status(200).end(body);
    } else {
      res.status(200).end(Buffer.from(text, 'utf8'));
    }
  };

  // A missing or mistyped target is the caller's problem (4xx); anything else is ours.
  const fail = (req, res) => (e) => {
    const msg = String(e?.message ?? e);
    let status;
    let code;
    if (Number.isInteger(e?.status)) {
      status = e.status;
      code = typeof e.code === 'string' ? e.code : undefined;
    } else {
      status = /^no (pending operation|operation|such|staged operation)/.test(msg)
        ? 404
        : /is a .* operation, not a comment thread|^bad | is a thread: /.test(msg)
          ? 400
          : /locked by another process/.test(msg)
            ? 409 // a conflict the caller should simply retry
            : 500;
    }
    // For anyone but the host: the folder's and the home's own paths go in reply(); what is left of
    // any other path (a transcript beside the analysis folder, a draft on another volume) goes here.
    const shown = req.ta?.actor === 'host' ? msg : pathless(scrubberFor(req.taDir ?? sharedDir())(msg));
    reply(req, res, status, code ? { error: shown, code } : { error: shown });
  };

  // ---------- the meter, then who is asking ----------
  // Counted before anything can refuse: a refused request through the tunnel still spent one of
  // the month's requests.
  app.use((req, res, next) => {
    if (!isLocal(req.headers)) res.locals.meter = meter.track(req, res);
    next();
  });
  // Classification happens once, here, and is stored on the request; need() resolves the folder
  // from it, so no route can forget to hold a guest to the shared folder.
  const refuse = (req, res, refusal) => {
    if (refusal.page) return sendPage(res, refusal.status, NOT_VALID_PAGE);
    reply(req, res, refusal.status, refusal.code ? { error: refusal.error, code: refusal.code } : { error: refusal.error });
  };
  app.use((req, res, next) => {
    req.ta = classify({ headers: req.headers, share: store.state });
    const refusal = gate(req.ta, req.method, req.path, req.headers);
    if (!refusal) return next();
    refuse(req, res, refusal);
  });
  app.use(express.json({ limit: '4mb' }));
  // A body takes as long to arrive as its sender likes. A guest was admitted when the headers
  // came; by now the share may have been stopped, its link replaced, or another folder shared in
  // its place, and `shared` would resolve to that one. So a guest is classified again here, and
  // goes on only as the same session of the share that is open now. From here to the route's own
  // need() nothing waits, so the folder a guest reaches is the one this decision was made for.
  const NO_SESSION = { status: 401, error: 'this link is not valid any more; ask the host for the current one', code: 'no-session' };
  app.use((req, res, next) => {
    if (req.ta.actor === 'guest') {
      const again = classify({ headers: req.headers, share: store.state });
      const refusal = again.actor === 'guest' && again.sid === req.ta.sid ? gate(again, req.method, req.path, req.headers) : NO_SESSION;
      if (refusal) return refuse(req, res, refusal);
      req.ta = again;
    }
    // Half of a surrogate pair travels through JSON, and the script cannot write it to a UTF-8
    // file: it would find that out after saving the change. Nobody's text may hold one.
    if (req.body && typeof req.body === 'object' && !wellFormedText(req.body))
      return reply(req, res, 400, { error: 'that text holds half of a character (a cut emoji, perhaps); retype it', code: 'bad-text' });
    next();
  });

  const folders = new Map(); // abs dir -> {lastSeen}
  const register = (dir) => folders.set(dir, { lastSeen: Date.now() });
  // The folder a request works in. A guest's is always the literal `shared`, resolved to the share's
  // folder; the host may say `shared` too while a share is open, or name any analysis folder.
  const need = (req, res, where = 'query') => {
    const raw = where === 'query' ? req.query.analysis : req.body?.analysis;
    const host = req.ta?.actor === 'host';
    if (!host || raw === 'shared') {
      if (raw !== 'shared') {
        reply(req, res, 403, { error: 'guests work in the shared folder only', code: 'shared-only' });
        return null;
      }
      const dir = sharedDir() ? validateAnalysis(sharedDir()) : null;
      if (!dir) {
        reply(req, res, host ? 400 : 410, { error: host ? 'no share session is open' : 'the shared folder is not available', code: 'no-share' });
        return null;
      }
      req.taDir = sharedDir();
      register(dir);
      return dir;
    }
    const dir = validateAnalysis(raw);
    if (!dir) {
      reply(req, res, 400, { error: 'not an analysis folder (no study.yaml)' });
      return null;
    }
    register(dir);
    return dir;
  };
  const audienceOf = (req) => (req.ta?.actor === 'guest' ? 'guest' : 'host');
  // The name a row is signed with: the guest's, or the host's remembered one, or none. Never the
  // request body's (rule 3).
  const whoOf = (req) => (req.ta?.actor === 'guest' ? req.ta.name : store.state.host ?? null);

  // ---------- the gesture queue ----------
  // One gesture at a time per analysis folder, in arrival order: two tabs, or one tab's
  // composite gesture, must not race each other for the script's lock and half-apply.
  // `pending` is what hub.busy() reads: a bundle run waits (up to 2 s) for queued gestures.
  const execQueues = new Map();
  const pending = new Map();
  const queued = (dir, fn) => {
    pending.set(dir, (pending.get(dir) ?? 0) + 1);
    const prev = execQueues.get(dir) ?? Promise.resolve();
    const next = prev.then(fn, fn).finally(() => pending.set(dir, pending.get(dir) - 1));
    execQueues.set(dir, next.catch(() => {}));
    return next;
  };

  // ---------- hubs: one per folder, for the life of the daemon ----------
  const hubs = new Map();
  const hubFor = (dir) => {
    let h = hubs.get(dir);
    if (!h) {
      h = createHub({
        dir,
        run: (args, opts = {}) => runTa(dir, args, { json: opts.json !== false, timeout: READ_TIMEOUT_MS }),
        // a gesture queued here, or a pass someone is running in a terminal (the script's own lock):
        // a read that lands between two of its saves would publish a mix
        busy: () => (pending.get(dir) ?? 0) > 0 || fs.existsSync(path.join(dir, '.apply.lock')),
        scrub: scrubberFor(dir),
        shareView: () => (store.state.active && store.state.dir === dir ? { frames: store.state.frames !== false } : null),
        log,
      });
      hubs.set(dir, h);
    }
    return h;
  };
  // Every route that changes the folder answers only after a snapshot holding the write was
  // published: the acting tab's next sync finds it, and the other tabs hear `change` together.
  // The refresh is outside the queue, so gestures arriving together share one bundle run.
  const settled = (dir, req, res) => async (out) => {
    await hubFor(dir).refresh().catch(() => {});
    reply(req, res, 200, out);
  };

  // ---------- event streams, people ----------
  const streams = new Set(); // { dir, audience, sid, end(reason) }
  const connected = () => new Set([...streams].filter((s) => s.sid).map((s) => s.sid));
  function people() {
    const s = store.state;
    if (!s.active) return [];
    const live = [...streams];
    const out = [{ name: s.host ?? 'Host', role: 'host', online: live.some((st) => st.dir === s.dir && st.audience === 'host') }];
    const byName = new Map();
    for (const [sid, sess] of Object.entries(s.sessions)) {
      if (!sess.name) continue;
      const online = live.some((st) => st.sid === sid);
      const k = sess.name.toLowerCase();
      // the same person in two browsers is one chip, online if either is
      const seen = byName.get(k);
      if (seen) seen.online ||= online;
      else byName.set(k, { name: sess.name, role: 'guest', online });
    }
    return [...out, ...byName.values()];
  }
  const announcePeople = () => {
    const dir = sharedDir();
    if (dir) hubs.get(dir)?.broadcast('people', { people: people() });
  };
  // `gone` to guest streams (all, or those `which` picks), and their responses end.
  const endGuests = (reason, which = () => true) => {
    for (const st of [...streams]) if (st.audience === 'guest' && which(st)) st.end(reason);
  };

  // ---------- checkpoints while sharing (§4.6) ----------
  let ckTimer = null;
  let ckRev = null;
  let ckBusy = false;
  async function checkpoint(dir, why) {
    try {
      const out = await queued(dir, () => runTa(dir, ['checkpoint', '--why', why, '--json']));
      log(`checkpoint (${why}): ${out?.skipped ? `nothing changed since ${out.latest}` : out?.checkpoint}`);
      return out;
    } catch (e) {
      // the script track may not have `checkpoint` yet: the share must work without it
      log(`checkpoint (${why}) failed: ${String(e?.message ?? e).split('\n')[0]}`);
      return null;
    }
  }
  async function checkpointTick() {
    const dir = sharedDir();
    if (!dir || ckBusy) return;
    ckBusy = true;
    try {
      const snap = await hubFor(dir).current();
      const rev = snap.views.host.rev;
      if (rev === ckRev) return;
      if (await checkpoint(dir, 'auto')) ckRev = rev;
    } catch (e) {
      log(`checkpoint schedule: ${String(e?.message ?? e).split('\n')[0]}`);
    } finally {
      ckBusy = false;
    }
  }
  const startSchedule = (rev = null) => {
    clearInterval(ckTimer);
    ckRev = rev;
    ckTimer = setInterval(checkpointTick, CHECKPOINT_MS);
    ckTimer.unref();
  };
  const stopSchedule = () => {
    clearInterval(ckTimer);
    ckTimer = null;
  };
  if (store.state.active) {
    register(store.state.dir);
    startSchedule();
    log(`resumed the share session on ${store.state.dir}`);
  }

  // ---------- the share object, and who I am ----------
  // Before the share's terms change, make sure the hub holds the guest view as the guests were
  // last told it, so reshare() can tell them exactly what moved.
  const pinGuestView = (dir) => void hubs.get(dir)?.peek()?.views.guest;
  const linkOf = (s) => (s.active && s.url ? `${s.url.replace(/\/+$/, '')}/join/${s.token}` : null);
  // What a stop or a new link could not put on disk, for the host's command to say: `unsaved` is
  // the reason; `resumable` is the file that still holds the old session, when it could not even
  // be removed (a restarted daemon would open it again).
  const unsavedFields = () => {
    const u = store.unsaved;
    return u ? { unsaved: u.why, ...(u.left ? { resumable: store.file } : {}) } : {};
  };
  const shareObject = () => {
    const s = store.state;
    if (!s.active) return { active: false, host: s.host ?? null };
    return {
      active: true,
      dir: s.dir,
      host: s.host ?? null,
      token: s.token,
      url: s.url ?? null,
      link: linkOf(s),
      frames: s.frames !== false,
      started_at: s.started_at,
      ngrok_pid: s.ngrok_pid ?? null,
      people: people(),
      usage: meter.usage(),
    };
  };
  // Not a secret, and says nothing of the token: it only differs from one share to the next. The
  // guest page puts it in its frame addresses, which are otherwise the same for every study
  // (`analysis=shared`, a transcript id, a time) and are cached for a week.
  const shareId = () => (store.state.active ? createHash('sha1').update(`frames:${store.state.token}`).digest('hex').slice(0, 8) : null);
  const meOf = (req) => {
    const s = store.state;
    if (req.ta.actor === 'host') {
      return {
        role: 'host',
        name: s.host ?? null,
        share: s.active
          ? { active: true, dir: s.dir, link: linkOf(s), frames: s.frames !== false, people: people() }
          : { active: false, dir: null, link: null, frames: false, people: [] },
        usage: meter.usage(),
      };
    }
    const sess = store.session(req.ta.sid);
    return { role: 'guest', name: sess?.name ?? null, analysis: 'shared', share: { active: true, id: shareId(), frames: s.frames !== false, people: people() } };
  };

  // ---------- routes: the host's controls ----------
  app.get('/api/status', (_req, res) =>
    res.json({ running: true, port: server.address().port, pid: process.pid, startedAt, folders: [...folders.keys()] }),
  );

  app.post('/api/register', (req, res) => {
    const dir = need(req, res, 'body');
    if (dir) res.json({ ok: true, analysis: dir });
  });

  app.post('/api/shutdown', (_req, res) => {
    res.json({ ok: true });
    setTimeout(() => process.exit(0), 50);
  });

  app.get('/api/config', (_req, res) => res.json(readConfig()));
  app.get('/api/usage', (_req, res) => res.json(meter.usage()));

  // ---------- routes: the share session (host only; ta.py share calls these) ----------
  app.post('/api/share', (req, res) => {
    const dir = validateAnalysis(req.body?.analysis);
    if (!dir) return reply(req, res, 400, { error: 'not an analysis folder (no study.yaml)' });
    let host;
    if (req.body?.host != null) {
      const h = cleanHostName(req.body.host);
      if (h.error) return reply(req, res, 400, { error: h.error });
      host = h.name;
    }
    const frames = typeof req.body?.frames === 'boolean' ? req.body.frames : undefined;
    const s = store.state;
    if (s.active && s.dir !== dir)
      return reply(req, res, 409, { error: `already sharing ${s.dir}; stop that share first (one share session at a time)`, code: 'sharing-other' });
    register(dir);
    if (s.active) {
      // the same folder again: the same link, unless asked for a new one
      const framesMoved = frames !== undefined && frames !== (s.frames !== false);
      if (framesMoved) pinGuestView(dir);
      // `ta.py share` run again finds or starts the tunnel for this daemon, so this is the port
      // the tunnel points at from now on.
      const fields = { host, frames, port: server.address()?.port ?? undefined };
      if (req.body?.rotate === true) {
        // The new link goes through the save that cannot fail (share.mjs saveRevocation), and the
        // settings ride with it: a disk that refuses the write must not leave the old link working.
        store.rotate(fields);
        endGuests('new-link');
        log('share: a new link; every guest session was dropped');
      } else {
        store.update(fields);
      }
      if (framesMoved) hubs.get(dir)?.reshare();
    } else {
      store.start({ dir, host, frames, port: server.address()?.port ?? null });
      // The script takes a checkpoint just before calling ("share start"), but that can fail, and
      // an edit can land between it and now. So the schedule starts knowing nothing: its first
      // tick asks the script, which skips the copy when the newest checkpoint already holds this.
      startSchedule();
      log(`share: started on ${dir}${store.state.host ? ` as ${store.state.host}` : ''}`);
    }
    announcePeople();
    reply(req, res, 200, { ...shareObject(), ...unsavedFields() });
  });

  app.get('/api/share', (req, res) => reply(req, res, 200, shareObject()));

  app.patch('/api/share', (req, res) => {
    if (!store.state.active) return reply(req, res, 409, { error: 'no share session is open', code: 'not-sharing' });
    const fields = {};
    const b = req.body ?? {};
    if (b.url !== undefined) {
      if (b.url === null) fields.url = null;
      else {
        let u;
        try {
          u = new URL(String(b.url));
        } catch {
          /* below */
        }
        if (!u || (u.protocol !== 'https:' && u.protocol !== 'http:')) return reply(req, res, 400, { error: 'url must be an http(s) URL' });
        fields.url = String(b.url).replace(/\/+$/, '');
      }
    }
    if (b.ngrok_pid !== undefined) {
      if (b.ngrok_pid !== null && !(Number.isInteger(b.ngrok_pid) && b.ngrok_pid > 0)) return reply(req, res, 400, { error: 'ngrok_pid must be a pid' });
      fields.ngrok_pid = b.ngrok_pid;
    }
    let framesMoved = false;
    if (b.frames !== undefined) {
      if (typeof b.frames !== 'boolean') return reply(req, res, 400, { error: 'frames must be true or false' });
      framesMoved = b.frames !== (store.state.frames !== false);
      fields.frames = b.frames;
    }
    if (framesMoved) pinGuestView(store.state.dir);
    store.update(fields);
    if (framesMoved) hubs.get(store.state.dir)?.reshare();
    announcePeople();
    reply(req, res, 200, shareObject());
  });

  app.delete('/api/share', async (req, res) => {
    const s = store.state;
    if (!s.active) return reply(req, res, 200, { stopped: false, ngrok_pid: null, checkpoint: null });
    const dir = s.dir;
    const ngrokPid = s.ngrok_pid ?? null;
    // Forget the token and the sessions first, so nothing more can arrive; then the last
    // checkpoint, which waits in the gesture queue behind anything already accepted.
    stopSchedule();
    store.stop(); // never throws: a disk that will not take the change cannot keep the session open
    const unsaved = unsavedFields();
    endGuests('stopped');
    hubs.get(dir)?.broadcast('people', { people: [] }, 'host');
    log(`share: stopped on ${dir}`);
    // checkpoint() catches its own failures; the catch is for anything else, since Express 4
    // does not see a rejected async handler and the stop must always be answered
    const out = await checkpoint(dir, 'share stop').catch(() => null);
    reply(req, res, 200, {
      stopped: true,
      ngrok_pid: ngrokPid,
      checkpoint: out ? out.checkpoint ?? out.latest ?? null : null,
      ...unsaved,
    });
  });

  // ---------- routes: getting in ----------
  // The link everyone is sent. A host following it goes to the folder itself; a guest gets a
  // session cookie (Lax: a Strict cookie is not sent on the redirect after a link clicked in
  // another app) and lands on the guest page.
  app.get('/join/:token', (req, res) => {
    const s = store.state;
    if (!s.active || !tokenMatches(req.params.token, s.token)) return sendPage(res, 401, NOT_VALID_PAGE);
    res.set('Referrer-Policy', 'no-referrer');
    res.set('Cache-Control', 'no-store');
    if (req.ta.actor === 'host') return res.redirect(302, `/?analysis=${encodeURIComponent(s.dir)}`);
    if (req.ta.actor !== 'guest') {
      const sid = store.mint();
      if (!sid) return sendPage(res, 429, FULL_PAGE);
      const https = String(req.headers['x-forwarded-proto'] ?? '').split(',')[0].trim().toLowerCase() === 'https';
      res.append('Set-Cookie', `${COOKIE}=${sid}; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400${https ? '; Secure' : ''}`);
      // pruning may have dropped sessions; none of those can hold a stream (unnamed), but be sure
      endGuests('session-ended', (st) => !store.session(st.sid));
    }
    res.redirect(302, '/?analysis=shared');
  });

  app.get('/api/me', (req, res) => reply(req, res, 200, meOf(req)));

  app.post('/api/me', (req, res) => {
    if (req.ta.actor === 'host') return reply(req, res, 400, { error: "the host's name is set with `ta.py share --as NAME`", code: 'host-name' });
    const c = cleanName(req.body?.name);
    if (c.error) return reply(req, res, c.status, { error: c.error, code: c.code });
    const sid = req.ta.sid;
    const mine = store.session(sid);
    if (!mine) return reply(req, res, 401, { error: 'this link is not valid any more; ask the host for the current one', code: 'no-session' });
    if (mine.name !== c.name) {
      const lower = c.name.toLowerCase();
      const hostName = store.state.host ?? null;
      if (hostName && hostName.toLowerCase() === lower)
        return reply(req, res, 409, { error: `someone here is already called ${hostName}; add an initial`, code: 'name-taken' });
      // only against people connected right now: a name held by a session with no open stream is
      // the same person back in another browser, who must be able to take it again
      const live = connected();
      for (const [other, sess] of Object.entries(store.state.sessions)) {
        if (other === sid || !sess.name || !live.has(other)) continue;
        if (sess.name.toLowerCase() === lower)
          return reply(req, res, 409, { error: `someone here is already called ${sess.name}; add an initial`, code: 'name-taken' });
      }
      store.setName(sid, c.name);
      log('share: a guest set their name');
      announcePeople();
    }
    reply(req, res, 200, meOf(req));
  });

  // ---------- routes: reading ----------
  app.get('/api/data', (req, res) => {
    const dir = need(req, res);
    if (!dir) return;
    const h = hubFor(dir);
    h.current()
      .then((snap) => {
        const v = h.view(snap, audienceOf(req));
        return sendJsonText(req, res, v.full.text(), v.full.gz);
      })
      .catch(fail(req, res));
  });

  // The parts of the bundle a page lacks: every part whose hash differs from what it holds,
  // assembled from the view's stored text (no second stringify of the data). A POST, because
  // ngrok's interstitial only ever applies to GETs.
  const fullSync = new WeakMap(); // view -> { text, gz }: every first load asks for all of it
  app.post('/api/sync', (req, res) => {
    const dir = need(req, res, 'body');
    if (!dir) return;
    const have = req.body?.have && typeof req.body.have === 'object' && !Array.isArray(req.body.have) ? req.body.have : {};
    const h = hubFor(dir);
    h.current()
      .then((snap) => {
        const v = h.view(snap, audienceOf(req));
        const names = Object.keys(v.manifest);
        const needed = names.filter((p) => !Object.hasOwn(have, p) || have[p] !== v.manifest[p]);
        const make = () =>
          `{"rev":${JSON.stringify(v.rev)},"manifest":${JSON.stringify(v.manifest)},"parts":{` +
          needed.map((p) => `${JSON.stringify(p)}:${v.json[p]}`).join(',') +
          '}}';
        if (needed.length === names.length) {
          let memo = fullSync.get(v);
          if (!memo) {
            const text = make();
            let gz = null;
            memo = { text, gz: () => (gz ??= gzipAsync(Buffer.from(text, 'utf8'))) };
            fullSync.set(v, memo);
          }
          return sendJsonText(req, res, memo.text, memo.gz);
        }
        return sendJsonText(req, res, make());
      })
      .catch(fail(req, res));
  });

  // A transcript, a collation, the map: computed once per change for whoever is looking, and
  // answered 304 when the page already holds this etag.
  const etagMatches = (header, etag) =>
    String(header ?? '')
      .split(',')
      .map((t) => t.trim().replace(/^W\//, ''))
      .includes(`"${etag}"`);
  const derivedRoute = (req, res, dir, key) => {
    hubFor(dir)
      .derived(key, audienceOf(req))
      .then((val) => {
        res.set('ETag', `"${val.etag}"`);
        res.set('Cache-Control', 'no-store');
        res.set('Vary', 'Accept-Encoding');
        if (etagMatches(req.headers['if-none-match'], val.etag)) return res.status(304).end();
        return sendJsonText(req, res, val.json, val.gz);
      })
      .catch(fail(req, res));
  };

  app.get('/api/transcript', (req, res) => {
    const dir = need(req, res);
    if (!dir) return;
    const tid = String(req.query.t ?? '');
    if (!/^[A-Za-z0-9._-]{1,40}$/.test(tid)) return reply(req, res, 400, { error: 'bad transcript id' });
    derivedRoute(req, res, dir, `transcript:${tid}`);
  });

  app.get('/api/collate', (req, res) => {
    const dir = need(req, res);
    if (!dir) return;
    const target = String(req.query.target ?? '');
    if (!/^[A-Za-z0-9._-]{1,80}$/.test(target)) return reply(req, res, 400, { error: 'bad target' });
    derivedRoute(req, res, dir, `collate:${target}`);
  });

  app.get('/api/mermaid', (req, res) => {
    const dir = need(req, res);
    if (!dir) return;
    derivedRoute(req, res, dir, 'mermaid');
  });

  app.get('/api/audit', (req, res) => {
    const dir = need(req, res);
    if (!dir) return;
    Promise.all([runTa(dir, ['validate', '--json']), runTa(dir, ['verify', '--json'])])
      .then(([validate, verify]) => res.json({ validate, verify }))
      .catch(fail(req, res));
  });

  // A frame from the recording folder beside the transcript. Served from its path —
  // nothing is inlined — and only from that folder, after both paths are resolved.
  // Paths come from the hub's host bundle, whoever asks.
  app.get('/api/frame', (req, res) => {
    const dir = need(req, res);
    if (!dir) return;
    if (req.ta.actor === 'guest' && store.state.frames === false)
      return reply(req, res, 403, { error: 'frames are not shared in this session', code: 'no-frames' });
    const tid = String(req.query.t ?? '');
    hubFor(dir)
      .current()
      .then((snap) => {
        const files = snap.bundle.transcript_files ?? {};
        const entry = Object.hasOwn(files, tid) ? files[tid] : null;
        // The bundle is kept on the analysis data files' stamps, and a frame grid appears
        // beside the *transcript* — often after the analysis folder was first read. Trusting the
        // kept `frames_dir` there means every frame 404s until something else moves the
        // bundle, while the header cheerfully reports "25 frames". Re-resolve when it is missing.
        let fdir = entry?.frames_dir;
        if (!fdir) {
          const abs = entry?.abs_path;
          const guess = abs ? path.join(path.dirname(abs), 'video-snapshots') : null;
          if (guess && fs.existsSync(guess)) fdir = guess;
        }
        if (!fdir) return reply(req, res, 404, { error: 'no video-snapshots folder beside this transcript' });
        let file = req.query.file ? String(req.query.file) : null;
        if (!file && req.query.at) {
          const m = /^(\d{1,2}):(\d{2}):(\d{2})$/.exec(String(req.query.at));
          if (!m) return reply(req, res, 400, { error: 'at must be HH:MM:SS' });
          const want = Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]);
          const rows = fs
            .readdirSync(fdir)
            .filter((f) => FRAME_RE.test(f))
            .map((f) => {
              const p = /(\d{2})-(\d{2})-(\d{2})\./.exec(f);
              return { f, s: Number(p[1]) * 3600 + Number(p[2]) * 60 + Number(p[3]) };
            })
            .sort((a, b2) => a.s - b2.s);
          const at = [...rows].reverse().find((r) => r.s <= want) ?? rows[0];
          file = at?.f ?? null;
        }
        if (!file || !FRAME_RE.test(file)) return reply(req, res, 400, { error: 'bad frame name' });
        const abs = insideDir(fdir, file);
        if (!abs) return reply(req, res, 404, { error: 'no such frame' });
        // a frame never changes under its name: paid once per guest (§4.5)
        res.setHeader('Cache-Control', 'private, max-age=604800, immutable');
        res.sendFile(abs, (err) => {
          if (err && !res.headersSent) reply(req, res, 404, { error: 'no such frame' });
        });
      })
      .catch(fail(req, res));
  });

  // ---------- routes: gestures ----------
  app.post('/api/inbox', (req, res) => {
    const dir = need(req, res, 'body');
    if (!dir) return;
    const { op, target, args, note, by, view } = req.body?.op ?? {};
    if (typeof op !== 'string' || !op) return reply(req, res, 400, { error: 'op name required' });
    if (args !== undefined && (typeof args !== 'object' || args === null || Array.isArray(args)))
      return reply(req, res, 400, { error: 'args must be an object' });
    // A guest writes conversation only, always as a person (F-15). The host's page may stage any
    // operation and sign `agent`, as the embedded agent's page tools do.
    const guest = req.ta.actor === 'guest';
    if (guest && op !== 'comment' && op !== 'reply')
      return reply(req, res, 403, { error: 'guests may only comment and reply here', code: 'guest-op' });
    const signed = !guest && by === 'agent' ? 'agent' : 'user';
    const who = signed === 'user' ? whoOf(req) : null;
    withInboxLock(dir, async () => {
      const line = {
        id: nextOpId(dir),
        at: nowStamp(),
        by: signed,
        ...(who ? { who } : {}),
        view: typeof view === 'string' ? view : 'any',
        op,
        target: target ?? null,
        args: args ?? {},
        note: note ?? null,
        status: 'pending',
      };
      fs.appendFileSync(path.join(dir, 'inbox.jsonl'), JSON.stringify(line) + '\n', 'utf8');
      return line;
    })
      .then(settled(dir, req, res))
      .catch(fail(req, res));
  });

  // The researcher's own gesture, carried out at once. The daemon runs `ta.py exec` — the same
  // handler `apply` uses, under the same lock — and the applied log records it as theirs, signed
  // with the name the session holds. Only a thread, and the agent's proposals, wait in the inbox.
  // The script's refusal (a recode that would leave no codes, a definition that moved) comes
  // straight back as the error.
  app.post('/api/do', (req, res) => {
    const dir = need(req, res, 'body');
    if (!dir) return;
    const op = req.body?.op;
    if (!op || typeof op.op !== 'string') return reply(req, res, 400, { error: 'op name required' });
    if (op.args !== undefined && (typeof op.args !== 'object' || op.args === null || Array.isArray(op.args)))
      return reply(req, res, 400, { error: 'args must be an object' });
    const who = whoOf(req);
    const payload = { op: op.op, target: op.target ?? null, args: op.args ?? {}, note: op.note ?? null, by: 'user', ...(who ? { who } : {}) };
    queued(dir, () => runTa(dir, ['exec', '--op', JSON.stringify(payload), '--json']))
      .then(settled(dir, req, res))
      .catch(fail(req, res));
  });

  // `--who` arrived with the script track's stage 2. Should a script without it be installed, a
  // decision still goes through, unsigned, rather than failing outright; the log says so.
  let warnedWho = false;
  const withoutWho = (e, who) => {
    if (!who || !/unrecognized arguments:.*--who/.test(String(e?.message ?? e))) return false;
    if (!warnedWho) log('ta.py does not take --who yet; decisions are going through unsigned');
    warnedWho = true;
    return true;
  };

  // Accept a proposal: `ta.py accept` carries it out now as the researcher's decision and
  // clears it from the inbox. Queued with the gestures, since it is one.
  app.post('/api/accept', (req, res) => {
    const dir = need(req, res, 'body');
    if (!dir) return;
    const id = String(req.body?.id ?? '');
    if (!/^op-\d+$/.test(id)) return reply(req, res, 400, { error: 'op id required' });
    const who = whoOf(req);
    queued(dir, () =>
      runTa(dir, ['accept', id, ...(who ? ['--who', who] : []), '--json']).catch((e) => {
        if (withoutWho(e, who)) return runTa(dir, ['accept', id, '--json']);
        throw e;
      }),
    )
      .then(settled(dir, req, res))
      .catch(fail(req, res));
  });

  // A claim from a run that died is discardable too — the workbench shows it as stalled.
  const discardable = (o) =>
    o.status == null ||
    o.status === 'pending' ||
    o.status === 'failed' ||
    o.status === 'stalled' ||
    (o.status === 'applying' && Date.now() - Date.parse(o.claimed_at ?? 0) > CLAIM_STALE_MS);
  const discard = (dir, row, rows, withReplies) => {
    const doomed = new Set([row.id]);
    if (withReplies && row.op === 'comment') {
      for (const o of rows) if (o.op === 'reply' && o.target === row.id) doomed.add(o.id);
    }
    const keep = rows.filter((o) => !doomed.has(o.id));
    writeJsonl(path.join(dir, 'inbox.jsonl'), keep);
    return { removed: [...doomed], remaining: keep.length };
  };
  // Rejecting the agent's proposal is a decision, and is recorded: `ta.py reject` moves the row
  // to reviews/<date>-rejected.jsonl with the name. Without that command (an older script), the
  // line is dropped as before, and the log says so.
  let warnedReject = false;
  const reject = async (dir, id, who) => {
    try {
      return await runTa(dir, ['reject', id, ...(who ? ['--who', who] : []), '--json']);
    } catch (e) {
      if (withoutWho(e, who)) return runTa(dir, ['reject', id, '--json']);
      if (!/invalid choice: 'reject'/.test(String(e?.message ?? e))) throw e;
      if (!warnedReject) log('ta.py has no `reject` yet; a rejected proposal is dropped from the inbox unrecorded');
      warnedReject = true;
      return withInboxLock(dir, async () => {
        const rows = readJsonl(path.join(dir, 'inbox.jsonl'));
        const row = rows.find((o) => o.id === id);
        if (!row) throw new Error(`no pending operation ${id}`);
        discard(dir, row, rows, false);
        return { rejected: [row] };
      });
    }
  };

  // Undo before hand-off: drop a pending line the researcher staged by mistake — or discard
  // a whole comment thread, which resolving deliberately does not do. An agent's proposal is
  // rejected instead (recorded, with the name). A guest may discard only what they wrote.
  app.delete('/api/inbox', (req, res) => {
    const dir = need(req, res, 'body');
    if (!dir) return;
    const id = String(req.body?.id ?? '');
    const withReplies = req.body?.withReplies === true;
    const guest = req.ta.actor === 'guest';
    const who = whoOf(req);
    withInboxLock(dir, async () => {
      const rows = readJsonl(path.join(dir, 'inbox.jsonl'));
      const row = rows.find((o) => o.id === id);
      if (!row) throw new Error(`no pending operation ${id}`);
      // A thread is conversation, never applied, so it can be discarded at any status —
      // including resolved, which is the case resolving alone cannot cover.
      const isThread = row.op === 'comment' || row.op === 'reply';
      if (!isThread && !discardable(row)) throw new Error(`no pending operation ${id}`);
      // the agent's live proposal: a rejection, carried out by the script outside this lock
      if (!isThread && row.by === 'agent' && row.status !== 'applying') return { reject: true };
      const theirs = (o) => o.by === 'user' && !!who && o.who === who;
      if (guest && !theirs(row)) throw httpError(403, 'only the person who wrote this can discard it', 'not-yours');
      // Discarding a thread takes its replies with it (or, without `withReplies`, leaves them with
      // nothing to hang from), and those may be other people's words.
      if (guest && row.op === 'comment' && rows.some((o) => o.op === 'reply' && o.target === row.id && !theirs(o)))
        throw httpError(403, 'others have replied to this thread; resolve it instead, or ask the host to discard it', 'has-replies');
      return discard(dir, row, rows, withReplies);
    })
      .then(async (out) => {
        if (!out.reject) return settled(dir, req, res)(out);
        const r = await queued(dir, () => reject(dir, id, who));
        return settled(dir, req, res)({ removed: [id], rejected: r?.rejected ?? [] });
      })
      .catch(fail(req, res));
  });

  // Resolving a thread is the researcher's action, as in the plan viewer; the name is kept beside
  // it, and cleared with it on reopening.
  app.patch('/api/inbox', (req, res) => {
    const dir = need(req, res, 'body');
    if (!dir) return;
    const id = String(req.body?.id ?? '');
    const status = String(req.body?.status ?? '');
    if (!['resolved', 'pending'].includes(status)) return reply(req, res, 400, { error: 'status must be resolved | pending' });
    const who = whoOf(req);
    withInboxLock(dir, async () => {
      const file = path.join(dir, 'inbox.jsonl');
      const rows = readJsonl(file);
      const row = rows.find((o) => o.id === id);
      if (!row) throw new Error(`no operation ${id}`);
      if (row.op !== 'comment') throw new Error(`${id} is a ${row.op} operation, not a comment thread`);
      row.status = status;
      row.resolved_by = status === 'resolved' ? 'user' : null;
      row.resolved_who = status === 'resolved' && who ? who : null;
      row.resolved_at = status === 'resolved' ? nowStamp() : null;
      writeJsonl(file, rows);
      return row;
    })
      .then(settled(dir, req, res))
      .catch(fail(req, res));
  });

  // Open a transcript in the user's editor at a line — the workbench's escape hatch
  // to the raw file, restricted to files this analysis folder actually names. Host only.
  app.post('/api/open', (req, res) => {
    const dir = need(req, res, 'body');
    if (!dir) return;
    const tid = String(req.body?.t ?? '');
    const line = Math.max(1, Number(req.body?.line ?? 1) | 0);
    hubFor(dir)
      .current()
      .then((snap) => {
        const files = snap.bundle.transcript_files ?? {};
        const abs = Object.hasOwn(files, tid) ? files[tid]?.abs_path : null;
        if (!abs || !fs.existsSync(abs)) return res.status(404).json({ error: 'no such transcript' });
        const tokens = (readConfig().editorCommand || 'zed {path}:{line}:{col}').split(' ');
        const argv = tokens.map((t) => t.replace('{path}', abs).replace('{line}', String(line)).replace('{col}', '1'));
        const bin = argv.shift();
        try {
          spawn(bin, argv, { detached: true, stdio: 'ignore' }).unref();
          res.json({ ok: true });
        } catch (e) {
          res.status(500).json({ error: String(e) });
        }
      })
      .catch(fail(req, res));
  });

  // ---------- the event stream ----------
  // One stream per tab, one hub subscription per stream. The hub says which parts moved
  // (`change`), which derived payloads are fresh (`derived`); the roster comes as `people`, and
  // the end of a share as `gone`. Never compressed.
  app.get('/api/events', (req, res) => {
    const dir = need(req, res);
    if (!dir) return;
    const h = hubFor(dir);
    const audience = audienceOf(req);
    const sid = req.ta.actor === 'guest' ? req.ta.sid : null;
    const scrub = audience === 'guest' ? scrubberFor(dir) : null;
    res.writeHead(200, {
      'Content-Type': 'text/event-stream',
      'Cache-Control': 'no-cache, no-transform',
      Connection: 'keep-alive',
      'X-Accel-Buffering': 'no',
    });
    const write = (text) => {
      if (res.writableEnded || res.destroyed) return;
      const t = scrub ? scrub(text) : text;
      res.write(t);
      res.locals.meter?.add(Buffer.byteLength(t));
    };
    const send = (event, data) => write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
    write(': connected\n\n');
    const stream = {
      dir,
      audience,
      sid,
      end(reason) {
        send('gone', { reason });
        res.end();
      },
    };
    streams.add(stream);
    const unsubscribe = h.subscribe(audience, send, { sid });
    // A named event, not a comment: the page has to hear it. A stream can die without either end
    // being told (a laptop that slept, a tunnel that dropped one direction); the page takes two
    // missed beats as that, and opens a new stream (api.ts `watch`). It also keeps proxies from
    // closing a quiet stream.
    const keepalive = setInterval(() => write('event: ka\ndata: 1\n\n'), KEEPALIVE_MS);
    keepalive.unref();
    res.on('close', () => {
      clearInterval(keepalive);
      unsubscribe();
      streams.delete(stream);
      if (sharedDir() === dir) announcePeople();
    });
    if (sharedDir() === dir) announcePeople();
    // so the hub has a snapshot (and the transcripts' paths) to compare the files against
    h.current().catch(() => {});
  });

  // Anything else under /api is not a route.
  app.use('/api', (req, res) => reply(req, res, 404, { error: 'no such route' }));

  // ---------- the page ----------
  // Vite's hashed assets, gzipped once (on first request) and served from memory with an
  // immutable header; index.html with no-cache, read fresh so a rebuild is picked up. Every
  // other path is the single-page app.
  const dist = path.join(__dirname, 'dist');
  const TYPES = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.mjs': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.map': 'application/json; charset=utf-8',
    '.svg': 'image/svg+xml',
    '.txt': 'text/plain; charset=utf-8',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
    '.gif': 'image/gif',
    '.ico': 'image/x-icon',
    '.woff': 'font/woff',
    '.woff2': 'font/woff2',
  };
  const COMPRESSIBLE = new Set(['.html', '.js', '.mjs', '.css', '.json', '.map', '.svg', '.txt']);
  const IMMUTABLE = 'public, max-age=31536000, immutable';
  const assets = new Map(); // abs -> { key, raw, gz: Promise<Buffer> | null }
  const loadFile = (abs, keep) => {
    const st = fs.statSync(abs);
    const key = `${st.mtimeMs}:${st.size}`;
    const hit = assets.get(abs);
    if (hit && hit.key === key) return hit;
    const raw = fs.readFileSync(abs);
    const ext = path.extname(abs).toLowerCase();
    const entry = { key, raw, ext, gz: COMPRESSIBLE.has(ext) ? gzipAsync(raw, { level: 9 }) : null };
    if (keep) assets.set(abs, entry);
    return entry;
  };
  const sendStatic = async (req, res, abs, cacheControl, keep) => {
    const f = loadFile(abs, keep);
    res.set('Content-Type', TYPES[f.ext] ?? 'application/octet-stream');
    res.set('Cache-Control', cacheControl);
    res.set('X-Content-Type-Options', 'nosniff');
    if (f.gz) res.set('Vary', 'Accept-Encoding');
    let body = f.raw;
    if (f.gz && acceptsGzip(req)) {
      body = await f.gz;
      res.set('Content-Encoding', 'gzip');
    }
    res.set('Content-Length', String(body.length));
    res.status(200).end(body);
  };
  app.use((req, res, next) => {
    if (req.method !== 'GET' && req.method !== 'HEAD') return next();
    // Only the host and guests ever get a file. A stranger reaches here only on a /join path no
    // route matched (`/join/<token>/`, `/join/a/b`): the same 401 page as any other.
    if (req.ta.actor !== 'host' && req.ta.actor !== 'guest') return sendPage(res, 401, NOT_VALID_PAGE);
    if (!fs.existsSync(dist)) return next();
    let rel;
    try {
      rel = decodeURIComponent(req.path);
    } catch {
      return reply(req, res, 400, { error: 'bad path' });
    }
    if (rel.includes('\0')) return reply(req, res, 400, { error: 'bad path' });
    const isAsset = rel.startsWith('/assets/');
    const run = async () => {
      if (rel !== '/' && rel !== '/index.html') {
        const abs = insideDir(dist, '.' + rel); // resolved, and inside dist, or null
        if (abs && fs.statSync(abs).isFile()) return sendStatic(req, res, abs, isAsset ? IMMUTABLE : 'no-cache', isAsset);
        if (isAsset) return reply(req, res, 404, { error: 'no such file' });
      }
      return sendStatic(req, res, path.join(dist, 'index.html'), 'no-cache', false);
    };
    run().catch((e) => reply(req, res, 500, { error: String(e?.message ?? e) }));
  });

  // A body that would not parse, and anything thrown by a route, answer JSON like the rest.
  // eslint-disable-next-line no-unused-vars
  app.use((err, req, res, _next) => {
    const status = Number.isInteger(err?.status) && err.status >= 400 && err.status < 600 ? err.status : 500;
    reply(req, res, status, { error: status === 500 ? String(err?.message ?? err) : err?.expose ? String(err.message) : 'bad request' });
  });

  const startedAt = new Date().toISOString();
  const announce = () => {
    const port = server.address().port;
    writePidfile({ port, pid: process.pid, startedAt });
    log(`daemon on http://localhost:${port} (pid ${process.pid})`);
    // A share resumed after a restart: its tunnel still forwards to the port it was opened on.
    // The record keeps that port (it is the tunnel's, not this daemon's): a later restart goes
    // back to it, and `ta.py share` run again moves it here along with the tunnel.
    if (store.state.active && store.state.port && store.state.port !== port)
      log(`the share was opened on port ${store.state.port} and this daemon is on ${port}: the guests' link does not reach it until \`ta.py share\` is run again, or the daemon is back on ${store.state.port}`);
  };
  // Prefer the conventional port; if something else holds it (a live daemon would have
  // been reused before we got here), take whatever the kernel gives us and record that.
  // TA_WORKBENCH_PORT=0 asks the kernel from the start.
  // A share that was open when the last daemon stopped is resumed on the port it was opened on,
  // because that is where its tunnel points (the usual port may have been taken that day, and the
  // share opened on a kernel-assigned one). An explicit TA_WORKBENCH_PORT still decides.
  const portSet = ENV.TA_WORKBENCH_PORT !== undefined && ENV.TA_WORKBENCH_PORT !== '';
  const listenPort = !portSet && store.state.active && store.state.port ? store.state.port : PORT;
  let server = app.listen(listenPort, '127.0.0.1');
  server.on('listening', announce);
  server.on('error', (e) => {
    if (e.code !== 'EADDRINUSE' || listenPort === 0) throw e;
    console.error(`[ta-workbench] port ${listenPort} is taken; using a kernel-assigned port`);
    server = app.listen(0, '127.0.0.1');
    server.on('listening', announce);
    server.on('error', (err) => {
      throw err;
    });
  });
  // The pidfile is how `ta.py` and the next launch find this daemon, and it lives in /tmp, where it
  // can go while the daemon runs: the system sweeps files nobody has touched for a few days (macOS
  // does it daily), and a daemon from before this code deletes the file on its way out whoever it
  // belongs to. Without the record the next launch starts a second daemon, and `share --stop`
  // finds nothing to stop while a tunnel is open. So the daemon looks every few seconds and puts
  // its record back when the file has gone, or names a daemon that is no longer running; once an
  // hour it touches the file, which keeps the sweep off it. A record that names another daemon
  // that is running is left alone: the latest one launched is the one to find.
  const PIDFILE_CHECK_MS = Math.max(50, Number(ENV.TA_WORKBENCH_PIDFILE_CHECK_MS) || 15 * 1000);
  const PIDFILE_TOUCH_MS = 60 * 60 * 1000;
  let pidfileTouched = Date.now();
  setInterval(() => {
    if (!server.listening) return;
    try {
      const pf = readPidfile();
      if (!pf || (pf.pid !== process.pid && !pidAlive(pf.pid))) {
        writePidfile({ port: server.address().port, pid: process.pid, startedAt });
        pidfileTouched = Date.now();
        log(`the pidfile ${pf ? 'named a daemon that is no longer running' : 'had gone'}; put back (port ${server.address().port}, pid ${process.pid})`);
      } else if (pf.pid === process.pid && Date.now() - pidfileTouched >= PIDFILE_TOUCH_MS) {
        const now = new Date();
        fs.utimesSync(PIDFILE, now, now);
        pidfileTouched = now.getTime();
      }
    } catch {
      /* the next look */
    }
  }, PIDFILE_CHECK_MS).unref();
  // Only this daemon's own pidfile is removed on the way out: a second daemon on another port
  // must not delete the first one's record.
  const clearOwnPidfile = () => {
    if (readPidfile()?.pid === process.pid) clearPidfile();
  };
  for (const sig of ['SIGTERM', 'SIGINT']) process.on(sig, () => process.exit(0));
  process.on('exit', () => {
    meter.flush();
    clearOwnPidfile();
  });
}

// ===================================================================
// CLI
// ===================================================================
/** The daemon's own answer on a port, or null when nothing of ours is listening there. */
async function statusAt(port) {
  try {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), 800);
    const r = await fetch(`http://127.0.0.1:${port}/api/status`, { signal: ctrl.signal });
    clearTimeout(t);
    if (r.ok) return await r.json();
  } catch {
    /* dead */
  }
  return null;
}

/** The port an open share was recorded on, which is where its daemon listens. */
function sharePort() {
  try {
    const s = JSON.parse(fs.readFileSync(path.join(HOME, 'share.json'), 'utf8'));
    return s?.active === true && Number.isInteger(s.port) && s.port > 0 ? s.port : null;
  } catch {
    return null;
  }
}

async function ping() {
  const pf = readPidfile();
  if (pf?.port) {
    const status = await statusAt(pf.port);
    if (status) return { ...pf, status };
  }
  // No record, or a record of a daemon that has gone, while a share is open: its daemon may be
  // running all the same, with a tunnel pointed at it (the pidfile can be lost under a live
  // daemon; see the keeper in runServer). Starting a second daemon beside it would split the
  // session in two, so look where the share says it is, and put the record back if it answers.
  const port = sharePort();
  if (port && port !== pf?.port) {
    const status = await statusAt(port);
    if (status?.running === true && status.port === port && Number.isInteger(status.pid)) {
      const found = { port, pid: status.pid, startedAt: status.startedAt };
      try {
        writePidfile(found);
      } catch {
        /* found all the same */
      }
      return { ...found, status };
    }
  }
  return null;
}

function ensureBuilt() {
  const pm = (() => {
    try {
      execFileSync('bun', ['--version'], { stdio: 'ignore' });
      return 'bun';
    } catch {
      return 'npm';
    }
  })();
  // The embedded agent's connector is the repo's own webmcp-bridge, depended on by path; its build output
  // is not tracked, so a fresh clone builds it here once (bun workspaces: install at the webmcp-bridge root).
  const bridge = path.resolve(SKILL_ROOT, '..', 'webmcp-bridge');
  const connectorDist = path.join(bridge, 'packages', 'connector', 'dist', 'react', 'index.js');
  if (fs.existsSync(path.join(bridge, 'package.json')) && !fs.existsSync(connectorDist)) {
    if (pm !== 'bun') throw new Error('bun is required to build webmcp-bridge/packages/connector (https://bun.sh)');
    console.error('[ta-workbench] building the webmcp-bridge connector (first run)…');
    execFileSync('bun', ['install'], { cwd: bridge, stdio: 'inherit' });
    execFileSync('bun', ['run', 'build:connector'], { cwd: bridge, stdio: 'inherit' });
  }
  if (!fs.existsSync(path.join(__dirname, 'node_modules'))) {
    console.error('[ta-workbench] installing deps (first run)…');
    execFileSync(pm, ['install'], { cwd: __dirname, stdio: 'inherit' });
  }
  if (!fs.existsSync(path.join(__dirname, 'dist'))) {
    console.error('[ta-workbench] building the workbench (first run)…');
    execFileSync(pm, ['run', 'build'], { cwd: __dirname, stdio: 'inherit' });
  }
}

async function ensureDaemon() {
  const live = await ping();
  if (live) return live;
  clearPidfile();
  ensureBuilt();
  const out = fs.openSync(LOGFILE, 'a');
  // the TA_WORKBENCH_* overrides travel with the environment
  spawn('node', [fileURLToPath(import.meta.url), '--serve'], { detached: true, stdio: ['ignore', out, out] }).unref();
  for (let i = 0; i < 60; i++) {
    await new Promise((r) => setTimeout(r, 100));
    const p = await ping();
    if (p) return p;
  }
  throw new Error('the daemon did not start; see ' + LOGFILE);
}

async function main() {
  const argv = process.argv.slice(2);
  if (argv.includes('--serve')) return runServer();  // async: the express import is lazy

  if (argv.includes('--status')) {
    const live = await ping();
    console.log(JSON.stringify(live ? { running: true, ...live } : { running: false }, null, 2));
    return;
  }

  if (argv.includes('--stop')) {
    const live = await ping();
    const pf = live ?? readPidfile();
    if (live) {
      try {
        await fetch(`http://127.0.0.1:${live.port}/api/shutdown`, { method: 'POST', headers: { origin: 'http://localhost' } });
      } catch {
        /* ignore */
      }
    }
    if (pf?.pid) {
      try {
        process.kill(pf.pid, 'SIGTERM');
      } catch {
        /* already gone */
      }
    }
    clearPidfile();
    console.log('[ta-workbench] stopped.');
    return;
  }

  const dirArg = argv.find((a) => !a.startsWith('--'));
  if (!dirArg) {
    console.error('usage: node server.mjs <analysis-dir> [--params "view=transcript&t=T-07"] [--no-open] | --status | --stop');
    process.exit(1);
  }
  const dir = validateAnalysis(dirArg);
  if (!dir) {
    console.error(`[ta-workbench] not an analysis folder (no study.yaml): ${dirArg}`);
    process.exit(1);
  }
  const daemon = await ensureDaemon();
  try {
    await fetch(`http://127.0.0.1:${daemon.port}/api/register`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', origin: 'http://localhost' },
      body: JSON.stringify({ analysis: dir }),
    });
  } catch {
    /* non-fatal */
  }
  const pi = argv.indexOf('--params');
  const params = pi >= 0 ? argv[pi + 1] ?? '' : '';
  const url = `http://localhost:${daemon.port}/?analysis=${encodeURIComponent(dir)}${params ? '&' + params : ''}`;
  console.log(`[ta-workbench] ${url}`);
  if (daemon.port !== DEFAULT_PORT) console.log(`[ta-workbench] note: on ${daemon.port}, not the usual ${DEFAULT_PORT}`);
  console.log(`[ta-workbench] daemon pid ${daemon.pid} — stop with: node server.mjs --stop`);
  if (!argv.includes('--no-open')) {
    const opener = process.platform === 'darwin' ? 'open' : process.platform === 'win32' ? 'start' : 'xdg-open';
    try {
      spawn(opener, [url], { detached: true, stdio: 'ignore' }).unref();
    } catch {
      /* print only */
    }
  }
}

main();
