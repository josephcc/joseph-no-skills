import { describe, expect, it } from 'vitest';
import { activeContentsId, contentsEntries, type ContentsEntry } from './contents';

const h = (id: string, level: number, title = id): ContentsEntry => ({ id, title, level });

describe('document contents', () => {
  it('lists sections and subsections, omitting the title and individual message headings', () => {
    const headings = [h('title', 1), h('overview', 2), h('data', 3), h('reply', 4), h('checks', 2)];
    expect(contentsEntries(headings).map((e) => e.id)).toEqual(['overview', 'data', 'checks']);
  });
  it('handles documents starting at other levels and multiple h1 sections', () => {
    expect(contentsEntries([h('a', 3), h('b', 4), h('c', 5)])).toEqual([h('a', 3), h('b', 4)]);
    expect(contentsEntries([h('a', 1), h('b', 2), h('c', 1)])).toEqual([h('a', 1), h('b', 2), h('c', 1)]);
  });
  it('uses the existing unique anchor ids, retaining repeated and non-English labels', () => {
    const headings = [h('notes', 2, 'Notes'), h('notes-1', 2, 'Notes'), h('数据', 2, '数据')];
    expect(contentsEntries(headings)).toEqual(headings);
  });
  it('omits empty headings and supports a title-only or empty document', () => {
    expect(contentsEntries([h('title', 1)])).toEqual([h('title', 1)]);
    expect(contentsEntries([h('empty', 2, ' '), h('', 2)])).toEqual([]);
    expect(contentsEntries([])).toEqual([]);
  });
});

describe('active contents entry', () => {
  it('keeps the last preceding section active even when no heading is visible', () => {
    expect(activeContentsId([{ id: 'a', top: -1200 }, { id: 'b', top: 900 }], 90)).toBe('a');
    expect(activeContentsId([{ id: 'a', top: -1200 }, { id: 'b', top: 90 }], 90)).toBe('b');
  });
  it('handles the beginning, end, and empty document', () => {
    const headings = [{ id: 'a', top: 200 }, { id: 'b', top: 700 }];
    expect(activeContentsId(headings, 90)).toBe('a');
    expect(activeContentsId(headings, 90, true)).toBe('b');
    expect(activeContentsId([], 90)).toBeNull();
  });
});
