// The workbench shell: one header, seven views, one inspector, one pending drawer.
//
// The five review moments this replaces were each a document or a terminal command:
// reviewing the coding of an interview, reviewing the codebook whole, reading coverage,
// building themes, and picking quotes. They are views here because none of them is a
// linear document — but the round documents stay, and this links back to them.
//
// The same page serves a shared session (plans/2026-12-07-shared-session.plan.md §4.2): it asks the
// daemon who it is before anything else, and a guest's page has no Agent panel, no editor and no
// terminal hints, since those are the host's machine. Alone, the host sees what they always saw.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { AgentHandle } from 'webmcp-connector/react';
import { analysisDir, getMe, getUsage, onTrouble, param, setFrameTag } from './api';
import type { Me, Op, Person, Usage } from './types';
import { useWorkbench } from './store';
import { GateScreen, NameBox } from './gate';
import { OthersStack, Roster, UsageChip } from './people';
import { isSharedFolder, lostContactText, noticesFor, rowKey, unseenFromOthers } from './session';
import type { Notice } from './session';
import { PendingDrawer } from './pending';
import { AgentPanel, CHAT_WIDTH_KEY, HandoffBanner, storedChatWidth, useAgentPage } from './agent-panel';
import { buildState, handoffForAnalysis, pendingRows, REVIEW_PROMPT } from './agent';
import { TranscriptView } from './views/transcript';
import { CodebookView } from './views/codebook';
import { CoverageView } from './views/coverage';
import { ThemesView } from './views/themes';
import { QuotesView } from './views/quotes';
import { StudyView } from './views/study';
import { HistoryView } from './views/history';
import { isThread, targetKind } from './ops';
import { ThreadViewer } from './threads';

export type ViewName = 'transcript' | 'codebook' | 'coverage' | 'themes' | 'quotes' | 'study' | 'history';
const VIEWS: { key: ViewName; label: string; phase: string }[] = [
  { key: 'transcript', label: 'Transcript', phase: 'phase 1–2: is this interview coded right?' },
  { key: 'codebook', label: 'Codebook', phase: 'phase 2: is the codebook one structure?' },
  { key: 'coverage', label: 'Coverage', phase: 'phase 2: who and what did we miss?' },
  { key: 'themes', label: 'Themes', phase: 'phase 3–5: what story do the codes tell?' },
  { key: 'quotes', label: 'Quotes', phase: 'phase 4: which words go in the paper?' },
  { key: 'study', label: 'Study', phase: 'the roster and the analytic stance' },
  { key: 'history', label: 'History', phase: 'memos, the changelog, and what has been applied' },
];

export interface Nav {
  view: ViewName;
  t: string | null;
  e: string | null;
  c: string | null;
  th: string | null;
  cmp: string | null;
  go: (patch: Partial<Omit<Nav, 'go'>>) => void;
}

/** Where the page is before the workbench: asking who it is, a link that no longer works, a daemon
 *  that could not say, a guest who has not typed a name, in, and a session that has ended. */
type Phase = 'boot' | 'invalid' | 'failed' | 'name' | 'in' | 'ended';

/** How long another person's change stays at the bottom left. */
const NOTICE_MS = 6000;

export function App() {
  const dir = analysisDir();

  // Who this tab is. Nothing else starts until the daemon has said: not the workbench, not the
  // agent, since a guest's tab must never look for a daemon on its own machine (F-10).
  const [phase, setPhase] = useState<Phase>('boot');
  const [bootError, setBootError] = useState<string | null>(null);
  const [me, setMe] = useState<Me | null>(null);
  const [people, setPeople] = useState<Person[]>([]);
  const [usage, setUsage] = useState<Usage | null>(null);
  const phaseRef = useRef(phase);
  phaseRef.current = phase;
  const meRef = useRef(me);
  meRef.current = me;
  const isHost = me?.role === 'host';
  // for the thread cards: a guest is offered the bin only on a thread they wrote
  const viewer = useMemo(() => ({ guest: me?.role === 'guest', name: me?.name ?? null }), [me?.role, me?.name]);

  const adopt = useCallback((m: Me) => {
    setFrameTag(m.role === 'guest' ? m.share.id : null);
    setMe(m);
    setPeople(Array.isArray(m.share?.people) ? m.share.people : []);
    setUsage(m.role === 'host' ? m.usage ?? null : null);
  }, []);

  useEffect(() => {
    let live = true;
    getMe()
      .then((m) => {
        if (!live) return;
        // A guest's folder is `shared`, whatever address they came back to: the tunnel's bare
        // root from the browser's history, or a link someone pasted with a path in it.
        if (m.role === 'guest' && dir !== 'shared') {
          window.location.replace('/?analysis=shared');
          return;
        }
        if (!dir) return; // the host, with no folder named: the line below says how to open one
        adopt(m);
        setPhase(m.role === 'guest' && !m.name ? 'name' : 'in');
      })
      .catch((e: unknown) => {
        if (!live || !dir) return;
        const status = (e as { status?: number }).status;
        if (status === 401 || status === 403) setPhase('invalid');
        else {
          setBootError(
            `The workbench daemon did not say who this is (${(e as Error).message}). A daemon started before this version of the ` +
              'page answers this way: stop it and open the workbench again.',
          );
          setPhase('failed');
        }
      });
    return () => {
      live = false;
    };
  }, [dir, adopt]);

  // Any call, anywhere, that answers 401 means the session is over; a 403 `name-required` means the
  // daemon no longer knows this guest's name. Before the first answer, `/api/me`'s own failure decides.
  useEffect(
    () =>
      onTrouble((t) => {
        const p = phaseRef.current;
        if (p !== 'in' && p !== 'name') return;
        if (t === 'gone') setPhase('ended');
        else if (t === 'name-required' && meRef.current?.role === 'guest') setPhase('name');
      }),
    [],
  );

  // The host's page learns of a share opened or closed after it loaded from the roster's own
  // events; asking `/api/me` again is local, so it costs the tunnel nothing.
  const refreshMe = useCallback(() => {
    getMe()
      .then((m) => {
        // A guest's tab that slept through the end of one session and woke inside another (the
        // tunnel's address is the same, and another tab took the new link, so the cookie is the new
        // one): everything this tab holds is the old study's, its cached screenshots included.
        // Start again in the new one.
        const was = meRef.current;
        if (was?.role === 'guest' && m.role === 'guest' && was.share.id && m.share.id && was.share.id !== m.share.id) {
          window.location.replace('/?analysis=shared');
          return;
        }
        adopt(m);
      })
      .catch(() => {});
  }, [adopt]);
  const wbHooks = useMemo(
    () => ({
      // The stream opened again: what was said meanwhile was missed. A host's tab that was asleep
      // when the share stopped never heard the roster empty; a guest's may be in another session.
      onOpen: () => refreshMe(),
      onPeople: (list: Person[]) => {
        setPeople(list);
        if (meRef.current?.role === 'host') refreshMe();
      },
      onGone: () => {
        if (meRef.current?.role === 'guest') setPhase('ended');
        else refreshMe();
      },
    }),
    [refreshMe],
  );
  const wb = useWorkbench(phase === 'in' ? dir : null, wbHooks);

  // The tunnel meter, while a share is open: once a minute, from the daemon's own count.
  const sharing = !!me?.share?.active;
  useEffect(() => {
    if (!isHost || !sharing || phase !== 'in') return;
    const timer = window.setInterval(() => {
      getUsage()
        .then(setUsage)
        .catch(() => {});
    }, 60_000);
    return () => window.clearInterval(timer);
  }, [isHost, sharing, phase]);

  // Someone else's change, named at the bottom left. "Seen" starts as the rows of the first
  // bundle, so nothing fires on load; after that, every sync's rows that were not in the list
  // before and are not this person's own. Three at most, six seconds each.
  const [notices, setNotices] = useState<Notice[]>([]);
  const seen = useRef<Set<string> | null>(null);
  const noticeTimers = useRef(new Set<number>());
  const recent = wb.bundle?.recent_applied;
  useEffect(() => {
    if (!recent) return;
    const keys = new Set(recent.map(rowKey));
    if (seen.current === null) {
      seen.current = keys;
      return;
    }
    const fresh = unseenFromOthers(recent, seen.current, meRef.current?.name ?? null);
    seen.current = keys;
    if (!fresh.length) return;
    const items = noticesFor(fresh);
    setNotices((prev) => [...prev, ...items].slice(-3));
    for (const it of items) {
      const id = window.setTimeout(() => {
        noticeTimers.current.delete(id);
        setNotices((prev) => prev.filter((n) => n.key !== it.key));
      }, NOTICE_MS);
      noticeTimers.current.add(id);
    }
  }, [recent]);
  useEffect(() => {
    const timers = noticeTimers.current;
    return () => timers.forEach((id) => window.clearTimeout(id));
  }, []);
  const [view, setView] = useState<ViewName>((param('view') as ViewName) ?? 'transcript');
  const [t, setT] = useState<string | null>(param('t'));
  const [e, setE] = useState<string | null>(param('e'));
  const [c, setC] = useState<string | null>(param('c'));
  const [th, setTh] = useState<string | null>(param('th'));
  // The second code of a comparison. It is nav state rather than the codebook's own, so a merge
  // proposal — or a link in a round document — can open the pane that judges it.
  const [cmp, setCmp] = useState<string | null>(param('cmp'));
  const [drawer, setDrawer] = useState(false);

  const go = useCallback((patch: Partial<Omit<Nav, 'go'>>) => {
    if (patch.view !== undefined) setView(patch.view);
    if (patch.t !== undefined) setT(patch.t);
    if (patch.e !== undefined) setE(patch.e);
    if (patch.c !== undefined) setC(patch.c);
    if (patch.th !== undefined) setTh(patch.th);
    if (patch.cmp !== undefined) setCmp(patch.cmp);
  }, []);
  const nav: Nav = { view, t, e, c, th, cmp, go };

  // The embedded agent: one daemon connection per tab, tools that read the latest state through
  // refs, a panel, and the banner for a terminal thread handed off to this folder.
  const [chatOpen, setChatOpen] = useState(false);
  // The panel mounts on the first open and then stays mounted: closing it only hides it, so the
  // thread stays connected and open/close is instant. Its width is the researcher's, dragged and kept.
  const [chatMounted, setChatMounted] = useState(false);
  const [chatWidth, setChatWidth] = useState(() => storedChatWidth());
  useEffect(() => { if (chatOpen) setChatMounted(true); }, [chatOpen]);
  useEffect(() => { try { localStorage.setItem(CHAT_WIDTH_KEY, String(chatWidth)); } catch { /* private window */ } }, [chatWidth]);
  const [openRequest, setOpenRequest] = useState<{ id: string; at: number }>();
  const handleRef = useRef<AgentHandle | undefined>(undefined);
  // The panel's live thread, as state: the banner for a handed-off thread hides while that thread is
  // the one in the panel, open or hidden, and comes back when it is released or another is opened.
  const [liveSession, setLiveSession] = useState<string>();
  const queuedPromptRef = useRef<string | null>(null);
  const latest = useCallback(() => buildState({ dir: dir ?? '', bundle: wb.bundle, nav: { view, t, e, c, th, cmp }, pending: wb.pending, drawer }), [dir, wb.bundle, view, t, e, c, th, cmp, wb.pending, drawer]);
  const agentActions = useMemo(() => ({
    navigate: (patch: Record<string, string | null | undefined>) => go(patch as Partial<Omit<Nav, 'go'>>),
    openDrawer: setDrawer,
    pendingRows: () => pendingRows(wb.inbox),
  }), [go, wb.inbox]);
  const bridge = useAgentPage(dir, latest, agentActions, isHost && phase === 'in');
  const handoff = useMemo(() => (bridge && dir ? handoffForAnalysis(bridge.handoffs, dir) : undefined), [bridge, dir]);
  const onHandle = useCallback((h: AgentHandle | undefined) => {
    handleRef.current = h;
    setLiveSession(h?.sessionId);
    const queued = queuedPromptRef.current;
    if (h && queued) { queuedPromptRef.current = null; void h.prompt(queued).catch(() => {}); }
  }, []);
  /** "Ask the agent to review my feedback": into the active thread, or open the panel and send once a thread is there. */
  const askReview = useCallback(() => {
    const h = handleRef.current;
    const state = h?.model.snapshot().state;
    if (h && state === 'ready') { void h.prompt(REVIEW_PROMPT).catch(() => {}); setChatOpen(true); setDrawer(false); return; }
    // No open thread yet (or it is busy, released or closed): the prompt goes out when the next handle arrives.
    queuedPromptRef.current = REVIEW_PROMPT;
    setChatOpen(true); setDrawer(false);
  }, []);
  // Closing hides the panel and nothing else: the thread, its connection and its handle all stay.
  const closeChat = useCallback(() => setChatOpen(false), []);
  const continueHandoff = useCallback(() => {
    if (!handoff) return;
    setChatOpen(true);
    setOpenRequest({ id: handoff.sessionId, at: Date.now() });
  }, [handoff]);

  // Keep the URL a deep link, so a round document can point at a code or an extract
  // and a reload lands in the same place.
  useEffect(() => {
    if (!dir) return;
    const q = new URLSearchParams({ analysis: dir, view });
    if (t) q.set('t', t);
    if (e) q.set('e', e);
    if (c) q.set('c', c);
    if (th) q.set('th', th);
    if (cmp) q.set('cmp', cmp);
    window.history.replaceState(null, '', `?${q}`);
  }, [dir, view, t, e, c, th, cmp]);

  // Default to the transcript with the most new extracts: the review actually waiting.
  useEffect(() => {
    if (view !== 'transcript' || t || !wb.bundle) return;
    const rows = [...wb.bundle.transcripts].sort((a, b) => b.new_extracts - a.new_extracts || a.id.localeCompare(b.id));
    if (rows.length) setT(rows[0].id);
  }, [view, t, wb.bundle]);

  const pendingCount = wb.pending.filter((o) => !isThread(o)).length;
  const threadCount = wb.pending.filter((o) => o.op === 'comment').length;
  const applyHint = useMemo(
    () => `uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d ${wb.bundle?.root || '<analysis>'} apply --all`,
    [wb.bundle?.root],
  );

  if (!dir)
    return (
      <div className="wb-loading">
        No analysis folder. Open the workbench with{' '}
        <code>uv run ~/.claude/skills/thematic-analysis/scripts/ta.py -d &lt;analysis&gt; open</code>.
      </div>
    );
  if (phase === 'boot') return <div className="wb-loading">Reading the analysis folder…</div>;
  if (phase === 'invalid') return <GateScreen>This link is not valid any more. Ask the host for the current one.</GateScreen>;
  if (phase === 'ended') return <GateScreen>The session has ended.</GateScreen>;
  if (phase === 'failed') return <div className="wb-loading wb-error">{bootError}</div>;
  if (phase === 'name')
    return (
      <NameBox
        onJoined={(m) => {
          adopt(m);
          setPhase('in');
        }}
      />
    );
  if (wb.error && !wb.bundle) return <div className="wb-loading wb-error">{wb.error}</div>;
  if (!wb.bundle) return <div className="wb-loading">Reading the analysis folder…</div>;

  const b = wb.bundle;
  const coded = b.transcripts.filter((x) => x.coded_with_version != null).length;
  const staleRows = b.stale.stale;
  const recodeNeeded = staleRows.filter((r) => r.severity === 'recode');

  // From a staged operation to the thing it is about. Ops already carry the view they were made
  // in; what they do not carry is the *key* that view navigates by, nor the transcript an extract
  // belongs to — so that is looked up here rather than stored on every op.
  const openOp = (o: Op) => {
    const args = (o.args ?? {}) as Record<string, unknown>;
    const target = o.target ?? null;
    const view = (o.view as ViewName) ?? 'transcript';
    if (isThread(o)) {
      // A thread's view is where it was typed, not where its target lives, and an agent reply
      // has none; the target's id says which card holds the conversation.
      const root = o.op === 'reply' ? wb.inbox.find((x) => x.id === o.target) ?? o : o;
      const about = root.target ?? null;
      const kind = targetKind(about, (wb.bundle?.codes ?? []).map((c) => c.id));
      if (kind === 'extract') {
        const ex = wb.bundle?.extracts_all.find((x) => x.id === about);
        nav.go({ view: 'transcript', t: ex?.transcript ?? null, e: about });
      } else if (kind === 'theme') nav.go({ view: 'themes', th: about });
      else if (kind === 'code') nav.go({ view: 'codebook', c: about, cmp: null });
      else nav.go({ view: 'coverage' });
      setDrawer(false);
      return;
    }
    if (view === 'transcript') {
      const ex = wb.bundle?.extracts_all.find((x) => x.id === target);
      nav.go({ view, t: ex?.transcript ?? (typeof args.transcript === 'string' ? args.transcript : null), e: target });
    } else if (o.op === 'merge-code' || o.op === 'reparent') {
      // Judging a fold or a move means seeing both codes and what each one holds, which is the
      // compare pane — landing on the source alone shows half the question.
      const other = typeof args.into === 'string' ? args.into : typeof args.parent === 'string' ? args.parent : null;
      nav.go({ view: 'codebook', c: target, cmp: other });
    } else if (view === 'codebook') {
      nav.go({ view, c: target ?? (typeof args.code === 'string' ? args.code : null), cmp: null });
    } else if (o.op === 'new-theme') {
      // No theme to land on yet: the board draws the proposal under its op id and opens its case.
      nav.go({ view: 'themes', th: o.id });
    } else if (view === 'themes' || view === 'quotes') {
      nav.go({ view, th: target });
    } else if (view === 'coverage') {
      nav.go({ view, c: typeof args.code === 'string' ? args.code : null });
    } else {
      nav.go({ view });
    }
    setDrawer(false);
  };

  // Closing the panel hides it and keeps the thread, so a handoff the panel holds is not waiting.
  const activeHandoff = !!handoff && liveSession === handoff.sessionId;
  // The roster, while a share is open on this folder: always for a guest, and for the host only on
  // the folder they shared (they may have others open in other tabs).
  const showRoster = !!me?.share?.active && (me.role === 'guest' || isSharedFolder(dir, me.share.dir));

  return (
    <div className={`wb-app${chatOpen ? ' wb-with-chat' : ''}`} style={{ ['--chat-w' as string]: `${chatWidth}px` }}>
      <header className="wb-header">
        <div className="wb-header-main">
          <h1>{b.study}</h1>
          <div className="wb-chips">
            <span
              className={`wb-chip ${b.codebook_pending.length ? 'wb-chip-warn' : ''}`}
              title={
                b.codebook_pending.length
                  ? `unapplied since v${b.codebook_version} — the next coding pass makes v${b.codebook_next_version}:\n` +
                    b.codebook_pending.map((p) => `• ${p.change}`).join('\n')
                  : 'the version moves when the codebook is applied to the transcripts, not when a code is edited'
              }
            >
              <b>codebook</b> v{b.codebook_version} {b.frozen ? '· frozen' : ''}
              {b.codebook_pending.length ? ` · ${b.codebook_pending.length} unapplied → v${b.codebook_next_version}` : ''}
            </span>
            <span className="wb-chip">
              <b>coded</b> {coded}/{b.transcripts.length}
            </span>
            {staleRows.length > 0 && (
              <span
                className={`wb-chip ${recodeNeeded.length ? 'wb-chip-warn' : ''}`}
                title={staleRows.map((r) => `${r.transcript}: ${r.reason}`).join('\n')}
              >
                <b>stale</b> {staleRows.length}
                {recodeNeeded.length ? ` · ${recodeNeeded.length} need a pass` : ' · version only'}
              </span>
            )}
            <span className="wb-chip">
              <b>extracts</b> {b.total_extracts} · {b.N} participants
            </span>
            {b.dupes.length > 0 && (
              <span className="wb-chip" title={b.dupes.map((d) => `${d.a} / ${d.b}: ${d.text}`).join('\n')}>
                <b>dupes</b> {b.dupes.length}
              </span>
            )}
          </div>
        </div>
        <div className="wb-header-side">
          {showRoster && <Roster people={people} me={me?.name ?? null} />}
          {isHost && <UsageChip usage={usage} sharing={sharing} />}
          {threadCount > 0 && <span className="wb-threadcount">{threadCount} thread{threadCount > 1 ? 's' : ''}</span>}
          <button className={`wb-pending ${pendingCount ? 'wb-pending-on' : ''}`} onClick={() => setDrawer((d) => !d)}>
            Pending ({pendingCount})
          </button>
          {isHost && (
            <button
              className={`wb-pending wb-agent ${chatOpen ? 'wb-pending-on' : ''}`}
              onClick={() => setChatOpen((o) => !o)}
              title={bridge?.status.state === 'connected' ? 'Your local Claude Code, in this workbench' : `Local Claude: ${bridge?.status.state ?? 'no daemon'}`}
            >
              Agent{bridge?.status.state === 'connected' ? '' : ' ·'}
            </button>
          )}
        </div>
      </header>
      {wb.contact === 'lost' && (
        <div className="wb-warn wb-lost" role="status">
          {lostContactText(!isHost)}
        </div>
      )}
      {isHost && handoff && !activeHandoff && <HandoffBanner handoff={handoff} onOpen={continueHandoff} />}

      <nav className="wb-nav">
        {VIEWS.map((v) => (
          <button key={v.key} className={`wb-tab ${view === v.key ? 'wb-tab-on' : ''}`} title={v.phase} onClick={() => go({ view: v.key })}>
            {v.label}
          </button>
        ))}
        <span className="wb-nav-phase">{VIEWS.find((v) => v.key === view)?.phase}</span>
      </nav>

      {wb.toast && <div className="wb-toast">{wb.toast}</div>}
      <OthersStack notices={notices} />

      <ThreadViewer.Provider value={viewer}>
        {view === 'transcript' && <TranscriptView dir={dir} wb={wb} nav={nav} host={isHost} />}
        {view === 'codebook' && <CodebookView dir={dir} wb={wb} nav={nav} />}
        {view === 'coverage' && <CoverageView wb={wb} nav={nav} />}
        {view === 'themes' && <ThemesView dir={dir} wb={wb} nav={nav} />}
        {view === 'quotes' && <QuotesView dir={dir} wb={wb} nav={nav} />}
        {view === 'study' && <StudyView wb={wb} />}
        {view === 'history' && <HistoryView wb={wb} />}
      </ThreadViewer.Provider>

      {drawer && (
        <PendingDrawer
          ops={wb.pending}
          onUndo={wb.undo}
          previews={wb.bundle?.theme_previews ?? {}}
          onAccept={(id) => void wb.accept(id)}
          onAcceptAll={async (ids) => {
            for (const id of ids) if (!(await wb.accept(id))) break;
          }}
          onOpen={openOp}
          onResolve={(id) => wb.thread(id, 'resolved')}
          onClose={() => setDrawer(false)}
          applyHint={isHost ? applyHint : undefined}
          onAskReview={isHost && bridge ? askReview : undefined}
        />
      )}

      {isHost && chatMounted && bridge && dir && (
        <AgentPanel
          bridge={bridge}
          dir={dir}
          open={chatOpen}
          width={chatWidth}
          onResize={setChatWidth}
          openRequest={openRequest}
          onClose={closeChat}
          onHandle={onHandle}
          onHandoffs={bridge.setHandoffs}
        />
      )}
    </div>
  );
}
