// The event stream's wrapper (api.ts `watch`): what it tells its holder, and the rule that a stream
// gone quiet is a dead one. An EventSource stands in, driven by hand, on fake timers.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { forgetBeats, watch } from './api';
import type { StreamHandlers } from './api';
import { STREAM_SILENCE_MS, streamSilent } from './sync';

class FakeSource {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSED = 2;
  static made: FakeSource[] = [];
  readyState = FakeSource.CONNECTING;
  closedByPage = false;
  private fns = new Map<string, ((e: unknown) => void)[]>();
  constructor(public url: string) {
    FakeSource.made.push(this);
  }
  addEventListener(name: string, fn: (e: unknown) => void) {
    this.fns.set(name, [...(this.fns.get(name) ?? []), fn]);
  }
  close() {
    this.closedByPage = true;
    this.readyState = FakeSource.CLOSED;
  }
  say(name: string, data?: unknown) {
    if (name === 'open') this.readyState = FakeSource.OPEN;
    for (const fn of this.fns.get(name) ?? []) fn({ data: data === undefined ? undefined : JSON.stringify(data) });
  }
  /** The browser gave up (an answer that was not a stream). */
  giveUp() {
    this.readyState = FakeSource.CLOSED;
    this.say('error');
  }
  /** A dropped connection the browser is retrying by itself. */
  drop() {
    this.readyState = FakeSource.CONNECTING;
    this.say('error');
  }
}

const heard = () => {
  const calls: string[] = [];
  const h: StreamHandlers = {
    open: () => calls.push('open'),
    change: (d) => calls.push(`change ${d.rev}`),
    derived: () => calls.push('derived'),
    people: (d) => calls.push(`people ${d.people.length}`),
    gone: (d) => calls.push(`gone ${d.reason ?? ''}`),
    closed: () => calls.push('closed'),
  };
  return { calls, h };
};

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date('2026-12-07T12:00:00'));
  FakeSource.made = [];
  vi.stubGlobal('EventSource', FakeSource);
  forgetBeats();
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('the silence rule', () => {
  it('needs a daemon that beats, and more quiet than two beats and some slack', () => {
    expect(streamSilent(0, STREAM_SILENCE_MS + 1, true)).toBe(true);
    expect(streamSilent(0, STREAM_SILENCE_MS, true)).toBe(false);
    expect(streamSilent(0, 10 * STREAM_SILENCE_MS, false)).toBe(false);
    expect(streamSilent(1000, 1500, true, 400)).toBe(true);
    expect(STREAM_SILENCE_MS).toBeGreaterThanOrEqual(2 * 20_000);
  });
});

describe('the event stream', () => {
  it('passes on what the daemon says', () => {
    const { calls, h } = heard();
    watch('shared', h);
    const es = FakeSource.made[0];
    expect(es.url).toBe('/api/events?analysis=shared');
    es.say('open');
    es.say('change', { rev: 'r2', changed: ['inbox'], files: [] });
    es.say('people', { people: [{ name: 'Maya', role: 'guest', online: true }] });
    expect(calls).toEqual(['open', 'change r2', 'people 1']);
  });

  it('stays open through any length of quiet while the beats arrive', () => {
    const { calls, h } = heard();
    watch('shared', h);
    const es = FakeSource.made[0];
    es.say('open');
    for (let i = 0; i < 30; i++) {
      vi.advanceTimersByTime(20_000);
      es.say('ka', 1);
    }
    expect(calls).toEqual(['open']);
    expect(es.closedByPage).toBe(false);
  });

  it('takes a stream that stops beating for dead: closes it and says so, once', () => {
    const { calls, h } = heard();
    watch('shared', h);
    const es = FakeSource.made[0];
    es.say('open');
    es.say('ka', 1);
    vi.advanceTimersByTime(STREAM_SILENCE_MS - 5000);
    expect(calls).toEqual(['open']);
    vi.advanceTimersByTime(15_000);
    expect(calls).toEqual(['open', 'closed']);
    expect(es.closedByPage).toBe(true);
    vi.advanceTimersByTime(10 * STREAM_SILENCE_MS);
    es.say('error');
    expect(calls).toEqual(['open', 'closed']);
  });

  it('notices at once after a sleep: the clock jumped, the first look sees it', () => {
    const { calls, h } = heard();
    watch('shared', h);
    const es = FakeSource.made[0];
    es.say('open');
    es.say('ka', 1);
    vi.setSystemTime(new Date('2026-12-07T12:04:00')); // a lid closed for four minutes; no timer ran
    vi.advanceTimersByTime(5000);
    expect(calls).toEqual(['open', 'closed']);
  });

  it('gives a stream that never opens the same time, once the daemon is known to beat', () => {
    const first = heard();
    const stop = watch('shared', first.h);
    FakeSource.made[0].say('open');
    FakeSource.made[0].say('ka', 1);
    stop();
    const { calls, h } = heard();
    watch('shared', h); // the browser is retrying a dropped connection, or the request hangs
    FakeSource.made[1].drop();
    vi.advanceTimersByTime(STREAM_SILENCE_MS + 5000);
    expect(calls).toEqual(['closed']);
    expect(FakeSource.made[1].closedByPage).toBe(true);
  });

  it('leaves a daemon that never beats alone, however quiet it is', () => {
    const { calls, h } = heard();
    watch('shared', h);
    const es = FakeSource.made[0];
    es.say('open');
    vi.advanceTimersByTime(20 * STREAM_SILENCE_MS);
    expect(calls).toEqual(['open']);
    expect(es.closedByPage).toBe(false);
  });

  it('reports a stream the browser gave up on, and not one it is retrying', () => {
    const { calls, h } = heard();
    watch('shared', h);
    const es = FakeSource.made[0];
    es.say('open');
    es.drop();
    expect(calls).toEqual(['open']);
    es.giveUp();
    expect(calls).toEqual(['open', 'closed']);
  });

  it('ends on gone, and watches nothing afterwards', () => {
    const { calls, h } = heard();
    watch('shared', h);
    const es = FakeSource.made[0];
    es.say('open');
    es.say('ka', 1);
    es.say('gone', { reason: 'stopped' });
    expect(es.closedByPage).toBe(true);
    vi.advanceTimersByTime(10 * STREAM_SILENCE_MS);
    expect(calls).toEqual(['open', 'gone stopped']);
  });

  it('stops watching when its holder lets go', () => {
    const { calls, h } = heard();
    const stop = watch('shared', h);
    const es = FakeSource.made[0];
    es.say('open');
    es.say('ka', 1);
    stop();
    vi.advanceTimersByTime(10 * STREAM_SILENCE_MS);
    expect(calls).toEqual(['open']);
    expect(es.closedByPage).toBe(true);
  });
});
