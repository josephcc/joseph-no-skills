// The list of every decision: changes already made and proposals, in paper order, then what the
// paper view cannot draw (the preamble, a .bib) as source.
import { plainText } from './model';
import type { Doc, GroupState } from './types';

export type Filter = 'all' | 'applied' | 'proposed' | 'open' | 'unwritten';

export const FILTERS: { id: Filter; label: string }[] = [
  { id: 'open', label: 'To decide' },
  { id: 'proposed', label: 'Proposals' },
  { id: 'applied', label: 'Made changes' },
  { id: 'unwritten', label: 'Not written' },
  { id: 'all', label: 'All' },
];

export function matches(f: Filter, g: GroupState | undefined): boolean {
  if (!g) return f === 'all';
  switch (f) {
    case 'all':
      return true;
    case 'applied':
    case 'proposed':
      return g.kind === f;
    case 'open':
      return g.choice === null && !g.moot;
    case 'unwritten':
      return g.pending;
  }
}

export function chip(g: GroupState | undefined): { text: string; cls: string } {
  if (!g) return { text: '?', cls: '' };
  if (g.stale) return { text: 'stale', cls: 'c-stale' };
  if (g.moot) return { text: `inside ${g.moot}`, cls: 'c-moot' };
  const c = g.choice;
  if (g.kind === 'applied') {
    if (c === 'keep') return { text: 'kept', cls: 'c-keep' };
    if (c === 'revert') return { text: 'reverted', cls: 'c-revert' };
    return { text: 'unreviewed', cls: 'c-open' };
  }
  if (c === 'accept') return { text: 'accepted', cls: 'c-accept' };
  if (c === 'reject') return { text: 'rejected', cls: 'c-reject' };
  return { text: 'proposal', cls: 'c-proposal' };
}

const clip = (s: string, n: number) => (s.length > n ? s.slice(0, n - 1) + '…' : s);

export function snippet(doc: Doc, gid: string): { a: string; b: string } {
  const g = doc.groups.find((x) => x.id === gid);
  const eds = Object.values(doc.edits).filter((e) => e.group === gid);
  if (g?.kind === 'proposed') return { a: g.title || gid, b: '' };
  const e = eds[0];
  if (!e) return { a: gid, b: '' };
  return { a: clip(plainText(e.old_runs), 70) || '(nothing)', b: clip(plainText(e.new_runs), 70) || '(deleted)' };
}

export function Sidebar(props: {
  doc: Doc;
  st: Record<string, GroupState>;
  order: string[];
  sec: Record<string, string>;
  firstEdit: Record<string, string>;
  selected: string | null;
  filter: Filter;
  setFilter: (f: Filter) => void;
  onPick: (gid: string) => void;
}) {
  const { doc, st, order, sec, firstEdit, selected, filter, setFilter, onPick } = props;
  const rows = order.filter((gid) => matches(filter, st[gid]));
  const count = (f: Filter) => order.filter((gid) => matches(f, st[gid])).length;
  return (
    <nav className="sidebar" aria-label="Edits">
      <div className="filters" role="tablist">
        {FILTERS.map((f) => (
          <button
            key={f.id}
            role="tab"
            aria-selected={filter === f.id}
            className={`filter ${filter === f.id ? 'on' : ''}`}
            onClick={() => setFilter(f.id)}
          >
            {f.label} <span className="n">{count(f.id)}</span>
          </button>
        ))}
      </div>
      <ol className="rows">
        {rows.map((gid) => {
          const g = st[gid];
          const c = chip(g);
          const s = snippet(doc, gid);
          const e = firstEdit[gid];
          // A proposal that reopens a settled decision is marked in the list
          // too, so it is recognisable without opening it.
          const again = doc.groups.find((x) => x.id === gid)?.reconsiders;
          // The preamble or a .bib: no place in the paper, so say which file instead of a section.
          const src = e ? doc.edits[e]?.source : false;
          const where = (e ? sec[e] : '') || (src && e ? doc.edits[e]?.file : '') || '';
          return (
            <li key={gid}>
              <button
                className={`row ${selected === gid ? 'on' : ''} k-${g?.kind} ${again ? 'row-reconsider' : ''}`}
                onClick={() => onPick(gid)}
                title={again ? `You ${again.choice === 'revert' ? 'put this back' : 'turned this down'} in ${again.round}` : undefined}
              >
                <span className="row-top">
                  <span className="gid">{gid}</span>
                  <span className="where">{where}</span>
                  {src && <span className="chip c-source" title="The paper view cannot draw this; the inspector shows it as source">source</span>}
                  {again && <span className="chip warn">again</span>}
                  <span className={`chip ${c.cls}`}>{c.text}</span>
                  <span className="delta">{g ? (g.words > 0 ? `+${g.words}` : g.words) : ''}</span>
                </span>
                {g?.kind === 'proposed' ? (
                  <span className="row-title">{s.a}</span>
                ) : (
                  <span className="row-diff">
                    <span className="was">{s.a}</span>
                    <span className="arrow"> → </span>
                    <span className="now">{s.b}</span>
                  </span>
                )}
              </button>
            </li>
          );
        })}
        {!rows.length && <li className="empty">Nothing here.</li>}
      </ol>
    </nav>
  );
}
