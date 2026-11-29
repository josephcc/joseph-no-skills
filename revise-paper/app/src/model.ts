// Pure logic: the flat token stream from `revise.py render` becomes blocks the page can draw,
// and an edit's decision becomes how each of its two sides is shown. No React here, so all
// of it is tested in model.test.ts.
import type { CSSProperties } from 'react';
import type {
  BannerTok,
  Doc,
  EditInfo,
  FigTok,
  GroupState,
  HeadTok,
  MathTok,
  PreTok,
  Side,
  TblTok,
  Tok,
} from './types';

// An inline item knows every edit it sits inside (outermost first), so an edit that runs
// across paragraphs, list items or a highlight macro is drawn in each piece it touches.
export type Inline =
  | { kind: 'tok'; tok: Tok; edits: string[] }
  | { kind: 'side'; edit: string; edits: string[] } // the side of `edit` that is not in the file
  | { kind: 'anchor'; edit: string; edits: string[] }; // where `edit` starts

// `edits` on a block lists the edits that cover all of it, outermost first. A list or quote only
// counts an edit that is still open where the container closes, and `itemEdits` does the same
// per item, so an edit that ends inside the second item never claims the third.
export type ListBlock = {
  type: 'list';
  ordered: boolean;
  items: Block[][];
  labels: Tok[][];
  edits: string[];
  itemEdits: string[][];
};
export type QuoteBlock = { type: 'quote'; blocks: Block[]; edits: string[] };
export type Block =
  | { type: 'p'; items: Inline[] }
  | { type: 'h'; tok: HeadTok; edits: string[] }
  | ListBlock
  | QuoteBlock
  | { type: 'fig'; tok: FigTok; edits: string[] }
  | { type: 'tbl'; tok: TblTok; edits: string[] }
  | { type: 'pre'; tok: PreTok; edits: string[] }
  | { type: 'math'; tok: MathTok; edits: string[] }
  | { type: 'banner'; tok: BannerTok; edits: string[] };

type Frame =
  | { kind: 'root'; blocks: Block[] }
  | { kind: 'quote'; blocks: Block[]; quote: QuoteBlock }
  | { kind: 'item'; blocks: Block[]; list: ListBlock; index: number; open: string[] }
  | { kind: 'list'; list: ListBlock };

export function buildBlocks(tokens: Tok[], edits: Record<string, EditInfo>): Block[] {
  const root: Block[] = [];
  const frames: Frame[] = [{ kind: 'root', blocks: root }];
  const stack: string[] = [];
  let para: { type: 'p'; items: Inline[] } | null = null;

  const cur = (): Block[] => {
    for (let i = frames.length - 1; i >= 0; i--) {
      const f = frames[i];
      if (f.kind !== 'list') return f.blocks;
    }
    return root;
  };
  const block = (b: Block) => {
    para = null;
    cur().push(b);
  };
  const inline = (item: Inline) => {
    if (!para) {
      para = { type: 'p', items: [] };
      cur().push(para);
    }
    para.items.push(item);
  };
  // the edits open both where a container starts and where it ends cover all of it
  const covering = (open: string[]) => open.filter((id) => stack.includes(id));
  const popItems = () => {
    for (let f = frames[frames.length - 1]; frames.length > 1 && f.kind === 'item'; f = frames[frames.length - 1]) {
      f.list.itemEdits[f.index] = covering(f.open);
      frames.pop();
    }
  };

  for (const t of tokens) {
    switch (t.k) {
      case 'mark': {
        const e = edits[t.id];
        // The old text always comes first, as in a diff: a side drawn from runs goes before
        // the file's text when the file holds the new side, after it when it holds the old.
        if (t.e === 's') {
          inline({ kind: 'anchor', edit: t.id, edits: [...stack] });
          if (e?.side === 'new') inline({ kind: 'side', edit: t.id, edits: [...stack] });
          stack.push(t.id);
        } else {
          const i = stack.lastIndexOf(t.id);
          if (i >= 0) stack.splice(i, 1);
          if (e?.side === 'old') inline({ kind: 'side', edit: t.id, edits: [...stack] });
        }
        break;
      }
      case 'par':
        para = null;
        break;
      case 'h':
        block({ type: 'h', tok: t, edits: [...stack] });
        break;
      case 'banner':
        block({ type: 'banner', tok: t, edits: [...stack] });
        break;
      case 'fig':
        block({ type: 'fig', tok: t, edits: [...stack] });
        break;
      case 'tbl':
        block({ type: 'tbl', tok: t, edits: [...stack] });
        break;
      case 'pre':
        block({ type: 'pre', tok: t, edits: [...stack] });
        break;
      case 'math':
        if (t.block) block({ type: 'math', tok: t, edits: [...stack] });
        else inline({ kind: 'tok', tok: t, edits: [...stack] });
        break;
      case 'list': {
        const lb: ListBlock = { type: 'list', ordered: t.ordered, items: [], labels: [], edits: [...stack], itemEdits: [] };
        block(lb);
        frames.push({ kind: 'list', list: lb });
        break;
      }
      case 'item': {
        para = null;
        popItems();
        const top = frames[frames.length - 1];
        if (top.kind === 'list') {
          const blocks: Block[] = [];
          top.list.items.push(blocks);
          top.list.labels.push(t.label ?? []);
          top.list.itemEdits.push([...stack]);
          frames.push({ kind: 'item', blocks, list: top.list, index: top.list.items.length - 1, open: [...stack] });
        }
        break;
      }
      case '/list': {
        para = null;
        popItems();
        const top = frames[frames.length - 1];
        if (frames.length > 1 && top.kind === 'list') {
          top.list.edits = covering(top.list.edits);
          frames.pop();
        }
        break;
      }
      case 'quote': {
        const qb: QuoteBlock = { type: 'quote', blocks: [], edits: [...stack] };
        block(qb);
        frames.push({ kind: 'quote', blocks: qb.blocks, quote: qb });
        break;
      }
      case '/quote':
        para = null;
        while (frames.length > 1) {
          const f = frames.pop();
          if (f?.kind === 'item') f.list.itemEdits[f.index] = covering(f.open);
          if (f?.kind === 'list') f.list.edits = covering(f.list.edits);
          if (f?.kind === 'quote') {
            f.quote.edits = covering(f.quote.edits);
            break;
          }
        }
        break;
      default:
        inline({ kind: 'tok', tok: t, edits: [...stack] });
    }
  }
  return root;
}

// How a side of an edit is drawn.
//   add      new text that will be in the paper            (a change you keep, a proposal you accept)
//   del      text that will not be in the paper            (struck through)
//   restore  original text that comes back                 (a change you revert)
//   target   text a proposal would replace or remove, not decided yet
//   suggest  what a proposal would put there instead, not decided yet
//   kept     original text a rejected proposal leaves alone
//   hidden   not drawn
//   final    drawn as plain paper text, in the final view
export type Role = 'add' | 'del' | 'restore' | 'target' | 'suggest' | 'kept' | 'hidden' | 'final';
export type View = 'changes' | 'final';

export function roles(e: EditInfo, g: GroupState | undefined, view: View): { cur: Role; other: Role } {
  const want: Side = g?.want ?? e.side;
  const choice = g?.choice ?? null;
  const other: Side = e.side === 'new' ? 'old' : 'new';
  if (view === 'final') return e.side === want ? { cur: 'final', other: 'hidden' } : { cur: 'hidden', other: 'final' };
  const role = (side: Side): Role => {
    const inPaper = side === want;
    if (e.kind === 'applied') return side === 'new' ? (inPaper ? 'add' : 'del') : inPaper ? 'restore' : 'del';
    if (choice === null) return side === 'old' ? 'target' : 'suggest';
    if (side === 'new') return inPaper ? 'add' : 'hidden';
    return inPaper ? 'kept' : 'del';
  };
  return { cur: role(e.side), other: role(other) };
}

// Groups in the order they first appear in the paper; groups with nothing drawn in the paper
// (hidden inside an accepted proposal, stale, or source the page cannot draw) go last, in their
// stored order. A proposal another one replaced is closed and not listed at all.
export function orderGroups(doc: Pick<Doc, 'tokens' | 'edits' | 'groups'>): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const t of doc.tokens) {
    if (t.k !== 'mark' || t.e !== 's') continue;
    const g = doc.edits[t.id]?.group;
    if (g && !seen.has(g)) {
      seen.add(g);
      out.push(g);
    }
  }
  for (const g of doc.groups) if (!seen.has(g.id) && !g.replaced_by) out.push(g.id);
  return out;
}

export const plainText = (runs: Tok[]): string =>
  runs
    .map((t) => {
      if (t.k === 'r' || t.k === 'math' || t.k === 'url') return t.v;
      if (t.k === 'ref') return t.v;
      if (t.k === 'cite') return `[${t.n.join(', ')}]`;
      if (t.k === 'par' || t.k === 'br') return ' ';
      if (t.k === 'h') return `${t.num ? t.num + ' ' : ''}${plainText(t.runs)} `;
      return '';
    })
    .join('')
    .replace(/\s+/g, ' ')
    .trim();

// The heading each edit sits under, as "4.5.5 Phase 5: Hypothesis Generation."
export function sections(doc: Pick<Doc, 'tokens'>): Record<string, string> {
  const out: Record<string, string> = {};
  let here = '';
  for (const t of doc.tokens) {
    if (t.k === 'h') here = `${t.num ? t.num + ' ' : ''}${plainText(t.runs)}`.trim();
    else if (t.k === 'banner') here = t.v;
    else if (t.k === 'mark' && t.e === 's' && !(t.id in out)) out[t.id] = here;
  }
  return out;
}

export function nextUndecided(order: string[], st: Record<string, GroupState>, from: string | null): string | null {
  const n = order.length;
  if (!n) return null;
  const start = from ? order.indexOf(from) : -1;
  for (let k = 1; k <= n; k++) {
    const g = order[(((start + k) % n) + n) % n];
    const s = st[g];
    if (s && s.choice === null && !s.moot) return g;
  }
  return null;
}

export const choicesFor = (kind: 'applied' | 'proposed') =>
  kind === 'applied' ? ({ yes: 'keep', no: 'revert' } as const) : ({ yes: 'accept', no: 'reject' } as const);

// How a token's styles draw: a class per named style, and the paper's own colours inline. The
// colours come from the paper (\textcolor, \definecolor, a review.json rule), so nothing about
// one paper's palette lives here.
export function styleProps(s: string[] | undefined): { cls: string; style?: CSSProperties } {
  if (!s?.length) return { cls: '' };
  const cls: string[] = [];
  let style: CSSProperties | undefined;
  for (const x of s) {
    if (x.startsWith('c:')) style = { ...style, color: x.slice(2) };
    else if (x.startsWith('bg:')) style = { ...style, backgroundColor: `color-mix(in srgb, ${x.slice(3)} 28%, transparent)` };
    else if (x.startsWith('note:')) cls.push('conote');
    else cls.push(`st-${x}`);
  }
  return { cls: cls.join(' '), style };
}
