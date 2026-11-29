import { describe, expect, test } from 'vitest';

import { formatContext, instructionsFor, loopbackDaemonUrl, modelLabel, modelOption, plainName, snapshot, threadRows } from './agent';
import type { ConfigOption } from 'webmcp-connector';
import type { State } from './types';

const EMPTY_COUNTS: State['counts'] = {
  applied: { total: 0, unreviewed: 0, kept: 0, reverted: 0, hidden: 0 },
  proposed: { total: 0, undecided: 0, accepted: 0, rejected: 0 },
};

const state = (over: Partial<State> = {}): State =>
  ({
    title: 'Trim to 13,200',
    budget: 13200,
    words_now: 13759,
    projected: 13759,
    groups: {},
    counts: { applied: { total: 201, unreviewed: 0, kept: 143, reverted: 55, hidden: 3 }, proposed: { total: 12, undecided: 9, accepted: 3, rejected: 0 } },
    stale: [],
    pending: 0,
    threads: 0,
    ...over,
  }) as unknown as State;

describe('loopbackDaemonUrl', () => {
  test.each([
    ['ws://127.0.0.1:8737', 'ws://127.0.0.1:8737'],
    ['ws://localhost:8737', 'ws://localhost:8737'],
  ])('accepts %s', (given, want) => expect(loopbackDaemonUrl(given)).toBe(want));

  test.each([
    ['ws://evil.example.com:8737'],
    ['wss://10.0.0.5:8737'],
    ['http://127.0.0.1:8737'],
    ['ws://user:pw@127.0.0.1:8737'],
    ['not a url'],
    [null],
  ])('refuses %s, so a crafted link cannot redirect the chat', (given) =>
    expect(loopbackDaemonUrl(given as string | null)).toBeUndefined(),
  );
});

describe('plainName', () => {
  test('flattens control characters and bounds the length', () => {
    expect(plainName('a\n\tb   c')).toBe('a b c');
    expect(plainName('x'.repeat(200), 10)).toHaveLength(10);
  });
});

describe('threadRows', () => {
  const withThreads = state({
    groups: {
      P01: { kind: 'proposed', threads: [{ id: 'op-9', by: 'user', at: null, text: 'keep the hedge', resolved: false, replies: [{ by: 'agent', at: null, text: 'done' }] }] },
      P02: { kind: 'proposed', threads: [{ id: 'op-1', by: 'user', at: null, text: 'settled', resolved: true, replies: [] }] },
    } as unknown as State['groups'],
  });

  test('puts what is still waiting on the agent first', () => {
    const rows = threadRows(withThreads, { P01: 'shorten §5' }, {});
    expect(rows.map((r) => r.id)).toEqual(['op-9', 'op-1']);
    expect(rows[0].group).toBe('P01');
    expect(rows[0].title).toBe('shorten §5');
    expect(rows[0].replies).toEqual([{ by: 'agent', text: 'done' }]);
  });

  test('is empty rather than throwing before the state has loaded', () => {
    expect(threadRows(null, {}, {})).toEqual([]);
  });
});

describe('snapshot and context', () => {
  test('says how far over budget the paper is', () => {
    const s = snapshot('/r', state(), 'A007');
    expect(s.over_by).toBe(559);
    expect(formatContext(s)).toContain('559 over');
    expect(formatContext(s)).toContain('A007');
  });

  test('says under when the author\'s decisions leave the paper inside the limit', () => {
    expect(formatContext(snapshot('/r', state({ projected: 13000 }), null))).toContain('200 under');
  });

  test('measures the gap from the projection, as the meter does, not from words now', () => {
    // 13,759 now, but the author's pending decisions bring it to 13,150: the agent must read
    // the same gap the author sees.
    const s = snapshot('/r', state({ words_now: 13759, projected: 13150 }), null);
    expect(s.over_by).toBe(-50);
    expect(formatContext(s)).toContain('13759 words now, 13150 with the author\'s decisions');
    expect(formatContext(s)).toContain('50 under');
  });

  test('says nothing about a limit when the review has none', () => {
    const text = formatContext(snapshot('/r', state({ budget: null, title: 'R&R' }), null));
    expect(text).not.toMatch(/limit|budget|over|under/);
    expect(text).toContain('13759 words now');
  });

  test('speaks of made changes, not cuts', () => {
    const text = formatContext(snapshot('/r', state(), null));
    expect(text).toContain('Made changes: 201');
    expect(text).not.toMatch(/\bcuts?\b/i);
  });

  test('survives a state that has not loaded', () => {
    const s = snapshot('/r', null, null);
    expect(s.over_by).toBeNull();
    expect(s.counts).toEqual(EMPTY_COUNTS);
    expect(formatContext(s)).toContain('Nothing is selected');
  });
});

describe('instructions', () => {
  const text = instructionsFor('/some/review');

  test('names the review folder in every command', () => {
    expect(text).toContain('/some/review');
    expect(text).toContain('revise.py -d');
  });

  test('spells out revising by replacement', () => {
    // The owner chose this over amending in place (2026-11-26), and chose it for
    // every proposal (2026-11-29): reject, write the rejection if it was
    // accepted, then propose with "replaces". Amend is only the author's.
    expect(text).toMatch(/REPLACING it/);
    expect(text).toContain('"replaces": "<gid>"');
    expect(text).toContain('Never rewrite accepted text in place');
    expect(text).toContain('never amend your own proposal');
  });

  test('frames the review as a revision, not a trim', () => {
    expect(text).toMatch(/review a revision of a LaTeX paper/);
    expect(text).not.toMatch(/word budget/);
  });

  test('tells the agent git is the authority before it reports', () => {
    expect(text).toContain('reconcile --base');
  });

  test('forbids writing the paper directly', () => {
    expect(text).toContain('revise.py apply is the only thing that writes the paper');
  });
});

describe('the record of the author judgements reaches the next pass', () => {
  const text = instructionsFor('/some/review');

  test('the agent is told to read it before proposing', () => {
    expect(text).toContain('history --chain --only revert,reject');
    expect(text).toMatch(/BEFORE you propose/);
  });

  test('and told the reasons generalise, not that they are per-sentence notes', () => {
    expect(text).toContain('rules for the whole pass');
  });
});

describe('asking again', () => {
  const text = instructionsFor('/some/review');

  test('the agent reads the whole chain, not just this round', () => {
    expect(text).toContain('history --chain --only revert,reject');
  });

  test('it is told reconsidering is refused by default and capped', () => {
    expect(text).toContain('"reconsider": true');
    expect(text).toMatch(/what CHANGED since/);
    expect(text).toMatch(/8% of what the round proposes/);
    expect(text).toMatch(/across the whole round, not one call/);
  });
});

describe('the model picker', () => {
  const opt = (over: Partial<ConfigOption> = {}): ConfigOption =>
    ({ id: 'model', name: 'Model', type: 'select', currentValue: 'opus',
       options: [{ value: 'opus', name: 'Opus 4.5' }, { value: 'sonnet', name: 'Sonnet 4.5' }], ...over }) as ConfigOption;

  test('finds the model among the agent settings', () => {
    const picked = modelOption([
      opt({ id: 'permission_mode', name: 'Permission mode', currentValue: 'default' }),
      opt(),
      opt({ id: 'effort', name: 'Effort', currentValue: 'high' }),
    ]);
    expect(picked?.id).toBe('model');
  });

  test('matches on the name when the id is not literally "model"', () => {
    // Adapters differ; the Claude one calls it `model`, others may not.
    expect(modelOption([opt({ id: 'claude_model_v2', name: 'Model' })])?.id).toBe('claude_model_v2');
  });

  test('ignores a setting that is not a choice between values', () => {
    expect(modelOption([opt({ id: 'model', type: 'boolean', options: undefined })])).toBeNull();
  });

  test('is null before the agent has reported its settings', () => {
    expect(modelOption(undefined)).toBeNull();
    expect(modelOption([])).toBeNull();
  });

  test('names the current model, falling back to the raw value', () => {
    expect(modelLabel(opt())).toBe('Opus 4.5');
    expect(modelLabel(opt({ currentValue: 'haiku' }))).toBe('haiku');
    expect(modelLabel(null)).toBe('');
  });
});
