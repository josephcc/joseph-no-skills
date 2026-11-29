// The selected decision: what it changes, why, what it is worth, and the two buttons.
import { Fragment, useEffect, useMemo, useState } from 'react';
import { openInEditor } from './api';
import { choicesFor } from './model';
import { InlineTok } from './paper';
import { chip } from './sidebar';
import type { Doc, EditInfo, GroupState, Thread, Tok } from './types';
import { atoms, wordDiff } from './worddiff';

function Runs({ runs }: { runs: Tok[] }) {
  if (!runs.length) return <span className="none">(nothing)</span>;
  return (
    <>
      {runs.map((t, i) => (
        <InlineTok key={i} t={t} />
      ))}
    </>
  );
}

const fmt = (n: number | null | undefined) => (n == null ? '—' : n > 0 ? `+${n}` : String(n));

// A rewrite read word by word: only what changed is marked, the rest is context. The whole
// Was/Now texts stay below it.
function Changed({ e }: { e: EditInfo }) {
  const pieces = useMemo(
    () => (e.old_runs.length && e.new_runs.length ? wordDiff(atoms(e.old_runs), atoms(e.new_runs)) : null),
    [e],
  );
  if (!pieces || pieces.every((p) => p.kind === 'same')) return null;
  return (
    <div className="changed">
      <span className="lbl">Changed</span>
      <div className="txt">
        {pieces.map((p, i) => (
          <Fragment key={i}>
            {i > 0 ? ' ' : ''}
            <span className={`wd wd-${p.kind}`}>
              {p.atoms.map((a, k) => (
                <Fragment key={k}>
                  {k > 0 ? ' ' : ''}
                  {a.tok ? <InlineTok t={a.tok} /> : a.text}
                </Fragment>
              ))}
            </span>
          </Fragment>
        ))}
      </div>
    </div>
  );
}

/**
 * The author's own wording for one edit — the third option beside keep and
 * revert. It replaces what this edit's new side SAYS, so it stays one
 * decision, and revert still restores the paper's original rather than the
 * amendment.
 *
 * The box holds raw LaTeX, not rendered text: a span can carry \cite, \ref
 * and macros, and editing the rendered form would silently drop them.
 *
 * An edit that deletes its span has no new wording to start from, and an empty
 * box sent the author to copy the rendered page instead ("81% ... [34]"), so
 * it starts from the original's source. revise.py refuses a bare %, a printed
 * citation number or unbalanced braces in LaTeX, and the box stays open on a
 * refusal.
 */
function Amend({ e, busy, onAmend }: { e: EditInfo; busy: boolean; onAmend: (edit: string, text: string) => Promise<boolean> }) {
  const seed = e.new_src !== '' ? e.new_src : e.old_src;
  const [open, setOpen] = useState(false);
  const [text, setText] = useState(seed);
  useEffect(() => {
    setText(seed);
    setOpen(false);
  }, [e.id, seed]);
  // Stale means it is not where it says it is; amending would write into the
  // wrong span. Hidden (inside an accepted proposal) is worse: rewriting `new`
  // while it is hidden strands it for good, so apply refuses — don't offer it.
  if (e.stale || e.inside) return null;
  const queued = e.amend_pending ? (
    <p className="amend-note amend-queued">
      Your wording is queued. It goes into the paper, and the word count updates, when you Write to paper.
    </p>
  ) : null;
  if (!open) {
    return (
      <>
        {queued}
        <button className="link amend-open" onClick={() => setOpen(true)} title="Replace this wording with your own">
          Use my wording…
        </button>
      </>
    );
  }
  const changed = text !== seed;
  return (
    <div className="amend">
      <textarea
        className="amend-box"
        value={text}
        spellCheck={false}
        rows={Math.min(8, Math.max(2, text.split('\n').length + 1))}
        onChange={(ev) => setText(ev.target.value)}
        aria-label="Your wording for this edit, as LaTeX"
      />
      {/\.(tex|ltx|sty|cls)$/i.test(e.file) && (
        <p className="amend-note">
          LaTeX source, not the page: write <code>\%</code> for a percent sign and keep <code>\cite{'{…}'}</code> for a
          citation.
        </p>
      )}
      <div className="amend-actions">
        <button
          className="btn yes"
          disabled={busy || !changed}
          onClick={async () => {
            if (await onAmend(e.id, text)) setOpen(false);
          }}
        >
          Use this
        </button>
        <button className="btn ghost" disabled={busy} onClick={() => { setText(seed); setOpen(false); }}>
          Cancel
        </button>
      </div>
      {e.new_was != null && <p className="amend-note">The agent had: {e.new_was === '' ? '(a deletion)' : e.new_was}</p>}
    </div>
  );
}

/**
 * [B] The conversation about a decision. The author says what is wrong with
 * it; the agent answers and, when it has revised, resolves the thread.
 *
 * The agent revises a proposal by replacing it (owner's call, 2026-11-26 and
 * 2026-11-29): it rejects it, writes the rejection if it was accepted, and
 * proposes the new wording with `"replaces"`. A made change is redone by a
 * proposal over its span. So a thread never silently changes text under the
 * author, and a thread on a replaced proposal follows it to its replacement.
 */
function Threads({ threads, gid, kind, busy, onComment }: {
  threads: Thread[];
  gid: string;
  kind: 'applied' | 'proposed';
  busy: boolean;
  onComment: (gid: string, text: string) => void;
}) {
  const [text, setText] = useState('');
  useEffect(() => setText(''), [gid]);
  const open = threads.filter((t) => !t.resolved).length;
  return (
    <div className="threads">
      <div className="threads-head">
        <span className="lbl">Comments</span>
        {open > 0 && <span className="chip wait">{open} waiting on the agent</span>}
      </div>
      {threads.map((t) => (
        <div key={t.id} className={`thread ${t.resolved ? 'resolved' : ''}`}>
          <p className="thread-text">
            <span className="who">{t.by}</span>
            {t.on && t.on !== gid ? <span className="on"> on {t.on}</span> : null} {t.text}
            {t.resolved && <span className="done"> · resolved</span>}
          </p>
          {t.replies.map((r, i) => (
            <p key={i} className="thread-reply">
              <span className="who">{r.by}</span> {r.text}
            </p>
          ))}
        </div>
      ))}
      <textarea
        className="thread-box"
        value={text}
        rows={2}
        placeholder={kind === 'proposed' ? 'What should the agent change about this proposal?' : 'What should the agent redo about this change?'}
        onChange={(e) => setText(e.target.value)}
        aria-label="Comment on this decision"
      />
      <button
        className="btn yes"
        disabled={busy || !text.trim()}
        onClick={() => { onComment(gid, text.trim()); setText(''); }}
      >
        Ask for a revision
      </button>
    </div>
  );
}

/**
 * Why the author overruled the agent. Offered only on a revert or a reject —
 * the decisions where their judgement differed — and never in the way: the
 * decision is already made and recorded by the time this appears.
 *
 * It is what a later round reads, so the agent does not propose the same
 * change that was just turned down.
 */
function Why({ gid, g, busy, onNote }: {
  gid: string;
  g: GroupState;
  busy: boolean;
  onNote: (gid: string, text: string) => void;
}) {
  const [text, setText] = useState('');
  useEffect(() => setText(''), [gid, g.note]);
  if (g.choice !== 'revert' && g.choice !== 'reject') return null;
  const verb = g.choice === 'revert' ? 'put it back' : 'turned it down';
  return (
    <div className="why-box">
      {g.note ? (
        <p className="why-saved">
          <span className="lbl">Why</span> {g.note}
        </p>
      ) : null}
      <label className="why-label" htmlFor={`why-${gid}`}>
        {g.note ? 'Say it differently' : `Why you ${verb}`} <span className="opt">optional</span>
      </label>
      <div className="why-row">
        <input
          id={`why-${gid}`}
          className="why-input"
          value={text}
          placeholder="so a later pass does not propose it again"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && text.trim()) {
              onNote(gid, text.trim());
              setText('');
            }
            e.stopPropagation();   // j/k/y/x are page shortcuts; not while typing
          }}
        />
        <button className="btn ghost" disabled={busy || !text.trim()} onClick={() => { onNote(gid, text.trim()); setText(''); }}>
          Save
        </button>
      </div>
    </div>
  );
}

/**
 * A proposal that reopens something the author already settled. It is never
 * shown as a fresh suggestion: they decided this once, and they should meet it
 * knowing that, with their own earlier reason in front of them.
 */
function Reconsidered({ info }: { info: NonNullable<Doc['groups'][number]['reconsiders']> }) {
  const verb = info.choice === 'revert' ? 'put this back' : 'turned this down';
  return (
    <div className="reconsider">
      <span className="chip warn">Asked again</span>
      <p className="reconsider-text">
        You {verb} in <b>{info.round}</b>
        {info.title ? ` (${info.title})` : ''} — {info.target}.
      </p>
      {info.note ? <p className="reconsider-why">Your reason: {info.note}</p> : null}
    </div>
  );
}

function EditBox({ e, multi, busy, onAmend }: { e: EditInfo; multi: boolean; busy: boolean; onAmend: (edit: string, text: string) => Promise<boolean> }) {
  const insert = e.kind === 'proposed' && !e.old_runs.length;
  return (
    <div className={`ebox ${e.source ? 'ebox-source' : ''}`}>
      <div className="ebox-head">
        {multi && <span className="eid">{e.id}</span>}
        <button className="link" onClick={() => void openInEditor(e.file, e.line ?? 1)} title="Open this line in your editor">
          {e.file}:{e.line ?? '?'}
        </button>
        <span className="ewords">
          {e.counted ? `${fmt(e.words)} words` : 'not counted'}
        </span>
      </div>
      {e.source && (
        <p className="note">
          Source: the paper view cannot draw this ({/\.bib$/i.test(e.file) ? 'the bibliography' : e.file.match(/\.(tex|ltx)$/i) ? 'the preamble' : 'a file the paper does not include'}), so it is shown as written.
        </p>
      )}
      <Changed e={e} />
      {!insert && (
        <div className="was">
          <span className="lbl">{e.kind === 'applied' ? 'Was' : 'Now'}</span>
          <div className="txt">
            <Runs runs={e.old_runs} />
          </div>
        </div>
      )}
      <div className="now">
        <span className="lbl">{e.kind === 'applied' ? 'Now' : insert ? 'Insert' : 'Becomes'}</span>
        <div className="txt">
          <Runs runs={e.new_runs} />
        </div>
      </div>
      <Amend e={e} busy={busy} onAmend={onAmend} />
      {e.stale && <p className="warn">This edit's text is no longer in the paper where it was. Apply refuses to write it.</p>}
    </div>
  );
}

export function Inspector(props: {
  doc: Doc;
  gid: string | null;
  g: GroupState | undefined;
  section: string;
  busy: boolean;
  onDecide: (gid: string, choice: string) => void;
  onAmend: (edit: string, text: string) => Promise<boolean>;
  onComment: (gid: string, text: string) => void;
  onNote: (gid: string, text: string) => void;
  onNext: () => void;
}) {
  const { doc, gid, g, section, busy, onDecide, onAmend, onComment, onNote, onNext } = props;
  if (!gid || !g) {
    return (
      <aside className="inspector empty">
        <p>Click any highlighted text in the paper, or a row on the left.</p>
        <Keys />
      </aside>
    );
  }
  const info = doc.groups.find((x) => x.id === gid);
  const eds = Object.values(doc.edits).filter((e) => e.group === gid);
  const c = choicesFor(g.kind);
  const ch = chip(g);
  const yesLabel = g.kind === 'applied' ? 'Keep' : 'Accept';
  const noLabel = g.kind === 'applied' ? 'Revert' : 'Reject';
  return (
    <aside className="inspector">
      <div className="ins-head">
        <span className="gid">{gid}</span>
        <span className={`chip ${ch.cls}`}>{ch.text}</span>
        {info?.category && <span className="cat">{info.category}</span>}
        <span className="gdelta" title="How the counted words change if this decision holds">
          {fmt(g.words)} words
        </span>
      </div>
      <div className="where">{section}</div>
      {info?.reconsiders && <Reconsidered info={info.reconsiders} />}
      {info?.replaces && (
        <p className="replaces">
          Revises <b>{info.replaces}</b>
          {(() => {
            const old = doc.groups.find((x) => x.id === info.replaces);
            return old?.title ? ` (${old.title})` : '';
          })()}
          , which it replaced.
        </p>
      )}
      {info?.title && <h2 className="ins-title">{info.title}</h2>}
      {(info?.why || eds[0]?.why) && <p className="why">{info?.why || eds[0]?.why}</p>}
      <div className="decide" role="group" aria-label="Decision">
        <button
          className={`btn yes ${g.choice === c.yes ? 'on' : ''}`}
          disabled={busy || !!g.moot}
          onClick={() => onDecide(gid, c.yes)}
          title="y"
        >
          {yesLabel}
        </button>
        <button
          className={`btn no ${g.choice === c.no ? 'on' : ''}`}
          disabled={busy || !!g.moot}
          onClick={() => onDecide(gid, c.no)}
          title="x"
        >
          {noLabel}
        </button>
        {g.choice !== null && (
          <button className="btn ghost" disabled={busy} onClick={() => onDecide(gid, 'clear')} title="u">
            Undecide
          </button>
        )}
        <button className="btn ghost" onClick={onNext} title="n">
          Next to decide
        </button>
      </div>
      <Why gid={gid} g={g} busy={busy} onNote={onNote} />
      {g.moot && <p className="note">This change sits inside proposal {g.moot}, which replaces the text around it, so its own decision does not matter while that proposal stands.</p>}
      {g.pending && <p className="note">Decided but not yet written into the paper. Use “Write to paper” at the top.</p>}
      <Threads threads={g.threads ?? []} gid={gid} kind={g.kind} busy={busy} onComment={onComment} />
      {eds.map((e) => (
        <EditBox key={e.id} e={e} multi={eds.length > 1} busy={busy} onAmend={onAmend} />
      ))}
      <Keys />
    </aside>
  );
}

function Keys() {
  return (
    <p className="keys">
      <kbd>j</kbd>/<kbd>k</kbd> next/previous · <kbd>n</kbd> next to decide · <kbd>y</kbd> keep/accept and move on ·{' '}
      <kbd>x</kbd> revert/reject and move on · <kbd>u</kbd> undo your last decision · <kbd>f</kbd> final view
    </p>
  );
}
