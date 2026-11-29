// Word-level diff between the two sides of an edit.
//
// A made change is usually a sentence rewritten, not a clean deletion, and
// showing it as a red block followed by a green block makes the author read
// both and spot the difference by eye. Diffing at the word level marks only
// what moved, and leaves the untouched words as context (Joseph, 2026-11-26).
import type { Tok } from './types';

export interface Atom {
  /** What the comparison sees. Non-text tokens get an opaque sentinel. */
  text: string;
  /** Set for everything that is not plain text, so it can still be rendered. */
  tok?: Tok;
}

export interface Piece {
  kind: 'same' | 'del' | 'ins';
  atoms: Atom[];
  /** The piece's words joined back up, for display and for tests. */
  text: string;
}

/**
 * Flatten runs into comparable atoms: one per whitespace-separated word, and
 * one per non-text token. A `\cite` or `\ref` is opaque — splitting it into
 * words would let a diff match the "12" in one citation against the "12" in
 * an unrelated one.
 */
export function atoms(runs: Tok[]): Atom[] {
  const out: Atom[] = [];
  for (const t of runs) {
    if (t.k === 'r') {
      for (const w of (t as { v: string }).v.split(/\s+/)) {
        if (w) out.push({ text: w });
      }
    } else {
      out.push({ text: keyOf(t), tok: t });
    }
  }
  return out;
}

/**
 * The comparison key for a non-text token. It must carry the token's
 * identity, not just its kind: keyed on kind alone, swapping \cite{a} for
 * \cite{b} compared equal and the change vanished from the diff.
 *
 * \u0000 cannot occur in the paper's text, so these never collide with a word.
 */
function keyOf(t: Tok): string {
  const v = t as unknown as { keys?: string[]; n?: string[]; label?: string; v?: string };
  if (t.k === 'cite') return `\u0000cite:${(v.keys ?? v.n ?? []).join(',')}`;
  if (t.k === 'ref') return `\u0000ref:${v.label ?? v.v ?? ''}`;
  return `\u0000${t.k}:${v.v ?? ''}`;
}

/** Longest common subsequence over atom keys, as a list of [ai, bi] pairs. */
function lcs(a: Atom[], b: Atom[]): Array<[number, number]> {
  const n = a.length;
  const m = b.length;
  // Trim the common head and tail first: a revision pass usually changes a few
  // words inside an otherwise identical sentence, so this removes nearly all
  // of the quadratic table.
  let head = 0;
  while (head < n && head < m && a[head].text === b[head].text) head++;
  let tail = 0;
  while (tail < n - head && tail < m - head && a[n - 1 - tail].text === b[m - 1 - tail].text) tail++;

  const pairs: Array<[number, number]> = [];
  for (let i = 0; i < head; i++) pairs.push([i, i]);

  const as = a.slice(head, n - tail);
  const bs = b.slice(head, m - tail);
  if (as.length && bs.length) {
    const rows = as.length + 1;
    const cols = bs.length + 1;
    const dp = new Uint32Array(rows * cols);
    for (let i = as.length - 1; i >= 0; i--) {
      for (let j = bs.length - 1; j >= 0; j--) {
        dp[i * cols + j] =
          as[i].text === bs[j].text
            ? dp[(i + 1) * cols + j + 1] + 1
            : Math.max(dp[(i + 1) * cols + j], dp[i * cols + j + 1]);
      }
    }
    let i = 0;
    let j = 0;
    while (i < as.length && j < bs.length) {
      if (as[i].text === bs[j].text) {
        pairs.push([head + i, head + j]);
        i++;
        j++;
      } else if (dp[(i + 1) * cols + j] >= dp[i * cols + j + 1]) {
        i++;
      } else {
        j++;
      }
    }
  }

  for (let k = 0; k < tail; k++) pairs.push([n - tail + k, m - tail + k]);
  return pairs;
}

const join = (xs: Atom[]) => xs.map((x) => (x.tok ? x.text : x.text)).join(' ');

function push(out: Piece[], kind: Piece['kind'], buf: Atom[]) {
  if (!buf.length) return;
  out.push({ kind, atoms: [...buf], text: join(buf) });
  buf.length = 0;
}

/**
 * The two sides as one sequence of same/del/ins pieces. Deletions are emitted
 * before insertions at the same spot, the way a diff reads.
 */
export function wordDiff(before: Atom[], after: Atom[]): Piece[] {
  const pairs = lcs(before, after);
  const out: Piece[] = [];
  const same: Atom[] = [];
  const del: Atom[] = [];
  const ins: Atom[] = [];
  let i = 0;
  let j = 0;

  const flushChanged = () => {
    push(out, 'del', del);
    push(out, 'ins', ins);
  };

  for (const [ai, bj] of pairs) {
    if (i < ai || j < bj) {
      push(out, 'same', same);
      while (i < ai) del.push(before[i++]);
      while (j < bj) ins.push(after[j++]);
      flushChanged();
    }
    same.push(before[ai]);
    i = ai + 1;
    j = bj + 1;
  }
  push(out, 'same', same);
  while (i < before.length) del.push(before[i++]);
  while (j < after.length) ins.push(after[j++]);
  flushChanged();
  return out;
}
