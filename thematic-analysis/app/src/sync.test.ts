import { describe, expect, it } from 'vitest';
import { hashInput, splitBundle } from '../parts.mjs';
import type { SyncAnswer } from './api';
import { afterFailure, bareEtag, derivedNeedsFetch, EMPTY_HELD, merge, sameEtag } from './sync';
import type { Held } from './sync';

// A small bundle of the real shape where it matters: plain parts, extracts split by transcript, a
// `generated` the protocol drops, and a part with its own `generated` inside.
const ex = (id: string, transcript: string, codes: string[] = []) => ({ id, transcript, codes, text: `text of ${id}` });
function fixture() {
  return {
    study: 'Reading group',
    root: '/abs/analysis',
    codes: [{ id: 'trust' }, { id: 'pace' }],
    themes: [{ id: 'TH1', codes: ['trust'] }],
    inbox: [],
    dupes: [],
    cooccur: { generated: '2026-12-07T09:00:00', pairs: [] },
    extracts_all: [ex('E-1', 'T-01', ['trust']), ex('E-2', 'T-02', ['pace']), ex('E-3', 'T-01', ['pace'])],
    generated: '2026-12-07T09:00:00',
  };
}

// The daemon's hash is a sha1 prefix; any function of the hash input does for the page's logic.
const hashOf = (v: unknown) => JSON.stringify(hashInput(v));
const manifestOf = (parts: Record<string, unknown>) => Object.fromEntries(Object.entries(parts).map(([k, v]) => [k, hashOf(v)]));
const revOf = (m: Record<string, string>) => Object.keys(m).sort().map((k) => `${k}:${m[k]}`).join('|');

/** What the daemon would answer to `have`: every hash, and the parts whose hash differs. */
function answer(bundle: Record<string, unknown>, have: Record<string, string>): SyncAnswer {
  const parts = splitBundle(bundle);
  const manifest = manifestOf(parts);
  const sent: Record<string, unknown> = {};
  for (const [k, h] of Object.entries(manifest)) if (have[k] !== h) sent[k] = parts[k];
  return { rev: revOf(manifest), manifest, parts: sent };
}

function load(bundle: Record<string, unknown>): Held {
  const r = merge(EMPTY_HELD, answer(bundle, {}));
  if (!r) throw new Error('first load did not merge');
  return r.held;
}

describe('merge', () => {
  it('assembles the whole bundle on first load, without `generated`', () => {
    const b = fixture();
    const r = merge(EMPTY_HELD, answer(b, {}));
    expect(r).not.toBeNull();
    const { generated: _drop, ...rest } = b;
    void _drop;
    expect(r!.bundle).toEqual(rest);
    expect(r!.held.rev).toBe(revOf(manifestOf(splitBundle(b))));
    expect(Object.keys(r!.held.manifest).sort()).toEqual(Object.keys(r!.held.parts).sort());
    expect(r!.held.bundle).toBe(r!.bundle);
  });

  it('takes the parts that moved and keeps the rest, by identity', () => {
    const b1 = fixture();
    const held = load(b1);
    const b2 = { ...fixture(), codes: [{ id: 'trust' }, { id: 'pace' }, { id: 'calm' }] };
    b2.extracts_all = [ex('E-1', 'T-01', ['trust', 'calm']), ex('E-2', 'T-02', ['pace']), ex('E-3', 'T-01', ['pace'])];
    const a = answer(b2, held.manifest);
    expect(Object.keys(a.parts).sort()).toEqual(['codes', 'x:T-01']);
    const r = merge(held, a)!;
    expect(r).not.toBeNull();
    expect(r.bundle.codes).toEqual(b2.codes);
    expect(r.bundle.extracts_all.map((e) => e.codes)).toEqual([['trust', 'calm'], ['pace'], ['pace']]);
    // What did not move is the very object held before: the views memoise on it.
    expect(r.bundle.themes).toBe(held.bundle!.themes);
    expect(r.bundle.cooccur).toBe(held.bundle!.cooccur);
    expect(r.held.parts['x:T-02']).toBe(held.parts['x:T-02']);
    expect(r.bundle.extracts_all[1]).toBe(held.bundle!.extracts_all[1]);
    // An x: part moved, so the list is new.
    expect(r.bundle.extracts_all).not.toBe(held.bundle!.extracts_all);
  });

  it('keeps extracts_all itself when no x: part moved', () => {
    const held = load(fixture());
    const b2 = { ...fixture(), inbox: [{ id: 'op-0001', op: 'comment' }] };
    const a = answer(b2, held.manifest);
    expect(Object.keys(a.parts)).toEqual(['inbox']);
    const r = merge(held, a)!;
    expect(r.bundle.inbox).toEqual(b2.inbox);
    expect(r.bundle.extracts_all).toBe(held.bundle!.extracts_all);
    expect(r.bundle).not.toBe(held.bundle);
  });

  it('hands back the same bundle object when nothing moved', () => {
    const held = load(fixture());
    const a = answer(fixture(), held.manifest);
    expect(a.parts).toEqual({});
    const r = merge(held, a)!;
    expect(r.bundle).toBe(held.bundle);
    expect(r.held.parts).toEqual(held.parts);
  });

  it('drops a part the manifest no longer names', () => {
    const held = load(fixture());
    const { dupes: _gone, ...b2 } = fixture();
    void _gone;
    const r = merge(held, answer(b2, held.manifest))!;
    expect(r).not.toBeNull();
    expect('dupes' in r.bundle).toBe(false);
    expect('dupes' in r.held.parts).toBe(false);
    expect('dupes' in r.held.manifest).toBe(false);
  });

  it('gives null for a part the manifest names that neither side has', () => {
    const held = load(fixture());
    const a = answer(fixture(), held.manifest);
    a.manifest = { ...a.manifest, spread: 'h-spread' };
    expect(merge(held, a)).toBeNull();
  });

  it('gives null when a held part does not carry the hash the manifest names and was not sent', () => {
    const held = load(fixture());
    const a = answer(fixture(), held.manifest);
    a.manifest = { ...a.manifest, codes: 'a-hash-this-page-never-held' };
    expect(merge(held, a)).toBeNull();
  });

  it('gives null when the parts do not assemble', () => {
    const held = load(fixture());
    const b2 = fixture();
    const a = answer(b2, held.manifest);
    // An order that names an extract no x: part holds.
    a.parts['x:order'] = ['E-1', 'E-2', 'E-3', 'E-4'];
    a.manifest['x:order'] = 'moved';
    expect(merge(held, a)).toBeNull();
    // And a first load that does not fit either.
    const full = answer(b2, {});
    delete full.parts['x:T-02'];
    full.manifest = Object.fromEntries(Object.entries(full.manifest).filter(([k]) => k !== 'x:T-02'));
    expect(merge(EMPTY_HELD, full)).toBeNull();
  });

  it('gives null for an answer with no manifest', () => {
    expect(merge(EMPTY_HELD, {} as SyncAnswer)).toBeNull();
    expect(merge(EMPTY_HELD, null as unknown as SyncAnswer)).toBeNull();
  });

  it('starts over cleanly from nothing after a misfit', () => {
    const held = load(fixture());
    const b2 = { ...fixture(), themes: [] };
    const r = merge(EMPTY_HELD, answer(b2, {}))!;
    expect(r.bundle.themes).toEqual([]);
    expect(r.bundle.themes).not.toBe(held.bundle!.themes);
  });
});

describe('etags', () => {
  it('strips quotes and a weak prefix', () => {
    expect(bareEtag('"abc123"')).toBe('abc123');
    expect(bareEtag('W/"abc123"')).toBe('abc123');
    expect(bareEtag('abc123')).toBe('abc123');
    expect(bareEtag(' "abc123" ')).toBe('abc123');
    expect(bareEtag(null)).toBeNull();
    expect(bareEtag('')).toBeNull();
    expect(bareEtag('""')).toBeNull();
  });
  it('compares with the quotes stripped, and nothing equals a missing etag', () => {
    expect(sameEtag('"abc"', 'abc')).toBe(true);
    expect(sameEtag('W/"abc"', '"abc"')).toBe(true);
    expect(sameEtag('abc', 'abd')).toBe(false);
    expect(sameEtag(null, null)).toBe(false);
    expect(sameEtag('abc', null)).toBe(false);
  });
});

describe('the derived rule', () => {
  const key = 'transcript:T-01';
  it('needs nothing when the key is listed with the etag held', () => {
    expect(derivedNeedsFetch({ [key]: 'abc' }, key, 'abc')).toBe(false);
    expect(derivedNeedsFetch({ [key]: '"abc"' }, key, 'abc')).toBe(false);
  });
  it('fetches when the key is listed with another etag', () => {
    expect(derivedNeedsFetch({ [key]: 'abd' }, key, 'abc')).toBe(true);
  });
  it('fetches when the key is not listed at all', () => {
    expect(derivedNeedsFetch({ 'transcript:T-02': 'abc' }, key, 'abc')).toBe(true);
    expect(derivedNeedsFetch({}, key, 'abc')).toBe(true);
    expect(derivedNeedsFetch(null, key, 'abc')).toBe(true);
  });
  it('fetches when nothing is held for the key', () => {
    expect(derivedNeedsFetch({ [key]: 'abc' }, key, null)).toBe(true);
  });
});

describe('after a failed derived fetch', () => {
  it('shows the error only when there is nothing on screen', () => {
    expect(afterFailure(false, false)).toBe('error');
    expect(afterFailure(false, true)).toBe('error');
  });
  it('keeps a view on screen, retries once, then waits for the next trigger', () => {
    expect(afterFailure(true, false)).toBe('retry');
    expect(afterFailure(true, true)).toBe('wait');
  });
});
