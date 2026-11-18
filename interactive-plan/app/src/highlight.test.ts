import { describe, expect, it } from 'vitest';
import { marked } from 'marked';
import { configureMarked } from './markedSetup';
import { highlightCode, resolveLanguage } from './highlight';

configureMarked();

const plainText = (html: string) => html.replace(/<[^>]+>/g, '').replace(
  /&(amp|lt|gt|quot|#39|#x27);/g,
  (entity) => ({ '&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#39;': "'", '&#x27;': "'" })[entity]!,
);

describe('mixed assistant transcripts', () => {
  it('keeps prose plain while coloring Qwen tags and nested JSON arguments', () => {
    const src = 'I will update the table.\n<tool_call>\n<function=edit_table>\n<parameter=cells>\n'
      + '[{"row_id":"r1","value":"A & B","count":2,"ok":true}]\n'
      + '</parameter>\n</function>\n</tool_call>\nDone.';
    const html = highlightCode(src, 'assistant');
    expect(resolveLanguage('assistant')).toBe('assistant');
    expect(html).toMatch(/^I will update the table\.\n<span/);
    expect(html).toContain('<span class="hljs-name">function</span>');
    expect(html).toContain('<span class="hljs-title function_">edit_table</span>');
    expect(html).toContain('<span class="hljs-attr">cells</span>');
    expect(html).toContain('<span class="hljs-attr">&quot;row_id&quot;</span>');
    expect(html).toContain('<span class="hljs-string">&quot;A &amp; B&quot;</span>');
    expect(html).toContain('<span class="hljs-number">2</span>');
    expect(html).toContain('hljs-literal');
    expect(html).toMatch(/\nDone\.$/);
    expect(plainText(html)).toBe(src);
  });

  it('also highlights Hermes JSON call bodies, including multiple calls', () => {
    const src = '<tool_call>{"name":"read_table","arguments":{"axis":"row"}}</tool_call>\n'
      + '<tool_call>{"name":"retrieval","arguments":{"corpus_ids":[123]}}</tool_call>';
    const html = marked.parse('```assistant\n' + src + '\n```') as string;
    expect(html).toContain('<code class="language-assistant hljs">');
    expect(html).toContain('<span class="hljs-attr">&quot;axis&quot;</span>');
    expect(html).toContain('<span class="hljs-attr">&quot;corpus_ids&quot;</span>');
    expect(plainText(html).trimEnd()).toBe(src);
  });

  it('does not interpret tag-like JSON strings as structural tags or HTML', () => {
    const value = '</parameter><script>alert("x")</script><tool_call> &amp;';
    const src = '<tool_call><function=edit_table><parameter=cells>'
      + JSON.stringify([{ value, count: 2 }]) + '</parameter></function></tool_call>';
    const html = highlightCode(src, 'assistant');
    expect(html.match(/class="hljs-tag"/g)).toHaveLength(6);
    expect(html).toContain('<span class="hljs-attr">&quot;count&quot;</span>');
    expect(html).not.toContain('<script>');
    expect(html).toContain('&lt;script&gt;');
    expect(plainText(html)).toBe(src);
  });

  it('preserves incomplete calls, invalid JSON and ordinary text without repair', () => {
    for (const src of [
      '<tool_call><function=edit_table><parameter=cells>[{"value":"unfinished',
      '<tool_call>{"broken":,}</tool_call>',
      '<tool_call><function=edit_table><parameter=cells>{"x":"ends in a slash\\',
      '<think>Let me check.\n</think>\nPlain prose & <b>literal HTML</b>.',
    ]) expect(plainText(highlightCode(src, 'assistant'))).toBe(src);
  });

  it('an unclosed prose quote does not swallow a subsequent tool call', () => {
    const src = 'I will add "Annotation Method.\n<tool_call>{"name":"edit_table"}</tool_call>';
    const html = highlightCode(src, 'assistant');
    expect(html).toContain('<span class="hljs-name">tool_call</span>');
    expect(html).toContain('<span class="hljs-attr">&quot;name&quot;</span>');
    expect(plainText(html)).toBe(src);
  });
});

describe('code highlighting', () => {
  it('highlights a known language and keeps the language class the label reads', () => {
    const html = marked.parse('```python\ndef f(x):\n    return "a"  # note\n```') as string;
    expect(html).toContain('<code class="language-python hljs">');
    expect(html).toContain('<span class="hljs-keyword">def</span>');
    expect(html).toContain('<span class="hljs-string">&quot;a&quot;</span>');
    expect(html).toContain('<span class="hljs-comment"># note</span>');
  });

  it('resolves the fence names people write', () => {
    expect(resolveLanguage('sh')).toBe('bash');
    expect(resolveLanguage('yml')).toBe('yaml');
    expect(resolveLanguage('tsx')).toBe('typescript');
    expect(resolveLanguage('jsonl')).toBe('json');
    expect(resolveLanguage('py title=x.py')).toBe('python');
    expect(resolveLanguage('PYTHON')).toBe('python');
  });

  it('leaves plain text, unknown languages, and unlabeled blocks unhighlighted but escaped', () => {
    for (const fence of ['```text', '```', '```klingon']) {
      const html = marked.parse(`${fence}\n<b>x</b> & y\n\`\`\``) as string;
      expect(html).not.toContain('hljs');
      expect(html).toContain('&lt;b&gt;x&lt;/b&gt; &amp; y');
    }
    expect(marked.parse('```klingon\nq\n```') as string).toContain('class="language-klingon"');
  });

  it('never lets code inject markup', () => {
    const out = highlightCode('x = "</code><script>alert(1)</script>"\n', 'python');
    expect(out).not.toContain('<script>');
    expect(out).toContain('&lt;script&gt;');
  });

  it('keeps the text: stripping the spans gives back the code', () => {
    const src = 'cmd=(python -m verl.trainer.main_ppo "$@")  # run\nif [ -n "$X" ]; then echo ok; fi\n';
    const plain = highlightCode(src, 'bash').replace(/<[^>]+>/g, '')
      .replace(/&quot;/g, '"').replace(/&#x27;|&#39;/g, "'").replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
    expect(plain).toBe(src);
  });

  it('numbers the lines of a start=N excerpt, one element per line', () => {
    const html = marked.parse('```python start=144\na = 1\nb = 2\n```') as string;
    expect(html).toContain('<pre class="ip-numbered" style="counter-reset: ip-line 143"><code class="language-python hljs">');
    expect((html.match(/class="ip-line"/g) ?? []).length).toBe(2);
    expect(marked.parse('```python\na = 1\n```') as string).not.toContain('ip-line');
  });

  it('keeps every line well-formed when a token spans lines', () => {
    const html = marked.parse('```python start=1\nx = """one\ntwo"""\ny = 3\n```') as string;
    const lines = [...html.matchAll(/<span class="ip-line">(.*?)<\/span>(?=<span class="ip-line">|<\/code>)/g)].map((m) => m[1]);
    expect(lines).toHaveLength(3);
    for (const line of lines) expect((line.match(/<span/g) ?? []).length).toBe((line.match(/<\/span>/g) ?? []).length);
    expect(lines[1]).toContain('hljs-string');
  });
});
