import { describe, expect, test } from 'vitest';

import { atoms, wordDiff, type Piece } from './worddiff';
import type { Tok } from './types';

const r = (v: string): Tok => ({ k: 'r', v }) as Tok;
const cite = (n: string[]): Tok => ({ k: 'cite', n, keys: n }) as Tok;

/** Compact a diff into "same|-del|+ins" strings, for readable assertions. */
const show = (ps: Piece[]) =>
  ps.map((p) => (p.kind === 'same' ? '' : p.kind === 'del' ? '-' : '+') + p.text);

describe('atoms', () => {
  test('splits text into words and keeps whitespace out of the comparison', () => {
    expect(atoms([r('a quick brown fox')]).map((a) => a.text)).toEqual([
      'a',
      'quick',
      'brown',
      'fox',
    ]);
  });

  test('a cite or ref is one opaque atom, never split into words', () => {
    const got = atoms([r('as shown by '), cite(['12', '13']), r(' earlier')]);
    // The key carries the citation's identity, not just its kind — see the
    // swapped-cite test below for why.
    expect(got.map((a) => a.text)).toEqual(['as', 'shown', 'by', '\u0000cite:12,13', 'earlier']);
    // The token is carried through so it can still be rendered properly.
    expect(got[3].tok?.k).toBe('cite');
  });

  test('punctuation stays attached to its word', () => {
    expect(atoms([r('ideas, and new ones.')]).map((a) => a.text)).toEqual([
      'ideas,',
      'and',
      'new',
      'ones.',
    ]);
  });
});

describe('wordDiff', () => {
  test('marks only the words that changed, keeping the rest as context', () => {
    // Joseph's example (2026-11-26): the whole sentence used to render as one
    // red block plus one green block, so auditing it meant reading both and
    // spotting the difference by eye.
    const before = atoms([
      r('by allowing users to interactively progress from exploring existing ideas from the literature and hypothesizing new ones.'),
    ]);
    const after = atoms([
      r('by allowing users to move from exploring ideas in the literature to hypothesizing new ones.'),
    ]);
    expect(show(wordDiff(before, after))).toEqual([
      'by allowing users to',
      '-interactively progress',
      '+move',
      'from exploring',
      '-existing',
      'ideas',
      '-from',
      '+in',
      'the literature',
      '-and',
      '+to',
      'hypothesizing new ones.',
    ]);
  });

  test('a pure deletion is all del, a pure insertion all ins', () => {
    expect(show(wordDiff(atoms([r('one two')]), []))).toEqual(['-one two']);
    expect(show(wordDiff([], atoms([r('one two')])))).toEqual(['+one two']);
  });

  test('identical sides produce a single same run', () => {
    expect(show(wordDiff(atoms([r('no change here')]), atoms([r('no change here')])))).toEqual([
      'no change here',
    ]);
  });

  test('a replaced cite shows as del then ins, not as changed prose', () => {
    const before = atoms([r('see '), cite(['1'])]);
    const after = atoms([r('see '), cite(['2'])]);
    const got = wordDiff(before, after);
    expect(got[0].kind).toBe('same');
    expect(got.filter((p) => p.kind !== 'same')).toHaveLength(2);
  });

  test('deletions come before insertions at the same spot, as in a diff', () => {
    const got = wordDiff(atoms([r('alpha old gamma')]), atoms([r('alpha new gamma')]));
    const kinds = got.map((p) => p.kind);
    expect(kinds).toEqual(['same', 'del', 'ins', 'same']);
  });

  test('does not choke on a long rewrite', () => {
    const a = atoms([r(Array.from({ length: 400 }, (_, i) => `w${i}`).join(' '))]);
    const b = atoms([r(Array.from({ length: 400 }, (_, i) => `w${i * 2}`).join(' '))]);
    expect(() => wordDiff(a, b)).not.toThrow();
  });
});
