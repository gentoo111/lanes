"""Offline unit tests for lanes (no real AI CLIs, no network access).

Run: python3 -m unittest -v
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FAKES = ROOT / 'tests' / 'fakes'


def load_lanes():
    loader = importlib.machinery.SourceFileLoader('lanes_under_test', str(ROOT / 'lanes'))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


L = load_lanes()


def reading(lane, five=10, weekly=10, five_reset=None, weekly_reset=None, ok=True):
    t = time.time()
    if not ok:
        return L.make_reading(lane, 'fake', error='simulated read failure')
    if lane == 'copilot':
        return L.parse_copilot({'quota_snapshots': {'premium_interactions': {'percent_remaining': 90}}})
    return L.make_reading(lane, 'fake',
                          {'used': five, 'resets_at': five_reset or t + 3600},
                          {'used': weekly, 'resets_at': weekly_reset or t + 86400})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='lanes-test-'))
        which = shutil.which
        cli = patch.object(shutil, 'which', side_effect=lambda name: '/fake/copilot' if name == 'copilot' else which(name))
        cli.start()
        self.addCleanup(cli.stop)
        self.saved = {
            k: getattr(L, k)
            for k in ('STATE_DIR', 'CONFIG_PATH', 'BRUN', 'BRUN_DIR', 'FETCHERS', 'build_command',
                      'FIVE_H_LIMIT', 'WEEKLY_LIMIT', 'CPA_CONF')
        }
        L.STATE_DIR = self.tmp / 'state'
        L.CONFIG_PATH = self.tmp / 'config.json'
        L.BRUN = str(FAKES / 'brun')
        L.BRUN_DIR = self.tmp / 'brun'
        os.environ['BRUN_DIR'] = str(L.BRUN_DIR)
        os.environ['LANES_SORT'] = 'weekly'  # most ordering tests below cover weekly mode
        self.prompts = self.tmp / 'prompts'
        self.prompts.mkdir()
        os.environ['FAKE_PROMPTS_DIR'] = str(self.prompts)
        self.readings = {lane: reading(lane) for lane in L.LANES}
        L.FETCHERS = {src: self._fetcher(src) for src in L.SOURCES}
        self.behaviour = {lane: 'ok' for lane in L.LANES}
        L.build_command = self._build

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(L, k, v)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _fetcher(self, src):
        def fetch(meta):
            out = {}
            for lane in L.SOURCES[src]:
                r = self.readings[lane]
                if not r['ok']:
                    raise L.QuotaError('simulated read failure')
                out[lane] = dict(r, fetched_at=time.time())
            return out
        return fetch

    def _build(self, lane, tier, cwd, prompt, out_file, deadline, session_id=None):
        return [sys.executable, str(FAKES / 'fake_agent.py'), lane, self.behaviour[lane], prompt]

    def states(self):
        return L.all_states(L.get_readings())

    def make_repo(self):
        repo = self.tmp / 'repo'
        repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        brief = self.tmp / 'brief.md'
        brief.write_text('Create hello.txt with one line of text.\n')
        return repo, brief

    def run_lanes(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = L.main(list(argv))
        return code, buf.getvalue()


class QuotaRegexTest(unittest.TestCase):
    POSITIVE = [
        'Claude AI usage limit reached|1800003600',
        "You've hit your limit · resets 3pm (UTC)",
        "ERROR: You've hit your usage limit. Upgrade to Pro or try again in 2 hours.",
        'API Error: 429 {"type":"error","error":{"type":"rate_limit_error"}}',
        'Error: RESOURCE_EXHAUSTED (code 429): You have exhausted your capacity on this model.',
        'RESOURCE_EXHAUSTED (code 429): 5-hour third-party usage limit reached ... Resets in 4h49m19s',
        'stream error: status 429 Too Many Requests',
        'HTTP 429',
        'openai.RateLimitError: insufficient_quota',
        'Quota exceeded for quota metric generate_content_requests',
        'quota exhausted, retry after 3600s',
        'You exceeded your current quota, please check your plan',
        'Rate limited. Retrying in 30s',
        'Weekly limit reached',
        '错误：今日额度已用完，请明天再试',
        '本周配额耗尽',
        '已超出额度',
        '请求被限流',
    ]
    NEGATIVE = [
        'wrote hello.txt',
        'All 429 tests passed',
        'Fixed off-by-one in line 4290',
        'git commit -m "add tests"',
        'done: 12 files changed',
        '这次改动跟额度无关的说明文档也更新了吗？是的',
    ]

    def test_positive(self):
        for s in self.POSITIVE:
            with self.subTest(s=s):
                self.assertIsNotNone(L.detect_quota('working...\n' + s + '\n', 1), s)

    def test_negative(self):
        for s in self.NEGATIVE:
            with self.subTest(s=s):
                self.assertIsNone(L.detect_quota('working...\n' + s + '\n', 1), s)

    def test_exit_zero_only_checks_last_lines(self):
        body = 'updated rate limit handling\n' + '\n'.join(f'step {i}' for i in range(10)) + '\ndone\n'
        self.assertIsNone(L.detect_quota(body, 0))
        self.assertIsNotNone(L.detect_quota(body, 1))
        self.assertIsNotNone(L.detect_quota('ok\nError: RESOURCE_EXHAUSTED\n', 0))

    def test_exit_zero_agent_quota_pause_hands_off(self):
        # Codex's quota guard stops the agent and exits 0 with a handoff (fk-unify-state, 2026-12-14).
        body = ('**Paused at the mandatory 95% quota threshold. Steps 4 and 5 remain incomplete.**\n'
                + '\n'.join(f'- item {i}' for i in range(8)) + '\nhook: Stop\ntokens used\n195,255\n')
        self.assertIsNotNone(L.detect_quota(body, 0))
        self.assertIsNone(L.detect_quota('Fixed the quota reader and the usage table.\nAll tests pass.\ndone\n', 0))

    def test_only_tail_is_checked(self):
        body = 'rate limit hit earlier\n' + '\n'.join(f'line {i}' for i in range(40))
        self.assertIsNone(L.detect_quota(body, 1))

    def test_reset_hint(self):
        t = time.time()
        future = int(t + 7200)
        self.assertEqual(L.reset_hint_from_log(f'Claude AI usage limit reached|{future}', t), future)
        self.assertIsNone(L.reset_hint_from_log('usage limit reached|1000000000', t))
        self.assertIsNone(L.reset_hint_from_log('nothing here', t))
        msg = 'RESOURCE_EXHAUSTED (code 429): 5-hour third-party usage limit reached ... Resets in 4h49m19s'
        self.assertEqual(L.reset_hint_from_log(msg, t), t + 4 * 3600 + 49 * 60 + 19)
        self.assertEqual(L.reset_hint_from_log('Resets in 1d 2h 3m 4s.', t), t + 86400 + 7200 + 180 + 4)
        self.assertEqual(L.reset_hint_from_log('try again in 2 hours', t), t + 7200)
        self.assertEqual(L.reset_hint_from_log('resets in 45 minutes', t), t + 2700)
        self.assertIsNone(L.reset_hint_from_log('resets in 5 months', t))


class OrderingTest(Base):
    def test_class_orders(self):
        st = self.states()
        self.assertEqual(L.plan('hard', st)[0],
                         [('claude', 'opus'), ('codex', None), ('agy-claude', 'opus'), ('agy-gemini', None), ('copilot', None)])
        self.assertEqual(L.plan('bulk', st)[0],
                         [('agy-gemini', None), ('codex', None), ('agy-claude', 'sonnet'), ('claude', 'sonnet'), ('copilot', None)])
        self.assertEqual(L.plan('play', st)[0],
                         [('agy-gemini', None), ('agy-claude', 'sonnet'), ('codex', None), ('claude', 'sonnet')])

    def test_weekly_usage_sorts_higher_later(self):
        self.readings['claude'] = reading('claude', weekly=60)
        self.readings['codex'] = reading('codex', weekly=20)
        self.readings['agy-claude'] = reading('agy-claude', weekly=80)
        self.readings['agy-gemini'] = reading('agy-gemini', weekly=20)
        order, _ = L.plan('hard', self.states())
        # Lower weekly usage comes first; ties (codex and agy-gemini at 20%) follow hard class order
        self.assertEqual(order, [('codex', None), ('agy-gemini', None), ('claude', 'opus'), ('agy-claude', 'opus'), ('copilot', None)])

    def test_custom_config_order_and_class(self):
        L.CONFIG_PATH.write_text(json.dumps({
            'classes': {
                'hard': ['codex', ['claude', 'opus']],
                'fast': ['agy-gemini', {'lane': 'claude', 'tier': 'sonnet'}],
            }
        }))
        st = self.states()
        self.assertEqual(L.plan('hard', st)[0], [('codex', None), ('claude', 'opus')])
        self.assertEqual(L.plan('fast', st)[0], [('agy-gemini', None), ('claude', 'sonnet')])
        # Unspecified default classes remain intact
        self.assertEqual(L.plan('bulk', st)[0],
                         [('agy-gemini', None), ('codex', None), ('agy-claude', 'sonnet'), ('claude', 'sonnet'), ('copilot', None)])

    def test_models(self):
        self.assertEqual(L.MODELS[('claude', 'opus')], 'opus')
        self.assertEqual(L.MODELS[('claude', 'sonnet')], 'sonnet')
        self.assertTrue(L.MODELS[('agy-claude', 'opus')].startswith('claude-opus-5-5'))
        self.assertEqual(L.MODELS[('agy-claude', 'sonnet')], 'claude-sonnet-5-5-medium')
        self.assertEqual(L.MODELS[('agy-gemini', None)], 'gemini-4-neon-medium')

    def test_real_command_shapes(self):
        b = self.saved['build_command']
        agy = b('agy-gemini', None, '/tmp/x', 'do it', '/tmp/o', 300)
        self.assertEqual(agy[-1], '-p=do it')
        self.assertIn('--print-timeout', agy)
        self.assertEqual(agy[agy.index('--print-timeout') + 1], '300s')
        codex = b('codex', None, '/tmp/x', 'do it', '/tmp/o', 300)
        self.assertEqual(codex[:3], ['codex', 'exec', '--dangerously-bypass-approvals-and-sandbox'])
        self.assertEqual(codex[codex.index('-o') + 1], '/tmp/o')
        self.assertEqual(codex[codex.index('-C') + 1], '/tmp/x')
        cl = b('claude', 'opus', '/tmp/x', 'do it', '/tmp/o', 300)
        self.assertEqual(cl, ['claude', '-p', '--model', 'opus', '--dangerously-skip-permissions', 'do it'])


class OrderModeTest(Base):
    def setUp(self):
        super().setUp()
        os.environ.pop('LANES_SORT', None)

    def test_default_is_class_order(self):
        self.readings['claude'] = reading('claude', weekly=1)
        self.readings['agy-gemini'] = reading('agy-gemini', weekly=80)
        order, _ = L.plan('bulk', self.states())
        self.assertEqual(order[0], L.CLASS_ORDER['bulk'][0])
        self.assertEqual(order, [e for e in L.CLASS_ORDER['bulk']])

    def test_config_order_wins_and_skips_blocked(self):
        L.CONFIG_PATH.write_text(json.dumps({"sort": "order", "classes": {"hard": [["agy-claude", "opus"], ["agy-gemini", None], ["claude", "opus"]]}}))
        self.readings['agy-claude'] = reading('agy-claude', five=100)
        order, skipped = L.plan('hard', self.states())
        self.assertEqual(order, [('agy-gemini', None), ('claude', 'opus')])
        self.assertIn(('agy-claude', 'opus'), skipped)

    def test_env_weekly_overrides(self):
        os.environ['LANES_SORT'] = 'weekly'
        self.readings['agy-gemini'] = reading('agy-gemini', weekly=80)
        order, _ = L.plan('bulk', self.states())
        self.assertNotEqual(order[0], ('agy-gemini', None))


class ThresholdTest(Base):
    def test_five_hour_threshold(self):
        self.readings['agy-gemini'] = reading('agy-gemini', five=90)
        self.readings['codex'] = reading('codex', five=89.9)
        order, skipped = L.plan('bulk', self.states())
        self.assertNotIn(('agy-gemini', None), order)
        self.assertIn(('agy-gemini', None), skipped)
        self.assertEqual(order[0], ('codex', None))

    def test_weekly_threshold(self):
        self.readings['claude'] = reading('claude', weekly=95)
        self.readings['agy-claude'] = reading('agy-claude', weekly=94)
        order, skipped = L.plan('hard', self.states())
        self.assertIn(('claude', 'opus'), skipped)
        self.assertNotIn(('claude', 'opus'), order)
        self.assertIn(('agy-claude', 'opus'), order)
        self.assertEqual(order[-2:], [('agy-claude', 'opus'), ('copilot', None)])

    def test_configurable_thresholds(self):
        L.FIVE_H_LIMIT = 70.0
        L.WEEKLY_LIMIT = 80.0
        self.readings['agy-gemini'] = reading('agy-gemini', five=70)
        self.readings['codex'] = reading('codex', weekly=80)
        order, skipped = L.plan('bulk', self.states())
        self.assertIn(('agy-gemini', None), skipped)
        self.assertIn(('codex', None), skipped)
        self.assertEqual(order[0], ('agy-claude', 'sonnet'))

    def test_past_reset_means_window_refreshed(self):
        self.readings['agy-gemini'] = reading('agy-gemini', five=100, five_reset=time.time() - 10)
        order, _ = L.plan('bulk', self.states())
        self.assertEqual(order[0], ('agy-gemini', None))

    def test_unknown_goes_after_known(self):
        self.readings['agy-gemini'] = reading('agy-gemini', ok=False)
        self.readings['agy-claude'] = reading('agy-claude', ok=False)
        st = self.states()
        self.assertFalse(st['agy-gemini']['known'])
        order, _ = L.plan('bulk', st)
        self.assertEqual(order, [('codex', None), ('claude', 'sonnet'), ('copilot', None), ('agy-gemini', None), ('agy-claude', 'sonnet')])

    def test_cooling_is_skipped(self):
        L.set_cool('agy-gemini', time.time() + 600, 'test')
        order, skipped = L.plan('bulk', self.states())
        self.assertEqual(order[0], ('codex', None))
        self.assertIn(('agy-gemini', None), skipped)
        L.clear_cool('agy-gemini')
        self.assertEqual(L.plan('bulk', self.states())[0][0], ('agy-gemini', None))

    def test_inferred_cooling_superseded_by_later_reading(self):
        L.set_cool('agy-gemini', time.time() + 86400, 'run x quota exhausted')
        data = json.loads(L._cool_path().read_text())
        data['agy-gemini']['set_at'] = time.time() - 3600   # the 429 was an hour ago
        L._cool_path().write_text(json.dumps(data))
        self.assertEqual(L.plan('bulk', self.states())[0][0], ('agy-gemini', None))
        L.set_cool('agy-gemini', time.time() + 86400, 'manual')   # owner 12-20: a later live reading beats manual too
        data = json.loads(L._cool_path().read_text()); data['agy-gemini']['set_at'] = time.time() - 3600
        L._cool_path().write_text(json.dumps(data))
        self.assertEqual(L.plan('bulk', self.states())[0][0], ('agy-gemini', None))
        L.set_cool('agy-gemini', time.time() + 86400, 'manual')   # but a cooldown set just now still holds
        self.assertNotEqual(L.plan('bulk', self.states())[0][0], ('agy-gemini', None))
        L.clear_cool('agy-gemini')

    def test_wham_usage_parsed(self):
        w = L.parse_wham_usage({'rate_limit': {
            'primary_window': {'used_percent': 52, 'limit_window_seconds': 18000, 'reset_at': 1797735907},
            'secondary_window': {'used_percent': 8, 'limit_window_seconds': 604800, 'reset_at': 1798322707}}})
        self.assertEqual(w['five']['used'], 52.0)
        self.assertEqual(w['weekly']['used'], 8.0)
        self.assertEqual(w['weekly']['resets_at'], 1798322707)

    def test_quota_guard_path_is_not_a_pause(self):
        log = 'line\n/bin/zsh -lc "python3 $HOME/.codex/skills/codex-quota-guard/scripts/guard.py complete"\nok\ndone\n'
        self.assertIsNone(L.detect_quota(log, 0))
        self.assertIsNotNone(L.detect_quota('x\nPausing at the quota guard checkpoint\nbye\n', 0))

    def test_codex_auth_error_is_named(self):
        import inspect
        self.assertIn('codex login invalid', inspect.getsource(L))

    def test_expired_cooling_ignored(self):
        L.set_cool('agy-gemini', time.time() - 1, 'old')
        self.assertEqual(L.plan('bulk', self.states())[0][0], ('agy-gemini', None))


class CopilotTest(Base):
    def test_command_and_default_priority(self):
        cmd = self.saved['build_command']('copilot', None, self.tmp, 'do it', None, 30)
        self.assertEqual(cmd[0], 'copilot')
        self.assertEqual(cmd[-2:], ['-p', 'do it'])
        self.assertIn('--allow-all-tools', cmd)
        for cls, delta in [('bulk', -1), ('hard', 1)]:
            order = L.CLASS_ORDER[cls]
            self.assertEqual(order.index(('copilot', None)), order.index(('codex', None)) + delta)

    def test_monthly_status_and_exhaustion(self):
        r = L.parse_copilot({'quota_reset_date': '2099-01-01', 'quota_snapshots': {
            'premium_interactions': {'percent_remaining': 0}, 'chat': {'unlimited': True}}})
        self.readings['copilot'] = r
        _, out = self.run_lanes('status', '--json')
        row = json.loads(out)['copilot']
        self.assertEqual(row['monthly']['used_percent'], 100)
        self.assertIsNone(row['weekly']['used_percent'])
        self.assertTrue(row['blocked'])
        self.assertEqual(L.cool_until_for('copilot')[0], L.parse_ts('2099-01-01T00:00:00Z'))
        self.assertIn('chat unlimited', self.run_lanes('status')[1])

    def test_unknown_on_missing_or_failed_probe(self):
        for pct in (None, -1, 101, True, '100'):
            with self.assertRaises(L.QuotaError):
                L.parse_copilot({'quota_snapshots': {'premium_interactions': {'percent_remaining': pct}}})
        self.assertTrue(self.states()['copilot']['known'])
        self.readings['copilot'] = reading('copilot', ok=False)
        L.refresh_source('copilot', force=True)
        self.assertFalse(self.states()['copilot']['known'])

    def test_missing_copilot_skipped(self):
        with patch.object(shutil, 'which', return_value=None):
            self.assertIn(('copilot', None), L.plan('bulk', self.states())[1])

    def test_prefer_and_switch(self):
        self.behaviour['copilot'] = 'premium'
        repo, brief = self.make_repo()
        code, out = self.run_lanes('run', '--prefer', 'copilot', '--class', 'bulk',
                                   '--cwd', str(repo), '--brief', str(brief), '--name', 'cp', '-t', '30')
        self.assertEqual(code, 0, out)
        self.assertIn('attempt 1 -> copilot', out)
        self.assertIn('copilot', L.load_cooldowns())
        self.assertTrue((self.prompts / 'agy-gemini.txt').read_text().startswith(L.HANDOFF))


class RunTest(Base):
    def test_all_unavailable_returns_75(self):
        t = time.time()
        for lane in L.LANES:
            self.readings[lane] = reading(lane, five=95, five_reset=t + 1800)
        self.readings['copilot']['monthly'] = {'used': 100, 'resets_at': t + 1800}
        repo, brief = self.make_repo()
        code, out = self.run_lanes('run', '--class', 'bulk', '--cwd', str(repo), '--brief', str(brief),
                                   '--name', 'all-off', '-t', '30')
        self.assertEqual(code, 75)
        for lane in L.LANES:
            self.assertIn(lane, out)
        self.assertIn('est. recovery', out)
        self.assertFalse(list(self.prompts.iterdir()), 'should not start any lane')

    def test_all_cooling_returns_75(self):
        for lane in L.LANES:
            L.set_cool(lane, time.time() + 600, 'test')
        repo, brief = self.make_repo()
        code, _ = self.run_lanes('run', '--class', 'hard', '--cwd', str(repo), '--brief', str(brief),
                                 '--name', 'cooling', '-t', '30')
        self.assertEqual(code, 75)

    def test_success_first_lane(self):
        repo, brief = self.make_repo()
        code, out = self.run_lanes('run', '--class', 'bulk', '--cwd', str(repo), '--brief', str(brief),
                                   '--name', 'ok1', '-t', '30')
        self.assertEqual(code, 0, out)
        self.assertTrue((repo / 'hello.txt').exists())
        self.assertIn('used agy-gemini', out)
        self.assertIn('switches 0', out)
        recs = [json.loads(l) for l in (L.STATE_DIR / 'runs' / 'ok1.jsonl').read_text().splitlines()]
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]['lane'], 'agy-gemini')
        self.assertFalse(recs[0]['quota_switch'])
        report = (L.STATE_DIR / 'runs' / 'ok1.report.md').read_text()
        self.assertIn('agy-gemini report', report)

    def test_success_with_builtin_runner(self):
        L.BRUN = 'builtin'
        repo, brief = self.make_repo()
        code, out = self.run_lanes('run', '--class', 'bulk', '--cwd', str(repo), '--brief', str(brief),
                                   '--name', 'ok-builtin', '-t', '30')
        self.assertEqual(code, 0, out)
        self.assertTrue((repo / 'hello.txt').exists())
        log_file = L.STATE_DIR / 'logs' / 'lanes-ok-builtin-agy-gemini.log'
        self.assertTrue(log_file.is_file())
        self.assertIn('agy-gemini report', log_file.read_text())
        report = (L.STATE_DIR / 'runs' / 'ok-builtin.report.md').read_text()
        self.assertIn('agy-gemini report', report)

    def test_quota_switch_adds_handoff(self):
        self.behaviour['agy-gemini'] = 'quota'
        self.behaviour['codex'] = 'quota0'
        repo, brief = self.make_repo()
        code, out = self.run_lanes('run', '--class', 'bulk', '--cwd', str(repo), '--brief', str(brief),
                                   '--name', 'sw', '-t', '30')
        self.assertEqual(code, 0, out)
        first = (self.prompts / 'agy-gemini.txt').read_text()
        self.assertFalse(first.startswith(L.HANDOFF))
        for lane in ('codex', 'agy-claude'):
            p = (self.prompts / f'{lane}.txt').read_text()
            self.assertTrue(p.startswith(L.HANDOFF), lane)
            self.assertEqual(p.count(L.HANDOFF), 1, 'handoff should only be prepended once')
            self.assertIn('Create hello.txt', p)
        self.assertIn('switches 2', out)
        self.assertIn('used agy-claude', out)
        recs = [json.loads(l) for l in (L.STATE_DIR / 'runs' / 'sw.jsonl').read_text().splitlines()]
        self.assertEqual([r['lane'] for r in recs], ['agy-gemini', 'codex', 'agy-claude'])
        self.assertEqual([r['quota_switch'] for r in recs], [True, True, False])
        for r in recs:
            for k in ('start', 'end', 'exit_code'):
                self.assertIn(k, r)
        cools = L.load_cooldowns()
        self.assertIn('agy-gemini', cools)
        self.assertIn('codex', cools)
        # No over-limit window in readings and no reset hint in log -> default 1h cooldown
        self.assertAlmostEqual(cools['agy-gemini']['until'], time.time() + 3600, delta=120)

    def test_cool_until_reset_time_from_reading(self):
        reset = time.time() + 5000
        self.readings['agy-gemini'] = reading('agy-gemini', five=10)
        self.behaviour['agy-gemini'] = 'quota'
        orig = L.FETCHERS['agy']
        calls = []

        def after(meta):
            calls.append(1)
            if len(calls) > 1:
                self.readings['agy-gemini'] = reading('agy-gemini', five=100, five_reset=reset)
            return orig(meta)
        L.FETCHERS['agy'] = after
        repo, brief = self.make_repo()
        code, _ = self.run_lanes('run', '--class', 'bulk', '--cwd', str(repo), '--brief', str(brief),
                                 '--name', 'rs', '-t', '30')
        self.assertEqual(code, 0)
        self.assertAlmostEqual(L.load_cooldowns()['agy-gemini']['until'], reset, delta=2)

    def test_every_lane_out_of_quota_returns_75(self):
        for lane in L.LANES:
            self.behaviour[lane] = 'quota'
        repo, brief = self.make_repo()
        code, out = self.run_lanes('run', '--class', 'play', '--cwd', str(repo), '--brief', str(brief),
                                   '--name', 'dry', '-t', '30')
        self.assertEqual(code, 75)
        self.assertIn('switches 4', out)

    def test_non_quota_failure_does_not_switch(self):
        self.behaviour['agy-gemini'] = 'fail'
        repo, brief = self.make_repo()
        code, out = self.run_lanes('run', '--class', 'bulk', '--cwd', str(repo), '--brief', str(brief),
                                   '--name', 'f', '-t', '30')
        self.assertEqual(code, 3)
        self.assertFalse((self.prompts / 'codex.txt').exists())
        self.assertIn('switches 0', out)


class BuiltinRunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='lanes-runner-'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_normal_exit_tees_stdout_and_stderr(self):
        log_path = self.tmp / 'logs' / 'ok.log'
        out_path = self.tmp / 'ok.out'
        cmd = [sys.executable, '-c',
               'import sys; print("hello stdout"); print("hello stderr", file=sys.stderr)']
        code, status = L.run_builtin(cmd, cwd=self.tmp, env=os.environ.copy(),
                                     log_path=log_path, out_file=out_path,
                                     capture_stdout=True, total=10, stall=5)
        self.assertEqual(code, 0)
        self.assertTrue(status.startswith('DONE exit=0'))
        log_text = log_path.read_text()
        self.assertIn('hello stdout', log_text)
        self.assertIn('hello stderr', log_text)
        out_text = out_path.read_text()
        self.assertIn('hello stdout', out_text)
        self.assertNotIn('hello stderr', out_text)

    def test_hard_deadline_kills_process_group(self):
        log_path = self.tmp / 'logs' / 'deadline.log'
        pid_file = self.tmp / 'grandchild.pid'
        script = (
            'import subprocess, sys, time\n'
            'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])\n'
            f'open({str(pid_file)!r}, "w").write(str(child.pid))\n'
            'while True:\n'
            '    print("tick", flush=True)\n'
            '    time.sleep(0.15)\n'
        )
        t0 = time.monotonic()
        code, status = L.run_builtin([sys.executable, '-c', script], cwd=self.tmp, env=os.environ.copy(),
                                     log_path=log_path, total=1.0, stall=5.0)
        elapsed = time.monotonic() - t0
        self.assertEqual(code, 124)
        self.assertTrue(status.startswith('TIMEOUT'), status)
        self.assertLess(elapsed, 4.0)
        self.assertIn('tick', log_path.read_text())
        if pid_file.exists():
            gpid = int(pid_file.read_text().strip())
            time.sleep(0.2)
            with self.assertRaises(ProcessLookupError):
                os.kill(gpid, 0)

    def test_stall_timeout_kills_process_group(self):
        log_path = self.tmp / 'logs' / 'stall.log'
        pid_file = self.tmp / 'stall_grandchild.pid'
        script = (
            'import subprocess, sys, time\n'
            'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])\n'
            f'open({str(pid_file)!r}, "w").write(str(child.pid))\n'
            'print("started", flush=True)\n'
            'time.sleep(30)\n'
        )
        t0 = time.monotonic()
        code, status = L.run_builtin([sys.executable, '-c', script], cwd=self.tmp, env=os.environ.copy(),
                                     log_path=log_path, total=10.0, stall=0.8)
        elapsed = time.monotonic() - t0
        self.assertEqual(code, 124)
        self.assertTrue(status.startswith('STALL'), status)
        self.assertLess(elapsed, 4.0)
        self.assertIn('started', log_path.read_text())
        if pid_file.exists():
            gpid = int(pid_file.read_text().strip())
            time.sleep(0.2)
            with self.assertRaises(ProcessLookupError):
                os.kill(gpid, 0)


class CoolCommandTest(Base):
    def test_cool_uncool(self):
        code, _ = self.run_lanes('cool', 'codex', '--until', '+2h')
        self.assertEqual(code, 0)
        self.assertAlmostEqual(L.load_cooldowns()['codex']['until'], time.time() + 7200, delta=5)
        code, _ = self.run_lanes('uncool', 'codex')
        self.assertEqual(code, 0)
        self.assertNotIn('codex', L.load_cooldowns())

    def test_parse_until(self):
        ref = 1_800_000_000.0
        self.assertEqual(L.parse_until('+30m', ref), ref + 1800)
        self.assertEqual(L.parse_until('1d', ref), ref + 86400)
        self.assertEqual(L.parse_until('1800003600', ref), 1800003600)
        self.assertEqual(L.parse_until('2027-01-15T10:00:00+00:00', ref), L.parse_ts('2027-01-15T10:00:00Z'))
        hhmm = L.parse_until('09:15', ref)
        self.assertTrue(ref < hhmm <= ref + 86400)
        with self.assertRaises(ValueError):
            L.parse_until('soon', ref)


class ParserTest(unittest.TestCase):
    def test_claude_usage(self):
        text = '\n'.join([
            json.dumps({'type': 'system', 'subtype': 'init'}),
            json.dumps({'type': 'assistant', 'usage_report': {'rate_limits': {'limits': [
                {'kind': 'session', 'percent': 12, 'resets_at': '2026-12-14T05:00:00+00:00'},
                {'kind': 'weekly_all', 'percent': 28, 'resets_at': '2026-12-19T10:59:59.939905+00:00'},
                {'kind': 'weekly_scoped', 'percent': 7, 'resets_at': '2026-12-19T10:59:59+00:00',
                 'scope': {'model': {'display_name': 'Fable'}}, 'is_active': False}]}}}),
            json.dumps({'type': 'result'}),
        ])
        r = L.parse_claude_usage(text)
        self.assertEqual(r['five_hour']['used'], 12)
        self.assertEqual(r['weekly']['used'], 28)
        self.assertEqual(r['five_hour']['resets_at'], L.parse_ts('2026-12-14T05:00:00Z'))
        self.assertEqual(r['extra'][0]['label'], 'Fable')

    def test_claude_without_session_is_zero(self):
        text = json.dumps({'type': 'assistant', 'usage_report': {'rate_limits': {'limits': [
            {'kind': 'weekly_all', 'percent': 28, 'resets_at': '2026-12-19T10:59:59+00:00'}]}}})
        r = L.parse_claude_usage(text)
        self.assertEqual(r['five_hour']['used'], 0)
        self.assertEqual(r['five_hour']['note'], 'no active window')

    def test_codex_windows_override(self):
        r = L.parse_codex_windows(json.dumps({'windows': [
            {'window_minutes': 300, 'used_percent': 35, 'resets_at': 1800003600},
            {'window_minutes': 10080, 'used_percent': 20, 'resets_at': 1800500000}]}))
        self.assertEqual((r['five_hour']['used'], r['weekly']['used']), (35, 20))
        self.assertEqual(r['five_hour']['resets_at'], 1800003600)

    def test_codex_rpc_parser(self):
        res = {
            'rateLimitsByLimitId': {
                'codex': {
                    'primary': {'usedPercent': 42, 'windowDurationMins': 300, 'resetsAt': 1800003600},
                    'secondary': {'usedPercent': 18, 'windowDurationMins': 10080, 'resetsAt': 1800500000},
                }
            }
        }
        r = L.parse_codex_rpc(res)
        self.assertEqual((r['five_hour']['used'], r['weekly']['used']), (42.0, 18.0))
        self.assertEqual(r['five_hour']['resets_at'], 1800003600)
        self.assertEqual(r['source'], 'codex app-server')

        fallback = {
            'rateLimits': {
                'primary': {'usedPercent': 55, 'windowDurationMins': 300, 'resetsAt': 1800007200},
            }
        }
        r2 = L.parse_codex_rpc(fallback)
        self.assertEqual(r2['five_hour']['used'], 55.0)
        self.assertIsNone(r2['weekly']['used'])

    def test_codex_rpc_protocol_and_timeout(self):
        self.addCleanup(setattr, L, 'codex_uses_cpa', L.codex_uses_cpa)
        L.codex_uses_cpa = lambda: False   # this test drives the app-server path
        fake_srv = (
            'import json, sys\n'
            'for line in sys.stdin:\n'
            '    msg = json.loads(line)\n'
            '    m = msg.get("method")\n'
            '    if m == "initialize":\n'
            '        print(json.dumps({"id": msg["id"], "result": {"ok": True}}), flush=True)\n'
            '    elif m == "account/rateLimits/read":\n'
            '        print(json.dumps({"method": "status/changed", "params": {}}), flush=True)\n'
            '        print(json.dumps({"id": msg["id"], "result": {"rateLimitsByLimitId": {"codex": {'
            '            "primary": {"usedPercent": 25, "windowDurationMins": 300, "resetsAt": 1800003600},'
            '            "secondary": {"usedPercent": 15, "windowDurationMins": 10080, "resetsAt": 1800500000}'
            '        }}}}), flush=True)\n'
        )
        saved_cmd = L.CODEX_APP_SERVER_CMD
        saved_env = os.environ.pop('LANES_CODEX_QUOTA_CMD', None)
        try:
            L.CODEX_APP_SERVER_CMD = [sys.executable, '-c', fake_srv]
            got = L.fetch_codex()['codex']
            self.assertEqual(got['five_hour']['used'], 25.0)
            self.assertEqual(got['weekly']['used'], 15.0)

            L.CODEX_APP_SERVER_CMD = [sys.executable, '-c', 'import time; time.sleep(10)']
            with self.assertRaises(L.QuotaError):
                L.fetch_codex_rpc(timeout=0.5)
        finally:
            L.CODEX_APP_SERVER_CMD = saved_cmd
            if saved_env is not None:
                os.environ['LANES_CODEX_QUOTA_CMD'] = saved_env

    def test_codex_quota_cmd_override(self):
        payload = json.dumps({'windows': [
            {'window_minutes': 300, 'used_percent': 30, 'resets_at': 1800003600},
            {'window_minutes': 10080, 'used_percent': 12, 'resets_at': 1800500000},
        ]})
        tmp = Path(tempfile.mkdtemp())
        script = tmp / 'codex_override.py'
        script.write_text(f'print({payload!r})\n')
        saved_env = os.environ.get('LANES_CODEX_QUOTA_CMD')
        try:
            os.environ['LANES_CODEX_QUOTA_CMD'] = f'{sys.executable} {script}'
            got = L.fetch_codex()['codex']
            self.assertEqual(got['five_hour']['used'], 30.0)
            self.assertEqual(got['weekly']['used'], 12.0)
        finally:
            if saved_env is None:
                os.environ.pop('LANES_CODEX_QUOTA_CMD', None)
            else:
                os.environ['LANES_CODEX_QUOTA_CMD'] = saved_env
            shutil.rmtree(tmp, ignore_errors=True)

    def test_antigravity_groups_both_spellings(self):
        cpa = [{'displayName': 'Gemini Models', 'buckets': [
                   {'bucketId': 'gemini-five-hour', 'window': '5h', 'remainingFraction': 0.25, 'resetTime': '2026-12-13T15:38:48Z'},
                   {'bucketId': 'gemini-weekly', 'window': 'weekly', 'remainingFraction': 0.9, 'resetTime': '2026-12-20T10:38:48Z'}]},
               {'displayName': 'Claude and GPT models', 'buckets': [
                   {'bucketId': 'claude-five-hour', 'window': '5h', 'remainingFraction': 1, 'disabled': True},
                   {'bucketId': 'claude-weekly', 'window': 'weekly', 'remainingFraction': 0}]}]
        out = L.parse_antigravity_groups(cpa, 'CLIProxyAPI')
        self.assertEqual(out['agy-gemini']['five_hour']['used'], 75.0)
        self.assertEqual(out['agy-gemini']['weekly']['used'], 10.0)
        self.assertEqual(out['agy-claude']['weekly']['used'], 100.0)
        self.assertEqual(out['agy-claude']['five_hour']['used'], 100.0, 'weekly exhaustion clamps 5h to 100%')
        cli = {'command': {'data': {'groups': [{'name': 'Gemini Models', 'buckets': [
            {'id': 'gemini-5h', 'window': '5h', 'remaining_fraction': 0.5, 'reset_time': '2026-12-13T15:38:48Z'}]}]}}}
        out = L.parse_agy_usage(json.dumps(cli))
        self.assertEqual(out['agy-gemini']['five_hour']['used'], 50.0)

    def test_hashed_management_key_is_refused_without_request(self):
        tmp = Path(tempfile.mkdtemp())
        conf = tmp / 'c.conf'
        conf.write_text('port: 8317\nremote-management:\n# comment\n  allow-remote: true\n'
                        '  secret-key: "$2a$10$abcdefghijklmnopqrstuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuuu"\nauth-dir: x\n')
        saved, L.CPA_CONF = L.CPA_CONF, conf
        saved_env = os.environ.pop('LANES_CPA_KEY', None)
        calls = []
        saved_call, L._cpa_call = L._cpa_call, lambda *a, **k: calls.append(a)
        try:
            with self.assertRaises(L.QuotaError) as cm:
                L.fetch_agy_cpa({})
            self.assertIn('bcrypt', str(cm.exception))
            self.assertNotIn('abcdefghijkl', str(cm.exception), 'error message must not leak key')
            self.assertEqual(calls, [])
            conf.write_text('remote-management:\n  secret-key: plain-test-key\n')
            self.assertEqual(L.read_cpa_key(), 'plain-test-key')
        finally:
            L.CPA_CONF, L._cpa_call = saved, saved_call
            if saved_env is not None:
                os.environ['LANES_CPA_KEY'] = saved_env
            shutil.rmtree(tmp, ignore_errors=True)

    def test_agy_works_without_cpa(self):
        saved_conf = L.CPA_CONF
        saved_env = os.environ.pop('LANES_CPA_KEY', None)
        saved_cli = L.fetch_agy_cli
        try:
            L.CPA_CONF = None
            L.fetch_agy_cli = lambda: {'agy-gemini': reading('agy-gemini')}
            out = L.fetch_agy({})
            self.assertIn('agy-gemini', out)
            self.assertNotIn('note', out['agy-gemini'])
        finally:
            L.CPA_CONF = saved_conf
            L.fetch_agy_cli = saved_cli
            if saved_env is not None:
                os.environ['LANES_CPA_KEY'] = saved_env


if __name__ == '__main__':
    unittest.main()


class UsageTest(Base):
    def test_claude_transcript_counts_each_message_once_with_subagents(self):
        main = self.tmp / 'sess.jsonl'
        u1 = {'input_tokens': 2, 'cache_read_input_tokens': 100, 'cache_creation_input_tokens': 10, 'output_tokens': 5}
        line = json.dumps({'message': {'id': 'm1', 'model': 'claude-opus-5-5', 'usage': u1}})
        main.write_text(line + '\n' + line + '\n')  # one message written twice (two content blocks)
        sub = self.tmp / 'sess' / 'subagents'
        sub.mkdir(parents=True)
        (sub / 'agent-x.jsonl').write_text(json.dumps({'message': {'id': 'm2', 'usage': u1}}) + '\n')
        u = L.claude_transcript_usage([main, sub / 'agent-x.jsonl'])
        self.assertEqual(u['messages'], 2)
        self.assertEqual(u['cache_read'], 200)
        self.assertEqual(u['total'], 2 * (2 + 100 + 10 + 5))

    def test_codex_session_usage_reads_last_running_total(self):
        home = self.tmp / 'home'
        start = time.time()
        day = L.dt.datetime.fromtimestamp(start)
        d = home / '.codex' / 'sessions' / f'{day:%Y}' / f'{day:%m}' / f'{day:%d}'
        d.mkdir(parents=True)
        iso_now = L.dt.datetime.fromtimestamp(start, L.dt.timezone.utc).isoformat()
        tot = lambda n: json.dumps({'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
            'total_token_usage': {'input_tokens': n, 'cached_input_tokens': n // 2, 'output_tokens': 7,
                                  'total_tokens': n + 7}}}})
        (d / 'rollout-a.jsonl').write_text('\n'.join([
            json.dumps({'type': 'session_meta', 'payload': {'cwd': str(self.tmp), 'timestamp': iso_now}}),
            tot(100), tot(400)]) + '\n')
        saved = os.environ.get('HOME')
        os.environ['HOME'] = str(home)
        try:
            u = L.codex_session_usage(self.tmp, start, time.time() + 1)
        finally:
            os.environ['HOME'] = saved
        self.assertEqual(u['total'], 407)
        self.assertEqual(u['cache_read'], 200)
        self.assertEqual(u['input'], 200)

    def test_run_writes_a_usage_row_per_attempt(self):
        repo, brief = self.make_repo()
        code, out = self.run_lanes('run', '--class', 'bulk', '--cwd', str(repo), '--brief', str(brief),
                                   '--name', 'u1', '-t', '30')
        self.assertEqual(code, 0, out)
        self.assertIn('tokens unknown', out)  # agy keeps no per-run token record
        rows = [json.loads(x) for x in (L.STATE_DIR / 'usage.jsonl').read_text().splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['name'], 'u1')
        self.assertIn('usage', rows[0])

