import hljs from 'highlight.js/lib/core';
import bash from 'highlight.js/lib/languages/bash';
import cpp from 'highlight.js/lib/languages/cpp';
import css from 'highlight.js/lib/languages/css';
import diff from 'highlight.js/lib/languages/diff';
import dockerfile from 'highlight.js/lib/languages/dockerfile';
import go from 'highlight.js/lib/languages/go';
import ini from 'highlight.js/lib/languages/ini';
import java from 'highlight.js/lib/languages/java';
import javascript from 'highlight.js/lib/languages/javascript';
import json from 'highlight.js/lib/languages/json';
import latex from 'highlight.js/lib/languages/latex';
import makefile from 'highlight.js/lib/languages/makefile';
import markdown from 'highlight.js/lib/languages/markdown';
import python from 'highlight.js/lib/languages/python';
import r from 'highlight.js/lib/languages/r';
import rust from 'highlight.js/lib/languages/rust';
import shell from 'highlight.js/lib/languages/shell';
import sql from 'highlight.js/lib/languages/sql';
import typescript from 'highlight.js/lib/languages/typescript';
import xml from 'highlight.js/lib/languages/xml';
import yaml from 'highlight.js/lib/languages/yaml';

// Syntax highlighting for fenced code blocks, shared by the viewer and the PDF renderer
// (both go through `configureMarked`). The languages plans actually quote, registered
// individually so the bundle doesn't carry all ~190 of highlight.js's grammars.
const LANGUAGES = {
  bash, cpp, css, diff, dockerfile, go, ini, java, javascript, json, latex, makefile, markdown,
  python, r, rust, shell, sql, typescript, xml, yaml,
};
// Fence names people write that highlight.js doesn't know by that name.
const ALIASES: Record<string, string> = {
  sh: 'bash', zsh: 'bash', console: 'shell', py: 'python', ipython: 'python', yml: 'yaml',
  jsonl: 'json', jsonc: 'json', js: 'javascript', jsx: 'javascript', mjs: 'javascript',
  ts: 'typescript', tsx: 'typescript', html: 'xml', svg: 'xml', jinja: 'xml', toml: 'ini',
  md: 'markdown', tex: 'latex', 'c++': 'cpp', c: 'cpp', h: 'cpp',
};
// Fences that mean "plain text": never highlighted, never auto-detected.
const PLAIN = new Set(['', 'text', 'txt', 'plain', 'plaintext', 'output', 'log']);

let registered = false;
function register(): void {
  if (registered) return;
  registered = true;
  for (const [name, lang] of Object.entries(LANGUAGES)) hljs.registerLanguage(name, lang);
}

const ESCAPES: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const escape = (s: string) => s.replace(/[&<>"']/g, (c) => ESCAPES[c]);

/** The supported language for a fence's info string (`python`, `py title=x`), or null. */
export function resolveLanguage(info: string | undefined): string | null {
  register();
  const name = (info ?? '').trim().split(/\s+/)[0].toLowerCase();
  if (PLAIN.has(name)) return null;
  const lang = ALIASES[name] ?? name;
  return lang === 'assistant' || hljs.getLanguage(lang) ? lang : null;
}

/** Assistant transcripts mix prose with XML-like tool markup and JSON arguments.
 *  Qwen's `<function=name>` / `<parameter=name>` tags are not standard XML. Scan
 *  those delimiters explicitly, then let the JSON grammar color their contents.
 *  Quoted strings are skipped by the scanner so tag-shaped values stay strings.
 *  This is presentation only: malformed calls remain visible, never repaired. */
function highlightAssistant(text: string): string {
  const tokens = /"(?:\\[\s\S]|[^"\\])*(?:"|$)|<\/?(?:tool_call|tool_response|think|tools)>|<(?:function|parameter)=[A-Za-z_][\w.:-]*>|<\/(?:function|parameter)>/g;
  const jsonBodies = new Set(['tool_call', 'tool_response', 'tools', 'parameter']);
  const stack: string[] = [];
  let html = '', cursor = 0;
  const body = (s: string) => jsonBodies.has(stack[stack.length - 1])
    ? hljs.highlight(s, { language: 'json', ignoreIllegals: true }).value
    : escape(s);
  let match: RegExpExecArray | null;
  while ((match = tokens.exec(text))) {
    const token = match[0];
    if (token.startsWith('"')) {
      // A quote in ordinary prose must not hide a later call's opening tag.
      if (!jsonBodies.has(stack[stack.length - 1])) tokens.lastIndex = match.index + 1;
      continue;
    }
    html += body(text.slice(cursor, match.index));
    const [, closing, name, value] = /^<(\/?)(\w+)(?:=([\w.:-]+))?>$/.exec(token)!;
    const valueClass = name === 'function' ? 'hljs-title function_' : 'hljs-attr';
    html += `<span class="hljs-tag">&lt;${closing}<span class="hljs-name">${name}</span>`
      + (value ? `=<span class="${valueClass}">${escape(value)}</span>` : '') + '&gt;</span>';
    if (closing) {
      const i = stack.lastIndexOf(name);
      if (i >= 0) stack.length = i;
    } else {
      stack.push(name);
    }
    cursor = match.index + token.length;
  }
  return html + body(text.slice(cursor));
}

/** Highlighted HTML for a code block's text: escaped token spans for a known language,
 *  plain escaped text otherwise. A block with no language stays plain: auto-detection
 *  guesses wrong on short blocks and on prose-like output, so it is never used. */
export function highlightCode(text: string, info: string | undefined): string {
  const lang = resolveLanguage(info);
  if (!lang) return escape(text);
  try {
    if (lang === 'assistant') return highlightAssistant(text);
    return hljs.highlight(text, { language: lang, ignoreIllegals: true }).value;
  } catch {
    return escape(text);
  }
}

/** Highlighted HTML split into one string per source line. highlight.js spans can cross newlines
 *  (a docstring, a multi-line string); each line closes the spans still open at its end and the
 *  next line reopens them, so every line is well-formed on its own. Only `<span ...>` and `</span>`
 *  occur in highlight.js output; everything else is escaped text. */
export function splitHighlightedLines(html: string): string[] {
  const lines: string[] = [];
  const open: string[] = [];
  let cur = '';
  const re = /<span[^>]*>|<\/span>|\n|[^<\n]+/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(html))) {
    const tok = m[0];
    if (tok === '\n') {
      lines.push(cur + '</span>'.repeat(open.length));
      cur = open.join('');
    } else if (tok.startsWith('<span')) {
      open.push(tok);
      cur += tok;
    } else if (tok === '</span>') {
      open.pop();
      cur += tok;
    } else {
      cur += tok;
    }
  }
  if (cur.replace(/<[^>]+>/g, '') !== '' || lines.length === 0) lines.push(cur + '</span>'.repeat(open.length));
  return lines;
}
