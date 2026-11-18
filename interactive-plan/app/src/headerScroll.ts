/** Collapse after scrolling past the expanded header, with 64px of clearance;
 *  expand near the document top. Shrinking can move scrollY back by almost the
 *  full header height, and expanding can move it forward by the same amount.
 *  Including that height in the gap prevents either change from reversing
 *  itself, even with a long preamble or an expanded phone details panel.
 *  `height` is the current measured height; it matters only while expanded. */
export function nextHeaderCompact(compact: boolean, scrollY: number, height: number): boolean {
  return compact ? scrollY > 8 : scrollY > height + 64;
}
