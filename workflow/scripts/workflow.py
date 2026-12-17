#!/usr/bin/env python3
"""Run a work graph: parallel Claude Code sessions in git worktrees, Codex auditing each step behind
the build, and merges where lanes meet, all landing on one feature branch per round.

A repo keeps its settings in tools/workflow/config.toml and each round's graph in
tools/workflow/<round>/graph.toml; a round's records go in .workflow/<round>/. The skill's
references/ say how to write them and how a run behaves. In short:
  - Lanes are chains of steps, each built by a fresh `claude -p` session in the lane's worktree,
    resumed for its fixes. Steps meet through the feature branch, workflow/<round>.
  - Each step's checks must pass; if they keep failing, a fresh session at max effort, then Fable,
    try before the run stops for you.
  - Codex audits every finished step read-only, behind the build, at most codex_budget times; a
    Claude session triages each report and its fixes follow the step onto the feature branch.
  - Nothing is pushed, and the base branch is never changed.
  - `run --for 6h` keeps to a time budget, waiting out usage limits.
  - Sessions run on your Claude subscription, never an API key unless told; each five-hour window
    is measured, to say how many sessions would use it up by its reset.
  - Every Claude turn and Codex call goes in a ledger, for the token audit.
  - It is one file, standard library only, stoppable and rerunnable at any time.

Commands: rounds, graph, run, status, dashboard, approve, retry, log, stop.  Python 3.11+.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import fcntl
import functools
import hashlib
import heapq
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import string
import subprocess
import sys
import tempfile
import textwrap
import time
import threading
import tomllib
import traceback
import uuid
import webbrowser
import zlib
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_DIR = Path('tools') / 'workflow'      # in a repo: config.toml, prompts/, <round>/graph.toml
def running_dir() -> Path:
    """Where each run on this machine notes its round's ports while it goes, one file per run, so rounds in
    different repos keep their ports apart."""
    return Path(os.environ.get('WORKFLOW_RUNNING_DIR') or Path.home() / '.workflow' / 'running')


RECORDS_DIR = '.workflow'                    # in a repo: <round>/state.json, events.jsonl, usage.jsonl, runs/

# Every setting, with its default. A repo's tools/workflow/config.toml sets them for all its rounds
# (top-level keys); a round's graph.toml sets them for that round ([defaults]); a few `run` options set
# them for one run. references/graph-file.md says what each does.
DEFAULTS = {
    # what the sessions are told about the project
    'project': '',                  # how prompts name it, as in "the AI-native desktop"; the repo's name if empty
    'rules': 'CLAUDE.md',           # the project's rules, read first by every session ('' for none)
    'design': '',                   # the design doc whose decisions steps name in `design`
    'plan': '',                     # the round's plan, which each step's entry is in
    'frozen': [],                   # more docs sessions must not edit (the design and the plan never are)
    'protected': [],                # paths only foundation and meeting steps may change
    'step_notes': 'docs/steps',     # <id>.md: each step's handoff note
    'spikes': 'docs/spikes',        # <id>.md: each spike's report
    'design_changes': 'docs/design-changes.md',  # decisions spikes overturned, and the change
    'known_issues': 'docs/known-issues.md',      # P0s audits left open
    'audits': 'docs/audits',        # <key>.md: each audit's triage record
    # checks
    'checks': [],                   # shell commands every step's work must pass; a step may set its own
    'setup': [],                    # run before the checks, such as `pnpm install --prefer-offline`
    'setup_when': '',               # ...only once this file exists, such as package.json
    'check_timeout_minutes': 30,
    # Claude
    'model': 'claude-opus-5-5',     # builds steps; a step or `run --model` may override it
    'effort': 'high',
    'kind_effort': {'foundation': 'xhigh', 'spike': 'xhigh', 'meeting': 'xhigh', 'milestone': 'xhigh'},
    'permission_mode': 'auto',
    'mcp_isolation': True,          # sessions get no MCP servers of yours
    'claude_args': [],
    'sessions': 5,
    'session_timeout_minutes': 180,
    'fix_rounds': 2,                # resumes of the session when its checks fail
    'rescue_effort': 'max',         # then a fresh session on the same model
    'escalate_model': 'claude-fable-5-2',  # then this, before the run stops for you; '' turns it off
    'escalate_effort': 'xhigh',
    'preferences': '',              # a doc of your standing preferences, which Fable reads to decide open choices
    # Codex
    'codex_model': 'below',         # 'strongest', 'below' (one tier below it), or a model's name
    'codex_effort': 'ultra',        # or the most the model supports
    'codex_budget': 2,              # Codex calls per audit; a step or `run --codex-budget` may override it
    'codex_parallel': 2,
    'codex_retry_minutes': 30,      # when Codex fails and names no reset time
    'codex_credits_retry_minutes': 120,  # out of credits: one audit quietly tries again this often
    'codex_timeout_minutes': 45,
    'fix_open_p0s': True,           # a spare session tries to fix the P0s an audit leaves open
    # git
    'base': '',                     # the branch the round starts from; the main checkout's branch if empty
    'branch': '',                   # the round's feature branch; workflow/<round> if empty
    'worktree_root': '',            # ../<repo>.worktrees/<round> if empty
    # each lane's environment
    'port_base': 0,                 # lane i gets the ports from port_base + i * port_block; 0: the round's own
    'port_block': 100,
    'lane_env': {},                 # NAME = "value", with {port}, {lane_dir}, {lane}, {step}, {round} filled in
    'env_pass': [],                 # names of more variables the sessions and checks get from your environment
    'codex_prices': {},             # "model" = [input, cached input, output] in $ per 1M tokens, over CODEX_PRICES
    # the run
    'target': '',                   # steps it needs start before steps it doesn't
    'notify': True,
    'poll_seconds': 10,
    'deadline_grace_minutes': 15,   # after `run --for`'s deadline, work under way gets this long
    'dashboard_port': 0,            # 0: a port of the round's own, the same each time
}
LEGACY = {'main_branch': 'base', 'integration_branch': 'branch'}  # the names ai-desktop-env's harness used
IGNORED = {'state_dir'}             # a round's records are always in .workflow/<round>
KINDS = ('step', 'spike', 'foundation', 'meeting', 'milestone')
MEETING_KINDS = ('meeting', 'milestone')         # where lanes meet: merged onto the feature branch at once
WRITER_KINDS = ('foundation', *MEETING_KINDS)    # may change the protected paths
GATES = {'before': 'before', 'after': 'after', 'you': 'after'}
ROUND_RE = re.compile(r'[a-z0-9][a-z0-9-]*')

# Claude's list prices, dollars per million tokens: input, output, cache read, cache write (5 minutes).
# From the claude-api skill, 2026-12-16. Used for the Fable warning and the ledger's cost checks; Claude
# Code reports its own cost too, which the ledger keeps.
PRICES = {
    'claude-opus-5-5': (4.0, 20.0, 0.20, 5.0),
    'claude-fable-5-2': (8.0, 40.0, 0.20, 10.0),
    'claude-mythos-5-2': (8.0, 40.0, 0.20, 10.0),
    'claude-sonnet-5-5': (2.0, 10.0, 0.10, 2.5),
    'claude-haiku-5-5': (0.10, 0.50, 0.01, 0.125),
}
# The token mix of a build turn in ai-desktop-env's two rounds, as fractions of its tokens: input, output,
# cache read, cache write. The Fable warning uses it until a repo's own ledger has turns on both models.
BUILD_MIX = (0.00001, 0.0067, 0.9698, 0.0235)  # 245 turns, 1.48 billion tokens, 97% of them cache reads


def is_fable(model):
    return any(w in (model or '') for w in ('fable', 'mythos'))


def mix_price(model, mix=BUILD_MIX):
    p = PRICES.get(model)
    return sum(a * b for a, b in zip(p, mix)) if p else None


def list_cost(model, toks):
    """What a turn's tokens cost at the model's list price, in dollars: an hour's cache writes at twice the
    input price, five minutes' at 1.25 times. None if the model's price isn't known."""
    p = PRICES.get(model)
    if not p:
        return None
    inp, out, read, write5m = p
    hour = toks.get('cache_write_1h', 0)
    return (toks['input'] * inp + toks['output'] * out + toks['cache_read'] * read +
            (toks['cache_write'] - hour) * write5m + hour * inp * 2) / 1e6


def claude_tokens(u):
    """A turn's tokens, from Claude Code's per-model usage (camelCase) or a result's usage (snake_case)."""
    if 'inputTokens' in u or 'outputTokens' in u:
        return {'input': int(u.get('inputTokens') or 0), 'output': int(u.get('outputTokens') or 0),
                'cache_read': int(u.get('cacheReadInputTokens') or 0),
                'cache_write': int(u.get('cacheCreationInputTokens') or 0),
                'cache_write_1h': int(u.get('cacheCreationEphemeral1hInputTokens') or 0),
                'thinking': int(u.get('thinkingTokens') or 0)}
    return {'input': int(u.get('input_tokens') or 0), 'output': int(u.get('output_tokens') or 0),
            'cache_read': int(u.get('cache_read_input_tokens') or 0),
            'cache_write': int(u.get('cache_creation_input_tokens') or 0),
            'cache_write_1h': int((u.get('cache_creation') or {}).get('ephemeral_1h_input_tokens') or 0),
            'thinking': int((u.get('output_tokens_details') or {}).get('thinking_tokens') or 0)}


def turn_usage(result, model, prev_total=None, resumed=False):
    """One Claude turn's usage as [(model, tokens, cost)]. Claude Code's model_usage_since_last_result has it,
    one entry for each model the turn used. Without it: the turn's own usage, costed as the change in the
    session's running total, since total_cost_usd counts the whole session once it is resumed (F-1); a resumed
    turn whose earlier total isn't known is costed at list price."""
    since = result.get('model_usage_since_last_result')
    if isinstance(since, dict) and since:
        return [(m, claude_tokens(v), round(float(v.get('costUSD') or 0), 6)) for m, v in since.items()]
    toks = claude_tokens(result.get('usage') or {})
    total = float(result.get('total_cost_usd') or 0)
    if prev_total is not None:
        cost = max(total - prev_total, 0.0)
    elif not resumed:
        cost = total
    else:
        cost = list_cost(model, toks) or 0.0
    return [(model, toks, round(cost, 6))]


NO_TOKENS = {'input': 0, 'output': 0, 'cache_read': 0, 'cache_write': 0, 'cache_write_1h': 0, 'thinking': 0}


def read_turns(lines):
    """A stream-json transcript cut into its turns: each runs from its init (or where the last turn ended) to its
    result, or to the end if it was cut off first. For each: its session, model and key source; its result, or None;
    'estimate', its messages at list price, which is all a cut-off turn leaves; and 'share', how much of its spend
    Claude said ran on extra usage. A rate-limit event comes with the response it describes, just after that
    message begins: it says whether the messages since the last event ran on extra usage, and the state holds until
    the next. So a turn that switched partway is split by the cost of its messages on each side; without messages,
    any event in the turn that says extra makes it extra, and with no event it keeps the state it began in."""
    turns, cur = [], None
    session = model = key_source = None
    overage = False
    waiting = []  # the messages since the last event: the next one says how they ran

    def begin():
        return {'session': session, 'model': model, 'key_source': key_source, 'result': None, 'events': [],
                'start': overage, 'msgs': {}, 'init': False}

    def close(t):
        costs = [0.0, 0.0]
        for state, mdl, u in t['msgs'].values():
            costs[state] += list_cost(mdl, claude_tokens(u)) or 0.0
        t['estimate'] = round(sum(costs), 6)
        t['share'] = (costs[1] / sum(costs) if sum(costs) > 0 else
                      1.0 if any(t['events']) else 0.0 if t['events'] else float(t['start']))
        turns.append(t)

    for line in lines:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if not isinstance(m, dict):
            continue
        kind = m.get('type')
        if kind == 'system' and m.get('subtype') == 'init':
            if cur and (cur['init'] or cur['msgs']):  # a turn that never sent its result
                close(cur)
            session, model = m.get('session_id') or session, m.get('model') or model
            key_source = m['apiKeySource'] if m.get('apiKeySource') not in (None, 'none') else key_source
            cur = begin()
            cur['init'] = True
            waiting = []
            continue
        if kind not in ('rate_limit_event', 'assistant', 'result'):
            continue
        cur = cur or begin()
        if kind == 'rate_limit_event':
            overage = bool((m.get('rate_limit_info') or {}).get('isUsingOverage'))
            cur['events'].append(overage)
            for mid in waiting:
                if mid in cur['msgs']:
                    cur['msgs'][mid] = (int(overage), *cur['msgs'][mid][1:])
            waiting = []
        elif kind == 'assistant':
            msg = m.get('message') or {}
            if isinstance(msg.get('usage'), dict):  # a message comes once per block, its usage growing
                mid = msg.get('id') or len(cur['msgs'])
                if mid not in cur['msgs']:
                    waiting.append(mid)
                state = cur['msgs'][mid][0] if mid in cur['msgs'] else overage
                cur['msgs'][mid] = (int(state), msg.get('model') or model, msg['usage'])
        else:
            cur['result'] = m
            session = cur['session'] = m.get('session_id') or cur['session']
            close(cur)
            cur = None
    if cur and (cur['init'] or cur['msgs']):
        close(cur)
    return turns


def split_billing(toks, cost, share, key_source):
    """A turn's cost by billing: all on an API key if it ran on one; else on the plan, on extra usage, or split
    between them by the share that ran on extra usage. Its tokens are split the same way."""
    if key_source:
        return [('api', toks, cost)]
    if share <= 0.001:
        return [('plan', toks, cost)]
    if share >= 0.999:
        return [('extra', toks, cost)]
    extra = {k: round(v * share) for k, v in toks.items()}
    return [('plan', {k: v - extra[k] for k, v in toks.items()}, round(cost * (1 - share), 6)),
            ('extra', extra, round(cost * share, 6))]


def book_turn(turn, totals, cut_offs, model=None, resumed=False, where=None):
    """The ledger lines for one turn (read_turns), as dicts: model, session, tokens, cost, billing, ok, secs, and flags.

    totals holds each session's running total_cost_usd as Claude last reported it; cut_offs, for each session, the
    turns that ended without a result. A cut-off turn is booked at its messages' list price (estimated) and its place
    (where: key, step, role, at) kept. When the session reports again, its total says what it really spent: if that
    is more than its turns account for (Claude Code's per-turn figure counts only its own process), the difference is
    booked back to the cut-off turn, at that turn's billing, with 'to' naming where it ran; with no cut-off turn to
    give it to, it is booked to this turn as unreported."""
    session, result = turn['session'], turn['result']
    model = turn['model'] or model
    lines = []

    def add(mdl, toks, cost, share, key_source, **flags):
        for billing, tk, c in split_billing(toks, cost, share, key_source):
            lines.append(dict(model=mdl, session=session, toks=tk, cost=c, billing=billing, **flags))

    if result is None:
        by_model = {}
        for _, mdl, u in turn['msgs'].values():
            toks, cost = by_model.setdefault(mdl or model, [dict(NO_TOKENS), 0.0])
            for k, v in claude_tokens(u).items():
                toks[k] += v
            by_model[mdl or model][1] = cost + (list_cost(mdl or model, claude_tokens(u)) or 0.0)
        for mdl, (toks, cost) in by_model.items():
            add(mdl, toks, round(cost, 6), turn['share'], turn['key_source'], ok=False, secs=0.0, cut_off=True,
                estimated=True)
        totals[session] = (totals.get(session) or 0.0) + turn['estimate']
        cut_offs.setdefault(session, []).append(dict(where or {}, share=turn['share'], key_source=turn['key_source'],
                                                     model=model))
        return lines
    prev = totals.get(session)
    parts = turn_usage(result, model, prev, resumed)
    ok, secs = not result.get('is_error'), round(float(result.get('duration_ms') or 0) / 1000, 1)
    for mdl, toks, cost in parts:
        add(mdl, toks, cost, turn['share'], turn['key_source'], ok=ok, secs=secs)
    total = float(result.get('total_cost_usd') or 0)
    owed = cut_offs.get(session) or []
    since = result.get('model_usage_since_last_result')
    if isinstance(since, dict) and since and (prev is not None or not resumed):
        gap = round(total - (prev or 0.0) - sum(c for _, _, c in parts), 6)
        if owed and abs(gap) > 0.005:
            to = owed[-1]
            add(to['model'] or model, dict(NO_TOKENS), gap, to['share'], to['key_source'], ok=False, secs=0.0,
                cut_off=True, to={k: to[k] for k in ('key', 'step', 'role', 'at', 'file') if k in to})
        elif gap > 0.005:
            add(model, dict(NO_TOKENS), gap, turn['share'], turn['key_source'], ok=ok, secs=0.0, unreported=True)
    owed.clear()  # without the per-turn figure, the change in the total already held what a cut-off turn spent
    totals[session] = total if 'total_cost_usd' in result else (totals.get(session) or 0.0)
    return lines


# OpenAI's standard-tier API prices, $ per 1M tokens: (input, cached input, output) for a request of up to
# 272K input tokens, then the long-context rates. From developers.openai.com/api/docs/pricing, read 2026-12-16.
# A repo's config.toml can set others: codex_prices = { "gpt-6.2-astra" = [8.0, 0.4, 40.0] }.
CODEX_PRICES = {
    'gpt-6.3-astra': ((8.00, 0.40, 40.00), (16.00, 0.80, 60.00)),
    'gpt-6.2-astra': ((8.00, 0.40, 40.00), (16.00, 0.80, 60.00)),
    'gpt-6-astra': ((10.00, 1.00, 50.00), (20.00, 2.00, 75.00)),
    'gpt-6.2-sol': ((2.00, 0.10, 10.00), (4.00, 0.20, 15.00)),
    'gpt-6.1-sol': ((2.00, 0.10, 10.00), (4.00, 0.20, 15.00)),
    'gpt-6-sol': ((2.00, 0.20, 10.00), (4.00, 0.40, 15.00)),
    'gpt-6.1-terra': ((1.00, 0.05, 5.00), (2.00, 0.10, 7.50)),
    'gpt-6-luna': ((0.10, 0.01, 0.50), (0.20, 0.02, 0.75)),
}
CODEX_LONG = 272_000  # input tokens in one request, above which its tokens are at the long-context rates


def codex_cost(model, toks, prices=None):
    """What a Codex call's tokens would cost on OpenAI's API at list price, in dollars (D14): its cached
    input at the cached rate, the rest of its input and its output (reasoning included) at theirs, and any
    request over CODEX_LONG at the long-context rates. None if the model's price isn't known. A ChatGPT
    plan pays for Codex differently: this is what the same work would cost on the API, beside Claude's."""
    p = (prices or {}).get(model) or CODEX_PRICES.get(model)
    if not p or not toks or 'input' not in toks:
        return None
    short, long_ = (p if isinstance(p[0], (list, tuple)) else (p, p))
    li, lc, lo = (int(toks.get(k) or 0) for k in ('long_input', 'long_cached_input', 'long_output'))
    i, c, o = int(toks['input']) - li, int(toks.get('cached_input') or 0) - lc, int(toks.get('output') or 0) - lo
    return ((i - c) * short[0] + c * short[1] + o * short[2] + (li - lc) * long_[0] + lc * long_[1] + lo * long_[2]) / 1e6


CODEX_TOKENS = (('input', 'input_tokens'), ('cached_input', 'cached_input_tokens'), ('output', 'output_tokens'),
                ('reasoning', 'reasoning_output_tokens'), ('total', 'total_tokens'))
CODEX_SESSION_RE = re.compile(r'^session id:\s*([\w-]+)', re.M)


def codex_home():
    return Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')


def codex_tokens(session, when=None, home=None):
    """A Codex call's tokens, from the record Codex keeps of each session (sessions/<y>/<m>/<d>/
    rollout-*-<id>.jsonl in CODEX_HOME): the last count in each thread the call ran, its own and the review
    thread it starts. Its text output doesn't print them (F-2). None if no record is found."""
    root = Path(home or codex_home()) / 'sessions'
    if not session or not root.is_dir():
        return None

    def find(tid):
        days = [time.strftime('%Y/%m/%d', time.localtime(when + d * 86400)) for d in (0, -1, 1)] if when else []
        for day in days:
            hits = sorted((root / day).glob(f'rollout-*-{tid}.jsonl'))
            if hits:
                return hits[0]
        hits = sorted(root.glob(f'*/*/*/rollout-*-{tid}.jsonl'))
        return hits[0] if hits else None

    total, seen, todo = None, set(), [session]
    while todo:
        tid = todo.pop()
        if tid in seen or not (path := find(tid)):
            continue
        seen.add(tid)
        last, long_ = None, {'long_input': 0, 'long_cached_input': 0, 'long_output': 0}
        with open(path, errors='replace') as f:
            for line in f:
                if '"token_count"' not in line and '"thread_id"' not in line:
                    continue
                try:
                    pl = json.loads(line).get('payload') or {}
                except ValueError:
                    continue
                if pl.get('type') == 'token_count' and (pl.get('info') or {}).get('total_token_usage'):
                    if pl['info']['total_token_usage'] == last:  # the same count again, sent with new rate limits
                        continue
                    last = pl['info']['total_token_usage']
                    one = pl['info'].get('last_token_usage') or {}
                    if int(one.get('input_tokens') or 0) > CODEX_LONG:  # a request at the long-context rates
                        for k, src in (('long_input', 'input_tokens'), ('long_cached_input', 'cached_input_tokens'),
                                       ('long_output', 'output_tokens')):
                            long_[k] += int(one.get(src) or 0)
                if isinstance(pl.get('thread_id'), str) and pl['thread_id'] not in seen:
                    todo.append(pl['thread_id'])
        if last:
            total = total or {k: 0 for k, _ in CODEX_TOKENS}
            for k, src in CODEX_TOKENS:
                total[k] += int(last.get(src) or 0)
            for k, v in long_.items():
                if v:
                    total[k] = total.get(k, 0) + v
    return total


CODEX_TIERS = ('astra', 'sol', 'terra', 'luna')   # Codex's model families, strongest first


def codex_models(path=None):
    """Codex's current models, strongest first, from the list Codex keeps (~/.codex/models_cache.json): the
    ones it lists and isn't retiring, by version, then family. [(name, [efforts it supports])]."""
    p = Path(path or os.environ.get('WORKFLOW_CODEX_MODELS') or Path.home() / '.codex' / 'models_cache.json')
    ranked = []
    for m in json.loads(p.read_text()).get('models', []):
        name = m.get('slug', '')
        mt = re.fullmatch(r'gpt-(\d+(?:\.\d+)*)-([a-z]+)', name)
        if m.get('visibility') != 'list' or m.get('upgrade') or not mt or mt[2] not in CODEX_TIERS:
            continue
        levels = [x.get('effort') for x in m.get('supported_reasoning_levels') or [] if isinstance(x, dict)]
        ranked.append((tuple(int(v) for v in mt[1].split('.')), -CODEX_TIERS.index(mt[2]), name, levels))
    ranked.sort(reverse=True)
    return [(name, levels) for *_, name, levels in ranked]


def resolve_codex(setting, effort, path=None):
    """The Codex model and effort audits use, and a line saying why. 'strongest' and 'below' (one tier below
    the strongest) are worked out from Codex's own list when the run starts, since its names change; any
    other value is a model's name, kept as it is. An effort the model doesn't support becomes its highest."""
    try:
        models = codex_models(path)
    except (OSError, ValueError) as e:
        if setting in ('strongest', 'below'):
            raise GraphError(f'codex_model = "{setting}" is worked out from Codex\'s list of models, which '
                             f'could not be read ({e}): run `codex` once, or name a model in codex_model')
        return setting, effort, f'{setting}, as named'
    if setting in ('strongest', 'below'):
        if len(models) < (2 if setting == 'below' else 1):
            raise GraphError(f'Codex lists too few models to pick "{setting}": name one in codex_model')
        name, levels = models[0 if setting == 'strongest' else 1]
        why = f'{name}, ' + ('the strongest Codex model' if setting == 'strongest' else
                             f'one tier below the strongest, {models[0][0]}')
    else:
        name, levels = setting, dict(models).get(setting, [])
        why = f'{name}, as named'
    if levels and effort not in levels:
        why += f', at {levels[-1]} (it doesn\'t support {effort})'
        effort = levels[-1]
    return name, effort, why


NOTHING_RE = re.compile(r'(nothing|none|n/?a|no|nope|-+)[.!]?(\s*needed[.!]?)?', re.I)


def asks_of(value):
    """What a session says it needs from you, as a list without the "Nothing." it may fill in (F-10)."""
    items = [value] if isinstance(value, str) else list(value or [])
    return [x.strip() for x in items if isinstance(x, str) and x.strip() and not NOTHING_RE.fullmatch(x.strip())]


def open_choice_of(res):
    """The open choice a session reported (D17), cleaned, or None: one needs a question and two options."""
    oc = res.get('open_choice') if isinstance(res, dict) else None
    if not isinstance(oc, dict) or not str(oc.get('question') or '').strip():
        return None
    options = [o for o in oc.get('options') or [] if isinstance(o, dict) and str(o.get('name') or '').strip()]
    if len(options) < 2 and res.get('status') != 'choice':
        return None
    return {'question': str(oc['question']).strip()[:2000],
            'options': [{'name': str(o['name']).strip()[:300], 'cost': str(o.get('cost') or '').strip()[:600]}
                        for o in options[:8]],
            'leaning': str(oc.get('leaning') or '').strip()[:600], 'why_open': str(oc.get('why_open') or '').strip()[:1000]}


WAITING, WORKING, CHECKING, NEEDS_YOU, FINISHING = 'waiting', 'working', 'checking', 'needs_you', 'finishing'
COMMITTED, DONE, MERGED, FAILED, BLOCKED = 'committed', 'done', 'merged', 'failed', 'blocked'
FINISHED_OK = {DONE, MERGED}
SETTLED = FINISHED_OK | {FAILED, BLOCKED}

LIMIT_RE = re.compile(r'usage limit|rate.?limit|limit reached|limit will reset|out of (extra )?usage|out of credits|quota', re.I)
CODEX_CREDITS_RE = re.compile(r'out of credits|no (?:more )?credits|insufficient credits|credits? (?:are |is |have been )?'
                              r'(?:exhausted|used up|depleted)|purchase (?:more )?credits', re.I)
CODEX_LIMIT_RE = re.compile(r'usage limit|hit your .{0,40}limit|out of credits|quota|rate.?limit|usage is exhausted', re.I)
NO_SESSION_RE = re.compile(r'no conversation found', re.I)
SESSION_TAKEN_RE = re.compile(r'already in use', re.I)
MERGE_PRIO = (-2, 0, 0, 0)
FOLLOWUP_PRIO = (3, 0, 1, 999)  # P0 fixes, and their audits: behind every step

STEP_SCHEMA = {
    'type': 'object',
    'properties': {
        'status': {'type': 'string', 'enum': ['done', 'blocked', 'choice']},
        'summary': {'type': 'string'},
        'handoff': {'type': 'string'},
        'overturns': {'type': 'array', 'items': {'type': 'string'}},
        'needs_you': {'type': 'array', 'items': {'type': 'string'}},
        'open_choice': {'type': 'object', 'properties': {  # D17: a choice nothing settles, reported, not made
            'question': {'type': 'string'},
            'options': {'type': 'array', 'items': {'type': 'object', 'properties': {
                'name': {'type': 'string'}, 'cost': {'type': 'string'}}, 'required': ['name']}},
            'leaning': {'type': 'string'},
            'why_open': {'type': 'string'}}, 'required': ['question', 'options']},
    },
    'required': ['status', 'summary'],
}
CHOOSE_SCHEMA = {  # Fable on an open choice (D17)
    'type': 'object',
    'properties': {'decided': {'type': 'boolean'}, 'answer': {'type': 'string'}, 'reasons': {'type': 'string'},
                   'still_open': {'type': 'string'}},
    'required': ['decided', 'reasons'],
}
MAX_CHOICES = 5  # a step's open choices Fable decides; past that, they wait for you
FIX_SCHEMA = {
    'type': 'object',
    'properties': {'status': {'type': 'string', 'enum': ['fixed', 'stuck']}, 'summary': {'type': 'string'}},
    'required': ['status', 'summary'],
}
AUDIT_SCHEMA = {  # a Claude session auditing in Codex's place
    'type': 'object',
    'properties': {'report': {'type': 'string'}},
    'required': ['report'],
}
TRIAGE_SCHEMA = {
    'type': 'object',
    'properties': {
        'summary': {'type': 'string'},
        'findings': {'type': 'array', 'items': {'type': 'object', 'properties': {
            'n': {'type': 'string'}, 'severity': {'type': 'string'},
            'verdict': {'type': 'string'}, 'note': {'type': 'string'}}}},
        'nontrivial_p0_p1_fix': {'type': 'boolean'},
        'open_p0': {'type': 'array', 'items': {'type': 'string'}},
    },
    'required': ['summary', 'nontrivial_p0_p1_fix', 'open_p0'],
}
MERGE_SCHEMA = {
    'type': 'object',
    'properties': {
        'status': {'type': 'string', 'enum': ['resolved', 'stuck']},
        'summary': {'type': 'string'},
        'changed_code': {'type': 'boolean'},
    },
    'required': ['status', 'summary'],
}

CONTINUE = ('This turn resumes you after an interruption (a usage limit, a timeout or a crash of the '
            'workflow). Check `git status` and `git log` in this worktree, carry on with the request '
            'where you left off, and finish with the same structured answer.')


def resumed(prompt):
    return f'{CONTINUE}\n\nThe request, as it was given:\n\n{prompt}'


def fits(answer, schema):
    """A session's structured answer has the schema's required fields, each of its type."""
    if not isinstance(answer, dict) or any(k not in answer for k in schema.get('required', [])):
        return False
    types = {'string': str, 'boolean': bool, 'array': list, 'object': dict}
    for k, spec in schema.get('properties', {}).items():
        if k in answer and (not isinstance(answer[k], types.get(spec.get('type'), object)) or
                            ('enum' in spec and answer[k] not in spec['enum'])):
            return False
    return True


NO_PUSH = 'file:///nonexistent/workflow-no-push/'
PUSH_PREFIXES = ('https://', 'http://', 'ssh://', 'git://', 'git@', 'file://', '/', '.')


def no_push_env(env):
    """Git config, through the environment, that makes every push from a session or a check fail:
    the URL of each push, to a remote or a local path, is rewritten to one that doesn't exist. Fetches
    and clones are left alone, so dependencies and skills still install from git. A remote given an
    explicit pushurl escapes it, as git doesn't rewrite those. The engine's own git commands
    don't get it."""
    n = int(env.get('GIT_CONFIG_COUNT') or 0)
    out = {'GIT_CONFIG_COUNT': str(n + len(PUSH_PREFIXES))}
    for i, p in enumerate(PUSH_PREFIXES, n):
        out[f'GIT_CONFIG_KEY_{i}'] = f'url.{NO_PUSH}.pushInsteadOf'
        out[f'GIT_CONFIG_VALUE_{i}'] = p
    return out


ENV_KEEP = {
    'HOME', 'USER', 'LOGNAME', 'SHELL', 'PATH', 'TMPDIR', 'TERM', 'LANG', 'TZ', 'SSH_AUTH_SOCK', 'CLAUDE_CONFIG_DIR',
    'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME', 'HOMEBREW_PREFIX', 'HOMEBREW_CELLAR',
    'HOMEBREW_REPOSITORY', 'DEVELOPER_DIR', 'SDKROOT',
    'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'no_proxy',
    'SSL_CERT_FILE', 'SSL_CERT_DIR', 'NODE_EXTRA_CA_CERTS', 'REQUESTS_CA_BUNDLE',
    'PNPM_HOME', 'NVM_DIR', 'NVM_BIN', 'VOLTA_HOME', 'BUN_INSTALL', 'DENO_INSTALL', 'COREPACK_HOME',
    'CARGO_HOME', 'RUSTUP_HOME', 'GOPATH', 'GOROOT', 'GOMODCACHE', 'JAVA_HOME', 'PYENV_ROOT', 'VIRTUAL_ENV',
    'UV_CACHE_DIR', 'GIT_CONFIG_GLOBAL', 'GIT_CONFIG_NOSYSTEM', 'GIT_SSH', 'GIT_SSH_COMMAND', 'GIT_EDITOR',
    'CODEX_HOME',
}
ENV_KEEP_PREFIXES = ('LC_', 'CONDA_', 'GIT_AUTHOR_', 'GIT_COMMITTER_', 'WORKFLOW_')
API_PREFIXES = ('ANTHROPIC_', 'CLAUDE_CODE_USE_', 'AWS_', 'CLOUD_ML_', 'GOOGLE_', 'VERTEX_')  # only with --api-billing


def clean_env(src, extra=(), api_billing=False):
    """The variables a session or a check gets: a short list of what tools need (the home folder, PATH,
    locale, proxies, toolchains, git's identity), plus extra; never CLAUDECODE, CLAUDE_CODE_*, or an API key
    unless the run bills one."""
    extra = set(extra or ())
    env = {k: v for k, v in src.items() if k in ENV_KEEP or k in extra or k.startswith(ENV_KEEP_PREFIXES) or
           (api_billing and k.startswith(API_PREFIXES))}
    env.setdefault('GIT_TERMINAL_PROMPT', '0')  # no session waits on a password prompt no one sees
    return env


def codex_last_words(text):
    """Codex's own words about how it ended: its last ERROR line, and its last line. What it read before
    them (the code under audit, its tests' output) may say anything, a usage limit included."""
    said = [ln for ln in text.splitlines() if ln.strip()]
    return '\n'.join([ln for ln in said if ln.lstrip().upper().startswith('ERROR')][-1:] + said[-1:])


UNITS = {'d': 86400, 'day': 86400, 'h': 3600, 'hour': 3600, 'hr': 3600, 'm': 60, 'min': 60, 'minute': 60,
         's': 1, 'sec': 1, 'second': 1, 'ms': 0.001}
SPAN_RE = re.compile(r'(\d+(?:\.\d+)?)\s*(days?|hours?|hrs?|minutes?|mins?|seconds?|secs?|ms|d|h|m|s)(?![a-z])', re.I)


def parse_duration(text) -> float:
    """Seconds in '6h', '90m', '1h30m', '45s' or '2 hours'; a bare number is hours."""
    t = str(text).strip().lower()
    if re.fullmatch(r'\d+(\.\d+)?', t):
        return float(t) * 3600
    parts = SPAN_RE.findall(t)
    if not parts or SPAN_RE.sub('', t).replace('and', '').strip(' ,'):
        raise ValueError(f'not a duration: {text!r} (try 6h, 90m or 1h30m)')
    return sum(float(n) * UNITS[u.rstrip('s') if u not in ('s', 'ms') else u] for n, u in parts)


def parse_when(text, now=None) -> float:
    """A time: '17:00' (today, or tomorrow once it's past), an ISO date and time, or a duration from now
    ('6h')."""
    now = now or time.time()
    t = str(text).strip()
    if m := re.fullmatch(r'(\d{1,2}):(\d{2})', t):
        h, mi = int(m[1]), int(m[2])
        if h > 23 or mi > 59:
            raise ValueError(f'not a time: {text!r}')
        day = dt.datetime.fromtimestamp(now).replace(hour=h, minute=mi, second=0, microsecond=0)
        at = day.timestamp()
        return at if at > now else (day + dt.timedelta(days=1)).timestamp()
    try:
        return dt.datetime.fromisoformat(t).timestamp()
    except ValueError:
        pass
    try:
        return now + parse_duration(t)
    except ValueError:
        raise ValueError(f'not a time: {text!r} (try 17:00, 2026-12-17T09:00 or 6h)') from None


def step_time(st, end):
    """A step's time (or an audit's), split (F-4): its whole span to end, the time it spent waiting, by
    what for, and the rest, working. A wait still going counts up to end."""
    if not st.get('started_at'):
        return None
    end = st.get('finished_at') or end
    waits = dict(st.get('waits') or {})
    if (now_w := st.get('wait_now')) and not st.get('finished_at'):
        waits[now_w[0]] = waits.get(now_w[0], 0) + max(0.0, end - now_w[1])
    wall = max(0.0, end - st['started_at'])
    waits = {k: round(v) for k, v in waits.items() if v >= 1}
    return {'wall': round(wall), 'working': round(max(0.0, wall - sum(waits.values()))), 'waits': waits}


WAIT_WORDS = {'limit': "Claude's usage limit", 'session': 'a free session', 'you': 'you',
              'between_runs': 'the next run'}


def codex_reset(text, now=None):
    """When Codex says its usage comes back, as a timestamp, or None. Codex 0.174 says "try again at
    Dec 9th, 2026 3:12 PM", in local time; some messages say "try again in 3 hours 2 minutes"."""
    m = re.search(r'try again at (\w{3})\w* (\d{1,2})(?:st|nd|rd|th)?,? (\d{4}),?(?: at)? (\d{1,2}):(\d{2}) ?([ap]m)',
                  text, re.I)
    if m:
        try:
            return dt.datetime.strptime(f'{m[1].title()} {m[2]} {m[3]} {m[4]}:{m[5]} {m[6].upper()}',
                                        '%b %d %Y %I:%M %p').timestamp()
        except ValueError:
            pass
    m = re.search(r'try again in ((?:\s*(?:and\s*)?\d+(?:\.\d+)?\s*(?:days?|hours?|hrs?|minutes?|mins?|seconds?|secs?|ms|[dhms])(?![a-z]),?)+)',
                  text, re.I)
    if m:
        try:
            return (now or time.time()) + parse_duration(m[1])
        except ValueError:
            pass
    return None


def clock(ts):
    return time.strftime('%H:%M', time.localtime(ts)) if ts else ''


def day_clock(ts):
    return time.strftime('%a %H:%M', time.localtime(ts)) if ts else ''


def iso_time(text):
    """Epoch seconds from an ISO time such as Claude Code's `written_at`, or None."""
    try:
        return dt.datetime.fromisoformat(str(text).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def span(secs):
    """'3h05m', '40m' or '20s'."""
    secs = max(0, int(secs))
    h, m = divmod(secs // 60, 60)
    return f'{h}h{m:02d}m' if h else (f'{m}m' if m else f'{secs}s')


def thin(points, n):
    """At most n of the points, evenly spaced, keeping the first and the last."""
    if len(points) <= n:
        return points
    step = (len(points) - 1) / (n - 1)
    return [points[round(i * step)] for i in range(n)]


WINDOW = 5 * 3600   # Claude's usage window
VERDICTS = {'early': 'too early to tell', 'right': 'about right', 'too_many': 'too many sessions',
            'too_few': 'room for more sessions', 'graph': 'the graph held the run back',
            'spending': 'spending on purpose'}
EARLY = 30 * 60     # running out this long before the reset is still using the window well


def calibrate(win, now=None, width=None):
    """How a five-hour window went, and how many sessions would use it up by its reset.

    win is an entry of meta['windows']: readings of the window's use [time, fraction], and the
    seconds the run spent in it, with sessions busy, sessions free, work waiting for a session, and
    paused on the limit. The pace is the fraction of the window used per busy session per hour of
    the run (time with no run going doesn't count), so a run that kept b sessions busy uses the
    window up in 1 / (pace * b) hours, and `fill` sessions kept busy would use it up in exactly five.
    width is the most steps the graph ever has ready at once. The verdict is early, right, too_many,
    too_few or graph (the graph, not the number of sessions, held the run back)."""
    now = now or time.time()
    R = win['resets_at']
    pts = win.get('u') or []
    run_s = max(0.0, win.get('secs', 0) - win.get('paused', 0))
    if any(len(p) > 2 for p in pts):  # readings carry their run: count only the rise between two of one run,
        pairs = [(b[1] - a[1], b[0] - a[0]) for a, b in zip(pts, pts[1:])  # so use with no run going (yours,
                 if len(a) > 2 and len(b) > 2 and a[2] == b[2]]           # say) isn't put down to the run
        rise, ran = sum(d for d, _ in pairs), sum(s for _, s in pairs)
    else:  # readings from before they carried it
        span_s = pts[-1][0] - pts[0][0] if pts else 0
        rise, ran = (pts[-1][1] - pts[0][1] if pts else 0), (min(span_s, run_s) if run_s else span_s)
    week_used = round(win['week_last'][1] - win['week_first'][1], 3) if win.get('week_first') else None
    busy = win.get('busy', 0) / run_s if run_s else 0.0
    idle = 1 - win.get('busy', 0) / win['cap'] if win.get('cap') else None
    out = dict(resets_at=R, start=R - WINDOW, over=now >= R, samples=pts, used=pts[-1][1] if pts else None,
               sessions=win.get('sessions') or [], busy=round(busy, 2), idle=None if idle is None else round(idle, 2),
               waited=round(win.get('wait', 0) / run_s, 2) if run_s else 0, paused=win.get('paused', 0),
               limited_at=win.get('limited_at'), turns=win.get('turns', 0), cost=round(win.get('cost', 0), 2),
               week=(win.get('week_last') or [None, None])[1], week_resets_at=win.get('week_resets_at'),
               week_used=week_used if week_used is None or week_used >= 0 else None,
               pace=None, lasts=None, fill=None, suggest=None, verdict='early')
    n = max(out['sessions'] or [0]) or None
    m = win['cap'] / run_s if win.get('cap') and run_s else n  # the sessions the run had, on average
    lines = []
    if len(pts) < 2 or ran < 15 * 60 or rise < 0.02 or busy < 0.2:
        if pts:
            lines.append(f'Too early to tell: the readings so far cover {span(ran)} of the run and '
                         f'{rise:.0%} of the window; judging the pace takes 15 minutes of them.')
        else:
            lines.append('No reading of the window yet.')
    else:
        rate = rise / ran                                                # of the window, per second of the run
        out['pace'] = round(rate * 3600 / busy, 4)                       # per busy session, per hour
        out['lasts'] = lasts = 1 / rate                                  # seconds this run's pace takes to use it all
        out['fill'] = fill = round(busy * lasts / WINDOW, 1)
        head = (f'With {busy:.1f}' + (f' of {f"{m:.1f}".removesuffix(".0")}' if m else '') + ' sessions busy on average, the run used '
                f'{rate * 3600:.0%} of the window an hour ({out["pace"]:.0%} a session)')
        if out['limited_at']:
            early = R - out['limited_at']
            lines.append(f'{head}, and the window ran out {span(out["limited_at"] - out["start"])} into it, '
                         f'{span(early)} before its reset.')
            out['verdict'] = 'right' if early <= EARLY else 'too_many'
        else:
            lines.append(f'{head}: at that pace the whole window lasts {span(lasts)}.')
            if lasts < WINDOW - EARLY:
                out['verdict'] = 'too_many'
            elif lasts <= WINDOW + EARLY:
                out['verdict'] = 'right'
            elif idle is not None and idle >= 0.3:
                out['verdict'] = 'graph'
            else:
                out['verdict'] = 'too_few'
        v = out['verdict']
        if v == 'too_many':  # the most sessions whose window still lasts to within EARLY of its reset
            out['suggest'] = max(1, int(fill * WINDOW / (WINDOW - EARLY)))
            lines.append(f'About {fill:.1f} busy sessions would last the five hours: try --sessions {out["suggest"]}.')
        elif v == 'right':
            out['suggest'] = n
            lines.append('That uses the window up by about its reset' + (f': {n} sessions is about right.' if n else '.'))
        elif v == 'graph':
            out['suggest'] = n
            lines.append(f'About {fill:.1f} busy sessions would use the window up, but sessions sat idle '
                         f'{idle:.0%} of the time with no step ready: the graph, not the number of sessions, '
                         'held the run back, so more sessions would not help.')
        else:  # the sessions were busy most of the time: more of them keep more busy, in proportion
            out['suggest'] = max(round(m) + 1, round(m * lasts / WINDOW)) if m else max(1, round(fill))
            lines.append(f'About {fill:.1f} busy sessions would use it up' +
                         (f'; with {busy / m:.0%} of them busy, try --sessions {out["suggest"]}' if m else
                          f': try --sessions {out["suggest"]}') +
                         (f', though the graph never has more than {width} steps ready at once.'
                          if width and out['suggest'] > width else '.'))
        if v == 'too_few' and out['waited'] >= 0.5:
            lines.append(f'Work waited for a free session: {out["waited"]:.1f} turns on average.')
    if win.get('spending') and out['verdict'] != 'early':  # F-9: running the window out early is the point
        out['verdict'], out['suggest'] = 'spending', None
        lines = [lines[0], f'The run was set to spend beyond your plan ({win["spending"]}), so using the window up '
                           'before its reset is the point, not a sign of too many sessions.']
    others = win.get('others')  # Claude's other usage scope: weekly, and not this run's alone
    out['others'] = others
    if others and others.get('at_limit'):
        lines.append('Claude reports another of your plan\'s limits as reached' +
                     (f'; it resets {day_clock(others["resets_at"])}.' if others.get('resets_at') else '.'))
    elif others and others.get('used', 0) >= 0.5:
        lines.append(f'Another of your plan\'s limits, kept by the week and counting use outside this run, is '
                     f'{others["used"]:.0%} used.')
    if win.get('week_limited_at'):
        lines.append(f'The weekly limit ran out at {day_clock(win["week_limited_at"])}: no session can run until it '
                     f'resets' + (f' {day_clock(out["week_resets_at"])}.' if out['week_resets_at'] else '.'))
    elif out['week'] is not None:
        lines.append(f'Your weekly limit is {out["week"]:.0%} used' +
                     (f', {out["week_used"]:.0%} of it in this window' if out['week_used'] else '') +
                     (f'; it resets {day_clock(out["week_resets_at"])}.' if out['week_resets_at'] else '.'))
    out['text'] = ' '.join(lines)
    return out


class GraphError(Exception):
    pass


class StepFailure(Exception):
    pass


class StopRequested(Exception):
    pass


# --------------------------------------------------------------------------- graph

@dataclass
class Step:
    id: str
    title: str
    lane: str
    needs: list
    design: list
    checks: list
    effort: str
    gate: str | None      # None, 'before' (waits for you before it starts) or 'after' (waits for you once built)
    kind: str
    notes: str
    index: int
    model: str = ''       # '' builds on the round's model
    codex_budget: int | None = None


def settings(*layers):
    """The settings, from DEFAULTS up through each layer (a dict of settings, or None). Old names are read
    as their new ones; unknown names are kept, and listed by unknown_settings()."""
    out = json.loads(json.dumps(DEFAULTS))
    for layer in layers:
        for k, v in (layer or {}).items():
            if k in IGNORED:
                continue
            k = LEGACY.get(k, k)
            if isinstance(v, dict) and isinstance(out.get(k), dict):
                out[k] = {**out[k], **v}
            else:
                out[k] = v
    return out


def unknown_settings(*layers):
    return sorted({k for layer in layers for k in (layer or {})} - set(DEFAULTS) - set(LEGACY) - IGNORED)


class Graph:
    """A round's steps and settings. cfg is a graph file's contents ({'defaults': ..., 'step': [...]});
    config, a repo's config.toml, sets what the round doesn't."""

    def __init__(self, cfg: dict, config: dict | None = None, round_name: str = ''):
        raw = cfg.get('defaults', {})
        d = self.defaults = settings(config, raw)
        self.round = round_name or d.get('round') or 'main'
        self.key = self.round       # load_graph adds the repo: ports are worked out from both
        self.port_first = None      # a run whose usual ports are taken moves here
        self.warnings = [f'unknown setting {k} (a typo?)' for k in unknown_settings(config, raw) if k != 'round']
        if not ROUND_RE.fullmatch(self.round):
            raise GraphError(f'the round\'s name, {self.round!r}, must be lowercase letters, digits and hyphens')
        for k in ('sessions', 'codex_parallel', 'codex_budget'):
            if not isinstance(d.get(k), int) or d.get(k) < (0 if k == 'codex_budget' else 1):
                raise GraphError(f'{k} must be a whole number, at least {0 if k == "codex_budget" else 1}')
        self.check_safety(d)
        self.path = None
        self.steps: dict[str, Step] = {}
        for i, s in enumerate(cfg.get('step', [])):
            sid = s.get('id')
            if not sid or 'lane' not in s:
                raise GraphError(f'step {i + 1} needs an id and a lane')
            if sid in self.steps:
                raise GraphError(f'duplicate step id {sid}')
            kind = s.get('kind', 'step')
            gate = s.get('gate')
            if gate is not None and gate not in GATES:
                raise GraphError(f'{sid}: gate must be "before", "after" or absent')
            budget = s.get('codex_budget')
            if budget is not None and (not isinstance(budget, int) or budget < 0):
                raise GraphError(f'{sid}: codex_budget must be a whole number')
            self.steps[sid] = Step(
                id=sid, title=s.get('title', sid), lane=s['lane'], needs=list(s.get('needs', [])),
                design=list(s.get('design', [])), checks=list(s.get('checks', d['checks'])),
                effort=s.get('effort') or d['kind_effort'].get(kind) or d['effort'], gate=GATES.get(gate),
                kind=kind, notes=s.get('notes', '').strip(), index=i, model=s.get('model', ''),
                codex_budget=budget)
        if not self.steps:
            raise GraphError('no steps')
        self.lanes: dict[str, list[str]] = {}
        for s in self.steps.values():
            self.lanes.setdefault(s.lane, []).append(s.id)
        self._validate()
        self.succ = {k: [] for k in self.steps}
        for s in self.steps.values():
            for n in s.needs:
                self.succ[n].append(s.id)
        self.rem: dict[str, int] = {}
        self.level: dict[str, int] = {}
        for k in self.steps:
            self._rem(k)
            self._level(k)
        target = d.get('target') or None
        if target is not None and target not in self.steps:
            raise GraphError(f'the target, {target}, is not a step')
        self.for_target = self.ancestors(target) | {target} if target else set(self.steps)
        self.warnings += self.test_id_warnings()

    @staticmethod
    def check_safety(d):
        """Settings that would loosen what a session may do are refused, not warned about."""
        if d.get('permission_mode') in ('bypassPermissions', 'dontAsk'):
            raise GraphError(f'permission_mode = "{d["permission_mode"]}" is not allowed: sessions run in auto mode')
        bad = [a for a in d.get('claude_args') or [] if 'dangerously' in str(a) or 'bypass' in str(a).lower()]
        if bad:
            raise GraphError(f'claude_args may not loosen permissions: {", ".join(bad)}')

    def ancestors(self, k):
        out, todo = set(), list(self.steps[k].needs)
        while todo:
            n = todo.pop()
            if n not in out:
                out.add(n)
                todo += self.steps[n].needs
        return out

    def _validate(self):
        for s in self.steps.values():
            for n in s.needs:
                if n not in self.steps:
                    raise GraphError(f'{s.id} needs {n}, which is not a step')
            if s.kind not in KINDS:
                raise GraphError(f'{s.id}: kind must be step, spike, foundation, meeting or milestone')
            if not s.checks:
                raise GraphError(f'{s.id} has no checks: set `checks` for the round, or on the step. A step is '
                                 'done when its checks pass, so a run needs at least one.')
        mark: dict[str, int] = {}

        def visit(k, path):
            if mark.get(k) == 1:
                raise GraphError('cycle: ' + ' -> '.join(path + [k]))
            if mark.get(k) == 2:
                return
            mark[k] = 1
            for n in self.steps[k].needs:
                visit(n, path + [k])
            mark[k] = 2

        for k in self.steps:
            visit(k, [])
        for lane, ids in self.lanes.items():
            for prev, cur in zip(ids, ids[1:]):
                if prev not in self.steps[cur].needs:
                    raise GraphError(f'lane {lane}: {cur} must need {prev}, the step before it in the lane')

    def test_id_warnings(self):
        """A check that picks tests by a step's id also picks those of every id it begins (Q1 and Q10): the
        id should be followed by a colon, as the tests are named."""
        out = []
        for s in self.steps.values():
            longer = sorted(k for k in self.steps if k != s.id and k.startswith(s.id))
            if not longer:
                continue
            for c in s.checks:
                if re.search(rf'(?<![\w-]){re.escape(s.id)}(?![\w:])', c):
                    out.append(f'{s.id}\'s check `{c}` also picks the tests of {", ".join(longer)}: '
                               f'select "{s.id}:" instead')
        return out

    def build_model(self, s: Step, run_model=None):
        return s.model or run_model or self.defaults['model']

    def fable_steps(self, run_model=None):
        return [k for k, s in self.steps.items() if is_fable(self.build_model(s, run_model))]

    def fable_warning(self, run_model=None):
        """What building on Fable costs next to Opus, when any step is built on it (D5)."""
        ids = self.fable_steps(run_model)
        if not ids:
            return None
        models = sorted({self.build_model(self.steps[k], run_model) for k in ids})
        ratio = [mix_price(m) / mix_price(DEFAULTS['model']) for m in models if mix_price(m)]
        times = f'about {max(ratio):.1f}x' if ratio else 'more than'
        which = 'every step' if len(ids) == len(self.steps) else f'{len(ids)} step(s) ({", ".join(ids)})'
        return (f'{", ".join(models)} builds {which}: {times} what Opus costs per token at list prices, and Fable '
                'often takes longer turns, so expect more. Opus at high effort is the default for building; '
                'Fable already resolves what Opus cannot, through the escalation ladder.')

    def port_span(self):
        """The ports this round's lanes, audits and fixes may use: [first, last)."""
        d = self.defaults
        first = self.port_first or int(d['port_base']) or self.usual_port_first()
        return first, first + int(d['port_block']) * (len(self.lanes) + 2 * len(self.steps) + 4)

    def usual_port_first(self, shift=0):
        """Without port_base: one of eight blocks of 5,000 ports from 20000, worked out from the repo and the
        round, so the same round gets the same ports each run; `shift` gives the others in turn."""
        return 20000 + (zlib.crc32(self.key.encode()) + shift) % 8 * 5000

    def _rem(self, k):
        if k not in self.rem:
            self.rem[k] = 1 + max((self._rem(s) for s in self.succ[k]), default=0)
        return self.rem[k]

    def _level(self, k):
        if k not in self.level:
            self.level[k] = 1 + max((self._level(n) for n in self.steps[k].needs), default=-1)
        return self.level[k]

    def priority(self, sid):
        """Steps that need you first, then the longest chain still ahead, then steps the target needs,
        then file order."""
        s = self.steps[sid]
        return (0 if s.gate else 1, -self.rem[sid], 0 if sid in self.for_target else 1, s.index)

    def is_last_in_lane(self, sid):
        return self.lanes[self.steps[sid].lane][-1] == sid

    def is_first_in_lane(self, sid):
        return self.lanes[self.steps[sid].lane][0] == sid

    def cross_needs(self, sid):
        s = self.steps[sid]
        return [n for n in s.needs if self.steps[n].lane != s.lane]

    def critical_path(self):
        start = min((k for k in self.steps if not self.steps[k].needs),
                    key=lambda k: (-self.rem[k], self.steps[k].index))
        path = [start]
        while self.succ[path[-1]]:
            path.append(max(self.succ[path[-1]],
                            key=lambda k: (self.rem[k], k in self.for_target, -self.steps[k].index)))
        return path

    def simulate(self, sessions):
        """The run order if every step took one round and the user approved at once."""
        done, rounds = set(), []
        while len(done) < len(self.steps):
            ready = sorted((k for k in self.steps if k not in done and all(n in done for n in self.steps[k].needs)),
                           key=self.priority)
            rounds.append((ready[:sessions], ready[sessions:]))
            done |= set(ready[:sessions])
        return rounds

    def width(self):
        """The most steps ever ready at once, with sessions to spare."""
        return max((len(go) for go, _ in self.simulate(len(self.steps))), default=0)

    def mermaid(self):
        out = ['flowchart TB']
        for s in sorted(self.steps.values(), key=lambda s: s.index):
            out.append(f'  {s.id}["<b>{s.id}</b> {s.title}<br/><small>{s.lane}</small>"]')
        for s in self.steps.values():
            for n in s.needs:
                arrow = '-->' if self.steps[n].lane == s.lane else '-.->'
                out.append(f'  {n} {arrow} {s.id}')
        gated = [s.id for s in self.steps.values() if s.gate]
        if gated:
            out += ['  classDef you stroke-width:3px', f'  class {",".join(gated)} you']
        return '\n'.join(out)


def read_toml(path: Path) -> dict:
    with open(path, 'rb') as f:
        return tomllib.load(f)


def repo_config(repo: Path | None) -> dict:
    p = Path(repo) / CONFIG_DIR / 'config.toml' if repo else None
    return read_toml(p) if p and p.exists() else {}


def round_name_for(path: Path, cfg: dict) -> str:
    """A graph file's round: its `round` setting, else the folder it is in (tools/workflow/<round>/graph.toml),
    else its file name (qol.toml)."""
    name = (cfg.get('defaults') or {}).get('round')
    if name:
        return name
    path = Path(path)
    return path.parent.name if path.name == 'graph.toml' else path.stem


def load_graph(path: Path, repo: Path | None = None) -> Graph:
    """A round's graph, on top of the repo's config.toml when repo is given."""
    cfg = read_toml(path)
    g = Graph(cfg, repo_config(repo), round_name_for(path, cfg).lower())
    g.path = Path(path).resolve()
    if repo is not None:
        g.key = f'{Path(repo).resolve()}|{g.round}'
    return g


def find_rounds(repo: Path) -> dict[str, Path]:
    """The repo's rounds: each folder of tools/workflow/ with a graph.toml in it."""
    root = Path(repo) / CONFIG_DIR
    return {p.parent.name: p for p in sorted(root.glob('*/graph.toml'))} if root.exists() else {}


def newest_round(repo: Path) -> str | None:
    """The round last worked on: the one whose records changed last, else whose graph did."""
    rounds = find_rounds(repo)

    def touched(name):
        recs = [Path(repo) / RECORDS_DIR / name / f for f in ('events.jsonl', 'state.json')]
        return max([p.stat().st_mtime for p in recs if p.exists()] or [0]), rounds[name].stat().st_mtime

    return max(rounds, key=touched) if rounds else None


# --------------------------------------------------------------------------- processes and git

@dataclass
class Proc:
    rc: int
    out: str
    err: str
    timed_out: bool


def kill_group(pid, sig=signal.SIGTERM):
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def group_alive(pid):
    """Some process in the group pid leads is still running."""
    try:
        os.killpg(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def started_at(pid):
    """The process's start time as ps prints it: with the pid, it names one process even after a reboot."""
    r = subprocess.run(['ps', '-o', 'lstart=', '-p', str(pid)], capture_output=True, text=True)
    return r.stdout.strip()


async def run_process(argv, *, cwd, stdin=None, env=None, timeout=None, out_path=None, err_path=None,
                      shell=False, on_start=None, on_exit=None, on_line=None) -> Proc:
    """Run a command in its own process group, teeing its output to files. Killed as a group on timeout.
    on_line, if given, sees each line of its output as it comes."""
    kw = dict(cwd=str(cwd), stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
              stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env, start_new_session=True)
    if shell:
        proc = await asyncio.create_subprocess_shell(argv, **kw)
    else:
        proc = await asyncio.create_subprocess_exec(*argv, **kw)
    if on_start:
        on_start(proc.pid)
    outs, errs = [], []

    async def feed():
        if stdin is not None:
            try:
                proc.stdin.write(stdin.encode())
                await proc.stdin.drain()
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                pass

    async def pump(stream, path, buf, on_line=None):
        fh = open(path, 'ab') if path else None
        rest = b''
        try:
            while chunk := await stream.read(65536):
                buf.append(chunk)
                if fh:
                    fh.write(chunk)
                    fh.flush()
                if on_line:
                    *lines, rest = (rest + chunk).split(b'\n')
                    for line in lines:
                        try:
                            on_line(line)
                        except Exception:  # a reader's bug mustn't lose the output
                            traceback.print_exc()
        finally:
            if fh:
                fh.close()

    timed_out = False
    try:
        await asyncio.wait_for(asyncio.gather(feed(), pump(proc.stdout, out_path, outs, on_line),
                                              pump(proc.stderr, err_path or out_path, errs), proc.wait()), timeout)
    except asyncio.TimeoutError:
        timed_out = True
        await stop_process(proc)
    except asyncio.CancelledError:
        kill_group(proc.pid)
        raise
    finally:
        if on_exit:
            on_exit(proc.pid)
    return Proc(proc.returncode if proc.returncode is not None else -1,
                b''.join(outs).decode(errors='replace'), b''.join(errs).decode(errors='replace'), timed_out)


async def stop_process(proc):
    kill_group(proc.pid)
    try:
        await asyncio.wait_for(proc.wait(), 10)
    except asyncio.TimeoutError:
        kill_group(proc.pid, signal.SIGKILL)
        await proc.wait()


def git(*args, cwd, check=True) -> subprocess.CompletedProcess:
    r = subprocess.run(['git', *args], cwd=str(cwd), capture_output=True, text=True)
    if check and r.returncode != 0:
        raise StepFailure(f'git {" ".join(args)} failed in {cwd}: {(r.stderr or r.stdout).strip()}')
    return r


def head(cwd):
    return git('rev-parse', 'HEAD', cwd=cwd).stdout.strip()


def dirty(cwd):
    return bool(git('status', '--porcelain', cwd=cwd).stdout.strip())


def changed(cwd):
    """Uncommitted changes to tracked files (new files a check or a build left don't count)."""
    return bool(git('status', '--porcelain', '--untracked-files=no', cwd=cwd).stdout.strip())


def is_ancestor(a, b, cwd):
    return git('merge-base', '--is-ancestor', a, b, cwd=cwd, check=False).returncode == 0


def branch_exists(name, cwd):
    return git('rev-parse', '--verify', '--quiet', f'refs/heads/{name}', cwd=cwd, check=False).returncode == 0


def merging(cwd):
    return git('rev-parse', '-q', '--verify', 'MERGE_HEAD', cwd=cwd, check=False).returncode == 0


def conflicted_files(cwd):
    return git('diff', '--name-only', '--diff-filter=U', cwd=cwd).stdout.split()


def tail(text, n=4000):
    return text if len(text) <= n else '...\n' + text[-n:]


# --------------------------------------------------------------------------- scheduling

class Slots:
    """At most n holders at once; waiters are served by priority, lowest first. A free slot is handed
    out a turn of the event loop after it is asked for, so requests that arrive together (steps one
    finished step made ready) are served by priority too, not in the order they ran."""

    def __init__(self, n):
        self.free = n
        self.waiters = []
        self.seq = itertools.count()
        self.handing = False

    def hand_out(self):
        self.handing = False
        while self.free > 0 and self.waiters:
            _, _, fut = heapq.heappop(self.waiters)
            if not fut.done():
                self.free -= 1
                fut.set_result(None)

    def soon(self):
        if not self.handing:
            self.handing = True
            asyncio.get_running_loop().call_soon(self.hand_out)

    async def acquire(self, prio):
        fut = asyncio.get_running_loop().create_future()
        heapq.heappush(self.waiters, (prio, next(self.seq), fut))
        self.soon()
        try:
            await fut
        except asyncio.CancelledError:
            if fut.done() and not fut.cancelled():
                self.release()
            raise

    def release(self):
        self.free += 1
        if self.waiters:
            self.soon()


class PrioLock:
    """A lock its waiters get by priority, lowest first: `async with lock(prio):`. The merge lock is one,
    so steps that become ready together take their turn at it, and then at the sessions, in the
    graph's priority order."""

    def __init__(self):
        self.slots = Slots(1)

    @contextlib.asynccontextmanager
    async def __call__(self, prio=MERGE_PRIO):
        await self.slots.acquire(prio)
        try:
            yield
        finally:
            self.slots.release()


@dataclass
class Turn:
    started: bool = False
    structured: dict | None = None
    error: str = ''
    limit: bool = False
    reset: float | None = None
    timed_out: bool = False


class Work:
    """What sessions, checks and audits act on: a step, a merge, or a catch-up audit.

    st is the persisted dict for it (a step's entry, a merge's entry, or a step's catch-up entry)."""

    def __init__(self, key, st, cwd, *, step=None, prio, effort, checks, log_dir, env, context,
                 rescuable=False, required=lambda: [], escalation=None, model=None):
        self.key, self.st, self.cwd, self.step = key, st, Path(cwd), step
        self.model = model  # the model its sessions start on; None is the run's
        self.mode = None    # a permission mode of its own: plan, for a Claude session auditing read-only
        self.prio, self.effort, self.checks = prio, effort, checks
        self.log_dir, self.env, self.context = log_dir, env, context
        self.rescuable, self.required = rescuable, required
        # what the escalation session is told: what it takes over, what to read, who tried, what to look at
        self.escalation = escalation or (lambda: dict(what=key, read='the project\'s rules', tries='the session before you',
                                                      look='`git log` and `git status`'))
        log_dir.mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------- the orchestrator

class Orchestrator:
    def __init__(self, repo: Path, graph, *, sessions=None, only=None, model=None, codex_budget=None):
        """graph is a Graph, or a graph file's path, read on top of the repo's tools/workflow/config.toml."""
        self.repo = Path(repo)
        self.graph = graph if isinstance(graph, Graph) else load_graph(graph, self.repo)
        d = self.d = self.graph.defaults
        self.round = self.graph.round
        self.plan_doc = d['plan'] or str(CONFIG_DIR / self.round / 'plan.md')
        self.project = d['project'] or self.repo.name
        self.dir = self.repo / RECORDS_DIR / self.round
        for sub in ('runs', 'approvals', 'retries', 'lanes', 'requests'):
            (self.dir / sub).mkdir(parents=True, exist_ok=True)
        self.state_path = self.dir / 'state.json'
        self.load_state()
        root = self.repo / d['worktree_root'] if d['worktree_root'] else \
            self.repo.parent / f'{self.repo.name}.worktrees'
        self.wt_root = (root / self.round).resolve()
        self.branch = d['branch'] or f'workflow/{self.round}'   # the round's feature branch
        self.base = d['base'] or self.meta.get('base') or ''     # set by ensure_feature at the first run
        self.feature = self.wt_root / 'feature'                  # the feature branch's worktree
        self.sessions = int(d['sessions']) if sessions is None else sessions
        self.slots = Slots(self.sessions)
        self.codex_slots = Slots(int(d['codex_parallel']))
        self.check_slots = Slots(self.sessions)  # check suites at once: no more than sessions
        self.merge_lock = PrioLock()
        self.run_model = model                   # `run --model`: builds the steps that name no model
        self.model = model or d['model']
        self.run_budget = codex_budget           # `run --codex-budget`: audits of steps that set no budget
        self.esc_model = d['escalate_model']     # empty turns escalation off
        self.esc_effort = d['escalate_effort']
        self.codex = None                        # (model, effort, why): resolve_codex, when first needed
        self.claude_cmd = shlex.split(os.environ.get('WORKFLOW_CLAUDE', 'claude'))
        self.codex_cmd = shlex.split(os.environ.get('WORKFLOW_CODEX', 'codex'))
        self.poll = float(d['poll_seconds'])
        self.only = only
        self.finished: dict[str, asyncio.Event] = {}
        self.steps_over = False
        self.lane_index = {lane: i for i, lane in enumerate(self.graph.lanes)}
        self.calls = itertools.count(1)
        self.deadline = None          # when the time budget ends
        self.time_up = False
        self.audit_tasks: dict[str, asyncio.Task] = {}
        self.fix_task: asyncio.Task | None = None
        self.told = set()             # things the run has told you once
        self.ending = False           # nothing is left: the background loops finish
        self.idle_since = None
        self.api_billing = False      # the sessions may run on an API key
        self.goal = None              # a spend goal (D14): usd, by, max_sessions
        self.login_check = True       # ask `claude auth status` before the run
        self.run_tag = int(time.time())  # marks this run's readings of the window
        self.billing_stopped = False  # this run stopped for one
        self.load_at = None           # when sample_load last ran
        self.run_windows = set()      # the five-hour windows this run used
        self.login = None             # what `claude auth status` said before the run
        self.ids = [k for k in self.graph.steps if only is None or k in only]
        self.run_lock = None          # the open file whose lock says this run is going

    def codex_settings(self):
        """(model, effort, why) for Codex's audits, worked out once per run."""
        if self.codex is None:
            self.codex = resolve_codex(self.d['codex_model'], self.d['codex_effort'])
        return self.codex

    def command(self, *args):
        """A command line for you to run against this round."""
        return command_line(self.repo, self.graph, *args)

    def codex_budget_for(self, s: Step | None):
        """Codex calls for an audit: the step's own budget, else the run's, else the round's."""
        if s is not None and s.codex_budget is not None:
            return s.codex_budget
        return self.run_budget if self.run_budget is not None else int(self.d['codex_budget'])

    # ---- state

    def load_state(self):
        data = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}
        self.steps = data.get('steps', {})
        self.lanes = data.get('lanes', {})
        self.meta = data.get('meta', {})
        for sid in self.graph.steps:
            self.steps.setdefault(sid, {'state': WAITING})
        for job in self.meta.get('audits', {}).values():
            job.setdefault('kind', 'step')  # the old orchestrator's records audited only steps, and said no kind

    def save(self):
        tmp = self.state_path.with_suffix('.tmp')
        tmp.write_text(json.dumps({'steps': self.steps, 'lanes': self.lanes, 'meta': self.meta}, indent=1))
        os.replace(tmp, self.state_path)

    def event(self, key, what, detail='', notify=False):
        rec = {'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'step': key, 'event': what, 'detail': detail,
               **({'notify': True} if notify else {})}  # Claude, watching the run, sends these to your phone
        with open(self.dir / 'events.jsonl', 'a') as f:
            f.write(json.dumps(rec) + '\n')
        print(f'[{rec["at"]}] {key}: {what}' + (f' ({detail})' if detail else ''), flush=True)
        if notify and self.d.get('notify', True) and os.environ.get('WORKFLOW_NOTIFY', '1') != '0':
            msg = f'{key}: {what}' + (f'. {detail}' if detail else '')
            subprocess.run(['osascript', '-e',
                            f'display notification {json.dumps(msg[:200], ensure_ascii=False)} with title '
                            f'"Workflow: {self.round}"'],
                           capture_output=True)

    def set_state(self, sid, state, **extra):
        st = self.steps[sid]
        st['state'] = state
        st.update(extra)
        self.save()

    # ---- processes

    def track(self, pid):
        self.meta.setdefault('pids', {})[str(pid)] = started_at(pid)
        self.save()

    def untrack(self, pid):
        self.meta.get('pids', {}).pop(str(pid), None)
        self.save()

    async def proc(self, argv, **kw):
        return await run_process(argv, on_start=self.track, on_exit=self.untrack, **kw)

    def kill_orphans(self):
        """Stop the sessions, audits and checks a killed run left behind, checking each is the same process."""
        for pid_s, when in list(self.meta.get('pids', {}).items()):
            pid = int(pid_s)
            if when and alive(pid) and started_at(pid) == when:
                kill_group(pid)
                for _ in range(50):
                    if not alive(pid):
                        break
                    time.sleep(0.1)
                kill_group(pid, signal.SIGKILL)
                self.event('run', 'stopped a process left over from the last run', pid_s)
        self.meta['pids'] = {}
        self.save()

    def stop_children(self, wait=5):
        """Stop every process the run started, as a group: TERM, then KILL for a group still going after
        wait seconds. A process that outlives even that stays on record, so the next run stops it."""
        pids = [int(p) for p in self.meta.get('pids', {})]
        for pid in pids:
            kill_group(pid)
        end = time.time() + wait
        while time.time() < end and any(group_alive(p) for p in pids):
            time.sleep(0.1)
        for pid in pids:
            if group_alive(pid):
                kill_group(pid, signal.SIGKILL)
        end = time.time() + 2
        while time.time() < end and any(alive(p) for p in pids):
            time.sleep(0.05)
        self.meta['pids'] = {p: t for p, t in self.meta.get('pids', {}).items() if alive(int(p))}

    def shutdown(self):
        self.dump_tasks()
        self.stop_children()
        self.end_run('interrupted (Ctrl-C or a signal)')
        self.save()
        print('\nstopped; run again to continue', flush=True)
        os._exit(130)

    def dump_tasks(self):
        """Where every task of an interrupted run was waiting, in runs/stacks-<time>.txt: a run that hangs
        can then be read after it is stopped."""
        try:
            path = self.dir / 'runs' / f'stacks-{time.strftime("%m%d-%H%M%S")}.txt'
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, 'w') as f:
                for t in asyncio.all_tasks():
                    f.write(f'--- {t.get_name()}\n')
                    t.print_stack(limit=12, file=f)
                    f.write('\n')
        except Exception:  # it mustn't stand in the way of stopping
            traceback.print_exc()

    def stopping(self):
        return self.time_up or (self.deadline is not None and time.time() >= self.deadline) or \
            (self.dir / 'STOP').exists()

    def check_stop(self):
        if self.stopping():
            raise StopRequested()

    # ---- environment and prompts

    def lane_path(self, lane):
        return self.wt_root / 'lanes' / lane

    def lane_branch(self, lane):
        return f'{self.round}/lane/{lane}'

    def step_ref(self, sid):
        return f'refs/workflow/{self.round}/steps/{sid}'

    def branch_of(self, target: Path):
        """The branch a worktree the run made has checked out."""
        return self.branch if Path(target) == self.feature else self.lane_branch(Path(target).name)

    def port_for(self, lane):
        idx = self.lane_index.setdefault(lane, len(self.lane_index))  # audits and fixes get their own ports
        return self.graph.port_span()[0] + idx * int(self.d['port_block'])

    def env_for(self, key, lane):
        """What a session, a check or a Codex call runs with: an environment built here, not this process's,
        which may be a Claude Code session's, with its CLAUDE_CODE_* variables, or hold an API key. Then the
        lane's own variables, and git set up so nothing can be pushed."""
        env = clean_env(os.environ, self.d['env_pass'], self.api_billing)
        port, lane_dir = self.port_for(lane), self.dir / 'lanes' / lane
        vals = dict(port=port, lane_dir=lane_dir, lane=lane, step=key, round=self.round)
        for k, v in self.d['lane_env'].items():
            env[k] = re.sub(r'\{(\w+)\}', lambda m: str(vals[m[1]]) if m[1] in vals else m[0], str(v))
        env.update(WORKFLOW_STEP=key, WORKFLOW_LANE=lane, WORKFLOW_ROUND=self.round,
                   WORKFLOW_PORT_BASE=str(port), WORKFLOW_LANE_DIR=str(lane_dir))
        env.update(no_push_env(env))
        return env

    def doc(self, kind, name=None):
        """Where a session writes or reads a record: a step's note, a spike's report, an audit's record, or
        the round's known issues and design changes."""
        d = self.d
        return {'note': f'{d["step_notes"]}/{name}.md', 'spike': f'{d["spikes"]}/{name}.md',
                'instructions': f'{d["step_notes"]}/{name}-instructions.md', 'audit': f'{d["audits"]}/{name}.md',
                'known': d['known_issues'], 'changes': d['design_changes']}[kind]

    @functools.cached_property
    def prompt_vals(self):
        """What every prompt may say about the project: its name, the docs to read and not to edit, and
        what not to do."""
        d = self.d
        frozen = [x for x in dict.fromkeys([d['design'], self.plan_doc, *d['frozen']]) if x]
        writers = [k for k, s in self.graph.steps.items() if s.kind in WRITER_KINDS]
        protected = list(d['protected'])
        rule = (f"; and don't change {' or '.join(protected)} unless this is one of {', '.join(writers) or 'none'} "
                '(the foundation and the meeting steps)') if protected else ''
        design = d['design'] if d['design'] and d['design'] != self.plan_doc else ''
        return dict(
            project=self.project, plan_doc=self.plan_doc, feature_branch=self.branch, step_notes=d['step_notes'],
            intent_docs=self.plan_doc + (f' and {design}' if design else ''),
            private_dir=f'~/.workflow-private/{self.repo.name}/{self.round}',
            protected_merge=(f' Where something in {" or ".join(protected)} conflicts, keep what both sides need.'
                             if protected else ''),
            rules_read=f'- {d["rules"]}, the project\'s rules\n' if d['rules'] else '',
            rules_doc=d['rules'] or 'the project\'s rules',
            design_changes=self.doc('changes'), known_issues=self.doc('known'),
            design_changes_read=(f'- {self.doc("changes")}, if it exists: changes to decisions that spikes '
                                 'recommended; where one covers a decision you build, build to the change\n'),
            protected_docs=', '.join(frozen[:-1]) + (' or ' if len(frozen) > 1 else '') + frozen[-1],
            meeting_steps=', '.join(writers) or 'none',
            dont=(f"Don't push; don't edit {', '.join(frozen[:-1]) + (' or ' if len(frozen) > 1 else '') + frozen[-1]}; "
                  f"don't touch other worktrees or the main checkout; don't run codex{rule}."))

    def template(self, name, **vals):
        """A prompt: the round's own (tools/workflow/<round>/prompts/<name>), else the repo's
        (tools/workflow/prompts/<name>), else the skill's, with the round's values filled in."""
        for folder in (self.repo / CONFIG_DIR / self.round / 'prompts', self.repo / CONFIG_DIR / 'prompts',
                       SCRIPT_DIR / 'prompts'):
            if (folder / name).is_file():
                text = (folder / name).read_text()
                break
        for k, v in self.prompt_vals.items():
            vals.setdefault(k, v)
        return string.Template(text).safe_substitute({k: str(v) for k, v in vals.items()})

    def design_of(self, s: Step | None):
        """The decisions a step builds, as a session reads them: 'main.md, decisions D1, D2', or ''."""
        if s is None or not s.design:
            return ''
        return f'{self.d["design"] or self.plan_doc}, decisions {", ".join(s.design)}'

    def lane_env_text(self, key, lane):
        port, block = self.port_for(lane), int(self.d['port_block'])
        env = self.env_for(key, lane)
        if self.d['lane_env']:
            lines = '\n'.join(f'- `{k}` = `{env[k]}`' + (f' (the {block} ports from it are yours)'
                                                       if env[k] == str(port) else '')
                              for k in self.d['lane_env'])
            return ('Other lanes run their tests at the same time as yours. Your lane has its own values, so '
                    f'nothing collides; use them, never fixed ports or shared folders:\n{lines}\n')
        return ('Other lanes run their tests at the same time as yours. If a test needs ports or a folder of its '
                f'own, take ports from WORKFLOW_PORT_BASE ({port}, and the {block - 1} after it) and folders under '
                f'WORKFLOW_LANE_DIR, never fixed ones.\n')

    def step_vals(self, s: Step, cwd):
        handoffs = '\n'.join(f'  - {self.doc("note", n)}, from {n} ({self.graph.steps[n].title})' for n in s.needs)
        design = self.design_of(s)
        read = (self.prompt_vals['rules_read'] + f'- {self.plan_doc}, step {s.id}: what to build and when it\'s done\n' +
                (f'- {design}: the design it builds\n' if design else '') + self.prompt_vals['design_changes_read'])
        spike = s.kind == 'spike'
        records = f'{self.doc("spike", s.id)} and {self.doc("note", s.id)}' if spike else self.doc('note', s.id)
        verdicts = (' For each design decision it touches, say whether it is confirmed, at risk or overturned, and '
                    f'if one is overturned, write the change you recommend in {self.doc("changes")}.') if spike else ''
        return dict(id=s.id, title=s.title, lane=s.lane, worktree=cwd, branch=self.lane_branch(s.lane),
                    records=records, verdicts=verdicts,
                    design=design or '(none named)', read_first=read.rstrip('\n'),
                    handoffs=handoffs or '  - (no earlier steps)', note_path=self.doc('note', s.id),
                    checks='\n'.join(f'- `{c}`' for c in s.checks) or '- (none)',
                    lane_env=self.lane_env_text(s.id, s.lane), kind_notes=self.kind_notes(s))

    def kind_notes(self, s: Step):
        spike = s.kind == 'spike'
        records = dict(records=f'{self.doc("spike", s.id)} and {self.doc("note", s.id)}' if spike else
                       self.doc('note', s.id),
                       verdicts=(' For each design decision the spike touches, say whether it is confirmed, at risk '
                                 'or overturned.') if spike else '')
        parts = []
        st = self.steps.get(s.id) or {}
        if s.kind == 'spike':
            parts.append(self.template('spike.md', id=s.id, report=self.doc('spike', s.id)))
        if s.gate == 'after' and st.get('approved'):  # a fresh session after what you did: your results go in
            parts.append(self.template('gate-approved.md', id=s.id, note=st.get('note') or '(none)', **records))
        elif s.gate == 'after':
            parts.append(self.template('gate-after.md', id=s.id, instructions=self.doc('instructions', s.id),
                                       what=s.notes or 'its entry in the plan says what.', **records))
        if s.notes and s.gate != 'after':
            parts.append(s.notes)
        return '\n\n'.join(parts)

    # ---- sessions

    async def claude_turn(self, w: Work, *, role, prompt, resume, schema, effort, model) -> Turn:
        session = w.st['session']
        argv = [*self.claude_cmd, '-p', '--model', model, '--effort', effort,
                '--permission-mode', w.mode or self.d['permission_mode'], '--output-format', 'stream-json',
                '--verbose', '--json-schema', json.dumps(schema)]
        if self.d.get('mcp_isolation', True):
            argv += ['--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}']
        argv += list(self.d.get('claude_args', []))
        argv += ['--resume', session] if resume else ['--session-id', session]
        base = w.log_dir / f'claude-{time.strftime("%m%d-%H%M%S")}-{next(self.calls)}-{role}'

        def live(line):  # a session on an API key stops new turns as it starts, not when its turn ends
            if b'apiKeySource' in line:
                try:
                    m = json.loads(line)
                except ValueError:
                    return
                if isinstance(m, dict) and m.get('type') == 'system' and m.get('subtype') == 'init' and \
                        m.get('apiKeySource') not in (None, 'none'):
                    self.wrong_billing(m['apiKeySource'])

        p = await self.proc(argv, cwd=w.cwd, stdin=prompt, env=dict(w.env, WORKFLOW_ROLE=role),
                            timeout=float(self.d.get('session_timeout_minutes', 180)) * 60,
                            out_path=base.with_suffix('.jsonl'), err_path=base.with_suffix('.stderr'), on_line=live)
        t = Turn(started=resume)
        result, rejected = None, False
        for line in p.out.splitlines():
            try:
                m = json.loads(line)
            except ValueError:
                continue
            kind = m.get('type')
            if kind == 'system' and m.get('subtype') == 'init':
                t.started = True
                if m.get('apiKeySource') not in (None, 'none'):
                    self.wrong_billing(m['apiKeySource'])
            elif kind == 'rate_limit_event':
                info = m.get('rate_limit_info') or {}
                self.meta['claude_limit'] = dict(info, seen_at=time.time())
                self.note_window(info, iso_time(m.get('written_at')))
                if info.get('isUsingOverage') and not self.api_billing and not self.goal:
                    self.no_overage(info)  # a spend goal allows extra usage for its run (D14)
                if info.get('status') == 'rejected':
                    rejected = True
                    t.reset = info.get('resetsAt') or t.reset
            elif kind == 'result':  # one call may send several, each with its own usage: all count
                result = m
        self.note_turns(read_turns(p.out.splitlines()), key=w.key, step=w.step.id if w.step else None, role=role,
                        model=model, effort=effort, resumed=resume, file=base.with_suffix('.jsonl'))
        if p.timed_out:
            t.timed_out = True
            return t
        if result and not result.get('is_error') and result.get('subtype') == 'success':
            answer = result.get('structured_output')
            if answer is None:
                try:
                    answer = json.loads(result.get('result') or '')
                except ValueError:
                    pass
            if fits(answer, schema):
                t.structured = answer
                return t
            t.error = 'the session ended without the structured answer it was asked for: ' + \
                tail(str(result.get('result') or ''), 300)
            return t
        text = '\n'.join([str((result or {}).get('result') or ''), *map(str, (result or {}).get('errors') or [])])
        t.error = tail((text + '\n' + p.err).strip(), 800) or f'exit {p.rc}'
        t.limit = rejected or (result or {}).get('api_error_status') == 429 or \
            bool(LIMIT_RE.search(text + '\n' + p.err[-4000:]))
        return t

    def note_turns(self, turns, *, key, step, role, model, effort, resumed, file):
        """A call's Claude turns (read_turns): a line in the ledger for each model each turn used and each billing it
        ran under, and the totals the page shows, by model, by piece of work and by five-hour window. A call that
        sent several results (a retry of its structured answer, say) counts each; a turn cut off before its result
        is booked at its messages' list price, and what it really spent is booked back to it once its session
        reports again (book_turn). The cost is at API prices, as Claude Code reports it, not what a subscription
        charges."""
        totals = self.meta.setdefault('session_totals', {})  # each session's running total_cost_usd
        cut_offs = self.meta.setdefault('cut_offs', {})       # each session's turns that ended without a result
        rel = os.path.relpath(file, self.dir)
        now = round(time.time(), 3)
        lines = []
        for i, turn in enumerate(turns):
            where = dict(key=key, step=step, role=role, at=round(now + i * 0.001, 3), file=rel)
            for line in book_turn(turn, totals, cut_offs, model, resumed or i > 0, where):
                lines.append((dict(where, **(line.pop('to', None) or {})), line))
        if not lines:
            return
        usage = self.meta.setdefault('usage', {})
        by = usage.setdefault('by_key', {})
        win = self.current_window() or self.pending_window()
        win['turns'] = win.get('turns', 0) + sum(1 for t in turns if t['result'] or t['msgs'])
        for place, line in lines:
            m, toks, cost = line['model'], line['toks'], line['cost']
            tot = usage.setdefault('claude', {}).setdefault(m, {})
            for k, v in (('turns', 1), ('cost', cost), ('input', toks['input']), ('output', toks['output']),
                         ('cache_read', toks['cache_read']), ('cache_write', toks['cache_write'])):
                tot[k] = round(tot.get(k, 0) + v, 4)
            by[place['key']] = round(by.get(place['key'], 0) + cost, 4)
            win['cost'] = round(win.get('cost', 0) + cost, 4)
            if (run := self.meta.get('run')) and run.get('pid') == os.getpid():  # this run's, for its spend goal
                run['spent'] = round(run.get('spent', 0) + cost, 4)
                if line['billing'] == 'extra':
                    run['extra'] = round(run.get('extra', 0) + cost, 4)
            flags = {k: True for k in ('cut_off', 'estimated', 'unreported') if line.get(k)}
            self.ledger(at=place['at'], kind='claude', key=place['key'], step=place['step'], role=place['role'],
                        model=m, effort=effort, session=line['session'], resumed=resumed, billing=line['billing'],
                        cost=cost, **toks, secs=line['secs'], ok=line['ok'], file=place.get('file', rel), **flags)
        self.save()

    def book_strays(self):
        """Book the Claude turns no ledger line names: a call the last run was stopped, killed or crashed in, whose
        session never sent its result. Only transcripts written since the ledger began naming them."""
        since = self.meta.setdefault('booking_files_since', time.time())
        named = set()
        ledger = self.dir / 'usage.jsonl'
        if ledger.exists():
            for line in ledger.read_text().splitlines():
                try:
                    named.add(json.loads(line).get('file'))
                except ValueError:
                    pass
        for path in sorted(self.dir.glob('runs/*/claude-*.jsonl'), key=lambda p: p.stat().st_mtime):
            rel = os.path.relpath(path, self.dir)
            if rel in named or path.stat().st_mtime < since or not (m := CLAUDE_FILE_RE.search(path.name)):
                continue
            turns = read_turns(path.read_text(errors='replace').splitlines())
            if turns:
                key = path.parent.name
                session = turns[0]['session']
                self.note_turns(turns, key=key, step=step_of(key, self.graph.steps), role=m[3], model=None,
                                effort=None, resumed=session in self.meta.get('session_totals', {}), file=path)
                self.event(key, 'booked a Claude turn the last run left without its result', rel)

    def ledger(self, **entry):
        """One line in .workflow/<round>/usage.jsonl, the record every cost and token figure is built from
        (D6): a Claude turn, or a Codex call."""
        entry = {'at': round(time.time(), 3), 'run': self.run_tag, **entry}
        with open(self.dir / 'usage.jsonl', 'a') as f:
            f.write(json.dumps(entry) + '\n')

    # ---- Claude's five-hour windows

    def wrong_billing(self, source):
        """A session ran on an API key, not your subscription: stop the run, unless it was started with
        --api-billing. `run` checks the login first; this catches what that check couldn't see."""
        if self.api_billing or self.billing_stopped:
            return
        self.billing_stopped = True
        self.meta['billing_stop'] = source
        self.save()
        (self.dir / 'STOP').write_text('a session ran on an API key\n')
        self.event('run', f'a session ran on an API key ({source}), not your Claude subscription: nothing new '
                          'starts. Unset it and run again, or run with --api-billing to use it', notify=True)

    def no_overage(self, info):
        """The five-hour window is used up and Claude Code has gone on to extra usage, which is billed
        beyond the subscription. New turns wait for the window's reset, as at its limit, unless the run
        has --api-billing. The turn under way finishes."""
        five = (info.get('unifiedWindows') or {}).get('five_hour') or {}
        until = float(five.get('resetsAt') or info.get('resetsAt') or time.time() + 900)
        first = time.time() >= self.meta.get('paused_until', 0)
        self.meta['paused_until'] = max(self.meta.get('paused_until', 0), until)
        self.save()
        if first:
            self.event('run', 'Claude Code went on to extra usage, billed beyond your plan: new Claude turns wait '
                              'until the window resets; Codex goes on', clock(until), notify=True)

    def check_login(self, until=None):
        """Before a run: the sessions would use your Claude subscription (`claude auth status` says
        claude.ai), not an API key or a cloud provider, unless the run was started with --api-billing.
        Returns why the run can't start, or None."""
        env = clean_env(os.environ, self.d['env_pass'], self.api_billing)  # what the sessions will run with
        held = sorted(k for k in os.environ if k.startswith(API_PREFIXES) and k not in env)
        if held and 'held' not in self.told:
            self.told.add('held')
            print(f'{", ".join(held)} {"is" if len(held) == 1 else "are"} set here but not passed to the sessions, '
                  'so they run on your subscription; pass --api-billing to bill the API instead.', flush=True)
        try:
            p = subprocess.run([*self.claude_cmd, 'auth', 'status', '--json'], capture_output=True, text=True,
                               timeout=60, env=env, cwd=self.repo, stdin=subprocess.DEVNULL)
            info = json.loads(p.stdout)
            if not isinstance(info, dict):
                raise ValueError(f'it answered {p.stdout.strip()[:100]!r}')
        except (OSError, subprocess.TimeoutExpired, ValueError) as e:
            if self.api_billing or not self.login_check:
                print(f"Couldn't ask Claude Code which login it uses ({e}); running anyway, as "
                      f"{'--api-billing' if self.api_billing else '--no-login-check'} says.", flush=True)
                return None
            return (f"Couldn't ask Claude Code which login it uses ({e}), so the run can't tell whether the "
                    'sessions would use your subscription. Check `claude auth status --json`, or pass '
                    '--no-login-check to go by what each session reports as it starts, which stops the run '
                    'if one is on an API key.')
        if not info.get('loggedIn'):
            return 'Claude Code is not signed in: run `claude`, then /login, and start the run again.'
        method = info.get('authMethod')
        self.login = self.meta['login'] = {'method': method, 'plan': info.get('subscriptionType'),
                                           'checked': time.time()}
        if method != 'claude.ai' and not self.api_billing:
            what = info.get('apiKeySource') or info.get('apiProvider') or method
            return (f'Claude Code would bill these sessions to {what} ({method}), not your Claude subscription. '
                    'Unset it (or sign in with `claude`, then /login) and start again, or pass --api-billing to '
                    'run on it anyway.')
        ends = iso_time(info.get('loginExpiresAt'))
        if until and ends and ends < until:
            print(f'Your claude.ai login expires at {day_clock(ends)}, before this run ends at {day_clock(until)}. '
                  'If sessions stop signing in, run `claude`, then /login; the run resumes them.', flush=True)
        return None

    def current_window(self, now=None):
        now = now or time.time()
        live = [w for w in self.meta.get('windows', {}).values() if w['resets_at'] - WINDOW <= now < w['resets_at']]
        return min(live, key=lambda w: w['resets_at']) if live else None

    def pending_window(self):
        """Where load goes before the run has read the window it is in: folded into it once it does."""
        return self.meta.setdefault('window_pending', dict(since=time.time(), secs=0, busy=0, cap=0, wait=0, paused=0))

    def note_window(self, info, when=None):
        """A reading of Claude's usage windows, kept for each five-hour window. Claude Code sends
        the five-hour and weekly windows' use as a fraction, under unifiedWindows, on a subscription;
        never on an API key."""
        t = when or time.time()
        wins = info.get('unifiedWindows') or {}
        five = wins.get('five_hour')
        if not five or not five.get('resetsAt'):
            cur = self.current_window(t)
            if cur and info.get('status') == 'rejected' and info.get('rateLimitType') in (None, 'five_hour'):
                cur.setdefault('limited_at', t)
            return
        R = int(float(five['resetsAt']))
        all_w = self.meta.setdefault('windows', {})
        w = all_w.get(str(R))
        if w is None:
            w = all_w[str(R)] = dict(resets_at=R, u=[], secs=0, busy=0, cap=0, wait=0, paused=0, sessions=[],
                                     turns=0, cost=0)
            pend = self.meta.pop('window_pending', None)
            if pend and pend.get('since', 0) >= R - WINDOW:
                for k in ('secs', 'busy', 'cap', 'wait', 'paused', 'turns', 'cost'):
                    w[k] = round(w.get(k, 0) + pend.get(k, 0), 4)
            for old in sorted(all_w, key=lambda k: all_w[k]['resets_at'])[:-30]:  # every window is kept; the
                all_w[old]['u'] = thin(all_w[old]['u'], 24)                        # older ones with fewer readings
        self.run_windows.add(str(R))
        if self.sessions not in w['sessions']:
            w['sessions'].append(self.sessions)
        u = five.get('utilization')
        if isinstance(u, (int, float)):
            w['u'].append([round(t, 1), round(float(u), 4), self.run_tag])
            w['u'].sort()
            if len(w['u']) > 240:  # keep the ends, thin the middle
                w['u'] = [w['u'][0], *w['u'][1:-1:2], w['u'][-1]]
        if five.get('status') == 'rejected':
            w.setdefault('limited_at', t)
        scopes = [v for v in ((info.get('usageScopes') or {}).get('others') or {}).values() if isinstance(v, dict)]
        if scopes:
            w['others'] = {'at': round(t, 1), 'used': max(float(v.get('utilization') or 0) for v in scopes),
                           'at_limit': any(v.get('at_limit') for v in scopes),
                           'resets_at': max(float(v.get('resets_at') or 0) for v in scopes) or None}
        week = wins.get('seven_day') or {}
        if isinstance(week.get('utilization'), (int, float)):
            pt = [round(t, 1), round(float(week['utilization']), 4)]
            r, was = float(week.get('resetsAt') or 0), float(w.get('week_resets_at') or 0)
            if not (r and was and r < was - 3600):  # else a late reading from before the week reset: left out
                if r and was and r > was + 3600:  # a new week began in this window: count from its start
                    w.pop('week_first', None)
                    w.pop('week_last', None)
                if 'week_first' not in w or pt < w['week_first']:
                    w['week_first'] = pt
                if 'week_last' not in w or pt > w['week_last']:
                    w['week_last'] = pt
                w['week_resets_at'] = week.get('resetsAt') or w.get('week_resets_at')
        if week.get('status') == 'rejected':
            w.setdefault('week_limited_at', t)

    def sample_load(self):
        """Each poll: how many sessions were busy, how many turns waited for one, and whether Claude was
        paused on its limit, added to the five-hour window the run is in."""
        now = time.time()
        last, self.load_at = self.load_at, now
        if last is None:
            return
        step = min(now - last, 60)  # a laptop asleep isn't time the run had
        win = self.current_window(now)
        if win is None:
            win = self.pending_window()
        else:
            self.run_windows.add(str(win['resets_at']))
        paused = now < self.meta.get('paused_until', 0)
        busy = len(self.meta.get('busy', {}).get('claude', {}))
        waiting = 0 if paused else sum(1 for _, _, f in self.slots.waiters if not f.done())
        win['secs'] = round(win.get('secs', 0) + step, 1)
        if self.api_billing or self.goal:
            win['spending'] = 'API billing' if self.api_billing else 'a spend goal'
        if paused:  # time on the limit counts in neither the busy sessions nor the slots (calibrate)
            win['paused'] = round(win.get('paused', 0) + step, 1)
        else:
            win['busy'] = round(win.get('busy', 0) + busy * step, 1)
            win['wait'] = round(win.get('wait', 0) + waiting * step, 1)
            win['cap'] = round(win.get('cap', 0) + self.sessions * step, 1)

    def window_report(self, keys=None):
        """calibrate() for each window, newest first."""
        wins = self.meta.get('windows', {})
        width = self.graph.width()
        keys = [k for k in (keys if keys is not None else wins) if k in wins]
        return [calibrate(wins[k], width=width) for k in sorted(keys, key=lambda k: -wins[k]['resets_at'])]

    def busy(self, kind, key, **info):
        self.meta.setdefault('busy', {}).setdefault(kind, {})[key] = dict(info, since=time.time())
        self.save()

    def idle_again(self, kind, key):
        self.meta.setdefault('busy', {}).setdefault(kind, {}).pop(key, None)
        self.save()

    @contextlib.contextmanager
    def waiting(self, st, kind):
        """Time a step (or an audit, or a fix) spends waiting rather than working, by what it waits for:
        Claude's limit, a free session or you (F-4)."""
        began = time.time()
        st['wait_now'] = [kind, began]
        try:
            yield
        finally:
            st.pop('wait_now', None)
            spent = time.time() - began
            if spent >= 1:
                waits = st.setdefault('waits', {})
                waits[kind] = round(waits.get(kind, 0) + spent, 1)

    def pace_goal(self):
        """With a spend goal: how the run's spending, at API prices, compares with the pace that reaches the
        goal by its time; and, while it's behind with work waiting for a session, one more session, at most
        every 10 minutes, up to the cap (D14). A goal, not a limit: nothing stops when it's reached."""
        g, run = self.goal, self.meta.get('run')
        if not g or not run:
            return
        now = time.time()
        spent = run.get('spent', 0)
        frac = min(1.0, max(0.0, (now - run['started']) / max(1.0, g['by'] - run['started'])))
        expected = g['usd'] * frac
        state = ('reached' if spent >= g['usd'] else 'behind' if spent < 0.9 * expected - 0.01 else
                 'ahead' if spent > 1.1 * expected + 0.01 else 'on pace')
        last = run.get('pace') or {}
        run['pace'] = {'spent': round(spent, 2), 'expected': round(expected, 2), 'state': state, 'at': round(now)}
        if state != last.get('state') or now - last.get('at', 0) >= 60:
            self.save()
        if state == 'reached' and 'goal' not in self.told:
            self.told.add('goal')
            self.event('run', f'the spend goal is reached: ${spent:.2f} of ${g["usd"]:.2f}; the run goes on, since '
                              'it is a goal, not a limit', notify=True)
        if state != 'behind' or now >= g['by'] or self.sessions >= g['max_sessions'] or self.time_up or \
                self.stopping() or now < self.meta.get('paused_until', 0) or \
                now - g.get('added_at', run['started']) < 600:
            return
        if not sum(1 for *_, f in self.slots.waiters if not f.done()):
            return  # no work waits for a session: another would sit idle
        self.sessions += 1
        self.slots.free += 1
        self.slots.soon()
        g['added_at'] = now
        run['sessions'] = self.sessions
        run['goal'] = dict(g)
        self.save()
        self.event('run', f'behind the spend goal (${spent:.2f}, against ${expected:.2f} by now): one more '
                          f'session, {self.sessions} at once' +
                          (', the most it may add' if self.sessions >= g['max_sessions'] else ''))

    async def wait_unpaused(self):
        while True:
            self.check_stop()
            until = self.meta.get('paused_until', 0)
            if time.time() >= until:
                return
            await asyncio.sleep(min(self.poll, max(0.05, until - time.time())))

    def new_session(self, w: Work, model=None, effort=None):
        w.st['session'] = str(uuid.uuid4())
        w.st['session_started'] = False
        w.st['session_model'] = model or w.model or self.model
        w.st['session_effort'] = effort or w.effort
        self.save()

    def escalated(self, w: Work, what):
        w.st.setdefault('escalations', []).append(what)
        self.save()
        self.event(w.key, f'{self.esc_model} resolved it', what)

    async def converse(self, w: Work, *, role, prompt, schema, effort=None, model=None, fresh=False,
                       fresh_prompt=None):
        """One turn in w's session, starting the session if needed, on the session's model and effort
        unless they're given.

        A turn the last run didn't finish is resumed with CONTINUE. Usage limits pause every new turn
        until the reset. A timeout resumes once, then a fresh session takes over with fresh_prompt (the
        prompt itself unless given); an error resumes once. Before giving up, the same session goes once
        more to the escalation model, so the run stops for the user only if that fails too."""
        fresh_prompt = prompt if fresh_prompt is None else fresh_prompt
        resuming = w.st.get('turn') == role and w.st.get('session')
        if resuming:
            prompt_now = resumed(prompt) if w.st.get('session_started') else prompt
        else:
            w.st.pop('escalated_turn', None)
            if fresh or not w.st.get('session'):
                self.new_session(w, model, effort)
            prompt_now = prompt
        model_now = model or w.st.get('session_model') or w.model or self.model
        effort_now = effort or w.st.get('session_effort') or w.effort
        timeouts = errors = fixes = 0
        escalated = bool(resuming and w.st.get('escalated_turn') == role)
        if escalated:  # a killed run had handed this turn to the escalation model: it stays there
            model_now = w.st.get('session_model') or self.esc_model
            effort_now = w.st.get('session_effort') or self.esc_effort
        while True:
            with self.waiting(w.st, 'limit'):
                await self.wait_unpaused()
            started = bool(w.st.get('session_started'))
            # a session under way goes ahead of new ones, except a P0 fix's, which waits behind every step
            prio = w.prio if w.prio == MERGE_PRIO or not started or w.prio[0] >= FOLLOWUP_PRIO[0] else (-1, *w.prio[1:])
            with self.waiting(w.st, 'session'):
                await self.slots.acquire(prio)
            try:
                self.check_stop()
                if time.time() < self.meta.get('paused_until', 0):
                    continue
                if w.st.get('turn') != role:  # from here the session may have the prompt: a rerun resumes it
                    w.st['turn'] = role
                    self.save()
                self.event(w.key, f'{role} turn' + (', resumed' if started else ', new session') +
                           ('' if model_now == self.model else f', on {model_now} at {effort_now}'))
                self.busy('claude', w.key, role=role, model=model_now, effort=effort_now)
                t = await self.claude_turn(w, role=role, prompt=prompt_now, resume=started, schema=schema,
                                           effort=effort_now, model=model_now)
            finally:
                self.idle_again('claude', w.key)
                self.slots.release()
            if t.started and not w.st.get('session_started'):
                w.st['session_started'] = True
                self.save()
            if t.structured is not None:
                w.st.pop('turn', None)
                w.st.pop('escalated_turn', None)
                self.save()
                if escalated:
                    self.escalated(w, f'the {role} turn')
                return t.structured
            if t.limit:
                until = float(t.reset) if t.reset else time.time() + 900
                first = time.time() >= self.meta.get('paused_until', 0)
                self.meta['paused_until'] = max(self.meta.get('paused_until', 0), until)
                self.save()
                self.event(w.key, 'Claude usage limit: new Claude turns wait until it resets; Codex goes on',
                           time.strftime('%H:%M:%S', time.localtime(until)), notify=first)
                prompt_now = resumed(prompt) if w.st.get('session_started') else prompt
                continue
            if not t.timed_out and fixes < 2 and NO_SESSION_RE.search(t.error):
                fixes += 1
                self.new_session(w, model_now, effort_now)
                prompt_now = prompt
                continue
            if not t.timed_out and fixes < 2 and SESSION_TAKEN_RE.search(t.error):
                fixes += 1
                w.st['session_started'] = True
                self.save()
                prompt_now = resumed(prompt)
                continue
            if t.timed_out:
                timeouts += 1
                self.event(w.key, f'{role} turn timed out', f'{timeouts} time(s)')
                if not escalated and timeouts == 1:
                    prompt_now = resumed(prompt) if w.st.get('session_started') else prompt
                    continue
                if not escalated and timeouts == 2:
                    self.new_session(w, model_now, effort_now)
                    prompt_now = fresh_prompt
                    continue
                why = f'the session timed out {timeouts} times'
            else:
                errors += 1
                self.event(w.key, f'{role} turn ended with an error', t.error[:200])
                if not escalated and errors == 1:
                    prompt_now = resumed(prompt) if w.st.get('session_started') else prompt
                    continue
                why = t.error[:300]
            if not escalated and self.esc_model and model_now != self.esc_model:
                escalated = True
                model_now, effort_now = self.esc_model, self.esc_effort
                w.st['session_model'], w.st['session_effort'] = model_now, effort_now
                w.st['escalated_turn'] = role
                self.save()
                self.event(w.key, f'{role} turn failed; {model_now} at {effort_now} takes it on before the run '
                                  f'stops for you', why[:150])
                prompt_now = resumed(prompt) if w.st.get('session_started') else prompt
                continue
            raise StepFailure(f'{role}: {why}')

    def commit_leftovers(self, w: Work):
        if not dirty(w.cwd):
            return
        if w.step and w.step.gate == 'after' and self.steps[w.step.id].get('approved'):  # you did something here,
            # maybe on your own accounts: only tracked files and the records are committed; anything else new is
            git('add', '-u', cwd=w.cwd)  # left for you to see
            records = [r for r in self.record_dirs() if (w.cwd / r).exists()]  # git adds nothing if one is missing
            if records:
                git('add', '--', *records, cwd=w.cwd, check=False)
            if left := git('ls-files', '--others', '--exclude-standard', cwd=w.cwd).stdout.split():
                self.event(w.key, 'new files left uncommitted, as the step ran on your accounts',
                           ' '.join(left)[:200], notify=True)
            if not git('diff', '--cached', '--quiet', cwd=w.cwd, check=False).returncode:
                return
        else:
            git('add', '-A', cwd=w.cwd)
        git('commit', '-q', '-m', f'{w.key}: changes the session left uncommitted', cwd=w.cwd)

    def commit_checked(self, w: Work):
        """The checks passed on the files as they are: commit the changes they made to tracked files
        (a package manager updating its lockfile, say), so the commit is what passed. New files they left,
        such as test reports, stay out."""
        if changed(w.cwd):
            git('commit', '-q', '-a', '-m', f'{w.key}: changes the checks made', cwd=w.cwd)

    # ---- checks

    async def run_checks(self, w: Work):
        cmds = []
        if self.d['setup'] and (not self.d['setup_when'] or (w.cwd / self.d['setup_when']).exists()):
            cmds += list(self.d['setup'])
        cmds += w.checks
        n = w.st['check_runs'] = int(w.st.get('check_runs', 0)) + 1
        log = w.log_dir / f'checks-{n}.log'
        logs, ok = [], True
        await self.check_slots.acquire(w.prio)
        try:
            for cmd in cmds:
                self.check_stop()
                p = await self.proc(cmd, cwd=w.cwd, env=w.env, shell=True, out_path=log,
                                    timeout=float(self.d.get('check_timeout_minutes', 30)) * 60)
                logs.append(f'$ {cmd}\n{p.out}{p.err}' + ('\n(timed out)' if p.timed_out else ''))
                if p.rc != 0 or p.timed_out:
                    ok = False
                    break
        finally:
            self.check_slots.release()
        missing = [f for f in w.required() if not (w.cwd / f).is_file() or not (w.cwd / f).stat().st_size]
        if missing:
            ok = False
            logs.append('These files are required and are missing or empty: ' + ', '.join(missing))
        return ok, tail('\n'.join(logs), 6000)

    async def checks_pass(self, w: Work, fix_context):
        """Run the checks. On failure: resume the session to fix them, fix_rounds times; then, for a step,
        a fresh session at rescue_effort; then a fresh session on the escalation model, resumed once for
        the next failure. False if they still fail, and the run stops for the user."""
        fix_rounds = int(self.d.get('fix_rounds', 2))
        stages = ['fix'] * fix_rounds + (['rescue'] if w.rescuable else []) + \
            (['escalate', 'escalate-fix'] if self.esc_model else [])
        while True:
            if w.st.get('check_stage') is None or w.st['check_stage'] >= len(stages):
                ok, out = await self.run_checks(w)
                if ok:
                    self.commit_checked(w)
                    if w.st.pop('escalated_checks', None):
                        self.escalated(w, 'the checks')
                    w.st['check_fixes'] = 0
                    self.save()
                    return True
                hist = w.st.setdefault('check_history', [])
                hist.append(out)
                del hist[:-4]
                fixes = w.st['check_fixes'] = int(w.st.get('check_fixes', 0)) + 1
                self.event(w.key, 'checks failed', f'try {fixes}')
                if fixes > len(stages):
                    w.st.pop('escalated_checks', None)
                    w.st.pop('check_stage', None)
                    self.save()
                    return False
                w.st['check_stage'] = fixes - 1  # this try survives a crash: the rerun resumes it
                self.save()
            hist = w.st.get('check_history') or ['']
            out = hist[-1]
            stage = stages[w.st['check_stage']]
            fix_prompt = self.template('fix-checks.md', context=fix_context, worktree=w.cwd, output=out, key=w.key)
            w.st['fixed'] = True  # a session writes code here: a merge it fixes is audited
            if stage == 'fix':
                await self.converse(w, role='fix', schema=FIX_SCHEMA, prompt=fix_prompt)
            elif stage == 'rescue':
                await self.converse(w, role='rescue', schema=STEP_SCHEMA, model=w.model or self.model,
                                    effort=self.d['rescue_effort'], fresh=True,
                                    prompt=self.template('rescue.md', **self.step_vals(w.step, w.cwd),
                                                         start=w.st.get('start_commit', ''),
                                                         history='\n\n---\n\n'.join(hist)))
            elif stage == 'escalate':
                w.st['escalated_checks'] = True
                self.event(w.key, f'checks still fail; {self.esc_model} at {self.esc_effort} tries before the run '
                                  f'stops for you')
                e = w.escalation()
                await self.converse(w, role='escalate', schema=FIX_SCHEMA, model=self.esc_model,
                                    effort=self.esc_effort, fresh=True, prompt=self.template(
                                        'escalate.md', **e, model=self.esc_model, effort=self.esc_effort,
                                        worktree=w.cwd, key=w.key, history='\n\n---\n\n'.join(hist),
                                        checks='\n'.join(f'- `{c}`' for c in w.checks) or '- (none)'))
            else:
                await self.converse(w, role='fix', schema=FIX_SCHEMA, model=self.esc_model, effort=self.esc_effort,
                                    prompt=fix_prompt)
            self.commit_leftovers(w)
            w.st.pop('check_stage', None)
            self.save()

    # ---- audits

    def codex_up(self):
        """Codex can take an audit now: no usage limit to wait out, and, while it is out of credits, it's
        time for the one quiet try (D12)."""
        if time.time() < self.meta.get('codex_retry_at', 0):
            return False
        c = self.meta.get('codex_credits')
        return not c or (time.time() >= c['probe_at'] and not c.get('probing'))

    def codex_out_of_credits(self, key, why):
        """Codex is out of credits: one notice; then one audit tries quietly every
        codex_credits_retry_minutes, and the rest wait (D12, F-3)."""
        every = float(self.d['codex_credits_retry_minutes']) * 60
        c = self.meta.get('codex_credits')
        if c is None:
            c = self.meta['codex_credits'] = {'since': time.time(), 'tries': 0}
            self.event(key, 'Codex is out of credits: audits wait for it and the build goes on. One audit tries '
                            f'again quietly every {span(every)}; once every step is built, the run asks you what '
                            'to do with the audits still waiting', why[:200], notify=True)
        c.update(probe_at=time.time() + every, tries=c['tries'] + 1, probing=False)
        self.save()

    def codex_has_credits(self, key):
        if c := self.meta.pop('codex_credits', None):
            waiting = len([k for k, j in self.meta.get('audits', {}).items() if j['state'] == 'queued'])
            self.event(key, f'Codex has credits again, after {span(time.time() - c["since"])}: the {waiting} '
                            'audit(s) waiting go on', notify=True)
            self.meta.pop('codex_choice', None)  # what you chose was for while it had none

    def codex_choice(self):
        """What you chose for the audits waiting while Codex is out of credits: wait, claude, leave or None."""
        return self.meta.get('codex_choice', {}).get('answer') if self.meta.get('codex_credits') else None

    def credits_waiting(self):
        """Audits waiting for their Codex call while Codex is out of credits."""
        if not self.meta.get('codex_credits'):
            return []
        return [k for k, j in self.meta.get('audits', {}).items()
                if j['state'] == 'queued' and self.audit_phase(k) == 'codex']

    def choice_pending(self):
        c = self.meta.get('codex_choice', {})
        return bool(c.get('asked')) and not c.get('answer') and bool(self.credits_waiting())

    def ask_codex_choice(self):
        """Every step is over and audits still wait for Codex credits: ask you, once, what to do with them
        (D12). Without a time budget the run then ends, and the next one does what you chose."""
        c = self.meta.get('codex_choice', {})
        waiting = self.credits_waiting()
        if c.get('asked') or c.get('answer') or not waiting:
            return
        self.meta['codex_choice'] = dict(c, asked=time.time())
        self.save()
        self.event('run', f'every step is over, and {len(waiting)} audit(s) wait for Codex, which is out of '
                          'credits. Choose with `audits wait` (they keep waiting for Codex), `audits claude` (a '
                          'fresh Opus session audits each, read-only, with the same brief) or `audits leave` (they '
                          'stay unaudited)', command_line(self.repo, self.graph, 'audits', 'claude'), notify=True)

    def apply_choice(self):
        """Pick up your answer to that question, from `audits`."""
        f = self.dir / 'requests' / 'audits.json'
        if not f.exists():
            return
        try:
            answer = json.loads(f.read_text() or '{}').get('answer')
        except ValueError:
            answer = None
        f.unlink(missing_ok=True)
        if answer not in ('wait', 'claude', 'leave') or not self.meta.get('codex_credits'):
            return
        self.meta.setdefault('codex_choice', {}).update(answer=answer, answered=time.time())
        self.ending = False
        self.save()
        self.event('run', {'wait': 'you chose to keep the audits waiting for Codex credits',
                           'claude': 'you chose Claude for the audits while Codex is out of credits: a fresh Opus '
                                     'session audits each, read-only, once every step is over',
                           'leave': 'you chose to leave the audits waiting for Codex credits unaudited'}[answer])

    def leave_audit(self, key, job, wt, branch):
        self.drop_worktree(wt, branch, force=True)
        job.update(state='left', finished_at=time.time(),
                   reason='left unaudited: Codex was out of credits, and you chose `audits leave`')
        self.save()
        self.event(key, 'left unaudited: Codex is out of credits, and you chose to leave it')
        return 'left'

    def codex_down(self, key, why, until=None):
        first = self.codex_up()
        until = until or time.time() + float(self.d.get('codex_retry_minutes', 30)) * 60
        self.meta['codex_retry_at'] = max(until, self.meta.get('codex_retry_at', 0))  # a known reset stands
        self.save()
        self.event(key, f'Codex can\'t run until {clock(self.meta["codex_retry_at"])}; audits wait for it, and '
                        f'the build goes on', why[:200], notify=first)

    async def codex_review(self, w: Work, *, scope, call):
        """One Codex call. (report path, None) or (None, 'limit' | 'timeout' | 'error')."""
        brief = self.template('audit-brief.md', scope=scope, context=w.context['task'], plan=w.context['plan'])
        stamp = time.strftime('%m%d-%H%M%S')
        bpath = w.log_dir / f'codex-{stamp}-{call}-brief.md'
        rpath = w.log_dir / f'codex-{stamp}-{call}-report.md'
        bpath.write_text(brief)
        model, effort, _ = self.codex_settings()
        argv = [*self.codex_cmd, 'exec', '-s', 'read-only', '-C', str(w.cwd), '-m', model,
                '-c', f'model_reasoning_effort="{effort}"',
                '-c', 'model_verbosity="high"', 'review', '--output-last-message', str(rpath), '-']
        await self.codex_slots.acquire(w.prio)
        try:
            self.check_stop()
            if not self.codex_up():
                return None, 'limit'
            probe = self.meta.get('codex_credits')
            if probe:  # the one quiet try while Codex is out of credits: no other starts meanwhile
                probe['probing'] = True
            self.event(w.key, f'Codex audit {call}' + (', a quiet try while it is out of credits' if probe else ''))
            self.busy('codex', w.key, call=call)
            began = time.time()
            p = await self.proc(argv, cwd=w.cwd, stdin=brief, env=w.env,
                                out_path=w.log_dir / f'codex-{stamp}-{call}.log',
                                timeout=float(self.d.get('codex_timeout_minutes', 45)) * 60)
        finally:
            self.idle_again('codex', w.key)
            self.codex_slots.release()
        text = f'{p.out}\n{p.err}'
        ok = p.rc == 0 and not p.timed_out and rpath.exists() and bool(rpath.read_text().strip())
        last = codex_last_words(text)
        outcome = ('ok' if ok else 'timeout' if p.timed_out else 'credits' if CODEX_CREDITS_RE.search(last) else
                   'limit' if CODEX_LIMIT_RE.search(last) else 'error')
        self.note_codex(w, call=call, model=model, effort=effort, outcome=outcome, text=text, began=began,
                        counted=not (probe and outcome == 'credits'))
        if probe:
            probe['probing'] = False
        if ok:
            self.meta['codex_failing'] = []
            self.codex_has_credits(w.key)
            self.save()
            return rpath, None
        if outcome == 'credits':
            self.codex_out_of_credits(w.key, last)
            return None, 'limit'
        if p.timed_out:
            self.save()
            self.event(w.key, 'Codex timed out on this audit; it is tried again later')
            return None, 'timeout'
        why = last or tail(text.strip(), 300)  # what Codex said last, not its header or what it read
        if outcome == 'limit':
            self.meta['codex_failing'] = []
            self.codex_down(w.key, why, codex_reset(last))
            return None, 'limit'
        # this audit waits (audit()); a second audit failing in a row says it's Codex, and they all wait
        failing = self.meta['codex_failing'] = list(dict.fromkeys([*self.meta.get('codex_failing', []), w.key]))
        if len(failing) >= 2:
            self.meta['codex_failing'] = []
            self.codex_down(w.key, why)
        else:
            self.save()
            self.event(w.key, 'Codex failed on this audit; it is tried again later', why[:200])
        return None, 'error'

    async def claude_review(self, w: Work, *, scope, call):
        """An audit by Claude in Codex's place, once you chose that (D12): a fresh Opus session at high
        effort, in plan mode so it can't change anything, with Codex's brief. (report path, None)."""
        brief = self.template('audit-brief.md', scope=scope, context=w.context['task'], plan=w.context['plan'])
        brief += ('\n\nYou audit in place of Codex, which is out of credits. Answer with the structured result: '
                  'the whole report, in the format above, as `report`.')
        stamp = time.strftime('%m%d-%H%M%S')
        (w.log_dir / f'claude-audit-{stamp}-{call}-brief.md').write_text(brief)
        rpath = w.log_dir / f'claude-audit-{stamp}-{call}-report.md'
        aw = Work(w.key, w.st.setdefault('audit', {}).setdefault('auditor_session', {}), w.cwd, step=w.step,
                  prio=w.prio, effort='high', checks=[], log_dir=w.log_dir, env=w.env, context=w.context,
                  model=self.d['model'])
        aw.mode = 'plan'
        before = head(w.cwd)
        res = await self.converse(aw, role='audit', schema=AUDIT_SCHEMA, prompt=brief, fresh=True, effort='high',
                                  model=self.d['model'])
        if dirty(w.cwd) or head(w.cwd) != before:  # plan mode should have stopped it; what it did is undone
            git('reset', '-q', '--hard', before, cwd=w.cwd)
            git('clean', '-fdq', cwd=w.cwd)
            self.event(w.key, 'the Claude audit changed files in the audit worktree; they were undone')
        rpath.write_text(res.get('report') or 'No report.\n')
        return rpath, None

    def note_codex(self, w: Work, *, call, model, effort, outcome, text, began, counted=True):
        """A Codex call: its line in the ledger, with its tokens from Codex's own record of the session, and
        the totals the page shows. A quiet try while Codex is out of credits that fails again is in the
        ledger, but not counted as a call (D12)."""
        m = CODEX_SESSION_RE.search(text)
        toks = codex_tokens(m[1], began) if m else None
        if toks is None and (old := re.search(r'tokens used[:\s]*([\d,]+)', text, re.I)):  # Codex before 0.17
            toks = {'total': int(old[1].replace(',', ''))}
        cost = codex_cost(model, toks, self.d['codex_prices'])
        cu = self.meta.setdefault('usage', {}).setdefault('codex', {'calls': 0, 'tokens': 0, 'failed': 0})
        cu['calls'] += counted
        cu['failed'] += counted and outcome != 'ok'
        cu['tokens'] += (toks or {}).get('total', 0)
        if cost is not None:
            cu['cost'] = round(cu.get('cost', 0) + cost, 6)
        self.ledger(kind='codex', key=w.key, step=w.step.id if w.step else None, role='audit', call=call,
                    model=model, effort=effort, session=m[1] if m else None, outcome=outcome,
                    secs=round(time.time() - began, 1), **({} if counted else {'quiet_try': True}),
                    **({} if cost is None else {'cost': round(cost, 6)}), **(toks or {}))

    async def audit(self, w: Work, *, scope_for, triage_prompt, fix_context):
        """Codex at most codex_budget times, each report triaged in w's session, then the checks. 'done';
        'later' if Codex can't run now, keeping the audit's place; or 'failed' if the checks can't be made to
        pass after the fixes, or Codex failed on this audit three times."""
        a = w.st.setdefault('audit', {'calls': 0, 'round': 1, 'phase': 'codex'})
        budget = self.codex_budget_for(w.step)
        while a['phase'] != 'done':
            if a['phase'] == 'codex':
                if a['round'] > budget:
                    a['phase'] = 'done'
                    break
                choice = self.codex_choice()
                if choice == 'leave':  # its first round's fixes are in: they are merged, without a second call
                    a.update(phase='done', left=True)
                    break
                claude = choice == 'claude' and self.steps_over  # Claude audits only once every step is over (D12)
                if not claude and not self.codex_up():
                    return 'later'
                base = w.st.get('start_commit') if a['round'] == 1 else a.get('triage_base')
                review = self.claude_review if claude else self.codex_review
                report, why = await review(w, scope=scope_for(a['round'], base), call=a['round'])
                a['auditor'] = 'Claude' if claude else 'Codex'
                if report is None:
                    if why == 'limit':
                        return 'later'
                    w.st['attempts'] = int(w.st.get('attempts', 0)) + 1
                    w.st['retry_at'] = time.time() + float(self.d.get('codex_retry_minutes', 30)) * 60
                    self.save()
                    if w.st['attempts'] < 3:
                        return 'later'
                    w.st['reason'] = (f'Codex failed on its {"second " if a["round"] > 1 else ""}call three times '
                                      f'({why}); `retry` sends it back to the queue, where it carries on')
                    return 'failed'
                w.st['attempts'] = 0
                a.update(calls=a['calls'] + 1, report=str(report), phase='triage', triage_base=head(w.cwd))
                self.save()
            if a['phase'] == 'triage':
                res = await self.converse(w, role='triage', schema=TRIAGE_SCHEMA,
                                          **triage_prompt(Path(a['report']), a['round']))
                self.commit_leftovers(w)
                # the second call sees only the fixes: a P0 the first left open stays open
                kept = list(a.get('open_p0') or []) if a['round'] > 1 else []
                a.update(open_p0=list(dict.fromkeys(kept + list(res.get('open_p0') or []))),
                         nontrivial=bool(res.get('nontrivial_p0_p1_fix')), phase='checks')
                self.save()
            if a['phase'] == 'checks':
                if not await self.checks_pass(w, fix_context):
                    w.st['reason'] = 'its checks fail after the audit fixes, even after Fable tried'
                    return 'failed'
                if a.get('nontrivial') and a['round'] < budget:
                    a.update(round=a['round'] + 1, phase='codex')
                else:
                    a['phase'] = 'done'
                self.save()
        if a.get('open_p0') and not a.get('recorded'):
            self.record_known_issues(w, a['open_p0'])
            a['recorded'] = True
        self.save()
        return 'done'

    def record_known_issues(self, w: Work, issues):
        path = w.cwd / self.doc('known')
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        name = w.key.removeprefix('audit-')  # the follow-up's prompt finds them under this
        if new or f'\n## {name}, ' not in path.read_text():  # a killed run may have written it already
            with open(path, 'a') as f:
                if new:
                    f.write('# Known issues\n\nP0s still open after a step\'s audits: a spare session tries to fix them.\n')
                f.write(f'\n## {name}, {time.strftime("%Y-%m-%d")}\n\n' + ''.join(f'- {i}\n' for i in issues))
        if dirty(w.cwd):
            git('add', '-A', cwd=w.cwd)
            git('commit', '-q', '-m', f'{w.key}: record open P0s in {self.doc("known")}', cwd=w.cwd)
        self.event(w.key, 'open P0 recorded as a known issue', '; '.join(issues)[:200], notify=True)

    # ---- worktrees and merges

    @functools.cached_property
    def common_dir(self):
        return Path(git('rev-parse', '--path-format=absolute', '--git-common-dir', cwd=self.repo).stdout.strip()).resolve()

    def check_worktree(self, path: Path, branch):
        """path is a worktree of this repository with branch checked out, as the run left it: it is about
        to write there, and maybe reset it. Someone may have checked out something else, such as main."""
        r = git('rev-parse', '--path-format=absolute', '--git-common-dir', cwd=path, check=False)
        if r.returncode != 0 or Path(r.stdout.strip()).resolve() != self.common_dir:
            raise StepFailure(f'{path} is not a worktree of {self.repo}: move it away, then `retry`')
        on = git('symbolic-ref', '-q', '--short', 'HEAD', cwd=path, check=False).stdout.strip()
        if on != branch and branch != self.branch and is_ancestor(branch, 'HEAD', path) and \
                git('checkout', '-q', '-B', branch, cwd=path, check=False).returncode == 0:
            self.event(path.name, f'a session left {on or "a detached HEAD"} checked out here; {branch} is moved '
                                  'up to it and checked out again')
            return
        if on != branch:
            raise StepFailure(f'{path} has {on or "a detached HEAD"} checked out, not {branch}: '
                              f'`git -C {path} checkout {branch}`, then `retry`')

    def ensure_feature(self):
        """The round's feature branch, cut from its base the first time, in a worktree of its own."""
        self.wt_root.mkdir(parents=True, exist_ok=True)
        if not self.base:  # none named: the branch the main checkout is on, recorded so it stays the base
            self.base = git('symbolic-ref', '-q', '--short', 'HEAD', cwd=self.repo, check=False).stdout.strip()
            if not self.base:
                raise StepFailure('the main checkout is on a detached HEAD: name the round\'s base branch in '
                                  'its graph (base = "main"), or check out a branch')
        if self.meta.get('base') != self.base:
            self.meta['base'] = self.base
            self.save()
        if not branch_exists(self.branch, self.repo):
            git('branch', self.branch, self.base, cwd=self.repo)
            self.event('run', f'the round\'s work goes on {self.branch}, a new branch from {self.base}')
        if not (self.feature / '.git').exists():
            git('worktree', 'prune', cwd=self.repo)
            git('worktree', 'add', str(self.feature), self.branch, cwd=self.repo)
        self.check_worktree(self.feature, self.branch)
        # Audits and fixes merge in from many branches, and each may add to these two lists: let git keep
        # both sides' lines instead of calling it a conflict. Local to this clone, in .git/info.
        attrs = self.common_dir / 'info' / 'attributes'
        have = attrs.read_text().splitlines() if attrs.exists() else []
        want = [f'{f} merge=union' for f in (self.doc('known'), self.doc('changes'))]
        if missing := [w for w in want if w not in have]:
            attrs.parent.mkdir(parents=True, exist_ok=True)
            attrs.write_text('\n'.join(have + missing) + '\n')

    def add_worktree(self, path: Path, branch, start=None):
        if (path / '.git').exists():
            self.check_worktree(path, branch)
            return False
        git('worktree', 'prune', cwd=self.repo)
        if branch_exists(branch, self.repo):
            git('worktree', 'add', str(path), branch, cwd=self.repo)
        else:
            git('worktree', 'add', '-b', branch, str(path), start or self.branch, cwd=self.repo)
        return True

    def drop_worktree(self, path: Path, branch=None, force=False):
        """Remove a worktree, and its branch too if one is named. Unless forced, a worktree with uncommitted
        changes to its files is kept, and so is a branch the feature branch hasn't all of: False then."""
        if (path / '.git').exists():
            if not force and changed(path):
                self.event(path.name, 'worktree kept: it has uncommitted changes', str(path), notify=True)
                return False
            git('worktree', 'remove', '--force', str(path), cwd=self.repo)
        if branch and branch_exists(branch, self.repo):
            if not force and not is_ancestor(branch, self.branch, self.repo):
                self.event(path.name, f'branch {branch} kept: {self.branch} hasn\'t all of it', notify=True)
                return False
            git('branch', '-D', branch, cwd=self.repo)
        return True

    def reset_merge(self, target: Path, before, ref):
        """Put target back to before, with whatever a merge of ref left: the merge itself, and the files of
        ref a crash left in the worktree, untracked (git dies writing to a closed pipe). Untracked files
        that were there before can't be among those: git won't start a merge that would overwrite them."""
        git('merge', '--abort', cwd=target, check=False)
        git('reset', '-q', '--hard', before, cwd=target)
        theirs = set(git('ls-tree', '-r', '--name-only', ref, cwd=target, check=False).stdout.splitlines())
        debris = [f for f in git('ls-files', '--others', '--exclude-standard', '-z', cwd=target).stdout.split('\0')
                  if f in theirs]
        for f in debris:
            (target / f).unlink(missing_ok=True)
        return debris

    def put_back_merges(self, target: Path, key=None):
        """Before a merge into target starts, or work is cut from it, one a stopped run left unfinished there
        is undone, and starts again when its own turn comes: otherwise this merge would take on its state
        as its own. What was there first is kept under a ref, in case someone worked in it since."""
        for k, m in list(self.meta.get('merges', {}).items()):
            if k != key and m.get('target') == str(target) and 'before' in m and not m.get('done'):
                kept = ''
                if is_ancestor(m['before'], 'HEAD', target):
                    if head(target) != m['before'] or changed(target):
                        kept = f'refs/workflow/{self.round}/put-back/{k}-{int(time.time())}'
                        wip = '' if merging(target) else \
                            git('stash', 'create', cwd=target, check=False).stdout.strip()
                        git('update-ref', kept, wip or 'HEAD', cwd=target)
                    self.reset_merge(target, m['before'], m.get('ref') or 'HEAD')
                self.meta['merges'].pop(k)
                self.save()
                self.event(k, f'put back a merge into {target.name} that a stopped run left unfinished; it starts '
                              f'again in its turn' + (f'. What was there is kept at {kept}' if kept else ''))

    async def merge_into(self, target, ref, *, key, label, involved, audit=True) -> bool:
        """Merge ref into the worktree at target, with --no-ff, then the checks. A conflict or a
        failed check gets a merge session; code it writes goes on the audit queue, unless audit is False.
        Caller holds merge_lock. False, with target reset to where it was, if it can't be done."""
        self.check_stop()
        target = Path(target)
        mst = self.meta.setdefault('merges', {}).setdefault(key, {})
        if mst.get('done'):
            return True
        self.check_worktree(target, self.branch_of(target))
        resuming = 'before' in mst
        if not resuming:
            self.put_back_merges(target, key)
            told = False
            while changed(target):  # only what this merge does may be undone, so it starts from a clean tree
                if not told:
                    told = True
                    self.event(key, f'{target} has uncommitted changes: merges into it wait until you commit or '
                                    'discard them', notify=True)
                self.check_stop()
                await asyncio.sleep(self.poll)
            # the commit, not the name: a branch merged in (the feature branch, into a lane) moves on meanwhile
            mst.update(before=head(target), target=str(target),
                       ref=git('rev-parse', f'{ref}^{{commit}}', cwd=target).stdout.strip())
            self.save()
        before, ref = mst['before'], mst.get('ref') or ref
        where = self.branch if target == self.feature else f'lane {target.name}'
        steps_note = ', '.join(involved)
        w = Work(key, mst, target, prio=MERGE_PRIO, effort='xhigh', checks=list(self.d.get('checks', [])),
                 log_dir=self.dir / 'runs' / key, env=self.env_for(key, target.name),
                 context={'task': f'Merging {label} into {where}, from {steps_note}. Each side\'s intent is in its '
                                  f'handoff note in {self.d["step_notes"]}/. The audit is of how the merge combined them.',
                          'plan': self.plan_context()},
                 escalation=lambda: dict(
                     what=f'the merge of {label} into {where}', tries='the merge session, with two fixes',
                     read=f'{self.d["step_notes"]}/ for {steps_note}, to see what each side meant',
                     look=f'`git show --remerge-diff {mst.get("merge_commit", "HEAD")}` and `git log --oneline '
                          f'{mst.get("merge_commit", "HEAD")}..HEAD`'))
        fix_context = (f'the merge of {label} into {where}; read {self.d["step_notes"]}/ for {steps_note} to see what '
                       f'each side meant')

        def undo(why):
            git('merge', '--abort', cwd=target, check=False)
            git('reset', '-q', '--hard', before, cwd=target)
            self.meta['merges'].pop(key, None)
            self.save()
            self.event(key, why, notify=True)
            return False

        try:
            if not mst.get('merged'):
                if resuming and not merging(target) and head(target) == before and dirty(target):
                    # A crash cut a merge off partway (git dies writing to a closed pipe): its files are in the
                    # worktree, but not in the index, and there's no MERGE_HEAD. Put the worktree back.
                    debris = self.reset_merge(target, before, ref)
                    self.event(key, 'put back a merge a crash cut off; it starts again', f'{len(debris)} stray file(s)')
                if not merging(target):
                    if is_ancestor(ref, 'HEAD', target):
                        if head(target) == before:  # it was already there: nothing to merge
                            mst.update(merged=True, merge_commit=before, checked=True)
                        else:  # merged before a crash, with the outcome unsaved: check it, and queue its
                            # audit if a session took part, since only then did anyone but git write it
                            merges = git('rev-list', '--merges', '--reverse', '--ancestry-path', f'{before}..HEAD',
                                         cwd=target).stdout.split()
                            mst.update(merged=True, merge_commit=merges[0] if merges else head(target),
                                       changed=bool(mst.get('session')))
                        self.save()
                    else:
                        r = git('merge', '--no-ff', '--no-edit', '-m', f'Merge {label}', ref, cwd=target, check=False)
                        if r.returncode != 0 and not conflicted_files(target):
                            git('merge', '--abort', cwd=target, check=False)
                            self.meta['merges'].pop(key, None)  # nothing happened: a retry starts it afresh
                            self.save()
                            raise StepFailure(f'merging {label}: {(r.stderr or r.stdout).strip()[:300]}')
                if not mst.get('merged') and merging(target):
                    def merge_prompt(extra=''):
                        return self.template('merge.md', worktree=target, what=label, steps=steps_note, extra=extra,
                                             files='\n'.join(f'- {f}' for f in conflicted_files(target)),
                                             checks='\n'.join(f'- `{c}`' for c in w.checks))

                    def finish_merge(res):
                        if merging(target) and not conflicted_files(target) and res.get('status') != 'stuck':
                            git('add', '-A', cwd=target)
                            git('commit', '-q', '--no-edit', cwd=target)
                        # resolved only if ref is in: a session might have aborted the merge, or committed another
                        return not merging(target) and res.get('status') != 'stuck' and is_ancestor(ref, 'HEAD', target)

                    resolved, res = False, {}
                    if not mst.get('escalated'):
                        self.event(key, 'merge conflict; a merge session resolves it', ' '.join(conflicted_files(target))[:200])
                        res = await self.converse(w, role='merge', schema=MERGE_SCHEMA, prompt=merge_prompt())
                        resolved = finish_merge(res)
                        if not resolved and self.esc_model:
                            mst.update(escalated=True, first_try=res.get('summary', '(nothing)'))
                            self.save()
                            self.event(key, f'the merge session could not resolve it; {self.esc_model} at '
                                            f'{self.esc_effort} tries before the run stops for you', mst['first_try'][:150])
                    if mst.get('escalated') and not mst.get('restarted'):  # Fable starts from a clean merge
                        git('merge', '--abort', cwd=target, check=False)
                        git('reset', '-q', '--hard', before, cwd=target)
                        git('merge', '--no-ff', '--no-edit', '-m', f'Merge {label}', ref, cwd=target, check=False)
                        mst['restarted'] = True
                        self.save()
                    if not resolved and mst.get('escalated'):
                        res = await self.converse(
                            w, role='merge', schema=MERGE_SCHEMA, model=self.esc_model, effort=self.esc_effort,
                            fresh=w.st.get('session_model') != self.esc_model, prompt=merge_prompt(
                                'A first merge session could not resolve this, and the merge has been started '
                                f'again. What it said: {mst.get("first_try")}'))
                        resolved = finish_merge(res)
                        if resolved:
                            self.escalated(w, 'the merge conflict')
                    if not resolved:
                        return undo(f'the merge sessions could not resolve the conflict: {res.get("summary", "")[:150]}')
                    mst['changed'] = bool(res.get('changed_code', True))  # only picking sides isn't audited
                if not mst.get('merged'):
                    mst.update(merged=True, merge_commit=head(target))
                self.save()
            if not mst.get('checked'):
                if not await self.checks_pass(w, fix_context):
                    return undo('the merge failed its checks, so it was undone')
                if not is_ancestor(ref, 'HEAD', target):  # a fix session may have reset it away
                    return undo(f'{label} was no longer in {where} after its checks, so the merge was undone')
                mst['checked'] = True
                if mst.get('fixed'):  # a fix session wrote some of it (a commit the checks made is no one's code)
                    mst['changed'] = True
                self.save()
        except StepFailure as e:  # a session failed, even on Fable: the branch keeps no unchecked merge
            if key in self.meta.get('merges', {}):
                undo(f'{label} could not be merged, so it was undone: {e}'[:300])
            raise
        if mst.get('changed') and not mst.get('queued'):
            if audit:
                self.queue_audit(key, 'merge', label=f'the merge of {label} into {where}', involved=list(involved),
                                 start=mst['merge_commit'], end=head(target), merge_commit=mst['merge_commit'],
                                 prio=list(min((self.graph.priority(i) for i in involved if i in self.graph.steps),
                                               default=(1, 0, 1, 999))))
            else:
                self.event(key, 'a session resolved this merge of audit fixes; it is not audited again')
            mst['queued'] = True
        mst['done'] = True
        self.save()
        if target == self.feature:
            self.sweep_merged()
        return True

    async def sync_base(self):
        """Bring new commits on the base branch into the feature branch. Caller holds merge_lock."""
        main = git('rev-parse', self.base, cwd=self.repo).stdout.strip()
        if is_ancestor(main, self.branch, self.repo):
            return
        if not await self.merge_into(self.feature, main, key=f'main-{main[:10]}', label=f'{self.base} at {main[:10]}',
                                     involved=[self.base]):
            raise StepFailure(f'could not merge {self.base} into {self.branch}')

    async def merge_step(self, sid):
        """Merge a finished step's ref into the feature branch, unless an audit's merge brought it in already.
        Caller holds merge_lock."""
        s = self.graph.steps[sid]
        if not self.steps[sid].get('merged'):
            if not await self.merge_into(self.feature, self.step_ref(sid), key=f'merge-{sid}',
                                         label=f'{sid} ({s.title})', involved=[sid]):
                raise StepFailure(f'could not merge {sid} into {self.branch}')
            self.sweep_merged()
        if self.graph.is_last_in_lane(sid) and not self.lanes.get(s.lane, {}).get('removed'):
            self.remove_lane(s.lane)

    def sweep_merged(self):
        """Mark every finished step whose work is on the feature branch as merged: the steps before one in its
        lane come in with it, and so does a step whose audit fixes were merged."""
        for k, st in self.steps.items():
            if st['state'] in (DONE, MERGED) and not st.get('merged') and st.get('end_commit') and \
                    is_ancestor(st['end_commit'], self.branch, self.repo):
                st.update(state=MERGED, merged=True)
                self.event(k, f'merged into {self.branch}')
                if self.graph.steps[k].kind in MEETING_KINDS:
                    self.event(k, f'lanes met here: try it on {self.branch}; it goes into {self.base} only when '
                                  'you merge it', notify=True)
        self.save()

    def remove_lane(self, lane):
        path = self.lane_path(lane)
        branch = self.lane_branch(lane)
        if (path / '.git').exists():
            if changed(path):
                self.event(lane, 'lane worktree kept: it has uncommitted changes', str(path), notify=True)
                return
            git('worktree', 'remove', '--force', str(path), cwd=self.repo)
        if branch_exists(branch, self.repo) and is_ancestor(branch, self.branch, self.repo):
            git('branch', '-D', branch, cwd=self.repo)
        self.lanes.setdefault(lane, {})['removed'] = True
        self.save()
        self.event(lane, 'lane finished; its worktree and branch are removed')

    async def prepare(self, s: Step, st):
        """Make the step's worktree ready: merge what it needs from other lanes."""
        cross = self.graph.cross_needs(s.id)
        first = self.graph.is_first_in_lane(s.id)
        wt = self.lane_path(s.lane)
        # a step that goes on in its lane merges nothing: it doesn't wait behind merges under way
        async with (self.merge_lock(self.graph.priority(s.id)) if first or cross else contextlib.nullcontext()):
            self.check_stop()
            if first or cross:
                self.put_back_merges(self.feature)  # nothing a stopped run left half merged goes into the lane
                await self.sync_base()
            for n in cross:
                await self.merge_step(n)
            if self.add_worktree(wt, self.lane_branch(s.lane)):
                self.lanes.setdefault(s.lane, {}).update(worktree=str(wt), removed=False)
                self.event(s.id, f'lane {s.lane} has its worktree', str(wt))
            elif cross:
                if not await self.merge_into(wt, self.branch, key=f'meet-{s.id}',
                                             label=f'{self.branch}, for {s.id}', involved=cross):
                    raise StepFailure(f'could not bring {", ".join(cross)} into lane {s.lane}')
        st['start_commit'] = head(wt)
        st['worktree'] = str(wt)
        self.save()

    # ---- a step

    def record_dirs(self):
        """Where sessions write the round's records: the folders of the notes, reports and audits, and the
        known-issues and design-changes files."""
        d = self.d
        return list(dict.fromkeys([d['step_notes'], d['spikes'], d['audits'], d['known_issues'], d['design_changes']]))

    def plan_context(self, s: Step | None = None):
        """Where an audit finds the intent: the plan (the step's entry), the design decisions the step
        names, and the changes spikes recommended."""
        out = f'`{self.plan_doc}`' + (f' (step {s.id})' if s else ' (its steps and lanes)')
        if self.design_of(s):
            out += f' and `{self.d["design"]}` (decisions {", ".join(s.design)})'
        elif self.d['design'] and s is None:
            out += f' and `{self.d["design"]}`'
        return out + f', with the changes to decisions that spikes recommended in `{self.doc("changes")}`, if it exists'

    def task_context(self, s: Step):
        design = self.design_of(s)
        text = (f'Step {s.id}, "{s.title}", of {self.project}, in the lane "{s.lane}". Its entry in {self.plan_doc} '
                f'says what to build and when it is done' + (f'; it builds {design}' if design else '') +
                f'. The implementer\'s handoff note is {self.doc("note", s.id)}.')
        if s.kind == 'spike':
            text += (f' This is a spike: check the conclusions in {self.doc("spike", s.id)} against the spike\'s '
                     'code and logs, since a wrong result can overturn a design decision.')
        return text

    def required_files(self, s: Step, st):
        files = [self.doc('note', s.id)]
        if s.kind == 'spike':
            files.append(self.doc('spike', s.id))
        if s.gate == 'after' and not st.get('approved'):
            files.append(self.doc('instructions', s.id))
        return files

    def step_work(self, s: Step, st):
        design = self.design_of(s)
        return Work(s.id, st, st['worktree'], step=s, prio=self.graph.priority(s.id), effort=s.effort,
                    checks=s.checks, log_dir=self.dir / 'runs' / s.id, env=self.env_for(s.id, s.lane),
                    rescuable=True, required=lambda: self.required_files(s, st),
                    model=self.graph.build_model(s, self.run_model),
                    escalation=lambda: dict(
                        what=f'step {s.id}, "{s.title}", in the lane "{s.lane}"',
                        tries='the session that built it, with two fixes, and then a fresh session at max effort',
                        read=f'{self.plan_doc}, step {s.id}; ' + (f'{design}; ' if design else '') +
                             f'and {self.doc("note", s.id)}, if it exists',
                        look=f'`git log --oneline {st.get("start_commit")}..HEAD` and '
                             f'`git diff {st.get("start_commit")}..HEAD`'),
                    context={'task': self.task_context(s), 'plan': self.plan_context(s)})

    async def wait_needs(self, s: Step):
        for n in s.needs:
            while not self.finished[n].is_set():
                self.check_stop()
                try:
                    await asyncio.wait_for(self.finished[n].wait(), self.poll)
                except asyncio.TimeoutError:
                    pass
            if self.steps[n]['state'] not in FINISHED_OK:
                return n
        return None

    def fail(self, sid, reason):
        st = self.steps[sid]
        if st['state'] != FAILED:
            st['failed_in'] = st['state']
        self.set_state(sid, FAILED, reason=reason[:500])
        self.event(sid, 'stopped: it needs you', reason[:300], notify=True)

    async def run_step(self, sid):
        s = self.graph.steps[sid]
        st = self.steps[sid]
        try:
            if st['state'] in (WAITING, BLOCKED):
                bad = await self.wait_needs(s)
                if bad:
                    self.set_state(sid, BLOCKED, reason=f'{bad} did not finish')
                    self.event(sid, 'blocked', f'{bad} did not finish')
                    return
            w = None
            while True:
                state = st['state']
                if state in (WAITING, BLOCKED):
                    st.setdefault('started_at', time.time())
                    if s.gate == 'before' and not st.get('approved'):  # you weigh in before it starts (D17)
                        self.set_state(sid, NEEDS_YOU, asked='before')
                        self.event(sid, 'needs you before it starts',
                                   (s.notes or 'its entry in the plan says what to weigh in on') +
                                   f'; then run `{self.command("approve", sid)} --note "your note"`, which goes '
                                   'into its brief', notify=True)
                        continue
                    await self.prepare(s, st)
                    self.set_state(sid, WORKING)
                    self.event(sid, 'ready; its session starts when one is free', f'lane {s.lane}')
                    continue
                if state in (MERGED, FAILED):
                    break
                if state == NEEDS_YOU:
                    asked = st.get('asked', 'after')
                    with self.waiting(st, 'you'):
                        note = await self.wait_approval(sid, choice=asked == 'choice')
                    st.pop('asked', None)
                    if asked == 'choice':
                        self.choice_answered(s, st, note)
                    self.set_state(sid, {'before': WAITING, 'choice': WORKING}.get(asked, FINISHING))
                    continue
                w = w or self.step_work(s, st)
                vals = self.step_vals(s, w.cwd)
                if state == WORKING:
                    if st.get('choosing'):  # a killed run was asking Fable
                        await self.decide_choice(s, st, w, self.choice(st['choosing']))
                        continue
                    note = f'A note from the user: {st["note"]}\n' if st.get('note') else ''
                    prompt = self.template('step.md', **vals, note=note)
                    fresh = prompt
                    if c := self.choice(st.get('answered_choice')):  # the session goes on with the answer
                        prompt = self.template('choice-answer.md', **vals, **self.choice_vals(c))
                        fresh += '\n\n' + prompt
                    res = await self.converse(w, role='work', schema=STEP_SCHEMA, prompt=prompt, fresh_prompt=fresh)
                    st.pop('answered_choice', None)
                    self.after_answer(s, st, res)
                    self.commit_leftovers(w)
                    if oc := open_choice_of(res):
                        await self.open_choice(s, st, w, oc)
                        continue
                    self.set_state(sid, CHECKING)
                elif state == CHECKING:
                    if not await self.checks_pass(w, f'step {s.id}, "{s.title}"'):
                        raise StepFailure('its checks still fail after two fixes and a fresh session')
                    if s.gate == 'after' and not st.get('approved'):
                        self.set_state(sid, NEEDS_YOU, asked='after')
                        self.event(sid, 'needs you', f'follow {self.doc("instructions", sid)} in {w.cwd}, then run '
                                                     f'`{self.command("approve", sid)} --note "what you found"`',
                                   notify=True)
                    else:
                        self.set_state(sid, COMMITTED)
                elif state == FINISHING:
                    res = await self.converse(w, role='finish', schema=STEP_SCHEMA,
                                              prompt=self.template('finish.md', **vals, note=st.get('note') or '(none)'))
                    self.after_answer(s, st, res)
                    self.commit_leftovers(w)
                    if oc := open_choice_of(res):
                        await self.open_choice(s, st, w, oc)
                        continue
                    self.set_state(sid, CHECKING)
                elif state == COMMITTED:
                    end = head(w.cwd)
                    git('update-ref', self.step_ref(sid), end, cwd=self.repo)
                    # the audit first: killed between the two, the rerun does this again, and the queue has it
                    self.queue_audit(sid, 'step', step=sid, label=f'step {sid}, "{s.title}"',
                                     start=st['start_commit'], end=end, prio=list(self.graph.priority(sid)))
                    self.set_state(sid, DONE, end_commit=end, finished_at=time.time())
                    self.event(sid, 'done; its audit is queued')
                elif state == DONE:
                    if (self.graph.is_last_in_lane(sid) or s.kind in MEETING_KINDS) and not st.get('merged'):
                        async with self.merge_lock(MERGE_PRIO):
                            await self.merge_step(sid)
                    break
                else:
                    raise StepFailure(f'unknown state {state}')
        except StopRequested:
            self.event(sid, 'stopped; run again to continue')
        except StepFailure as e:
            self.fail(sid, str(e))
        except Exception as e:  # a bug here shouldn't take the other lanes down
            (self.dir / 'runs' / sid).mkdir(parents=True, exist_ok=True)
            (self.dir / 'runs' / sid / 'error.log').write_text(traceback.format_exc())
            self.fail(sid, f'engine error {type(e).__name__}: {e}; see {self.dir / "runs" / sid / "error.log"}')
        finally:
            if st['state'] in SETTLED:
                self.finished[sid].set()

    def after_answer(self, s, st, res):
        if res.get('summary'):
            st['summary'] = str(res['summary'])[:2000]  # for the review: what the step's session said it did
        if res.get('overturns'):
            st['overturns'] = sorted(set(st.get('overturns', [])) | set(res['overturns']))
            self.event(s.id, 'a design decision is overturned; the steps after it build to the change in '
                             f'{self.doc("changes")}', ', '.join(res['overturns']), notify=True)
        asks = asks_of(res.get('needs_you'))
        if res.get('status') == 'blocked' or asks:
            self.event(s.id, 'the session says it needs you' if asks else 'the session says it is blocked; its '
                       'checks decide whether the step goes on', ('; '.join(asks) or res.get('summary', ''))[:300],
                       notify=True)
        self.save()

    async def wait_approval(self, sid, choice=False):
        """Your note, once `approve` sends it: for a gate, which marks the step approved, or your answer to
        an open choice."""
        st = self.steps[sid]
        f = self.dir / 'approvals' / f'{sid}.json'
        if st.get('choice_note') is not None if choice else st.get('approved'):  # before a killed run went on
            f.unlink(missing_ok=True)
            return st.get('choice_note') if choice else st.get('note', '')
        while not f.exists():
            self.check_stop()
            await asyncio.sleep(self.poll)
        note = json.loads(f.read_text() or '{}').get('note', '')
        if choice:
            st['choice_note'] = note
        else:
            st['approved'], st['note'] = True, note
        self.save()
        f.unlink()
        self.event(sid, 'answered' if choice else 'approved', note[:200])
        return note

    # ---- open choices (D17): a session reports one instead of picking; Fable decides it, or you do

    def choice(self, cid):
        return next((c for c in self.meta.get('choices', []) if c['id'] == cid), None) if cid else None

    def choice_vals(self, c):
        return dict(question=c['question'], answer=c.get('answer', ''), reasons=c.get('reasons') or '',
                    by=(f' by {c["by"]}, which the user can overturn later' if c.get('by') != 'you' else
                        ' by the user'))

    async def open_choice(self, s: Step, st, w: Work, oc):
        """A choice the step's session met and didn't make: Fable decides it if it can, and the session goes
        on with the answer; if not, the step waits for you, holding no session, and choices.md asks you."""
        choices = self.meta.setdefault('choices', [])
        c = dict(oc, id=f'C{len(choices) + 1}', key=s.id, title=s.title, at=time.time())
        choices.append(c)
        self.save()
        self.event(s.id, 'met an open choice', c['question'][:200])
        mine = sum(1 for x in choices if x['key'] == s.id)
        if self.esc_model and mine <= MAX_CHOICES:
            st['choosing'] = c['id']
            await self.decide_choice(s, st, w, c)
        else:
            self.leave_choice(s, st, c, 'no escalation model is set' if not self.esc_model else
                              f'it is the step\'s open choice number {mine}; past {MAX_CHOICES}, you decide')

    async def decide_choice(self, s: Step, st, w: Work, c):
        fw = Work(w.key, st.setdefault('chooser', {}), w.cwd, step=s, prio=w.prio, effort=self.esc_effort,
                  checks=[], log_dir=w.log_dir, env=w.env, context=w.context, model=self.esc_model)
        fw.mode = 'plan'  # it reads and decides; it changes nothing
        design = self.design_of(s)
        read = (self.prompt_vals['rules_read'] + f'- {self.plan_doc}, step {s.id}, and what the plan says of the work '
                'around it\n' + (f'- {design}: the design decisions\n' if design else '') +
                self.prompt_vals['design_changes_read'] +
                (f'- {self.d["preferences"]}: what the user prefers\n' if self.d.get('preferences') else '') +
                f'- `git log -p {st.get("start_commit")}..HEAD`: what the session has built so far\n')
        options = '\n'.join(f'- {o.get("name", "")}' + (f': {o["cost"]}' if o.get('cost') else '')
                            for o in c.get('options', []))
        res = await self.converse(fw, role='choose', schema=CHOOSE_SCHEMA, fresh=True, model=self.esc_model,
                                  effort=self.esc_effort, prompt=self.template(
                                      'choose.md', id=s.id, title=s.title, worktree=w.cwd, model=self.esc_model,
                                      effort=self.esc_effort, question=c['question'], options=options or '(none given)',
                                      leaning=c.get('leaning') or '(none)', why_open=c.get('why_open') or '(not said)',
                                      read=read.rstrip('\n')))
        st.pop('choosing', None)
        st.pop('chooser', None)
        if res.get('decided') and (res.get('answer') or '').strip():
            c.update(by=self.esc_model, answer=res['answer'].strip(), reasons=(res.get('reasons') or '').strip(),
                     what=f'{self.esc_model} decided an open choice: {c["question"][:150]}',
                     detail=f'{res["answer"].strip()}\n\n{(res.get("reasons") or "").strip()}')
            st['answered_choice'] = c['id']
            self.write_choice(c)
            self.set_state(s.id, WORKING)
            self.event(s.id, f'{self.esc_model} decided its open choice; the session goes on with it',
                       c['answer'][:200])
        else:
            self.leave_choice(s, st, c, (res.get('still_open') or res.get('reasons') or '').strip())

    def leave_choice(self, s: Step, st, c, why):
        c.update(by=None, still_open=why, what=f'an open choice left to you: {c["question"][:150]}', detail=why)
        self.write_choice(c)
        self.set_state(s.id, NEEDS_YOU, asked='choice', waiting_choice=c['id'])
        self.event(s.id, 'needs you: an open choice', f'{c["id"]} in {self.dir / "choices.md"}; answer it there or '
                   f'tell Claude, then `{self.command("approve", s.id)} --note "your answer"`', notify=True)

    def choice_answered(self, s: Step, st, note):
        c = self.choice(st.pop('waiting_choice', None))
        st.pop('choice_note', None)
        if c:
            c.update(by='you', answer=note, what=f'you answered an open choice: {c["question"][:150]}', detail=note)
            st['answered_choice'] = c['id']
            self.write_choice(c, answered=True)
        self.save()

    def write_choice(self, c, answered=False):
        """choices.md, an interactive plan (D17): a decision for each call Fable made, which you can overturn;
        a question for each it left to you; and your answer as a decision under it. Only ever added to, so
        what you write in the viewer stays."""
        path = self.dir / 'choices.md'
        if not path.exists():
            path.write_text(f'# Open choices: round {self.round}\n\n**Status:** written by the run as its sessions '
                            f'meet choices nothing settles\n**Date:** {time.strftime("%Y-%m-%d")}\n\n'
                            f'A session that meets a choice with several valid options, which the plan, the design '
                            f'decisions and your preferences don\'t settle, asks instead of picking. '
                            f'{self.esc_model or "The escalation model"} decides it if it can: those calls are '
                            f'decisions here, which you can overturn by telling Claude. The ones it leaves to you '
                            f'are questions: answer here or tell Claude, and `approve <step> --note "..."` passes '
                            f'your answer to the step.\n')
        safe = lambda t: str(t or '').replace('<', '&lt;').strip()
        title = lambda t: re.sub(r'[<>]', '', re.sub(r'\s+', ' ', str(t)).replace('"', "'")).strip()[:90]
        day = time.strftime('%Y-%m-%d')
        head_ = f'\n## {c["id"]}: step {c["key"]}, "{safe(c.get("title", ""))}"\n\n'
        opts = '\n'.join(f'- **{safe(o.get("name"))}**' + (f': {safe(o["cost"])}' if o.get('cost') else '')
                         for o in c.get('options', []))
        if answered:
            text = (f'\n<decision id="D-{c["id"]}" title="{title(c["question"])}" status="locked" date="{day}" '
                    f'from="Q-{c["id"]}">\nYour answer: {safe(c.get("answer"))}\n</decision>\n')
        elif c.get('by'):
            text = (head_ + f'<decision id="D-{c["id"]}" title="{title(c["question"])}" status="proposed" date="{day}">\n'
                    f'{c["by"]} chose: {safe(c.get("answer"))}\n\nThe question: {safe(c["question"])}\n\n'
                    f'The options the session saw:\n\n{opts}\n\n<rationale>{safe(c.get("reasons"))}</rationale>\n'
                    '</decision>\n')
        else:
            choices = ''.join(f'  <option id="o{i}">**{safe(o.get("name"))}**' +
                              (f': {safe(o["cost"])}' if o.get('cost') else '') + '</option>\n'
                              for i, o in enumerate(c.get('options', []), 1))
            text = (head_ + f'<open-question id="Q-{c["id"]}" title="{title(c["question"])}" status="open">\n'
                    f'{safe(c["question"])}\n\nThe session leans to: {safe(c.get("leaning")) or "(none)"}. Why '
                    f'nothing settles it: {safe(c.get("why_open")) or "(not said)"}\n\n' +
                    (f'{self.esc_model or "The escalation model"} left it to you: {safe(c.get("still_open"))}\n\n'
                     if c.get('still_open') else '') +
                    (f'<options select="single">\n{choices}</options>\n' if choices else '') + '</open-question>\n')
        with open(path, 'a') as f:
            f.write(text)

    # ---- the audit queue

    def queue_audit(self, key, kind, **info):
        jobs = self.meta.setdefault('audits', {})
        if key in jobs and jobs[key].get('state') in ('queued', 'running', 'done'):
            return
        jobs[key] = dict(kind=kind, state='queued', queued_at=time.time(), **info)
        self.save()

    def audit_queue(self):
        """Audits Codex can take now: the ones that unblock the most work first, then the oldest."""
        now = time.time()
        q = [k for k, j in self.meta.get('audits', {}).items()
             if j['state'] == 'queued' and j.get('retry_at', 0) <= now and k not in self.audit_tasks
             and not j.get('dropping')]
        return sorted(q, key=lambda k: (self.meta['audits'][k].get('prio') or [9], self.meta['audits'][k]['queued_at']))

    def mergeable_audits(self):
        return [k for k, j in self.meta.get('audits', {}).items()
                if j['state'] == 'merging' and k not in self.audit_tasks and not j.get('dropping')
                and self.can_merge_audit(j)]

    def audit_phase(self, key):
        """codex (waiting for its Codex call, or in it), triage, checks, done, or merging."""
        j = self.meta['audits'][key]
        return 'merging' if j['state'] == 'merging' else j.get('audit', {}).get('phase', 'codex')

    def drop_audit(self, key):
        """A step rebuilt by `retry --fresh` gets an audit of its new build: the audit of the last one,
        and its fixes, are dropped. False while that audit's task is still stopping."""
        job = self.meta.get('audits', {}).get(key)
        if not job:
            return True
        if job['state'] == 'done':  # its fixes are in: its record stays, under another key
            self.meta['audits'][f'{key}-retired-{int(time.time())}'] = self.meta['audits'].pop(key)
            return True
        if (t := self.audit_tasks.get(key)) and not t.done():
            job['dropping'] = True  # not started again while it stops
            t.cancel()
            return False
        self.audit_tasks.pop(key, None)
        self.drop_worktree(self.audit_path(key), self.audit_branch(key), force=True)
        self.meta['audits'].pop(key)
        self.retire_merge(f'merge-audit-{key}')
        self.event(key, 'the audit of its last build is dropped; the new build gets its own')
        return True

    def retire_merge(self, key):
        """Free a merge's key for a new merge of a rebuilt step. One left unfinished keeps its record under
        another key, so the next merge into its worktree puts it back (put_back_merges)."""
        m = self.meta.get('merges', {}).pop(key, None)
        if m and 'before' in m and not m.get('done'):
            self.meta['merges'][f'{key}-retired-{int(time.time())}'] = m

    def audit_work(self, key, job, wt):
        kind, end, start = job['kind'], job['end'], job['start']
        s = self.graph.steps.get(job.get('step') or '')
        involved = ', '.join(job.get('involved') or [])
        notes = self.d['step_notes']
        what = job['label']
        if kind == 'merge':
            task = (f'{job["label"][0].upper()}{job["label"][1:]}, from {involved}. Each side\'s intent is in its handoff '
                    f'note in {notes}/. The audit is of how the merge combined them.')
            read = f'- {notes}/ for {involved}, to see what each side meant'
            look = f'`git show --remerge-diff {start}`, and `git log --oneline {start}..{end}`'
            plan = self.plan_context()
        else:
            task = self.task_context(s) if s else job['label']
            design = self.design_of(s)
            read = (f'- {self.plan_doc}, step {s.id}' + (f', and {design}' if design else '') +
                    f'\n- {self.doc("note", s.id)}: what the step built') if s else f'- {self.doc("known")}'
            if kind == 'fix':
                task = f'{job["label"]}: fixes for P0s an earlier audit left open, listed in {self.doc("known")}.'
                read = f'- {self.doc("known")} and {self.doc("audit", job["source"])}'
            look = f'`git log --oneline {start}..{end}` and `git diff {start}..{end}`'
            plan = self.plan_context(s)
        task += ' It is audited after it was finished: later work may already build on it.'
        checks = s.checks if s else list(self.d['checks'])
        job.setdefault('start_commit', start)
        prio = tuple(job.get('prio') or (1, 0, 1, 999))
        return Work(f'audit-{key}', job, wt, step=s, prio=(max(prio[0], 2), *prio[1:]),  # behind ready steps
                    effort=s.effort if s else 'xhigh', checks=checks, log_dir=self.dir / 'runs' / f'audit-{key}',
                    env=self.env_for(key, f'audit-{key}'), context={'task': task, 'plan': plan},
                    required=lambda: [self.doc('audit', key)],
                    escalation=lambda: dict(what=f'the fixes from the audit of {what}', tries='the session that '
                                            'triaged it, with two fixes', read=read.replace('- ', '').replace('\n', '; '),
                                            look=f'`git log --oneline {end}..HEAD` and `git diff {end}..HEAD`')), \
            dict(what=what, read=read, look=look)

    def audit_path(self, key):
        return self.wt_root / 'audits' / key

    def audit_branch(self, key):
        return f'{self.round}/audit/{key}'

    def fix_path(self, key):
        return self.wt_root / 'fixes' / key

    def fix_branch(self, source):
        return f'{self.round}/fix/{source}'

    async def run_audit(self, key):
        """Audit one finished piece of work in a worktree made from its last commit, then merge what the
        triage fixed into the feature branch, once the work itself is there. Never holds up a step."""
        job = self.meta['audits'][key]
        wt, branch = self.audit_path(key), self.audit_branch(key)
        w, about = self.audit_work(key, job, wt)
        try:
            if job['state'] != 'merging':
                job['state'] = 'running'
                job.setdefault('started_at', time.time())
                self.save()
                if await self.audit_and_triage(key, job, w, about, wt, branch) != 'done':
                    return
            await self.merge_audit(key, job, about, wt, branch)
        except StopRequested:
            if job['state'] == 'running':
                job['state'] = 'queued'
            self.save()
        except StepFailure as e:
            job.update(state='failed', reason=str(e)[:300])
            self.save()
            self.event(key, 'its audit needs you', str(e)[:300], notify=True)
        except Exception as e:
            (self.dir / 'runs' / f'audit-{key}').mkdir(parents=True, exist_ok=True)
            (self.dir / 'runs' / f'audit-{key}' / 'error.log').write_text(traceback.format_exc())
            job.update(state='failed', reason=f'engine error {type(e).__name__}: {e}'[:300])
            self.save()
            self.event(key, 'its audit needs you', job['reason'], notify=True)

    async def audit_and_triage(self, key, job, w, about, wt, branch):
        """Codex, the triage and the checks, in the audit's worktree. 'done', 'later', 'failed' or 'left'."""
        a = job.get('audit', {})
        if self.codex_choice() == 'leave' and a.get('phase', 'codex') == 'codex' and a.get('round', 1) == 1:
            return self.leave_audit(key, job, wt, branch)
        # made from the audited commit, which no merge changes: no need to wait for the merge lock, which a
        # merge session waiting out Claude's limit could hold for hours while Codex sits idle
        self.add_worktree(wt, branch, start=job['end'])
        end, record = job['end'], self.doc('audit', key)

        def scope_for(rnd, base):
            if rnd > 1:
                return f'The fixes made after the first audit: `git diff {base}..HEAD`.'
            if job['kind'] == 'merge':
                return (f'How merge commit {job["start"]} resolved its conflicts: view it with `git show '
                        f'--remerge-diff {job["start"]}`. Also the commits after it: `git log --oneline '
                        f'{job["start"]}..{end}` and `git diff {job["start"]}..{end}`.')
            return (f'Commits {job["start"]}..{end}: view with `git log --oneline {job["start"]}..{end}` and '
                    f'`git diff {job["start"]}..{end}`.')

        def triage_prompt(report, rnd):
            auditor = job.get('audit', {}).get('auditor') or 'Codex'
            first = self.template(  # the job's first session is made for it; so is one taking over from it
                'audit-triage.md', **about, key=key, worktree=wt, branch=branch, report=report, record=record,
                made_from=f'its last commit, {end[:10]}', auditor=auditor,
                checks='\n'.join(f'- `{c}`' for c in w.checks) or '- (none)')
            if rnd == 1:
                return {'prompt': first}
            return {'prompt': self.template('triage.md', key=key, report=report, record=record, auditor=auditor),
                    'fresh_prompt': first}

        res = await self.audit(w, scope_for=scope_for, triage_prompt=triage_prompt,
                               fix_context=f'the audit fixes for {about["what"]}')
        if res == 'later':
            job['state'] = 'queued'
            self.save()
            return res
        if res == 'failed':
            job['state'] = 'failed'
            self.save()
            self.event(key, f'its audit needs you: {job.get("reason", "")}; the worktree is kept at {wt}',
                       notify=True)
            return res
        a = job.get('audit', {})
        job.update(state='merging', calls=a.get('calls', 0), open_p0=a.get('open_p0', []))
        self.save()
        self.drop_worktree(wt)  # the fixes are on the branch; the merge needs no worktree
        return res

    def can_merge_audit(self, job):
        """An audit's fixes sit on top of the work it audited. They go onto the feature branch only once that work
        is there: merging them sooner would bring in a step from the middle of its lane, or a lane's
        meeting, before its time."""
        return is_ancestor(job['end'], self.branch, self.repo)

    async def merge_audit(self, key, job, about, wt, branch):
        a = job.get('audit', {})
        if not self.can_merge_audit(job):
            if not job.get('told_wait'):
                job['told_wait'] = True
                self.save()
                self.event(key, f'audited ({a.get("calls", 0)} Codex call(s)); its fixes go into '
                                f'{self.branch} once {about["what"]} is there')
            return
        async with self.merge_lock(tuple(job.get('prio') or (1, 0, 1, 999))):
            self.check_stop()
            if 'before' not in self.meta.get('merges', {}).get(f'merge-audit-{key}', {}):
                self.put_back_merges(self.feature, f'merge-audit-{key}')  # what's half merged doesn't count
            if not self.can_merge_audit(job):  # a merge that brought the work in was undone meanwhile
                return
            if not await self.merge_into(self.feature, branch, key=f'merge-audit-{key}',
                                         label=f'the audit fixes for {about["what"]}',
                                         involved=job.get('involved') or [job.get('step') or key], audit=False):
                job.update(state='failed', reason=f'its fixes could not be merged into {self.branch}')
                self.save()
                self.event(key, f'its audit fixes could not be merged; they are on the branch {branch}', notify=True)
                return
            self.drop_worktree(wt, branch)
        if a.get('open_p0') and job['kind'] != 'fix' and self.d.get('fix_open_p0s', True):
            self.queue_followup(key, job, a['open_p0'])  # before the audit is done: a rerun finishes either
        job.update(state='done', finished_at=time.time())
        self.save()
        self.event(key, f'audited ({a.get("calls", 0)} Codex call(s)), and its fixes merged')

    async def audit_loop(self):
        """Start audits while Codex has budget, codex_parallel at a time, until the run stops. While Codex is
        out of credits and you chose to leave them, they all start (and are left); if you chose Claude, they
        all start once every step is over, so they never take a session from a step."""
        limit = int(self.d.get('codex_parallel', 2))
        while not (self.stopping() or self.ending):
            for k in [k for k, t in self.audit_tasks.items() if t.done()]:
                self.audit_tasks.pop(k)
            for key in self.mergeable_audits():  # merges need no Codex
                self.audit_tasks[key] = asyncio.create_task(self.run_audit(key))
            # Codex takes `limit` audits at once. One past its Codex call (in its triage, or its checks)
            # waits on Claude, not Codex: it doesn't count, and it carries on while Codex is out.
            codexing = sum(1 for k in self.audit_tasks if self.audit_phase(k) == 'codex')
            choice = self.codex_choice()
            for key in self.audit_queue():
                if self.audit_phase(key) != 'codex' or choice == 'leave' or \
                        (choice == 'claude' and self.steps_over):  # Claude's sessions limit those
                    self.audit_tasks[key] = asyncio.create_task(self.run_audit(key))
                elif self.codex_up() and codexing < limit:
                    codexing += 1
                    self.audit_tasks[key] = asyncio.create_task(self.run_audit(key))
            await asyncio.sleep(self.poll)
        if self.audit_tasks:
            await asyncio.gather(*self.audit_tasks.values(), return_exceptions=True)

    # ---- follow-ups: spare sessions fix the P0s audits left open

    def queue_followup(self, source, job, issues):
        key = f'fix-{source}'
        fol = self.meta.setdefault('followups', {})
        if key not in fol:
            fol[key] = dict(state='queued', source=source, step=job.get('step'), what=job['label'],
                            issues=list(issues), queued_at=time.time())
            self.save()
            self.event(key, 'queued: a spare session will try to fix the P0s the audit left open')

    def spare_session(self):
        """True when no step can use a session now: the slots aren't all taken, and fewer steps are
        working or ready than there are sessions."""
        if self.slots.waiters or self.slots.free <= 0 or time.time() < self.meta.get('paused_until', 0):
            return False
        active = sum(1 for st in self.steps.values() if st['state'] in (WORKING, CHECKING, FINISHING, COMMITTED))
        ready = sum(1 for k, st in self.steps.items() if st['state'] == WAITING and (self.only is None or k in self.only)
                    and all(self.steps[n]['state'] in FINISHED_OK for n in self.graph.steps[k].needs))
        return active + ready < self.sessions

    async def run_followup(self, key):
        f = self.meta['followups'][key]
        f['state'] = 'running'
        self.save()
        wt, branch = self.fix_path(key), self.fix_branch(f['source'])
        s = self.graph.steps.get(f.get('step') or '')
        try:
            async with self.merge_lock(FOLLOWUP_PRIO):  # from the feature branch, with no merge half done
                if not (wt / '.git').exists():
                    self.put_back_merges(self.feature)
                self.add_worktree(wt, branch)
            f.setdefault('start_commit', head(wt))
            self.save()
            checks = s.checks if s else list(self.d['checks'])
            w = Work(key, f, wt, step=s, prio=FOLLOWUP_PRIO, effort=s.effort if s else 'high', checks=checks,
                     log_dir=self.dir / 'runs' / key, env=self.env_for(key, key),
                     context={'task': f'Fixes for the P0s the audit of {f["what"]} left open.', 'plan': f'`{self.plan_doc}`'},
                     escalation=lambda: dict(what=f'the fixes for the P0s the audit of {f["what"]} left open',
                                             tries='the session that wrote them, with two fixes',
                                             read=f'{self.doc("known")} and {self.doc("audit", f["source"])}',
                                             look=f'`git log --oneline {f["start_commit"]}..HEAD`'))
            if not f.get('answered'):
                prompt = self.template('followup.md', what=f['what'], source=f['source'], worktree=wt, branch=branch,
                                       audit_record=self.doc('audit', f['source']),
                                       key=key, issues='\n'.join(f'- {i}' for i in f['issues']),
                                       read=(f'- {self.plan_doc}, step {s.id}, and {self.doc("note", s.id)}' if s else ''),
                                       checks='\n'.join(f'- `{c}`' for c in checks) or '- (none)')
                res = await self.converse(w, role='followup', schema=FIX_SCHEMA, prompt=prompt, fresh_prompt=prompt)
                self.commit_leftovers(w)
                f.update(answered=True, summary=res.get('summary', ''), status=res.get('status'))
                self.save()
            if head(wt) == f['start_commit']:
                f['state'] = 'done'
                self.save()
                self.event(key, 'the P0s are still open: the session fixed nothing', f.get('summary', '')[:200],
                           notify=True)
                self.drop_fix_worktree(key, f)
                return
            if not await self.checks_pass(w, f'the fixes for the P0s of {f["source"]}'):
                f.update(state='failed', reason='its checks still fail, even after Fable tried')
                self.save()
                self.event(key, 'the P0 fixes fail their checks; the worktree is kept at ' + str(wt), notify=True)
                return
            end = head(wt)
            async with self.merge_lock(FOLLOWUP_PRIO):
                self.check_stop()
                if not await self.merge_into(self.feature, branch, key=f'merge-{key}', label=f'the P0 fixes for {f["source"]}',
                                             involved=[f.get('step') or f['source']]):
                    f.update(state='failed', reason=f'its fixes could not be merged into {self.branch}')
                    self.save()
                    return
            # code it changed is audited; what it wrote in the records (why a P0 can't be fixed, say) isn't
            records = tuple(f'{d}/' for d in self.record_dirs()) + tuple(self.record_dirs())
            code = [p for p in git('diff', '--name-only', f'{f["start_commit"]}..{end}', cwd=self.repo).stdout.split()
                    if not p.startswith(records)]
            if code:
                self.queue_audit(key, 'fix', step=f.get('step'), source=f['source'], label=f'the P0 fixes for '
                                 f'{f["source"]}', start=f['start_commit'], end=end, prio=list(FOLLOWUP_PRIO))
            f['state'] = 'done'
            self.save()  # done before the worktree goes: a rerun won't rebuild it from the feature branch
            self.drop_fix_worktree(key, f)
            if f.get('status') == 'stuck':
                self.event(key, 'the P0s are still open: the session could not fix them; what it found is merged',
                           f.get('summary', '')[:200], notify=True)
            else:
                self.event(key, 'the P0 fixes are merged' + ('; their audit is queued' if code else ''), notify=True)
        except StopRequested:
            f['state'] = 'queued'
            self.save()
        except Exception as e:
            (self.dir / 'runs' / key).mkdir(parents=True, exist_ok=True)
            (self.dir / 'runs' / key / 'error.log').write_text(traceback.format_exc())
            f.update(state='failed', reason=f'{type(e).__name__}: {e}'[:300])
            self.save()
            self.event(key, 'the P0 fixes need you', f['reason'], notify=True)

    def drop_fix_worktree(self, key, f):
        """A finished follow-up's worktree and branch go; if they can't, that's clutter, not a failure."""
        try:
            self.drop_worktree(self.fix_path(key), self.fix_branch(f['source']))
        except Exception as e:
            self.event(key, 'its worktree was not removed', f'{type(e).__name__}: {e}'[:200])

    async def followup_loop(self):
        """One follow-up at a time, only when no step can use the session."""
        while not (self.stopping() or self.ending):
            if self.fix_task and self.fix_task.done():
                self.fix_task = None
            q = sorted((k for k, f in self.meta.get('followups', {}).items() if f['state'] == 'queued'),
                       key=lambda k: self.meta['followups'][k]['queued_at'])
            if q and self.fix_task is None and self.spare_session():
                self.fix_task = asyncio.create_task(self.run_followup(q[0]))
            await asyncio.sleep(self.poll)
        if self.fix_task:
            await asyncio.gather(self.fix_task, return_exceptions=True)

    # ---- run

    def apply_requests(self):
        """Pick up `retry` requests, and let blocked steps try again. A request is removed once what it
        did is saved; one waiting for an audit to stop stays for the next poll."""
        taken = []
        for f in sorted((self.dir / 'retries').glob('*.json')):
            sid = f.stem
            try:
                data = json.loads(f.read_text() or '{}')
            except ValueError:
                data = {}
            st = self.steps.get(sid)
            if st and st['state'] == FAILED:
                if data.get('fresh') and st.get('start_commit') and Path(st.get('worktree', '/nonexistent')).exists():
                    try:
                        self.check_worktree(Path(st['worktree']), self.lane_branch(self.graph.steps[sid].lane))
                    except StepFailure as e:
                        taken.append(f)
                        self.event(sid, 'retry --fresh not done', str(e), notify=True)
                        continue
                    if not self.drop_audit(sid):
                        continue  # its audit of the last build is stopping: next poll
                    git('reset', '-q', '--hard', st['start_commit'], cwd=st['worktree'])
                    self.retire_merge(f'merge-{sid}')
                    (self.dir / 'approvals' / f'{sid}.json').unlink(missing_ok=True)
                    # all of the last attempt goes, its approval too: the rebuilt step is signed in to again
                    for k in ('session', 'session_started', 'session_model', 'session_effort', 'turn',
                              'escalated_turn', 'audit', 'check_fixes', 'check_history', 'check_stage',
                              'escalated_checks', 'approved', 'failed_in', 'end_commit', 'merged', 'fixed'):
                        st.pop(k, None)
                    st['state'] = WORKING
                else:
                    back = st.pop('failed_in', WAITING)
                    st['state'] = WAITING if back in (FAILED, BLOCKED) else back
                    st['check_fixes'] = 0
            elif (job := self.meta.get('audits', {}).get(sid)) and job['state'] == 'failed':
                job.update(state='queued', attempts=0, check_fixes=0)
                for k in ('reason', 'retry_at', 'check_stage'):
                    job.pop(k, None)
            elif (fol := self.meta.get('followups', {}).get(sid)) and fol['state'] == 'failed':
                fol.update(state='queued', check_fixes=0)
                fol.pop('reason', None)
            else:
                taken.append(f)
                continue
            taken.append(f)
            if st:
                st.pop('reason', None)
            self.event(sid, 'retry requested' + (', fresh' if data.get('fresh') else ''))
        for st in self.steps.values():
            if st['state'] == BLOCKED:
                st['state'] = WAITING
                st.pop('reason', None)
        self.save()
        for f in taken:
            f.unlink(missing_ok=True)

    def take_run_lock(self):
        """One run of a round at a time: an OS lock on .workflow/<round>/run.lock, held until this process ends however it
        ends, so a dead run's pid, reused after a reboot, can't hold up the next."""
        fd = os.open(self.dir / 'run.lock', os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            try:
                pid = (self.dir / 'run.pid').read_text().strip()
            except OSError:
                pid = '?'
            sys.exit(f'another run of {self.round} is going (pid {pid}); `stop` it first')
        self.run_lock = fd
        (self.dir / 'run.pid').write_text(str(os.getpid()))

    @property
    def ports_note(self) -> Path:
        return running_dir() / f'{hashlib.sha1(self.graph.key.encode()).hexdigest()[:16]}.json'

    def note_ports(self):
        """Tell runs in other repos which ports this round's run holds, until it ends."""
        try:
            self.ports_note.parent.mkdir(parents=True, exist_ok=True)
            self.ports_note.write_text(json.dumps({'key': self.graph.key, 'repo': str(self.repo.resolve()),
                                                   'round': self.round, 'pid': os.getpid(),
                                                   'ports': list(self.graph.port_span())}))
        except OSError:
            pass  # a note for other runs' sake: this run goes on without it

    def port_clash(self):
        """Another round running now whose ports overlap this one's, as (round, its span), or None: one of this
        repo's, from its records, or one in any repo on this machine, from running_dir()."""
        mine = self.graph.port_span()
        for f in sorted(running_dir().glob('*.json')):
            try:
                r = json.loads(f.read_text())
            except (OSError, ValueError):
                continue
            if r.get('key') == self.graph.key or r.get('pid') == os.getpid():
                continue
            if not (r.get('pid') and alive(int(r['pid']))):
                f.unlink(missing_ok=True)  # a run that was killed
                continue
            span = r.get('ports')
            if span and span[0] < mine[1] and mine[0] < span[1]:
                return (r['round'] if r.get('repo') == str(self.repo.resolve()) else
                        f'{r.get("round")} (in {r.get("repo")})'), span
        for state in (self.repo / RECORDS_DIR).glob('*/state.json'):
            if state.parent.name == self.round:
                continue
            try:
                run = json.loads(state.read_text()).get('meta', {}).get('run', {})
            except (OSError, ValueError):
                continue
            span = run.get('ports')
            if run.get('state') == 'running' and run.get('pid') and alive(int(run['pid'])) and span and \
                    span[0] < mine[1] and mine[0] < span[1]:
                return state.parent.name, span
        return None

    def parked(self, sid):
        """The step can't move until you act: it waits on you, or on steps that do."""
        state = self.steps[sid]['state']
        if state == NEEDS_YOU:
            st = self.steps[sid]
            got = st.get('choice_note') is not None if st.get('asked') == 'choice' else st.get('approved')
            return not got and not (self.dir / 'approvals' / f'{sid}.json').exists()
        if state in (WAITING, BLOCKED):
            pending = [n for n in self.graph.steps[sid].needs if not self.finished[n].is_set()]
            return bool(pending) and all(self.parked(n) for n in pending)
        return False

    async def run(self, for_seconds=None, dashboard=True):
        self.take_run_lock()
        self.load_state()  # read now that no other run can change it: one may have ended since __init__
        if self.login:
            self.meta['login'] = self.login
        (self.dir / 'STOP').unlink(missing_ok=True)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, self.shutdown)
        try:
            self.kill_orphans()
            self.book_strays()
            self.meta.pop('busy', None)
            self.meta.pop('billing_stop', None)  # a stop for an API key is the last run's
            self.apply_requests()
            self.apply_choice()
            if self.meta.get('paused_until', 0) <= time.time():  # a limit's reset still to come holds
                self.meta.pop('paused_until', None)
            else:
                self.event('run', f'Claude\'s usage limit resets at {clock(self.meta["paused_until"])}: no session '
                                  'starts until then; Codex goes on')
            for job in [*self.meta.get('audits', {}).values(), *self.meta.get('followups', {}).values()]:
                if job['state'] == 'running':  # a killed run left it: it resumes where it was
                    job['state'] = 'queued'
            self.ensure_feature()
            for lane, lane_ids in self.graph.lanes.items():  # a killed run may have merged a lane's end, and
                if self.steps[lane_ids[-1]]['state'] == MERGED and \
                        not self.lanes.get(lane, {}).get('removed'):  # not yet removed its worktree
                    try:
                        self.remove_lane(lane)
                    except StepFailure as e:
                        self.event(lane, 'lane worktree not removed', str(e))
            for key, f in self.meta.get('followups', {}).items():  # one a killed run marked done, not cleared
                if f['state'] == 'done' and (self.fix_path(key) / '.git').exists():
                    self.drop_fix_worktree(key, f)
            ids = self.ids
            if self.only is not None:
                for sid in ids:
                    for n in self.graph.steps[sid].needs:
                        if n not in ids and self.steps[n]['state'] not in FINISHED_OK:
                            sys.exit(f'{sid} needs {n}, which isn\'t done; add it to --only')
            todo = [k for k in ids if self.steps[k]['state'] not in FINISHED_OK or
                    (self.steps[k]['state'] == DONE and not self.steps[k].get('merged') and
                     (self.graph.is_last_in_lane(k) or self.graph.steps[k].kind in MEETING_KINDS))]
            for sid in self.graph.steps:  # one still to be merged isn't finished till it is
                self.finished[sid] = asyncio.Event()
                if (self.steps[sid]['state'] in FINISHED_OK and sid not in todo) or \
                        (sid not in ids and self.steps[sid]['state'] in SETTLED):
                    self.finished[sid].set()
            start = time.time()
            self.deadline = start + for_seconds if for_seconds is not None else None
            moved, clash = None, self.port_clash()
            if clash and not int(self.d['port_base']):  # its usual ports are taken: the first free block of the others
                for shift in range(1, 8):
                    self.graph.port_first = self.graph.usual_port_first(shift)
                    if not self.port_clash():
                        moved, clash = clash, None
                        break
                else:
                    self.graph.port_first = None
            if clash:
                sys.exit(f'{clash[0]} is running on ports {clash[1][0]}-{clash[1][1] - 1}, which overlap this '
                         f'round\'s ({"-".join(map(str, self.graph.port_span()))}): set port_base in this round\'s '
                         'graph to ports neither uses, or wait for it to end.')
            gap = (self.meta.get('runs') or [{}])[-1].get('ended')  # the last run's end: time with no run going
            for st in [*self.steps.values(), *self.meta.get('audits', {}).values()]:
                if gap and st.get('started_at') and not st.get('finished_at') and gap > st['started_at']:
                    waits = st.setdefault('waits', {})
                    waits['between_runs'] = round(waits.get('between_runs', 0) + max(0.0, start - gap), 1)
                st.pop('wait_now', None)  # a killed run's
            model, effort, why = self.codex_settings()
            self.meta['run'] = {'pid': os.getpid(), 'started': start, 'deadline': self.deadline, 'state': 'running',
                                'sessions': self.sessions, 'round': self.round, 'base': self.base,
                                'branch': self.branch, 'engine': engine_version(), 'model': self.model,
                                'codex_model': model, 'codex_effort': effort, 'codex_why': why,
                                'codex_budget': self.codex_budget_for(None),
                                'ports': list(self.graph.port_span()),
                                'billing': 'api' if self.api_billing else 'plan', 'only': sorted(self.only or []),
                                'grace': float(self.d.get('deadline_grace_minutes', 15)) * 60,
                                'goal': dict(self.goal) if self.goal else None, 'spent': 0}
            self.meta.setdefault('runs', []).append(dict(self.meta['run']))  # every run, not just the last (F-6)
            self.save()
            self.note_ports()
            if moved:
                a, b = self.graph.port_span()
                self.event('run', f'ports {a}-{b - 1}: its usual ones overlap those of {moved[0]}, which is running')
            if dashboard:
                self.serve_dashboard()
            self.event('run', f'starting: {len(todo)} step(s) to go, {self.sessions} session(s) at once' +
                       (f'; it runs until {clock(self.deadline)}' if self.deadline else '') +
                       (f'; spend goal ${self.goal["usd"]:.2f} by {day_clock(self.goal["by"])}, extra usage allowed, '
                        f'up to {self.goal["max_sessions"]} sessions' if self.goal else ''))
            tasks = {asyncio.create_task(self.run_step(k), name=k) for k in todo}
            self.steps_over = not tasks  # so a run with only audits left doesn't send one to Codex first
            loops = []
            while True:
                if not (self.stopping() or self.ending) and not any(not t.done() for t in loops):
                    loops = [asyncio.create_task(self.audit_loop()), asyncio.create_task(self.followup_loop())]
                if tasks:
                    _, tasks = await asyncio.wait(tasks, timeout=self.poll)
                else:
                    await asyncio.sleep(self.poll)
                self.respawn_retries(tasks)
                self.apply_choice()
                self.sample_load()
                self.pace_goal()
                self.check_deadline()
                # Steps still going keep the run going, unless, with no time budget, all they wait for is you:
                # then it ends once nothing else can start, and the next run goes on with them.
                if tasks and not (self.deadline is None and all(self.parked(t.get_name()) for t in tasks)):
                    self.steps_over = False  # a retry may have started a step again
                    continue
                self.steps_over = True
                if self.stopping() or self.ending:
                    if all(t.done() for t in loops):
                        break
                    continue
                self.ask_codex_choice()
                if self.nothing_left() or (self.deadline is None and self.idle_out()):
                    self.ending = True
                    continue
                if self.deadline:
                    self.tell_waiting()
            for t in tasks:  # steps waiting on you
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.summary()
        except BaseException as e:
            if not isinstance(e, (SystemExit, KeyboardInterrupt, asyncio.CancelledError)):
                self.end_run(f'error: {type(e).__name__}: {e}'[:300])
            raise
        finally:
            self.end_run()
            (self.dir / 'run.pid').unlink(missing_ok=True)
            self.save()

    def end_run(self, why=None):
        """The run is over: when and why, on it and in the list of the round's runs. The first reason given
        stands."""
        run = self.meta.get('run') or {}
        if run.get('pid') != os.getpid() or (run.get('state') == 'ended' and run.get('why')):
            return  # not this process's run (it stopped before starting one), or already ended
        if why is None:
            asks = self.needs_you() if hasattr(self, 'ids') else []
            why = ('stopped: a session ran on an API key' if self.billing_stopped else
                   "time's up" if self.time_up else
                   'stopped with `stop`' if (self.dir / 'STOP').exists() else
                   'finished' if self.nothing_left() else
                   'nothing more can start' + (f'; needs you: {", ".join(asks)}' if asks else '') +
                   ('; asked what to do with the audits waiting for Codex credits' if self.choice_pending() else ''))
        run.update(state='ended', ended=time.time(), why=why)
        self.ports_note.unlink(missing_ok=True)
        for r in reversed(self.meta.get('runs', [])):
            if r.get('started') == run.get('started'):
                r.update(state='ended', ended=run['ended'], why=why, sessions=run.get('sessions'),
                         **{k: run[k] for k in ('spent', 'extra', 'pace', 'goal') if k in run})
                break

    def respawn_retries(self, tasks):
        if not any((self.dir / 'retries').glob('*.json')):
            return
        before = {k: v['state'] for k, v in self.steps.items()}
        self.apply_requests()
        self.ending = False
        for sid in self.ids:  # a step outside --only goes on in a run that has it
            if before[sid] in (FAILED, BLOCKED) and self.steps[sid]['state'] not in (FAILED, BLOCKED):
                self.finished[sid] = asyncio.Event()
                tasks.add(asyncio.create_task(self.run_step(sid), name=sid))

    def check_deadline(self):
        """At the deadline nothing new starts; work under way gets a grace period, then is stopped,
        and the next run resumes it."""
        if not self.deadline:
            return
        grace = self.meta['run']['grace']
        if not self.time_up and time.time() >= self.deadline:
            self.time_up = True
            self.event('run', f'time\'s up: nothing new starts, and work under way has until '
                              f'{clock(self.deadline + grace)} to finish', notify=True)
        if self.time_up and time.time() >= self.deadline + grace:
            self.event('run', 'the grace period is over: the sessions still running are stopped, and the next run '
                              'resumes them')
            self.stop_children()
            self.meta.pop('busy', None)
            self.summary()
            self.end_run("time's up, and the grace period is over")
            (self.dir / 'run.pid').unlink(missing_ok=True)
            self.save()
            os._exit(0)

    def open_work(self):
        audits = [k for k, j in self.meta.get('audits', {}).items() if j['state'] in ('queued', 'running', 'merging')]
        fixes = [k for k, f in self.meta.get('followups', {}).items() if f['state'] in ('queued', 'running')]
        return audits, fixes

    def needs_you(self):
        out = [k for k in self.ids if self.steps[k]['state'] in (FAILED, NEEDS_YOU)]
        out += [k for k, j in self.meta.get('audits', {}).items() if j['state'] == 'failed']
        out += [k for k, f in self.meta.get('followups', {}).items() if f['state'] == 'failed']
        return out

    def nothing_left(self):
        """Every step is done or merged, and every audit and P0 fix with it, none stopped for you: the run can
        end early. With a time budget, one that stopped waits for your `retry`."""
        audits, fixes = self.open_work()
        stopped = [k for k, j in [*self.meta.get('audits', {}).items(), *self.meta.get('followups', {}).items()]
                   if j['state'] == 'failed']
        return all(self.steps[k]['state'] in FINISHED_OK for k in self.ids) and not audits and not fixes and \
            not stopped

    def idle_out(self):
        """Without a time budget, the run ends once the steps are over and nothing more can start: no audit
        or P0 fix running or able to start, after waiting up to three Codex retry periods for Codex."""
        if self.audit_tasks or (self.fix_task and not self.fix_task.done()) or self.mergeable_audits():
            self.idle_since = None
            return False
        audits, fixes = self.open_work()
        if fixes and self.spare_session():
            return False
        if not [k for k in audits if self.meta['audits'][k]['state'] == 'queued']:
            return True  # fixes that wait on a step that isn't done wait for the next run
        if self.choice_pending():
            return True  # you were asked about the audits waiting for Codex credits: the next run does what you chose
        if self.codex_choice() in ('claude', 'leave') and self.audit_queue():
            return False
        if self.codex_up() and self.audit_queue():
            return False
        self.idle_since = self.idle_since or time.time()
        return time.time() - self.idle_since > 3 * float(self.d.get('codex_retry_minutes', 30)) * 60

    def tell_waiting(self):
        """With a time budget, say once what the run is waiting for when the steps are over."""
        audits, fixes = self.open_work()
        needs = self.needs_you()
        if self.audit_tasks or (self.fix_task and not self.fix_task.done()):
            return
        note = ('needs', tuple(needs), tuple(audits), self.codex_up(), self.codex_choice())
        if note in self.told:
            return
        self.told.add(note)
        bits = []
        if needs:
            bits.append(f'{", ".join(needs)} need you')
        queued = [k for k in audits if self.meta['audits'][k]['state'] == 'queued']
        if queued and (c := self.meta.get('codex_credits')) and self.codex_choice() not in ('claude', 'leave'):
            bits.append(f'{len(queued)} audit(s) wait for Codex credits; one tries again at {clock(c["probe_at"])}' +
                        ('; `audits claude` or `audits leave` lets them go on' if self.steps_over else ''))
        elif queued and not self.codex_up():
            bits.append(f'{len(queued)} audit(s) wait for Codex, back at {clock(self.meta.get("codex_retry_at"))}')
        if bits:
            self.event('run', f'{"; ".join(bits)}. The run keeps waiting until {clock(self.deadline)}: '
                              f'`approve` or `retry` and it goes on', notify=bool(needs))

    def summary(self):
        counts = {}
        for k in getattr(self, 'ids', self.steps):
            counts[self.steps[k]['state']] = counts.get(self.steps[k]['state'], 0) + 1
        audits, fixes = self.open_work()
        needs = self.needs_you() if hasattr(self, 'ids') else []
        word = 'time\'s up' if self.time_up else ('stopped' if (self.dir / 'STOP').exists() else 'over')
        if self.goal and (run := self.meta.get('run')):
            self.event('run', f'spent ${run.get("spent", 0):.2f} at API prices against the ${self.goal["usd"]:.2f} goal'
                              + (f', ${run["extra"]:.2f} of it as extra usage' if run.get('extra') else ''))
        for c in self.window_report(self.run_windows)[::-1]:  # how the sessions used Claude's windows
            self.event('run', f'Claude\'s window to {clock(c["resets_at"])}: {c["used"] or 0:.0%} used', c['text'])
        self.event('run', word, ', '.join(f'{v} {k}' for k, v in sorted(counts.items())) +
                   (f'; audits still to do: {", ".join(audits)}' if audits else '') +
                   (f'; P0 fixes still to do: {", ".join(fixes)}' if fixes else '') +
                   (f'; left unaudited: {", ".join(left)}' if (left := [k for k, j in self.meta.get('audits', {}).items()
                                                                       if j['state'] == 'left']) else '') +
                   (f'; need you: {", ".join(needs)}' if needs else ''), notify=True)

    # ---- the status page

    def serve_dashboard(self):
        try:
            url = start_dashboard(self.dir, self.graph, dashboard_port(self.graph), self.repo)
        except OSError as e:
            self.event('run', 'the status page could not start', str(e))
            return
        (self.dir / 'dashboard.json').write_text(json.dumps({'url': url, 'pid': os.getpid(),
                                                             'started': started_at(os.getpid())}))
        self.event('run', f'status page: {url}')


# --------------------------------------------------------------------------- the status page

def read_tail(path: Path, lines=60, chunk=65536):
    if not path.exists():
        return []
    with open(path, 'rb') as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - chunk))
        text = f.read().decode(errors='replace')
    return text.splitlines()[-lines:] if size <= chunk else text.splitlines()[1:][-lines:]


def snapshot(state_dir: Path, graph: Graph, repo: Path | None = None) -> dict:
    """Everything the status page and `status` show, read from the state file, so it works whether or not
    a run is going."""
    try:
        data = json.loads((state_dir / 'state.json').read_text())
    except (FileNotFoundError, ValueError):
        data = {}
    steps, meta, lanes = data.get('steps', {}), data.get('meta', {}), data.get('lanes', {})
    audits, fols = meta.get('audits', {}), meta.get('followups', {})
    usage = meta.get('usage', {})
    by_key = usage.get('by_key', {})
    busy = meta.get('busy', {})
    now = time.time()
    run = dict(meta.get('run', {}))
    run['alive'] = bool(run.get('pid')) and run.get('state') == 'running' and alive(int(run['pid']))
    run['runs'] = len(meta.get('runs') or [])
    d = graph.defaults
    repo = Path(repo) if repo else state_dir.parent.parent  # .workflow/<round> is in the repo

    def mine(key, sid):
        return key == sid or key.endswith(f'-{sid}')

    run_end = now if run['alive'] else (run.get('ended') or now)
    out, needs = [], []
    for s in sorted(graph.steps.values(), key=lambda s: s.index):
        st = steps.get(s.id, {'state': WAITING})
        job, fix = audits.get(s.id, {}), fols.get(f'fix-{s.id}', {})
        a = job.get('audit', {})
        doing = [dict(v, key=k, kind=kind) for kind in ('claude', 'codex') for k, v in busy.get(kind, {}).items()
                 if run['alive'] and mine(k, s.id)]
        out.append({
            'id': s.id, 'title': s.title, 'lane': s.lane, 'kind': s.kind, 'gate': s.gate, 'needs': s.needs,
            'asked': st.get('asked') if st.get('state') == NEEDS_YOU else None,
            'level': graph.level[s.id], 'state': st.get('state', WAITING), 'audit': job.get('state'),
            'codex_calls': a.get('calls', 0), 'open_p0': len(a.get('open_p0') or []), 'p0_fix': fix.get('state'),
            'escalations': st.get('escalations', []), 'overturns': st.get('overturns', []),
            'reason': st.get('reason', ''), 'audit_reason': job.get('reason', '') if job.get('state') == 'failed' else '',
            'started_at': st.get('started_at'), 'finished_at': st.get('finished_at'),
            'time': step_time(st, run_end),
            'cost': round(sum(v for k, v in by_key.items() if mine(k, s.id)), 2), 'doing': doing})
        if st.get('state') == NEEDS_YOU:
            asked = st.get('asked', 'after')
            c = next((c for c in meta.get('choices', []) if c['id'] == st.get('waiting_choice')), None)
            if asked == 'before':
                what = (f'{s.id} waits for you before it starts: ' +
                        (s.notes or 'its entry in the plan says what to weigh in on.') + ' Your note goes into its brief.')
            elif asked == 'choice' and c:
                what = (f'{s.id} met an open choice it was left to you to make: {c["question"]} Answer {c["id"]} in '
                        f'{RECORDS_DIR}/{graph.round}/choices.md, or tell Claude.')
            else:
                what = (f'{s.id} needs you: follow {d["step_notes"]}/{s.id}-instructions.md in its worktree, then tell '
                        'the run what you found.')
            needs.append({'key': s.id, 'what': what, 'asked': asked,
                          'command': command_line(repo, graph, 'approve', s.id, '--note',
                                                  {'before': 'your note', 'choice': 'your answer'}.get(asked, 'what you found'))})
        elif st.get('state') == FAILED:
            needs.append({'key': s.id, 'what': f'{s.id} stopped: {st.get("reason", "")}',
                          'command': command_line(repo, graph, 'retry', s.id)})
    jobs = []
    for k, j in audits.items():
        a = j.get('audit', {})
        jobs.append({'key': k, 'kind': j.get('kind', 'step'), 'label': j.get('label', k), 'state': j['state'],
                     'calls': a.get('calls', 0), 'attempts': j.get('attempts', 0), 'retry_at': j.get('retry_at'),
                     'open_p0': len(a.get('open_p0') or []), 'queued_at': j.get('queued_at'),
                     'finished_at': j.get('finished_at'), 'reason': j.get('reason', ''),
                     'auditor': a.get('auditor'), 'time': step_time(j, run_end)})
        if j['state'] == 'failed':
            needs.append({'key': k, 'what': f'The audit of {j.get("label", k)} stopped: {j.get("reason", "")}',
                          'command': command_line(repo, graph, 'retry', k)})
    followups = []
    for k, f in fols.items():
        followups.append({'key': k, 'source': f['source'], 'state': f['state'], 'issues': f.get('issues', []),
                          'reason': f.get('reason', '')})
        if f['state'] == 'failed':
            needs.append({'key': k, 'what': f'The P0 fixes for {f["source"]} stopped: {f.get("reason", "")}',
                          'command': command_line(repo, graph, 'retry', k)})
    choice = meta.get('codex_choice', {})
    waiting = [k for k, j in audits.items() if j['state'] == 'queued' and j.get('audit', {}).get('phase', 'codex') == 'codex']
    if meta.get('codex_credits') and choice.get('asked') and not choice.get('answer') and waiting:
        needs.append({'key': 'audits', 'what': f'{len(waiting)} audit(s) wait for Codex, which is out of credits: '
                                               '`audits wait` keeps them waiting, `audits claude` has Claude audit '
                                               'them, read-only, `audits leave` leaves them unaudited.',
                      'command': command_line(repo, graph, 'audits', 'claude')})
    events = []
    for line in read_tail(state_dir / 'events.jsonl'):
        try:
            events.append(json.loads(line))
        except ValueError:
            pass
    return {
        'now': now, 'run': run,
        'time': {'started': run.get('started'), 'deadline': run.get('deadline'), 'grace': run.get('grace')},
        'goal': {**run['goal'], 'spent': run.get('spent', 0), 'extra': run.get('extra', 0), 'pace': run.get('pace')}
        if run.get('goal') else None,
        'claude': {'sessions': run.get('sessions') or int(d.get('sessions', 5)),
                   'paused_until': meta.get('paused_until', 0) if run['alive'] else 0,
                   'limit': meta.get('claude_limit'), 'usage': usage.get('claude', {}),
                   'busy': busy.get('claude', {}) if run['alive'] else {}, 'model': d.get('model', 'claude-opus-5-5'),
                   'escalate_model': d.get('escalate_model', 'claude-fable-5-2'),
                   'windows': [calibrate(w, now, graph.width()) for w in
                               sorted(meta.get('windows', {}).values(), key=lambda w: -w['resets_at'])[:8]],
                   'login': meta.get('login'), 'billing_stop': meta.get('billing_stop')},
        'codex': {'retry_at': meta.get('codex_retry_at', 0),
                  'up': now >= meta.get('codex_retry_at', 0) and not meta.get('codex_credits'),
                  'credits': meta.get('codex_credits'), 'choice': meta.get('codex_choice'),
                  'usage': usage.get('codex', {}), 'busy': busy.get('codex', {}) if run['alive'] else {},
                  'parallel': int(d.get('codex_parallel', 2)),
                  'model': run.get('codex_model') or d.get('codex_model'), 'effort': run.get('codex_effort')},
        'steps': out, 'lanes': [{'name': l, 'removed': bool(lanes.get(l, {}).get('removed'))} for l in graph.lanes],
        'levels': max(graph.level.values()) + 1, 'critical': graph.critical_path(), 'target': d.get('target'),
        'jobs': jobs, 'followups': followups, 'needs_you': needs, 'events': events[::-1],
    }


ENGINE_FILES = ('workflow.py', 'report.py', 'status.html')


def local_engine(repo) -> Path | None:
    """The repo's own copy of the engine, if `eject` made one and this isn't it (D10)."""
    p = Path(repo) / CONFIG_DIR / 'engine' / 'workflow.py'
    return p if p.is_file() and p.resolve() != Path(__file__).resolve() else None


def cmd_eject(repo: Path, force=False):
    """D10's way out: a copy of the engine, its page, report and prompts in tools/workflow/engine/, for a
    repo that needs to patch it. From then on the skill's engine hands every command in that repo to it."""
    dest = Path(repo) / CONFIG_DIR / 'engine'
    if dest.exists() and not force:
        sys.exit(f'{dest} exists: --force replaces its files with the skill\'s, and loses any patch in them')
    dest.mkdir(parents=True, exist_ok=True)
    for f in ENGINE_FILES:
        shutil.copy2(SCRIPT_DIR / f, dest / f)
    shutil.copytree(SCRIPT_DIR / 'prompts', dest / 'prompts', dirs_exist_ok=True)
    v = engine_version()
    (dest / 'README.md').write_text(
        f'# The workflow engine, ejected\n\nCopied from the workflow skill ({SCRIPT_DIR}) on '
        f'{time.strftime("%Y-%m-%d")}' + (f', at its commit {v["commit"]}' if v.get('commit') else '') +
        f' (workflow.py {v["sha256"]}).\n\nThe skill hands every command in this repo to this copy, so patch it '
        'here. To go back to the skill\'s engine, delete this folder. Prompts in tools/workflow/prompts/ still '
        'override the ones here.\n')
    print(f'Copied the engine to {dest}. Every command in this repo now runs it; delete the folder to go back.')


def cmd_checks(orch: Orchestrator):
    """Phase 2: the round's setup and every distinct check, run once on the base branch in a throwaway
    worktree, so a check that can't run at all shows up before any session is paid for."""
    base = orch.base or git('symbolic-ref', '-q', '--short', 'HEAD', cwd=orch.repo, check=False).stdout.strip() or 'HEAD'
    checks: dict[str, list[str]] = {}
    for s in sorted(orch.graph.steps.values(), key=lambda s: s.index):
        for c in s.checks:
            checks.setdefault(c, []).append(s.id)
    tmp = Path(tempfile.mkdtemp(prefix='workflow-checks-'))
    wt = tmp / orch.repo.name
    git('worktree', 'add', '--detach', '-q', str(wt), base, cwd=orch.repo)
    env = orch.env_for('checks', next(iter(orch.graph.lanes)))
    limit = float(orch.d.get('check_timeout_minutes', 30)) * 60
    print(f'On {base}, in a throwaway worktree. A check may fail here and still be right, since the steps add '
          'what it tests; one that cannot run at all (a missing command, a bad path) is worth fixing first.\n',
          flush=True)

    def one(cmd, label):
        t0 = time.time()
        try:
            p = subprocess.run(cmd, shell=True, cwd=wt, env=env, capture_output=True, text=True, timeout=limit)
            rc, out = p.returncode, (p.stdout or '') + (p.stderr or '')
        except subprocess.TimeoutExpired:
            rc, out = None, f'(timed out after {span(limit)})'
        word = 'ok' if rc == 0 else 'cannot run' if rc in (126, 127) else 'timed out' if rc is None else f'failed ({rc})'
        print(f'  {word:12} {span(time.time() - t0):>6}  {cmd}  [{label}]', flush=True)
        if rc != 0:
            print(textwrap.indent(tail(out.strip(), 1200), '      '), flush=True)
        return rc == 0

    try:
        ok = True
        if orch.d['setup']:
            if orch.d['setup_when'] and not (wt / orch.d['setup_when']).exists():
                print(f'  setup skipped: {orch.d["setup_when"]} is not on {base} yet, so the steps run it once it is')
            else:
                ok = all(one(c, 'setup') for c in orch.d['setup'])
        if not ok:
            print('\nThe setup failed, so the checks were not run.')
        else:
            passed = {c: one(c, ', '.join(ids) if len(ids) <= 6 else f'{len(ids)} steps') for c, ids in checks.items()}
            print(f'\n{sum(passed.values())} of {len(passed)} check(s) pass on {base}.')
            idle = [s.id for s in sorted(orch.graph.steps.values(), key=lambda s: s.index)
                    if s.checks and all(passed[c] for c in s.checks)]
            if idle:
                print(f'\nEvery check of {len(idle)} step(s) already passes on {base}: {", ".join(idle)}. Their checks '
                      'can show only that they broke nothing, not that they built anything, so the audit is all '
                      'that would notice an empty step. Unless a step only reshapes code, give it a check that fails '
                      'until it is built: its own tests, named after it and selected by id (-k test_<id>_).')
    finally:
        git('worktree', 'remove', '--force', str(wt), cwd=orch.repo, check=False)
        shutil.rmtree(tmp, ignore_errors=True)


@functools.cache
def engine_version() -> dict:
    """Which engine ran: its commit in the skill's repo, whether it had changes not committed, and a hash of
    workflow.py itself, so a run's records say what made them."""
    out = {'sha256': hashlib.sha256((SCRIPT_DIR / 'workflow.py').read_bytes()).hexdigest()[:12]}
    r = subprocess.run(['git', 'log', '-1', '--format=%H', '--', '.'], cwd=SCRIPT_DIR, capture_output=True, text=True)
    if r.returncode == 0 and r.stdout.strip():
        out['commit'] = r.stdout.strip()[:12]
        d = subprocess.run(['git', 'status', '--porcelain', '--', '.'], cwd=SCRIPT_DIR, capture_output=True,
                           text=True)
        out['changed'] = bool(d.stdout.strip())
    return out


def dashboard_port(graph: Graph) -> int:
    """The round's status-page port: dashboard_port if set, else one worked out from the repo and the round, so
    a round's page keeps its address from run to run and two rounds' pages rarely collide."""
    port = int(graph.defaults.get('dashboard_port') or 0)
    return port or 39000 + zlib.crc32(graph.key.encode()) % 1000


def start_dashboard(state_dir: Path, graph: Graph, port: int, repo: Path | None = None) -> str:
    """Serve the status page on 127.0.0.1 from a background thread: on port, else on one the kernel picks."""
    page = SCRIPT_DIR / 'status.html'

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            host = (self.headers.get('Host') or '').rsplit(':', 1)[0]
            if host not in ('127.0.0.1', 'localhost'):  # refuse other names that point here (DNS rebinding)
                self.send_error(403)
                return
            path = self.path.split('?', 1)[0]
            if path in ('/', '/index.html'):
                body, ctype = page.read_bytes(), 'text/html; charset=utf-8'
            elif path == '/api/state':
                body, ctype = json.dumps(snapshot(state_dir, graph, repo)).encode(), 'application/json'
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    last = None
    for p in ([0] if port == 0 else [port, 0]):  # the kernel's pick is above the tests' ports (port_base)
        try:
            srv = ThreadingHTTPServer(('127.0.0.1', p), Handler)
            break
        except OSError as e:
            last = e
    else:
        raise last
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f'http://127.0.0.1:{srv.server_address[1]}/'


# --------------------------------------------------------------------------- commands

def command_line(repo: Path, graph: Graph, *args) -> str:
    """A command for you to copy: the engine's full path, the repo, and the round (by name when its graph is in
    tools/workflow/<round>/, else by the graph file's path), then args."""
    out = ['python3', str(SCRIPT_DIR / 'workflow.py'), '--repo', str(Path(repo).resolve())]
    standard = (Path(repo) / CONFIG_DIR / graph.round / 'graph.toml').resolve()
    if graph.path and Path(graph.path).resolve() != standard:
        out += ['--graph', str(graph.path)]
    else:
        out += ['--round', graph.round]
    return shlex.join(out + [str(a) for a in args])


def repo_root(path: Path) -> Path:
    r = subprocess.run(['git', 'rev-parse', '--show-toplevel'], cwd=str(path), capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f'{path} is not in a git repository')
    return Path(r.stdout.strip())


def cmd_graph(args, graph: Graph, repo: Path | None = None):
    if args.mermaid:
        print(graph.mermaid())
        return
    d = graph.defaults
    base = d['base'] or '(the branch checked out at the first run)'
    print(f'Round {graph.round}: {len(graph.steps)} steps in {len(graph.lanes)} lanes; '
          f'{base} -> {d["branch"] or "workflow/" + graph.round}')
    models = sorted({graph.build_model(s, getattr(args, 'model', None)) for s in graph.steps.values()})
    print(f'Builds on {", ".join(models)} at {d["effort"]} effort; escalates to '
          f'{d["escalate_model"] or "(nothing)"} at {d["escalate_effort"]}.')
    try:
        model, effort, why = resolve_codex(d['codex_model'], d['codex_effort'])
        print(f'Codex audits on {why}; effort {effort}; up to {d["codex_budget"]} call(s) each.')
    except (OSError, ValueError, GraphError) as e:
        print(f'Codex: {e}')
    for w in [*graph.warnings, graph.fable_warning(getattr(args, 'model', None))]:
        if w:
            print(f'Warning: {w}')
    print('\nLanes:')
    for lane, ids in graph.lanes.items():
        print(f'  {lane:14} {" -> ".join(ids)}')
    print('\nLevels:')
    by = {}
    for k, lv in graph.level.items():
        by.setdefault(lv, []).append(k)
    for lv in sorted(by):
        print(f'  {lv}: {", ".join(sorted(by[lv], key=lambda k: graph.steps[k].index))}')
    cp = graph.critical_path()
    print(f'\nCritical path, {len(cp)} steps: {", ".join(cp)}')
    n = args.sessions if args.sessions is not None else int(d['sessions'])
    print(f'\nRun order with {n} session(s), if each step took one round:')
    for i, (go, wait) in enumerate(graph.simulate(n), 1):
        print(f'  {i:2}  {", ".join(go):14}' + (f'  ready but waiting: {", ".join(wait)}' if wait else ''))


def cmd_rounds(repo: Path):
    """Each round in tools/workflow/, newest first: how far it got and whether a run is going."""
    rounds = find_rounds(repo)
    if not rounds:
        print(f'No rounds in {repo / CONFIG_DIR}: plan one first (a graph.toml in tools/workflow/<round>/).')
        return
    newest = newest_round(repo)
    for name in sorted(rounds, key=lambda r: r != newest):
        try:
            g = load_graph(rounds[name], repo)
        except (GraphError, tomllib.TOMLDecodeError) as e:
            print(f'{name:20} graph has a problem: {e}')
            continue
        try:
            data = json.loads((repo / RECORDS_DIR / name / 'state.json').read_text())
        except (OSError, ValueError):
            data = {}
        steps, run = data.get('steps', {}), data.get('meta', {}).get('run', {})
        done = sum(1 for k in g.steps if steps.get(k, {}).get('state') in FINISHED_OK)
        going = run.get('state') == 'running' and run.get('pid') and alive(int(run['pid']))
        when = 'running now' if going else (f'last run ended {day_clock(run["ended"])}' if run.get('ended') else
                                            'not run yet')
        print(f'{name:20} {done}/{len(g.steps)} steps done; {when}; branch '
              f'{g.defaults["branch"] or "workflow/" + name}')


def cmd_status(orch: Orchestrator):
    snap = snapshot(orch.dir, orch.graph, orch.repo)
    run, t, cl, cx = snap['run'], snap['time'], snap['claude'], snap['codex']
    now = snap['now']
    if run.get('alive'):
        line = f'Running since {clock(t["started"])}'
        if t.get('deadline'):
            left = t['deadline'] - now
            line += (f', until {clock(t["deadline"])} ({left / 3600:.1f}h left)' if left > 0 else
                     f'; time\'s up, work under way finishing by {clock(t["deadline"] + (t.get("grace") or 0))}')
        print(line + '.')
    else:
        print('Not running' + (f'; the last run ended at {clock(run.get("ended"))}.' if run.get('ended') else '.'))
    cost = sum(m.get('cost', 0) for m in cl['usage'].values())
    print(f'Claude: {len(cl["busy"])} of {cl["sessions"]} sessions busy' +
          (f'; paused for its usage limit until {clock(cl["paused_until"])}' if cl['paused_until'] > now else '') +
          f'; ${cost:,.2f} so far at API prices.')
    q = [j for j in snap['jobs'] if j['state'] == 'queued']
    done = [j for j in snap['jobs'] if j['state'] in ('done', 'merging')]
    left = [j for j in snap['jobs'] if j['state'] == 'left']
    credits = cx.get('credits')
    print(f'Codex: ' + ('up' if cx['up'] else f'out of credits since {day_clock(credits["since"])}, one audit tries '
                        f'again at {clock(credits["probe_at"])}' if credits else f'out until {clock(cx["retry_at"])}') +
          f'; {len(cx["busy"])} auditing, {len(q)} queued, {len(done)} done' +
          (f', {len(left)} left unaudited' if left else '') + f'; {cx["usage"].get("calls", 0)} call(s)' +
          (f', ${cx["usage"]["cost"]:,.2f} at API prices.' if cx['usage'].get('cost') else '.'))
    if (cx.get('choice') or {}).get('answer') and credits:
        print(f'While it has no credits: `audits {cx["choice"]["answer"]}`.')
    if g := snap.get('goal'):
        pace = g.get('pace') or {}
        print(f'Spend goal: ${g["spent"]:,.2f} of ${g["usd"]:,.2f} by {day_clock(g["by"])}' +
              (f' ({pace["state"]}; ${pace["expected"]:,.2f} by now)' if pace else '') +
              (f', ${g["extra"]:,.2f} of it as extra usage' if g.get('extra') else '') + '.')
    fixes = [f for f in snap['followups'] if f['state'] in ('queued', 'running')]
    if fixes:
        print(f'P0 fixes waiting for a spare session: {", ".join(f["key"] for f in fixes)}.')
    if cl.get('billing_stop'):
        print(f'Stopped: a session ran on an API key ({cl["billing_stop"]}), not your subscription.')
    if cl['windows']:
        print("\nClaude's five-hour windows, newest first:")
        for c in cl['windows'][:3]:
            used = f'{c["used"]:.0%}' if c['used'] is not None else '?'
            print(f'  {day_clock(c["start"])}-{clock(c["resets_at"])}  {used:>4} used  sessions '
                  f'{"/".join(map(str, c["sessions"])) or "?"}  {VERDICTS[c["verdict"]]}')
            print('    ' + c['text'])
    page = orch.dir / 'dashboard.json'
    if run.get('alive') and page.exists():
        print('Status page:', json.loads(page.read_text())['url'])
    print(f'\n{"step":5} {"lane":13} {"state":10} {"audit":8} {"time":>6} {"cost":>8}  notes')
    for s in snap['steps']:
        st = orch.steps[s['id']]
        tm = s['time']
        mins = span(tm['working']) if tm else ''
        notes = []
        if tm and sum(tm['waits'].values()) >= 60:
            notes.append('waited ' + ', '.join(f'{span(v)} for {WAIT_WORDS.get(k, k)}' for k, v in tm['waits'].items()))
        if s['escalations']:
            notes.append(f'{orch.esc_model} resolved ' + ', '.join(s['escalations']))
        if s['state'] == NEEDS_YOU:
            notes.append({'before': f'weigh in before it starts: approve {s["id"]} --note "..."',
                          'choice': f'an open choice for you in {orch.dir / "choices.md"}: approve {s["id"]} --note "..."'}
                         .get(s.get('asked'), f'see {orch.doc("instructions", s["id"])}, then: approve {s["id"]} --note "..."'))
        if s['state'] in (FAILED, BLOCKED) and s['reason']:
            notes.append(s['reason'])
        if s['audit_reason']:
            notes.append(f'audit: {s["audit_reason"]}')
        if s['open_p0']:
            notes.append(f'{s["open_p0"]} open P0' + (f', fix {s["p0_fix"]}' if s['p0_fix'] else ''))
        if s['overturns']:
            notes.append('overturns ' + ', '.join(s['overturns']))
        if s['state'] == WAITING:
            waiting = [n for n in s['needs'] if orch.steps[n]['state'] not in FINISHED_OK]
            if waiting:
                notes.append('needs ' + ', '.join(waiting))
        print(f'{s["id"]:5} {s["lane"]:13} {s["state"]:10} {(s["audit"] or ""):8} {mins:>6} '
              f'{("$%.2f" % s["cost"]) if s["cost"] else "":>8}  {"; ".join(notes)}')
    other = [j for j in snap['jobs'] if j['kind'] != 'step' and j['state'] != 'done']
    if other:
        print('\nOther audits: ' + '; '.join(f'{j["key"]} {j["state"]}' for j in other))
    if snap['events']:
        print('\nLast events:')
        for e in snap['events'][:10][::-1]:
            print(f'  {e["at"]}  {e["step"]}: {e["event"]}' + (f' ({e["detail"]})' if e['detail'] else ''))


def put_request(folder: Path, name, data):
    """Write a request for the running workflow whole: it never reads one half written."""
    tmp = folder / f'.{name}.tmp'
    tmp.write_text(json.dumps(data))
    os.replace(tmp, folder / f'{name}.json')


def cmd_dashboard(orch: Orchestrator, port, open_it):
    page = orch.dir / 'dashboard.json'
    if page.exists():
        info = json.loads(page.read_text())
        pid = int(info.get('pid', 0))  # the same process, not one that has its pid after a reboot
        if pid and pid != os.getpid() and alive(pid) and started_at(pid) == info.get('started'):
            print('The running workflow serves it at', info['url'])
            if open_it:
                webbrowser.open(info['url'])
            return
    url = start_dashboard(orch.dir, orch.graph, port if port is not None else dashboard_port(orch.graph), orch.repo)
    print(f'Status page: {url}  (Ctrl-C to stop serving it)', flush=True)
    if open_it:
        webbrowser.open(url)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


CLAUDE_FILE_RE = re.compile(r'claude-(\d{4}-\d{6})-(\d+)-([\w-]+)\.jsonl$')
CODEX_FILE_RE = re.compile(r'codex-(\d{4}-\d{6})-(\d+)\.log$')


def step_of(key, steps):
    """The step a piece of work belongs to: audit-C0, merge-audit-C0, meet-D and fix-C are C0, C0, D and C."""
    while key not in steps:
        m = re.match(r'(?:audit|merge|meet|fix)-(.+)', key or '')
        if not m:
            return None
        key = m[1]
    return key


def read_ledger(path: Path) -> list[dict]:
    out = []
    if Path(path).exists():
        for line in Path(path).read_text().splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def rebuild_ledger(records: Path, steps=(), home=None, prices=None) -> list[dict]:
    """A round's ledger rebuilt from runs/, for rounds recorded before there was one: each Claude turn from
    its stream-json, each Codex call from its log and Codex's record of the session. Effort isn't in them."""
    entries, turns, totals, cut_offs = [], [], {}, {}
    for path in Path(records).glob('runs/*/claude-*.jsonl'):
        if m := CLAUDE_FILE_RE.search(path.name):
            turns.append((m[1], int(m[2]), str(path), m[3]))
    for _, _, path, role in sorted(turns):  # by time, then the run's call count: the order they ran in
        path = Path(path)
        with open(path, errors='replace') as f:
            read = read_turns(f)
        for i, turn in enumerate(read):  # several if the file holds several; a cut-off one has no result
            result = turn['result'] or {}
            hint = next(iter(result.get('modelUsage') or {}), None)
            at = round((iso_time(result.get('written_at')) or path.stat().st_mtime) + i * 0.001, 3)
            where = dict(key=path.parent.name, step=step_of(path.parent.name, steps), role=role, at=at,
                         file=os.path.relpath(path, records))
            resumed = turn['session'] in totals
            for line in book_turn(turn, totals, cut_offs, hint, resumed, where):
                place = dict(where, **(line.pop('to', None) or {}))
                entries.append(dict(at=place['at'], kind='claude', key=place['key'], step=place['step'],
                                    role=place['role'], model=line['model'], session=line['session'],
                                    resumed=resumed, cost=line['cost'], **line['toks'], billing=line['billing'],
                                    secs=line['secs'], ok=line['ok'], file=place['file'], rebuilt=True,
                                    **{k: True for k in ('cut_off', 'estimated', 'unreported') if line.get(k)}))
    for path in Path(records).glob('runs/*/codex-*.log'):
        if not (m := CODEX_FILE_RE.search(path.name)):
            continue
        text = path.read_text(errors='replace')
        sid = CODEX_SESSION_RE.search(text[:5000])
        model = re.search(r'^model:\s*(\S+)', text[:5000], re.M)
        effort = re.search(r'^reasoning effort:\s*(\S+)', text[:5000], re.M)
        report = path.with_name(f'{path.stem}-report.md')
        ok = report.exists() and bool(report.read_text(errors='replace').strip())
        last = codex_last_words(text)
        outcome = ('ok' if ok else 'credits' if CODEX_CREDITS_RE.search(last) else
                   'limit' if CODEX_LIMIT_RE.search(last) else 'error')
        at = path.stat().st_mtime  # the log is written until the call ends
        toks = codex_tokens(sid[1], at, home) if sid else None
        cost = codex_cost(model[1] if model else None, toks, prices)
        entries.append(dict(at=round(at, 3), kind='codex', key=path.parent.name,
                            step=step_of(path.parent.name, steps), role='audit', call=int(m[2]),
                            model=model[1] if model else None, effort=effort[1] if effort else None,
                            session=sid[1] if sid else None, outcome=outcome, **(toks or {}),
                            **({} if cost is None else {'cost': round(cost, 6)}), rebuilt=True))
    return sorted(entries, key=lambda e: e['at'])


def ledger_totals(entries) -> dict:
    """The ledger summed: Claude by model, role and billing; Codex by outcome; and each piece of work."""
    out = {'claude': {'turns': 0, 'cost': 0.0, 'by_model': {}, 'by_role': {}, 'by_billing': {}},
           'codex': {'calls': 0, 'tokens': 0, 'by_outcome': {}, 'no_tokens': 0, 'quiet_tries': 0, 'cost': 0.0,
                     'unpriced': 0, 'by_model': {}},
           'by_key': {}, 'by_step': {}}
    c, x = out['claude'], out['codex']
    turns = set()  # a turn that used two models (Claude Code runs Haiku for some work) has a line for each
    for e in entries:
        if e.get('kind') == 'claude':
            cost = float(e.get('cost') or 0)
            turns.add((e.get('key'), e.get('session'), e.get('at')))
            c['turns'] = len(turns)
            c['cost'] += cost
            m = c['by_model'].setdefault(e.get('model') or '?', {'turns': 0, 'cost': 0.0, 'input': 0, 'output': 0,
                                                                  'cache_read': 0, 'cache_write': 0})
            m['turns'] += 1
            m['cost'] += cost
            for k in ('input', 'output', 'cache_read', 'cache_write'):
                m[k] += int(e.get(k) or 0)
            for group, name in (('by_role', e.get('role') or '?'), ('by_billing', e.get('billing') or '?')):
                g = c[group].setdefault(name, {'turns': set(), 'cost': 0.0})
                g['turns'].add((e.get('key'), e.get('session'), e.get('at')))
                g['cost'] += cost
            out['by_key'][e['key']] = out['by_key'].get(e['key'], 0) + cost
            if e.get('step'):
                out['by_step'][e['step']] = out['by_step'].get(e['step'], 0) + cost
        elif e.get('kind') == 'codex' and e.get('quiet_try'):  # a try while out of credits: not a call (D12)
            x['quiet_tries'] += 1
        elif e.get('kind') == 'codex':
            x['calls'] += 1
            x['tokens'] += int(e.get('total') or 0)
            cost = e.get('cost')
            if cost is None and 'total' in e:  # a line from before Codex was priced
                cost = codex_cost(e.get('model'), e)
            if cost is None and 'total' in e:
                x['unpriced'] += 1
            x['cost'] += cost or 0
            m = x['by_model'].setdefault(e.get('model') or '?', {'calls': 0, 'tokens': 0, 'cost': 0.0})
            m['calls'] += 1
            m['tokens'] += int(e.get('total') or 0)
            m['cost'] += cost or 0
            x['no_tokens'] += 'total' not in e
            x['by_outcome'][e.get('outcome') or '?'] = x['by_outcome'].get(e.get('outcome') or '?', 0) + 1
    for group in ('by_role', 'by_billing'):
        for g in c[group].values():
            g['turns'] = len(g['turns'])
    return out


def cmd_ledger(orch: Orchestrator, rebuild=False, force=False):
    path = orch.dir / 'usage.jsonl'
    if rebuild:
        if path.exists() and not force:
            sys.exit(f'{path} exists, written as the round ran; --force replaces it with one rebuilt from runs/')
        entries = rebuild_ledger(orch.dir, orch.graph.steps, prices=orch.d['codex_prices'])
        path.write_text(''.join(json.dumps(e) + '\n' for e in entries))
        print(f'Rebuilt {path} from {orch.dir / "runs"}: {len(entries)} lines.')
    t = ledger_totals(read_ledger(path))
    c, x = t['claude'], t['codex']
    print(f'Claude: {c["turns"]} turns, ${c["cost"]:,.2f} at API prices.')
    for name, m in sorted(c['by_model'].items(), key=lambda kv: -kv[1]['cost']):
        print(f'  {name:20} {m["turns"]:5} turns  ${m["cost"]:10,.2f}  in {m["input"]:,}  out {m["output"]:,}  '
              f'cache read {m["cache_read"]:,}  cache write {m["cache_write"]:,}')
    print('  by role: ' + ', '.join(f'{k} ${v["cost"]:,.2f} ({v["turns"]})'
                                    for k, v in sorted(c['by_role'].items(), key=lambda kv: -kv[1]['cost'])))
    print('  by billing: ' + ', '.join(f'{k} ${v["cost"]:,.2f} ({v["turns"]})' for k, v in c['by_billing'].items()))
    print(f'Codex: {x["calls"]} calls, {x["tokens"]:,} tokens, ${x["cost"]:,.2f} at API prices; ' +
          ', '.join(f'{k} {v}' for k, v in sorted(x['by_outcome'].items())) +
          (f'; {x["no_tokens"]} without a token count' if x['no_tokens'] else '') +
          (f'; {x["unpriced"]} on a model without a price (codex_prices in config.toml)' if x['unpriced'] else '') +
          (f'; and {x["quiet_tries"]} quiet tries while out of credits' if x['quiet_tries'] else ''))
    for name, m in sorted(x['by_model'].items(), key=lambda kv: -kv[1]['cost']):
        print(f'  {name:20} {m["calls"]:5} calls  ${m["cost"]:10,.2f}  {m["tokens"]:,} tokens')
    top = sorted(t['by_step'].items(), key=lambda kv: -kv[1])[:10]
    if top:
        print('Steps that cost most (with their audits and merges): ' +
              ', '.join(f'{k} ${v:,.2f}' for k, v in top))


def cmd_review(orch: Orchestrator, artifact=False, open_it=False):
    """The round's review (D13): its report, every round side by side, and the token audit."""
    sys.modules.setdefault('workflow', sys.modules[__name__])  # report.py gets this module, not a second copy
    import report
    path = report.write_report(orch)
    print(f'Report: {path}')
    if artifact:
        print(f'To publish: {report.write_report(orch, artifact=True)} (titles, summaries, states, times and costs; '
              'no code, file contents, paths or commands)')
    print('\nRounds side by side:')
    for r in report.rounds_table(orch.repo):
        bill = ', '.join(f'{k} ${v:,.2f}' for k, v in r['billing'].items() if v)
        print(f'  {r["round"]:14} {r["done"]}/{r["steps"]} steps, {r["runs"]} run(s), {span(r["run_secs"])} running, '
              f'{span(r["working"])} ' + ('working' if r['split'] else 'in steps, waits not recorded') +
              f'; Claude ${r["claude_cost"]:,.2f}' + (f' ({bill})' if bill else '') +
              f'; Codex {r["codex_ok"]} ok of {r["codex_calls"]}, {r["codex_tokens"]:,} tokens' +
              ('' if r['codex_cost'] is None else f' (${r["codex_cost"]:,.2f} at list price)') +
              ('' if r['ledger'] else '; no ledger, so the page\'s totals'))
    me = next((r for r in report.rounds_table(orch.repo) if r['round'] == orch.round), None)
    if me and me['split'] and me['waits']:
        print('\nWhat held this round up: its steps waited ' +
              ', '.join(f'{span(v)} for {WAIT_WORDS.get(k, k)}' for k, v in
                        sorted(me['waits'].items(), key=lambda kv: -kv[1])) +
              f', against {span(me["working"])} working (summed over steps).')
    print('\nToken audit:')
    for c in report.token_audit(orch)['checks']:
        print(('  ok  ' if c['ok'] else '  !   ') + c['text'])
    if open_it:
        webbrowser.open(path.as_uri())


def cmd_log(orch: Orchestrator, sid):
    keys = {sid, f'merge-{sid}', f'meet-{sid}', f'audit-{sid}', f'merge-audit-{sid}', f'fix-{sid}',
            f'merge-fix-{sid}', f'audit-fix-{sid}', f'merge-audit-fix-{sid}', f'audit-meet-{sid}'}
    for k in sorted(keys):
        d = orch.dir / 'runs' / k
        if d.exists():
            for p in sorted(d.iterdir(), key=lambda p: p.stat().st_mtime):
                print(f'{time.strftime("%m-%d %H:%M", time.localtime(p.stat().st_mtime))}  {p.stat().st_size:9}  {p}')
    ev = orch.dir / 'events.jsonl'
    if ev.exists():
        print()
        for line in ev.read_text().splitlines():
            e = json.loads(line)
            if e['step'] in keys:
                print(f'{e["at"]}  {e["step"]}: {e["event"]}' + (f' ({e["detail"]})' if e['detail'] else ''))


def pick_round(args, repo: Path) -> Path:
    """The graph file the command is about: --graph, else --round's, else the only round, else the newest."""
    if args.graph:
        return args.graph
    rounds = find_rounds(repo)
    if args.round:
        if args.round not in rounds:
            sys.exit(f'no round {args.round} in {repo / CONFIG_DIR}' +
                     (f' (there are: {", ".join(rounds)})' if rounds else ''))
        return rounds[args.round]
    if not rounds:
        sys.exit(f'no rounds in {repo / CONFIG_DIR}: plan one first, or pass --graph')
    if len(rounds) > 1 and args.cmd in ('run', 'approve', 'retry', 'stop'):
        sys.exit(f'{repo.name} has {len(rounds)} rounds ({", ".join(rounds)}): say which with --round')
    name = newest_round(repo)
    if len(rounds) > 1:
        print(f'(round {name}, the newest; --round picks another)', file=sys.stderr)
    return rounds[name]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--repo', type=Path, help='the repo\'s main checkout (default: the repo you are in)')
    ap.add_argument('--round', help='the round, a folder of tools/workflow/ (default: the only one, or the newest)')
    ap.add_argument('--graph', '--steps', type=Path, help='a graph file outside tools/workflow/<round>/')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('rounds', help="the repo's rounds, newest first, and how far each got")
    g = sub.add_parser('graph', help='check the round\'s graph; print its lanes, levels, critical path and run order')
    g.add_argument('--mermaid', action='store_true')
    g.add_argument('--sessions', type=int)
    g.add_argument('--model', help='as run --model would build it')
    r = sub.add_parser('run', help='run until every step is done, stopped, or stopped by `stop`')
    r.add_argument('--for', dest='for_', metavar='DURATION',
                   help='a time budget, such as 6h or 90m: the run keeps going until then')
    r.add_argument('--no-dashboard', action='store_true', help="don't serve the status page")
    r.add_argument('--sessions', type=int, help='Claude sessions at once (default: the round\'s sessions)')
    r.add_argument('--model', help='build steps that name no model on this one (default: the round\'s model)')
    r.add_argument('--codex-budget', type=int, help='Codex calls per audit, for steps that set none')
    r.add_argument('--api-billing', action='store_true',
                   help='let the sessions run on an API key or cloud provider instead of your subscription')
    r.add_argument('--no-login-check', action='store_true',
                   help="don't ask `claude auth status` first; each session's start is still checked for an API key")
    r.add_argument('--spend-goal', type=float, metavar='DOLLARS',
                   help='spend about this much, at API prices, by --by: extra usage is allowed for the run, and it '
                        'adds sessions while behind, up to --max-sessions. A goal, not a limit')
    r.add_argument('--by', metavar='WHEN', help='with --spend-goal: 17:00, an ISO time, or a duration such as 6h '
                                                '(default: the end of --for)')
    r.add_argument('--max-sessions', type=int, help='with --spend-goal: the most sessions it may add up to '
                                                    '(default: twice --sessions)')
    r.add_argument('--only', help='comma-separated step ids')
    r.add_argument('--dry-run', action='store_true')
    sub.add_parser('status', help='the budgets, then one line per step')
    db = sub.add_parser('dashboard', help='open the live status page')
    db.add_argument('--port', type=int)
    db.add_argument('--no-open', action='store_true')
    a = sub.add_parser('approve', help='let a step that waits on you go on')
    a.add_argument('step')
    a.add_argument('--note', default='')
    t = sub.add_parser('retry', help='try a stopped step, audit or P0 fix again; a step from its start with --fresh')
    t.add_argument('step')
    t.add_argument('--fresh', action='store_true')
    lg = sub.add_parser('log', help="a step's transcripts, checks, audits and merges")
    lg.add_argument('step')
    sub.add_parser('stop', help='start nothing new; running turns finish')
    au = sub.add_parser('audits', help='while Codex is out of credits: keep the audits waiting for it, have Claude '
                                       'audit them, or leave them unaudited')
    au.add_argument('answer', choices=['wait', 'claude', 'leave'])
    rv = sub.add_parser('review', help="the round's report (.workflow/<round>/report.html), every round side by side, "
                                       'and the token audit')
    rv.add_argument('--artifact', action='store_true',
                    help='also report-artifact.html, with no code, file contents, paths or commands, to publish')
    rv.add_argument('--open', action='store_true', help='open the report')
    le = sub.add_parser('ledger', help='Claude and Codex usage from the round\'s ledger, by model, role and step')
    le.add_argument('--rebuild', action='store_true', help='rebuild it from runs/, for a round recorded before it')
    le.add_argument('--force', action='store_true', help='with --rebuild: replace a ledger the round wrote')
    sub.add_parser('checks', help="run the round's setup and each distinct check once on the base branch, in a "
                                  'throwaway worktree, before any session is paid for')
    ej = sub.add_parser('eject', help="copy the engine into this repo's tools/workflow/engine/ to patch it; every "
                                      'command in the repo then runs that copy')
    ej.add_argument('--force', action='store_true', help='replace a copy made before')
    args = ap.parse_args(argv)

    if args.repo:
        repo = repo_root(args.repo.resolve())
    elif args.graph and subprocess.run(['git', 'rev-parse'], cwd=Path.cwd(), capture_output=True).returncode:
        repo = repo_root(args.graph.resolve().parent)
    else:
        repo = repo_root(Path.cwd())
    if args.cmd == 'eject':
        return cmd_eject(repo, args.force)
    if (local := local_engine(repo)) and not os.environ.get('WORKFLOW_SKILL_ENGINE'):  # the repo ejected it
        print(f'Running this repo\'s own engine, {local.parent} (WORKFLOW_SKILL_ENGINE=1 runs the skill\'s).',
              file=sys.stderr, flush=True)
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, str(local), *(sys.argv[1:] if argv is None else argv)])
    if args.cmd == 'rounds':
        return cmd_rounds(repo)
    path = pick_round(args, repo)
    try:
        graph = load_graph(path, repo)
    except (GraphError, tomllib.TOMLDecodeError) as e:
        sys.exit(f'{path}: {e}')
    except OSError as e:
        sys.exit(f'{path}: {e.strerror or e}')
    if getattr(args, 'sessions', None) is not None and args.sessions < 1:
        sys.exit('--sessions must be at least 1')
    if getattr(args, 'codex_budget', None) is not None and args.codex_budget < 0:
        sys.exit('--codex-budget must be 0 or more')
    if args.cmd == 'graph':
        return cmd_graph(args, graph, repo)
    only = set(args.only.split(',')) if getattr(args, 'only', None) else None
    if only and only - set(graph.steps):
        sys.exit(f'no such step: {", ".join(sorted(only - set(graph.steps)))}')
    orch = Orchestrator(repo, graph, sessions=getattr(args, 'sessions', None), only=only,
                        model=getattr(args, 'model', None), codex_budget=getattr(args, 'codex_budget', None))
    if args.cmd == 'run':
        try:
            for_seconds = parse_duration(args.for_) if args.for_ is not None else None
        except ValueError as e:
            sys.exit(str(e))
        for w in [*graph.warnings, graph.fable_warning(orch.run_model)]:
            if w:
                print(f'Warning: {w}', flush=True)
        if args.spend_goal is not None:
            if args.spend_goal <= 0:
                sys.exit('--spend-goal must be more than 0')
            try:
                by = parse_when(args.by) if args.by else (time.time() + for_seconds if for_seconds else None)
            except ValueError as e:
                sys.exit(f'--by: {e}')
            if by is None:
                sys.exit('--spend-goal needs --by (17:00, an ISO time, or 6h), or a --for')
            if by <= time.time():
                sys.exit(f'--by is past: {day_clock(by)}')
            cap = args.max_sessions or orch.sessions * 2
            if cap < orch.sessions:
                sys.exit(f'--max-sessions ({cap}) is below the sessions the run starts with ({orch.sessions})')
            orch.goal = {'usd': args.spend_goal, 'by': by, 'max_sessions': cap}
            print(f'Spend goal: ${args.spend_goal:,.2f} at API prices by {day_clock(by)}. Extra usage is allowed for '
                  f'this run, and it adds sessions while behind, up to {cap}.', flush=True)
        elif args.by or args.max_sessions:
            sys.exit('--by and --max-sessions go with --spend-goal')
        if args.dry_run:
            ready = [k for k in graph.steps if orch.steps[k]['state'] not in FINISHED_OK and (only is None or k in only)
                     and all(orch.steps[n]['state'] in FINISHED_OK for n in graph.steps[k].needs)]
            ready.sort(key=graph.priority)
            print(f'Round {orch.round}. Ready now, in the order they would start, {orch.sessions} at a time: '
                  f'{", ".join(ready) or "(none)"}')
            print(f'Worktrees in {orch.wt_root}; the feature branch is {orch.branch}, from '
                  f'{orch.base or "the branch checked out now"}; records in {orch.dir}')
            return
        try:
            orch.codex_settings()
        except GraphError as e:
            sys.exit(str(e))
        orch.api_billing = args.api_billing
        orch.login_check = not args.no_login_check
        grace = float(orch.d['deadline_grace_minutes']) * 60
        if why := orch.check_login(time.time() + for_seconds + grace if for_seconds is not None else None):
            sys.exit(why)
        asyncio.run(orch.run(for_seconds, dashboard=not args.no_dashboard))
    elif args.cmd == 'status':
        cmd_status(orch)
    elif args.cmd == 'dashboard':
        cmd_dashboard(orch, args.port, not args.no_open)
    elif args.cmd == 'log':
        cmd_log(orch, args.step)
    elif args.cmd == 'review':
        cmd_review(orch, args.artifact, args.open)
    elif args.cmd == 'checks':
        cmd_checks(orch)
    elif args.cmd == 'ledger':
        cmd_ledger(orch, args.rebuild, args.force)
    elif args.cmd == 'audits':
        if not orch.meta.get('codex_credits'):
            sys.exit('Codex is not out of credits now: its audits go on as usual')
        put_request(orch.dir / 'requests', 'audits', {'answer': args.answer})
        print({'wait': 'The audits keep waiting for Codex credits; one tries again every '
                       f'{span(float(orch.d["codex_credits_retry_minutes"]) * 60)}.',
               'claude': 'Once every step is over, a fresh Opus session audits each, read-only, until Codex has '
                         'credits again.',
               'leave': 'The audits waiting for Codex credits are left unaudited.'}[args.answer] +
              ' The running workflow does it, or the next run.')
    elif args.cmd == 'stop':
        (orch.dir / 'STOP').write_text('')
        print('Nothing new will start; running turns finish, then the run ends.')
    elif args.cmd == 'approve':
        if args.step not in graph.steps:
            sys.exit(f'no step {args.step}')
        if orch.steps[args.step]['state'] == NEEDS_YOU and orch.steps[args.step].get('asked') == 'choice' and \
                not args.note.strip():
            sys.exit(f'{args.step} waits on an open choice: pass your answer with --note')
        if not graph.steps[args.step].gate and orch.steps[args.step]['state'] != NEEDS_YOU:
            sys.exit(f'{args.step} does not wait on you')
        if orch.steps[args.step]['state'] != NEEDS_YOU:
            sys.exit(f'{args.step} is not waiting on you now ({orch.steps[args.step]["state"]}): approve it when the '
                     'run says it needs you, after you have followed its instructions')
        put_request(orch.dir / 'approvals', args.step, {'note': args.note})
        print(f'{args.step} approved; the running workflow goes on with it, or the next run does.')
    elif args.cmd == 'retry':
        k = args.step
        stopped = (k in orch.steps and orch.steps[k]['state'] == FAILED) or \
            orch.meta.get('audits', {}).get(k, {}).get('state') == 'failed' or \
            orch.meta.get('followups', {}).get(k, {}).get('state') == 'failed'
        if not stopped:
            sys.exit(f'{k} has not stopped' + (f' ({orch.steps[k]["state"]})' if k in orch.steps else ''))
        put_request(orch.dir / 'retries', args.step, {'fresh': args.fresh})
        print(f'{args.step} will be tried again by the running workflow, or by the next run.')


if __name__ == '__main__':
    main()
