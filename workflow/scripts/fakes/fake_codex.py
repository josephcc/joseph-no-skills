#!/usr/bin/env python3
"""A stand-in for `codex exec -s read-only ... review --output-last-message <path> -` in the tests.

Scripted by WORKFLOW_STEP: C's audit of its commits finds a P1 (the call on the fixes finds none); D's
first call hits the usage limit. While WORKFLOW_FAKE_STATE/codex-no-credits exists, every call fails as
out of credits.
It refuses to run unless the sandbox is read-only, and checks it changed nothing in the worktree.
Every call is logged to WORKFLOW_FAKE_STATE/codex.jsonl. Like Codex 0.174, it prints no token count; it
writes its record of the session to CODEX_HOME/sessions/, where the review's own thread has the tokens.
"""
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

STATE = Path(os.environ['WORKFLOW_FAKE_STATE'])
STEP = os.environ.get('WORKFLOW_STEP', '?')
a = sys.argv[1:]

if a[:1] != ['exec'] or '-s' not in a or a[a.index('-s') + 1] != 'read-only' or a.index('-s') > a.index('review'):
    print('fake codex: needs `exec -s read-only ... review`', file=sys.stderr)
    sys.exit(2)
out = Path(a[a.index('--output-last-message') + 1])
where = a[a.index('-C') + 1]
brief = sys.stdin.read()
status_before = subprocess.run(['git', 'status', '--porcelain'], cwd=where, capture_output=True, text=True).stdout

scope = brief.split('SCOPE — review exactly these changes:\n')[1].split('\n')[0]
p = STATE / f'count-codex-{STEP}'  # calls that ended: one a kill cut off is the same call when it's made again
n = int(p.read_text()) + 1 if p.exists() else 1
with open(STATE / 'codex.jsonl', 'a') as f:
    f.write(json.dumps({'step': STEP, 'n': n, 'cwd': where, 'model': a[a.index('-m') + 1],
                        'config': [a[i + 1] for i, x in enumerate(a) if x == '-c'],
                        'scope': scope,
                        'plan': 'PLAN —' in brief, 't': time.time(), 'run': os.getppid()}) + '\n')

session = str(uuid.uuid4())
print(f'OpenAI Codex v0.174.0\n--------\nworkdir: {where}\nmodel: {a[a.index("-m") + 1]}\nprovider: openai\n'
      f'approval: never\nsandbox: read-only\nreasoning effort: ultra\nreasoning summaries: none\n'
      f'session id: {session}\n--------', file=sys.stderr)
TOKENS = {'input_tokens': 30000, 'cached_input_tokens': 25000, 'cache_write_input_tokens': 0, 'output_tokens': 1500,
          'reasoning_output_tokens': 500, 'total_tokens': 31500}


def record(thread, events):
    home = Path(os.environ.get('CODEX_HOME') or STATE / 'codex-home') / 'sessions' / time.strftime('%Y/%m/%d')
    home.mkdir(parents=True, exist_ok=True)
    with open(home / f'rollout-{time.strftime("%Y-%m-%dT%H-%M-%S")}-{thread}.jsonl', 'w') as f:
        f.write(json.dumps({'type': 'session_meta', 'payload': {'id': thread, 'originator': 'codex_exec'}}) + '\n')
        for e in events:
            f.write(json.dumps({'type': 'event_msg', 'payload': e}) + '\n')


if (STATE / 'codex-no-credits').exists():  # as long as the test keeps the file there
    p.write_text(str(n))
    print('ERROR: Your workspace is out of credits. Add credits to keep using Codex.', file=sys.stderr)
    sys.exit(1)

if STEP == 'D' and n == 1:
    p.write_text(str(n))
    print("ERROR: You've hit your usage limit. Upgrade or try again later.", file=sys.stderr)
    sys.exit(1)

if STEP == 'C' and scope.startswith('Commits '):  # however often a kill makes it repeat the call
    report = ('### 1. [P1] C.txt:1 — a real bug\nWhat is wrong: the fake says so.\nWhy it matters: tests.\n'
              'Suggested fix: fix it.\nConfidence: high\n\nVERDICT: one real bug\nISSUES: P0:0 P1:1 P2:0 P3:0\n')
else:
    report = 'No significant issues found. Checked the diff.\n\nVERDICT: fine\nISSUES: P0:0 P1:0 P2:0 P3:0\n'
time.sleep(0.2)
if subprocess.run(['git', 'status', '--porcelain'], cwd=where, capture_output=True, text=True).stdout != status_before:
    print('fake codex: the worktree changed during the audit', file=sys.stderr)
    sys.exit(3)
out.write_text(report)
p.write_text(str(n))
review = str(uuid.uuid4())
half = {k: v // 2 for k, v in TOKENS.items()}
record(session, [{'type': 'item_completed', 'thread_id': review, 'item': {'type': 'Review'}},
                 {'type': 'task_complete'}])
record(review, [{'type': 'token_count', 'info': {'total_token_usage': half, 'last_token_usage': half}},
                {'type': 'token_count', 'info': {'total_token_usage': TOKENS, 'last_token_usage': half}},
                {'type': 'task_complete'}])
print('codex: review done')
