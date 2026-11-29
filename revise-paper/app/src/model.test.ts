import { describe, expect, it } from 'vitest';
import { buildBlocks, nextUndecided, orderGroups, roles, sections, styleProps, type Block, type Inline } from './model';
import type { Doc, EditInfo, GroupState, Tok } from './types';

const edit = (id: string, kind: 'applied' | 'proposed', side: 'old' | 'new', extra: Partial<EditInfo> = {}): EditInfo => ({
  id,
  group: id.split('.')[0],
  kind,
  file: 'a.tex',
  side,
  why: '',
  words: -1,
  counted: true,
  inside: null,
  line: 1,
  stale: false,
  old_runs: [{ k: 'r', v: 'OLD', s: [] }],
  new_runs: [{ k: 'r', v: 'NEW', s: [] }],
  old_src: '',
  new_src: '',
  new_was: null,
  ...extra,
});

const gs = (kind: 'applied' | 'proposed', choice: GroupState['choice'], want: 'old' | 'new', side: 'old' | 'new'): GroupState => ({
  kind,
  choice,
  want,
  side,
  delta: 0,
  words: 0,
  moot: null,
  stale: false,
  note: null,
  pending: false,
  threads: [],
});

const r = (v: string): Tok => ({ k: 'r', v, s: [] });
const mark = (e: 's' | 'e', id: string): Tok => ({ k: 'mark', e, id, s: [] });

function inlines(blocks: Block[]): Inline[] {
  const out: Inline[] = [];
  const walk = (bs: Block[]) => {
    for (const b of bs) {
      if (b.type === 'p') out.push(...b.items);
      if (b.type === 'list') b.items.forEach(walk);
      if (b.type === 'quote') walk(b.blocks);
    }
  };
  walk(blocks);
  return out;
}

describe('buildBlocks', () => {
  it('carries an edit across a paragraph break', () => {
    const edits = { A1: edit('A1', 'applied', 'new') };
    const blocks = buildBlocks([r('a '), mark('s', 'A1'), r('b'), { k: 'par' }, r('c'), mark('e', 'A1'), r(' d')], edits);
    const paras = blocks.filter((b) => b.type === 'p');
    expect(paras).toHaveLength(2);
    const texts = inlines(blocks).filter((i) => i.kind === 'tok');
    expect(texts.map((i) => [(i.tok as { v: string }).v, i.edits])).toEqual([
      ['a ', []],
      ['b', ['A1']],
      ['c', ['A1']],
      [' d', []],
    ]);
  });

  it('puts the old text first: at the start mark for a made cut, at the end mark for a proposal', () => {
    const edits = { A1: edit('A1', 'applied', 'new'), 'P1.1': edit('P1.1', 'proposed', 'old') };
    const blocks = buildBlocks(
      [mark('s', 'A1'), r('cut'), mark('e', 'A1'), r(' '), mark('s', 'P1.1'), r('orig'), mark('e', 'P1.1')],
      edits,
    );
    const seq = inlines(blocks).map((i) => (i.kind === 'side' ? `side:${i.edit}` : i.kind === 'anchor' ? `@${i.edit}` : (i.tok as { v: string }).v));
    expect(seq).toEqual(['@A1', 'side:A1', 'cut', ' ', '@P1.1', 'orig', 'side:P1.1']);
  });

  it('builds lists and keeps figures as blocks that know their edits', () => {
    const toks: Tok[] = [
      { k: 'list', ordered: false },
      { k: 'item', label: [] },
      r('one'),
      { k: 'item', label: [] },
      mark('s', 'A1'),
      r('two'),
      { k: '/list' },
      { k: 'fig', num: '1', images: [], caption: [], tables: [] },
      mark('e', 'A1'),
    ];
    const blocks = buildBlocks(toks, { A1: edit('A1', 'applied', 'new') });
    const list = blocks.find((b) => b.type === 'list');
    expect(list && list.type === 'list' && list.items.length).toBe(2);
    const fig = blocks.find((b) => b.type === 'fig');
    expect(fig && fig.edits).toEqual(['A1']);
  });
});

describe('container coverage', () => {
  it('wraps a list in an edit only when the edit covers the whole list', () => {
    const toks: Tok[] = [
      mark('s', 'P1.1'),
      { k: 'list', ordered: false },
      { k: 'item', label: [] },
      r('one'),
      mark('e', 'P1.1'),
      { k: 'item', label: [] },
      r('two'),
      { k: '/list' },
    ];
    const blocks = buildBlocks(toks, { 'P1.1': edit('P1.1', 'proposed', 'old') });
    const list = blocks.find((b) => b.type === 'list');
    expect(list?.type === 'list' && list.edits).toEqual([]);
    expect(list?.type === 'list' && list.itemEdits).toEqual([[], []]);
  });

  it('records the edits that cover each list item and a whole quote', () => {
    const toks: Tok[] = [
      mark('s', 'P1.1'),
      { k: 'quote' },
      { k: 'list', ordered: true },
      { k: 'item', label: [] },
      r('one'),
      { k: 'item', label: [] },
      mark('s', 'A2'),
      r('two'),
      mark('e', 'A2'),
      { k: '/list' },
      { k: '/quote' },
      mark('e', 'P1.1'),
    ];
    const blocks = buildBlocks(toks, { 'P1.1': edit('P1.1', 'proposed', 'old'), A2: edit('A2', 'applied', 'new') });
    const quote = blocks.find((b) => b.type === 'quote');
    expect(quote?.type === 'quote' && quote.edits).toEqual(['P1.1']);
    const list = quote?.type === 'quote' ? quote.blocks.find((b) => b.type === 'list') : undefined;
    expect(list?.type === 'list' && list.edits).toEqual(['P1.1']);
    expect(list?.type === 'list' && list.itemEdits).toEqual([['P1.1'], ['P1.1']]);
  });

  it('keeps every enclosing edit on a block, outermost first', () => {
    const toks: Tok[] = [mark('s', 'P1.1'), mark('s', 'A2'), { k: 'fig', num: '1', images: [], caption: [], tables: [] }, mark('e', 'A2'), mark('e', 'P1.1')];
    const blocks = buildBlocks(toks, { 'P1.1': edit('P1.1', 'proposed', 'old'), A2: edit('A2', 'applied', 'new') });
    const fig = blocks.find((b) => b.type === 'fig');
    expect(fig && fig.edits).toEqual(['P1.1', 'A2']);
  });
});

describe('roles', () => {
  it('shows a made cut as old struck and new added until it is reverted', () => {
    const e = edit('A1', 'applied', 'new');
    expect(roles(e, gs('applied', null, 'new', 'new'), 'changes')).toEqual({ cur: 'add', other: 'del' });
    expect(roles(e, gs('applied', 'revert', 'old', 'new'), 'changes')).toEqual({ cur: 'del', other: 'restore' });
    const back = edit('A1', 'applied', 'old');
    expect(roles(back, gs('applied', 'revert', 'old', 'old'), 'changes')).toEqual({ cur: 'restore', other: 'del' });
  });

  it('shows a proposal as a target with a suggestion, then as a cut once accepted', () => {
    const p = edit('P1.1', 'proposed', 'old');
    expect(roles(p, gs('proposed', null, 'old', 'old'), 'changes')).toEqual({ cur: 'target', other: 'suggest' });
    expect(roles(p, gs('proposed', 'accept', 'new', 'old'), 'changes')).toEqual({ cur: 'del', other: 'add' });
    expect(roles(p, gs('proposed', 'reject', 'old', 'old'), 'changes')).toEqual({ cur: 'kept', other: 'hidden' });
  });

  it('shows only the wanted side in the final view', () => {
    const p = edit('P1.1', 'proposed', 'old');
    expect(roles(p, gs('proposed', 'accept', 'new', 'old'), 'final')).toEqual({ cur: 'hidden', other: 'final' });
    expect(roles(p, gs('proposed', null, 'old', 'old'), 'final')).toEqual({ cur: 'final', other: 'hidden' });
  });
});

describe('ordering and navigation', () => {
  const doc = {
    tokens: [
      { k: 'h', level: 1, num: '1', runs: [r('Intro')] },
      mark('s', 'P2.1'),
      mark('e', 'P2.1'),
      { k: 'h', level: 1, num: '2', runs: [r('Method')] },
      mark('s', 'A1'),
      mark('e', 'A1'),
    ] as Tok[],
    edits: {
      A1: edit('A1', 'applied', 'new'),
      'P2.1': edit('P2.1', 'proposed', 'old', { group: 'P2' }),
      A9: edit('A9', 'applied', 'new', { inside: 'P2' }),
    },
    groups: [
      { id: 'A1', kind: 'applied', title: '', why: '' },
      { id: 'A9', kind: 'applied', title: '', why: '' },
      { id: 'P2', kind: 'proposed', title: 'x', why: '' },
    ],
  } as unknown as Doc;

  it('orders groups by where they first appear, hidden ones last', () => {
    expect(orderGroups(doc)).toEqual(['P2', 'A1', 'A9']);
  });

  it('names the section each edit sits in', () => {
    const sec = sections(doc);
    expect(sec['P2.1']).toBe('1 Intro');
    expect(sec.A1).toBe('2 Method');
  });

  it('finds the next undecided group after the current one, wrapping around', () => {
    const st = { P2: gs('proposed', 'accept', 'new', 'old'), A1: gs('applied', null, 'new', 'new'), A9: gs('applied', 'keep', 'new', 'new') };
    expect(nextUndecided(['P2', 'A1', 'A9'], st, 'A1')).toBe('A1');
    expect(nextUndecided(['P2', 'A1', 'A9'], st, 'P2')).toBe('A1');
    expect(nextUndecided(['P2', 'A1', 'A9'], { ...st, A1: gs('applied', 'keep', 'new', 'new') }, 'P2')).toBe(null);
  });
});

describe('styleProps', () => {
  it('draws the paper\'s own colours inline and every other style as a class', () => {
    expect(styleProps(['em', 'c:#67308A'])).toEqual({ cls: 'st-em', style: { color: '#67308A' } });
    expect(styleProps(['bg:#FFFF00']).style?.backgroundColor).toContain('#FFFF00');
    expect(styleProps(['note:jc', 'mk-del']).cls).toBe('conote st-mk-del');
    expect(styleProps(undefined)).toEqual({ cls: '' });
  });
});

describe('orderGroups and replaced proposals', () => {
  it('leaves a closed proposal out of the list, and lists source edits after the paper', () => {
    const order = orderGroups({
      tokens: [mark('s', 'P2.1'), r('x'), mark('e', 'P2.1')],
      edits: { 'P2.1': edit('P2.1', 'proposed', 'old', { group: 'P2' }), 'A1': edit('A1', 'applied', 'new', { group: 'A1', source: true }) },
      groups: [
        { id: 'P1', kind: 'proposed', title: '', why: '', replaced_by: 'P2' },
        { id: 'A1', kind: 'applied', title: '', why: '' },
        { id: 'P2', kind: 'proposed', title: '', why: '', replaces: 'P1' },
      ],
    } as unknown as Parameters<typeof orderGroups>[0]);
    expect(order).toEqual(['P2', 'A1']);
  });
});
