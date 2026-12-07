import { useEffect, useRef } from 'react';
import { marked } from 'marked';

marked.setOptions({ gfm: true, breaks: false });

// `![x](https://elsewhere/pixel.png)` in a comment would make every reader's browser fetch it the
// moment the thread is drawn: in a shared session that is one person's text sending requests from
// everyone else's machine (the host's included). An image is drawn as a link to it instead; nothing
// is loaded until someone clicks.
// As marked writes a link's own address: percent-encoded, so no quote can end the attribute.
const safeHref = (href: string): string | null => {
  try {
    return /^https?:\/\//i.test(href) ? encodeURI(href).replace(/%25/g, '%') : null;
  } catch {
    return null;
  }
};
type Tok = { type: string; tokens?: Tok[]; inLink?: boolean };
const markImages = (tokens: Tok[] | undefined): void => {
  for (const t of tokens ?? []) {
    if (t.type === 'image') t.inLink = true;
    markImages(t.tokens);
  }
};
marked.use({
  // `[![thumb](a.png)](page)`: the picture is the label of a link that already goes somewhere. A
  // second link inside it would end the first one in the browser, and the click would go to the
  // picture instead of the page.
  walkTokens(token) {
    if (token.type === 'link') markImages((token as Tok).tokens);
  },
  renderer: {
    image(token: { href: string; text: string; inLink?: boolean }) {
      const { href, text } = token;
      // the source was escaped before parsing, so the label is text already
      const label = text || href || 'image';
      const to = token.inLink ? null : safeHref(href ?? '');
      return to ? `<a href="${to}">${label}</a>` : label;
    },
  },
});

// Definitions, stories, notes and proposals are text a person (or the agent) wrote, so
// they are escaped before rendering: a stray `<` in a definition must not be able to
// change the page. Same rule the plan viewer applies to comment notes.
const escapeHtmlText = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

function scrubLinks(root: HTMLElement): void {
  root.querySelectorAll('a[href]').forEach((a) => {
    const href = a.getAttribute('href') ?? '';
    if (/^\s*(javascript|data|vbscript):/i.test(href)) a.removeAttribute('href');
    else {
      a.setAttribute('target', '_blank');
      a.setAttribute('rel', 'noopener noreferrer');
    }
  });
}

/** The HTML a note is drawn as: escaped, then Markdown. */
export const mdHtml = (source: string, inline = false): string =>
  inline ? (marked.parseInline(escapeHtmlText(source ?? '')) as string) : (marked.parse(escapeHtmlText(source ?? '')) as string);

export function Md({ source, inline = false }: { source: string; inline?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const html = mdHtml(source, inline);
  useEffect(() => {
    if (ref.current) scrubLinks(ref.current);
  }, [html]);
  return <div className="wb-md" ref={ref} dangerouslySetInnerHTML={{ __html: html }} />;
}
