import type { ApplyReport, Doc, State } from './types';

const review = new URLSearchParams(location.search).get('review') ?? '';

export const reviewDir = review;

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init);
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error((body as { error?: string }).error ?? `${r.status} ${r.statusText}`);
  return body as T;
}

const q = () => `review=${encodeURIComponent(review)}`;
const post = (body: object): RequestInit => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ review, ...body }),
});

export const getDoc = () => call<Doc>(`/api/doc?${q()}`);
export const getState = () => call<State>(`/api/state?${q()}`);
export const decide = (targets: string[], choice: string) => call<{ ok: true }>('/api/decide', post({ targets, choice }));
export const amend = (edit: string, text: string) => call<{ ok: true }>('/api/amend', post({ edit, text }));
export const comment = (group: string, text: string) => call<{ ok: true }>('/api/comment', post({ group, text }));
export const note = (group: string, text: string) => call<{ ok: true }>('/api/note', post({ group, text }));
export const applyAll = () => call<ApplyReport>('/api/apply', post({}));
export const openInEditor = (file: string, line: number) => call<{ ok: true }>('/api/open', post({ file, line }));
export const assetUrl = (p: string) => `/api/asset?${q()}&path=${encodeURIComponent(p)}`;

export function onChange(fn: (files: string[]) => void): () => void {
  const es = new EventSource(`/api/events?${q()}`);
  es.addEventListener('change', (ev) => {
    try {
      fn((JSON.parse((ev as MessageEvent).data) as { files: string[] }).files);
    } catch {
      fn([]);
    }
  });
  return () => es.close();
}
