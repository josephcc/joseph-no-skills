// revise-paper viewer — one long-running local daemon serving many review folders, keyed by
// ?review=<abs path>.
//
//   node server.mjs <review-dir> [--no-open]
//   node server.mjs --status        JSON status of the running daemon
//   node server.mjs --stop          stop the daemon, remove the pidfile
//   node server.mjs --serve         [internal] run the daemon
//
// The browser never writes a file, and neither does this daemon. A click runs
// `revise.py decide`, which appends one operation to <review>/inbox.jsonl under the inbox
// lock, and `revise.py apply` is the only thing that touches the paper's .tex files,
// edits.jsonl and groups.json. Everything the page shows that is computed (the rendered
// paper, word deltas, the projected count) comes from `revise.py`, so a number is never
// derived twice.
// `express` is imported lazily inside runServer(): on a first run this file executes
// *before* the dependencies are installed (installing them is one of its jobs), and a
// top-level import of a missing package fails the whole module.
import { execFile, execFileSync, spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SKILL_ROOT = path.resolve(__dirname, '..');
const REVISE = path.join(SKILL_ROOT, 'scripts', 'revise.py');
const CONFIG_PATH = path.join(SKILL_ROOT, 'app', 'config.json');
const PIDFILE = '/tmp/revise-paper.json';
const LOGFILE = '/tmp/revise-paper.log';
// A fixed default so a link to the viewer survives restarts; if it is taken we fall back
// and record what we actually got.
const DEFAULT_PORT = 47831;
const DATA_FILES = ['review.json', 'edits.jsonl', 'groups.json', 'inbox.jsonl'];
const IMAGE_RE = /\.(png|jpe?g|gif|svg|webp)$/i;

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

// ---------- trust boundary ----------
// A review folder is one that holds review.json. Symlinks are resolved first, so a link
// pointing somewhere else cannot smuggle a different directory past the check.
function validateReview(p) {
  if (typeof p !== 'string' || !p) return null;
  try {
    const real = fs.realpathSync(path.resolve(p));
    if (!fs.statSync(real).isDirectory()) return null;
    if (!fs.existsSync(path.join(real, 'review.json'))) return null;
    return real;
  } catch {
    return null;
  }
}

function paperDir(dir) {
  try {
    const cfg = JSON.parse(fs.readFileSync(path.join(dir, 'review.json'), 'utf8'));
    return fs.realpathSync(path.resolve(dir, cfg.paper));
  } catch {
    return null;
  }
}

// A file the daemon may read on behalf of a page: it must sit inside `dir` after both
// paths are resolved.
function insideDir(dir, file) {
  try {
    const base = fs.realpathSync(dir);
    const target = fs.realpathSync(path.resolve(base, file));
    return target === base || target.startsWith(base + path.sep) ? target : null;
  } catch {
    return null;
  }
}

// ---------- revise.py ----------
function runRevise(dir, args, { json = true } = {}) {
  return new Promise((resolve, reject) => {
    execFile('python3', [REVISE, '-d', dir, ...args], { maxBuffer: 128 * 1024 * 1024, cwd: dir }, (err, stdout, stderr) => {
      if (err) return reject(new Error((stderr || stdout || String(err)).trim().slice(0, 4000)));
      if (!json) return resolve(stdout);
      try {
        resolve(JSON.parse(stdout));
      } catch (e) {
        reject(new Error(`revise.py ${args.join(' ')} did not return JSON: ${(stderr || stdout || String(e)).slice(0, 2000)}`));
      }
    });
  });
}

// ---------- caches, invalidated by mtime ----------
// The rendered paper depends on the review's edits, on every .tex/.aux/.bib in the paper
// folder, subfolders included (\input{sections/methods}), and on the documents reviewed beside
// it (a response letter, which may be plain text); the state also depends on the inbox. One
// stamp covers both.
const TEX_RE = /\.(tex|aux|bib)$/;
const documentFiles = (dir, paper) => {
  try {
    const cfg = JSON.parse(fs.readFileSync(path.join(dir, 'review.json'), 'utf8'));
    return (Array.isArray(cfg.documents) ? cfg.documents : [])
      .map((d) => (d && typeof d.file === 'string' && paper ? insideDir(paper, d.file) : null))
      .filter(Boolean);
  } catch {
    return [];
  }
};
const paperFiles = (paper) => {
  const out = [];
  const walk = (d, depth) => {
    let ents;
    try {
      ents = fs.readdirSync(d, { withFileTypes: true });
    } catch {
      return;
    }
    for (const e of ents) {
      if (e.name.startsWith('.') || e.name === 'node_modules') continue;
      const p = path.join(d, e.name);
      if (e.isDirectory()) {
        if (depth < 4) walk(p, depth + 1);
      } else if (TEX_RE.test(e.name)) out.push(p);
    }
  };
  walk(paper, 0);
  return out;
};
const stamps = (dir) => {
  const paper = paperDir(dir);
  return [...DATA_FILES.map((f) => path.join(dir, f)), ...(paper ? paperFiles(paper) : []), ...documentFiles(dir, paper)]
    .map((f) => {
      try {
        return `${f}:${fs.statSync(f).mtimeMs}`;
      } catch {
        return `${f}:-`;
      }
    })
    .join('|');
};
const docCache = new Map(); // dir -> {key, value}
const stateCache = new Map();

async function cached(cache, dir, args) {
  const key = stamps(dir);
  const hit = cache.get(dir);
  if (hit && hit.key === key) return hit.value;
  const value = await runRevise(dir, args);
  cache.set(dir, { key, value });
  return value;
}
const invalidate = (dir) => {
  docCache.delete(dir);
  stateCache.delete(dir);
};

// A PDF figure is shown as an image: its same-stem PNG if the paper has one, otherwise a
// one-off rasterization with pdftoppm, cached by path and mtime.
function figureFile(paper, rel) {
  const cands = path.extname(rel) ? [rel] : ['.png', '.jpg', '.jpeg', '.pdf'].map((e) => rel + e);
  for (const c of cands) {
    const abs = insideDir(paper, c);
    if (!abs) continue;
    if (IMAGE_RE.test(abs)) return abs;
    if (/\.pdf$/i.test(abs)) {
      const png = insideDir(paper, abs.replace(/\.pdf$/i, '.png'));
      if (png) return png;
      const cacheDir = path.join(os.tmpdir(), 'revise-paper-assets');
      fs.mkdirSync(cacheDir, { recursive: true });
      const tag = createHash('sha1').update(`${abs}:${fs.statSync(abs).mtimeMs}`).digest('hex').slice(0, 16);
      const out = path.join(cacheDir, tag);
      if (!fs.existsSync(`${out}.png`)) {
        try {
          execFileSync('pdftoppm', ['-png', '-r', '110', '-singlefile', abs, out], { stdio: 'ignore' });
        } catch {
          return null;
        }
      }
      return `${out}.png`;
    }
  }
  return null;
}

// ===================================================================
// DAEMON
// ===================================================================
async function runServer() {
  const { default: express } = await import('express');
  const app = express();
  app.use(express.json({ limit: '1mb' }));

  // CSRF / DNS-rebinding guard: same-origin localhost only.
  app.use((req, res, next) => {
    const host = (req.headers.host ?? '').split(':')[0];
    const okHost = host === 'localhost' || host === '127.0.0.1';
    let okOrigin = true;
    if (req.headers.origin) {
      try {
        const h = new URL(req.headers.origin).hostname;
        okOrigin = h === 'localhost' || h === '127.0.0.1';
      } catch {
        okOrigin = false;
      }
    }
    if (!okHost || !okOrigin) return res.status(403).json({ error: 'cross-origin blocked' });
    next();
  });

  const folders = new Map(); // abs dir -> {lastSeen}
  const register = (dir) => folders.set(dir, { lastSeen: Date.now() });
  const need = (req, res, where = 'query') => {
    const dir = validateReview(where === 'query' ? req.query.review : req.body?.review);
    if (!dir) {
      res.status(400).json({ error: 'not a review folder (no review.json)' });
      return null;
    }
    register(dir);
    return dir;
  };
  const fail = (res) => (e) => res.status(500).json({ error: String(e?.message ?? e) });

  app.get('/api/status', (_req, res) =>
    res.json({ ok: true, pid: process.pid, reviews: [...folders.keys()] }),
  );
  app.post('/api/register', (req, res) => {
    const dir = need(req, res, 'body');
    if (dir) res.json({ ok: true, review: dir });
  });
  app.post('/api/shutdown', (_req, res) => {
    res.json({ ok: true });
    setTimeout(() => process.exit(0), 50);
  });

  app.get('/api/doc', (req, res) => {
    const dir = need(req, res);
    if (dir) cached(docCache, dir, ['render', '--json']).then((d) => res.json(d)).catch(fail(res));
  });
  app.get('/api/state', (req, res) => {
    const dir = need(req, res);
    if (dir) cached(stateCache, dir, ['status', '--json']).then((d) => res.json(d)).catch(fail(res));
  });

  // One gesture, one call: `revise.py decide` takes the inbox lock and appends the operations.
  app.post('/api/decide', (req, res) => {
    const dir = need(req, res, 'body');
    if (!dir) return;
    const targets = Array.isArray(req.body?.targets) ? req.body.targets.map(String) : [];
    const choice = String(req.body?.choice ?? '');
    if (!targets.length || !targets.every((t) => /^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(t)))
      return res.status(400).json({ error: 'targets must be edit or group ids' });
    if (!['keep', 'revert', 'accept', 'reject', 'clear'].includes(choice))
      return res.status(400).json({ error: 'choice must be keep | revert | accept | reject | clear' });
    const note = typeof req.body?.note === 'string' && req.body.note.trim() ? [`--note=${req.body.note.trim()}`] : [];
    runRevise(dir, ['decide', ...note, '--', ...targets, choice], { json: false })
      .then(() => {
        stateCache.delete(dir);
        res.json({ ok: true });
      })
      .catch(fail(res));
  });

  // The author's own wording for one edit. Like /api/decide this only queues an
  // operation; revise.py apply remains the only thing that writes a .tex file.
  //
  // Both routes pass the text as `--text=<value>`, not `--text <value>`: with a
  // space, argparse classifies a dash-leading value as an option and fails with
  // "expected one argument". `-x`, `--resolve` and a bare `--` all hit it, and
  // an amendment carries raw LaTeX, which can start with anything.
  app.post('/api/amend', (req, res) => {
    const dir = need(req, res, 'body');
    if (!dir) return;
    const edit = String(req.body?.edit ?? '');
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(edit))
      return res.status(400).json({ error: 'edit must be an edit id' });
    const text = req.body?.text;
    if (typeof text !== 'string') return res.status(400).json({ error: 'text must be a string' });
    // The span is LaTeX source, and empty is legitimate (it makes the cut a
    // deletion), so only the upper bound is worth guarding.
    if (text.length > 20000) return res.status(400).json({ error: 'text is too long for one edit' });
    runRevise(dir, ['amend', `--text=${text}`, '--', edit], { json: false })
      .then(() => {
        stateCache.delete(dir);
        res.json({ ok: true });
      })
      .catch(fail(res));
  });

  // [B] a comment on a proposal: a question for the agent, not a decision.
  // It changes no text, so apply leaves it open until a reply resolves it.
  app.post('/api/comment', (req, res) => {
    const dir = need(req, res, 'body');
    if (!dir) return;
    const group = String(req.body?.group ?? '');
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(group))
      return res.status(400).json({ error: 'group must be a group id' });
    const text = typeof req.body?.text === 'string' ? req.body.text.trim() : '';
    if (!text) return res.status(400).json({ error: 'a comment needs text' });
    if (text.length > 4000) return res.status(400).json({ error: 'comment is too long' });
    runRevise(dir, ['comment', `--text=${text}`, '--', group], { json: false })
      .then(() => {
        stateCache.delete(dir);
        res.json({ ok: true });
      })
      .catch(fail(res));
  });

  // Why the author decided what they decided. Posted AFTER the decision, so
  // saying why never stands between them and the next one.
  app.post('/api/note', (req, res) => {
    const dir = need(req, res, 'body');
    if (!dir) return;
    const group = String(req.body?.group ?? '');
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(group))
      return res.status(400).json({ error: 'group must be a group id' });
    const text = typeof req.body?.text === 'string' ? req.body.text.trim() : '';
    if (!text) return res.status(400).json({ error: 'a note needs text' });
    if (text.length > 2000) return res.status(400).json({ error: 'note is too long' });
    runRevise(dir, ['note', `--text=${text}`, '--', group], { json: false })
      .then(() => {
        stateCache.delete(dir);
        res.json({ ok: true });
      })
      .catch(fail(res));
  });

  app.post('/api/apply', (req, res) => {
    const dir = need(req, res, 'body');
    if (!dir) return;
    runRevise(dir, ['apply', '--json'])
      .then((report) => {
        invalidate(dir);
        res.json(report);
      })
      .catch(fail(res));
  });

  app.get('/api/asset', (req, res) => {
    const dir = need(req, res);
    if (!dir) return;
    const paper = paperDir(dir);
    const file = paper ? figureFile(paper, String(req.query.path ?? '')) : null;
    if (!file) return res.status(404).end();
    res.sendFile(file);
  });

  // Open a file of the paper in the user's editor at a line, restricted to the paper folder and
  // to the text files a review edits (.tex, .bib, a plain-text or markdown letter).
  app.post('/api/open', (req, res) => {
    const dir = need(req, res, 'body');
    if (!dir) return;
    const paper = paperDir(dir);
    const abs = paper ? insideDir(paper, String(req.body?.file ?? '')) : null;
    if (!abs || !/\.(tex|ltx|bib|txt|md)$/i.test(abs)) return res.status(404).json({ error: 'no such file in the paper' });
    const line = Math.max(1, Number(req.body?.line ?? 1) | 0);
    const tokens = (readConfig().editorCommand || 'zed {path}:{line}:{col}').split(' ');
    const argv = tokens.map((t) => t.replace('{path}', abs).replace('{line}', String(line)).replace('{col}', '1'));
    const bin = argv.shift();
    try {
      spawn(bin, argv, { detached: true, stdio: 'ignore' }).unref();
      res.json({ ok: true });
    } catch (e) {
      res.status(500).json({ error: String(e) });
    }
  });

  // Live reload: one stream per tab, telling it which file moved — an apply, an edit on
  // Overleaf pulled into the paper folder, or a decision made from the command line.
  app.get('/api/events', (req, res) => {
    const dir = validateReview(req.query.review);
    if (!dir) return res.status(400).end();
    register(dir);
    res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache', Connection: 'keep-alive' });
    res.write(': connected\n\n');
    let debounce = null;
    const changed = new Set();
    const watchers = [];
    const emit = () => {
      const files = [...changed];
      changed.clear();
      invalidate(dir);
      res.write(`event: change\ndata: ${JSON.stringify({ files })}\n\n`);
    };
    const note = (name) => {
      if (name && /^\.|\.lock|~$|\.swp$/.test(name)) return; // our own lockfiles and temp files
      changed.add(name ?? '?');
      clearTimeout(debounce);
      debounce = setTimeout(emit, 150);
    };
    const paper = paperDir(dir);
    const docs = new Set(documentFiles(dir, paper).map((f) => path.relative(paper ?? '', f)));
    const watched = (name) => TEX_RE.test(name ?? '') || docs.has(name ?? '');
    try {
      watchers.push(fs.watch(dir, (_type, name) => DATA_FILES.includes(name) && note(name)));
    } catch {
      /* folder vanished */
    }
    if (paper) {
      try {
        watchers.push(fs.watch(paper, { recursive: true }, (_type, name) => watched(name) && note(path.basename(name))));
      } catch {
        /* recursive watching unsupported here: fall back to the top level */
        try {
          watchers.push(fs.watch(paper, (_type, name) => watched(name) && note(name)));
        } catch {
          /* folder vanished */
        }
      }
    }
    const keepalive = setInterval(() => res.write(': ka\n\n'), 25000);
    req.on('close', () => {
      clearInterval(keepalive);
      clearTimeout(debounce);
      for (const w of watchers) {
        try {
          w.close();
        } catch {
          /* ignore */
        }
      }
    });
  });

  app.get('/api/config', (_req, res) => res.json(readConfig()));

  const dist = path.join(__dirname, 'dist');
  if (fs.existsSync(dist)) {
    app.use(express.static(dist));
    app.get('*', (_req, res) => res.sendFile(path.join(dist, 'index.html')));
  }

  const startedAt = new Date().toISOString();
  const announce = () => {
    const port = server.address().port;
    fs.writeFileSync(PIDFILE, JSON.stringify({ port, pid: process.pid, startedAt }));
    console.log(`[revise-paper] daemon on http://localhost:${port} (pid ${process.pid})`);
  };
  // Prefer the conventional port; if something else holds it (a live daemon would have
  // been reused before we got here), take whatever the kernel gives us and record that.
  let server = app.listen(DEFAULT_PORT, '127.0.0.1');
  server.on('listening', announce);
  server.on('error', (e) => {
    if (e.code !== 'EADDRINUSE') throw e;
    console.error(`[revise-paper] port ${DEFAULT_PORT} is taken; using a kernel-assigned port`);
    server = app.listen(0, '127.0.0.1');
    server.on('listening', announce);
    server.on('error', (err) => {
      throw err;
    });
  });
  for (const sig of ['SIGTERM', 'SIGINT']) process.on(sig, () => (clearPidfile(), process.exit(0)));
  process.on('exit', clearPidfile);
}

// ===================================================================
// CLI
// ===================================================================
function isOurDaemon(pid) {
  try {
    const cmd = execFileSync('ps', ['-p', String(pid), '-o', 'command='], { encoding: 'utf8' });
    return cmd.includes(fileURLToPath(import.meta.url)) && cmd.includes('--serve');
  } catch {
    return false;
  }
}

async function ping() {
  const pf = readPidfile();
  if (!pf?.port) return null;
  try {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), 800);
    const r = await fetch(`http://127.0.0.1:${pf.port}/api/status`, { signal: ctrl.signal });
    clearTimeout(t);
    if (r.ok) return { ...pf, status: await r.json() };
  } catch {
    /* dead */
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
  // The embedded agent's connector is this repo's own webmcp-bridge, depended on
  // by path. Its build output is not tracked, so a fresh clone builds it once here
  // (bun workspaces: install at the webmcp-bridge root). Without this the viewer
  // builds but the chat panel is missing, which looks like a bug in the page.
  const bridge = path.resolve(SKILL_ROOT, '..', 'webmcp-bridge');
  const connectorDist = path.join(bridge, 'packages', 'connector', 'dist', 'react', 'index.js');
  if (fs.existsSync(path.join(bridge, 'package.json')) && !fs.existsSync(connectorDist)) {
    if (pm !== 'bun') throw new Error('bun is required to build webmcp-bridge/packages/connector (https://bun.sh)');
    console.error('[revise-paper] building the webmcp-bridge connector (first run)…');
    execFileSync('bun', ['install'], { cwd: bridge, stdio: 'inherit' });
    execFileSync('bun', ['run', 'build:connector'], { cwd: bridge, stdio: 'inherit' });
  }
  if (!fs.existsSync(path.join(__dirname, 'node_modules'))) {
    console.error('[revise-paper] installing deps (first run)…');
    execFileSync(pm, ['install'], { cwd: __dirname, stdio: 'inherit' });
  }
  // Build on the first run, and again whenever the source is newer than the build: a pull or an
  // edit to src/ would otherwise go on serving the old page until someone deleted dist/.
  const built = path.join(__dirname, 'dist', 'index.html');
  const newest = (() => {
    let t = 0;
    const walk = (d) => {
      for (const e of fs.readdirSync(d, { withFileTypes: true })) {
        const p = path.join(d, e.name);
        if (e.isDirectory()) walk(p);
        else t = Math.max(t, fs.statSync(p).mtimeMs);
      }
    };
    try {
      walk(path.join(__dirname, 'src'));
      t = Math.max(t, fs.statSync(path.join(__dirname, 'index.html')).mtimeMs);
    } catch {
      /* no source to compare */
    }
    return t;
  })();
  const builtAt = (() => {
    try {
      return fs.statSync(built).mtimeMs;
    } catch {
      return 0;
    }
  })();
  if (!builtAt || newest > builtAt) {
    console.error(`[revise-paper] building the viewer (${builtAt ? 'the source changed' : 'first run'})…`);
    execFileSync(pm, ['run', 'build'], { cwd: __dirname, stdio: 'inherit' });
  }
}

async function ensureDaemon() {
  const live = await ping();
  if (live) return live;
  clearPidfile();
  ensureBuilt();
  const out = fs.openSync(LOGFILE, 'a');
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
  if (argv.includes('--serve')) return runServer(); // async: the express import is lazy

  if (argv.includes('--status')) {
    const live = await ping();
    console.log(JSON.stringify(live ? { running: true, ...live } : { running: false }, null, 2));
    return;
  }

  if (argv.includes('--stop')) {
    const pf = readPidfile();
    const live = await ping();
    if (live) {
      try {
        await fetch(`http://127.0.0.1:${pf.port}/api/shutdown`, { method: 'POST', headers: { origin: 'http://localhost' } });
      } catch {
        /* ignore */
      }
    }
    // A pidfile can outlive its daemon, and the pid can belong to someone else by now: signal it
    // only if it answered as this daemon or its command line is this script's --serve.
    if (pf?.pid && (live?.status?.pid === pf.pid || isOurDaemon(pf.pid))) {
      try {
        process.kill(pf.pid, 'SIGTERM');
      } catch {
        /* already gone */
      }
    }
    clearPidfile();
    console.log('[revise-paper] stopped.');
    return;
  }

  const dirArg = argv.find((a) => !a.startsWith('--'));
  if (!dirArg) {
    console.error('usage: node server.mjs <review-dir> [--no-open] | --status | --stop');
    process.exit(1);
  }
  const dir = validateReview(dirArg);
  if (!dir) {
    console.error(`[revise-paper] not a review folder (no review.json): ${dirArg}`);
    process.exit(1);
  }
  const daemon = await ensureDaemon();
  try {
    await fetch(`http://127.0.0.1:${daemon.port}/api/register`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', origin: 'http://localhost' },
      body: JSON.stringify({ review: dir }),
    });
  } catch {
    /* non-fatal */
  }
  const url = `http://localhost:${daemon.port}/?review=${encodeURIComponent(dir)}`;
  console.log(`[revise-paper] ${url}`);
  if (daemon.port !== DEFAULT_PORT) console.log(`[revise-paper] note: on ${daemon.port}, not the usual ${DEFAULT_PORT}`);
  console.log(`[revise-paper] daemon pid ${daemon.pid} — stop with: node server.mjs --stop`);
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
