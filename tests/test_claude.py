"""The Claude limits panel: the /api/oauth/usage view, the credentials file and the token never leaking."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import cairo

from piwnica_dashboard.collect import claude
from piwnica_dashboard.collector import DemoCollector
from piwnica_dashboard.draw import Dashboard

TOKEN = 'sk-ant-oat01-' + 'x' * 60
# the shape api.anthropic.com returned on 2026-10-10, trimmed
DOC = {
    'five_hour': {'utilization': 51.0, 'resets_at': '2026-10-10T04:40:00.200152+00:00'},
    'seven_day': {'utilization': 52.0, 'resets_at': '2026-10-15T21:00:00.200173+00:00'},
    'seven_day_opus': None,
    'extra_usage': {'is_enabled': False, 'monthly_limit': None, 'used_credits': None, 'utilization': None},
    'limits': [
        {'kind': 'session', 'group': 'session', 'percent': 51, 'severity': 'normal',
         'resets_at': '2026-10-10T04:40:00.200152+00:00'},
        {'kind': 'weekly_all', 'group': 'weekly', 'percent': 52, 'severity': 'normal',
         'resets_at': '2026-10-15T21:00:00.200173+00:00'},
    ],
    'seven_day_breakdown': {'rows': [{'key': 'chat', 'display_name': 'Chats', 'percent': 0},
                                     {'key': 'cowork', 'display_name': 'Cowork', 'percent': 1},
                                     {'key': 'claude_code', 'display_name': 'Claude Code', 'percent': 99}]},
}
# `agy usage --json`, trimmed (the local Antigravity CLI T3 Code uses)
AGY_USAGE = {'status': 'SUCCESS', 'response': '', 'command': {'name': 'usage', 'data': {'groups': [
    {'name': 'Gemini Models', 'buckets': [
        {'window': 'weekly', 'remaining_fraction': 0.94, 'reset_time': '2026-12-19T01:24:29Z'},
        {'window': '5h', 'remaining_fraction': 0.75, 'reset_time': '2026-12-12T06:24:29Z'}]},
    {'name': 'Claude and GPT models', 'buckets': [
        {'window': 'weekly', 'remaining_fraction': 1.0},
        {'window': '5h', 'remaining_fraction': 1.0}]},
]}}}


class TestView(unittest.TestCase):
    def test_limits(self):
        v = claude.view(DOC, 1000.0, 990.0)
        self.assertEqual([(l['label'], l['pct']) for l in v['limits']], [('5h session', 51.0), ('week', 52.0)])
        self.assertEqual(v['limits'][0]['resets_at'], datetime(2026, 10, 10, 4, 40, 0, 200152, timezone.utc).timestamp())
        self.assertEqual(v['breakdown'], [{'name': 'Claude Code', 'pct': 99.0}, {'name': 'Cowork', 'pct': 1.0}])
        self.assertEqual((v['extra'], v['age']), (None, 10.0))

    def test_older_response_without_limits(self):
        doc = dict(DOC, limits=None, seven_day_sonnet={'utilization': 7, 'resets_at': None})
        v = claude.view(doc, 0)
        self.assertEqual([l['label'] for l in v['limits']], ['5h session', 'week', 'week sonnet'])

    def test_extra_usage_and_unknown_kind(self):
        doc = {'limits': [{'kind': 'weekly_scoped', 'percent': 95, 'severity': 'warning'}],
               'extra_usage': {'is_enabled': True, 'utilization': 40, 'used_credits': 20.0, 'monthly_limit': 50,
                               'currency': 'USD'}}
        v = claude.view(doc, 0)
        self.assertEqual(v['limits'][0]['label'], 'week scoped')
        self.assertEqual(v['extra'], {'pct': 40.0, 'used': 20.0, 'limit': 50.0, 'currency': 'USD'})

    def test_weekly_scoped_names_the_model_and_its_share(self):
        doc = {'limits': [
            {'kind': 'weekly_scoped', 'percent': 28, 'percent_precise': 28.4, 'severity': 'normal',
             'scope': 'claude-sonnet-4-5-20250929'},
            {'kind': 'weekly_scoped', 'percent': 3, 'severity': 'normal', 'scope': {'model': 'opus'}},
            {'kind': 'weekly_scoped', 'percent': 5, 'scope': {'model': {'id': None, 'display_name': 'Sonnet'}}}],
            'weekly_scoped_shares': [{'limit_index': 0, 'used_percent_of_weekly': 14,
                                      'allowance_percent_of_weekly': 50}]}
        v = claude.view(doc, 0)
        self.assertEqual([l['label'] for l in v['limits']], ['week sonnet-4-5', 'week opus', 'week sonnet'])
        self.assertEqual(v['limits'][0]['pct'], 28.4)
        self.assertEqual(v['limits'][0]['share'], {'used': 14.0, 'allowance': 50.0})
        self.assertNotIn('share', v['limits'][1])

    def test_antigravity_accounts_228_and_228_2(self):
        proxy_doc = {
            'accounts': [
                {'name': '228', 'groups': [
                    {'displayName': 'Gemini Models', 'buckets': [
                        {'window': 'weekly', 'remainingFraction': 0.88, 'resetTime': '2026-10-16T23:00:00Z'},
                        {'window': '5h', 'remainingFraction': 0.91, 'resetTime': '2026-10-12T22:00:00Z'}]},
                    {'displayName': 'Claude and GPT models', 'buckets': [
                        {'window': 'weekly', 'remainingFraction': 1.0, 'resetTime': '2026-10-19T21:00:00Z'},
                        {'window': '5h', 'remainingFraction': 1.0, 'resetTime': '2026-10-13T02:00:00Z'}]}]},
                {'name': '228-2', 'groups': [
                    {'displayName': 'Gemini Models', 'buckets': [
                        {'window': 'weekly', 'remainingFraction': 0.75, 'resetTime': '2026-10-16T23:00:00Z'},
                        {'window': '5h', 'remainingFraction': 0.60, 'resetTime': '2026-10-12T22:00:00Z'}]},
                    {'displayName': 'Claude and GPT models', 'buckets': [
                        {'window': 'weekly', 'remainingFraction': 0.90, 'resetTime': '2026-10-19T21:00:00Z'},
                        {'window': '5h', 'remainingFraction': 0.95, 'resetTime': '2026-10-13T02:00:00Z'}]}]},
            ]
        }
        lims, err = claude.antigravity_view(proxy_doc)
        self.assertIsNone(err)
        self.assertEqual(
            [(l['group'], l['short_label'], l['pct'], l['pool']) for l in lims],
            [('Antigravity 228', 'gemini 5h', 9.0, 'gemini'),
             ('Antigravity 228', 'gemini week', 12.0, 'gemini'),
             ('Antigravity 228', 'opus 5.5 5h', 0.0, 'claude'),
             ('Antigravity 228', 'opus 5.5 wk', 0.0, 'claude'),
             ('Antigravity 228-2', 'gemini 5h', 40.0, 'gemini'),
             ('Antigravity 228-2', 'gemini week', 25.0, 'gemini'),
             ('Antigravity 228-2', 'opus 5.5 5h', 5.0, 'claude'),
             ('Antigravity 228-2', 'opus 5.5 wk', 10.0, 'claude')],
        )
        claude_lims, _ = claude.antigravity_view(proxy_doc, pool='claude')
        self.assertEqual([(l['group'], l['label'], l['pct'], l['pool']) for l in claude_lims],
                         [('Antigravity 228', 'opus 5.5 5h', 0.0, 'claude'),
                          ('Antigravity 228', 'opus 5.5 wk', 0.0, 'claude'),
                          ('Antigravity 228-2', 'opus 5.5 5h', 5.0, 'claude'),
                          ('Antigravity 228-2', 'opus 5.5 wk', 10.0, 'claude')])

    def test_antigravity_account_error_keeps_the_other_account(self):
        doc = {'accounts': [
            {'name': '228', 'error': 'HTTP 401'},
            {'name': '228-2', 'groups': [{'displayName': 'Gemini Models', 'buckets': [
                {'window': '5h', 'remainingFraction': 0.9, 'resetTime': '2026-10-12T22:00:00Z'}]}]}]}
        lims, err = claude.antigravity_view(doc)
        self.assertEqual([(l['group'], l['pct']) for l in lims], [('Antigravity 228-2', 10.0)])
        self.assertEqual(err, '228: HTTP 401')

    def test_antigravity_gemini_from_models(self):
        claude_grp = {'displayName': 'Claude and GPT models', 'buckets': [
            {'window': 'weekly', 'remainingFraction': 0, 'resetTime': '2026-10-19T22:00:00Z'},
            {'window': '5h', 'remainingFraction': 1, 'resetTime': '2026-10-17T01:00:00Z'}]}
        doc = {'accounts': [
            {'name': '228', 'groups': [claude_grp],
             'models': {'gemini-3.8-flash-tiered': {'remainingFraction': 0.9, 'resetTime': '2026-10-16T21:00:00Z'}}},
            {'name': '228-2', 'groups': [claude_grp],
             'models': {'gemini-3.8-flash-tiered': {'remainingFraction': 0.6, 'resetTime': '2026-10-16T21:00:00Z'}}},
        ]}
        lims, err = claude.antigravity_view(doc)
        self.assertIsNone(err)
        self.assertEqual([(l['group'], l['label'], l['pct'], l['pool']) for l in lims],
                         [('Antigravity 228', 'gemini 3.8', 10.0, 'gemini'),
                          ('Antigravity 228', 'opus 5.5 5h', 0.0, 'claude'),
                          ('Antigravity 228', 'opus 5.5 wk', 100.0, 'claude'),
                          ('Antigravity 228-2', 'gemini 3.8', 40.0, 'gemini'),
                          ('Antigravity 228-2', 'opus 5.5 5h', 0.0, 'claude'),
                          ('Antigravity 228-2', 'opus 5.5 wk', 100.0, 'claude')])

    def test_resolve_proxy_host(self):
        p = os.path.join(tempfile.mkdtemp(), 'settings.json')
        with open(p, 'w') as f:
            json.dump({'env': {'ARIKU_GEMINI_URL': 'http://proxy.example.test:8320'}}, f)
        self.assertEqual(claude.resolve_proxy_host('auto', settings_path=p, env={}), 'proxy.example.test')
        self.assertEqual(claude.resolve_proxy_host('custom.host', settings_path=p, env={}), 'custom.host')
        self.assertIsNone(claude.resolve_proxy_host('', settings_path=p, env={}))

    def test_local_antigravity_usage(self):
        class R:
            returncode, stdout, stderr = 0, json.dumps(AGY_USAGE), ''
        doc = claude.scan_local_antigravity('/usr/bin/agy', runner=lambda *a, **k: R())
        lims, err = claude.antigravity_view(doc)
        self.assertIsNone(err)
        self.assertEqual(
            [(l['group'], l['short_label'], l['pct']) for l in lims],
            [('Antigravity t3', 'gemini 5h', 25.0), ('Antigravity t3', 'gemini week', 6.0),
             ('Antigravity t3', 'opus 5.5 5h', 0.0), ('Antigravity t3', 'opus 5.5 wk', 0.0)],
        )

    def test_local_antigravity_errors(self):
        class Fail:
            returncode, stdout, stderr = 1, '', 'not logged in'
        with self.assertRaises(OSError) as cm:
            claude.scan_local_antigravity('/usr/bin/agy', runner=lambda *a, **k: Fail())
        self.assertIn('not logged in', str(cm.exception))
        no_groups = {'status': 'FAILED', 'response': 'quota unavailable'}
        class NoGroups:
            returncode, stdout, stderr = 0, json.dumps(no_groups), ''
        with self.assertRaises(OSError) as cm:
            claude.scan_local_antigravity('/usr/bin/agy', runner=lambda *a, **k: NoGroups())
        self.assertIn('quota unavailable', str(cm.exception))

    def test_resolve_antigravity_cli(self):
        p = os.path.join(tempfile.mkdtemp(), 'agy')
        open(p, 'w').close()
        os.chmod(p, 0o755)
        self.assertEqual(claude.resolve_antigravity_cli(p), p)
        self.assertIsNone(claude.resolve_antigravity_cli(''))
        self.assertIsNone(claude.resolve_antigravity_cli(os.path.join(tempfile.mkdtemp(), 'missing')))
        with mock.patch.object(claude, 'LOCAL_AGY_PATHS', ()):
            self.assertIsNone(claude.resolve_antigravity_cli('auto', env={'PATH': '/nonexistent'}))

    def test_codex_and_status_cache_limits(self):
        codex_doc = {'rate_limit': {'limit_reached': False,
                                    'primary_window': {'used_percent': 2, 'limit_window_seconds': 2592000, 'reset_at': 1794433141},
                                    'secondary_window': None}}
        self.assertEqual(claude.codex_view(codex_doc), [
            {'kind': 'chatgpt_primary', 'label': 'chatgpt', 'short_label': '30d', 'group': 'ChatGPT',
             'pct': 2.0, 'severity': 'normal', 'resets_at': 1794433141.0}
        ])
        cache_doc = {'usageData': {'utilization5h': 0.47, 'utilization7d': 0.93, 'reset5hAt': 1791846600, 'reset7dAt': 1792098000}}
        self.assertEqual([(l['label'], l['pct'], l['severity']) for l in claude.status_cache_limits(cache_doc)],
                         [('5h session', 47.0, 'normal'), ('week', 93.0, 'critical')])


class TestCollector(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), '.credentials.json')
        self.now = 1000.0

    def write(self, expires_at=2000.0):
        with open(self.path, 'w') as f:
            json.dump({'claudeAiOauth': {'accessToken': TOKEN, 'refreshToken': 'r', 'expiresAt': expires_at * 1000,
                                         'subscriptionType': 'max'}}, f)

    def collector(self, fetch):
        return claude.ClaudeCollector(self.path, background=False, fetch=fetch, clock=lambda: self.now)

    def test_no_credentials(self):
        self.assertEqual(self.collector(lambda *a, **k: DOC).sample(), {'error': 'no credentials'})

    def test_fetch_with_the_token(self):
        self.write()
        calls = []
        v = self.collector(lambda url, h, **kw: calls.append((url, h)) or DOC).sample()
        self.assertEqual(calls[0][0], 'https://api.anthropic.com/api/oauth/usage')
        self.assertEqual(calls[0][1]['Authorization'], f'Bearer {TOKEN}')
        self.assertEqual((v['plan'], v['error'], len(v['limits'])), ('max', None, 2))
        with open(self.path) as f:
            self.assertIn('"refreshToken": "r"', f.read())  # the file is never rewritten

    def test_expired_token_is_not_sent(self):
        self.write(expires_at=500.0)
        calls = []
        v = self.collector(lambda *a, **k: calls.append(a) or DOC).sample()
        self.assertEqual((calls, v['error']), ([], claude.EXPIRED))

    def test_401_and_errors_never_show_the_token(self):
        self.write()
        def fail(url, h, **kw):
            raise OSError(f'HTTP 500 bad {h["Authorization"]}')
        v = self.collector(fail).sample()
        self.assertNotIn(TOKEN, v['error'])
        def unauthorized(url, h, **kw):
            raise OSError('HTTP 401 token expired')
        self.assertEqual(self.collector(unauthorized).sample()['error'], claude.EXPIRED)

    def test_failed_refresh_keeps_the_numbers(self):
        self.write()
        docs = [DOC]
        def fetch(url, h, **kw):
            if not docs:
                raise OSError('HTTP 429')
            return docs.pop()
        c = self.collector(fetch)
        c.sample()
        self.now += 120
        v = c.sample()
        self.assertEqual((len(v['limits']), v['error']), (2, 'HTTP 429'))

    def test_429_backs_off_and_recovers(self):
        self.write(expires_at=1e9)
        calls, fail = [], [True]
        def fetch(url, h, **kw):
            calls.append(self.now)
            if fail[0]:
                raise OSError('HTTP 429 rate_limit_error')
            return DOC
        c = self.collector(fetch)
        for _ in range(40):  # 40 min of samples, one per minute
            c.sample()
            self.now += 60
        self.assertLess(len(calls), 10)
        self.assertLessEqual(c.poller.interval, claude.MAX_BACKOFF)
        fail[0] = False
        self.now += claude.MAX_BACKOFF
        c.sample()
        self.assertEqual((c.poller.fails, c.sample()['error']), (0, None))
        self.assertEqual(c.poller.interval, claude.MAX_BACKOFF)  # the pace that got an answer stays …
        for _ in range(5):
            self.now += claude.CALM
            c.sample()
        self.assertEqual(c.poller.interval, c.interval)  # … and after calm hours it is back to normal

    def test_pace_settles_where_the_endpoint_answers(self):
        self.write(expires_at=1e9)
        asked, refused = [-1e9], []
        def fetch(url, h, **kw):  # refuses requests closer together than 100 s
            gap = self.now - asked[-1]
            asked.append(self.now)
            if gap < 100:
                refused.append(self.now)
                raise OSError('HTTP 429 rate_limit_error')
            return DOC
        c = self.collector(fetch)
        for _ in range(24 * 60):  # a day, sampled every minute
            c.sample()
            self.now += 60
        self.assertLessEqual(len(refused), 24)  # was 480: one after every answer
        self.assertGreater(len(asked), 600)  # and still about every two minutes

    def test_window_past_its_reset_shows_zero(self):
        doc = {'limits': [{'kind': 'session', 'percent': 100, 'severity': 'critical',
                           'resets_at': '2026-01-01T00:00:00Z'}]}
        lim = claude.view(doc, datetime(2026, 1, 1, 1, tzinfo=timezone.utc).timestamp())['limits'][0]
        self.assertEqual((lim['pct'], lim['severity'], lim['resets_at']), (0.0, 'normal', None))

    def test_collector_adds_the_local_antigravity_cli(self):
        self.write()
        local_doc = {'accounts': [{'name': 't3', 'groups': [
            {'displayName': 'Gemini Models', 'buckets': [{'window': '5h', 'remainingFraction': 0.8}]},
            {'displayName': 'Claude and GPT models',
             'buckets': [{'window': 'weekly', 'remainingFraction': 0.9}]}]}]}
        c = claude.ClaudeCollector(
            self.path, background=False, fetch=lambda *a, **k: DOC, clock=lambda: self.now,
            antigravity_cli=sys.executable, local_fetch=lambda binary: local_doc)
        v = c.sample()
        self.assertEqual([(l['group'], l['short_label'], l['pct']) for l in v['limits']],
                         [('Claude', '5h session', 51.0), ('Claude', 'week', 52.0),
                          ('Antigravity t3', 'gemini 5h', 20.0), ('Antigravity t3', 'opus 5.5 wk', 10.0)])
        self.assertIsNone(v['error'])

    def test_collector_keeps_228_and_228_2_on_separate_rows(self):
        self.write()
        codex_path = os.path.join(tempfile.mkdtemp(), 'auth.json')
        with open(codex_path, 'w') as f:
            json.dump({'tokens': {'access_token': 'tok-gpt', 'account_id': 'acc-1'}}, f)
        proxy_doc = {
            'accounts': [
                {'name': '228', 'groups': [
                    {'displayName': 'Gemini Models', 'buckets': [
                        {'window': '5h', 'remainingFraction': 0.85, 'resetTime': '2026-10-12T22:00:00Z'},
                        {'window': 'weekly', 'remainingFraction': 0.80, 'resetTime': '2026-10-16T23:00:00Z'}]},
                    {'displayName': 'Claude and GPT models', 'buckets': [
                        {'window': '5h', 'remainingFraction': 1.0, 'resetTime': '2026-10-13T03:00:00Z'},
                        {'window': 'weekly', 'remainingFraction': 0.95, 'resetTime': '2026-10-19T22:00:00Z'}]}]},
                {'name': '228-2', 'groups': [
                    {'displayName': 'Gemini Models', 'buckets': [
                        {'window': '5h', 'remainingFraction': 0.90, 'resetTime': '2026-10-12T22:00:00Z'},
                        {'window': 'weekly', 'remainingFraction': 0.70, 'resetTime': '2026-10-16T23:00:00Z'}]},
                    {'displayName': 'Claude and GPT models', 'buckets': [
                        {'window': '5h', 'remainingFraction': 0.98, 'resetTime': '2026-10-13T03:00:00Z'},
                        {'window': 'weekly', 'remainingFraction': 0.92, 'resetTime': '2026-10-19T22:00:00Z'}]}]},
            ]
        }
        c = claude.ClaudeCollector(
            self.path, background=False, fetch=lambda url, *a, **k: (
                {'rate_limit': {'primary_window': {'used_percent': 5, 'limit_window_seconds': 2592000, 'reset_at': 2000}}}
                if 'chatgpt.com' in url else DOC),
            clock=lambda: self.now,
            proxy_host='proxy.example.test', proxy_fetch=lambda host, **kw: proxy_doc,
            codex_credentials=codex_path,
        )
        v = c.sample()
        self.assertEqual(
            [(l['group'], l['label'], l['pct']) for l in v['limits']],
            [('Claude', '5h session', 51.0), ('Claude', 'week', 52.0),
             ('Antigravity 228', 'gemini 5h', 15.0), ('Antigravity 228', 'gemini week', 20.0),
             ('Antigravity 228', 'opus 5.5 5h', 0.0), ('Antigravity 228', 'opus 5.5 wk', 5.0),
             ('Antigravity 228-2', 'gemini 5h', 10.0), ('Antigravity 228-2', 'gemini week', 30.0),
             ('Antigravity 228-2', 'opus 5.5 5h', 2.0), ('Antigravity 228-2', 'opus 5.5 wk', 8.0),
             ('ChatGPT', 'chatgpt', 5.0)],
        )
        self.assertIsNone(v['error'])


class TestDraw(unittest.TestCase):
    def test_states_render(self):
        for data in (DemoCollector().data['claude'], {'error': 'no credentials'}, {'error': claude.EXPIRED},
                     dict(claude.view(DOC, 0), error='HTTP 429'), claude.view({}, 0)):
            for h in (110, 360):
                c = DemoCollector()
                c.data = dict(c.data, claude=data)
                dash = Dashboard({'claude': (0, 0, 380, h)}, c)
                dash.render()
                self.assertIsInstance(dash.cache, cairo.ImageSurface)


class TestCopilot(unittest.TestCase):
    DOC = {'quota_snapshots': {
        'chat': {'entitlement': 200, 'percent_remaining': 0.0, 'unlimited': False},
        'completions': {'entitlement': 2000, 'percent_remaining': 88.1, 'unlimited': False},
        'premium_interactions': {'entitlement': 0, 'percent_remaining': 0.0, 'unlimited': False}},
        'quota_reset_date_utc': '2026-11-01T00:00:00.000Z'}

    def test_view_skips_quotas_the_plan_lacks(self):
        reset = datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()
        self.assertEqual([(l['label'], round(l['pct'], 1), l['severity'], l['resets_at'])
                          for l in claude.copilot_view(self.DOC)],
                         [('copilot chat', 100.0, 'critical', reset), ('copilot completions', 11.9, 'normal', reset)])
        self.assertEqual(claude.copilot_view({'quota_snapshots': None}), [])

    def test_collector_uses_gh_token_and_hides_it_in_errors(self):
        seen = {}

        def fetch(url, headers, **kw):
            seen['auth'] = headers['Authorization']
            raise OSError('HTTP 401 for gho-secret')

        c = claude.ClaudeCollector('/nonexistent', background=False, fetch=fetch, copilot=True,
                                   gh_token=lambda: 'gho-secret')
        err = c.copilot_poller.poll().error
        self.assertEqual(seen['auth'], 'token gho-secret')
        self.assertIn('HTTP 401', err)
        self.assertNotIn('gho-secret', err)
        c = claude.ClaudeCollector('/nonexistent', background=False, fetch=lambda *a, **k: self.DOC, copilot=True,
                                   gh_token=lambda: 'gho-secret')
        self.assertEqual([l['group'] for l in c.sample()['limits']], ['Copilot', 'Copilot'])


class TestOpenCode(unittest.TestCase):
    CATALOG = {
        'deepseek-v4.1-flash-free': {'status': None, 'release_date': '2026-10-17', 'last_updated': '2026-10-17',
                                     'limit': {'context': 200000, 'output': 32000}},
        'subq-savant-1.4-free': {'status': 'beta', 'release_date': '2026-12-04', 'last_updated': '2026-12-04',
                                 'limit': {'context': 4194304, 'output': 4194304}},
        'inkling-2-small-free': {'status': 'deprecated', 'release_date': '2026-11-05', 'last_updated': '2026-11-12',
                                 'limit': {'context': 1048576, 'output': 262144}},
        'flint-40b-free': {'status': 'deprecated', 'release_date': '2026-10-21', 'last_updated': '2026-10-21',
                           'limit': {'context': 262144, 'output': 65536}},
    }

    def test_opencode_view_status_limits_and_deactivation(self):
        doc = {'local': ['opencode/deepseek-v4.1-flash-free', 'opencode/subq-savant-1.4-free', 'ollama/qwen2.5-coder:32b'],
               'catalog': self.CATALOG}
        rows = claude.opencode_view(doc, tracked=['removed-model-free'], max_deprecated=2)
        self.assertEqual(
            [(r['group'], r['short_label'], r['pct'], r['severity'], r['value']) for r in rows],
            [('OpenCode', 'deepseek-v4.1-flash', 0.0, 'normal', 'ok · 200K'),
             ('OpenCode', 'subq-savant-1.4', 0.0, 'normal', 'beta · 4M'),
             ('OpenCode', 'removed-model', 100.0, 'critical', 'inactive'),
             ('OpenCode', 'inkling-2-small', 100.0, 'critical', 'off · 2026-11-12'),
             ('OpenCode', 'flint-40b', 100.0, 'critical', 'deprecated')],
        )

    def test_scan_and_collector_opencode(self):
        proc = mock.Mock(returncode=0, stdout='opencode/deepseek-v4.1-flash-free\n', stderr='')
        res = claude.scan_opencode_models(
            '/usr/bin/opencode',
            fetch=lambda url, hdrs, **kw: {'opencode': {'models': self.CATALOG}},
            runner=lambda *a, **kw: proc,
        )
        self.assertEqual(res['local'], ['opencode/deepseek-v4.1-flash-free'])
        c = claude.ClaudeCollector('/nonexistent', background=False, opencode=True,
                                   opencode_fetch=lambda *a, **kw: res)
        sample = c.sample()
        self.assertTrue(any(l['group'] == 'OpenCode' and l['value'] == 'ok · 200K' for l in sample['limits']))


if __name__ == '__main__':
    unittest.main()
