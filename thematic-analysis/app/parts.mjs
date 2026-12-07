// The bundle, split into named parts and put back together.
//
// `ta.py bundle` returns one object with some thirty top-level keys; a gesture changes a
// handful of them. The daemon hashes each part, tells the pages which hashes moved, and a
// page asks only for the parts it lacks (plans/2026-12-07-shared-session.plan.md §4.4).
// A part is always replaced whole: nothing here patches inside one, so a page can never
// hold a value the script did not compute.
//
// Plain ES module with no Node imports: the daemon imports it as is, and the page imports
// it through parts.d.mts.

/** Keys that change on every run without the data changing; left out of a part's hash. */
export const VOLATILE = ['generated'];

const ORDER = 'x:order';
const LOOSE = 'x:_';
const isPlain = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const partOf = (e) => (e && typeof e.transcript === 'string' && e.transcript ? `x:${e.transcript}` : LOOSE);

/** bundle -> { [part]: value }. Every top-level key is a part under its own name, except
 *  `generated` (dropped) and `extracts_all`, which becomes `x:order` (the ids, in order) and
 *  one `x:<transcript id>` per transcript holding that transcript's extracts in order. */
export function splitBundle(bundle) {
  const parts = {};
  for (const [k, v] of Object.entries(bundle)) {
    if (k === 'extracts_all' || VOLATILE.includes(k)) continue;
    parts[k] = v;
  }
  const all = Array.isArray(bundle.extracts_all) ? bundle.extracts_all : [];
  parts[ORDER] = all.map((e) => e.id);
  for (const e of all) (parts[partOf(e)] ??= []).push(e);
  return parts;
}

/** { [part]: value } -> bundle, or null when the parts do not fit together: an id in
 *  `x:order` that no `x:` part holds, an extract no order entry names, or an id twice.
 *  The caller's answer to null is to ask for everything again. */
export function assembleBundle(parts) {
  const order = parts[ORDER];
  if (!Array.isArray(order)) return null;
  const bundle = {};
  const byId = new Map();
  for (const [k, v] of Object.entries(parts)) {
    if (k === ORDER) continue;
    if (!k.startsWith('x:')) {
      bundle[k] = v;
      continue;
    }
    if (!Array.isArray(v)) return null;
    for (const e of v) {
      if (!e || byId.has(e.id)) return null;
      byId.set(e.id, e);
    }
  }
  if (byId.size !== order.length) return null;
  const all = [];
  for (const id of order) {
    const e = byId.get(id);
    if (e === undefined) return null;
    all.push(e);
  }
  bundle.extracts_all = all;
  return bundle;
}

/** What a part's hash is taken over: the value, minus volatile keys at its top level. */
export function hashInput(value) {
  if (!isPlain(value) || !VOLATILE.some((k) => k in value)) return value;
  const out = { ...value };
  for (const k of VOLATILE) delete out[k];
  return out;
}

/** Part names that were added, removed, or changed hash between two manifests, sorted. */
export function diffManifest(before, after) {
  const names = new Set([...Object.keys(before ?? {}), ...Object.keys(after ?? {})]);
  return [...names].filter((n) => (before ?? {})[n] !== (after ?? {})[n]).sort();
}
