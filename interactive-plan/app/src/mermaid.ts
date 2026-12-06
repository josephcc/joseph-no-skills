// Mermaid diagrams in plan prose. A ```mermaid fence is turned into
// `<pre class="ip-mermaid">` by markedSetup; this renders those to SVG after
// the markdown has been mounted.
//
// Four deliberate choices:
//
//  - mermaid is imported DYNAMICALLY, and only when a plan actually contains a
//    diagram. It is a large dependency and most plans have none; paying for it
//    on every page load would slow the viewer down for everyone.
//  - the source stays in the DOM. On success it becomes the figure's other
//    face, which a Source/Diagram button flips to; on failure it is all that
//    is left, because a diagram that will not render should show what was
//    written, not a blank. Either way it is the ORIGINAL <pre>, kept rather
//    than rebuilt, so it arrives with the Copy button decorateCodeBlocks put
//    on it and nothing has to be reimplemented here.
//  - a diagram too big for the column is not drawn in it. Scaling a wall-sized
//    flowchart down to fit makes an unreadable smudge that also pushes the
//    prose off the screen, so those are replaced by a card that opens them in
//    a popup at full size. Small diagrams -- a pie, a short flowchart -- embed
//    as before, and that is the common case.
//  - each block is marked done, so a re-render of the same prose (every comment
//    keystroke re-runs the effect) does not redraw diagrams that are already up.

/** How much laid-out height a diagram may take in the prose column. Past a
 *  screenful it stops being a figure and becomes a page of its own. */
const MAX_INLINE_H = 560;
/** How far a diagram may be scaled down to fit the column. Mermaid draws text
 *  at a fixed size, so halving the diagram halves its labels; below this the
 *  embedded copy is decorative rather than readable. */
const MIN_SCALE = 0.45;

export interface Natural {
  w: number;
  h: number;
}

/** The natural size of the SVG mermaid produced. Its viewBox is the only place
 *  that carries one: mermaid sets `width="100%"` and no height at all. */
export function naturalSize(svg: string): Natural {
  const m = /viewBox="\s*[-\d.]+\s+[-\d.]+\s+([-\d.]+)\s+([-\d.]+)/.exec(svg);
  return m ? { w: Number(m[1]), h: Number(m[2]) } : { w: 0, h: 0 };
}

/** Does this diagram belong in the column, or behind a popup? It stays inline
 *  unless fitting it to the column would make it taller than a screenful or
 *  shrink its text past reading. What cannot be measured embeds: a diagram of
 *  unknown size is more use visible than hidden. */
export function fitsInline(nat: Natural, columnW: number): boolean {
  if (!nat.w || !nat.h || !columnW) return true;
  const scale = Math.min(1, columnW / nat.w);
  return scale >= MIN_SCALE && nat.h * scale <= MAX_INLINE_H;
}

/** The diagram's type, named on the bar and on the popup card: the first word
 *  of the first line that is neither an `%%{init}%%` directive nor a `%%`
 *  comment -- both of which a plan's diagrams often open with. */
export function diagramKind(src: string): string {
  for (const raw of src.split('\n')) {
    const line = raw.trim();
    if (!line || line.startsWith('%%')) continue;
    return line.split(/[\s{:(;]/)[0] || 'diagram';
  }
  return 'diagram';
}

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

function button(text: string, onClick: () => void): HTMLButtonElement {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'ip-mermaid-btn';
  b.textContent = text;
  b.addEventListener('click', onClick);
  return b;
}

// ---------------------------------------------------------------- the popup

// One dialog, reused. <dialog> is native: Esc closes it, focus stays inside
// it, and ::backdrop dims the page -- none of which a hand-rolled overlay
// gets for free.
let popup: { el: HTMLDialogElement; title: HTMLElement; body: HTMLElement } | null = null;

function ensurePopup() {
  if (popup) return popup;
  const el = document.createElement('dialog');
  el.className = 'ip-mermaid-dialog';
  const head = document.createElement('div');
  head.className = 'ip-mermaid-dialog-head';
  const title = document.createElement('span');
  title.className = 'ip-mermaid-kind';
  const body = document.createElement('div');
  body.className = 'ip-mermaid-dialog-body';
  head.append(
    title,
    button('Close', () => el.close()),
  );
  el.append(head, body);
  // A click that lands on the dialog itself landed on the backdrop: its
  // children cover the rest of it. Closing there is what a reader expects.
  el.addEventListener('click', (e) => {
    if (e.target === el) el.close();
  });
  // Drop the SVG on close, so one wall-sized diagram is not held in the DOM
  // for the rest of the session.
  el.addEventListener('close', () => body.replaceChildren());
  document.body.appendChild(el);
  popup = { el, title, body };
  return popup;
}

function openPopup(label: string, svg: string, nat: Natural): void {
  const { el, title, body } = ensurePopup();
  title.textContent = label;
  body.innerHTML = svg;
  // Mermaid ships the SVG at `width: 100%`, which here would re-fit it to the
  // popup and undo the point of opening it. Pin it to its natural size and let
  // the body scroll instead.
  const drawn = body.querySelector('svg');
  if (drawn && nat.w) {
    drawn.removeAttribute('width');
    drawn.style.maxWidth = 'none';
    drawn.style.width = `${nat.w}px`;
    drawn.style.height = `${nat.h}px`;
  }
  el.showModal();
}

// --------------------------------------------------------------- the figure

function mount(pre: HTMLElement, svg: string, src: string, columnW: number): void {
  const nat = naturalSize(svg);
  const inline = fitsInline(nat, columnW);
  const kind = diagramKind(src);
  const label = nat.w ? `${kind} · ${Math.round(nat.w)} × ${Math.round(nat.h)}` : kind;

  const fig = document.createElement('figure');
  fig.className = 'ip-mermaid-figure';
  fig.setAttribute('data-ip-mermaid', 'done');
  fig.dataset.ipView = 'diagram';
  fig.dataset.ipFit = inline ? 'inline' : 'popup';

  const bar = document.createElement('div');
  bar.className = 'ip-mermaid-bar';
  const kindEl = document.createElement('span');
  kindEl.className = 'ip-mermaid-kind';
  kindEl.textContent = label;
  bar.appendChild(kindEl);
  // An inline diagram gets a small Open, to see it at full size without
  // leaving the page. A popped-out one does not need the button twice -- its
  // card is the button.
  if (inline) bar.appendChild(button('Open', () => openPopup(label, svg, nat)));
  const toggle = button('Source', () => {
    const wasSource = fig.dataset.ipView === 'source';
    fig.dataset.ipView = wasSource ? 'diagram' : 'source';
    toggle.textContent = wasSource ? 'Source' : 'Diagram';
  });
  bar.appendChild(toggle);

  const view = document.createElement('div');
  view.className = 'ip-mermaid-render';
  if (inline) {
    view.innerHTML = svg;
  } else {
    const card = document.createElement('button');
    card.type = 'button';
    card.className = 'ip-mermaid-card';
    const t = document.createElement('span');
    t.className = 'ip-mermaid-card-title';
    t.textContent = 'Open diagram';
    const s = document.createElement('span');
    s.className = 'ip-mermaid-card-sub';
    s.textContent = `${label} — too large to draw in the column`;
    card.append(t, s);
    card.addEventListener('click', () => openPopup(label, svg, nat));
    view.appendChild(card);
  }

  // The original <pre> becomes the source face, Copy button and all.
  pre.replaceWith(fig);
  pre.classList.add('ip-mermaid-src');
  pre.setAttribute('data-ip-mermaid', 'done');
  fig.append(bar, view, pre);
}

let seq = 0;

/** Render every unrendered mermaid block inside `root`. Safe to call repeatedly. */
export function renderMermaid(root: HTMLElement): void {
  const blocks = Array.from(
    root.querySelectorAll<HTMLElement>('pre.ip-mermaid:not([data-ip-mermaid])'),
  );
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
        // Measured before the swap, while the <pre> is still the block element
        // carrying the column's width.
        const columnW = el.clientWidth;
        const id = `ip-mermaid-${(seq += 1)}`;
        try {
          const { svg } = await m.render(id, src);
          mount(el, svg, src, columnW);
        } catch (err) {
          // Mermaid renders into a scratch container (`d` + the id) appended to
          // the body, and leaves it there when the render throws -- which drops
          // a page-wide "Syntax error in text" graphic at the foot of the plan,
          // nowhere near the fence that caused it. Clear it.
          document.getElementById(`d${id}`)?.remove();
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
