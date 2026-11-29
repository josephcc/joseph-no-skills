// The whole paper, drawn from the token stream, with every edit marked where it sits.
import { memo, type ReactNode } from 'react';
import { assetUrl } from './api';
import { roles, styleProps, type Block, type Inline, type Role, type View } from './model';
import type { Doc, GroupState, Table, Tok } from './types';

export interface PaperCtx {
  doc: Doc;
  groups: Record<string, GroupState>;
  view: View;
  selected: string | null; // a group id
  onPick: (editId: string) => void;
}

// One piece of text or an inline element (a citation, a reference, inline math...).
export function InlineTok({ t }: { t: Tok }): ReactNode {
  const { cls, style } = styleProps(t.s);
  switch (t.k) {
    case 'r':
      return cls || style ? <span className={cls || undefined} style={style}>{t.v}</span> : t.v;
    case 'cite':
      return <span className={`cite ${cls}`} style={style} title={t.keys.join(', ')}>[{t.n.join(', ')}]</span>;
    case 'ref':
      return (
        <span className={`ref ${cls} ${t.v === '??' ? 'ref-missing' : ''}`} style={style} title={t.v === '??' ? `${t.label} (not built yet)` : t.label}>
          {t.v === '??' ? '??' : t.v}
        </span>
      );
    case 'math':
      return <span className={`math ${cls}`} style={style}>{t.v}</span>;
    case 'url':
      return <span className={`url ${cls}`} style={style}>{t.v}</span>;
    case 'br':
      return <br />;
    case 'par':
      return <span className="pilcrow">¶ </span>;
    case 'fn':
      return (
        <sup className="fn" title={`Footnote: ${t.runs.map((r) => ('v' in r ? r.v : '')).join('')}`}>
          {t.n}
        </sup>
      );
    case 'h':
      return (
        <span className="frag-h">
          {t.num ? `${t.num} ` : ''}
          {t.runs.map((r, i) => (
            <InlineTok key={i} t={r} />
          ))}
        </span>
      );
    case 'item':
      return <span className="frag-item">• </span>;
    case 'list':
    case '/list':
    case 'quote':
    case '/quote':
    case 'mark':
    case 'banner':
      return null;
    case 'fig':
      return <span className="frag-block">[Figure {t.num}]</span>;
    case 'tbl':
      return <span className="frag-block">[Table {t.num}]</span>;
    case 'pre':
      return <span className="frag-block tt">{t.v}</span>;
    default:
      return null;
  }
}

// The side of an edit that is not in the file: a small run of tokens drawn from the edit.
function SideRuns({ runs, base }: { runs: Tok[]; base: string[] | undefined }) {
  return (
    <>
      {runs.map((t, i) => {
        const merged = base?.length ? ({ ...t, s: [...base, ...(t.s ?? [])] } as Tok) : t;
        return <InlineTok key={i} t={merged} />;
      })}
    </>
  );
}

function editClass(ctx: PaperCtx, editId: string, role: Role): string {
  const e = ctx.doc.edits[editId];
  const g = e ? ctx.groups[e.group] : undefined;
  const parts = ['ed', `ed-${role}`, `k-${e?.kind ?? 'applied'}`];
  if (g && g.choice === null && !g.moot) parts.push('undecided');
  if (g?.pending) parts.push('pending');
  if (e && ctx.selected === e.group) parts.push('sel');
  return parts.join(' ');
}

// Wrap `node` in one span per edit it sits inside, outermost first.
function wrap(ctx: PaperCtx, edits: string[], node: ReactNode, key?: string | number): ReactNode {
  let out = node;
  for (let i = edits.length - 1; i >= 0; i--) {
    const id = edits[i];
    const e = ctx.doc.edits[id];
    if (!e) continue;
    const role = roles(e, ctx.groups[e.group], ctx.view).cur;
    out = (
      <span className={editClass(ctx, id, role)} data-edit={id}>
        {out}
      </span>
    );
  }
  return key === undefined ? out : <span key={key}>{out}</span>;
}

function InlineItem({ ctx, it }: { ctx: PaperCtx; it: Inline }) {
  if (it.kind === 'anchor') return wrap(ctx, it.edits, <a className="anchor" id={`m-${it.edit}`} />);
  if (it.kind === 'side') {
    const e = ctx.doc.edits[it.edit];
    if (!e) return null;
    const role = roles(e, ctx.groups[e.group], ctx.view).other;
    if (role === 'hidden') return null;
    const runs = e.side === 'new' ? e.old_runs : e.new_runs;
    if (!runs.length) return null;
    const blocky = runs.some((t) => t.k === 'h' || t.k === 'par' || t.k === 'list');
    const inner = (
      <span className={`${editClass(ctx, it.edit, role)} side side-${e.side === 'new' ? 'before' : 'after'} ${blocky ? 'side-block' : ''}`} data-edit={it.edit}>
        <SideRuns runs={runs} base={undefined} />
      </span>
    );
    return wrap(ctx, it.edits, inner);
  }
  return wrap(ctx, it.edits, <InlineTok t={it.tok} />);
}

// Text outside the paper's count is dimmed, but only when the review has a limit to count
// against: without one, "not counted" is noise.
const uncounted = (ctx: PaperCtx, t: { nc?: boolean } | undefined) => ctx.doc.budget != null && !!t?.nc;

function Para({ ctx, items }: { ctx: PaperCtx; items: Inline[] }) {
  const first = items.find((i): i is Extract<Inline, { kind: 'tok' }> => i.kind === 'tok');
  return (
    <div className={`para ${uncounted(ctx, first?.tok) ? 'uncounted' : ''} ${first?.tok.zone === 'document' ? 'in-doc' : ''}`}>
      {items.map((it, i) => (
        <InlineItem key={i} ctx={ctx} it={it} />
      ))}
    </div>
  );
}

function TableView({ table }: { table: Table }) {
  return (
    <table className="tab">
      <tbody>
        {table.map((row, i) => (
          <tr key={i}>
            {row.map((cell, j) => (
              <td key={j}>
                {cell.map((t, k) => (
                  <InlineTok key={k} t={t} />
                ))}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// A block sits inside every edit in `edits`, outermost first, so an accepted proposal around a
// figure hides it in the final view even when a smaller edit also covers that figure.
function blockWrap(ctx: PaperCtx, edits: string[], node: ReactNode, key: number): ReactNode {
  let out = node;
  for (let i = edits.length - 1; i >= 0; i--) {
    const id = edits[i];
    const e = ctx.doc.edits[id];
    if (!e) continue;
    const role = roles(e, ctx.groups[e.group], ctx.view).cur;
    out = (
      <div className={`${editClass(ctx, id, role)} ed-blockwrap`} data-edit={id}>
        {out}
      </div>
    );
  }
  return <div key={key}>{out}</div>;
}

// A list item that an edit covers whole disappears with it, bullet and all.
function itemHidden(ctx: PaperCtx, edits: string[] | undefined): boolean {
  return (edits ?? []).some((id) => {
    const e = ctx.doc.edits[id];
    return !!e && roles(e, ctx.groups[e.group], ctx.view).cur === 'hidden';
  });
}

function Blocks({ ctx, blocks }: { ctx: PaperCtx; blocks: Block[] }) {
  return (
    <>
      {blocks.map((b, i) => {
        switch (b.type) {
          case 'p':
            return <Para key={i} ctx={ctx} items={b.items} />;
          case 'h': {
            const t = b.tok;
            const Tag = (`h${Math.min(6, t.level + 1)}` as unknown) as 'h2';
            return blockWrap(
              ctx,
              b.edits,
              <Tag className={`hd lv${t.level} ${uncounted(ctx, t) ? 'uncounted' : ''}`} id={t.file && t.ln ? `h-${t.file}-${t.ln}` : undefined}>
                {t.num && <span className="num">{t.num}</span>}
                {t.runs.map((r, k) => (
                  <InlineTok key={k} t={r} />
                ))}
              </Tag>,
              i,
            );
          }
          case 'banner':
            // The appendix, or a document reviewed beside the paper (a response letter).
            return (
              <div key={i} className={`banner ${b.tok.doc ? 'banner-doc' : ''}`}>
                {b.tok.v}{' '}
                {b.tok.doc ? (
                  <span className="banner-note">beside the paper{ctx.doc.budget != null ? ' · not counted' : ''}</span>
                ) : uncounted(ctx, b.tok) ? (
                  <span className="banner-note">not counted toward the limit</span>
                ) : null}
              </div>
            );
          case 'fig':
          case 'tbl': {
            const t = b.tok;
            const label = b.type === 'fig' ? 'Figure' : 'Table';
            return blockWrap(
              ctx,
              b.edits,
              <figure className={`fig ${b.type === 'tbl' ? 'is-table' : ''}`}>
                {b.type === 'tbl' && (
                  <figcaption className="cap" title={ctx.doc.budget != null ? 'Captions are not counted' : undefined}>
                    <b>
                      {label} {t.num}.
                    </b>{' '}
                    {t.caption.map((r, k) => (
                      <InlineTok key={k} t={r} />
                    ))}
                  </figcaption>
                )}
                {b.type === 'fig' &&
                  b.tok.images.map((src, k) => <img key={k} src={assetUrl(src)} alt={`${label} ${t.num}`} loading="lazy" />)}
                {t.tables.map((tb, k) => (
                  <TableView key={k} table={tb} />
                ))}
                {b.type === 'fig' && (
                  <figcaption className="cap" title={ctx.doc.budget != null ? 'Captions are not counted' : undefined}>
                    <b>
                      {label} {t.num}.
                    </b>{' '}
                    {t.caption.map((r, k) => (
                      <InlineTok key={k} t={r} />
                    ))}
                  </figcaption>
                )}
              </figure>,
              i,
            );
          }
          case 'pre':
            return blockWrap(ctx, b.edits, <pre className="pre">{b.tok.v}</pre>, i);
          case 'math':
            return blockWrap(ctx, b.edits, <div className="math-block">{b.tok.v}</div>, i);
          case 'quote':
            return blockWrap(
              ctx,
              b.edits,
              <blockquote className="quote">
                <Blocks ctx={ctx} blocks={b.blocks} />
              </blockquote>,
              i,
            );
          case 'list': {
            const Tag = b.ordered ? 'ol' : 'ul';
            return blockWrap(
              ctx,
              b.edits,
              <Tag className="list">
                {b.items.map((item, k) => (
                  <li key={k} className={itemHidden(ctx, b.itemEdits[k]) ? 'ed-hidden' : undefined}>
                    {b.labels[k]?.length ? (
                      <b className="item-label">
                        {b.labels[k].map((t, j) => (
                          <InlineTok key={j} t={t} />
                        ))}{' '}
                      </b>
                    ) : null}
                    <Blocks ctx={ctx} blocks={item} />
                  </li>
                ))}
              </Tag>,
              i,
            );
          }
          default:
            return null;
        }
      })}
    </>
  );
}

export const Paper = memo(function Paper({ ctx, blocks }: { ctx: PaperCtx; blocks: Block[] }) {
  return (
    <article
      className={`paper view-${ctx.view}`}
      onClick={(ev) => {
        const el = (ev.target as HTMLElement).closest('[data-edit]') as HTMLElement | null;
        if (el?.dataset.edit) ctx.onPick(el.dataset.edit);
      }}
    >
      <Blocks ctx={ctx} blocks={blocks} />
    </article>
  );
});
