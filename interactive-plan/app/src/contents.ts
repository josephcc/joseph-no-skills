export interface ContentsEntry {
  id: string;
  title: string;
  level: number;
}

/** Two levels of document structure. A lone h1 is the title; skip it when
 *  sections follow. This keeps per-message h4s out of a long transcript's TOC,
 *  while still handling documents whose sections start at a different level. */
export function contentsEntries(headings: ContentsEntry[]): ContentsEntry[] {
  const named = headings.filter((h) => h.id && h.title.trim());
  const skipTitle = named.filter((h) => h.level === 1).length === 1 && named.some((h) => h.level > 1);
  const sections = named.filter((h) => !skipTitle || h.level > 1);
  const level = Math.min(...sections.map((h) => h.level));
  return sections.filter((h) => h.level <= level + 1);
}

/** The last heading above the reading line remains active throughout its
 *  section, including long blocks with no heading visible in the viewport. */
export function activeContentsId(
  headings: { id: string; top: number }[],
  readingLine: number,
  atEnd = false,
): string | null {
  if (!headings.length) return null;
  if (atEnd) return headings[headings.length - 1].id;
  let active = headings[0].id;
  for (const h of headings) {
    if (h.top > readingLine) break;
    active = h.id;
  }
  return active;
}
