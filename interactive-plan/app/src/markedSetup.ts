import { marked, type Tokenizer, type Tokens } from 'marked';
import { highlightCode, resolveLanguage, splitHighlightedLines } from './highlight';

// marked's GFM strikethrough rule accepts ONE or two tildes (`~text~` or `~~text~~`).
// Plans quote LaTeX all the time, and LaTeX uses a lone `~` as a non-breaking space
// (`Table~\ref{tab:x} … Table~\ref{tab:y}`), so two such refs in one paragraph struck
// out everything between them. Nobody strikes text with a single tilde on purpose, so
// require the double form. Same regex as marked's, with `~~` fixed in both places.
const DOUBLE_TILDE_DEL = /^~~(?=[^\s~])((?:\\.|[^\\])*?(?:\\.|[^\s~\\]))~~(?=[^~]|$)/;

/** Text -> HTML text. marked escapes fence bodies itself for code; a mermaid
 *  fence skips that path, so it needs its own. */
function escapeForHtml(s: string): string {
  return s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

let configured = false;

/** Apply the shared marked configuration once. Both the viewer and the print/PDF
 *  renderer call this, so the two can never disagree about the markdown flavour. */
export function configureMarked(): void {
  if (configured) return;
  configured = true;
  marked.setOptions({ gfm: true, breaks: false });
  marked.use({
    tokenizer: {
      del(this: Tokenizer, src: string): Tokens.Del | undefined {
        const m = DOUBLE_TILDE_DEL.exec(src);
        // `undefined`, never `false`: marked treats a `false` return as "fall back to the
        // built-in tokenizer", which is the single-tilde rule this override exists to bypass.
        if (!m) return undefined;
        return { type: 'del', raw: m[0], text: m[1], tokens: this.lexer.inlineTokens(m[1]) };
      },
    },
    renderer: {
      // Fenced code: marked's own markup (`<pre><code class="language-x">`, which the viewer's
      // language label reads) with highlight.js token spans inside. The fence's name is kept
      // as written for the label; highlighting uses the resolved language, plain text if none.
      code({ text, lang, escaped }: Tokens.Code): string {
        const name = (lang || '').match(/^\S*/)?.[0] ?? '';
        // A mermaid fence is a diagram, not code. Emit a container holding the
        // source; the viewer swaps in an SVG after mount (src/mermaid.ts). The
        // source stays in the DOM on purpose -- if mermaid fails to load or the
        // diagram does not parse, the reader sees what was written instead of a
        // blank space, and the print/PDF path (no browser at render time) shows
        // it too.
        if (name === 'mermaid') {
          // Trailing newline like every other fence: codeBlocks.test.ts holds
          // all of them to `source + '\n'`, and a block that quietly differs
          // would be the one place copied text does not round-trip.
          const src = text.replace(/\n$/, '') + '\n';
          return `<pre class="ip-mermaid"><code>${escaped ? src : escapeForHtml(src)}</code></pre>\n`;
        }
        const wrap = /(?:^|\s)wrap(?:\s|$)/.test(lang || '');
        const body = text.replace(/\n$/, '') + '\n';
        const html = escaped ? body : highlightCode(body, name);
        const cls = [name ? `language-${name.replace(/[^\w+.-]/g, '')}` : '', resolveLanguage(name) && !escaped ? 'hljs' : '']
          .filter(Boolean).join(' ');
        const code = `<code${cls ? ` class="${cls}"` : ''}>${html}</code>`;
        // `start=N` in the info string (```python start=144) numbers the lines from N, for excerpts
        // whose prose cites line numbers. The gutter is its own column, so copying takes only the code.
        const start = Number(/(?:^|\s)start=(\d+)(?:\s|$)/.exec(lang || '')?.[1]);
        if (Number.isInteger(start) && start > 0) {
          // One block per line with its number drawn by CSS (`::before`), so a wrapped line (the PDF wraps)
          // keeps its number beside its first row, and copying takes only the code.
          const lines = splitHighlightedLines(html.replace(/\n$/, '')).map((l) => `<span class="ip-line">${l}</span>`).join('');
          return `<pre class="ip-numbered${wrap ? ' ip-wrap' : ''}" style="counter-reset: ip-line ${start - 1}"><code${cls ? ` class="${cls}"` : ''}>${lines}</code></pre>\n`;
        }
        return `<pre${wrap ? ' class="ip-wrap"' : ''}>${code}</pre>\n`;
      },
    },
  });
}
