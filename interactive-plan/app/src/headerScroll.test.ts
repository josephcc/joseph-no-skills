import { describe, expect, it } from 'vitest';
import { nextHeaderCompact } from './headerScroll';

describe('header scroll anchoring', () => {
  // These cases include wrapped desktop metadata and the phone details panel.
  for (const [expanded, compact] of [[151, 36], [190, 36], [404, 47], [900, 47]]) {
    it(`does not undo a collapse when the ${expanded}px header shrinks`, () => {
      const y = expanded + 65;
      expect(nextHeaderCompact(false, y, expanded)).toBe(true);
      // The browser preserves the reader's position as the header gets smaller.
      for (let height = expanded; height >= compact; height -= 1) {
        expect(nextHeaderCompact(true, y - (expanded - height), height)).toBe(true);
      }
    });
    it(`does not undo an expansion when the ${expanded}px header grows`, () => {
      expect(nextHeaderCompact(true, 5, compact)).toBe(false);
      // Check the entire animation, not just its final dimensions. The old
      // fixed threshold would collapse again as soon as scrollY exceeded 64.
      for (let height = compact; height <= expanded; height += 1) {
        expect(nextHeaderCompact(false, 5 + (height - compact), height)).toBe(false);
      }
    });
  }
  it('still expands on Home/overscroll and collapses after deliberate downward scrolling', () => {
    expect(nextHeaderCompact(true, 0, 36)).toBe(false);
    expect(nextHeaderCompact(true, -20, 36)).toBe(false);
    expect(nextHeaderCompact(false, 1000, 190)).toBe(true);
  });
});
