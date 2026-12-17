#!/usr/bin/env python3
"""Tests for workflow.py: the graph and scheduling, rounds and settings, then a fake run end to end.

    python3 scripts/tests/test_workflow.py             # all, about a minute
    python3 scripts/tests/test_workflow.py GraphTests  # just the fast ones

The fake run uses fakes/fake_claude.py and fakes/fake_codex.py in a scratch repo, and goes through a
fork, a meeting with a merge conflict, a failing check, background audits (one with a second Codex
call, one that waits while Codex is out), a P0 an audit left open and the spare session that fixes it,
a usage-limit pause, a step that waits on you, a kill and rerun in the middle of a session, a step
whose checks keep failing, a retry, and the status page. BudgetTest runs with a time budget, and
LoginTest refuses an API key. CreditsTest has Codex out of credits: the quiet tries, the question once the
steps are over, and each answer. GoalTest runs to a spend goal.
"""
import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import tomllib
import unittest
import unittest.mock
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
FIXTURES = HERE / 'fixtures'
# The two real rounds' graphs and records come from a private repo, so they stay out of git (.gitignore);
# the tests that read them skip where they are missing.
HAS_ROUNDS = (FIXTURES / 'desktop' / 'first.toml').is_file() and (FIXTURES / 'records' / 'first').is_dir()
NO_ROUNDS = 'needs tests/fixtures/desktop/ and tests/fixtures/records/, kept out of git'
sys.path.insert(0, str(SCRIPTS))
import workflow as o  # noqa: E402


def graph(text, config=None):
    """A graph from TOML text; the round's checks default to `true`, as a repo's config.toml would set them."""
    return o.Graph(tomllib.loads(textwrap.dedent(text)), {'checks': ['true'], **(config or {})})


@unittest.skipUnless(HAS_ROUNDS, NO_ROUNDS)
class GraphTests(unittest.TestCase):
    def setUp(self):
        self.g = o.load_graph(FIXTURES / 'desktop' / 'first.toml')

    def test_real_graph(self):
        self.assertEqual(len(self.g.steps), 30)
        self.assertEqual(len(self.g.lanes), 12)
        self.assertEqual(self.g.critical_path(), ['C0', 'R1', 'M1', 'B2', 'B3', 'G4', 'M2', 'M4'])
        self.assertEqual({s.id for s in self.g.steps.values() if s.gate}, {'K1', 'K4'})
        self.assertEqual({s.id for s in self.g.steps.values() if s.effort == 'xhigh'},
                         {'C0', 'K1', 'K2', 'K3', 'K4', 'M1', 'M2', 'M3', 'M4'})
        self.assertEqual(self.g.defaults['codex_model'], 'gpt-6.2-sol')
        self.assertEqual((self.g.defaults['escalate_model'], self.g.defaults['escalate_effort']),
                         ('claude-fable-5-2', 'xhigh'))
        self.assertEqual(self.g.for_target, self.g.ancestors('M4') | {'M4'})
        self.assertNotIn('T1', self.g.for_target)

    def test_run_order(self):
        """Section 3's table, round by round, with 5 sessions."""
        table = [(['C0'], []), (['K1', 'R1', 'R2', 'R3', 'K3'], ['K2', 'U1']), (['M1', 'B1', 'K2', 'G1', 'U1'], []),
                 (['K4', 'B2', 'G2', 'W1', 'L1'], ['A1', 'H1']), (['B3', 'G3', 'W2', 'A1', 'H1'], ['N1', 'L2']),
                 (['G4', 'M3', 'A2', 'N1', 'L2'], ['H2']), (['M2', 'H2'], []), (['M4', 'T1'], [])]
        self.assertEqual([(go, wait) for go, wait in self.g.simulate(5)], table)
        rounds = [go for go, _ in self.g.simulate(3)]
        self.assertEqual(len(rounds), 11)
        self.assertEqual(rounds[0], ['C0'])
        self.assertEqual(rounds[1], ['K1', 'R1', 'R2'])  # the sign-in spike first, so it overlaps other work
        self.assertIn('M4', rounds[9])                    # M4 isn't held back by steps it doesn't need
        self.assertEqual(sorted(rounds[10]), ['H2', 'T1'])
        self.assertEqual([k for r in rounds for k in r if k == 'K4'], ['K4'])

    def test_rejects_bad_graphs(self):
        cases = {
            'needs Z, which is not a step': '[[step]]\nid="A"\nlane="a"\nneeds=["Z"]',
            'cycle': '[[step]]\nid="A"\nlane="a"\nneeds=["B"]\n[[step]]\nid="B"\nlane="b"\nneeds=["A"]',
            'must need A': '[[step]]\nid="A"\nlane="a"\n[[step]]\nid="B"\nlane="a"',
            'duplicate': '[[step]]\nid="A"\nlane="a"\n[[step]]\nid="A"\nlane="b"',
            'gate': '[[step]]\nid="A"\nlane="a"\ngate="me"',
            'target': '[defaults]\ntarget="Q"\n[[step]]\nid="A"\nlane="a"',
            'no checks': '[defaults]\nchecks=[]\n[[step]]\nid="A"\nlane="a"',
            'sessions must be': '[defaults]\nsessions=0\n[[step]]\nid="A"\nlane="a"',
            'codex_budget must': '[[step]]\nid="A"\nlane="a"\ncodex_budget=-1',
            'not allowed': '[defaults]\npermission_mode="bypassPermissions"\n[[step]]\nid="A"\nlane="a"',
            'may not loosen': '[defaults]\nclaude_args=["--dangerously-skip-permissions"]\n[[step]]\nid="A"\nlane="a"',
            'lowercase letters': '[defaults]\nround="Round Two"\n[[step]]\nid="A"\nlane="a"',
        }
        for msg, text in cases.items():
            with self.subTest(msg), self.assertRaisesRegex(o.GraphError, msg):
                graph(text)

    def test_priority(self):
        g = graph('''
            [defaults]
            target = "D"
            [[step]]
            id = "A"
            lane = "a"
            [[step]]
            id = "B"
            lane = "b"
            needs = ["A"]
            [[step]]
            id = "X"
            lane = "x"
            needs = ["A"]
            [[step]]
            id = "G"
            lane = "g"
            needs = ["A"]
            gate = "you"
            [[step]]
            id = "D"
            lane = "b"
            needs = ["B"]
        ''')
        # the gate first though its chain is short; then B, whose chain is longest; X isn't needed by D
        self.assertEqual(sorted(['X', 'B', 'G'], key=g.priority), ['G', 'B', 'X'])
        self.assertEqual(g.cross_needs('D'), [])
        self.assertTrue(g.is_last_in_lane('D') and g.is_first_in_lane('B'))

    def test_mermaid(self):
        m = self.g.mermaid()
        self.assertTrue(m.startswith('flowchart TB'))
        self.assertIn('R1 -.-> M1', m)
        self.assertIn('R3 --> M1', m)
        self.assertIn('class K1,K4 you', m)


class UtilTests(unittest.TestCase):
    def test_parse_duration(self):
        for text, secs in [('6h', 21600), ('90m', 5400), ('1h30m', 5400), ('45s', 45), ('2 hours', 7200),
                           ('1.5', 5400), ('1 hour and 30 minutes', 5400), ('3d', 259200), ('6H', 21600)]:
            self.assertEqual(o.parse_duration(text), secs, text)
        for bad in ('', 'soon', '6x', 'h', '6h then some'):
            with self.subTest(bad), self.assertRaises(ValueError):
                o.parse_duration(bad)

    def test_parse_when(self):
        now = time.mktime((2026, 12, 16, 15, 0, 0, 0, 0, -1))
        self.assertEqual(o.parse_when('17:00', now) - now, 2 * 3600)
        self.assertEqual(o.parse_when('09:30', now) - now, 18.5 * 3600)  # past today: tomorrow's
        self.assertEqual(o.parse_when('6h', now) - now, 6 * 3600)
        self.assertEqual(o.parse_when('2026-12-17T09:00', now), time.mktime((2026, 12, 17, 9, 0, 0, 0, 0, -1)))
        for bad in ('25:00', 'soon', ''):
            with self.subTest(bad), self.assertRaises(ValueError):
                o.parse_when(bad, now)

    def test_step_time(self):
        """F-4: a step's time is split into working and what it waited for, a wait still going included."""
        st = {'started_at': 1000, 'waits': {'limit': 3600, 'you': 0.4}, 'wait_now': ['session', 5000]}
        self.assertEqual(o.step_time(st, 5600), {'wall': 4600, 'working': 400, 'waits': {'limit': 3600, 'session': 600}})
        st = {'started_at': 1000, 'finished_at': 2000, 'waits': {'you': 300}, 'wait_now': ['limit', 1500]}
        self.assertEqual(o.step_time(st, 9999), {'wall': 1000, 'working': 700, 'waits': {'you': 300}})
        self.assertIsNone(o.step_time({}, 5))

    def test_codex_reset(self):
        now = time.time()
        # Codex 0.174's own wording, in local time
        at = o.codex_reset("You've hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), "
                           "or try again at Dec 9th, 2026 3:12 PM.")
        self.assertEqual(time.localtime(at)[:5], (2026, 12, 9, 15, 12))
        self.assertEqual(time.localtime(o.codex_reset('try again at Jan 1st, 2027 12:05 AM'))[:5], (2027, 1, 1, 0, 5))
        self.assertAlmostEqual(o.codex_reset('Rate limited. Try again in 3 hours 2 minutes.', now), now + 3 * 3600 + 120)
        self.assertAlmostEqual(o.codex_reset('try again in 45s', now), now + 45)
        later = "You've hit your usage limit. Upgrade to Plus, or try again later."
        self.assertIsNone(o.codex_reset(later))
        self.assertTrue(o.CODEX_LIMIT_RE.search(later))
        self.assertFalse(o.CODEX_LIMIT_RE.search('error: unexpected status 500 Internal Server Error'))

    def test_codex_last_words(self):
        """A usage limit is read from what Codex said last, not from what it read on the way."""
        quoted = 'exec pnpm test\nERROR: rate limit exceeded (a test of the code under audit)\nmore output\n'
        self.assertFalse(o.CODEX_LIMIT_RE.search(o.codex_last_words(quoted + 'ERROR: stream disconnected\n')))
        self.assertTrue(o.CODEX_LIMIT_RE.search(o.codex_last_words(
            quoted + "ERROR: You've hit your usage limit. Try again at 3:05 PM.\ncodex\nReview was interrupted.\n")))

    def test_fits(self):
        ok = {'summary': 's', 'nontrivial_p0_p1_fix': False, 'open_p0': []}
        self.assertTrue(o.fits(ok, o.TRIAGE_SCHEMA))
        for bad in ({}, [], 'text', dict(ok, open_p0='one P0'), dict(ok, nontrivial_p0_p1_fix='no'),
                    {'summary': 's', 'open_p0': []}):
            self.assertFalse(o.fits(bad, o.TRIAGE_SCHEMA), bad)
        self.assertFalse(o.fits({'status': 'maybe', 'summary': 's'}, o.FIX_SCHEMA))


class CalibrateTests(unittest.TestCase):
    """E18: what a five-hour window says about the number of sessions."""

    def window(self, used, busy, sessions=5, **extra):
        now = self.now = 1_800_000_000
        hrs = 2  # the window began two hours ago and resets in three; readings cover the two hours
        return dict(resets_at=now + 3 * 3600, u=[[now - 2 * 3600, 0.1], [now, 0.1 + used]],
                    secs=hrs * 3600, busy=hrs * 3600 * busy, cap=hrs * 3600 * sessions, wait=0, paused=0,
                    sessions=[sessions], **extra)

    def test_verdicts(self):
        cases = [  # used in two hours, sessions busy on average -> verdict, sessions suggested
            (0.8, 5, 'too_many', 2),    # the window lasts 2h30m: 2.5 busy sessions would last it
            (0.4, 5, 'right', 5),       # it lasts 5h
            (0.2, 2, 'graph', 5),       # it lasts 10h, but 60% of the sessions' time was idle
            (0.2, 4.5, 'too_few', 10),  # it lasts 10h, with 90% of 5 sessions busy: twice as many slots use it up
        ]
        for used, busy, verdict, suggest in cases:
            with self.subTest(used=used, busy=busy):
                c = o.calibrate(self.window(used, busy), self.now, width=7)
                self.assertEqual((c['verdict'], c['suggest']), (verdict, suggest), c['text'])
        c = o.calibrate(self.window(0.2, 4.5), self.now, width=7)
        self.assertAlmostEqual(c['lasts'], 10 * 3600)
        self.assertEqual(c['fill'], 9.0)
        self.assertIn('with 90% of them busy, try --sessions 10, though the graph never has more than 7 steps ready',
                      c['text'])

    def test_more_sessions_midway(self):
        """Five sessions for two hours, then ten for ten minutes: the suggestion is over the sessions the run
        had on average, not the most it had, so following it doesn't double it."""
        now = 1_800_000_000
        w = dict(resets_at=now + 3 * 3600, u=[[now - 7800, 0.1, 1], [now, 0.323, 1]], secs=7800, paused=0, wait=0,
                 busy=5 * 7200 + 7 * 600, cap=5 * 7200 + 10 * 600, sessions=[5, 10])
        c = o.calibrate(w, now)
        self.assertEqual((c['verdict'], c['suggest']), ('too_few', 10), c['text'])
        self.assertIn('of 5.4 sessions busy', c['text'])
        self.assertIn('with 96% of them busy', c['text'])

    def test_use_between_runs_is_not_the_runs(self):
        """An hour's run, three hours of your own use, another hour's run: the pace is the runs' own."""
        now = 1_800_000_000
        h = 3600
        w = dict(resets_at=now + 600, u=[[now - 5 * h, 0.1, 1], [now - 4 * h, 0.2, 1], [now - h, 0.8, 2], [now, 0.9, 2]],
                 secs=2 * h, paused=0, wait=0, busy=5 * 2 * h, cap=5 * 2 * h, sessions=[5])
        c = o.calibrate(w, now)
        self.assertAlmostEqual(c['lasts'], 10 * h)
        self.assertEqual((c['verdict'], c['suggest']), ('too_few', 10), c['text'])

    def test_ran_out(self):
        now = 1_800_000_000
        w = self.window(0.9, 5, limited_at=now)  # two hours into the window, three before its reset
        self.assertEqual(o.calibrate(w, now)['verdict'], 'too_many')
        self.assertIn('ran out 2h00m into it, 3h00m before its reset', o.calibrate(w, now)['text'])
        w = self.window(0.9, 5, limited_at=now + 3 * 3600 - 600)  # ten minutes before the reset: well used
        self.assertEqual(o.calibrate(w, now)['verdict'], 'right')

    def test_a_stop_mid_window(self):
        """A run that stopped for two of the three hours its readings cover: the pace is over the hour it ran."""
        now = 1_800_000_000
        w = dict(resets_at=now + 3600, u=[[now - 3 * 3600, 0.1], [now, 0.3]], secs=3600, busy=5 * 3600,
                 cap=5 * 3600, wait=0, paused=0, sessions=[5])
        c = o.calibrate(w, now)
        self.assertAlmostEqual(c['lasts'], 5 * 3600)
        self.assertEqual(c['verdict'], 'right')

    def test_a_weekly_reset_in_the_window(self):
        now = 1_800_000_000
        w = dict(resets_at=now + 3600, u=[[now - 300, 0.2], [now, 0.25]], secs=300, busy=1500, cap=1500,
                 sessions=[5], week_first=[now - 300, 0.98], week_last=[now, 0.02], week_resets_at=now + 86400)
        c = o.calibrate(w, now)
        self.assertIsNone(c['week_used'])
        self.assertNotIn('-', c['text'].split('weekly limit')[1])

    def test_too_early_and_weekly(self):
        now = 1_800_000_000
        w = dict(resets_at=now + 3600, u=[[now - 300, 0.2], [now, 0.25]], secs=300, busy=1500, cap=1500,
                 sessions=[5], week_first=[now - 300, 0.5], week_last=[now, 0.52], week_resets_at=now + 86400)
        c = o.calibrate(w, now)
        self.assertEqual((c['verdict'], c['suggest'], c['week']), ('early', None, 0.52))
        self.assertIn('Too early to tell', c['text'])
        self.assertIn('weekly limit is 52% used, 2% of it in this window', c['text'])
        self.assertIn('ran out', o.calibrate(dict(w, week_limited_at=now), now)['text'])

    def test_spending_on_purpose(self):
        """F-9: a run set to spend beyond the plan uses its window up early on purpose: no advice to cut
        sessions. Claude's other usage scope is weekly, not the run's: it is context, said when it matters."""
        c = o.calibrate(self.window(0.8, 5, spending='a spend goal'), self.now)
        self.assertEqual((c['verdict'], c['suggest']), ('spending', None))
        self.assertIn('set to spend beyond your plan (a spend goal)', c['text'])
        self.assertNotIn('--sessions', c['text'])
        self.assertEqual(o.calibrate(self.window(0.8, 5), self.now)['verdict'], 'too_many')
        others = {'at': self.now, 'used': 0.01, 'at_limit': False, 'resets_at': self.now + 86400}
        self.assertNotIn('Another', o.calibrate(self.window(0.4, 5, others=others), self.now)['text'])
        self.assertIn('is 60% used', o.calibrate(self.window(0.4, 5, others=dict(others, used=0.6)), self.now)['text'])
        self.assertIn('as reached', o.calibrate(self.window(0.4, 5, others=dict(others, at_limit=True)), self.now)['text'])


class SlotsTests(unittest.TestCase):
    def test_priority_order(self):
        async def go():
            slots, order = o.Slots(1), []
            await slots.acquire((0,))

            async def want(name, prio):
                await slots.acquire(prio)
                order.append(name)
                await asyncio.sleep(0.01)
                slots.release()

            tasks = [asyncio.create_task(want(n, p)) for n, p in [('late', (5,)), ('merge', (-2,)), ('step', (1,))]]
            await asyncio.sleep(0.01)
            slots.release()
            await asyncio.gather(*tasks)
            return order

        self.assertEqual(asyncio.run(go()), ['merge', 'step', 'late'])

    def test_requests_that_arrive_together(self):
        """Steps one finished step makes ready ask in the order they run; the free slots go by priority."""
        async def go():
            slots, order, ready = o.Slots(2), [], asyncio.Event()

            async def want(name, prio):
                await ready.wait()
                await slots.acquire(prio)
                order.append(name)

            tasks = [asyncio.create_task(want(n, p)) for n, p in
                     [('K2', (1, -3)), ('K3', (1, -4)), ('R1', (1, -9)), ('R2', (1, -7))]]
            await asyncio.sleep(0)
            ready.set()
            await asyncio.sleep(0.05)
            for t in tasks:
                t.cancel()
            return order

        self.assertEqual(asyncio.run(go()), ['R1', 'R2'])

    def test_prio_lock(self):
        async def go():
            lock, order = o.PrioLock(), []

            async def want(name, prio):
                async with lock(prio):
                    order.append(name)
                    await asyncio.sleep(0.01)

            async with lock():
                tasks = [asyncio.create_task(want(n, p)) for n, p in [('K2', (1, -3)), ('R3', (1, -6)), ('G', (0, -1))]]
                await asyncio.sleep(0.01)
            await asyncio.gather(*tasks)
            return order

        self.assertEqual(asyncio.run(go()), ['G', 'R3', 'K2'])


FAKE_STEPS = '''
[defaults]
checks = ["true"]
setup = []
worktree_root = "../wt"
sessions = 2
codex_parallel = 2
codex_retry_minutes = 0.03
poll_seconds = 0.2
notify = false
dashboard_port = 0
target = "E"

[[step]]
id = "A"
title = "Root"
lane = "a"
kind = "foundation"

[[step]]
id = "B"
title = "Fails its check once"
lane = "b"
needs = ["A"]
checks = ["test -f b.ok"]

[[step]]
id = "C"
title = "Gets a second Codex call"
lane = "c"
needs = ["A"]

[[step]]
id = "G"
title = "Waits on you"
lane = "g"
needs = ["A"]
kind = "spike"
gate = "you"

[[step]]
id = "D"
title = "Where lanes b and c meet"
lane = "b"
needs = ["B", "C"]
kind = "milestone"

[[step]]
id = "F"
title = "Killed mid-session"
lane = "c"
needs = ["C"]

[[step]]
id = "E"
title = "The target"
lane = "e"
needs = ["D", "G"]

[[step]]
id = "H"
title = "Checks keep failing"
lane = "h"
needs = ["A"]
# each failure prints its own try number, so two fix turns never share a prompt (turns() would merge them)
checks = ['touch "$WORKFLOW_FAKE_STATE/H-check-$$"; echo try $(ls "$WORKFLOW_FAKE_STATE" | grep -c H-check-); test -f never.ok']

[[step]]
id = "I"
title = "Blocked by H"
lane = "h"
needs = ["H"]

[[step]]
id = "J"
title = "Only Fable fixes its checks"
lane = "j"
needs = ["A"]
checks = ["test -f j.ok"]

[[step]]
id = "X"
title = "Its work turn fails on Opus"
lane = "x"
needs = ["A"]
'''


def sh(*args, cwd, check=True):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=check).stdout


class FakeRepo(unittest.TestCase):
    """A scratch repo with one round, `fake`, in tools/workflow/fake/, and the workflow run on it with the fakes."""

    STEPS = ''
    ROUND = 'fake'

    def setUp(self):
        self.procs, self.keep = [], False
        self.tmp = Path(tempfile.mkdtemp(prefix='workflow-test-'))
        self.repo = self.tmp / 'repo'
        self.graph_path = self.repo / 'tools' / 'workflow' / self.ROUND / 'graph.toml'
        self.plan = self.graph_path.parent / 'plan.md'
        self.records = self.repo / '.workflow' / self.ROUND
        self.fake = self.tmp / 'fake-state'
        self.fake.mkdir()
        self.repo.mkdir()
        self.env = dict(os.environ, WORKFLOW_CLAUDE=f'{sys.executable} {SCRIPTS / "fakes" / "fake_claude.py"}',
                        WORKFLOW_CODEX=f'{sys.executable} {SCRIPTS / "fakes" / "fake_codex.py"}',
                        WORKFLOW_FAKE_STATE=str(self.fake), WORKFLOW_NOTIFY='0',
                        WORKFLOW_RUNNING_DIR=str(self.tmp / 'running'),
                        WORKFLOW_CODEX_MODELS=str(FIXTURES / 'codex_models.json'),
                        CODEX_HOME=str(self.tmp / 'codex-home'),
                        GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1', GIT_EDITOR='true',
                        GIT_AUTHOR_NAME='Test', GIT_AUTHOR_EMAIL='test@example.invalid',
                        GIT_COMMITTER_NAME='Test', GIT_COMMITTER_EMAIL='test@example.invalid')
        self.env.pop('CLAUDECODE', None)
        os.environ.update({k: self.env[k] for k in ('GIT_CONFIG_GLOBAL', 'GIT_CONFIG_NOSYSTEM', 'WORKFLOW_CODEX_MODELS',
                                                     'WORKFLOW_RUNNING_DIR')})
        git = lambda *a: subprocess.run(['git', *a], cwd=self.repo, env=self.env, check=True, capture_output=True)
        git('init', '-q', '-b', 'main')
        self.graph_path.parent.mkdir(parents=True)
        self.graph_path.write_text(self.STEPS)
        (self.repo / '.gitignore').write_text('.workflow/\n')
        self.plan.write_text('# the plan\n')
        git('add', '-A')
        git('commit', '-q', '-m', 'start')
        self.main_head = sh('git', 'rev-parse', 'main', cwd=self.repo)

    def tearDown(self):
        for p in self.procs:  # a test that failed mid-run leaves its run going: stop it
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
        if os.environ.get('WORKFLOW_KEEP') or self.keep:
            print('kept', self.tmp)
        else:
            shutil.rmtree(self.tmp, ignore_errors=True)

    def orch(self, *args, wait=True, timeout=60):
        argv = [sys.executable, str(SCRIPTS / 'workflow.py'), '--repo', str(self.repo), '--round', self.ROUND, *args]
        with open(self.tmp / 'orch.log', 'a') as log:
            log.write(f'\n$ {" ".join(args)}\n')
            log.flush()
            p = subprocess.Popen(argv, env=self.env, stdout=log, stderr=subprocess.STDOUT)
        self.procs.append(p)
        if wait:
            p.wait(timeout)
        return p

    def state(self):
        return json.loads((self.records / 'state.json').read_text())

    def events(self):
        return (self.records / 'events.jsonl').read_text()

    def ledger(self):
        return o.read_ledger(self.records / 'usage.jsonl')

    def calls(self, name='calls.jsonl'):
        p = self.fake / name
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def wait_for(self, what, cond, timeout=60, proc=None):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if cond():
                    return
            except (FileNotFoundError, json.JSONDecodeError, KeyError):
                pass
            if proc is not None and proc.poll() is not None:
                self.fail(f'the workflow exited ({proc.returncode}) before {what}; see {self.tmp / "orch.log"}')
            time.sleep(0.1)
        self.fail(f'timed out waiting for {what}; see {self.tmp / "orch.log"}')

    def show_log_on_failure(self, body):
        try:
            body()
        except BaseException:
            print((self.tmp / 'orch.log').read_text()[-6000:], file=sys.stderr)
            self.keep = True
            raise


class FakeRunTest(FakeRepo):
    """Three runs: killed mid-session, rerun to the end, then a retry."""

    STEPS = FAKE_STEPS

    def test_fake_run(self):
        self.show_log_on_failure(self.fake_run)

    def fake_run(self):
        wt = self.tmp / 'wt' / self.ROUND
        integ = wt / 'feature'

        # Run 1: killed while F's session is running.
        run1 = self.orch('run', wait=False)
        self.wait_for("F's session to start", lambda: (self.fake / 'F-sleeping').exists(), proc=run1)
        orphan = int((self.fake / 'F-sleeping').read_text())
        run1.send_signal(signal.SIGKILL)
        run1.wait()
        self.assertTrue(o.alive(orphan), 'F\'s session outlives the workflow, as a crash would leave it')
        f_session = self.state()['steps']['F']['session']

        # Run 2: kills the orphan, resumes F, waits for the approval, runs to the end.
        run2 = self.orch('run', wait=False)
        self.wait_for('the orphan to be stopped', lambda: not o.alive(orphan), timeout=15, proc=run2)
        self.wait_for('G to wait on you', lambda: self.state()['steps']['G']['state'] == 'needs_you', proc=run2)
        self.check_status_page(run2)
        self.orch('approve', 'G', '--note', 'Google worked; the passkey needed the macOS browser')
        run2.wait(120)
        self.assertEqual(run2.returncode, 0)

        st = self.state()['steps']
        states = {k: v['state'] for k, v in st.items()}
        self.assertEqual(states, {'A': 'merged', 'B': 'merged', 'C': 'merged', 'G': 'merged', 'D': 'merged',
                                  'F': 'merged', 'E': 'merged', 'H': 'failed', 'I': 'blocked', 'J': 'merged',
                                  'X': 'merged'})
        calls = self.calls()
        # A call with no prompt is one the kill cut off before the prompt went out: the rerun makes it again.
        by = lambda step, role=None: [c for c in calls if c['step'] == step and (role is None or c['role'] == role)
                                      and c['prompt'].strip()]

        def turns(cs):
            """One entry per turn. The kill can cut a turn short, or end the run after a turn finished but
            before its answer was saved; the rerun then sends it again in the same session: resumed with
            CONTINUE, or with the same prompt from the next run."""
            out = []
            for c in cs:
                if out and (out[-1]['session'], out[-1]['role']) == (c['session'], c['role']) and (
                        (c['resume'] and c['prompt'].startswith(o.CONTINUE)) or
                        (c['prompt'] == out[-1]['prompt'] and c['run'] != out[-1]['run'])):
                    continue
                out.append(c)
            return out

        # Every session: auto mode, no MCP servers, a schema; Opus, or Fable at xhigh when it steps in.
        for c in calls:
            self.assertEqual((c['mode'], c['strict_mcp'], c['schema']), ('auto', True, True))
            self.assertIn(c['model'], ('claude-opus-5-5', 'claude-fable-5-2'))
            if c['model'] == 'claude-fable-5-2':
                self.assertEqual(c['effort'], 'xhigh')

        # A's leftover file was committed for it, and reached the feature branch.
        self.assertTrue((integ / 'A-extra.txt').exists())

        # B: the usage limit paused it, then the same session went on; its check failed once and a fix passed it.
        b = by('B', 'work')  # the limit, then the resume (twice, if the kill cut the first one short)
        self.assertIn(len(b), (2, 3))
        self.assertEqual({x['session'] for x in b}, {b[0]['session']})
        self.assertTrue(all(x['resume'] and x['prompt'].startswith(o.CONTINUE) for x in b[1:]))
        self.assertGreaterEqual(b[1]['t'] - b[0]['t'], 1.0)
        self.assertEqual(len(turns(by('B', 'fix'))), 1)
        self.assertEqual(by('B', 'fix')[0]['session'], b[0]['session'])
        events = self.events()
        self.assertIn('usage limit', events)

        # Audits run in the background, each in a worktree made from the work's last commit, triaged by a
        # fresh session of its own; the steps after it went on meanwhile.
        codex = self.calls('codex.jsonl')
        jobs = self.state()['meta']['audits']
        self.assertEqual({k: j['state'] for k, j in jobs.items()},
                         {k: 'done' for k in ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'J', 'X', 'meet-D', 'fix-C']})
        for x in codex:  # codex_model = "below": one tier below the strongest in Codex's list
            self.assertEqual(x['model'], 'gpt-6.2-astra')
            self.assertIn('model_reasoning_effort="ultra"', x['config'])
            self.assertTrue(x['plan'])
            self.assertEqual((Path(x['cwd']).parent.name, Path(x['cwd']).name), ('audits', x['step']))
        self.assertEqual(self.state()['meta']['run']['codex_model'], 'gpt-6.2-astra')
        ev = [json.loads(l) for l in events.splitlines()]
        at = lambda key, text: next(i for i, e in enumerate(ev) if e['step'] == key and text in e['event'])
        self.assertLess(at('F', 'ready'), at('C', 'audited'))  # F built on C before C's audit was done
        # B is in the middle of its lane: its audit fixes went into the feature branch only once D brought B there.
        self.assertLess(at('D', 'merged into'), at('B', 'its fixes merged'))
        for k in jobs:
            self.assertTrue((integ / 'docs' / 'audits' / f'{k}.md').exists(), k)

        # C: a P1 fix that wasn't trivial sent just the fix back to Codex, in the same triage session.
        # A kill can land in a Codex call; it left no report, so the next run made it again.
        c = [x for i, x in enumerate(codex) if x['step'] == 'C' and not any(
            y['step'] == 'C' and y['scope'] == x['scope'] and y['run'] != x['run'] for y in codex[i + 1:])]
        self.assertEqual(len(c), 2)
        self.assertTrue(c[0]['scope'].startswith('Commits ') and c[1]['scope'].startswith('The fixes made after'))
        self.assertEqual(jobs['C']['calls'], 2)
        tri = turns(by('C', 'triage'))
        self.assertEqual([x['resume'] for x in tri], [False, True])
        self.assertEqual(len({x['session'] for x in tri}), 1)
        self.assertNotIn(tri[0]['session'], {x['session'] for x in by('C', 'work')})
        self.assertEqual(Path(tri[0]['cwd']).parts[-2:], ('audits', 'C'))
        self.assertIn("The build didn't wait for it", tri[0]['prompt'])
        self.assertTrue((integ / 'fix-C.txt').exists())  # the triage's fix reached the feature branch
        known = (integ / 'docs' / 'known-issues.md').read_text()
        self.assertIn('C: a P0 left open on purpose', known)

        # The P0 C's audit left open: a spare session fixed it on a branch from the feature branch, the fix was
        # merged, and Codex audited it in turn.
        self.assertEqual(self.state()['meta']['followups']['fix-C']['state'], 'done')
        fix = turns(by('fix-C', 'followup'))
        self.assertEqual(len(fix), 1)
        self.assertIn('C: a P0 left open on purpose', fix[0]['prompt'])
        self.assertTrue((integ / 'p0-fixed-fix-C.txt').exists())
        self.assertIn('fixed by fix-C', known)
        self.assertEqual(jobs['fix-C']['kind'], 'fix')
        self.assertNotIn('fix-fix-C', self.state()['meta']['followups'])

        # D: lanes b and c met. The merge session got stuck on the conflict, so the merge was started
        # again and a fresh session on Fable resolved it; the resolution was queued for its own audit.
        merge = turns(by('meet-D', 'merge'))
        self.assertEqual([(x['model'], x['resume']) for x in merge],
                         [('claude-opus-5-5', False), ('claude-fable-5-2', False)])
        self.assertIn('could not tell which side to keep', merge[1]['prompt'])
        self.assertEqual(jobs['meet-D']['kind'], 'merge')
        self.assertTrue(any(x['step'] == 'meet-D' and 'remerge-diff' in x['scope'] for x in codex))
        shared = (integ / 'shared.txt').read_text()
        self.assertIn('line from B', shared)
        self.assertIn('line from C', shared)
        self.assertNotIn('<<<<<<<', shared)

        # D: Codex was out when its audit came up, so the audit waited and the build went on; it ran once
        # Codex was back.
        d = [x for x in codex if x['step'] == 'D']
        self.assertEqual(len(d), 2)
        self.assertEqual(jobs['D']['calls'], 1)
        self.assertIn("Codex can't run until", events)
        self.assertLess(at('D', 'merged into'), at('D', 'audited'))
        self.assertLess(at('E', 'ready'), at('D', 'audited'))
        over = [e for e in ev if e['step'] == 'run' and e['event'] == 'over'][-1]
        self.assertNotIn('audits still to do', over['detail'])
        self.assertIn('need you: H', over['detail'])

        # Usage is counted per model, and Codex's tokens from its output.
        usage = self.state()['meta']['usage']
        self.assertGreater(usage['claude']['claude-opus-5-5']['turns'], 0)
        self.check_ledger(usage)
        # E18: every turn read the one five-hour window; the run added its sessions' load to it.
        wins = self.state()['meta']['windows']
        self.assertEqual(len(wins), 1)
        win = next(iter(wins.values()))
        self.assertEqual(win['sessions'], [2])
        self.assertGreater(len(win['u']), 20)
        self.assertEqual(win['u'], sorted(win['u']))
        self.assertGreater(win['busy'], 0)
        self.assertGreater(win['cap'], win['busy'])
        self.assertGreater(win['week_last'][1], win['week_first'][1])
        self.assertGreater(win['turns'], 20)
        self.assertIn('limited_at', win)  # B's usage limit
        self.assertNotIn('window_pending', self.state()['meta'])
        self.assertIn("Claude's window to", events)
        self.assertGreater(usage['claude']['claude-fable-5-2']['cost'], 0)
        self.assertGreater(usage['codex']['tokens'], 0)
        self.assertGreaterEqual(usage['codex']['failed'], 1)

        # F-10: a session that says it needs "Nothing." isn't reported; one that asks for something is.
        self.assertFalse([e for e in ev if e['step'] == 'A' and 'needs you' in e['event']])
        asked = [e for e in ev if e['step'] == 'E' and e['event'] == 'the session says it needs you']
        self.assertEqual(asked[0]['detail'], 'Try the target by hand before the next round.')

        # F-6: every run is kept: the first was killed, so it never ended; the second ended needing you.
        kept = self.state()['meta']['runs']
        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[0]['state'], 'running')
        self.assertIn('needs you: H', kept[1]['why'])
        self.assertEqual(kept[1]['engine']['sha256'], o.engine_version()['sha256'])

        # F: killed mid-session; the rerun stopped the orphan and resumed the same session.
        f = by('F', 'work')
        self.assertEqual(f[0]['session'], f_session)
        self.assertEqual(f[-1]['session'], f_session)
        self.assertTrue(f[-1]['resume'] and f[-1]['prompt'].startswith(o.CONTINUE))

        # G: waited on you; your note went to the session that finished the report.
        g = by('G', 'finish')
        self.assertEqual(len(g), 1)
        self.assertIn('passkey needed the macOS browser', g[0]['prompt'])
        self.assertIn('passkey needed the macOS browser', (integ / 'docs' / 'spikes' / 'G.md').read_text())
        self.assertEqual(st['G']['overturns'], ['D33'])

        # H: two fixes in its session, a fresh one at max effort, then a fresh one on Fable and one Fable
        # fix; only then did it stop. I waits on it.
        h = turns(by('H'))
        self.assertEqual([x['role'] for x in h], ['work', 'fix', 'fix', 'rescue', 'escalate', 'fix'])
        self.assertEqual((h[3]['model'], h[3]['effort']), ('claude-opus-5-5', 'max'))
        self.assertEqual(len({h[0]['session'], h[3]['session'], h[4]['session']}), 3)
        self.assertEqual((h[4]['model'], h[4]['resume']), ('claude-fable-5-2', False))
        self.assertEqual((h[5]['model'], h[5]['session'], h[5]['resume']), ('claude-fable-5-2', h[4]['session'], True))
        self.assertIn('checks still fail', st['H']['reason'])
        self.assertIn('last try before the run stops', h[4]['prompt'])

        # J: Fable got its checks passing, so it went on without stopping.
        j = turns(by('J'))
        self.assertEqual([x['role'] for x in j][:5], ['work', 'fix', 'fix', 'rescue', 'escalate'])
        self.assertEqual(st['J']['escalations'], ['the checks'])

        # X: its work turn failed twice on Opus, then the same session went on, on Fable.
        x = by('X', 'work')
        runs = [(c['model'], c['resume']) for c in x]
        self.assertEqual([r for i, r in enumerate(runs) if i == 0 or r != runs[i - 1]],
                         [('claude-opus-5-5', False), ('claude-opus-5-5', True), ('claude-fable-5-2', True)])
        self.assertEqual({c['session'] for c in x}, {st['X']['session']})
        self.assertEqual(st['X']['escalations'], ['the work turn'])

        # Merges and cleanup: step refs, the lanes that ended are gone, main untouched, every step's file in.
        for k in 'ABCDEFG':
            self.assertTrue(sh('git', 'rev-parse', f'refs/workflow/fake/steps/{k}', cwd=self.repo).strip())
            self.assertTrue((integ / f'{k}.txt').exists(), k)
        worktrees = sh('git', 'worktree', 'list', cwd=self.repo)
        self.assertEqual(sorted(p.name for p in (wt / 'lanes').iterdir()), ['h'])
        self.assertEqual([p for d in ('audits', 'fixes') if (wt / d).exists() for p in (wt / d).iterdir()], [])
        branches = sh('git', 'branch', '--format=%(refname:short)', cwd=self.repo).split()
        self.assertEqual(sorted(branches), ['fake/lane/h', 'main', 'workflow/fake'])
        self.assertEqual(sh('git', 'rev-parse', 'main', cwd=self.repo), self.main_head)
        self.assertEqual(len(worktrees.strip().splitlines()), 3)
        self.assertNotIn('<<<<<<<', sh('git', 'grep', '-n', '-e', '<<<<<<<', 'workflow/fake', cwd=self.repo,
                                       check=False))

        # Run 3: once H can be fixed, `retry` sends it back to its checks; I then runs.
        (self.fake / 'H-fixable').write_text('')
        self.orch('retry', 'H')
        self.orch('run', timeout=120)
        st = self.state()['steps']
        self.assertEqual((st['H']['state'], st['I']['state']), ('merged', 'merged'))
        self.assertFalse((wt / 'lanes' / 'h').exists())
        self.assertEqual(sorted(sh('git', 'branch', '--format=%(refname:short)', cwd=self.repo).split()),
                         ['main', 'workflow/fake'])
        status = subprocess.run([sys.executable, str(SCRIPTS / 'workflow.py'), 'status'], cwd=self.repo,
                                env=self.env, capture_output=True, text=True)  # the repo it's in; its only round
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn('merged', status.stdout)
        self.assertEqual(self.state()['meta']['pids'], {})
        snap = o.snapshot(self.records, o.load_graph(self.graph_path, self.repo), self.repo)
        self.assertEqual({x['id']: x['state'] for x in snap['steps']}, {k: 'merged' for k in 'ABCDEFGHIJX'})
        self.assertFalse(snap['run']['alive'])
        self.assertEqual(snap['needs_you'], [])
        self.assertEqual(snap['claude']['windows'][0]['verdict'], 'early')  # seconds of readings only
        self.assertIn("Claude's five-hour windows", status.stdout)
        self.assertEqual([r.get('why') for r in self.state()['meta']['runs']][1:], [kept[1]['why'], 'finished'])
        self.check_ledger(self.state()['meta']['usage'])
        p = subprocess.run([sys.executable, str(SCRIPTS / 'workflow.py'), 'ledger'], cwd=self.repo, env=self.env,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('Claude: ', p.stdout)
        self.assertIn('by role: ', p.stdout)
        self.assertIn('Codex: ', p.stdout)
        self.check_review()

    def check_review(self):
        """D13: the round's report opens from disk with its data written in; the copy to publish has no paths,
        notes, events or commands."""
        p = subprocess.run([sys.executable, str(SCRIPTS / 'workflow.py'), 'review', '--artifact'], cwd=self.repo,
                           env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('Rounds side by side:\n  fake ', p.stdout)
        self.assertNotIn('  !   ', p.stdout)  # the token audit: the page's figures and the ledger's agree

        def data(name):
            page = (self.records / name).read_text()
            self.assertEqual(page.count('window.WORKFLOW_REPORT = '), 1)
            return json.loads(page.split('window.WORKFLOW_REPORT = ', 1)[1].split(';</script>', 1)[0])

        rep = data('report.html')['report']
        steps = {s['id']: s for s in rep['steps']}
        self.assertEqual(set(steps), set('ABCDEFGHIJX'))
        self.assertEqual(steps['A']['summary'], 'A built')
        self.assertIn('What A built.', steps['A']['note'])  # read from the feature branch
        self.assertIn('## Codex audit', steps['C']['audit_record'])
        self.assertIn('audited by Codex, 2 call(s)', steps['C']['audit'])
        self.assertTrue(any('resolved' in c['what'] for c in rep['calls']))  # Fable's calls
        self.assertTrue(any(c['key'] == 'G' and c['what'].startswith('you approved it') for c in rep['calls']))
        self.assertEqual((rep['this']['round'], rep['this']['runs']), ('fake', len(self.state()['meta']['runs'])))
        self.assertTrue(rep['this']['split'])
        art = (self.records / 'report-artifact.html').read_text()
        for path in {str(self.tmp), str(self.tmp.resolve())}:
            self.assertNotIn(path, art)
        a = data('report-artifact.html')
        self.assertEqual((a['snapshot']['events'], a['snapshot']['needs_you']), ([], []))
        self.assertTrue(all('note' not in s and 'your_note' not in s for s in a['report']['steps']))
        self.assertEqual(a['report']['steps'][0]['summary'], 'A built')

    def check_ledger(self, usage):
        """F-1: the ledger's Claude cost is each session's final running total, summed, though resumed turns
        report the session's total, some repeat it with nothing new, and Fable's turns don't report their own
        share. F-2: Codex's tokens come from its record of the session."""
        entries = self.ledger()
        claude = [e for e in entries if e['kind'] == 'claude']
        sessions = sum(float(p.read_text()) for p in (self.fake / 'sessions').glob('*.cost'))
        self.assertAlmostEqual(sum(e['cost'] for e in claude), sessions, places=4)
        self.assertAlmostEqual(sum(m['cost'] for m in usage['claude'].values()), sessions, places=3)
        self.assertTrue(any(e['resumed'] for e in claude))
        self.assertGreater(sum(e['cost'] for e in claude if e['model'] == 'claude-fable-5-2'), 0)
        self.assertEqual({e['billing'] for e in claude}, {'plan'})
        self.assertTrue({'work', 'fix', 'triage', 'merge', 'rescue', 'escalate', 'finish'} <= {e['role'] for e in claude})
        self.assertTrue(all(e['effort'] for e in claude))
        codex = [e for e in entries if e['kind'] == 'codex']
        ok = [e for e in codex if e['outcome'] == 'ok']
        self.assertEqual({e['total'] for e in ok}, {31500})
        self.assertEqual(usage['codex']['tokens'], 31500 * len(ok))
        self.assertEqual(usage['codex']['calls'], len(codex))
        self.assertIn('limit', {e['outcome'] for e in codex})
        self.assertEqual({e['model'] for e in codex}, {'gpt-6.2-astra'})
        # at list price: 5,000 fresh input at $8, 25,000 cached at $0.40 and 1,500 output at $40 a million
        self.assertEqual({e['cost'] for e in ok}, {0.11})
        self.assertAlmostEqual(usage['codex']['cost'], 0.11 * len(ok), places=4)
        self.assertAlmostEqual(o.ledger_totals(entries)['codex']['cost'], 0.11 * len(ok), places=4)

    def check_status_page(self, run):
        """The status page serves the page and the state, on 127.0.0.1 only, to that name only."""
        info = self.records / 'dashboard.json'
        self.wait_for("this run's status page", lambda: json.loads(info.read_text())['pid'] == run.pid, proc=run)
        url = json.loads(info.read_text())['url']
        self.assertTrue(url.startswith('http://127.0.0.1:'))
        page = urllib.request.urlopen(url, timeout=5).read().decode()
        self.assertIn('/api/state', page)
        state = json.loads(urllib.request.urlopen(url + 'api/state', timeout=5).read())
        self.assertTrue(state['run']['alive'])
        steps = {x['id']: x for x in state['steps']}
        self.assertEqual(steps['G']['state'], 'needs_you')
        self.assertEqual(steps['A']['state'], 'merged')
        g = next(n for n in state['needs_you'] if n['key'] == 'G')
        self.assertIn(f"--repo {self.repo.resolve()} --round fake approve G --note", g['command'])
        self.assertIn('docs/steps/G-instructions.md', g['what'])
        self.assertTrue(state['events'])
        self.assertEqual(state['critical'], o.load_graph(self.graph_path, self.repo).critical_path())
        self.assertTrue(state['claude']['windows'][0]['samples'])
        bad = urllib.request.Request(url + 'api/state', headers={'Host': 'attacker.example'})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(bad, timeout=5)
        self.assertEqual(e.exception.code, 403)


SMALL_STEPS = '''
[defaults]
checks = ["true"]
setup = []
worktree_root = "../wt"
poll_seconds = 0.2
notify = false
dashboard_port = 0
session_timeout_minutes = %s

[[step]]
id = "A"
lane = "a"

[[step]]
id = "F"
lane = "f"
needs = ["A"]
'''


class TimeoutTest(FakeRepo):
    STEPS = SMALL_STEPS % 0.03  # 1.8 seconds

    def test_timeout_resumes(self):
        self.env['WORKFLOW_FAKE_SLEEP'] = '6'
        self.show_log_on_failure(self.timeout_resumes)

    def timeout_resumes(self):
        self.orch('run', timeout=60)
        self.assertEqual(self.state()['steps']['F']['state'], 'merged')
        f = [c for c in self.calls() if c['step'] == 'F' and c['role'] == 'work']
        self.assertEqual([c['resume'] for c in f], [False, True])
        self.assertTrue(f[1]['prompt'].startswith(o.CONTINUE))
        self.assertIn('work turn timed out', self.events())


class StopTest(FakeRepo):
    STEPS = SMALL_STEPS % 180

    def test_stop_then_rerun(self):
        self.env['WORKFLOW_FAKE_SLEEP'] = '2'
        self.show_log_on_failure(self.stop_then_rerun)

    def stop_then_rerun(self):
        run = self.orch('run', wait=False)
        self.wait_for("F's session to start", lambda: (self.fake / 'F-sleeping').exists(), proc=run)
        self.orch('stop')
        run.wait(30)
        self.assertEqual(run.returncode, 0)
        st = self.state()['steps']['F']
        self.assertEqual(st['state'], 'checking')  # its turn finished; nothing after it started
        self.assertIn('F: stopped; run again', ''.join(
            f'{e["step"]}: {e["event"]}' for e in map(json.loads, self.events().splitlines())))
        self.orch('run', timeout=60)
        self.assertEqual(self.state()['steps']['F']['state'], 'merged')
        self.assertEqual(len([c for c in self.calls() if c['step'] == 'F' and c['role'] == 'work']), 1)
        self.assertFalse((self.records / 'STOP').exists())


class LoginTest(FakeRepo):
    """E18: the sessions run on your subscription. A run refuses an API key unless told --api-billing,
    and stops if a session starts on one anyway."""

    STEPS = SMALL_STEPS % 180

    def test_login(self):
        self.env['WORKFLOW_FAKE_SLEEP'] = '0'
        self.show_log_on_failure(self.login)

    def login(self):
        for auth, says in (('api_key', 'ANTHROPIC_API_KEY (api_key), not your Claude subscription'),
                           ('none', 'not signed in')):
            self.env['WORKFLOW_FAKE_AUTH'] = auth
            p = self.orch('run')
            self.assertNotEqual(p.returncode, 0)
            self.assertIn(says, (self.tmp / 'orch.log').read_text())
            self.assertEqual(self.calls(), [])
        self.assertIn('--api-billing', (self.tmp / 'orch.log').read_text())

        # The login is claude.ai, but a session starts on a key: nothing new starts after it.
        self.env['WORKFLOW_FAKE_AUTH'] = 'claude.ai'
        self.env['WORKFLOW_FAKE_INIT_KEY'] = '1'
        p = self.orch('run')
        self.assertEqual(p.returncode, 0)
        self.assertEqual([c['step'] for c in self.calls()], ['A'])
        self.assertEqual(self.state()['meta']['billing_stop'], 'ANTHROPIC_API_KEY')
        self.assertIn('ran on an API key', self.events())

        # Told it may, the run goes on with the key, to the end.
        self.env['WORKFLOW_FAKE_AUTH'] = 'api_key'
        del self.env['WORKFLOW_FAKE_INIT_KEY']
        p = self.orch('run', '--api-billing')
        self.assertEqual(p.returncode, 0)
        self.assertEqual({k: v['state'] for k, v in self.state()['steps'].items()}, {'A': 'merged', 'F': 'merged'})
        self.assertNotIn('billing_stop', self.state()['meta'])  # the stop was the last run's


BUDGET_STEPS = '''
[defaults]
checks = ["true"]
setup = []
worktree_root = "../wt"
poll_seconds = 0.2
notify = false
dashboard_port = 0
deadline_grace_minutes = 0.05

[[step]]
id = "A"
lane = "a"

[[step]]
id = "G"
title = "Waits on you"
lane = "g"
needs = ["A"]
kind = "spike"
gate = "you"

[[step]]
id = "F"
title = "Still running at the deadline"
lane = "f"
needs = ["A"]
'''


class BudgetTest(FakeRepo):
    """`run --for`: the run stays until its deadline though a step waits on you, stops what is still
    running once the grace period is over, and the next run resumes it and ends as soon as nothing is left."""

    STEPS = BUDGET_STEPS

    def test_time_budget(self):
        self.env['WORKFLOW_FAKE_SLEEP'] = '30'
        self.show_log_on_failure(self.time_budget)

    def time_budget(self):
        t0 = time.time()
        run = self.orch('run', '--for', '10s', wait=False)  # time for A and F's start on a busy machine
        self.wait_for("F's session to start", lambda: (self.fake / 'F-sleeping').exists(), proc=run)
        sleeper = int((self.fake / 'F-sleeping').read_text())
        self.wait_for('G to wait on you', lambda: self.state()['steps']['G']['state'] == 'needs_you', proc=run)
        run.wait(40)
        took = time.time() - t0
        self.assertEqual(run.returncode, 0)
        self.assertGreaterEqual(took, 13)  # 10s, then 3s of grace for F's session
        self.assertLess(took, 35)
        self.assertFalse(o.alive(sleeper))
        st = self.state()
        self.assertEqual((st['steps']['A']['state'], st['steps']['G']['state'], st['steps']['F']['state']),
                         ('merged', 'needs_you', 'working'))
        self.assertEqual(st['meta']['run']['state'], 'ended')
        self.assertEqual(st['meta']['pids'], {})
        self.assertFalse((self.records / 'run.pid').exists())
        runs = [e for e in map(json.loads, self.events().splitlines()) if e['step'] == 'run']
        self.assertTrue(any(e['event'].startswith("time's up") for e in runs))
        self.assertTrue(any('grace period is over' in e['event'] for e in runs))
        self.assertEqual(runs[-1]['event'], "time's up")
        self.assertIn('need you: G', runs[-1]['detail'])

        # Approved, with an hour to go: it resumes F's session and ends as soon as everything is done.
        self.orch('approve', 'G', '--note', 'it worked')
        t0 = time.time()
        self.orch('run', '--for', '1h', timeout=60)
        self.assertLess(time.time() - t0, 60)
        st = self.state()
        self.assertEqual({k: v['state'] for k, v in st['steps'].items()}, {'A': 'merged', 'G': 'merged', 'F': 'merged'})
        self.assertEqual({k: j['state'] for k, j in st['meta']['audits'].items()},
                         {'A': 'done', 'G': 'done', 'F': 'done'})
        f = [c for c in self.calls() if c['step'] == 'F' and c['role'] == 'work' and c['prompt'].strip()]
        self.assertEqual(f[-1]['session'], f[0]['session'])
        self.assertTrue(f[-1]['resume'] and f[-1]['prompt'].startswith(o.CONTINUE))
        runs = [e for e in map(json.loads, self.events().splitlines()) if e['step'] == 'run']
        self.assertEqual(runs[-1]['event'], 'over')


RECOVERY_STEPS = '''
[defaults]
checks = ["true"]
setup = []
worktree_root = "../wt"
notify = false
dashboard_port = 0

[[step]]
id = "A"
lane = "a"

[[step]]
id = "G"
lane = "g"
needs = ["A"]
kind = "spike"
gate = "you"
'''


class RecoveryTests(FakeRepo):
    """Merges and worktrees, driven in process: what a killed run or a hand in a worktree leaves behind."""

    STEPS = RECOVERY_STEPS

    def setUp(self):
        super().setUp()
        ident = {k: self.env[k] for k in ('GIT_AUTHOR_NAME', 'GIT_AUTHOR_EMAIL', 'GIT_COMMITTER_NAME',
                                           'GIT_COMMITTER_EMAIL', 'GIT_EDITOR')}
        self.saved_env = dict(os.environ)
        os.environ.update(ident)
        self.git = lambda *a, cwd=None: sh('git', *a, cwd=cwd or self.repo)
        (self.repo / 'f.txt').write_text('base\n')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'f')
        for branch, name, text in (('one', 'f.txt', 'one\n'), ('two', 'g.txt', 'two\n')):
            self.git('checkout', '-q', '-b', branch, 'main')
            (self.repo / name).write_text(text)
            self.git('add', '-A')
            self.git('commit', '-q', '-m', branch)
        self.git('checkout', '-q', 'main')
        self.orch_ = o.Orchestrator(self.repo, self.graph_path)
        self.orch_.ensure_feature()
        self.integ = self.orch_.feature
        self.lane_g = self.orch_.lane_branch('g')
        (self.integ / 'f.txt').write_text('integ\n')  # merging one into the feature branch conflicts
        self.git('commit', '-q', '-am', 'integ', cwd=self.integ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved_env)
        super().tearDown()

    def merge(self, ref, key):
        return asyncio.run(self.orch_.merge_into(self.integ, ref, key=key, label=ref, involved=[], audit=False))

    def test_put_back_a_merge_a_killed_run_left(self):
        before = o.head(self.integ)
        subprocess.run(['git', 'merge', 'one'], cwd=self.integ, capture_output=True)  # conflicts: MERGE_HEAD is left
        self.assertTrue(o.merging(self.integ))
        self.orch_.meta['merges'] = {'merge-one': {'before': before, 'target': str(self.integ), 'ref': 'one'}}
        self.assertTrue(self.merge('two', 'merge-two'))
        self.assertNotIn('merge-one', self.orch_.meta['merges'])
        self.assertFalse(o.merging(self.integ))
        self.assertEqual((self.integ / 'f.txt').read_text(), 'integ\n')
        self.assertEqual((self.integ / 'g.txt').read_text(), 'two\n')
        self.assertIn('put back a merge', self.events())

    def test_a_dirty_worktree_waits_and_a_switched_one_stops(self):
        self.orch_.poll = 0.05
        (self.integ / 'f.txt').write_text('my edit\n')

        async def go():
            t = asyncio.create_task(self.orch_.merge_into(self.integ, 'two', key='merge-two', label='two',
                                                          involved=[], audit=False))
            await asyncio.sleep(0.5)
            waited = not t.done() and 'before' not in self.orch_.meta['merges'].get('merge-two', {})
            kept = (self.integ / 'f.txt').read_text()
            self.git('checkout', '-q', '--', 'f.txt', cwd=self.integ)  # you discard it: the merge goes on
            return waited, kept, await asyncio.wait_for(t, 30)

        self.assertEqual(asyncio.run(go()), (True, 'my edit\n', True))
        self.assertIn('merges into it wait', self.events())
        self.assertEqual((self.integ / 'g.txt').read_text(), 'two\n')
        self.git('checkout', '-q', '-b', 'mine', cwd=self.integ)
        with self.assertRaisesRegex(o.StepFailure, 'mine checked out'):
            self.merge('one', 'merge-one')

    def test_put_back_keeps_what_was_there(self):
        """Someone committed and edited in the feature branch on top of a stopped run's merge: the put-back keeps both."""
        before = o.head(self.integ)
        self.git('merge', '-q', '--no-edit', 'two', cwd=self.integ)
        self.orch_.meta['merges'] = {'merge-two': {'before': before, 'target': str(self.integ), 'ref': 'two',
                                                   'merged': True}}
        (self.integ / 'mine.txt').write_text('my work\n')
        self.git('add', '-A', cwd=self.integ)
        self.git('commit', '-q', '-m', 'mine', cwd=self.integ)
        (self.integ / 'f.txt').write_text('my edit\n')
        self.orch_.put_back_merges(self.integ)
        self.assertEqual(o.head(self.integ), before)
        kept = self.git('for-each-ref', '--format=%(refname)', 'refs/workflow/fake/put-back').split()
        self.assertEqual(len(kept), 1)
        self.assertEqual(self.git('show', f'{kept[0]}:f.txt'), 'my edit\n')
        self.assertEqual(self.git('show', f'{kept[0]}^:mine.txt'), 'my work\n')
        self.assertIn(kept[0], self.events())

    def test_a_merge_whose_session_fails_is_undone(self):
        before = o.head(self.integ)

        async def fail(w, **kw):
            raise o.StepFailure('the merge session failed, even on Fable')

        self.orch_.converse = fail
        with self.assertRaisesRegex(o.StepFailure, 'even on Fable'):
            self.merge('one', 'merge-one')  # it conflicts, so a session is needed
        self.assertEqual(o.head(self.integ), before)
        self.assertFalse(o.merging(self.integ))
        self.assertNotIn('merge-one', self.orch_.meta['merges'])

    def test_a_meeting_merge_resumes_after_the_feature_branch_moved(self):
        """Stopped during its checks; the feature branch moves on before the rerun gets to it."""
        lane = self.orch_.lane_path('g')
        self.orch_.add_worktree(lane, self.lane_g, start='two')
        tries = []

        async def checks(w, context):
            tries.append(1)
            if len(tries) == 1:
                raise o.StopRequested()
            return True

        self.orch_.checks_pass = checks
        go = lambda: asyncio.run(self.orch_.merge_into(lane, self.orch_.branch, key='meet-G',
                                                       label='the feature branch, for G', involved=['A']))
        with self.assertRaises(o.StopRequested):
            go()
        then = self.orch_.meta['merges']['meet-G']['ref']
        (self.integ / 'h.txt').write_text('later\n')
        self.git('add', '-A', cwd=self.integ)
        self.git('commit', '-q', '-m', 'later', cwd=self.integ)
        self.assertTrue(go())
        self.assertTrue(o.is_ancestor(then, 'HEAD', lane))
        self.assertFalse(o.is_ancestor(self.orch_.branch, 'HEAD', lane))

    def test_an_audit_waits_while_its_work_is_only_half_merged(self):
        """A stopped run left two merged but unchecked: its audit's fixes don't bring it in by the side door."""
        before = o.head(self.integ)
        self.git('merge', '-q', '--no-edit', 'two', cwd=self.integ)
        self.orch_.meta['merges'] = {'merge-two': {'before': before, 'target': str(self.integ), 'ref': 'two',
                                                   'merged': True}}
        wt, branch = self.orch_.audit_path('T'), self.orch_.audit_branch('T')
        self.orch_.add_worktree(wt, branch, start='two')
        (wt / 'fix.txt').write_text('a fix\n')
        self.git('add', '-A', cwd=wt)
        self.git('commit', '-q', '-m', 'fix', cwd=wt)
        two = self.git('rev-parse', 'two').strip()
        job = {'kind': 'step', 'state': 'merging', 'end': two, 'start': two, 'audit': {}}
        self.orch_.meta['audits'] = {'T': job}
        asyncio.run(self.orch_.merge_audit('T', job, {'what': 'T'}, wt, branch))
        self.assertEqual(o.head(self.integ), before)
        self.assertFalse(o.is_ancestor('two', self.orch_.branch, self.repo))
        self.assertEqual(job['state'], 'merging')

    def test_a_new_commit_on_the_base_comes_into_the_feature_branch(self):
        """You commit a plan edit on main mid-run: the next step that starts a lane brings it in."""
        self.plan.write_text('# the plan, edited\n')
        self.git('commit', '-q', '-am', 'plan edit')
        main = self.git('rev-parse', 'main').strip()
        self.assertEqual(self.orch_.base, 'main')  # the branch checked out when the feature branch was made
        asyncio.run(self.orch_.sync_base())
        self.assertTrue(o.is_ancestor(main, self.orch_.branch, self.repo))
        self.assertEqual(self.git('rev-parse', 'main').strip(), main)  # main itself is left alone
        self.assertEqual((self.integ / 'f.txt').read_text(), 'integ\n')

    def test_what_the_checks_change_is_committed(self):
        """A check rewrote a tracked file (pnpm install and the lockfile): the commit is the tree that passed.
        New files a check leaves, such as reports, stay out."""
        lane = self.orch_.lane_path('g')
        self.orch_.add_worktree(lane, self.lane_g)
        (lane / 'f.txt').write_text('as the check left it\n')
        (lane / 'report.html').write_text('<p>passed</p>\n')
        w = o.Work('G', {}, lane, prio=(1,), effort='high', checks=[], log_dir=self.tmp / 'logs', env={}, context={})
        self.orch_.commit_checked(w)
        self.assertEqual(self.git('show', '--name-only', '--format=', 'HEAD', cwd=lane).split(), ['f.txt'])
        self.assertTrue((lane / 'report.html').exists())

    def test_a_lane_left_on_another_branch_follows_it(self):
        lane = self.orch_.lane_path('g')
        self.orch_.add_worktree(lane, self.lane_g)
        self.git('checkout', '-q', '-b', 'session-branch', cwd=lane)
        (lane / 'w.txt').write_text('work\n')
        self.git('add', '-A', cwd=lane)
        self.git('commit', '-q', '-m', 'work', cwd=lane)
        self.assertFalse(self.orch_.add_worktree(lane, self.lane_g))
        self.assertEqual(self.git('symbolic-ref', '--short', 'HEAD', cwd=lane).strip(), self.lane_g)
        self.assertEqual(self.git('rev-parse', self.lane_g).strip(), o.head(lane))
        self.assertIn('moved up to it', self.events())

    def test_an_approved_spike_after_the_users_run(self):
        """A fresh session after the user's run is told their results, not to leave the report pending; and
        what the harness left in the worktree isn't swept into a commit."""
        s = self.orch_.graph.steps['G']
        self.orch_.steps['G'] = {'state': 'checking'}
        self.assertIn('Build everything that can be built', self.orch_.kind_notes(s))
        self.assertIn('docs/steps/G-instructions.md', self.orch_.kind_notes(s))
        self.orch_.steps['G'] = {'state': 'checking', 'approved': True, 'note': 'sign-in took 4 s'}
        notes = self.orch_.kind_notes(s)
        self.assertIn('sign-in took 4 s', notes)
        self.assertIn('docs/spikes/G.md and docs/steps/G.md has to report', notes)
        self.assertNotIn('Build everything', notes)
        lane = self.orch_.lane_path('g')
        self.orch_.add_worktree(lane, self.lane_g)
        (lane / 'snapshot.json').write_text('{"message": "private"}\n')
        (lane / 'docs' / 'spikes').mkdir(parents=True)
        (lane / 'docs' / 'spikes' / 'G.md').write_text('results\n')
        (lane / 'notes.md').write_text('not a record\n')
        (lane / 'f.txt').write_text('changed\n')
        w = o.Work('G', self.orch_.steps['G'], lane, step=s, prio=(1,), effort='high', checks=[],
                   log_dir=self.tmp / 'logs', env={}, context={})
        self.orch_.commit_leftovers(w)
        committed = self.git('show', '--name-only', '--format=', 'HEAD', cwd=lane).split()
        self.assertEqual(sorted(committed), ['docs/spikes/G.md', 'f.txt'])
        self.assertTrue((lane / 'snapshot.json').exists() and (lane / 'notes.md').exists())
        self.assertIn('snapshot.json', self.events())

    def test_a_merge_the_session_abandons_is_undone(self):
        before = o.head(self.integ)

        async def abandon(w, **kw):  # says it resolved the conflict, but aborted the merge
            subprocess.run(['git', 'merge', '--abort'], cwd=self.integ)
            return {'status': 'resolved', 'summary': 'done'}

        self.orch_.converse = abandon
        self.assertFalse(self.merge('one', 'merge-one'))
        self.assertEqual(o.head(self.integ), before)
        self.assertFalse(o.merging(self.integ))
        self.assertNotIn('merge-one', self.orch_.meta['merges'])

    def test_drop_worktree_keeps_work_the_feature_branch_lacks(self):
        wt = self.tmp / 'wt' / 'side'
        self.orch_.add_worktree(wt, 'side', start='two')
        self.assertFalse(self.orch_.drop_worktree(wt, 'side'))  # two isn't in the feature branch
        self.assertTrue(o.branch_exists('side', self.repo))
        self.orch_.add_worktree(wt, 'side')
        (wt / 'g.txt').write_text('changed\n')
        self.assertFalse(self.orch_.drop_worktree(wt))
        self.assertTrue(wt.exists())
        self.assertTrue(self.orch_.drop_worktree(wt, 'side', force=True))
        self.assertFalse(wt.exists() or o.branch_exists('side', self.repo))

    def test_sessions_and_checks_cannot_push(self):
        """Every push fails, to a remote or a local path; fetches and clones work."""
        env = self.orch_.env_for('A', 'a')
        bare = self.tmp / 'bare.git'
        self.git('init', '-q', '--bare', str(bare))
        self.git('remote', 'add', 'origin', 'https://example.invalid/r.git')
        self.git('remote', 'add', 'here', str(bare))
        self.git('push', '-q', 'here', 'main')  # the engine's own git commands can
        run = lambda *a: subprocess.run(['git', *a], cwd=self.repo, env=env, capture_output=True, text=True)
        for where in ('origin', 'here', 'https://example.invalid/r.git', 'ssh://git@example.invalid/r.git',
                      'git@example.invalid:r.git', str(bare), f'file://{bare}', '.', '../repo'):
            with self.subTest(where=where):
                p = run('push', where, 'main:refs/heads/pushed')
                self.assertNotEqual(p.returncode, 0)
                self.assertIn('workflow-no-push', p.stderr)
        self.assertNotEqual(run('rev-parse', '--verify', '-q', 'pushed').returncode, 0)
        self.assertEqual(run('remote', 'get-url', 'origin').stdout.strip(), 'https://example.invalid/r.git')
        self.assertEqual(run('fetch', '-q', 'here').returncode, 0)
        self.assertEqual(run('clone', '-q', str(bare), str(self.tmp / 'clone')).returncode, 0)

    def test_fresh_retry_starts_the_attempt_over(self):
        lane = self.orch_.lane_path('g')
        self.orch_.add_worktree(lane, self.lane_g)
        start = o.head(lane)
        (lane / 'work.txt').write_text('the last attempt\n')
        self.git('add', '-A', cwd=lane)
        self.git('commit', '-q', '-m', 'work', cwd=lane)
        self.orch_.steps['G'] = {'state': 'failed', 'failed_in': 'finishing', 'worktree': str(lane),
                                 'start_commit': start, 'approved': True, 'note': 'it worked', 'check_stage': 1,
                                 'escalated_checks': True, 'session': 's', 'session_model': 'claude-fable-5-2'}
        self.orch_.meta['audits'] = {'G': {'kind': 'step', 'state': 'queued', 'end': o.head(lane), 'start': start}}
        o.put_request(self.orch_.dir / 'retries', 'G', {'fresh': True})
        self.orch_.apply_requests()
        st = self.orch_.steps['G']
        self.assertEqual(st['state'], 'working')
        for k in ('approved', 'check_stage', 'escalated_checks', 'session', 'session_model'):
            self.assertNotIn(k, st)
        self.assertEqual(st['note'], 'it worked')  # the rebuilt step hears what you found
        self.assertEqual(o.head(lane), start)
        self.assertNotIn('G', self.orch_.meta['audits'])
        self.assertEqual(list((self.orch_.dir / 'retries').iterdir()), [])

    def test_weekly_reset_in_a_window(self):
        R, t = int(time.time()) + 3600, time.time()
        for when, used, week_reset in ((t, 0.97, R + 600), (t + 60, 0.01, R + 7 * 86400)):
            self.orch_.note_window({'unifiedWindows': {
                'five_hour': {'utilization': 0.5, 'resetsAt': R},
                'seven_day': {'utilization': used, 'resetsAt': week_reset}}}, when)
        w = self.orch_.meta['windows'][str(R)]
        self.assertEqual((w['week_first'][1], w['week_last'][1]), (0.01, 0.01))

    def test_a_late_reading_from_before_a_weekly_reset(self):
        """Readings arrive as turns end, so one from before the reset can come after one from after it."""
        R, t = int(time.time()) + 3600, time.time()
        old, new = R + 600, R + 7 * 86400
        for when, used, week_reset in ((t + 60, 0.01, new), (t + 90, 0.03, new), (t, 0.96, old), (t + 30, 0.98, old),
                                       (t + 120, 0.05, new)):
            self.orch_.note_window({'unifiedWindows': {
                'five_hour': {'utilization': 0.5, 'resetsAt': R},
                'seven_day': {'utilization': used, 'resetsAt': week_reset}}}, when)
        w = self.orch_.meta['windows'][str(R)]
        self.assertEqual((w['week_first'][1], w['week_last'][1], w['week_resets_at']), (0.01, 0.05, new))

    def test_extra_usage_waits_for_the_window(self):
        R = int(time.time()) + 3600
        self.orch_.no_overage({'isUsingOverage': True, 'unifiedWindows': {'five_hour': {'resetsAt': R}}})
        self.assertEqual(self.orch_.meta['paused_until'], R)
        self.assertIn('extra usage', self.events())

    def test_a_retired_audit_and_approval(self):
        """retry --fresh: a done audit of the last build makes way for the new one's; a stale approval goes."""
        lane = self.orch_.lane_path('g')
        self.orch_.add_worktree(lane, self.lane_g)
        start = o.head(lane)
        self.orch_.steps['G'] = {'state': 'failed', 'worktree': str(lane), 'start_commit': start}
        self.orch_.meta['audits'] = {'G': {'kind': 'step', 'state': 'done', 'end': start, 'start': start}}
        o.put_request(self.orch_.dir / 'approvals', 'G', {'note': 'from the last build'})
        o.put_request(self.orch_.dir / 'retries', 'G', {'fresh': True})
        self.orch_.apply_requests()
        self.assertNotIn('G', self.orch_.meta['audits'])
        self.assertEqual([j['state'] for j in self.orch_.meta['audits'].values()], ['done'])
        self.assertFalse((self.orch_.dir / 'approvals' / 'G.json').exists())


class GateTest(FakeRepo):
    """Without a time budget, a run whose only steps left wait on you ends, and the next goes on with them.
    `approve` takes only a step that waits on you."""

    STEPS = BUDGET_STEPS

    def test_gate_ends_an_unbudgeted_run(self):
        self.env['WORKFLOW_FAKE_SLEEP'] = '0'
        self.show_log_on_failure(self.gate)

    def gate(self):
        p = self.orch('approve', 'G', '--note', 'too soon')
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse((self.records / 'approvals' / 'G.json').exists())
        p = self.orch('run', timeout=60)
        self.assertEqual(p.returncode, 0)
        self.assertEqual({k: v['state'] for k, v in self.state()['steps'].items()},
                         {'A': 'merged', 'G': 'needs_you', 'F': 'merged'})
        self.assertIn('need you: G', self.events())
        self.assertGreater(self.state()['steps']['G']['waits']['you'], 0)  # F-4
        self.assertEqual(self.orch('approve', 'G', '--note', 'it worked').returncode, 0)
        time.sleep(1.5)  # time with no run going
        self.assertEqual(self.orch('run', timeout=60).returncode, 0)
        g = self.state()['steps']['G']
        self.assertEqual(g['state'], 'merged')
        self.assertGreaterEqual(g['waits']['between_runs'], 1)
        t = o.snapshot(self.records, o.load_graph(self.graph_path, self.repo), self.repo)['steps']
        t = next(s for s in t if s['id'] == 'G')['time']
        self.assertEqual(set(t['waits']), {'you', 'between_runs'} | ({'session'} & set(t['waits'])))
        self.assertLess(t['working'], t['wall'] - t['waits']['between_runs'] + 1)


CHOICE_STEPS = '''
[defaults]
checks = ["true"]
setup = []
worktree_root = "../wt"
poll_seconds = 0.2
notify = false
dashboard_port = 0
sessions = 2

[[step]]
id = "A"
lane = "a"

[[step]]
id = "P"
title = "Waits for you before it starts"
lane = "p"
needs = ["A"]
gate = "before"
notes = "Say which export format to start with."

[[step]]
id = "Q"
title = "Meets an open choice"
lane = "q"
needs = ["A"]
'''


class ChoiceTest(FakeRepo):
    """D17: a step with gate = "before" waits for your note before its session starts, and the note goes
    into its brief. A session that meets an open choice reports it: Fable, read-only at xhigh, decides it and
    the same session goes on with the answer, or leaves it to you in choices.md, and the step waits for your
    answer without holding a session."""

    STEPS = CHOICE_STEPS

    def setUp(self):
        super().setUp()
        self.env['WORKFLOW_FAKE_SLEEP'] = '0'

    def first_run(self):
        self.assertEqual(self.orch('run', timeout=90).returncode, 0)
        st = self.state()
        p = st['steps']['P']
        self.assertEqual((p['state'], p['asked']), ('needs_you', 'before'))
        self.assertFalse([c for c in self.calls() if c['step'] == 'P'])  # no session before you weigh in
        events = [json.loads(l) for l in self.events().splitlines()]
        before = next(e for e in events if e['step'] == 'P' and e['event'] == 'needs you before it starts')
        self.assertTrue(before['notify'])
        self.assertIn('export format', before['detail'])
        needs = o.snapshot(self.records, o.load_graph(self.graph_path, self.repo), self.repo)['needs_you']
        self.assertIn('before it starts', next(n for n in needs if n['key'] == 'P')['what'])
        choose = [c for c in self.calls() if c['role'] == 'choose']
        self.assertEqual([(c['step'], c['mode'], c['model'], c['effort']) for c in choose],
                         [('Q', 'plan', 'claude-fable-5-2', 'xhigh')])
        self.assertIn('Should exports be on by default?', choose[0]['prompt'])
        return st

    def second_run(self):
        self.assertEqual(self.orch('approve', 'P', '--note', 'CSV first').returncode, 0)
        self.assertEqual(self.orch('run', timeout=90).returncode, 0)
        st = self.state()
        self.assertEqual({k: v['state'] for k, v in st['steps'].items()}, {'A': 'merged', 'P': 'merged', 'Q': 'merged'})
        work = [c for c in self.calls() if c['step'] == 'P' and c['role'] == 'work']
        self.assertIn('A note from the user: CSV first', work[0]['prompt'])
        return st

    def test_fable_decides(self):
        self.show_log_on_failure(self.fable_decides)

    def fable_decides(self):
        st = self.first_run()
        self.assertEqual(st['steps']['Q']['state'], 'merged')
        c = st['meta']['choices']
        self.assertEqual([(x['id'], x['key'], x['by'], x['answer']) for x in c], [('C1', 'Q', 'claude-fable-5-2', 'Off')])
        self.assertTrue(c[0]['what'].startswith('claude-fable-5-2 decided an open choice'))
        q = [x for x in self.calls() if x['step'] == 'Q' and x['role'] == 'work']
        self.assertEqual(len(q), 2)
        self.assertEqual(q[1]['session'], q[0]['session'])  # the same session goes on
        self.assertTrue(q[1]['resume'] and q[1]['prompt'].startswith('Your open choice is decided by claude-fable-5-2'))
        choices = (self.records / 'choices.md').read_text()
        self.assertIn('<decision id="D-C1" title="Should exports be on by default?" status="proposed"', choices)
        self.assertNotIn('<open-question', choices)
        self.assertIn('claude-fable-5-2 decided its open choice', self.events())
        self.second_run()

    def test_left_to_you(self):
        self.show_log_on_failure(self.left_to_you)

    def left_to_you(self):
        (self.fake / 'choice-open').write_text('')
        st = self.first_run()
        q = st['steps']['Q']
        self.assertEqual((q['state'], q['asked'], q['waiting_choice']), ('needs_you', 'choice', 'C1'))
        choices = (self.records / 'choices.md').read_text()
        self.assertIn('<open-question id="Q-C1" title="Should exports be on by default?" status="open">', choices)
        self.assertIn('<option id="o2">**Off**: users must find the setting</option>', choices)
        self.assertIn('whether users expect exports at once', choices)
        needs = o.snapshot(self.records, o.load_graph(self.graph_path, self.repo), self.repo)['needs_you']
        self.assertIn('choices.md', next(n for n in needs if n['key'] == 'Q')['what'])
        p = self.orch('approve', 'Q')
        self.assertNotEqual(p.returncode, 0)  # an open choice needs your answer
        self.assertIn('pass your answer with --note', (self.tmp / 'orch.log').read_text())
        self.assertEqual(self.orch('approve', 'Q', '--note', 'On, for now').returncode, 0)
        st = self.second_run()
        c = st['meta']['choices'][0]
        self.assertEqual((c['by'], c['answer']), ('you', 'On, for now'))
        q = [x for x in self.calls() if x['step'] == 'Q' and x['role'] == 'work']
        self.assertEqual(q[-1]['session'], q[0]['session'])
        self.assertIn('The answer: On, for now', q[-1]['prompt'])
        self.assertTrue(q[-1]['prompt'].startswith('Your open choice is decided by the user'))
        self.assertIn('<decision id="D-C1" title="Should exports be on by default?" status="locked"', 
                      (self.records / 'choices.md').read_text())
        self.assertIn('from="Q-C1"', (self.records / 'choices.md').read_text())
        self.assertGreater(st['steps']['Q']['waits']['you'], 0)


class ChecksAndEjectTest(FakeRepo):
    """`checks` runs the round's setup and each distinct check once on the base, in a worktree it removes after;
    `eject` copies the engine into the repo, and the skill's engine then hands every command to that copy."""

    STEPS = CHOICE_STEPS

    def test_checks_and_eject(self):
        self.show_log_on_failure(self.checks_and_eject)

    def checks_and_eject(self):
        graph = self.graph_path.read_text()
        self.graph_path.write_text(graph.replace('checks = ["true"]', 'checks = ["true"]\nsetup = ["echo set up"]', 1)
                                   .replace('setup = []\n', '', 1)
                                   .replace('id = "Q"\n', 'id = "Q"\nchecks = ["true", "no-such-command-here"]\n', 1))
        before = subprocess.run(['git', 'worktree', 'list'], cwd=self.repo, capture_output=True, text=True).stdout
        self.assertEqual(self.orch('checks').returncode, 0)
        out = (self.tmp / 'orch.log').read_text()
        self.assertRegex(out, r'ok .* echo set up  \[setup\]')
        self.assertRegex(out, r'ok .* true  \[A, P, Q\]')
        self.assertRegex(out, r'cannot run .* no-such-command-here  \[Q\]')
        self.assertIn('1 of 2 check(s) pass', out)
        # A and P have only `true`, which passes before they are built; Q has a check that fails there
        self.assertRegex(out, r'Every check of 2 step\(s\) already passes on \S+: A, P\.')
        after =subprocess.run(['git', 'worktree', 'list'], cwd=self.repo, capture_output=True, text=True).stdout
        self.assertEqual(after, before)  # the throwaway worktree is gone
        self.assertFalse(self.records.exists() and list(self.records.glob('runs/*')))

        self.assertEqual(self.orch('eject').returncode, 0)
        engine = self.repo / 'tools' / 'workflow' / 'engine'
        self.assertTrue((engine / 'workflow.py').is_file() and (engine / 'prompts' / 'choose.md').is_file())
        self.assertNotEqual(self.orch('eject').returncode, 0)  # not twice without --force
        (engine / 'workflow.py').write_text((engine / 'workflow.py').read_text().replace(
            "    args = ap.parse_args(argv)\n", "    args = ap.parse_args(argv)\n    print('(patched)')\n"))
        p = subprocess.run([sys.executable, str(SCRIPTS / 'workflow.py'), '--repo', str(self.repo), '--round',
                            self.ROUND, 'rounds'], env=self.env, capture_output=True, text=True)
        self.assertIn("Running this repo's own engine", p.stderr)
        self.assertIn('(patched)', p.stdout)
        p = subprocess.run([sys.executable, str(SCRIPTS / 'workflow.py'), '--repo', str(self.repo), '--round',
                            self.ROUND, 'rounds'], env={**self.env, 'WORKFLOW_SKILL_ENGINE': '1'},
                           capture_output=True, text=True)
        self.assertNotIn('(patched)', p.stdout)


CREDITS_STEPS = '''
[defaults]
checks = ["true"]
setup = []
worktree_root = "../wt"
poll_seconds = 0.2
notify = false
dashboard_port = 0
sessions = 2
codex_retry_minutes = 0.03
codex_credits_retry_minutes = 0.05

[[step]]
id = "A"
lane = "a"

[[step]]
id = "F"
lane = "f"
needs = ["A"]
'''


class CreditsTest(FakeRepo):
    """D12, F-3: Codex out of credits. One notice; a quiet try every codex_credits_retry_minutes, not
    counted as a call; once the steps are over, one question: keep the audits waiting, have Claude audit them
    read-only, or leave them. Without a time budget the run ends on the question, and the next does what you
    chose. Credits coming back lets the audits go on."""

    STEPS = CREDITS_STEPS

    def setUp(self):
        super().setUp()
        (self.fake / 'codex-no-credits').write_text('')
        self.env['WORKFLOW_FAKE_SLEEP'] = '0'  # F's first work turn sleeps this long

    def asked(self):
        p = self.orch('audits', 'claude')
        self.assertNotEqual(p.returncode, 0)  # nothing to choose before Codex is out of credits
        self.assertIn('not out of credits', (self.tmp / 'orch.log').read_text())
        self.assertEqual(self.orch('run', timeout=90).returncode, 0)
        st = self.state()
        meta = st['meta']
        self.assertEqual({k: v['state'] for k, v in st['steps'].items()}, {'A': 'merged', 'F': 'merged'})
        self.assertEqual(self.events().count('Codex is out of credits'), 1)
        self.assertIn('codex_credits', meta)
        self.assertTrue(meta['codex_choice']['asked'])
        self.assertEqual({k: j['state'] for k, j in meta['audits'].items()}, {'A': 'queued', 'F': 'queued'})
        self.assertEqual((meta['usage']['codex']['calls'], meta['usage']['codex']['failed']), (1, 1))
        quiet = [e for e in self.ledger() if e['kind'] == 'codex' and e.get('quiet_try')]
        self.assertEqual(len([e for e in self.ledger() if e['kind'] == 'codex']), 1 + len(quiet))
        self.assertTrue(all(e['outcome'] == 'credits' for e in self.ledger() if e['kind'] == 'codex'))
        self.assertIn('asked what to do with the audits', meta['runs'][-1]['why'])
        needs = o.snapshot(self.records, o.load_graph(self.graph_path, self.repo), self.repo)['needs_you']
        self.assertEqual([n['key'] for n in needs], ['audits'])
        self.assertIn('--round fake audits claude', needs[0]['command'])
        return len(self.calls('codex.jsonl'))

    def test_claude_audits_in_codex_s_place(self):
        self.show_log_on_failure(self.claude_audits)

    def claude_audits(self):
        codex_calls = self.asked()
        (self.fake / 'claude-audit-writes').write_text('')
        self.assertEqual(self.orch('audits', 'claude').returncode, 0)
        self.assertEqual(self.orch('run', timeout=90).returncode, 0)
        meta = self.state()['meta']
        self.assertEqual({k: j['state'] for k, j in meta['audits'].items()}, {'A': 'done', 'F': 'done'})
        self.assertEqual({j['audit']['auditor'] for j in meta['audits'].values()}, {'Claude'})
        self.assertEqual(len(self.calls('codex.jsonl')), codex_calls)  # Codex isn't called again
        audits = [c for c in self.calls() if c['role'] == 'audit']
        self.assertEqual(sorted(c['step'] for c in audits), ['A', 'F'])
        self.assertEqual({(c['mode'], c['model'], c['effort']) for c in audits}, {('plan', 'claude-opus-5-5', 'high')})
        triage = [c for c in self.calls() if c['role'] == 'triage']
        self.assertTrue(triage and all(c['prompt'].startswith('You triage the Claude audit') for c in triage))
        self.assertEqual(len(list(self.records.glob('runs/audit-*/claude-audit-*-report.md'))), 2)
        self.assertIn('they were undone', self.events())
        self.assertNotIn('stray.txt', sh('git', 'ls-tree', '-r', '--name-only', 'workflow/fake', cwd=self.repo))
        self.assertEqual({e['role'] for e in self.ledger() if e['kind'] == 'claude' and e['key'].startswith('audit-')},
                         {'audit', 'triage'})
        self.assertEqual(meta['runs'][-1]['why'], 'finished')

    def test_audits_left_unaudited(self):
        self.show_log_on_failure(self.left)

    def left(self):
        self.asked()
        self.assertEqual(self.orch('audits', 'leave').returncode, 0)
        self.assertEqual(self.orch('run', timeout=90).returncode, 0)
        meta = self.state()['meta']
        self.assertEqual({k: j['state'] for k, j in meta['audits'].items()}, {'A': 'left', 'F': 'left'})
        self.assertIn('left unaudited: A, F', self.events())
        self.assertFalse(list((self.tmp / 'wt' / 'fake' / 'audits').glob('*')) if (self.tmp / 'wt' / 'fake' / 'audits').exists() else [])
        self.assertNotIn('fake/audit/', sh('git', 'branch', '--list', cwd=self.repo))
        self.assertEqual(meta['runs'][-1]['why'], 'finished')

    def test_claude_waits_for_the_steps(self):
        """You may answer before you're asked; Claude still audits only once every step is over (D12)."""
        self.env['WORKFLOW_FAKE_SLEEP'] = '4'
        self.show_log_on_failure(self.early)

    def early(self):
        p = self.orch('run', '--for', '2m', wait=False)
        self.wait_for('Codex out of credits', lambda: 'codex_credits' in self.state()['meta'], proc=p)
        self.assertNotEqual(self.state()['steps']['F']['state'], 'merged')
        self.assertEqual(self.orch('audits', 'claude').returncode, 0)
        p.wait(90)
        self.assertEqual(p.returncode, 0)
        st = self.state()
        self.assertEqual({k: j['state'] for k, j in st['meta']['audits'].items()}, {'A': 'done', 'F': 'done'})
        audits = [c['t'] for c in self.calls() if c['role'] == 'audit']
        self.assertEqual(len(audits), 2)
        self.assertGreater(min(audits), st['steps']['F']['finished_at'])

    def test_credits_come_back(self):
        self.show_log_on_failure(self.come_back)

    def come_back(self):
        p = self.orch('run', '--for', '2m', wait=False)
        self.wait_for('a quiet try that fails', lambda: any(e.get('quiet_try') for e in self.ledger()), proc=p)
        self.wait_for('the question', lambda: self.state()['meta']['codex_choice'].get('asked'), proc=p)
        (self.fake / 'codex-no-credits').unlink()
        p.wait(90)
        self.assertEqual(p.returncode, 0)
        meta = self.state()['meta']
        self.assertIn('Codex has credits again', self.events())
        self.assertNotIn('codex_credits', meta)
        self.assertNotIn('codex_choice', meta)
        self.assertEqual({k: j['state'] for k, j in meta['audits'].items()}, {'A': 'done', 'F': 'done'})
        ok = [e for e in self.ledger() if e['kind'] == 'codex' and e['outcome'] == 'ok']
        self.assertEqual(len(ok), 2)
        self.assertEqual((meta['usage']['codex']['calls'], meta['usage']['codex']['failed']), (3, 1))
        self.assertEqual(meta['runs'][-1]['why'], 'finished')


class GoalTest(FakeRepo):
    """D14: a spend goal allows extra usage, tracks the run's spending against the pace that reaches it, and
    adds a session at most every 10 minutes while behind with work waiting, up to the cap."""

    STEPS = BUDGET_STEPS

    def test_the_options(self):
        for args, says in [(['--spend-goal', '0'], 'must be more than 0'),
                           (['--spend-goal', '50'], 'needs --by'),
                           (['--by', '17:00'], 'go with --spend-goal'),
                           (['--spend-goal', '50', '--by', 'soon'], 'not a time'),
                           (['--spend-goal', '50', '--by', '2h', '--sessions', '4', '--max-sessions', '3'],
                            'below the sessions')]:
            with self.subTest(args):
                self.assertNotEqual(self.orch('run', *args, '--dry-run').returncode, 0)
                self.assertIn(says, (self.tmp / 'orch.log').read_text().rsplit('$ ', 1)[1])
        self.assertEqual(self.orch('run', '--spend-goal', '50', '--for', '3h', '--dry-run').returncode, 0)
        self.assertIn('Spend goal: $50.00 at API prices by', (self.tmp / 'orch.log').read_text())
        self.assertIn('up to 10', (self.tmp / 'orch.log').read_text())

    def test_pace(self):
        orch = o.Orchestrator(self.repo, self.graph_path)
        now = time.time()
        orch.sessions = 1
        orch.goal = {'usd': 90.0, 'by': now + 2400, 'max_sessions': 3}  # an hour in all, 20 minutes gone
        orch.meta['run'] = {'pid': os.getpid(), 'started': now - 1200, 'spent': 5.0}

        async def go():
            orch.slots = o.Slots(1)
            await orch.slots.acquire((0,))  # the one session is busy
            orch.pace_goal()  # behind, but no work waits for a session
            self.assertEqual((orch.sessions, orch.meta['run']['pace']['state']), (1, 'behind'))
            waiter = asyncio.create_task(orch.slots.acquire((1,)))
            await asyncio.sleep(0.01)
            orch.pace_goal()  # $5 against $30 by now, with work waiting: one more session
            await asyncio.sleep(0.01)
            self.assertTrue(waiter.done())
            self.assertEqual(orch.sessions, 2)
            again = asyncio.create_task(orch.slots.acquire((1,)))
            await asyncio.sleep(0.01)
            orch.pace_goal()  # not 10 minutes since
            self.assertEqual(orch.sessions, 2)
            orch.goal['added_at'] = time.time() - 601
            orch.pace_goal()
            await asyncio.sleep(0.01)
            self.assertTrue(again.done())
            self.assertEqual(orch.sessions, 3)
            more = asyncio.create_task(orch.slots.acquire((1,)))
            await asyncio.sleep(0.01)
            orch.goal['added_at'] = time.time() - 601
            orch.pace_goal()  # at the cap
            self.assertEqual(orch.sessions, 3)
            more.cancel()
            orch.meta['run']['spent'] = 40.0
            orch.pace_goal()
            self.assertEqual(orch.meta['run']['pace']['state'], 'ahead')
            orch.meta['run']['spent'] = 95.0
            orch.pace_goal()
            self.assertEqual(orch.meta['run']['pace']['state'], 'reached')

        asyncio.run(go())
        self.assertIn('one more session, 2 at once', self.events())
        self.assertIn('3 at once, the most it may add', self.events())
        self.assertIn('the spend goal is reached', self.events())

    def test_extra_usage_goes_on(self):
        """With a goal, turns that go on to extra usage don't pause the sessions: what they cost is the run's
        spending, as extra usage, and its window says the run spent on purpose."""
        self.env.update(WORKFLOW_FAKE_OVERAGE='1', WORKFLOW_FAKE_SLEEP='0')
        self.show_log_on_failure(self.extra)

    def extra(self):
        self.assertEqual(self.orch('run', '--spend-goal', '5', '--by', '1h', timeout=90).returncode, 0)
        meta = self.state()['meta']
        self.assertNotIn('went on to extra usage', self.events())
        self.assertNotIn('paused_until', meta)
        run = meta['runs'][-1]
        self.assertGreater(run['spent'], 0)
        self.assertEqual(run['extra'], run['spent'])
        self.assertEqual(run['goal']['usd'], 5.0)
        self.assertIn(f'spent ${run["spent"]:.2f} at API prices against the $5.00 goal, ${run["extra"]:.2f} of it '
                      'as extra usage', self.events())
        self.assertEqual({e['billing'] for e in self.ledger() if e['kind'] == 'claude'}, {'extra'})
        self.assertEqual({w.get('spending') for w in meta['windows'].values()}, {'a spend goal'})
        self.assertEqual({w['others']['used'] for w in meta['windows'].values()}, {0.01})


ROUND_STEPS = """
[defaults]
plan = "docs/round-two.md"
design = "main.md"
protected = ["packages/contracts"]
worktree_root = "../wt"
notify = false

[[step]]
id = "M5"
lane = "contracts"
kind = "milestone"

[[step]]
id = "Q5"
lane = "shell"
needs = ["M5"]
"""


class PortsTest(FakeRepo):
    """A round's ports and page are worked out from its repo and its name, so two repos' rounds of the same name
    differ; a run whose usual ports another repo's running round holds moves to a free block, and says so."""

    STEPS = """
[defaults]
checks = ["true"]
worktree_root = "../wt"
poll_seconds = 0.2
notify = false

[[step]]
id = "A"
lane = "a"
"""

    def test_a_run_in_another_repo_on_its_ports_moves_it(self):
        self.show_log_on_failure(self.ports)

    def ports(self):
        g = o.load_graph(self.graph_path, self.repo)
        self.assertNotEqual(g.key, o.load_graph(self.graph_path, self.tmp / 'elsewhere').key)
        self.assertEqual(o.dashboard_port(g), o.dashboard_port(o.load_graph(self.graph_path, self.repo)))
        usual = g.port_span()
        running = self.tmp / 'running'
        running.mkdir()
        note = lambda name, pid: (running / f'{name}.json').write_text(json.dumps(
            {'key': f'/{name}|fake', 'repo': f'/{name}', 'round': 'fake', 'pid': pid, 'ports': list(usual)}))
        note('elsewhere', os.getpid())  # this test's process stands in for a run in another repo
        note('gone', 999999)            # a run that was killed
        self.assertEqual(self.orch('run').returncode, 0)
        self.assertEqual(self.state()['steps']['A']['state'], 'merged')
        ports = self.state()['meta']['run']['ports']
        self.assertTrue(ports[1] <= usual[0] or usual[1] <= ports[0], (ports, usual))
        self.assertIn('its usual ones overlap those of fake (in /elsewhere)', self.events())
        self.assertEqual(sorted(p.name for p in running.iterdir()), ['elsewhere.json'])  # its own note went at the end


class RoundTests(FakeRepo):
    """Rounds and settings: each round's records, branches and ports apart; the repo's config.toml under
    each round's graph; the old harness's names still read; warnings for what costs more or picks wrong tests;
    and settings that would loosen what a session may do refused."""

    STEPS = ROUND_STEPS

    def setUp(self):
        super().setUp()
        self.config = self.repo / 'tools' / 'workflow' / 'config.toml'
        self.config.write_text('checks = ["true"]\nproject = "the test app"\n')

    def add_round(self, name, text=ROUND_STEPS):
        path = self.repo / 'tools' / 'workflow' / name / 'graph.toml'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_a_round_reads_its_own_plan_and_protects_what_it_names(self):
        orch = o.Orchestrator(self.repo, self.graph_path)
        s = orch.graph.steps['Q5']
        prompt = orch.template('step.md', **orch.step_vals(s, self.repo), note='')
        self.assertIn('of the test app, in the lane "shell"', prompt)
        self.assertIn('- docs/round-two.md, step Q5: what to build', prompt)
        self.assertIn("don't edit main.md or docs/round-two.md", prompt)
        self.assertIn("don't change packages/contracts unless this is one of M5 (the foundation and the meeting "
                      'steps)', prompt)
        self.assertIn('Write docs/steps/Q5.md', prompt)
        self.assertNotIn('${', prompt)
        self.assertIn('Its entry in docs/round-two.md', orch.task_context(s))
        self.assertIn('docs/round-two.md', orch.step_work(s, {'worktree': str(self.repo)}).context['plan'])
        merge = orch.template('merge.md', worktree='w', what='x', steps='M5', extra='', files='', checks='')
        self.assertIn('Where something in packages/contracts conflicts', merge)

    def test_without_a_plan_it_is_the_round_s_plan_md(self):
        self.graph_path.write_text(ROUND_STEPS.replace('plan = "docs/round-two.md"\n', '')
                                   .replace('protected = ["packages/contracts"]\n', ''))
        orch = o.Orchestrator(self.repo, self.graph_path)
        prompt = orch.template('step.md', **orch.step_vals(orch.graph.steps['Q5'], self.repo), note='')
        self.assertIn('- tools/workflow/fake/plan.md, step Q5:', prompt)
        self.assertIn("don't edit main.md or tools/workflow/fake/plan.md;", prompt)
        self.assertNotIn('packages/contracts', prompt)

    def test_rounds_keep_their_records_branches_and_ports_apart(self):
        two = o.Orchestrator(self.repo, self.add_round('two'))
        one = o.Orchestrator(self.repo, self.graph_path)
        self.assertEqual((one.round, two.round), ('fake', 'two'))
        self.assertEqual(two.dir, self.repo / '.workflow' / 'two')
        self.assertEqual((one.branch, two.branch), ('workflow/fake', 'workflow/two'))
        self.assertEqual(two.lane_branch('shell'), 'two/lane/shell')
        self.assertEqual(two.step_ref('Q5'), 'refs/workflow/two/steps/Q5')
        self.assertEqual(two.feature, (self.tmp / 'wt' / 'two' / 'feature').resolve())
        # ports are worked out from the repo and the round: two rounds' usual blocks may meet (1 in 8), which
        # a run handles by moving (PortsTest), so what is fixed is that they are worked out apart
        self.assertNotEqual(one.graph.key, two.graph.key)
        self.assertEqual(o.dashboard_port(one.graph), o.dashboard_port(o.load_graph(self.graph_path, self.repo)))
        two.save()
        self.assertTrue((self.repo / '.workflow' / 'two' / 'state.json').exists())
        self.assertFalse((self.repo / '.workflow' / 'fake' / 'state.json').exists())
        # a live run of another round on overlapping ports stops this one starting
        clash = o.Orchestrator(self.repo, self.add_round('three', ROUND_STEPS.replace(
            '[defaults]\n', f'[defaults]\nport_base = {two.graph.port_span()[0] + 100}\n')))
        two.meta['run'] = {'state': 'running', 'pid': os.getpid(), 'ports': list(two.graph.port_span())}
        two.save()
        self.assertEqual(clash.port_clash(), ('two', list(two.graph.port_span())))
        self.assertIsNone(one.port_clash() if one.graph.port_span()[1] <= two.graph.port_span()[0] or
                          two.graph.port_span()[1] <= one.graph.port_span()[0] else None)

    def test_settings_layer_and_old_names_are_read(self):
        self.config.write_text('checks = ["true"]\nsessions = 3\nmodel = "claude-opus-5-5"\nmain_branch = "trunk"\n'
                               'state_dir = ".orchestrator"\n')
        g = o.load_graph(self.add_round('two', ROUND_STEPS.replace(
            '[defaults]\n', '[defaults]\nsessions = 4\nintegration_branch = "qol-integration"\nsesions = 2\n')),
            self.repo)
        self.assertEqual(g.defaults['sessions'], 4)  # the round's own value beats the repo's
        self.assertEqual(g.defaults['base'], 'trunk')
        self.assertEqual(g.defaults['branch'], 'qol-integration')
        self.assertEqual(g.defaults['checks'], ['true'])
        self.assertEqual(g.warnings, ['unknown setting sesions (a typo?)'])

    def test_round_names(self):
        self.assertEqual(o.round_name_for(Path('tools/workflow/qol/graph.toml'), {}), 'qol')
        self.assertEqual(o.round_name_for(Path('steps-qol.toml'), {}), 'steps-qol')
        self.assertEqual(o.round_name_for(Path('x/graph.toml'), {'defaults': {'round': 'named'}}), 'named')
        self.add_round('two')
        self.assertEqual(sorted(o.find_rounds(self.repo)), ['fake', 'two'])

    def test_a_command_names_the_round(self):
        orch = o.Orchestrator(self.repo, self.graph_path)
        cmd = orch.command('approve', 'Q5', '--note', 'it worked')
        self.assertTrue(cmd.startswith('python3 ' + str(SCRIPTS / 'workflow.py')), cmd)
        self.assertIn(f'--repo {self.repo.resolve()} --round fake approve Q5 --note \'it worked\'', cmd)
        elsewhere = self.tmp / 'other.toml'
        elsewhere.write_text(ROUND_STEPS)
        cmd = o.command_line(self.repo, o.load_graph(elsewhere, self.repo), 'status')
        self.assertIn(f'--graph {elsewhere.resolve()}', cmd)

    def test_the_cli_picks_a_round(self):
        run = lambda *a: subprocess.run([sys.executable, str(SCRIPTS / 'workflow.py'), *a], cwd=self.repo,
                                        env=self.env, capture_output=True, text=True)
        p = run('graph')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('Round fake: 2 steps in 2 lanes', p.stdout)
        self.assertIn('Codex audits on gpt-6.2-astra, one tier below the strongest, gpt-6.3-astra', p.stdout)
        self.add_round('two')
        p = run('run', '--dry-run')
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('say which with --round', p.stderr)
        p = run('--round', 'two', 'run', '--dry-run')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('the feature branch is workflow/two', p.stdout)
        p = run('rounds')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('two', p.stdout)
        self.assertIn('0/2 steps done', p.stdout)
        p = run('--round', 'nope', 'status')
        self.assertIn('no round nope', p.stderr)

    def test_fable_costs_a_warning(self):
        g = o.load_graph(self.graph_path, self.repo)
        self.assertIsNone(g.fable_warning())
        w = g.fable_warning('claude-fable-5-2')
        self.assertIn('claude-fable-5-2 builds every step: about 1.6x what Opus costs', w)
        g = o.load_graph(self.add_round('two', ROUND_STEPS + 'model = "claude-fable-5-2"\n'), self.repo)
        self.assertIn('1 step(s) (Q5)', g.fable_warning())
        self.assertEqual(g.fable_steps(), ['Q5'])
        p = subprocess.run([sys.executable, str(SCRIPTS / 'workflow.py'), '--round', 'fake', 'run', '--dry-run',
                            '--model', 'claude-fable-5-2'], cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertIn('Warning: claude-fable-5-2 builds every step', p.stdout)

    def test_test_ids_that_pick_too_much_warn(self):
        g = graph("""
            [[step]]
            id = "Q1"
            lane = "a"
            checks = ['pnpm e2e --grep "Q1"']
            [[step]]
            id = "Q10"
            lane = "b"
            checks = ['pnpm e2e --grep "Q10:"']
            [[step]]
            id = "Q2"
            lane = "c"
            checks = ['pnpm e2e --grep "Q2:"']
        """)
        self.assertEqual(len(g.warnings), 1)
        self.assertIn("Q1's check", g.warnings[0])
        self.assertIn('Q10', g.warnings[0])

    def test_codex_models_are_worked_out_from_its_list(self):
        models = FIXTURES / 'codex_models.json'
        self.assertEqual(o.resolve_codex('strongest', 'ultra', models)[:2], ('gpt-6.3-astra', 'ultra'))
        self.assertEqual(o.resolve_codex('below', 'ultra', models)[:2], ('gpt-6.2-astra', 'ultra'))
        model, effort, why = o.resolve_codex('gpt-6-luna', 'ultra', models)
        self.assertEqual((model, effort), ('gpt-6-luna', 'max'))
        self.assertIn("doesn't support ultra", why)
        self.assertEqual(o.resolve_codex('gpt-9-new', 'ultra', models)[:2], ('gpt-9-new', 'ultra'))
        with self.assertRaisesRegex(o.GraphError, 'could not be read'):
            o.resolve_codex('below', 'ultra', self.tmp / 'missing.json')

    def test_the_sessions_get_a_clean_environment(self):
        src = {'HOME': '/h', 'PATH': '/bin', 'ANTHROPIC_API_KEY': 'k', 'CLAUDECODE': '1',
               'CLAUDE_CODE_ENTRYPOINT': 'cli', 'AWS_PROFILE': 'p', 'SECRET_TOKEN': 's', 'MY_TOOL': 't',
               'LC_ALL': 'C', 'WORKFLOW_FAKE_STATE': '/f'}
        env = o.clean_env(src, ['MY_TOOL'])
        self.assertEqual(sorted(env), ['GIT_TERMINAL_PROMPT', 'HOME', 'LC_ALL', 'MY_TOOL', 'PATH',
                                       'WORKFLOW_FAKE_STATE'])
        self.assertIn('ANTHROPIC_API_KEY', o.clean_env(src, (), api_billing=True))
        self.assertNotIn('CLAUDECODE', o.clean_env(src, (), api_billing=True))
        orch = o.Orchestrator(self.repo, self.add_round('two', ROUND_STEPS.replace(
            '[defaults]\n', '[defaults]\nlane_env = { APP_PORT = "{port}", APP_DATA = "{lane_dir}/data" }\n')))
        env = orch.env_for('Q5', 'shell')
        port = orch.port_for('shell')
        self.assertEqual(env['APP_PORT'], str(port))
        self.assertEqual(env['APP_DATA'], f'{orch.dir / "lanes" / "shell"}/data')
        self.assertEqual((env['WORKFLOW_ROUND'], env['WORKFLOW_STEP'], env['WORKFLOW_PORT_BASE']),
                         ('two', 'Q5', str(port)))
        self.assertIn('APP_PORT', orch.lane_env_text('Q5', 'shell'))


@unittest.skipUnless(HAS_ROUNDS, NO_ROUNDS)
class RecordsTest(unittest.TestCase):
    """The plan's §1.2, from the two real rounds' records (tests/fixtures/records, made by
    make_record_fixtures.py: the figures without the text). The ledger rebuilt from them, and the review's
    table of rounds, must give the same totals, and the token audit must flag the old pages' overstated
    Claude cost."""

    ROUNDS = {  # round: steps, runs, Claude $, its extra usage $, Codex calls, ok, tokens, Codex $ at list price
        'first': (30, 6, 536.42, 214.84, 106, 62, 119_848_222, 35.88, 677.72),
        'qol': (17, 1, 370.76, 14.54, 153, 31, 69_329_623, 19.59, 479.83),
    }

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='workflow-test-'))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = self.tmp / 'repo'
        self.repo.mkdir()
        subprocess.run(['git', 'init', '-q', '-b', 'main'], cwd=self.repo, check=True)
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'init'],
                       cwd=self.repo, check=True)
        for name in self.ROUNDS:
            (self.repo / 'tools' / 'workflow' / name).mkdir(parents=True)
            shutil.copy(FIXTURES / 'desktop' / f'{name}.toml', self.repo / 'tools' / 'workflow' / name / 'graph.toml')
            shutil.copytree(FIXTURES / 'records' / name, self.repo / '.workflow' / name)

    def test_the_two_rounds(self):
        import report
        for name, (steps, runs, cost, extra, calls, ok, toks, codex_cost, page) in self.ROUNDS.items():
            with self.subTest(name):
                g = o.load_graph(self.repo / 'tools' / 'workflow' / name / 'graph.toml', self.repo)
                records = self.repo / '.workflow' / name
                entries = o.rebuild_ledger(records, g.steps, home=FIXTURES / 'records' / 'codex-home')
                (records / 'usage.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in entries))
                r = report.round_summary(self.repo, name, g)
                self.assertEqual((r['steps'], r['done'], r['runs']), (steps, steps, runs))
                self.assertEqual((r['claude_cost'], r['billing'].get('extra')), (cost, extra))
                self.assertEqual((r['codex_calls'], r['codex_ok'], r['codex_tokens'], r['codex_cost']),
                                 (calls, ok, toks, codex_cost))
                orch = o.Orchestrator(self.repo, g)
                checks = report.token_audit(orch)['checks']
                self.assertFalse(checks[0]['ok'])
                self.assertIn(f'${page:,.2f}', checks[0]['text'])  # the page counted resumed turns again (F-1)
                self.assertIn(f'${cost:,.2f}', checks[0]['text'])
                self.assertTrue(any(c['ok'] and 'gpt-6.2-sol' in c['text'] for c in checks))
                self.assertTrue(report.write_report(orch).exists())  # the old records' audits had no kind
                self.assertEqual(len(o.snapshot(records, g, self.repo)['steps']), steps)
        table = report.rounds_table(self.repo)
        self.assertEqual([t['round'] for t in table], ['first', 'qol'])


class TurnsTest(unittest.TestCase):
    """Each Claude turn's cost and billing, from the transcript as Claude Code writes it: a rate-limit event comes
    just after the message whose request it answers; a file may hold several turns; a turn may be cut off before
    its result, and its session's later total says what it spent."""

    INIT = {'type': 'system', 'subtype': 'init', 'session_id': 's1', 'model': 'claude-opus-5-5', 'apiKeySource': 'none'}

    @staticmethod
    def msg(mid, millions):  # a message whose cache reads cost $0.20 a million on Opus
        return {'type': 'assistant', 'message': {'id': mid, 'model': 'claude-opus-5-5', 'usage': {
            'input_tokens': 0, 'output_tokens': 0, 'cache_read_input_tokens': int(millions * 1_000_000)}}}

    @staticmethod
    def event(over):
        return {'type': 'rate_limit_event', 'rate_limit_info': {'isUsingOverage': over}}

    @staticmethod
    def result(total, own):
        return {'type': 'result', 'subtype': 'success', 'session_id': 's1', 'total_cost_usd': total,
                'usage': {'input_tokens': 0, 'output_tokens': 0},
                'model_usage_since_last_result': {'claude-opus-5-5': {'costUSD': own}}}

    def book(self, *rows, totals=None, cut_offs=None):
        lines = []
        totals, cut_offs = {} if totals is None else totals, {} if cut_offs is None else cut_offs
        for turn in o.read_turns(json.dumps(r) for r in rows):
            lines += o.book_turn(turn, totals, cut_offs, None, False, {'key': 'K', 'at': 1.0})
        return lines

    def billed(self, lines):
        out = {}
        for x in lines:
            out[x['billing']] = round(out.get(x['billing'], 0) + x['cost'], 4)
        return out

    def test_an_event_tells_how_the_message_before_it_ran(self):
        lines = self.book(self.INIT, self.msg('m1', 1), self.event(True), self.msg('m2', 3), self.result(0.8, 0.8))
        self.assertEqual(self.billed(lines), {'extra': 0.8})

    def test_a_turn_that_went_on_to_extra_usage_partway_is_split(self):
        lines = self.book(self.INIT, self.msg('m1', 1), self.event(False), self.msg('m2', 3), self.event(True),
                          self.result(0.8, 0.8))
        self.assertEqual(self.billed(lines), {'plan': 0.2, 'extra': 0.6})

    def test_each_turn_of_a_file_has_its_own_billing(self):
        """The qol round's Q19: a long turn on the plan, then a short one after the account went over."""
        lines = self.book(self.INIT, self.event(False), self.result(1.0, 1.0),
                          self.INIT, self.event(True), self.result(1.3, 0.3))
        self.assertEqual([(x['billing'], x['cost']) for x in lines], [('plan', 1.0), ('extra', 0.3)])

    def test_a_turn_on_an_api_key(self):
        lines = self.book(dict(self.INIT, apiKeySource='ANTHROPIC_API_KEY'), self.event(True), self.result(0.4, 0.4))
        self.assertEqual(self.billed(lines), {'api': 0.4})

    def test_a_cut_off_turn_is_estimated_then_set_right_by_its_session(self):
        totals, cut_offs = {}, {}
        cut = self.book(self.INIT, self.msg('m1', 1), self.event(True), self.msg('m2', 1),
                        totals=totals, cut_offs=cut_offs)
        self.assertEqual([(x['billing'], x['cost'], x.get('estimated')) for x in cut], [('extra', 0.4, True)])
        # resumed in a new process: its own turn is $0.50, and the session's total says the cut-off one was $0.50
        later = []
        for turn in o.read_turns(json.dumps(r) for r in (self.INIT, self.result(1.0, 0.5))):
            later += o.book_turn(turn, totals, cut_offs, None, True, {'key': 'K', 'at': 2.0, 'file': 'b.jsonl'})
        fix = [x for x in later if x.get('cut_off')]
        self.assertEqual([(x['billing'], round(x['cost'], 4), x['to']['at']) for x in fix], [('extra', 0.1, 1.0)])
        self.assertEqual(round(sum(x['cost'] for x in cut + later), 4), 1.0)
        self.assertEqual(cut_offs['s1'], [])

    def test_a_cut_off_turn_never_resumed_keeps_its_estimate(self):
        lines = self.book(self.INIT, self.msg('m1', 2))
        self.assertEqual([(x['billing'], x['cost'], x.get('estimated')) for x in lines], [('plan', 0.4, True)])

    def test_a_message_sent_in_blocks_counts_once(self):
        lines = self.book(self.INIT, self.msg('m1', 1), self.msg('m1', 1), self.msg('m1', 2))
        self.assertEqual(self.billed(lines), {'plan': 0.4})


class StraysTest(FakeRepo):
    """A run stopped or killed in a Claude call leaves a transcript with no result: the next run books it."""

    STEPS = CHOICE_STEPS

    def test_the_next_run_books_a_turn_the_last_one_left(self):
        orch = o.Orchestrator(self.repo, self.graph_path)
        orch.load_state()
        orch.meta['booking_files_since'] = time.time() - 60
        d = orch.dir / 'runs' / 'P'
        d.mkdir(parents=True)
        rows = [TurnsTest.INIT, TurnsTest.msg('m1', 1), TurnsTest.event(True)]
        (d / 'claude-1217-010203-4-work.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
        orch.book_strays()
        lines = o.read_ledger(orch.dir / 'usage.jsonl')
        self.assertEqual([(x['key'], x['step'], x['role'], x['billing'], x['cost'], x.get('estimated'), x['file'])
                          for x in lines], [('P', 'P', 'work', 'extra', 0.2, True, 'runs/P/claude-1217-010203-4-work.jsonl')])
        self.assertEqual([c['key'] for c in orch.meta['cut_offs']['s1']], ['P'])
        orch.book_strays()  # booked once
        self.assertEqual(len(o.read_ledger(orch.dir / 'usage.jsonl')), 1)


class ReportTests(unittest.TestCase):
    """The review's pieces that need no run."""

    def test_runs_from_events(self):
        """F-6: a round whose state kept only its last run gets its runs back from its event log."""
        import report
        path = Path(tempfile.mkdtemp(prefix='workflow-test-')) / 'events.jsonl'
        self.addCleanup(shutil.rmtree, path.parent)
        ev = lambda at, what, step='run': json.dumps({'at': f'2026-12-12 {at}', 'step': step, 'event': what, 'detail': ''})
        path.write_text('\n'.join([ev('03:13:02', 'starting: 30 step(s) to go'), ev('03:13:05', 'work turn', 'C0'),
                                   ev('03:17:27', 'starting: 30 step(s) to go'), ev('08:13:00', "time's up"),
                                   ev('09:32:03', 'starting: 12 step(s) to go'), ev('09:40:00', 'merged', 'B1')]) + '\n')
        runs = report.runs_from_events(path)
        self.assertEqual([r['why'] for r in runs], ['cut off: started again before it ended', "time's up", 'cut off'])
        self.assertEqual([round(r['ended'] - r['started']) for r in runs], [3, 4 * 3600 + 55 * 60 + 33, 477])

    def test_the_data_cannot_end_its_script(self):
        import report
        page = report.render({'round': 'r', 'artifact': False, 'snapshot': {}, 'report': {'x': '</script><b>'}})
        self.assertNotIn('</script><b>', page)
        blob = page.split('window.WORKFLOW_REPORT = ', 1)[1].split(';</script>', 1)[0]
        self.assertEqual(json.loads(blob)['report']['x'], '</script><b>')


class LedgerTests(unittest.TestCase):
    """The ledger rebuilt from runs/ as the old rounds left them (D6, F-1, F-2), from files in the formats
    Claude Code 2.1.350 and Codex 0.174 write."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='workflow-ledger-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def turn(self, key, stamp, n, role, *results, overage=False):
        d = self.tmp / 'runs' / key
        d.mkdir(parents=True, exist_ok=True)
        lines = [{'type': 'system', 'subtype': 'init', 'session_id': 's1', 'model': 'claude-opus-5-5',
                  'apiKeySource': 'none'}]
        if overage:
            lines.append({'type': 'rate_limit_event', 'rate_limit_info': {'isUsingOverage': True}})
        lines += results
        (d / f'claude-{stamp}-{n}-{role}.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in lines))

    @staticmethod
    def result(total, own=None, out=100):
        r = {'type': 'result', 'subtype': 'success', 'session_id': 's1', 'total_cost_usd': total,
             'usage': {'input_tokens': 10, 'output_tokens': out, 'cache_read_input_tokens': 1000,
                       'cache_creation_input_tokens': 50}, 'written_at': '2026-12-12T10:00:00Z'}
        if own is not None:
            r['model_usage_since_last_result'] = {'claude-opus-5-5': {
                'inputTokens': 10, 'outputTokens': out, 'cacheReadInputTokens': 1000,
                'cacheCreationInputTokens': 50, 'costUSD': own}}
        return r

    def test_rebuild(self):
        self.turn('audit-C0', '1212-100000', 1, 'triage', self.result(2.93, 2.93))
        # resumed: the running total again with nothing new, then the turn's own result
        self.turn('audit-C0', '1212-110000', 2, 'triage', self.result(2.93, out=0), self.result(4.85, 1.92),
                  overage=True)
        # a turn a kill cut off sent nothing; the next resumes and first repeats the total it reached
        self.turn('M4', '1212-120000', 3, 'work')
        self.turn('M4', '1212-130000', 4, 'work', self.result(4.85 + 15.68, out=0))
        d = self.tmp / 'runs' / 'audit-C0'
        (d / 'codex-1212-090000-1.log').write_text(
            'OpenAI Codex v0.174.0\n--------\nmodel: gpt-6.2-sol\nreasoning effort: ultra\n'
            'session id: 0000-parent\n--------\nreview text\n')
        (d / 'codex-1212-090000-1-report.md').write_text('VERDICT: fine\n')
        (d / 'codex-1212-093000-2.log').write_text("session id: 0000-dead\nERROR: Your workspace is out of credits\n")
        home = self.tmp / 'codex'
        day = home / 'sessions' / time.strftime('%Y/%m/%d')
        day.mkdir(parents=True)
        (day / 'rollout-x-0000-parent.jsonl').write_text(
            json.dumps({'type': 'event_msg', 'payload': {'type': 'item_completed', 'thread_id': '0000-review'}}) + '\n')
        (day / 'rollout-x-0000-review.jsonl').write_text(''.join(json.dumps(
            {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {'total_token_usage': {
                'input_tokens': t, 'cached_input_tokens': t - 10, 'output_tokens': 5, 'reasoning_output_tokens': 2,
                'total_tokens': t + 5}}}}) + '\n' for t in (100, 2000)))
        e = o.rebuild_ledger(self.tmp, {'C0': None, 'M4': None}, home)
        claude = [x for x in e if x['kind'] == 'claude']
        self.assertEqual(sorted(round(x['cost'], 2) for x in claude), [0.0, 1.92, 2.93, 15.68])
        self.assertEqual(next(x for x in claude if round(x['cost'], 2) == 1.92)['billing'], 'extra')
        self.assertEqual({x['step'] for x in claude}, {'C0', 'M4'})
        t = o.ledger_totals(e)
        self.assertAlmostEqual(t['claude']['cost'], 2.93 + 1.92 + 15.68, places=4)
        codex = [x for x in e if x['kind'] == 'codex']
        self.assertEqual([(x['outcome'], x.get('total')) for x in sorted(codex, key=lambda x: x['call'])],
                         [('ok', 2005), ('credits', None)])
        self.assertEqual((codex[0]['model'], codex[0]['effort']), ('gpt-6.2-sol', 'ultra'))
        self.assertEqual(t['codex']['tokens'], 2005)
        self.assertEqual(codex[0]['cost'], round((10 * 2.00 + 1990 * 0.10 + 5 * 10.00) / 1e6, 6))
        self.assertNotIn('cost', codex[1])
        # a request over 272K input tokens is at the long-context rates; a repeated count is counted once
        usage = lambda i, c, out: {'input_tokens': i, 'cached_input_tokens': c, 'output_tokens': out,
                                   'total_tokens': i + out}
        (day / 'rollout-x-0000-long.jsonl').write_text(''.join(json.dumps(
            {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
                'total_token_usage': total, 'last_token_usage': last}}}) + '\n' for total, last in (
                    (usage(30_000, 25_000, 1_500), usage(30_000, 25_000, 1_500)),
                    (usage(330_000, 125_000, 3_500), usage(300_000, 100_000, 2_000)),
                    (usage(330_000, 125_000, 3_500), usage(300_000, 100_000, 2_000)))))
        toks = o.codex_tokens('0000-long', time.time(), home)
        self.assertEqual((toks['input'], toks['long_input'], toks['long_cached_input'], toks['long_output']),
                         (330_000, 300_000, 100_000, 2_000))
        self.assertAlmostEqual(o.codex_cost('gpt-6.2-astra', toks), 0.11 + 3.40)

    def test_codex_cost(self):
        toks = {'input': 30_000, 'cached_input': 25_000, 'output': 1_500, 'total': 31_500}
        self.assertAlmostEqual(o.codex_cost('gpt-6.2-astra', toks), 0.11)
        self.assertAlmostEqual(o.codex_cost('gpt-6.2-sol', toks), (5_000 * 2 + 25_000 * 0.1 + 1_500 * 10) / 1e6)
        self.assertIsNone(o.codex_cost('gpt-unknown', toks))
        self.assertIsNone(o.codex_cost('gpt-6.2-astra', None))
        # config.toml's prices win, and one list of three is the price at every length
        self.assertAlmostEqual(o.codex_cost('gpt-unknown', toks, {'gpt-unknown': [1.0, 0.1, 2.0]}),
                               (5_000 * 1 + 25_000 * 0.1 + 1_500 * 2) / 1e6)
        self.assertAlmostEqual(o.codex_cost('gpt-6.2-astra', toks, {'gpt-6.2-astra': [0, 0, 0]}), 0)
        # a line from before Codex was priced gets its price when the ledger is summed
        t = o.ledger_totals([{'kind': 'codex', 'model': 'gpt-6.2-astra', 'outcome': 'ok', **toks},
                             {'kind': 'codex', 'model': 'gpt-unknown', 'outcome': 'ok', **toks}])
        self.assertAlmostEqual(t['codex']['cost'], 0.11)
        self.assertEqual(t['codex']['unpriced'], 1)

    def test_turn_usage(self):
        own = self.result(4.85, 1.92)
        self.assertEqual(o.turn_usage(own, 'claude-opus-5-5', 2.93, True)[0][2], 1.92)
        self.assertAlmostEqual(o.turn_usage(self.result(4.85), 'claude-opus-5-5', 2.93, True)[0][2], 1.92)
        self.assertEqual(o.turn_usage(self.result(2.93, out=0), 'claude-opus-5-5', 2.93, True)[0][2], 0)
        self.assertEqual(o.turn_usage(self.result(2.93), 'claude-opus-5-5', None, False)[0][2], 2.93)
        at_list = o.turn_usage(self.result(9.99), 'claude-opus-5-5', None, True)[0][2]  # its earlier total unknown
        self.assertAlmostEqual(at_list, (10 * 4 + 100 * 20 + 1000 * 0.2 + 50 * 5) / 1e6)
        # an hour's cache write costs twice the input price
        toks = {'input': 0, 'output': 0, 'cache_read': 0, 'cache_write': 1_000_000, 'cache_write_1h': 1_000_000}
        self.assertEqual(o.list_cost('claude-opus-5-5', toks), 8.0)

    def test_asks(self):
        self.assertEqual(o.asks_of(['Nothing.', 'none', 'N/A', '', 'Sign in to Google']), ['Sign in to Google'])
        self.assertEqual(o.asks_of('Nothing needed.'), [])
        self.assertEqual(o.asks_of(None), [])


if __name__ == '__main__':
    unittest.main(verbosity=2)

