"""The builds panel: Forgejo CI build progress, versions, status, and Cairo rendering."""
import base64
import json
import os
import socket
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import cairo

from piwnica_dashboard.collect import builds
from piwnica_dashboard.collector import DemoCollector
from piwnica_dashboard.draw import Dashboard

TOKEN = 'fake-forgejo-token-for-tests'  # nigdy prawdziwy klucz

RUNS_LUNETA = {
    'workflow_runs': [
        {
            'id': 31, 'title': 'v0.13.0: aktualizacje z Forgejo z fallbackiem na ariku.pl',
            'status': 'waiting', 'prettyref': 'v0.13.0', 'workflow_id': 'release.yml',
            'created': '2026-10-10T01:24:37+02:00', 'started': '1970-01-01T01:00:00+01:00',
            'stopped': '1970-01-01T01:00:00+01:00', 'commit_sha': '3a69884b4913f8bf79fc783db179b48ecbf511b9',
        },
        {
            'id': 30, 'title': 'v0.13.0: aktualizacje z Forgejo z fallbackiem na ariku.pl',
            'status': 'running', 'prettyref': 'v0.13.0', 'workflow_id': 'ci.yml',
            'created': '2026-10-10T01:24:37+02:00', 'started': '2026-10-10T02:01:22+02:00',
            'stopped': '1970-01-01T01:00:00+01:00', 'commit_sha': '3a69884b4913f8bf79fc783db179b48ecbf511b9',
        },
    ]
}

JOBS_RUN30 = [
    {'id': 34, 'run_id': 30, 'name': 'test', 'status': 'running'}
]


class TestBuildsCollector(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.token_file = os.path.join(self.dir, 'forgejo.token')

    def test_read_token(self):
        self.assertIsNone(builds.read_token(self.token_file))
        with open(self.token_file, 'w') as f:
            f.write(TOKEN)
        self.assertEqual(builds.read_token(self.token_file), TOKEN)

    def test_no_token_returns_error(self):
        col = builds.BuildsCollector('https://git.ariku.pl', self.token_file, background=False)
        self.assertEqual(col.sample(), {'error': 'no token'})

    def test_fetch_builds_success(self):
        with open(self.token_file, 'w') as f:
            f.write(TOKEN)

        def mock_fetch(url, headers, timeout=5):
            if '/tags' in url:
                if 'luneta' in url:
                    return [{'name': 'v0.13.0'}]
                return []
            if '/runs/30/jobs' in url:
                return JOBS_RUN30
            if '/actions/runs' in url:
                if 'luneta' in url:
                    return RUNS_LUNETA
                if 'afterlife' in url:
                    return {
                        'workflow_runs': [{
                            'id': 37, 'title': 'radar live', 'status': 'waiting',
                            'prettyref': 'main', 'workflow_id': 'ci.yml',
                            'created': '2026-10-10T01:53:58+02:00',
                            'started': '1970-01-01T01:00:00+01:00',
                            'stopped': '1970-01-01T01:00:00+01:00',
                            'commit_sha': '85e103ed112233',
                        }]
                    }
                if 'companion_app' in url:
                    return {
                        'workflow_runs': [{
                            'id': 21, 'title': 'android setup', 'status': 'failure',
                            'prettyref': 'ci/forgejo-android', 'workflow_id': 'android.yml',
                            'created': '2026-10-09T21:44:16+02:00',
                            'started': '2026-10-09T22:22:43+02:00',
                            'stopped': '2026-10-09T23:42:11+02:00',
                            'commit_sha': '651d28bf998877',
                        }]
                    }
            if '/contents/package.json' in url and 'afterlife' in url:
                return {'content': base64.b64encode(json.dumps({'version': '1.0.0'}).encode()).decode()}
            if '/contents/app/build.gradle.kts' in url and 'companion_app' in url:
                gradle = 'versionCode = 7\nversionName = "0.5.0"\n'
                return {'content': base64.b64encode(gradle.encode()).decode()}
            return {}

        col = builds.BuildsCollector('https://git.ariku.pl', self.token_file,
                                     repos=['afterlife', 'luneta', 'companion_app'],
                                     background=False, fetch=mock_fetch, clock=lambda: 1791590500.0)
        res = col.sample()
        self.assertIsNone(res.get('error'))
        self.assertEqual(res['total'], 3)
        self.assertEqual(res['active'], 2)

        items = {it['repo']: it for it in res['items']}
        self.assertEqual(items['luneta']['version'], 'v0.13.0')
        self.assertEqual(items['luneta']['status'], 'running')
        self.assertEqual(items['luneta']['job'], 'test')
        self.assertEqual(items['luneta']['queued_runs'], 1)

        self.assertEqual(items['afterlife']['version'], 'v1.0.0')
        self.assertEqual(items['afterlife']['status'], 'waiting')

        self.assertEqual(items['companion_app']['version'], 'v0.5.0')
        self.assertEqual(items['companion_app']['status'], 'failure')

    def test_online_runners_drops_offline(self):
        doc = [
            {'name': 'lxc-runner', 'status': 'idle', 'labels': ['ubuntu-latest', 'deploy']},
            {'name': 'ariku-pc', 'status': 'offline', 'labels': ['ubuntu-latest']},
            {'name': 'zz-runner', 'status': 'active'},
        ]
        self.assertEqual(builds.online_runners(doc), [
            {'name': 'zz-runner', 'status': 'active'},
            {'name': 'proxmox', 'status': 'idle'},
        ])
        self.assertEqual(builds.online_runners({'runners': []}), [])
        self.assertEqual(builds.online_runners(None), [])

    def test_runners_fallback_and_unknown(self):
        with open(self.token_file, 'w') as f:
            f.write(TOKEN)

        def admin_forbidden(url, headers, timeout=5):
            if '/admin/actions/runners' in url:
                raise OSError('HTTP 403')
            if '/user/actions/runners' in url:
                return [{'name': 'ariku-pc', 'status': 'active'}]
            return {}

        col = builds.BuildsCollector('https://git.ariku.pl', self.token_file, repos=['luneta'],
                                     background=False, fetch=admin_forbidden, clock=lambda: 1000.0)
        self.assertEqual(col.sample()['runners'], [{'name': 'ariku-pc', 'status': 'active'}])

        def all_forbidden(url, headers, timeout=5):
            if 'runners' in url:
                raise OSError('HTTP 403')
            return {}

        col = builds.BuildsCollector('https://git.ariku.pl', self.token_file, repos=['luneta'],
                                     background=False, fetch=all_forbidden, clock=lambda: 1000.0)
        self.assertIsNone(col.sample()['runners'])

    def test_api_error_handled_gracefully(self):
        with open(self.token_file, 'w') as f:
            f.write(TOKEN)

        def mock_error(url, headers, timeout=5):
            raise OSError('Connection refused')

        col = builds.BuildsCollector('https://git.ariku.pl', self.token_file,
                                     repos=['luneta'],
                                     background=False, fetch=mock_error, clock=lambda: 1000.0)
        res = col.sample()
        self.assertEqual(len(res['items']), 1)
        self.assertEqual(res['items'][0]['status'], 'error')


BASE = 'https://git.example'
T0 = 1800000000.0


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def job(jid, run, repo='gra', status='waiting', name='test', runs_on=('ubuntu-latest',), **more):
    return dict({'id': jid, 'run_id': run, 'attempt': 1, 'repo_id': 5, 'owner_id': 1, 'name': name, 'needs': None,
                 'runs_on': list(runs_on), 'task_id': 0, 'status': status,
                 'html_url': f'{BASE}/ktos/{repo}/actions/runs/{run + 100}/jobs/0/attempt/1'}, **more)


class TestQueue(unittest.TestCase):
    """What runs and waits in every repository, not only in the monitored ones."""

    def setUp(self):
        self.now, self.asked = T0, []
        self.jobs, self.runs, self.runners = [], {}, [
            {'name': 'a', 'status': 'active', 'owner_id': 0, 'repo_id': 0, 'labels': ['ubuntu-latest:docker://node']},
            {'name': 'b', 'status': 'offline', 'owner_id': 0, 'repo_id': 0, 'labels': ['deploy']}]
        self.admin = True
        self.col = builds.BuildsCollector(BASE, '/nonexistent', repos=[], interval=0, background=False,
                                          fetch=self.fetch, clock=lambda: self.now)
        self.col.token = TOKEN

    def fetch(self, url, headers, timeout=5):
        path = url.removeprefix(f'{BASE}/api/v1/')
        self.asked.append(path)
        if path.startswith('admin/') and not self.admin:
            raise OSError('HTTP 403')
        if path.endswith('actions/runners/jobs'):
            return self.jobs
        if path.endswith('actions/runners'):
            return self.runners
        run = self.runs.get(int(path.rsplit('/', 1)[1]))
        if run is None:
            raise OSError('HTTP 500')
        return run

    def run_doc(self, created, started=None, updated=None, ref='main'):
        return {'prettyref': ref, 'created': stamp(created), 'started': stamp(started) if started else None,
                'updated': stamp(updated or created)}

    def queue(self):
        return self.col.sample()['queue']

    def test_running_first_then_the_longest_waiting(self):
        self.jobs = [job(3, 3), job(2, 2, 'strona'), job(1, 1, status='running')]
        self.runs = {1: self.run_doc(T0 - 900, T0 - 300, T0 - 290), 2: self.run_doc(T0 - 600, ref='#7'), 3: self.run_doc(T0 - 60)}
        q = self.queue()
        self.assertEqual([x['id'] for x in q], [1, 2, 3])
        self.assertEqual([T0 - x['since'] for x in q], [300, 600, 60])
        self.assertEqual((q[1]['repo'], q[1]['ref'], q[1]['run'], q[1]['link']),
                         ('strona', '#7', 102, f'{BASE}/ktos/strona/actions/runs/102'))

    def test_a_job_that_waited_for_others_does_not_count_their_time(self):
        self.jobs = [job(1, 1, name='deploy', needs=['build'])]
        self.runs = {1: self.run_doc(T0 - 3600, T0 - 3000, T0 - 120)}
        self.assertEqual(self.queue()[0]['since'], T0 - 120)
        self.now += 30
        self.assertEqual(self.queue()[0]['since'], T0 - 120)  # it stays

    def test_a_job_that_starts_or_is_run_again_counts_anew(self):
        self.jobs, self.runs = [job(1, 1)], {1: self.run_doc(T0 - 600)}
        self.assertEqual(self.queue()[0]['since'], T0 - 600)
        self.now += 30
        self.jobs = [job(1, 1, status='running')]
        self.assertEqual(self.queue()[0]['since'], T0 + 30)
        self.now += 30
        self.jobs = [job(1, 1, attempt=2)]
        self.assertEqual(self.queue()[0]['since'], T0 + 60)

    def test_a_run_is_looked_up_once_and_forgotten_when_it_is_over(self):
        self.jobs, self.runs = [job(1, 1), job(2, 1)], {1: self.run_doc(T0)}
        self.queue()
        self.queue()
        self.assertEqual(sum(p == 'repos/ktos/gra/actions/runs/1' for p in self.asked), 1)
        self.jobs = []
        self.assertEqual(self.queue(), [])
        self.assertEqual((self.col.runs, self.col.seen), ({}, {}))

    def test_a_long_queue_fills_in_over_a_few_rounds(self):
        n = builds.NEW_RUNS + 3
        self.jobs, self.runs = [job(i, i) for i in range(1, n + 1)], {i: self.run_doc(T0 - 60) for i in range(1, n + 1)}
        self.assertEqual(sum(1 for q in self.queue() if q['ref']), builds.NEW_RUNS)
        q = self.queue()
        self.assertEqual((len(q), {x['since'] for x in q}), (n, {T0 - 60}))

    def test_a_run_that_cannot_be_read_leaves_the_job_listed(self):
        self.jobs = [job(1, 1)]
        q = self.queue()[0]
        self.assertEqual((q['ref'], q['since'], q['run']), ('', T0, 101))

    def test_no_runner_that_is_up_takes_it(self):
        self.jobs = [job(1, 1, runs_on=['deploy']), job(2, 1), job(3, 1, runs_on=['deploy'], status='running')]
        self.runs = {1: self.run_doc(T0)}
        self.assertEqual({q['id']: q['stuck'] for q in self.queue()}, {1: True, 2: False, 3: None})
        self.runners[0]['repo_id'] = 99  # kept for another repository
        self.assertTrue(all(q['stuck'] for q in self.queue() if q['status'] == 'waiting'))

    def test_without_the_whole_list_of_runners_nothing_is_called_stuck(self):
        self.admin = False
        self.jobs, self.runs = [job(1, 1, runs_on=['deploy'])], {1: self.run_doc(T0)}
        self.assertIsNone(self.queue()[0]['stuck'])

    def test_an_unreadable_queue_is_not_an_empty_one(self):
        self.jobs = {'message': 'x'}
        self.assertIsNone(self.queue())
        self.jobs = None  # Forgejo writes an empty list this way
        self.assertEqual(self.queue(), [])

    def test_a_link_to_another_server_is_left_out(self):
        self.jobs = [job(1, 1, html_url='https://inny.example/ktos/gra/actions/runs/5/jobs/0')]
        self.assertIsNone(self.queue()[0]['link'])


class TestRerun(unittest.TestCase):
    def test_only_a_clear_no_means_it_did_not_start(self):
        def rerun(e):
            return builds.rerun_build('https://git.example', 't', 'ariku/x', 5, send=mock.Mock(side_effect=e))
        for e, unsure in ((OSError('HTTP 404'), None), (ConnectionRefusedError(), None), (socket.gaierror(), None),
                          (OSError('HTTP 502'), True), (TimeoutError('timed out'), True), (ConnectionResetError(), True)):
            self.assertEqual(rerun(e).get('unsure'), unsure, e)
        self.assertIn('uprawnień', rerun(OSError('HTTP 403'))['error'])


class TestBuildsDraw(unittest.TestCase):
    def render(self, data):
        c = DemoCollector()
        c.data = dict(c.data, builds=data)
        dash = Dashboard({'builds': (0, 0, 360, 210)}, c)
        dash.render()
        return dash

    def test_drawing_all_states(self):
        for data in (
            DemoCollector().data['builds'],
            {'error': 'no token'},
            {'error': 'HTTP 500 Server Error'},
            {'items': []},
            {'items': [
                {'name': 'Luneta', 'version': 'v0.13.0', 'status': 'running', 'pct': None,
                 'elapsed': 300, 'workflow': 'ci.yml', 'job': 'test', 'queued_runs': 1},
                {'name': 'Afterlife', 'version': 'v1.0.0', 'status': 'waiting', 'pct': 0,
                 'queued_time': 600, 'workflow': 'ci.yml', 'job': 'build', 'queued_runs': 0},
                {'name': 'Companion (Android)', 'version': 'v0.5.0', 'status': 'success', 'pct': 100,
                 'duration': 1800, 'age': 400, 'workflow': 'android.yml', 'job': 'build'},
            ], 'active': 2, 'total': 3, 'age': 10},
            {'items': [{'name': 'Luneta', 'status': 'running', 'pct': None, 'elapsed': 30}],
             'runners': [{'name': 'ariku-pc', 'status': 'active'}, {'name': 'proxmox', 'status': 'idle'}]},
            {'items': [{'name': 'Luneta', 'status': 'waiting', 'pct': 0}], 'runners': []},
            {'items': [{'name': 'Luneta', 'status': 'success', 'pct': 100}], 'runners': [], 'queue': [
                {'id': i, 'repo': 'bardzo-dluga-nazwa-repozytorium', 'job': 'test', 'ref': 'feat/1-dluga-nazwa-galezi',
                 'status': 'waiting' if i else 'running', 'since': 0, 'runs_on': ['ubuntu-latest'], 'stuck': i == 2}
                for i in range(20)]},
        ):
            dash = self.render(data)
            self.assertIsInstance(dash.cache, cairo.ImageSurface)


if __name__ == '__main__':
    unittest.main()
