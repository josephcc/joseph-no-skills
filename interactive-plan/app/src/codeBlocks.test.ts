import { readFileSync } from 'node:fs';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { marked, type Tokens } from 'marked';
import { describe, expect, it } from 'vitest';
import { Markdown } from './markdown';
import { parsePlan } from './parser';
import { planToPrintHtml } from './print';

// The documented examples double as fixtures: both rendering entry points must
// retain the source, including tag-shaped data, escapes, and incomplete output.
const fixture = readFileSync(new URL('../../examples/code-blocks.plan.md', import.meta.url), 'utf8');
const sourceBlocks = marked.lexer(fixture).filter((t): t is Tokens.Code => t.type === 'code');
const entities: Record<string, string> = {
  '&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#39;': "'", '&#x27;': "'",
};
const text = (html: string) => html.replace(/<[^>]*>/g, '')
  .replace(/&(amp|lt|gt|quot|#39|#x27);/g, (e) => entities[e]);
const renderers = {
  viewer: (md: string) => parsePlan(md).blocks.map((b) => b.type === 'markdown'
    ? renderToStaticMarkup(createElement(Markdown, { source: b.text })) : '').join('\n'),
  pdf: planToPrintHtml,
};

describe.each(Object.entries(renderers))('%s code-block rendering', (_name, render) => {
  it('renders every documented block without changing its source text', () => {
    const html = render(fixture);
    const blocks = [...html.matchAll(/<pre\b[^>]*><code\b[^>]*>(.*?)<\/code><\/pre>/gs)];
    expect(blocks).toHaveLength(sourceBlocks.length);
    blocks.forEach((block, i) => {
      const lines = [...block[1].matchAll(/<span class="ip-line">(.*?)<\/span>(?=<span class="ip-line">|$)/gs)];
      const contents = lines.length ? lines.map((l) => text(l[1])).join('\n') + '\n' : text(block[1]);
      expect(contents).toBe(sourceBlocks[i].text.replace(/\n$/, '') + '\n');
    });
    // This tag is data in an argument, not an annotation in the plan.
    expect(html).not.toContain('data-comment="demo"');
  });

  it('uses XML and JSON token colors for both call styles, while prose stays plain', () => {
    const html = render(fixture);
    const blocks = [...html.matchAll(/<code class="language-assistant hljs">(.*?)<\/code>/gs)];
    expect(blocks).toHaveLength(3);
    const qwen = blocks[0][1], hermes = blocks[1][1];
    expect(qwen).toContain('<span class="hljs-name">function</span>');
    expect(qwen).toContain('<span class="hljs-attr">&quot;row_id&quot;</span>');
    expect(hermes).toContain('<span class="hljs-name">tool_call</span>');
    expect(hermes).toContain('<span class="hljs-attr">&quot;arguments&quot;</span>');
    expect(hermes).toMatch(/^I will read the first row\.\n/);
    expect(hermes).toContain('hljs-number');
    expect(hermes).toContain('hljs-literal');
  });

  it('retains line numbers as presentation, with balanced tokens across source lines', () => {
    const html = render(fixture);
    expect(html).toContain('counter-reset: ip-line 9');
    const lines = [...html.matchAll(/<span class="ip-line">(.*?)<\/span>(?=<span class="ip-line">|<\/code>)/gs)];
    expect(lines).toHaveLength(sourceBlocks[0].text.split('\n').length);
    for (const line of lines) {
      expect(line[1].match(/<span\b/g)?.length ?? 0).toBe(line[1].match(/<\/span>/g)?.length ?? 0);
    }
  });

  it.each(['json wrap', 'jsonl wrap', 'json start=42 wrap'])('preserves highlighted JSON with %s', (info) => {
    const body = '{"result":"' + 'A long value & literal <tag>. '.repeat(40) + '"}';
    const html = render('```' + info + '\n' + body + '\n```');
    expect(html).toMatch(/<pre class="[^"]*ip-wrap/);
    expect(html).toContain('<span class="hljs-attr">&quot;result&quot;</span>');
    const code = /<code[^>]*>(.*?)<\/code>/s.exec(html)![1];
    expect(text(code).replace(/\n$/, '')).toBe(body);
    if (info.includes('start=')) expect(html).toContain('counter-reset: ip-line 41');
  });
});
