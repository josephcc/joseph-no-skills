// The bundle split into parts and put back together (plans/2026-12-07-shared-session.plan.md §4.4, §6).
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { assembleBundle, diffManifest, hashInput, splitBundle } from '../parts.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
// `ta.py bundle` on tests/make_fixture.py's folder, with the scratch paths replaced by /fixture
const recorded = JSON.parse(fs.readFileSync(path.join(here, 'fixtures', 'bundle.json'), 'utf8'));
const withoutGenerated = (b) => {
  const { generated: _g, ...rest } = b;
  return rest;
};
const clone = (v) => JSON.parse(JSON.stringify(v));

describe('splitBundle / assembleBundle', () => {
  it('round-trips the recorded fixture bundle, without `generated`', () => {
    const parts = splitBundle(recorded);
    expect(parts.generated).toBeUndefined();
    expect(parts.extracts_all).toBeUndefined();
    expect(parts['x:order']).toEqual(recorded.extracts_all.map((e) => e.id));
    expect(Object.keys(parts).filter((k) => k.startsWith('x:') && k !== 'x:order').sort()).toEqual(['x:T-01', 'x:T-02']);
    expect(assembleBundle(clone(parts))).toEqual(withoutGenerated(recorded));
  });
  it('every top-level key but extracts_all and generated is a part under its own name', () => {
    const parts = splitBundle(recorded);
    for (const k of Object.keys(recorded)) {
      if (k === 'extracts_all' || k === 'generated') continue;
      expect(parts[k]).toEqual(recorded[k]);
    }
  });
  it('keeps the order of extracts_all, across transcripts that interleave', () => {
    const b = { a: 1, extracts_all: [{ id: 'E-3', transcript: 'T-02' }, { id: 'E-1', transcript: 'T-01' }, { id: 'E-2', transcript: 'T-02' }] };
    const parts = splitBundle(b);
    expect(parts['x:T-02'].map((e) => e.id)).toEqual(['E-3', 'E-2']);
    expect(assembleBundle(parts)).toEqual(b);
  });
  it('edge cases: no extracts; an extract with no transcript; a transcript with no extracts', () => {
    const none = { codes: [], extracts_all: [], transcript_files: { 'T-01': {} }, generated: 'x' };
    expect(splitBundle(none)['x:order']).toEqual([]);
    expect(assembleBundle(splitBundle(none))).toEqual(withoutGenerated(none));

    const loose = { extracts_all: [{ id: 'E-1' }, { id: 'E-2', transcript: '' }, { id: 'E-3', transcript: 'T-01' }] };
    const parts = splitBundle(loose);
    expect(parts['x:_'].map((e) => e.id)).toEqual(['E-1', 'E-2']);
    expect(assembleBundle(parts)).toEqual(loose);

    const quiet = { transcripts: [{ id: 'T-01' }, { id: 'T-02' }], extracts_all: [{ id: 'E-1', transcript: 'T-01' }] };
    expect(splitBundle(quiet)['x:T-02']).toBeUndefined();
    expect(assembleBundle(splitBundle(quiet))).toEqual(quiet);
  });
  it('a missing x: part, a missing order entry, and an extra extract each give null', () => {
    const parts = splitBundle(recorded);

    const noPart = clone(parts);
    delete noPart['x:T-02'];
    expect(assembleBundle(noPart)).toBe(null);

    const noOrderEntry = clone(parts);
    noOrderEntry['x:order'] = noOrderEntry['x:order'].slice(1);
    expect(assembleBundle(noOrderEntry)).toBe(null);

    const extra = clone(parts);
    extra['x:T-01'] = [...extra['x:T-01'], { id: 'E-9999', transcript: 'T-01' }];
    expect(assembleBundle(extra)).toBe(null);

    const twice = clone(parts);
    twice['x:T-01'] = [...twice['x:T-01'], twice['x:T-01'][0]];
    expect(assembleBundle(twice)).toBe(null);

    const noOrder = clone(parts);
    delete noOrder['x:order'];
    expect(assembleBundle(noOrder)).toBe(null);
  });
});

describe('hashInput', () => {
  it('ignores `generated` and nothing else', () => {
    const v = { generated: '2026-12-07T10:00:00', a: 1, b: { generated: 'kept: only the top level is volatile' } };
    expect(hashInput(v)).toEqual({ a: 1, b: { generated: 'kept: only the top level is volatile' } });
    expect(v.generated).toBe('2026-12-07T10:00:00'); // not mutated
    const plain = { a: 1 };
    expect(hashInput(plain)).toBe(plain);
    expect(hashInput([1, { generated: 1 }])).toEqual([1, { generated: 1 }]);
    expect(hashInput('generated')).toBe('generated');
    expect(hashInput(null)).toBe(null);
    expect(JSON.stringify(hashInput({ ...v, generated: 'another time' }))).toBe(JSON.stringify(hashInput(v)));
  });
});

describe('diffManifest', () => {
  it('names parts added, removed, or with another hash, sorted', () => {
    expect(diffManifest({ a: '1', b: '2', c: '3' }, { a: '1', b: '9', d: '4' })).toEqual(['b', 'c', 'd']);
    expect(diffManifest(null, { a: '1' })).toEqual(['a']);
    expect(diffManifest({ a: '1' }, { a: '1' })).toEqual([]);
  });
});
