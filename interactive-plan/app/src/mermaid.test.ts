import { describe, expect, it } from 'vitest';
import { diagramKind, fitsInline, naturalSize } from './mermaid';

// Real mermaid output: width is "100%" and height is absent, so the viewBox is
// the only place the natural size is written down.
const PIE_SVG =
  '<svg aria-roledescription="pie" role="graphics-document document" viewBox="-71.98 0 925.05 450" ' +
  'style="max-width: 925.052px;" xmlns="http://www.w3.org/2000/svg" width="100%" id="ip-mermaid-1">';

describe('naturalSize', () => {
  it('reads width and height off the viewBox, ignoring its origin', () => {
    expect(naturalSize(PIE_SVG)).toEqual({ w: 925.05, h: 450 });
  });

  it('is zero when there is no viewBox, which callers read as unmeasurable', () => {
    expect(naturalSize('<svg width="100%"></svg>')).toEqual({ w: 0, h: 0 });
  });
});

describe('fitsInline', () => {
  const pie = { w: 925, h: 450 };

  it('embeds the pie at the viewer’s normal column width', () => {
    expect(fitsInline(pie, 1048)).toBe(true);
  });

  it('embeds the pie in a column narrower than it, where it only scales down a little', () => {
    expect(fitsInline(pie, 700)).toBe(true); // scale 0.76, drawn 342px tall
  });

  it('pops out a tall diagram even though its width fits', () => {
    expect(fitsInline({ w: 900, h: 2200 }, 1048)).toBe(false);
  });

  it('pops out a wide diagram that would fit the height, because the text would shrink past reading', () => {
    expect(fitsInline({ w: 3000, h: 600 }, 1048)).toBe(false); // scale 0.35
  });

  it('takes the drawn height, not the natural one, as the limit', () => {
    expect(fitsInline({ w: 2000, h: 1100 }, 1000)).toBe(true); // scale 0.5, drawn 550px
    expect(fitsInline({ w: 2000, h: 1130 }, 1000)).toBe(false); // scale 0.5, drawn 565px
  });

  it('embeds what it cannot measure, rather than hiding it', () => {
    expect(fitsInline({ w: 0, h: 0 }, 1048)).toBe(true);
    expect(fitsInline(pie, 0)).toBe(true); // not laid out yet
  });
});

describe('diagramKind', () => {
  it('skips an %%{init}%% directive to find the type', () => {
    expect(diagramKind('%%{init: {"theme":"base"}}%%\npie showData\n  title x\n')).toBe('pie');
  });

  it('skips %% comments and blank lines', () => {
    expect(diagramKind('\n%% a note\n\nflowchart TD\n  a --> b\n')).toBe('flowchart');
  });

  it('keeps a hyphenated type whole', () => {
    expect(diagramKind('stateDiagram-v2\n  [*] --> s\n')).toBe('stateDiagram-v2');
  });

  it('stops at the first separator, not just whitespace', () => {
    expect(diagramKind('graph TD;\n')).toBe('graph');
  });

  it('falls back when there is nothing to read', () => {
    expect(diagramKind('')).toBe('diagram');
    expect(diagramKind('%% only a comment\n')).toBe('diagram');
  });
});
