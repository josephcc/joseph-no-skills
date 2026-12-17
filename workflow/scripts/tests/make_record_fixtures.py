#!/usr/bin/env python3
"""Make tests/fixtures/records/ from a real round's records: the figures, with none of the text.

    python3 make_record_fixtures.py <round> <records dir> [<codex home>]

It keeps what the ledger and the report count, and nothing a session wrote or read:
  - state.json: each step's state and times, the audits' states and call counts, the page's usage totals;
  - events.jsonl: every event's time and step, and the run's own events (starting, over...), no details;
  - runs/*/claude-*.jsonl: the init line (session, model, key source); every rate-limit event, saying only whether
    it was extra usage; each message's id, model and token counts, once, where it began, with its final counts;
    and each result's usage and cost; none of the text;
  - runs/*/codex-*.log: the model, effort and session lines, then one canned line for how the call ended;
    a report file where the real call left one;
  - codex-home/sessions/: for each Codex session and the threads it started, the last token count.
It reads the records and CODEX_HOME and writes only under tests/fixtures/records/.
"""
import json
import os
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import workflow as o  # noqa: E402

OUT = HERE / 'fixtures' / 'records'
RESULT_KEYS = ('type', 'subtype', 'is_error', 'session_id', 'total_cost_usd', 'modelUsage',
               'model_usage_since_last_result', 'usage', 'duration_ms', 'written_at')
ENDED = {'credits': 'ERROR: Your workspace is out of credits.', 'limit': "ERROR: You've hit your usage limit.",
         'error': 'ERROR: the call failed (its words are not kept in the fixture).'}


def strip_state(src: Path, dest: Path):
    data = json.loads(src.read_text())
    steps = {k: {f: v[f] for f in ('state', 'started_at', 'finished_at', 'waits', 'merged') if f in v} |
             {'escalations': ['x'] * len(v.get('escalations', []))} for k, v in data.get('steps', {}).items()}
    meta = data.get('meta', {})
    audits = {k: {'state': j.get('state'), 'audit': {'calls': (j.get('audit') or {}).get('calls', 0),
                                                     'open_p0': ['x'] * len((j.get('audit') or {}).get('open_p0') or [])},
                  'escalations': ['x'] * len(j.get('escalations', []))} for k, j in meta.get('audits', {}).items()}
    keep = {'usage': meta.get('usage', {}), 'audits': audits,
            'run': {k: meta.get('run', {}).get(k) for k in ('started', 'ended', 'state')}}
    dest.write_text(json.dumps({'steps': steps, 'meta': keep}, indent=1))


def strip_events(src: Path, dest: Path):
    out = []
    for line in src.read_text().splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        run = e.get('step') == 'run' and (e.get('event', '').startswith('starting') or e.get('event') in
                                          ("time's up", 'over', 'stopped'))
        out.append(json.dumps({'at': e.get('at'), 'step': e.get('step') if run else 'x',
                               'event': e.get('event') if run else 'x', 'detail': ''}))
    dest.write_text('\n'.join(out) + '\n')


def strip_claude(src: Path, dest: Path):
    rows = []
    for line in src.read_text(errors='replace').splitlines():
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if isinstance(m, dict):
            rows.append(m)
    final = {}  # a message comes once per block, its usage growing: keep its last counts
    for m in rows:
        if m.get('type') == 'assistant' and isinstance((m.get('message') or {}).get('usage'), dict):
            final[m['message'].get('id')] = m['message']
    out, seen = [], set()
    for m in rows:
        kind = m.get('type')
        if kind == 'system' and m.get('subtype') == 'init':
            out.append({k: m.get(k) for k in ('type', 'subtype', 'session_id', 'model', 'apiKeySource')})
        elif kind == 'rate_limit_event':  # every one: each says how the messages since the last one ran
            out.append({'type': 'rate_limit_event',
                        'rate_limit_info': {'isUsingOverage': bool((m.get('rate_limit_info') or {}).get('isUsingOverage'))}})
        elif kind == 'assistant' and (mid := (m.get('message') or {}).get('id')) in final and mid not in seen:
            seen.add(mid)
            msg, u = final[mid], final[mid]['usage']
            usage = {k: u[k] for k in ('input_tokens', 'output_tokens', 'cache_read_input_tokens',
                                       'cache_creation_input_tokens') if k in u}
            if (u.get('cache_creation') or {}).get('ephemeral_1h_input_tokens'):
                usage['cache_creation'] = {'ephemeral_1h_input_tokens': u['cache_creation']['ephemeral_1h_input_tokens']}
            out.append({'type': 'assistant', 'message': {'id': mid, 'model': msg.get('model'), 'usage': usage}})
        elif kind == 'result':
            out.append({k: m[k] for k in RESULT_KEYS if k in m})
    dest.write_text(''.join(json.dumps(x) + '\n' for x in out))
    os.utime(dest, (src.stat().st_mtime, src.stat().st_mtime))


def strip_codex(src: Path, dest: Path, home: Path, threads: dict):
    text = src.read_text(errors='replace')
    sid = o.CODEX_SESSION_RE.search(text[:5000])
    model = re.search(r'^model:\s*(\S+)', text[:5000], re.M)
    effort = re.search(r'^reasoning effort:\s*(\S+)', text[:5000], re.M)
    report = src.with_name(f'{src.stem}-report.md')
    ok = report.exists() and bool(report.read_text(errors='replace').strip())
    last = o.codex_last_words(text)
    outcome = 'ok' if ok else 'credits' if o.CODEX_CREDITS_RE.search(last) else \
        'limit' if o.CODEX_LIMIT_RE.search(last) else 'error'
    lines = ['OpenAI Codex (a fixture: the header kept, the rest left out)', '--------']
    lines += [f'model: {model[1]}'] if model else []
    lines += [f'reasoning effort: {effort[1]}'] if effort else []
    lines += [f'session id: {sid[1]}'] if sid else []
    lines += ['--------', 'the audit ran' if ok else ENDED[outcome]]
    dest.write_text('\n'.join(lines) + '\n')
    os.utime(dest, (src.stat().st_mtime, src.stat().st_mtime))
    if ok:
        dest.with_name(f'{dest.stem}-report.md').write_text('VERDICT: (left out of the fixture)\n')
    if sid:
        copy_threads(sid[1], home, threads)
    return outcome


def copy_threads(session, home: Path, threads: dict):
    """The session's record and those of the threads it started, each cut to its last token count."""
    todo = [session]
    while todo:
        tid = todo.pop()
        if tid in threads:
            continue
        hits = sorted((home / 'sessions').glob(f'*/*/*/rollout-*-{tid}.jsonl'))
        if not hits:
            threads[tid] = None
            continue
        last, kids = None, []
        for line in hits[0].read_text(errors='replace').splitlines():
            if '"token_count"' not in line and '"thread_id"' not in line:
                continue
            try:
                pl = json.loads(line).get('payload') or {}
            except ValueError:
                continue
            if pl.get('type') == 'token_count' and (pl.get('info') or {}).get('total_token_usage'):
                if int(((pl['info'].get('last_token_usage') or {}).get('input_tokens')) or 0) > o.CODEX_LONG:
                    raise SystemExit(f'{hits[0]}: a request over {o.CODEX_LONG} input tokens; keep its line too')
                last = pl['info']['total_token_usage']
            if isinstance(pl.get('thread_id'), str):
                kids.append(pl['thread_id'])
        rel = hits[0].relative_to(home)
        threads[tid] = (rel.parent, last, sorted(set(kids) - {tid}))
        todo += kids


def main():
    name, records = sys.argv[1], Path(sys.argv[2])
    home = Path(sys.argv[3]) if len(sys.argv) > 3 else o.codex_home()
    dest = OUT / name
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    strip_state(records / 'state.json', dest / 'state.json')
    strip_events(records / 'events.jsonl', dest / 'events.jsonl')
    threads, outcomes = {}, {}
    for path in sorted(records.glob('runs/*/claude-*.jsonl')):
        (dest / 'runs' / path.parent.name).mkdir(parents=True, exist_ok=True)
        strip_claude(path, dest / 'runs' / path.parent.name / path.name)
    for path in sorted(records.glob('runs/*/codex-*.log')):
        if o.CODEX_FILE_RE.search(path.name):
            (dest / 'runs' / path.parent.name).mkdir(parents=True, exist_ok=True)
            out = strip_codex(path, dest / 'runs' / path.parent.name / path.name, home, threads)
            outcomes[out] = outcomes.get(out, 0) + 1
    for tid, found in threads.items():
        if not found:
            continue
        folder, last, kids = found
        p = OUT / 'codex-home' / folder / f'rollout-fixture-{tid}.jsonl'
        p.parent.mkdir(parents=True, exist_ok=True)
        lines = [{'type': 'event_msg', 'payload': {'type': 'item_completed', 'thread_id': k}} for k in kids]
        if last:
            lines.append({'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {'total_token_usage': last}}})
        p.write_text(''.join(json.dumps(x) + '\n' for x in lines))
    print(f'{name}: {sum(1 for _ in dest.glob("runs/*/claude-*.jsonl"))} Claude transcripts, Codex calls {outcomes}, '
          f'{sum(1 for v in threads.values() if v)} Codex threads found of {len(threads)}')


if __name__ == '__main__':
    main()
