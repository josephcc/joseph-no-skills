#!/usr/bin/env python3
"""A stand-in for `claude -p ... --output-format stream-json` in the orchestrator's tests.

It acts on the worktree it runs in the way a session would (writes files, commits, resolves merges),
and plays the scripted trouble the fake run needs, keyed by WORKFLOW_STEP and WORKFLOW_ROLE:
  B   its first work turn hits the usage limit; its checks need b.ok, which only its fix writes
  C   its first triage makes a P1 fix that isn't trivial; its second leaves a P0 open
  F   its first work turn sleeps (WORKFLOW_FAKE_SLEEP seconds, default 60), so a test can kill the
      orchestrator mid-session, stop it, or time the session out
  G   a spike that waits on you; its finish turn writes your note into the report
  H   its fixes can't make the checks pass unless WORKFLOW_FAKE_STATE/H-fixable exists
  J   its checks need j.ok, which only a session on Fable writes
  P   waits for you before it starts (gate = "before"); its work turn writes the note it was given to p.txt
  Q   its first work turn reports an open choice; told the answer, it writes it to q.txt
  choose  Fable on an open choice: it needs --permission-mode plan; it leaves the choice to you if
          WORKFLOW_FAKE_STATE/choice-open exists, and otherwise picks the second option
  X   its work turn fails on any model but Fable
  meet-D  the merge session gets stuck unless it's on Fable
  fix-*   a follow-up fixes the P0s an audit left open, and marks them fixed in docs/known-issues.md
  audit   a Claude session auditing in Codex's place: it needs --permission-mode plan; it writes a stray
          file if WORKFLOW_FAKE_STATE/claude-audit-writes exists
WORKFLOW_FAKE_WORK=DIR: a work turn copies DIR/<STEP>/ into the worktree, when it exists, in place of
<STEP>.txt, so a step's own checks can run on real code (a rehearsal of a real round on the fakes).
WORKFLOW_FAKE_HANG=STEP:ROLE makes that step's first turn in that role hang, so a test can kill the run there.
Results carry usage and a cost, as the real CLI's do, and every call reads Claude's five-hour and
weekly windows, a little fuller each time.
`auth status --json` says the login is claude.ai; WORKFLOW_FAKE_AUTH=api_key or none says otherwise.
WORKFLOW_FAKE_INIT_KEY=1 makes the sessions start on an API key though the login is claude.ai.
WORKFLOW_FAKE_OVERAGE=1 makes every turn report that it went on to extra usage.
Like the real CLI, it refuses a --session-id it has seen and a --resume it hasn't.
Every call is logged to WORKFLOW_FAKE_STATE/calls.jsonl.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

STATE = Path(os.environ['WORKFLOW_FAKE_STATE'])
STEP = os.environ.get('WORKFLOW_STEP', '?')
ROLE = os.environ.get('WORKFLOW_ROLE', '?')
CWD = Path.cwd()
AUTH = os.environ.get('WORKFLOW_FAKE_AUTH', 'claude.ai')

if sys.argv[1:3] == ['auth', 'status']:  # as Claude Code 2.1.340 answers it
    print(json.dumps({'loggedIn': AUTH != 'none', 'authMethod': None if AUTH == 'none' else AUTH,
                      'apiProvider': 'firstParty', 'subscriptionType': 'max' if AUTH == 'claude.ai' else None,
                      'apiKeySource': 'ANTHROPIC_API_KEY' if AUTH == 'api_key' else None}))
    sys.exit(0)


def arg(name):
    a = sys.argv
    return a[a.index(name) + 1] if name in a else None


def emit(obj):
    print(json.dumps(obj), flush=True)


def git(*args):
    return subprocess.run(['git', *args], cwd=CWD, capture_output=True, text=True, check=True).stdout


def write(rel, text, append=False):
    p = CWD / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, 'a' if append else 'w') as f:
        f.write(text)


def commit(msg):
    git('add', '-A')
    if git('status', '--porcelain').strip():
        git('commit', '-q', '-m', msg)


def count(name):
    p = STATE / f'count-{name}'
    n = int(p.read_text()) + 1 if p.exists() else 1
    p.write_text(str(n))
    return n


USAGE = {'input_tokens': 1200, 'output_tokens': 300, 'cache_read_input_tokens': 5000,
         'cache_creation_input_tokens': 800}


def finish(structured, text='ok'):
    """The turn's result, as Claude Code 2.1.350 reports it: total_cost_usd and modelUsage are the session's
    running totals, model_usage_since_last_result is the turn's own (left out on Fable's turns, so the engine's
    fallback is tested too). A resumed session may first repeat its running total with no new usage."""
    cost_file = sessions / f'{session}.cost'
    before = float(cost_file.read_text()) if cost_file.exists() else 0.0
    turn = 0.5 if FABLE else 0.25
    if resume and before:
        emit({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': '', 'session_id': session,
              'usage': {k: 0 for k in USAGE}, 'total_cost_usd': before,
              'modelUsage': {MODEL: {'costUSD': before}}})
    total = round(before + turn, 6)
    cost_file.write_text(str(total))
    own = {'inputTokens': USAGE['input_tokens'], 'outputTokens': USAGE['output_tokens'],
           'cacheReadInputTokens': USAGE['cache_read_input_tokens'],
           'cacheCreationInputTokens': USAGE['cache_creation_input_tokens'], 'costUSD': turn}
    result = {'type': 'result', 'subtype': 'success', 'is_error': False, 'result': text,
              'structured_output': structured, 'session_id': session, 'usage': USAGE, 'total_cost_usd': total,
              'modelUsage': {MODEL: dict(own, costUSD=total)}, 'duration_ms': 1000}
    if not FABLE:
        result['model_usage_since_last_result'] = {MODEL: own}
    emit(result)
    sys.exit(0)


MODEL = arg('--model') or ''
FABLE = 'fable' in MODEL
resume = arg('--resume')
session = resume or arg('--session-id')
prompt = sys.stdin.read()
sessions = STATE / 'sessions'
sessions.mkdir(parents=True, exist_ok=True)
with open(STATE / 'calls.jsonl', 'a') as f:
    f.write(json.dumps({'step': STEP, 'role': ROLE, 'session': session, 'resume': bool(resume),
                        'effort': arg('--effort'), 'model': arg('--model'), 'mode': arg('--permission-mode'),
                        'strict_mcp': '--strict-mcp-config' in sys.argv, 'schema': bool(arg('--json-schema')),
                        'cwd': str(CWD), 'pid': os.getpid(), 'run': os.getppid(), 'prompt': prompt[:4000],
                        't': time.time()}) + '\n')

if resume and not (sessions / resume).exists():  # as Claude Code 2.1.340 does it
    print(f'No conversation found with session ID: {resume}', file=sys.stderr)
    emit({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True, 'session_id': resume,
          'errors': [f'No conversation found with session ID: {resume}']})
    sys.exit(1)
if not resume:
    if (sessions / session).exists():
        print(f'Error: Session ID {session} is already in use.', file=sys.stderr)
        sys.exit(1)
    (sessions / session).write_text(STEP)

emit({'type': 'system', 'subtype': 'init', 'session_id': session, 'cwd': str(CWD), 'tools': ['Bash'],
      'permissionMode': arg('--permission-mode'),
      'apiKeySource': 'ANTHROPIC_API_KEY' if AUTH == 'api_key' or os.environ.get('WORKFLOW_FAKE_INIT_KEY') else 'none'})


def window_resets():
    """One five-hour window for the whole test, an hour from its first call."""
    p = STATE / 'window-resets'
    try:
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(int(time.time()) + 3600).encode())
        os.close(fd)
    except FileExistsError:
        pass
    for _ in range(100):
        if text := p.read_text().strip():
            return int(text)
        time.sleep(0.01)
    raise SystemExit('no window')


def window_calls():
    """Calls so far, from every fake at once: each appends a byte, which needs no lock."""
    fd = os.open(STATE / 'window-calls', os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    try:
        os.write(fd, b'.')
        return os.fstat(fd).st_size
    finally:
        os.close(fd)


R, used = window_resets(), window_calls()
emit({'type': 'rate_limit_event', 'written_at': time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime()),
      'rate_limit_info': {'status': 'allowed', 'resetsAt': R, 'rateLimitType': 'five_hour',
                          'isUsingOverage': bool(os.environ.get('WORKFLOW_FAKE_OVERAGE')),
                          'usageScopes': {'others': {'264d05e766ec': {'utilization': 0.01, 'resets_at': R + 3 * 86400,
                                                                      'at_limit': False}}},
                          'unifiedWindows': {
          'five_hour': {'utilization': round(min(0.99, 0.1 + 0.01 * used), 2), 'resetsAt': R, 'status': 'allowed'},
          'seven_day': {'utilization': round(0.4 + 0.001 * used, 3), 'resetsAt': R + 3 * 86400, 'status': 'allowed'}}}})
n = count(f'{STEP}-{ROLE}')
if os.environ.get('WORKFLOW_FAKE_HANG') == f'{STEP}:{ROLE}' and not resume and n == 1:  # e.g. C:triage
    (STATE / f'hang-{STEP}-{ROLE}').write_text(str(os.getpid()))
    time.sleep(60)

if ROLE == 'work' and STEP == 'X' and not FABLE:
    emit({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True,
          'errors': ['API Error: 529 overloaded'], 'session_id': session})
    sys.exit(1)

if ROLE == 'work':
    if STEP == 'B' and n == 1:
        emit({'type': 'rate_limit_event', 'rate_limit_info': {'status': 'rejected', 'resetsAt': time.time() + 1.5,
                                                              'rateLimitType': 'five_hour'}})
        emit({'type': 'result', 'subtype': 'success', 'is_error': True,
              'result': 'Claude AI usage limit reached', 'session_id': session})
        sys.exit(1)
    if STEP == 'Q' and 'Your open choice is decided' not in prompt:
        write('Q-part.txt', 'the part that does not depend on the choice\n')
        commit('Q: what does not depend on the choice')
        finish({'status': 'choice', 'summary': 'stopped at an open choice', 'open_choice': {
            'question': 'Should exports be on by default?',
            'options': [{'name': 'On', 'cost': 'every user pays for the export'},
                        {'name': 'Off', 'cost': 'users must find the setting'}],
            'leaning': 'Off', 'why_open': 'the plan says nothing about defaults'}})
    if STEP == 'Q':
        write('q.txt', re.search(r'The answer: (.*)', prompt).group(1) + '\n')
    if STEP == 'P':
        write('p.txt', (re.search(r'A note from the user: (.*)', prompt) or [None, '(none)'])[1] + '\n')
    if STEP == 'F' and not resume:
        (STATE / 'F-sleeping').write_text(str(os.getpid()))
        time.sleep(float(os.environ.get('WORKFLOW_FAKE_SLEEP', 60)))
    work = Path(os.environ['WORKFLOW_FAKE_WORK']) / STEP if os.environ.get('WORKFLOW_FAKE_WORK') else None
    if work and work.is_dir():
        shutil.copytree(work, CWD, dirs_exist_ok=True)
    else:
        write(f'{STEP}.txt', f'{STEP} was here\n')
    if STEP in ('B', 'C'):
        write('shared.txt', f'line from {STEP}\n')
    if STEP == 'G':
        write('docs/steps/G-instructions.md', 'Run the harness and sign in.\n')
        write('docs/spikes/G.md', 'Results: pending the user\'s run.\n')
    if not (CWD / f'docs/steps/{STEP}.md').exists():
        write(f'docs/steps/{STEP}.md', f'# {STEP}\n\nWhat {STEP} built.\n')
    commit(f'{STEP}: the work')
    if STEP == 'A':
        write('A-extra.txt', 'left uncommitted on purpose\n')
    finish({'status': 'done', 'summary': f'{STEP} built', 'handoff': f'docs/steps/{STEP}.md',
            'overturns': ['D33'] if STEP == 'G' else [],
            'needs_you': {'A': ['Nothing.'], 'E': ['Try the target by hand before the next round.']}.get(STEP, [])})

if ROLE in ('fix', 'rescue', 'escalate'):
    if STEP == 'B':
        write('b.ok', 'fixed\n')
    if STEP == 'H' and (STATE / 'H-fixable').exists():
        write('never.ok', 'fixed at last\n')
    if STEP == 'J' and FABLE:
        write('j.ok', 'fixed by Fable\n')
    commit(f'{STEP}: {ROLE}')
    if ROLE == 'rescue':
        finish({'status': 'done', 'summary': 'took over'})
    finish({'status': 'fixed', 'summary': 'fixed'})

if ROLE == 'finish':
    note = re.search(r'Their note:\n\n(.*?)\n\nFinish', prompt, re.S).group(1)
    if (CWD / f'docs/spikes/{STEP}.md').exists():  # a spike: the user's results go in its report
        write(f'docs/spikes/{STEP}.md', f'Results: {note}\n')
    else:  # a step that waited on the user: their note goes in its handoff note
        write(f'docs/steps/{STEP}.md', f'\nThe user tried it: {note}\n', append=True)
    commit(f'{STEP}: results from the user')
    finish({'status': 'done', 'summary': 'finished with the user\'s results'})

if ROLE == 'choose':  # Fable on an open choice: it only reads
    if arg('--permission-mode') != 'plan' or not FABLE:
        emit({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True, 'session_id': session,
              'errors': ['fake: a choice is decided by Fable, in plan mode']})
        sys.exit(1)
    if (STATE / 'choice-open').exists():
        finish({'decided': False, 'reasons': 'both are fair', 'still_open': 'whether users expect exports at once'})
    finish({'decided': True, 'answer': 'Off', 'reasons': 'the plan keeps every new feature behind a setting'})

if ROLE == 'audit':  # in Codex's place: read-only, so it refuses any other mode
    if arg('--permission-mode') != 'plan':
        emit({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True, 'session_id': session,
              'errors': ['fake: an audit runs in plan mode']})
        sys.exit(1)
    if (STATE / 'claude-audit-writes').exists():  # as if plan mode had let it write
        write('stray.txt', 'written during an audit\n')
    finish({'report': 'No significant issues found. Checked the diff, as Claude.\n\nVERDICT: fine\n'
                      'ISSUES: P0:0 P1:0 P2:0 P3:0\n'})

if ROLE == 'triage':
    report = Path(re.search(r'report is at (\S+?); read it there', prompt).group(1)).read_text()
    record = re.search(r'Write the record to (\S+?), adding', prompt).group(1)
    write(record, f'## Codex audit\n\n{report.splitlines()[-2]}\n', append=True)
    nontrivial, open_p0 = False, []
    if '[P1]' in report:
        write(f'fix-{STEP}.txt', 'the P1 fix\n')
        nontrivial = True
    elif STEP == 'C':
        open_p0 = ['C: a P0 left open on purpose by the fake']
    commit(f'{STEP}: triage')
    finish({'summary': 'triaged', 'findings': [], 'nontrivial_p0_p1_fix': nontrivial, 'open_p0': open_p0})

if ROLE == 'followup':
    write(f'p0-fixed-{STEP}.txt', 'fixed\n')
    write('docs/known-issues.md', f'- fixed by {STEP}\n', append=True)
    commit(f'{STEP}: fix the open P0s')
    finish({'status': 'fixed', 'summary': 'fixed the P0'})

if ROLE == 'merge' and STEP == 'meet-D' and not FABLE:
    finish({'status': 'stuck', 'summary': 'could not tell which side to keep'})

if ROLE == 'merge':
    for name in git('diff', '--name-only', '--diff-filter=U').split():
        text = (CWD / name).read_text()
        keep = [l for l in text.splitlines() if not re.match(r'^(<<<<<<<|=======|>>>>>>>)', l)]
        (CWD / name).write_text('\n'.join(keep) + '\n')
        git('add', name)
    git('commit', '-q', '--no-edit')
    finish({'status': 'resolved', 'summary': 'kept both sides', 'changed_code': True})

emit({'type': 'result', 'subtype': 'error_during_execution', 'is_error': True, 'result': f'fake: no script for {ROLE}',
      'session_id': session})
sys.exit(1)
