// The extract inspector: one passage, its verdict, and the rule it should satisfy.
//
// Every control here stages one typed operation. That is the whole point of the
// workbench: "should be `trust.stakes`, and the kind is `said` not `intent`" stops being
// prose the agent has to parse and becomes two operations it can apply.
import { useMemo, useState, type ReactNode } from 'react';
import { CodePicker } from '../codepicker';
import { FramePeek } from '../frames';
import { Md } from '../md';
import { KIND_GLYPH, byId, familyIndex } from '../codes';
import { draft } from '../ops';
import { CommentComposer, ThreadCard, threadsFor } from '../threads';
import type { Extract, Kind, TranscriptPayload } from '../types';
import type { Workbench } from '../store';

const KINDS: Kind[] = ['said', 'did', 'intent'];

export function ExtractVerification({ extract, wb }: { extract: Extract & { dropped: boolean }; wb: Workbench }) {
  if (!extract.new) return null;
  return (
    <>
      <span className="wb-new" title={extract.reason ?? undefined}>new</span>
      <button
        type="button"
        className="wb-btn wb-btn-ghost wb-tiny"
        aria-label={`Verify quote ${extract.id}`}
        disabled={extract.dropped}
        onClick={() => wb.stage(draft('mark-reviewed', null, { extracts: [extract.id] }))}
      >
        Verify
      </button>
    </>
  );
}

export function ExtractInspector({
  dir, extract, wb, transcript, view, onJumpToCode, onOpenFrame, children,
}: {
  dir: string;
  extract: Extract & { dropped: boolean };
  wb: Workbench;
  transcript: TranscriptPayload | null;
  view: 'transcript' | 'codebook';
  onJumpToCode: (id: string) => void;
  onOpenFrame: (file: string) => void;
  /** Boundary editing uses the turn already on screen in Transcript, or the inline turn in Codebook. */
  children: ReactNode;
}) {
  const [adding, setAdding] = useState(false);
  const [context, setContext] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [star, setStar] = useState<string | null>(null);
  const [confirmDrop, setConfirmDrop] = useState(false);
  const allCodes = wb.bundle!.codes;
  const codes = useMemo(() => transcript?.codes ?? byId(allCodes), [transcript?.codes, allCodes]);
  const hues = useMemo(() => familyIndex(allCodes), [allCodes]);
  const frames = transcript?.frames.frames;
  const hints = extract.hints ?? transcript?.extracts.find((e) => e.id === extract.id)?.hints;
  const pending = wb.patch.extracts[extract.id]?.ops.length ?? 0;
  const threads = threadsFor(wb.inbox, extract.id);
  const stage = wb.stage;

  return (
    <div className={`wb-inspector ${extract.dropped ? 'wb-dropped' : ''}`}>
      <header className="wb-insp-head">
        <span className="wb-op-id">{extract.id}</span>
        <span className="wb-insp-who">
          {extract.participant} · {extract.timestamp ?? '—'} · {extract.words} words
        </span>
        <ExtractVerification extract={extract} wb={wb} />
        {pending > 0 && <span className="wb-staged">{pending} staged</span>}
      </header>

      {extract.dropped && <p className="wb-warn">Dropping…</p>}
      {extract.new && extract.reason && <p className="wb-muted wb-why-new">{extract.reason}</p>}

      <blockquote className="wb-insp-quote">{extract.text}</blockquote>

      <div className="wb-field">
        <label>kind</label>
        <div className="wb-seg">
          {KINDS.map((k, i) => (
            <button
              key={k}
              className={`wb-seg-btn ${extract.kind === k ? 'wb-seg-on' : ''}`}
              title={view === 'transcript' ? `${k} — press ${i + 1}` : k}
              onClick={() => stage(draft('set-kind', extract.id, { kind: k }))}
            >
              {KIND_GLYPH[k]} {k}
            </button>
          ))}
        </div>
      </div>
      <p className="wb-muted wb-kind-note">
        A modal verb is <b>intent</b>, not action. A finding about behaviour cannot rest on intent.
      </p>

      <div className="wb-field">
        <label>codes</label>
        <div className="wb-tokens">
          {extract.codes.map((cid) => (
            <span key={cid} className="wb-token" style={{ ['--hue' as string]: hues[cid] ?? 0 }}>
              <button className="wb-token-id" title="see every extract for this code" onClick={() => onJumpToCode(cid)}>
                {cid}
              </button>
              <button
                className="wb-token-x"
                title={`Remove ${cid} from ${extract.id}`}
                aria-label={`Remove ${cid} from ${extract.id}`}
                onClick={() => {
                  if (extract.codes.length === 1) setConfirmDrop(true);
                  else stage(draft('recode', extract.id, { remove: [cid] }));
                }}
              >
                ×
              </button>
            </span>
          ))}
          {!adding && (
            <button className="wb-btn wb-btn-ghost wb-add-code" onClick={() => setAdding(true)} title="add a code">
              + code
            </button>
          )}
        </div>
        {adding && (
          <CodePicker
            codes={allCodes}
            exclude={extract.codes}
            onCancel={() => setAdding(false)}
            onPick={(id) => {
              stage(draft('recode', extract.id, { add: [id] }));
              setAdding(false);
            }}
          />
        )}
      </div>

      {extract.codes.map((cid) => {
        const c = codes[cid];
        if (!c) return null;
        return (
          <details key={cid} className="wb-def" open={extract.codes.length === 1}>
            <summary>
              <span className="wb-swatch" style={{ ['--hue' as string]: hues[cid] ?? 0 }} />
              <code>{cid}</code> {c.name}
              {c.status === 'candidate' && <span className="wb-cand" title="candidate code">◦</span>}
            </summary>
            <Md source={c.definition || '_no definition yet_'} />
            {c.include && (
              <p className="wb-muted">
                <b>include:</b> {c.include}
              </p>
            )}
            {c.exclude && (
              <p className="wb-muted">
                <b>exclude:</b> {c.exclude}
              </p>
            )}
          </details>
        );
      })}

      <div className="wb-field">
        <label>context</label>
        <textarea
          className="wb-textarea wb-small"
          placeholder="which condition, feature, or task this is about"
          value={context ?? extract.context ?? ''}
          onChange={(e) => setContext(e.target.value)}
          onBlur={() => {
            if (context !== null && context !== (extract.context ?? '')) stage(draft('set-context', extract.id, { context }));
            setContext(null);
          }}
        />
      </div>

      <div className="wb-field">
        <label>note</label>
        <textarea
          className="wb-textarea wb-small"
          placeholder="anything the codes do not carry"
          value={note ?? extract.note ?? ''}
          onChange={(e) => setNote(e.target.value)}
          onBlur={() => {
            if (note !== null && note !== (extract.note ?? '')) stage(draft('set-note', extract.id, { note }));
            setNote(null);
          }}
        />
      </div>

      {frames && frames.length > 0 && extract.timestamp && (
        <div className="wb-field">
          <label>the screen as they spoke</label>
          <FramePeek dir={dir} t={extract.transcript} frames={frames} ts={extract.timestamp} onOpen={onOpenFrame} />
        </div>
      )}

      <div className="wb-field">
        <label>span</label>
        {children}
      </div>

      <div className="wb-field">
        <label>paper-worthy</label>
        {extract.highlight ? (
          <p className="wb-star-on">
            ★ {extract.highlight}{' '}
            <button className="wb-btn wb-btn-ghost" onClick={() => stage(draft('highlight', extract.id, { reason: '' }))}>
              Unstar
            </button>
          </p>
        ) : star === null ? (
          <button className="wb-btn wb-btn-ghost" onClick={() => setStar('')}>
            ★ flag this quote
          </button>
        ) : (
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              const reason = star.trim();
              if (reason && await stage(draft('highlight', extract.id, { reason }))) setStar(null);
            }}
          >
            <input
              className="wb-input"
              autoFocus
              aria-label="Why this quote is paper-worthy"
              placeholder="why it struck you"
              value={star}
              onChange={(e) => setStar(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Escape') setStar(null);
              }}
            />
            <div className="wb-actions">
              <button className="wb-btn wb-btn-primary" type="submit" disabled={!star.trim()}>Star quote</button>
              <button className="wb-btn wb-btn-ghost" type="button" onClick={() => setStar(null)}>Cancel</button>
            </div>
          </form>
        )}
      </div>

      {hints && hints.length > 0 && (
        <ul className="wb-hints">
          {hints.map((h, i) => (
            <li key={i} className={`wb-hint wb-hint-${h.kind}`}>
              ⚠ {h.text}
            </li>
          ))}
        </ul>
      )}

      <div className="wb-field wb-row">
        {confirmDrop ? (
          <>
            <span className="wb-warn">Drop {extract.id}?</span>
            <button
              className="wb-btn wb-btn-danger"
              onClick={() => {
                stage(draft('drop', extract.id, {}, `dropped in the ${view} review`));
                setConfirmDrop(false);
              }}
            >
              Drop it
            </button>
            <button className="wb-btn wb-btn-ghost" autoFocus onClick={() => setConfirmDrop(false)}>
              Keep
            </button>
          </>
        ) : (
          <button className="wb-btn wb-btn-ghost" onClick={() => setConfirmDrop(true)}>
            drop this extract
          </button>
        )}
      </div>

      <div className="wb-field">
        <label>threads</label>
        {threads.map((th) => (
          <ThreadCard
            key={th.root.id}
            thread={th}
            onResolve={(id) => wb.thread(id, 'resolved')}
            onReopen={(id) => wb.thread(id, 'pending')}
            onReply={(id, text) => wb.reply(id, text)}
            onDelete={(id) => wb.deleteThread(id)}
          />
        ))}
        <CommentComposer
          label="ask about this coding"
          onSubmit={(text) => stage({ op: 'comment', target: extract.id, args: { text }, view, by: 'user' })}
        />
      </div>
    </div>
  );
}
