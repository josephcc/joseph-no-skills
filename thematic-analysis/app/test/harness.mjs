// Shared by daemon.itest.mjs and soak.mjs: a fixture folder, a daemon of its own, requests made
// with node:http (so Host and the forwarding headers can be set freely), and an event-stream
// reader. Not a test file itself (vitest collects only *.test.*).
//
// Every daemon started here runs with all four overrides (TA_WORKBENCH_PORT=0 and its own
// pidfile, log and home), so it can never meet the real daemon or the real ~/.ta-workbench.
import { execFile, spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { gunzipSync } from 'node:zlib';

const here = path.dirname(fileURLToPath(import.meta.url));
export const APP = path.resolve(here, '..');
export const SKILL = path.resolve(APP, '..');
export const SERVER = path.join(APP, 'server.mjs');
export const TA = path.join(SKILL, 'scripts', 'ta.py');
const MAKE_FIXTURE = path.join(SKILL, 'tests', 'make_fixture.py');

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** A scratch root under os.tmpdir(), realpath'd (macOS puts tmp behind /private). */
export function scratch(prefix = 'ta-daemon-') {
  return fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), prefix)));
}

export function run(bin, argv, opts = {}) {
  return new Promise((resolve, reject) => {
    execFile(bin, argv, { maxBuffer: 64 * 1024 * 1024, ...opts }, (err, stdout, stderr) => {
      if (err) return reject(Object.assign(new Error(`${path.basename(bin)} ${argv.slice(0, 4).join(' ')}: ${stderr || err.message}`), { stdout, stderr, code: err.code }));
      resolve({ stdout, stderr });
    });
  });
}

/** tests/make_fixture.py into `dest`: returns the analysis folder (realpath). */
export async function makeFixture(dest) {
  const { stdout } = await run('uv', ['run', '--quiet', MAKE_FIXTURE, dest]);
  return fs.realpathSync(stdout.trim());
}

/** ta.py on the fixture, with the daemon's environment (so checkpoints land in its home). */
export async function ta(dir, args, env = {}) {
  const { stdout } = await run('uv', ['run', '--quiet', TA, '-d', dir, ...args], { env: { ...process.env, ...env }, cwd: dir });
  return stdout;
}

export function daemonEnv(root, extra = {}) {
  return {
    TA_WORKBENCH_PORT: '0',
    TA_WORKBENCH_PIDFILE: path.join(root, 'workbench.json'),
    TA_WORKBENCH_LOG: path.join(root, 'workbench.log'),
    TA_WORKBENCH_HOME: path.join(root, 'home'),
    TA_WORKBENCH_NO_NGROK: '1',
    ...extra,
  };
}

/** `node server.mjs --serve` as a child, with the four overrides; waits for its pidfile and for
 *  /api/status. stop() kills it and waits for the exit. */
export async function startDaemon(env, { savedPort = false } = {}) {
  for (const k of ['TA_WORKBENCH_PORT', 'TA_WORKBENCH_PIDFILE', 'TA_WORKBENCH_LOG', 'TA_WORKBENCH_HOME'])
    if (!env[k] && env[k] !== '0') throw new Error(`refusing to start a daemon without ${k}`);
  if (savedPort) {
    // The one case with no port override: a daemon resuming a share listens where the share was
    // opened. Only when the home really holds such a share, or this would bind the usual port.
    const saved = JSON.parse(fs.readFileSync(path.join(env.TA_WORKBENCH_HOME, 'share.json'), 'utf8'));
    if (!saved.active || !Number.isInteger(saved.port)) throw new Error('refusing to start without a port: the home holds no open share with one');
    env = { ...env, TA_WORKBENCH_PORT: '' };
  }
  try {
    fs.unlinkSync(env.TA_WORKBENCH_PIDFILE);
  } catch {
    /* none */
  }
  const out = fs.openSync(env.TA_WORKBENCH_LOG, 'a');
  const child = spawn(process.execPath, [SERVER, '--serve'], { env: { ...process.env, ...env }, stdio: ['ignore', out, out] });
  fs.closeSync(out);
  let exited = false;
  const exit = new Promise((r) => child.once('exit', (code, sig) => ((exited = true), r({ code, sig }))));
  const stop = async () => {
    if (!exited) child.kill('SIGTERM');
    const done = await Promise.race([exit, sleep(5000).then(() => null)]);
    if (!done && !exited) {
      child.kill('SIGKILL');
      await exit;
    }
  };
  try {
    let pf = null;
    for (let i = 0; i < 200 && !pf; i++) {
      if (exited) throw new Error(`the daemon exited at start; see ${env.TA_WORKBENCH_LOG}`);
      try {
        pf = JSON.parse(fs.readFileSync(env.TA_WORKBENCH_PIDFILE, 'utf8'));
        if (pf.pid !== child.pid) pf = null;
      } catch {
        await sleep(50);
      }
    }
    if (!pf) throw new Error(`no pidfile after 10 s; see ${env.TA_WORKBENCH_LOG}`);
    for (let i = 0; i < 100; i++) {
      const r = await request(pf.port, { path: '/api/status' }).catch(() => null);
      if (r?.status === 200) return { port: pf.port, pid: child.pid, child, stop, exit };
      await sleep(50);
    }
    throw new Error('the daemon never answered /api/status');
  } catch (e) {
    await stop();
    throw e;
  }
}

/** One request to 127.0.0.1:<port>. The body is decoded (gunzipped when it came gzipped). */
export function request(port, { method = 'GET', path: p = '/', headers = {}, body, timeout = 60_000 } = {}) {
  return new Promise((resolve, reject) => {
    const data = body === undefined ? null : Buffer.from(typeof body === 'string' ? body : JSON.stringify(body));
    const h = { ...headers };
    if (data) {
      h['content-type'] ??= 'application/json';
      h['content-length'] = String(data.length);
    }
    if (!Object.keys(h).some((k) => k.toLowerCase() === 'host')) h.host = `127.0.0.1:${port}`;
    const req = http.request({ host: '127.0.0.1', port, method, path: p, headers: h, agent: false }, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => {
        const raw = Buffer.concat(chunks);
        const gz = /gzip/i.test(String(res.headers['content-encoding'] ?? ''));
        const buf = gz && raw.length ? gunzipSync(raw) : raw;
        const text = buf.toString('utf8');
        let json;
        try {
          json = text ? JSON.parse(text) : undefined;
        } catch {
          json = undefined;
        }
        resolve({ status: res.statusCode, headers: res.headers, raw, text, json, gzipped: gz });
      });
      res.on('error', reject);
    });
    req.setTimeout(timeout, () => req.destroy(new Error(`timeout: ${method} ${p}`)));
    req.on('error', reject);
    if (data) req.write(data);
    req.end();
  });
}

/** An event stream reader: every event as { event, data }, and waitFor(pred). */
export function openStream(port, { path: p, headers = {} }) {
  return new Promise((resolve, reject) => {
    const events = [];
    const waiters = [];
    let ended = false;
    let buf = '';
    const h = { accept: 'text/event-stream', ...headers };
    if (!Object.keys(h).some((k) => k.toLowerCase() === 'host')) h.host = `127.0.0.1:${port}`;
    const req = http.request({ host: '127.0.0.1', port, method: 'GET', path: p, headers: h, agent: false }, (res) => {
      const stream = {
        status: res.statusCode,
        headers: res.headers,
        events,
        get ended() {
          return ended;
        },
        raw: '',
        beats: 0,
        close() {
          req.destroy();
        },
        /** The first event (from `from` on) that satisfies pred; rejects after `timeout`. */
        waitFor(pred, { from = 0, timeout = 20_000 } = {}) {
          const hit = events.slice(from).find(pred);
          if (hit) return Promise.resolve(hit);
          return new Promise((res2, rej2) => {
            const w = { pred, from, res: res2 };
            waiters.push(w);
            setTimeout(() => {
              const i = waiters.indexOf(w);
              if (i >= 0) {
                waiters.splice(i, 1);
                rej2(new Error(`no matching event in ${timeout} ms; saw ${events.map((e) => e.event).join(', ') || 'nothing'}`));
              }
            }, timeout).unref();
          });
        },
        waitEnd(timeout = 10_000) {
          if (ended) return Promise.resolve(true);
          return Promise.race([new Promise((r) => res.once('close', () => r(true))), sleep(timeout).then(() => ended)]);
        },
      };
      res.setEncoding('utf8');
      res.on('data', (chunk) => {
        stream.raw += chunk;
        buf += chunk;
        let i;
        while ((i = buf.indexOf('\n\n')) >= 0) {
          const block = buf.slice(0, i);
          buf = buf.slice(i + 2);
          let event = 'message';
          const data = [];
          for (const line of block.split('\n')) {
            if (line.startsWith(':')) continue;
            if (line.startsWith('event: ')) event = line.slice(7);
            else if (line.startsWith('data: ')) data.push(line.slice(6));
          }
          if (!data.length) continue;
          if (event === 'ka') {
            // the stream saying it is alive: counted, and kept out of `events`, which the tests index
            stream.beats += 1;
            continue;
          }
          let parsed;
          try {
            parsed = JSON.parse(data.join('\n'));
          } catch {
            parsed = data.join('\n');
          }
          const ev = { event, data: parsed, at: Date.now() };
          events.push(ev);
          for (const w of [...waiters]) {
            if (events.indexOf(ev) >= w.from && w.pred(ev)) {
              waiters.splice(waiters.indexOf(w), 1);
              w.res(ev);
            }
          }
        }
      });
      res.on('close', () => (ended = true));
      res.on('end', () => (ended = true));
      resolve(stream);
    });
    req.on('error', (e) => (e.code === 'ECONNRESET' ? null : reject(e)));
    req.end();
  });
}

/** Headers of a request that came through a tunnel: a public Host and the forwarding headers.
 *  With `origin`, the page's own Origin (what a browser sends on a POST). */
export function tunnelHeaders({ cookie, origin = true, host = 'share.example.test', proto = 'https' } = {}) {
  return {
    host,
    'x-forwarded-for': '203.0.113.9',
    'x-forwarded-host': host,
    'x-forwarded-proto': proto,
    ...(origin ? { origin: `${proto}://${host}` } : {}),
    ...(cookie ? { cookie: `ta_s=${cookie}` } : {}),
  };
}

export const LOCAL = { origin: 'http://localhost' };

/** The applied rows across reviews/*-applied.jsonl. */
export function appliedRows(dir) {
  const reviews = path.join(dir, 'reviews');
  if (!fs.existsSync(reviews)) return [];
  return fs
    .readdirSync(reviews)
    .filter((f) => f.endsWith('-applied.jsonl'))
    .sort()
    .flatMap((f) =>
      fs
        .readFileSync(path.join(reviews, f), 'utf8')
        .split('\n')
        .filter((l) => l.trim())
        .map((l) => JSON.parse(l)),
    );
}

export function readJsonl(file) {
  if (!fs.existsSync(file)) return [];
  return fs
    .readFileSync(file, 'utf8')
    .split('\n')
    .filter((l) => l.trim())
    .map((l) => JSON.parse(l));
}

/** A page's half of sync: merge an answer into what it held; null when the parts do not fit. */
export function merge(held, answer, assembleBundle) {
  const parts = {};
  for (const [name, hash] of Object.entries(answer.manifest)) {
    if (Object.hasOwn(answer.parts, name)) parts[name] = answer.parts[name];
    else if (held.manifest[name] === hash && Object.hasOwn(held.parts, name)) parts[name] = held.parts[name];
    else return null;
  }
  const bundle = assembleBundle(parts);
  return bundle ? { parts, manifest: { ...answer.manifest }, rev: answer.rev, bundle } : null;
}

export const withoutGenerated = (b) => {
  const { generated: _g, ...rest } = b ?? {};
  return rest;
};
