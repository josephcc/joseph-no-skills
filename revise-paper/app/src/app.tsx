import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { applyAll, decide, amend, comment, note, getDoc, getState, onChange, reviewDir } from './api';
import { AgentPanel, useAgentPage } from './agent-panel';
import { Inspector } from './inspector';
import { buildBlocks, nextUndecided, orderGroups, sections, type View } from './model';
import { Paper, type PaperCtx } from './paper';
import { matches, Sidebar, type Filter } from './sidebar';
import type { ApplyReport, Choice, Doc, GroupState, State } from './types';

type Msg = { text: string; kind: 'info' | 'error' } | null;
// One step of this session's decisions, so `u` can take it back: the groups it touched and the
// choice they had before (the same for all of them: a bulk keep only touches unreviewed changes).
type Step = { gids: string[]; prev: Choice };

const fmtN = (n: number | null | undefined) => (n == null ? '—' : n.toLocaleString('en-US'));

function Meter({ st }: { st: State }) {
  const now = st.words_now;
  const proj = st.projected;
  const lim = st.budget;
  const gap = proj != null && lim != null ? proj - lim : null;
  const changed = now != null && proj != null && now !== proj;
  return (
    <div className="meter" title="Counted with texcount, the way the paper's own count is made">
      <span className="m-item">
        <span className="m-lbl">In the paper now</span> <b>{fmtN(now)}</b>
      </span>
      <span className="m-item">
        <span className="m-lbl">With your decisions</span> <b className={changed ? 'm-changed' : ''}>{fmtN(proj)}</b>
      </span>
      {lim != null && (
        <span className="m-item">
          <span className="m-lbl">Limit</span> <b>{fmtN(lim)}</b>
        </span>
      )}
      {gap != null && (
        <span className={`m-gap ${gap > 0 ? 'over' : 'under'}`}>{gap > 0 ? `${fmtN(gap)} over` : `${fmtN(-gap)} under`}</span>
      )}
    </div>
  );
}

function summarize(r: ApplyReport): string {
  const parts = [
    r.reverted.length && `${r.reverted.length} reverted`,
    r.accepted.length && `${r.accepted.length} accepted`,
    r.rejected.length && `${r.rejected.length} rejected`,
    r.kept.length && `${r.kept.length} kept`,
    r.skipped.length && `${r.skipped.length} skipped (inside an accepted proposal)`,
  ].filter(Boolean);
  return `Wrote ${r.files.length} file(s)${r.files.length ? `: ${r.files.join(', ')}` : ''}. ${parts.join(', ') || 'Nothing to change.'}`;
}

export function App() {
  const [doc, setDoc] = useState<Doc | null>(null);
  const [st, setSt] = useState<State | null>(null);
  const [view, setView] = useState<View>('changes');
  const [selected, setSelected] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>('open');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<Msg>(null);
  // A choice shows at once; the script's own state replaces it a moment later.
  const [local, setLocal] = useState<Record<string, Partial<GroupState>>>({});
  const [history, setHistory] = useState<Step[]>([]);
  // Every decision goes out in the order it was made: the inbox is append-only and the latest
  // operation wins, so an undo must never overtake the decision it undoes.
  const chain = useRef<Promise<unknown>>(Promise.resolve());
  const inOrder = useCallback(<T,>(fn: () => Promise<T>): Promise<T> => {
    const next = chain.current.then(fn, fn);
    chain.current = next.catch(() => undefined);
    return next;
  }, []);

  const fail = useCallback((e: unknown) => setMsg({ text: String((e as Error)?.message ?? e), kind: 'error' }), []);
  const loadDoc = useCallback(() => getDoc().then(setDoc), []);
  // The rendered paper shows queued amendments, which live in the inbox. A
  // change there alone does not redraw the paper (decisions do not need it),
  // so redraw when the queued amendments change, wherever they came from.
  const amendsSeen = useRef<string | null>(null);
  const loadState = useCallback(
    () =>
      getState().then((s) => {
        setSt(s);
        setLocal({});
        const sig = JSON.stringify(s.amends_pending ?? {});
        if (amendsSeen.current !== null && amendsSeen.current !== sig) loadDoc().catch(fail);
        amendsSeen.current = sig;
      }),
    [loadDoc, fail],
  );

  useEffect(() => {
    if (!reviewDir) return;
    Promise.all([loadDoc(), loadState()]).catch(fail);
    return onChange((files) => {
      const docToo = !files.length || files.some((f) => f !== 'inbox.jsonl');
      (docToo ? Promise.all([loadDoc(), loadState()]) : loadState()).catch(fail);
    });
  }, [loadDoc, loadState, fail]);

  useEffect(() => {
    if (!msg) return;
    const t = setTimeout(() => setMsg(null), msg.kind === 'error' ? 12000 : 7000);
    return () => clearTimeout(t);
  }, [msg]);

  const blocks = useMemo(() => (doc ? buildBlocks(doc.tokens, doc.edits) : []), [doc]);
  const order = useMemo(() => (doc ? orderGroups(doc) : []), [doc]);
  const sec = useMemo(() => (doc ? sections(doc) : {}), [doc]);
  const firstEdit = useMemo(() => {
    const out: Record<string, string> = {};
    if (!doc) return out;
    for (const t of doc.tokens) {
      if (t.k === 'mark' && t.e === 's') {
        const g = doc.edits[t.id]?.group;
        if (g && !(g in out)) out[g] = t.id;
      }
    }
    for (const e of Object.values(doc.edits)) if (!(e.group in out)) out[e.group] = e.id;
    return out;
  }, [doc]);
  const groups = useMemo(() => {
    const out: Record<string, GroupState> = { ...(st?.groups ?? {}) };
    for (const [gid, o] of Object.entries(local)) if (out[gid]) out[gid] = { ...out[gid], ...o };
    return out;
  }, [st, local]);

  const pick = useCallback(
    (gid: string, scroll: boolean) => {
      setSelected(gid);
      if (!scroll) return;
      requestAnimationFrame(() => {
        const id = firstEdit[gid];
        // a jump, not a glide: across sixty pages a smooth scroll is still travelling a second later
        document.getElementById(`m-${id}`)?.scrollIntoView({ block: 'center', behavior: 'auto' });
      });
    },
    [firstEdit],
  );

  const onPickEdit = useCallback(
    (editId: string) => {
      const g = doc?.edits[editId]?.group;
      if (g) setSelected(g);
    },
    [doc],
  );

  const onDecide = useCallback(
    async (gid: string, choice: string, record = true) => {
      const g = groups[gid];
      if (!g) return;
      if (record) setHistory((h) => [...h, { gids: [gid], prev: g.choice }]);
      const yes = choice === 'keep' || choice === 'accept';
      const want = choice === 'clear' ? (g.kind === 'applied' ? 'new' : 'old') : yes ? 'new' : 'old';
      setLocal((l) => ({ ...l, [gid]: { choice: choice === 'clear' ? null : (choice as GroupState['choice']), want } }));
      try {
        await inOrder(() => decide([gid], choice));
        await loadState();
      } catch (e) {
        setLocal((l) => {
          const rest = { ...l };
          delete rest[gid];
          return rest;
        });
        fail(e);
      }
    },
    [groups, loadState, fail, inOrder],
  );

  // The author's own wording. It goes through the same ordered queue as a
  // decision, or an amendment and the decision it belongs to could be written
  // out of order. There is no optimistic local state: the queued text is what
  // revise.py accepted (it may refuse it, or fit its edges to the span), so
  // reload both the paper and the state rather than guess. Resolves to whether
  // it was queued, so the box stays open with the author's text on a refusal.
  const onAmend = useCallback(
    async (edit: string, text: string): Promise<boolean> => {
      try {
        await inOrder(() => amend(edit, text));
        await Promise.all([loadDoc(), loadState()]);
        return true;
      } catch (e) {
        fail(e);
        return false;
      }
    },
    [loadDoc, loadState, fail, inOrder],
  );

  // [B] a comment is a question for the agent, not a decision, so it does not
  // join the decision queue's optimistic state — just send it and reload.
  const onComment = useCallback(
    async (gid: string, text: string) => {
      try {
        await inOrder(() => comment(gid, text));
        await loadState();
      } catch (e) {
        fail(e);
      }
    },
    [loadState, fail, inOrder],
  );

  // Why the author overruled the agent, attached after the decision.
  const onNote = useCallback(
    async (gid: string, text: string) => {
      try {
        await inOrder(() => note(gid, text));
        await loadState();
      } catch (e) {
        fail(e);
      }
    },
    [loadState, fail, inOrder],
  );

  const unreviewed = useMemo(
    () => order.filter((gid) => groups[gid]?.kind === 'applied' && groups[gid]?.choice === null && !groups[gid]?.moot),
    [order, groups],
  );

  const keepAll = useCallback(async () => {
    if (!unreviewed.length) return;
    if (!window.confirm(`Mark all ${unreviewed.length} unreviewed changes as kept? You can still revert any of them afterwards.`)) return;
    setBusy(true);
    try {
      await inOrder(() => decide(unreviewed, 'keep'));
      setHistory((h) => [...h, { gids: unreviewed, prev: null }]);
      await loadState();
      setMsg({ text: `Kept ${unreviewed.length} changes. Press u to undo.`, kind: 'info' });
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  }, [unreviewed, loadState, fail, inOrder]);

  const onApply = useCallback(async () => {
    if (!doc || !st?.pending) return;
    const ok = window.confirm(
      `Write ${st.pending} decision${st.pending === 1 ? '' : 's'} into the files in\n${doc.paper}?\n\nEvery decision stays reversible here. Committing and syncing the paper is up to you.`,
    );
    if (!ok) return;
    setBusy(true);
    try {
      const rep = await applyAll();
      setMsg({ text: summarize(rep), kind: 'info' });
      await Promise.all([loadDoc(), loadState()]);
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  }, [doc, st, loadDoc, loadState, fail]);

  const undo = useCallback(async () => {
    const last = history[history.length - 1];
    if (!last) {
      setMsg({ text: 'Nothing to undo.', kind: 'info' });
      return;
    }
    setHistory((h) => h.slice(0, -1));
    try {
      if (last.gids.length === 1) await onDecide(last.gids[0], last.prev ?? 'clear', false);
      else {
        await inOrder(() => decide(last.gids, last.prev ?? 'clear'));
        await loadState();
      }
      pick(last.gids[0], true);
      setMsg({ text: `Undid the decision on ${last.gids.length === 1 ? last.gids[0] : `${last.gids.length} changes`}.`, kind: 'info' });
    } catch (e) {
      fail(e);
    }
  }, [history, onDecide, loadState, pick, fail, inOrder]);

  const rows = useMemo(() => order.filter((gid) => matches(filter, groups[gid])), [order, filter, groups]);
  const goNext = useCallback(() => {
    const g = nextUndecided(order, groups, selected);
    if (g) pick(g, true);
    else setMsg({ text: 'Everything is decided.', kind: 'info' });
  }, [order, groups, selected, pick]);

  // Keyboard: j/k walk the list on the left, n jumps to the next undecided, y/x decide and move on.
  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
      const el = ev.target as HTMLElement;
      if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable)) return;
      const list = rows.length ? rows : order;
      const at = selected ? list.indexOf(selected) : -1;
      const g = selected ? groups[selected] : undefined;
      switch (ev.key) {
        case 'j':
          if (list.length) pick(list[Math.min(list.length - 1, at + 1)], true);
          break;
        case 'k':
          if (list.length) pick(list[Math.max(0, at - 1)], true);
          break;
        case 'n':
          goNext();
          break;
        case 'y':
        case 'x':
          if (selected && g && !g.moot) {
            const choice = ev.key === 'y' ? (g.kind === 'applied' ? 'keep' : 'accept') : g.kind === 'applied' ? 'revert' : 'reject';
            void onDecide(selected, choice);
            const nx = nextUndecided(order, { ...groups, [selected]: { ...g, choice } }, selected);
            if (nx) pick(nx, true);
          }
          break;
        case 'u':
          void undo();
          break;
        case 'f':
          setView((v) => (v === 'final' ? 'changes' : 'final'));
          break;
        case '[':
          setSideOpen((v) => !v);
          break;
        default:
          return;
      }
      ev.preventDefault();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [rows, order, selected, groups, pick, goNext, onDecide, undo]);

  // [C] the embedded agent. It reads what is on screen through refs, so the
  // tools always see the current state rather than the one at registration.
  const [agentOpen, setAgentOpen] = useState(false);
  // Four columns at once (list, paper, inspector, agent) is too much, so the
  // list collapses. Hidden, not unmounted: its scroll position and filter
  // survive the round trip. Remembered, because it is a working preference.
  const [sideOpen, setSideOpen] = useState(() => {
    try {
      return localStorage.getItem('revise-paper.sidebar') !== 'closed';
    } catch {
      return true;   // private mode, or storage disabled
    }
  });
  useEffect(() => {
    try {
      localStorage.setItem('revise-paper.sidebar', sideOpen ? 'open' : 'closed');
    } catch {
      /* not worth failing a render over */
    }
  }, [sideOpen]);
  const latestForAgent = useCallback(() => ({ state: st, selected }), [st, selected]);
  const agentActions = useMemo(
    () => ({
      openGroup: (gid: string) => pick(gid, true),
      titles: () => {
        const titles: Record<string, string> = {};
        const kinds: Record<string, string> = {};
        for (const g of doc?.groups ?? []) {
          titles[g.id] = g.title ?? '';
          kinds[g.id] = g.kind;
        }
        return { titles, kinds };
      },
    }),
    [doc, pick],
  );
  const bridge = useAgentPage(reviewDir || null, latestForAgent, agentActions);

  const ctx: PaperCtx | null = useMemo(
    () => (doc ? { doc, groups, view, selected, onPick: onPickEdit } : null),
    [doc, groups, view, selected, onPickEdit],
  );

  if (!reviewDir) {
    return (
      <div className="boot">
        Open this page through <code>node app/server.mjs &lt;review-folder&gt;</code>, which adds <code>?review=</code> to the address.
      </div>
    );
  }
  if (!doc || !st || !ctx) {
    return <div className="boot">{msg?.kind === 'error' ? <span className="err">{msg.text}</span> : 'Rendering the paper…'}</div>;
  }

  const c = st.counts;
  return (
    <div className={`shell ${agentOpen ? 'with-agent' : ''}`}>
      <header className="top">
        <div className="brand">
          <span className="logo">revise-paper</span>
          <span className="ttl">{st.title}</span>
        </div>
        <Meter st={st} />
        <div className="counts">
          <span>
            Made changes <b>{c.applied.total}</b>: {c.applied.unreviewed} unreviewed, {c.applied.kept} kept, {c.applied.reverted} reverted
            {c.applied.hidden ? `, ${c.applied.hidden} inside accepted proposals` : ''}
          </span>
          <span>
            Proposals <b>{c.proposed.total}</b>: {c.proposed.undecided} open, {c.proposed.accepted} accepted, {c.proposed.rejected} rejected
          </span>
        </div>
        <div className="actions">
          <div className="seg" role="group" aria-label="View">
            <button className={view === 'changes' ? 'on' : ''} onClick={() => setView('changes')} aria-pressed={view === 'changes'}>
              Changes
            </button>
            <button className={view === 'final' ? 'on' : ''} onClick={() => setView('final')} aria-pressed={view === 'final'}>
              Final
            </button>
          </div>
          <button
            className="btn ghost"
            onClick={() => setSideOpen((v) => !v)}
            title={`${sideOpen ? 'Hide' : 'Show'} the list of decisions ([)`}
            aria-pressed={!sideOpen}
          >
            {sideOpen ? 'Hide list' : 'Show list'}
          </button>
          <button className="btn ghost" onClick={goNext}>
            Next to decide
          </button>
          <button className="btn ghost" onClick={() => void keepAll()} disabled={busy || !unreviewed.length}>
            Keep all {unreviewed.length} unreviewed
          </button>
          <button
            className={`btn ghost ${agentOpen ? 'on' : ''}`}
            onClick={() => setAgentOpen((v) => !v)}
            title={bridge ? 'Ask your local Claude about this review' : 'Start the webmcp-bridge daemon to use the agent'}
            aria-pressed={agentOpen}
          >
            Agent{st.threads ? ` (${st.threads})` : ''}
          </button>
          <button className="btn primary" onClick={() => void onApply()} disabled={busy || !st.pending}>
            {busy ? 'Working…' : st.pending ? `Write ${st.pending} to paper` : 'Paper is up to date'}
          </button>
        </div>
      </header>
      {st.stale.length > 0 && (
        <div className="stale">
          {st.stale.length} edit{st.stale.length === 1 ? '' : 's'} no longer match the paper ({st.stale.join(', ')}). The text changed
          outside this review; apply refuses to write them.
        </div>
      )}
      <main className={`cols ${sideOpen ? '' : 'no-side'}`}>
        <Sidebar
          doc={doc}
          st={groups}
          order={order}
          sec={sec}
          firstEdit={firstEdit}
          selected={selected}
          filter={filter}
          setFilter={setFilter}
          onPick={(gid) => pick(gid, true)}
        />
        <div className="paper-scroll">
          <Paper ctx={ctx} blocks={blocks} />
        </div>
        <Inspector
          doc={doc}
          gid={selected}
          g={selected ? groups[selected] : undefined}
          section={selected && firstEdit[selected] ? sec[firstEdit[selected]] ?? '' : ''}
          busy={busy}
          onDecide={(gid, choice) => void onDecide(gid, choice)}
          onAmend={onAmend}
          onComment={(gid, text) => void onComment(gid, text)}
          onNote={(gid, text) => void onNote(gid, text)}
          onNext={goNext}
        />
      </main>
      {agentOpen &&
        (bridge ? (
          <AgentPanel bridge={bridge} onClose={() => setAgentOpen(false)} />
        ) : (
          <aside className="agent-panel agent-offline">
            <div className="agent-head">
              <span className="agent-title">Local Claude</span>
              <button className="btn ghost" onClick={() => setAgentOpen(false)}>
                Close
              </button>
            </div>
            <p>
              The webmcp-bridge daemon is not answering, so there is nothing to talk to yet. Start it, then reopen this
              panel — the page reconnects on its own.
            </p>
          </aside>
        ))}
      {msg && (
        <div className={`toast ${msg.kind}`} role="status" onClick={() => setMsg(null)}>
          {msg.text}
        </div>
      )}
    </div>
  );
}
