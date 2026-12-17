"""The review of a round (D13): its static report, its token audit, and every round in the repo side by side.

`workflow.py review` calls write_report(). The report is status.html with the round's data written into it,
so it opens from disk with no server: .workflow/<round>/report.html. With artifact=True it leaves out
everything that could be code, a file's contents, a path on this machine or a command: what is left is
step titles, what each session said it did, states, times and costs, fit to publish as a private artifact.
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import workflow as wf

NOTE_LIMIT = 20_000  # characters of a handoff note or audit record the local report carries


def git_show(repo: Path, ref: str, path: str) -> str | None:
    """A file as ref has it, or None."""
    p = subprocess.run(['git', 'show', f'{ref}:{path}'], cwd=repo, capture_output=True, text=True)
    if p.returncode != 0:
        return None
    text = p.stdout
    return text if len(text) <= NOTE_LIMIT else text[:NOTE_LIMIT] + '\n… (cut here; the rest is in the file)\n'


def load_state(records: Path) -> dict:
    try:
        return json.loads((records / 'state.json').read_text())
    except (OSError, ValueError):
        return {}


ENDINGS = {"time's up", 'over', 'stopped'}  # the run's last word, from summary()


def runs_from_events(path: Path) -> list[dict]:
    """A round's runs, from its event log: for rounds whose state kept only the last run (F-6). A run that
    started again before saying its last word was cut off: it ends at its last event."""
    runs, cur, last = [], None, None
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            e = json.loads(line)
            t = time.mktime(time.strptime(e['at'], '%Y-%m-%d %H:%M:%S'))
        except (ValueError, KeyError):
            continue
        if e.get('step') == 'run' and e.get('event', '').startswith('starting'):
            if cur:
                runs.append(dict(cur, ended=last, why='cut off: started again before it ended'))
            cur = {'started': t}
        elif cur and e.get('step') == 'run' and e.get('event') in ENDINGS:
            runs.append(dict(cur, ended=t, why=e['event']))
            cur = None
        last = t
    if cur:
        runs.append(dict(cur, ended=last, why='cut off'))
    return runs


def round_summary(repo: Path, name: str, graph: wf.Graph | None = None) -> dict:
    """One round's figures, as the table in the plan's §1.2 has them: from its state and its ledger."""
    records = repo / wf.RECORDS_DIR / name
    data = load_state(records)
    steps, meta = data.get('steps', {}), data.get('meta', {})
    ids = list(graph.steps) if graph else list(steps)
    runs = meta.get('runs') or runs_from_events(records / 'events.jsonl') or ([meta['run']] if meta.get('run') else [])
    now = time.time()
    ends = [r.get('ended') for r in runs if r.get('ended')]
    run_secs = sum(max(0.0, (r.get('ended') or now) - r['started']) for r in runs if r.get('started'))
    working, waits = 0.0, {}
    last_end = max(ends) if ends else now
    for k in ids:
        t = wf.step_time(steps.get(k, {}), last_end)
        if t:
            working += t['working']
            for w, v in t['waits'].items():
                waits[w] = waits.get(w, 0) + v
    ledger_path = records / 'usage.jsonl'
    has_ledger = ledger_path.exists()
    if has_ledger:
        t = wf.ledger_totals(wf.read_ledger(ledger_path))
        c, x = t['claude'], t['codex']
        claude_cost, turns = c['cost'], c['turns']
        billing = {k: round(v['cost'], 2) for k, v in c['by_billing'].items()}
        fable = sum(v['cost'] for m, v in c['by_model'].items() if 'fable' in m or 'mythos' in m)
        codex_calls, codex_tokens, codex_cost = x['calls'], x['tokens'], x['cost']
        codex_ok, quiet = x['by_outcome'].get('ok', 0), x['quiet_tries']
    else:  # a round from before the ledger: the page's totals, which count each resumed turn again (F-1)
        u = meta.get('usage', {})
        claude_cost = sum(m.get('cost', 0) for m in u.get('claude', {}).values())
        turns = sum(m.get('turns', 0) for m in u.get('claude', {}).values())
        billing, fable = {}, sum(m.get('cost', 0) for k, m in u.get('claude', {}).items() if 'fable' in k)
        cu = u.get('codex', {})
        codex_calls, codex_tokens, codex_cost = cu.get('calls', 0), cu.get('tokens', 0), cu.get('cost')
        codex_ok, quiet = codex_calls - cu.get('failed', 0), 0
    audits = {}
    for j in meta.get('audits', {}).values():
        audits[j['state']] = audits.get(j['state'], 0) + 1
    escalations = sum(len(st.get('escalations', [])) for st in steps.values()) + \
        sum(len(j.get('escalations', [])) for j in [*meta.get('audits', {}).values(), *meta.get('merges', {}).values(),
                                                    *meta.get('followups', {}).values()])
    return {
        'round': name, 'steps': len(ids), 'done': sum(1 for k in ids if steps.get(k, {}).get('state') in wf.FINISHED_OK),
        'runs': len(runs), 'first': min((r['started'] for r in runs if r.get('started')), default=None),
        'last': max(ends, default=None), 'run_secs': round(run_secs), 'working': round(working),
        'waits': {k: round(v) for k, v in waits.items()},
        'claude_turns': turns, 'claude_cost': round(claude_cost, 2), 'billing': billing, 'fable_cost': round(fable, 2),
        'codex_calls': codex_calls, 'codex_ok': codex_ok, 'codex_quiet': quiet, 'codex_tokens': codex_tokens,
        'codex_cost': None if codex_cost is None else round(codex_cost, 2),
        'audits': audits, 'audited_by_claude': sum(1 for j in meta.get('audits', {}).values()
                                                   if j.get('audit', {}).get('auditor') == 'Claude'),
        'open_p0': sum(len(j.get('audit', {}).get('open_p0') or []) for j in meta.get('audits', {}).values()),
        'escalations': escalations, 'ledger': has_ledger,
        'split': bool(meta.get('runs')),  # run by this engine, which splits step time into working and waiting (F-4)
    }


def rounds_table(repo: Path) -> list[dict]:
    """Every round in the repo with records, oldest first."""
    out = []
    graphs = wf.find_rounds(repo)
    names = set(graphs) | {p.name for p in (repo / wf.RECORDS_DIR).glob('*') if (p / 'state.json').exists()}
    for name in names:
        try:
            g = wf.load_graph(graphs[name], repo) if name in graphs else None
        except (wf.GraphError, ValueError, OSError):
            g = None
        if (repo / wf.RECORDS_DIR / name / 'state.json').exists():
            out.append(round_summary(repo, name, g))
    return sorted(out, key=lambda r: (r['first'] or float('inf'), r['round']))


def token_audit(orch: wf.Orchestrator) -> dict:
    """The ledger's totals, and checks that every figure the round shows agrees with it."""
    path = orch.dir / 'usage.jsonl'
    entries = wf.read_ledger(path) if path.exists() else []
    t = wf.ledger_totals(entries)
    c, x = t['claude'], t['codex']
    u = orch.meta.get('usage', {})
    checks = []
    if not entries:
        checks.append({'ok': False, 'text': 'There is no ledger: `ledger --rebuild` makes one from the transcripts.'})
    else:
        page = sum(m.get('cost', 0) for m in u.get('claude', {}).values())
        same = abs(page - c['cost']) < 0.01
        checks.append({'ok': same, 'text': f'Claude: the ledger\'s ${c["cost"]:,.2f} ' +
                       ('matches the status page.' if same else f'against the status page\'s ${page:,.2f}: the page '
                        'counted some turns again, or the ledger was rebuilt from transcripts.')})
        cu = u.get('codex', {})
        same = cu.get('calls', 0) == x['calls'] and cu.get('tokens', 0) == x['tokens']
        checks.append({'ok': same, 'text': f'Codex: {x["calls"]} call(s) and {x["tokens"]:,} tokens in the ledger' +
                       (', as on the status page.' if same else
                        f'; the status page has {cu.get("calls", 0)} and {cu.get("tokens", 0):,}.')})
        ok_without = sum(1 for e in entries if e.get('kind') == 'codex' and e.get('outcome') == 'ok' and 'total' not in e)
        if x['unpriced']:
            checks.append({'ok': False, 'text': f'{x["unpriced"]} Codex call(s) ran on a model without a price: '
                           'add it to codex_prices in config.toml.'})
        else:
            checks.append({'ok': True, 'text': f'Codex at OpenAI\'s list prices: ${x["cost"]:,.2f} (' +
                           ', '.join(f'{m} ${v["cost"]:,.2f}' for m, v in
                                     sorted(x['by_model'].items(), key=lambda kv: -kv[1]['cost'])) +
                           '). That is what the same tokens would cost on the API; a ChatGPT plan pays differently.'})
        checks.append({'ok': not ok_without, 'text': 'Every Codex call that finished has its tokens, from Codex\'s '
                       'own record of the session.' if not ok_without else
                       f'{ok_without} Codex call(s) finished without a token count: their session records are '
                       'missing from CODEX_HOME.'})
        free = sum(1 for e in entries if e.get('kind') == 'claude' and not e.get('cost') and
                   (e.get('input') or e.get('output')))
        checks.append({'ok': not free, 'text': 'Every Claude turn that used tokens has a cost.' if not free else
                       f'{free} Claude turn(s) used tokens but report no cost.'})
        api = c['by_billing'].get('api', {}).get('cost', 0)
        extra = c['by_billing'].get('extra', {}).get('cost', 0)
        claude = [e for e in entries if e.get('kind') == 'claude']
        turns = {}
        for e in claude:
            turns.setdefault((e.get('key'), e.get('session'), e.get('at')), set()).add(e.get('billing'))
        split = sum(1 for b in turns.values() if {'plan', 'extra'} <= b)
        checks.append({'ok': True, 'text': f'Billing: ${c["by_billing"].get("plan", {}).get("cost", 0):,.2f} on your '
                       f'plan, ${extra:,.2f} as extra usage, ${api:,.2f} on an API key. Each turn is billed by the '
                       'rate-limit events Claude sent while it ran' +
                       (f'; {split} turn(s) went on to extra usage partway and are split by the cost of their messages '
                        'on each side.' if split else '.')})
        cut = {(e.get('key'), e.get('session'), e.get('at')) for e in claude if e.get('cut_off')}
        if cut:
            est = sum(e['cost'] for e in claude if e.get('estimated'))
            fixed = sum(e['cost'] for e in claude if e.get('cut_off') and not e.get('estimated'))
            checks.append({'ok': True, 'text': f'{len(cut)} Claude turn(s) ended without their result (a stop, a crash '
                           f'or a kill): ${est:,.2f} of their spend is estimated from their messages at list price, '
                           f'and ${fixed:,.2f} more was booked to them when their sessions reported their totals. '
                           'A turn never resumed keeps its estimate, which counts too little output.'})
        lost = sum(e['cost'] for e in claude if e.get('unreported'))
        if lost:
            checks.append({'ok': False, 'text': f'${lost:,.2f} of Claude spend showed up only in a session\'s total, '
                           'with no turn on record to give it to; it is booked to the turn that reported it.'})
    return {'totals': t, 'checks': checks}


def calls_and_answers(orch: wf.Orchestrator, artifact: bool) -> list[dict]:
    """Every call Fable made (an escalation that resolved a turn, a merge or failing checks) and every answer
    you gave at a step that waited on you."""
    out = []
    for sid in orch.graph.steps:
        st = orch.steps[sid]
        for what in st.get('escalations', []):
            out.append({'key': sid, 'what': f'{orch.esc_model} resolved {what}'})
        if st.get('approved'):
            out.append({'key': sid, 'what': 'you approved it' + ('' if artifact or not st.get('note') else ':'),
                        'detail': '' if artifact else st.get('note', '')})
    for group in ('audits', 'merges', 'followups'):
        for key, j in orch.meta.get(group, {}).items():
            for what in j.get('escalations', []):
                out.append({'key': key, 'what': f'{orch.esc_model} resolved {what}'})
    for c in orch.meta.get('choices', []):  # open choices, once sessions report them (D17)
        out.append({'key': c.get('key', ''), 'what': c.get('what', ''), 'detail': '' if artifact else c.get('detail', '')})
    return out


def step_details(orch: wf.Orchestrator, snap: dict, artifact: bool) -> list[dict]:
    by_id = {s['id']: s for s in snap['steps']}
    audits = orch.meta.get('audits', {})
    out = []
    for s in sorted(orch.graph.steps.values(), key=lambda s: s.index):
        st, row, job = orch.steps[s.id], by_id[s.id], audits.get(s.id, {})
        a = job.get('audit', {})
        audit = ''
        if job:
            audit = {'done': 'audited', 'merging': 'audited', 'left': 'left unaudited', 'failed': 'audit stopped',
                     'queued': 'audit waiting', 'running': 'being audited'}.get(job['state'], job['state'])
            if a.get('calls'):
                audit += f' by {a.get("auditor") or "Codex"}, {a["calls"]} call(s)'
        d = {'id': s.id, 'title': s.title, 'lane': s.lane, 'kind': s.kind, 'state': row['state'],
             'summary': st.get('summary', ''), 'time': row['time'], 'cost': row['cost'], 'audit': audit,
             'escalations': row['escalations'], 'overturns': row['overturns'], 'open_p0': row['open_p0']}
        if not artifact:
            for key, kind, name in (('note', 'note', s.id), ('audit_record', 'audit', s.id)):
                rel = orch.doc(kind, name)
                d[key] = git_show(orch.repo, orch.branch, rel)
                f = orch.feature / rel
                d[key.split('_')[0] + '_file'] = str(f) if f.exists() else rel
            d['your_note'] = st.get('note', '')
        out.append(d)
    return out


def scrub(snap: dict) -> dict:
    """The snapshot with nothing that could be code, a file's contents, a path or a command."""
    snap = json.loads(json.dumps(snap))
    snap['events'], snap['needs_you'] = [], []
    for s in snap['steps']:
        s['reason'] = s['audit_reason'] = ''
        s['doing'] = []
    for j in snap['jobs']:
        j['reason'] = ''
    for f in snap['followups']:
        f['issues'], f['reason'] = [], ''
    run = snap['run']
    for k in ('pid', 'ports', 'engine', 'only', 'why'):
        run.pop(k, None)
    snap['claude'].pop('login', None)
    snap['claude'].pop('billing_stop', None)
    snap['claude']['busy'] = snap['codex']['busy'] = {}
    return snap


def report_data(orch: wf.Orchestrator, artifact: bool = False) -> dict:
    snap = wf.snapshot(orch.dir, orch.graph, orch.repo)
    tokens = token_audit(orch)
    t = tokens['totals']
    if t['claude']['turns'] or t['codex']['calls']:  # the tiles show the ledger's figures, which the audit checks
        snap['claude']['usage'] = {m: {k: v[k] for k in ('turns', 'cost', 'input', 'output', 'cache_read', 'cache_write')}
                                   for m, v in t['claude']['by_model'].items()}
        x = t['codex']
        snap['codex']['usage'] = {'calls': x['calls'], 'tokens': x['tokens'], 'cost': round(x['cost'], 4),
                                  'failed': x['calls'] - x['by_outcome'].get('ok', 0)}
    rounds = rounds_table(orch.repo)
    rep = {'steps': step_details(orch, snap, artifact), 'calls': calls_and_answers(orch, artifact),
           'tokens': tokens, 'rounds': rounds, 'this': next((r for r in rounds if r['round'] == orch.round), None)}
    return {'round': orch.round, 'artifact': artifact, 'snapshot': scrub(snap) if artifact else snap, 'report': rep}


def render(data: dict) -> str:
    """status.html with the data written in before its script: it renders that instead of asking a server."""
    page = (wf.SCRIPT_DIR / 'status.html').read_text()
    blob = json.dumps(data).replace('</', '<\\/')  # nothing in the data can end the script it sits in
    marker = '<script>\n'
    assert page.count(marker) == 1, 'status.html has one script'
    return page.replace(marker, f'<script>window.WORKFLOW_REPORT = {blob};</script>\n{marker}', 1)


def write_report(orch: wf.Orchestrator, artifact: bool = False) -> Path:
    path = orch.dir / ('report-artifact.html' if artifact else 'report.html')
    path.write_text(render(report_data(orch, artifact)))
    return path
