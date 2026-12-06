// Mermaid diagrams in plan prose. A ```mermaid fence is turned into
// `<pre class="ip-mermaid">` by markedSetup; this renders those to SVG after
// the markdown has been mounted.
//
// Three deliberate choices:
//
//  - mermaid is imported DYNAMICALLY, and only when a plan actually contains a
//    diagram. It is a large dependency and most plans have none; paying for it
//    on every page load would slow the viewer down for everyone.
//  - the source stays in the DOM until a diagram renders, and is put back if it
//    does not. A diagram that fails should show what was written, not a blank.
//  - each block is marked done, so a re-render of the same prose (every comment
//    keystroke re-runs the effect) does not redraw diagrams that are already up.

let mermaidLoad: Promise<typeof import('mermaid').default> | null = null;

function loadMermaid() {
  mermaidLoad ??= import('mermaid').then(({ default: m }) => {
    m.initialize({
      startOnLoad: false,
      // The viewer follows the OS theme; `neutral` is legible on both and does
      // not fight the plan's own palette the way `default` (blue) does.
      theme: 'neutral',
      securityLevel: 'strict',
      fontFamily: 'inherit',
    });
    return m;
  });
  return mermaidLoad;
}

let seq = 0;

/** Render every unrendered mermaid block inside `root`. Safe to call repeatedly. */
export function renderMermaid(root: HTMLElement): void {
  const blocks = Array.from(root.querySelectorAll<HTMLElement>('pre.ip-mermaid:not([data-ip-mermaid])'));
  if (!blocks.length) return;
  for (const el of blocks) el.setAttribute('data-ip-mermaid', 'pending');
  void loadMermaid()
    .then(async (m) => {
      for (const el of blocks) {
        // Read the <code>, not the <pre>: decorateCodeBlocks has already
        // appended a "Copy" button inside the <pre>, and el.textContent would
        // splice the word "Copy" onto the end of the diagram source.
        // textContent, not innerHTML -- mermaid wants the source as written,
        // with the entities markedSetup escaped back as characters.
        const src = (el.querySelector('code') ?? el).textContent ?? '';
        try {
          const { svg } = await m.render(`ip-mermaid-${(seq += 1)}`, src);
          const fig = document.createElement('figure');
          fig.className = 'ip-mermaid-figure';
          fig.setAttribute('data-ip-mermaid', 'done');
          fig.innerHTML = svg;
          el.replaceWith(fig);
        } catch (err) {
          // Keep the source visible and say why, rather than leaving a gap the
          // author cannot debug.
          el.setAttribute('data-ip-mermaid', 'error');
          el.title = `mermaid: ${err instanceof Error ? err.message : String(err)}`;
        }
      }
    })
    .catch(() => {
      // mermaid itself would not load. Leave every block as its source.
      for (const el of blocks) el.setAttribute('data-ip-mermaid', 'error');
    });
}
