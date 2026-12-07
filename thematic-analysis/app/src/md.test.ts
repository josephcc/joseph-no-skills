import { describe, expect, it } from 'vitest';
import { mdHtml } from './md';

describe('a picture in a note', () => {
  it('is a link to it, never something the reader\'s browser fetches by itself', () => {
    const html = mdHtml('compare ![the screen](https://elsewhere.example/pixel.png?who=reader) with mine');
    expect(html).not.toMatch(/<img/i);
    expect(html).toContain('<a href="https://elsewhere.example/pixel.png?who=reader">the screen</a>');
  });
  it('with an address that is not http(s) is its label only', () => {
    expect(mdHtml('![x](javascript:alert(1))', true)).not.toMatch(/<a |<img|javascript:/i);
    expect(mdHtml('![shot](frames/00-00-10.jpg)', true)).toBe('shot');
  });
  it('cannot end its own attribute', () => {
    const html = mdHtml('![x](https://a.example/"onmouseover="alert(1))', true);
    expect(html).not.toMatch(/"onmouseover=/);
    expect(html).not.toMatch(/<img/i);
  });
  it('inside a link is that link\'s label, and the link keeps its own address', () => {
    const html = mdHtml('[![thumb](https://a.example/t.png)](https://b.example/page)', true);
    expect(html).toBe('<a href="https://b.example/page">thumb</a>');
    const deep = mdHtml('[**![thumb](https://a.example/t.png)** more](https://b.example/page)', true);
    expect(deep.match(/<a /g)).toHaveLength(1);
    expect(deep).toContain('href="https://b.example/page"');
  });
  it('leaves ordinary Markdown and escaped text as they were', () => {
    expect(mdHtml('a **bold** <b>claim</b>', true)).toBe('a <strong>bold</strong> &lt;b&gt;claim&lt;/b&gt;');
    expect(mdHtml('[a link](https://b.example/page)', true)).toBe('<a href="https://b.example/page">a link</a>');
  });
});
