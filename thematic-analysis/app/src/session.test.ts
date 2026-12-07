import { describe, expect, it } from 'vitest';
import {
  isMine, isSharedFolder, lostContactText, mayDiscard, noticesFor, rosterOrder, rowKey, typedName, unseenFromOthers, usageChip, whatHappened, whoSaid,
} from './session';
import type { RecentApplied, Usage } from './types';

const row = (id: string, extra: Partial<RecentApplied> = {}): RecentApplied => ({
  id,
  at: '2026-12-07T10:00:00',
  by: 'user',
  op: 'recode',
  target: 'E-0412',
  result: `${id} applied`,
  ...extra,
});

describe('discarding a thread', () => {
  it('is the host\'s on any thread, and a guest\'s only on their own', () => {
    const host = { guest: false, name: 'Joseph' };
    const maya = { guest: true, name: 'Maya' };
    expect(mayDiscard({ by: 'user', who: 'Maya' }, host)).toBe(true);
    expect(mayDiscard({ by: 'agent' }, host)).toBe(true);
    expect(mayDiscard({ by: 'user', who: 'Maya' }, maya)).toBe(true);
    expect(mayDiscard({ by: 'user', who: 'Joseph' }, maya)).toBe(false);
    expect(mayDiscard({ by: 'agent', who: 'Maya' }, maya)).toBe(false);
    // a row from before names, and a guest the page has no name for yet
    expect(mayDiscard({ by: 'user' }, maya)).toBe(false);
    expect(mayDiscard({ by: 'user', who: null }, { guest: true, name: null })).toBe(false);
  });
  it('is not a guest\'s once someone else has replied: the bin takes the replies with it', () => {
    const host = { guest: false, name: 'Joseph' };
    const maya = { guest: true, name: 'Maya' };
    const root = { by: 'user', who: 'Maya' };
    expect(mayDiscard(root, maya, [{ by: 'user', who: 'Maya' }])).toBe(true);
    expect(mayDiscard(root, maya, [{ by: 'user', who: 'Maya' }, { by: 'user', who: 'Joseph' }])).toBe(false);
    expect(mayDiscard(root, maya, [{ by: 'agent' }])).toBe(false);
    expect(mayDiscard(root, host, [{ by: 'user', who: 'Maya' }, { by: 'agent' }])).toBe(true);
  });
});

describe('new rows from others', () => {
  const rows = [
    row('op-0009', { who: 'Maya' }),
    row('op-0010', { who: 'Joseph' }),
    row('op-0011', { who: 'Maya' }),
    row('op-0012', { who: 'Joseph' }),
    row('op-0013', { by: 'agent' }),
    row('op-0014'),
  ];
  const seenUpTo = (n: number) => new Set(rows.slice(0, n).map(rowKey));
  it('takes rows this tab has not been shown, and not this person’s own', () => {
    expect(unseenFromOthers(rows, seenUpTo(2), 'Joseph').map((r) => r.id)).toEqual(['op-0011', 'op-0013', 'op-0014']);
    expect(unseenFromOthers(rows, seenUpTo(2), 'Maya').map((r) => r.id)).toEqual(['op-0012', 'op-0013', 'op-0014']);
  });
  it('counts the agent’s rows as someone else’s, always', () => {
    expect(isMine(row('op-1', { by: 'agent' }), null)).toBe(false);
    expect(isMine(row('op-1', { by: 'agent', who: 'Joseph' }), 'Joseph')).toBe(false);
  });
  it('gives a host with no name their own unsigned rows', () => {
    expect(isMine(row('op-1'), null)).toBe(true);
    expect(isMine(row('op-1', { who: null }), null)).toBe(true);
    expect(unseenFromOthers(rows, seenUpTo(4), null).map((r) => r.id)).toEqual(['op-0013']);
  });
  it('announces a proposal accepted today under the id it was staged with long ago', () => {
    // the list is in the order things took effect: op-0003 was staged before everything here and accepted last
    const accepted = row('op-0003', { who: 'Maya', at: '2026-12-07T11:30:00' });
    expect(unseenFromOthers([...rows, accepted], new Set(rows.map(rowKey)), 'Joseph').map((r) => r.id)).toEqual(['op-0003']);
  });
  it('tells one id written twice apart by when it took effect', () => {
    const first = row('op-0020', { who: 'Maya', at: '2026-12-07T10:00:00' });
    const again = row('op-0020', { who: 'Maya', at: '2026-12-07T10:20:00' });
    expect(rowKey(first)).not.toBe(rowKey(again));
    expect(unseenFromOthers([first, again], new Set([rowKey(first)]), 'Joseph')).toEqual([again]);
  });
  it('fires on nothing when every row has been shown', () => {
    expect(unseenFromOthers(rows, new Set(rows.map(rowKey)), 'Joseph')).toEqual([]);
  });
});

describe('notices', () => {
  it('names who, and what happened in the script’s words', () => {
    expect(whoSaid(row('op-1', { who: 'Maya' }))).toBe('Maya');
    expect(whoSaid(row('op-1', { by: 'agent' }))).toBe('the agent');
    expect(whoSaid(row('op-1'))).toBe('someone');
    expect(whatHappened(row('op-1', { op: 'restore', target: '2026-12-07T09-41-03', result: 'restored the folder' }))).toBe('restored the folder');
    expect(whatHappened(row('op-1', { op: 'restore', target: '2026-12-07T09-41-03', result: null }))).toBe('restore 2026-12-07T09-41-03');
    expect(whatHappened(row('op-1', { op: 'restore', target: null, result: '  ' }))).toBe('restore');
  });
  it('shows up to three rows as they are', () => {
    const n = noticesFor([row('op-1', { who: 'Maya', result: 'E-0412: +trust-calibration' }), row('op-2', { by: 'agent' })]);
    expect(n).toEqual([
      { key: 'op-1@2026-12-07T10:00:00', who: 'Maya', text: 'E-0412: +trust-calibration', agent: false },
      { key: 'op-2@2026-12-07T10:00:00', who: 'the agent', text: 'op-2 applied', agent: true },
    ]);
  });
  it('turns a burst into a count and the newest two', () => {
    const burst = Array.from({ length: 30 }, (_, i) => row(`op-${String(i + 1).padStart(4, '0')}`, { by: 'agent' }));
    const n = noticesFor(burst);
    expect(n).toHaveLength(3);
    expect(n[0].who).toBe('28 more changes');
    expect(n.slice(1).map((x) => x.key)).toEqual([rowKey(burst[28]), rowKey(burst[29])]);
    expect(noticesFor(burst.slice(0, 4))[0].who).toBe('2 more changes');
    expect(noticesFor(burst.slice(0, 3))).toHaveLength(3);
  });
});

describe('the roster', () => {
  it('puts the host first and keeps the guests in order', () => {
    const list = rosterOrder([
      { name: 'Maya', role: 'guest', online: true },
      { name: 'Joseph', role: 'host', online: true },
      { name: 'Ana', role: 'guest', online: false },
    ]);
    expect(list.map((p) => p.name)).toEqual(['Joseph', 'Maya', 'Ana']);
    expect(rosterOrder(undefined)).toEqual([]);
  });
  it('shows on the shared folder only', () => {
    expect(isSharedFolder('/abs/analysis', '/abs/analysis')).toBe(true);
    expect(isSharedFolder('/abs/analysis/', '/abs/analysis')).toBe(true);
    expect(isSharedFolder('/abs/other', '/abs/analysis')).toBe(false);
    expect(isSharedFolder('shared', null)).toBe(true);
    expect(isSharedFolder('/abs/analysis', null)).toBe(false);
    expect(isSharedFolder(null, '/abs/analysis')).toBe(false);
  });
});

describe('the usage chip', () => {
  const MB = 1024 * 1024;
  const free = { requests: 20000, bytes: 1024 * MB };
  const u = (requests: number, bytes: number, limits: Usage['limits'] = free): Usage => ({ month: '2026-12', requests, bytes, limits });
  it('reads as the plan writes it', () => {
    expect(usageChip(u(1234, 45 * MB), true)!.text).toBe('tunnel 1,234 / 20,000 req · 45 / 1,024 MB');
    expect(usageChip(u(0, 0), true)!.text).toBe('tunnel 0 / 20,000 req · 0 / 1,024 MB');
    expect(usageChip(u(12, 0.4 * MB), true)!.text).toBe('tunnel 12 / 20,000 req · 0.4 / 1,024 MB');
  });
  it('turns amber at 70% of either limit and red at 90%', () => {
    expect(usageChip(u(13999, 0), true)!.level).toBe('ok');
    expect(usageChip(u(14000, 0), true)!.level).toBe('warn');
    expect(usageChip(u(0, 0.7 * 1024 * MB), true)!.level).toBe('warn');
    expect(usageChip(u(17999, 0), true)!.level).toBe('warn');
    expect(usageChip(u(18000, 0), true)!.level).toBe('high');
    expect(usageChip(u(10, 0.95 * 1024 * MB), true)!.level).toBe('high');
  });
  it('says whose count it is and who the authority is', () => {
    const t = usageChip(u(1, 1), true)!.title;
    expect(t).toMatch(/this daemon counted/);
    expect(t).toMatch(/ngrok's dashboard is the authority/);
  });
  it('shows no chip with no limits and nothing shared, and no fractions without limits', () => {
    expect(usageChip(u(5, 5 * MB, null), false)).toBeNull();
    expect(usageChip(null, true)).toBeNull();
    expect(usageChip(u(5, 12 * MB, null), true)).toEqual(expect.objectContaining({ text: 'tunnel 5 req · 12 MB', level: 'ok' }));
    expect(usageChip(u(5, 12 * MB, { requests: null, bytes: 1024 * MB }), true)!.text).toBe('tunnel 5 req · 12 / 1,024 MB');
    // Limits but no share: the month's count still shows, once there is something to count.
    expect(usageChip(u(5, 0), false)).not.toBeNull();
    expect(usageChip(u(0, 0), false)).toBeNull();
  });
});

describe('the name box', () => {
  it('collapses and trims what was typed', () => {
    expect(typedName('  Maya   van  Dijk ')).toBe('Maya van Dijk');
    expect(typedName('\tAna\n')).toBe('Ana');
    expect(typedName('    ')).toBe('');
    expect(typedName('')).toBe('');
  });
});

describe('losing contact', () => {
  it('tells a guest it may be the host\'s machine or the end of the session, and the host that it is the daemon', () => {
    expect(lostContactText(true)).toMatch(/host's computer/);
    expect(lostContactText(true)).toMatch(/session may have ended/);
    expect(lostContactText(false)).toMatch(/daemon is not answering/);
    expect(lostContactText(false)).not.toMatch(/host/);
  });
  it('says the page keeps trying, and that a change made now is not saved', () => {
    for (const guest of [true, false]) {
      expect(lostContactText(guest)).toMatch(/keeps trying/);
      expect(lostContactText(guest)).toMatch(/will not be saved/);
    }
  });
});
