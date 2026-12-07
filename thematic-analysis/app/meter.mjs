// What went through the tunnel this month, as this daemon counted it
// (plans/2026-12-07-shared-session.plan.md §4.5).
//
// ngrok's free plan meters requests (20,000) and bytes out (1 GiB) per month. For every request
// that is not the host's (anything not addressed to localhost, or carrying a forwarding header)
// the meter counts one request and the bytes written to the socket for it: `socket.bytesWritten`
// after minus before, and for an event stream each write as it happens. Requests ngrok answers
// itself (its interstitial) never reach us, so ngrok's dashboard stays the authority.
//
// Totals are kept per month in `<home>/usage.json`, written at most every 10 s and at exit.
import fs from 'node:fs';
import path from 'node:path';
import { writePrivate } from './share.mjs';

export const DEFAULT_LIMITS = { requests: 20000, bytes: 1073741824 };
const FLUSH_MS = 10_000;

export const monthOf = (d = new Date()) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;

/** `tunnelLimits` from config.json: absent -> the free plan's; null -> no limits; an object ->
 *  each key it gives (a number, or null for "no limit on this one"), the default for the rest. */
export function limitsFrom(config) {
  if (!config || typeof config !== 'object' || !('tunnelLimits' in config)) return { ...DEFAULT_LIMITS };
  const t = config.tunnelLimits;
  if (t === null) return null;
  if (typeof t !== 'object') return { ...DEFAULT_LIMITS };
  const pick = (k) => (t[k] === null ? null : Number.isFinite(t[k]) && t[k] >= 0 ? t[k] : DEFAULT_LIMITS[k]);
  return { requests: pick('requests'), bytes: pick('bytes') };
}

/**
 * createMeter({ home, limits, now, log })
 *   limits() -> { requests, bytes } | null     read when usage() is asked, so config edits apply
 */
export function createMeter({ home, limits = () => ({ ...DEFAULT_LIMITS }), now = () => new Date(), log = () => {} }) {
  const file = path.join(home, 'usage.json');
  let months = {};
  try {
    const raw = JSON.parse(fs.readFileSync(file, 'utf8'));
    if (raw && typeof raw.months === 'object' && raw.months) {
      for (const [m, v] of Object.entries(raw.months)) {
        if (/^\d{4}-\d{2}$/.test(m) && v && typeof v === 'object') months[m] = { requests: Number(v.requests) || 0, bytes: Number(v.bytes) || 0 };
      }
    }
  } catch {
    /* first run, or unreadable: start from zero */
  }
  let dirty = false;
  let timer = null;

  const bucket = () => (months[monthOf(now())] ??= { requests: 0, bytes: 0 });
  function flush() {
    clearTimeout(timer);
    timer = null;
    if (!dirty) return;
    dirty = false;
    try {
      writePrivate(home, file, JSON.stringify({ version: 1, months }, null, 2) + '\n');
    } catch (e) {
      log(`usage.json: ${e?.message ?? e}`);
    }
  }
  function touch() {
    dirty = true;
    if (!timer) {
      timer = setTimeout(flush, FLUSH_MS);
      timer.unref?.();
    }
  }
  const addBytes = (n) => {
    if (!(n > 0)) return;
    bucket().bytes += n;
    touch();
  };

  return {
    /** Count one non-host request now, and its bytes when the response closes. Returns a handle
     *  whose add(n) counts a stream's writes as they happen; the close reconciles with the
     *  socket's own count (headers, chunk framing) without counting anything twice. */
    track(req, res) {
      bucket().requests++;
      touch();
      const sock = req.socket;
      const before = sock?.bytesWritten ?? 0;
      let live = 0;
      res.once('close', () => {
        const delta = Math.max(0, (sock?.bytesWritten ?? before) - before);
        addBytes(Math.max(0, delta - live));
      });
      return {
        add(n) {
          if (!(n > 0)) return;
          live += n;
          addBytes(n);
        },
      };
    },
    usage() {
      const m = monthOf(now());
      const b = months[m] ?? { requests: 0, bytes: 0 };
      let lim;
      try {
        lim = limits();
      } catch {
        lim = { ...DEFAULT_LIMITS };
      }
      return { month: m, requests: b.requests, bytes: b.bytes, limits: lim };
    },
    flush,
  };
}
