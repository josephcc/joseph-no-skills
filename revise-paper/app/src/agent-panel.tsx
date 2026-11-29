// [C] The review as a WebMCP page, and the chat panel that is the author's own
// local Claude Code.
//
// One connection to the webmcp-bridge daemon per tab (`connect()`), three tools
// on `document.modelContext` that read and steer the page through refs, and
// `<AgentChat>` in a fixed panel. This is what makes [B] answerable without
// leaving the page: the author comments on a proposal, and the agent in this
// panel reads the thread, revises, and replies.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { connect, type ConnectorStatus, type PageConnection } from 'webmcp-connector';
import { AgentChat, type AgentChatHeaderContext } from 'webmcp-connector/react';

import { formatContext, instructionsFor, loopbackDaemonUrl, modelLabel, modelOption, plainName, snapshot, summaryFor, threadRows, type ThreadRow } from './agent';
import type { State } from './types';

export interface AgentActions {
  /** Select a decision in the page, so the author sees what is being discussed. */
  openGroup: (gid: string) => void;
  /** Group titles and kinds, for the thread list. */
  titles: () => { titles: Record<string, string>; kinds: Record<string, string> };
}

const NO_INPUT = { type: 'object', properties: {}, additionalProperties: false };

/**
 * Connects the tab to the daemon once per review folder and registers the page
 * tools. The latest state and actions are read through refs at call time, so a
 * tool always sees what is on screen now, not what was there when it was
 * registered.
 */
export function useAgentPage(
  dir: string | null,
  latest: () => { state: State | null; selected: string | null },
  actions: AgentActions,
): { page: PageConnection; status: ConnectorStatus } | null {
  const latestRef = useRef(latest);
  latestRef.current = latest;
  const actionsRef = useRef(actions);
  actionsRef.current = actions;
  const [status, setStatus] = useState<ConnectorStatus | null>(null);
  const [page, setPage] = useState<PageConnection | null>(null);
  const pageRef = useRef<PageConnection | null>(null);

  useEffect(() => {
    if (!dir) return;
    const snap = () => {
      const { state, selected } = latestRef.current();
      return snapshot(dir, state, selected);
    };
    // `?daemon=ws://127.0.0.1:8731` pins a daemon (a private one while
    // developing); otherwise the connector sweeps the usual ports. Loopback
    // only — a crafted link must not hand the review and chat to a remote socket.
    const pinned = loopbackDaemonUrl(new URLSearchParams(window.location.search).get('daemon'));
    const p = connect({
      ...(pinned ? { daemonUrl: pinned } : {}),
      title: `Revise paper · ${plainName(dir.split('/').filter(Boolean).slice(-2).join('/'), 60)}`,
      instructions: instructionsFor(dir),
      instructionsSummary: summaryFor(dir),
      context: () => formatContext(snap()),
      onStatus: setStatus,
    });
    pageRef.current = p;
    setPage(p);
    const ac = new AbortController();
    const mc = p.modelContext;

    void mc.registerTool(
      {
        name: 'get_state',
        description:
          'What the author is looking at in the review: the review folder, the word count now and with their decisions (and the limit, when the review has one), the counts of made changes and proposals, how many comment threads are waiting, and which decision is selected. Same text as the snapshot attached to each prompt, as JSON.',
        inputSchema: NO_INPUT,
        annotations: { readOnlyHint: true },
        execute: () => snap(),
      },
      { signal: ac.signal },
    );

    void mc.registerTool(
      {
        name: 'list_threads',
        description:
          "The author's comments on decisions, open ones first: thread id, the group it is about now (a thread follows a proposal to the one that replaced it), its title, what they said, and any replies. These are what you have to answer — replace the proposal or propose over the change, then `revise.py reply <thread-id> --resolve`.",
        inputSchema: NO_INPUT,
        annotations: { readOnlyHint: true },
        execute: (): { threads: ThreadRow[] } => {
          const { state } = latestRef.current();
          const { titles, kinds } = actionsRef.current.titles();
          return { threads: threadRows(state, titles, kinds) };
        },
      },
      { signal: ac.signal },
    );

    void mc.registerTool(
      {
        name: 'open_group',
        description:
          'Show the author one decision in the paper — a made change or a proposal — by its group id, scrolled to where it sits. Use it when you are talking about a specific change. Returns the resulting state.',
        inputSchema: { type: 'object', properties: { group: { type: 'string' } }, required: ['group'], additionalProperties: false },
        annotations: { readOnlyHint: false },
        execute: (input: unknown) => {
          // The schema is advisory for a caller that bypasses it (an older
          // daemon, webmcp_call_tool), so validate the id here too.
          const gid = String((input as { group?: unknown })?.group ?? '');
          if (/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(gid)) actionsRef.current.openGroup(gid);
          return snap();
        },
      },
      { signal: ac.signal },
    );

    return () => {
      ac.abort();
      p.disconnect();
      pageRef.current = null;
      setPage(null);
      setStatus(null);
    };
  }, [dir]);

  return useMemo(() => (page && status ? { page, status } : null), [page, status]);
}

/**
 * Which model the embedded agent is using, and a way to change it.
 *
 * The ACP adapter reports it as one of its `configOptions`, so this is a plain
 * select over the values it offers. Switching takes effect on the live thread
 * — the author asked to see what they are paying for and to drop to a cheaper
 * model for a mechanical pass without starting a new chat.
 */
function ModelPicker({ ctx }: { ctx: AgentChatHeaderContext }) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const option = modelOption(ctx.snapshot.configOptions);
  if (!option) return null;   // no thread yet, or an agent that offers no settings
  const current = String(option.currentValue ?? '');
  return (
    <label
      className="model-pick"
      title={`Currently ${modelLabel(option)}${option.description ? ` — ${option.description}` : ''}`}
    >
      <span className="model-lbl">Model</span>
      <select
        value={current}
        disabled={busy || !ctx.handle}
        onChange={(e) => {
          const value = e.target.value;
          if (value === current || !ctx.handle) return;
          setBusy(true);
          setFailed(null);
          void ctx.handle
            .setConfigOption(option.id, value)
            .catch((err: unknown) => setFailed(err instanceof Error ? err.message : String(err)))
            .finally(() => setBusy(false));
        }}
      >
        {option.options?.map((o) => (
          <option key={o.value} value={o.value}>
            {o.name}
          </option>
        ))}
      </select>
      {failed && <span className="model-err" title={failed}>could not switch</span>}
    </label>
  );
}

/** The chat itself, in a panel the author can close. */
export function AgentPanel({ bridge, onClose }: { bridge: { page: PageConnection; status: ConnectorStatus }; onClose: () => void }) {
  // The header REPLACES the connector's own, so it has to carry the connect
  // control: without it the panel says "Connect to start a chat" and offers no
  // way to do it. `autoConnect` handles the common case; this is the manual
  // path for a daemon that arrives late or releases the chat when idle.
  const renderHeader = useCallback(
    (ctx: AgentChatHeaderContext) => (
      <div className="agent-head">
        <span className="agent-title">Local Claude</span>
        <span className={`agent-state ${ctx.connected ? 'on' : ''}`}>{ctx.label || ctx.state}</span>
        <span className="agent-spacer" />
        {/* Replacing the header also replaces the connector's built-in error
            row, so a failed connection or thread would otherwise show only a
            state word with no reason (Codex audit, 2026-11-27). */}
        {ctx.error && (
          <span className="agent-err" title={ctx.error}>
            {ctx.error.slice(0, 60)}
          </span>
        )}
        {ctx.conn ? (
          <button className="btn ghost" onClick={() => ctx.actions.disconnect()} title="End this chat">
            Disconnect
          </button>
        ) : (
          <button
            className="btn yes"
            disabled={ctx.busy || !ctx.connected}
            onClick={() => ctx.actions.connect()}
            title={ctx.connected ? 'Start a chat about this review' : 'Waiting for the local daemon'}
          >
            {ctx.busy ? 'Connecting…' : 'Connect'}
          </button>
        )}
        <button className="btn ghost" onClick={onClose} title="Hide the agent panel">
          Close
        </button>
        <ModelPicker ctx={ctx} />
      </div>
    ),
    [onClose],
  );
  return (
    <aside className="agent-panel">
      {/* The connector's own stylesheet pins its root to min-height:24rem /
          max-height:70vh, for pages that embed the chat inline. This panel IS
          the full height, so the class below undoes that cap — without it the
          chat bunches at the top and leaves the panel half empty. */}
      <AgentChat page={bridge.page} className="pt-chat" autoConnect renderHeader={renderHeader} />
    </aside>
  );
}
