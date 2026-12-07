// A local stand-in for ngrok, so a real browser (or the soak test) can be a guest on this machine
// with no tunnel and no data leaving it (plans/2026-12-07-shared-session.plan.md §6).
//
//   node app/fake-tunnel.mjs --to <daemon port> [--port N] [--proto http|https]
//
// It does to a request what ngrok does: keeps the Host it received, and adds X-Forwarded-For,
// X-Forwarded-Proto and X-Forwarded-Host. Responses stream through as they come, so the event
// stream works. It listens on 127.0.0.1 only and forwards only to 127.0.0.1.
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export function startFakeTunnel({ to, port = 0, proto = 'http', forwardedFor = '203.0.113.9' }) {
  const server = http.createServer((req, res) => {
    const headers = { ...req.headers };
    delete headers.connection;
    delete headers['keep-alive'];
    headers['x-forwarded-for'] = forwardedFor;
    headers['x-forwarded-proto'] = proto;
    headers['x-forwarded-host'] = req.headers.host ?? '';
    const up = http.request({ host: '127.0.0.1', port: to, method: req.method, path: req.url, headers }, (ur) => {
      const out = { ...ur.headers };
      delete out.connection;
      delete out['keep-alive'];
      res.writeHead(ur.statusCode ?? 502, out);
      res.flushHeaders();
      ur.pipe(res);
    });
    up.on('error', (e) => {
      if (!res.headersSent) res.writeHead(502, { 'Content-Type': 'text/plain' });
      res.end(`fake tunnel: ${e.message}\n`);
    });
    // a guest closing its tab must close the daemon's side too, or its event stream lingers
    res.on('close', () => up.destroy());
    req.pipe(up);
  });
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(port, '127.0.0.1', () => {
      const p = server.address().port;
      const close = () =>
        new Promise((r) => {
          server.close(() => r());
          server.closeAllConnections(); // open event streams would otherwise hold close() forever
        });
      resolve({ server, port: p, url: `http://127.0.0.1:${p}`, close });
    });
  });
}

const isMain = !!process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1]);
if (isMain) {
  const argv = process.argv.slice(2);
  const opt = (name, dflt) => {
    const i = argv.indexOf(name);
    return i >= 0 && argv[i + 1] !== undefined ? argv[i + 1] : dflt;
  };
  const to = Number(opt('--to', ''));
  if (!Number.isInteger(to) || to <= 0) {
    console.error('usage: node fake-tunnel.mjs --to <daemon port> [--port N] [--proto http|https]');
    process.exit(2);
  }
  const t = await startFakeTunnel({ to, port: Number(opt('--port', 0)) || 0, proto: opt('--proto', 'http') });
  console.log(`fake tunnel: ${t.url} -> http://127.0.0.1:${to} (every request arrives as a guest's)`);
  for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => t.close().then(() => process.exit(0)));
}
