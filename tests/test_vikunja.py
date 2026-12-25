import os
import shutil
import tempfile
import unittest
import urllib.parse

from piwnica_dashboard.collect import vikunja

NOW = 1_800_000_000.0


def iso(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S+00:00')


class TestVikunja(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='piwnica-repos-')
        for name in ('Luneta', 'piwnica', 'notes'):
            os.makedirs(os.path.join(self.dir, name, '.git' if name != 'notes' else 'x'))
        self.index = vikunja.repo_index(self.dir, {'wise-one-live2d': '/mnt/live2d'})

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_repo_index_has_git_repos_and_the_map(self):
        self.assertEqual(sorted(self.index), ['luneta', 'piwnica', 'wise-one-live2d'])
        self.assertEqual(self.index['wise-one-live2d'], '/mnt/live2d')

    def test_skipped_repos_are_left_out(self):
        self.assertEqual(sorted(vikunja.repo_index(self.dir, skip=['LUNETA'])), ['piwnica'])

    def test_taker_from_the_description(self):
        d = '<p><strong>Kto bierze:</strong> sesja w repo Luneta (ariku-pc). Reszta opisu.</p>'
        self.assertEqual(vikunja.taker(d, self.index, 'ariku-pc'), ('Luneta', os.path.join(self.dir, 'Luneta')))
        # another host, the owner first, a repo not here, no field at all
        self.assertIsNone(vikunja.taker(d, self.index, 'felix-pc'))
        self.assertIsNone(vikunja.taker('Kto bierze: właściciel generuje, potem sesja w repo Luneta', self.index, 'ariku-pc'))
        self.assertIsNone(vikunja.taker('Kto bierze: sesja w repo afterlife', self.index, 'ariku-pc'))
        self.assertIsNone(vikunja.taker('Zrobić coś', self.index, 'ariku-pc'))
        # no host named: any host
        self.assertEqual(vikunja.taker('Kto bierze: sesja w repo piwnica.', self.index, 'x')[0], 'piwnica')

    def test_taken_until_handed_back(self):
        self.assertFalse(vikunja.taken([]))
        took = {'comment': '<p>biorę: sesja 1, ariku-pc</p>', 'created': '2026-12-01T10:00:00Z'}
        back = {'comment': 'oddaję: brak czasu', 'created': '2026-12-02T10:00:00Z'}
        other = {'comment': 'wynik: zrobione połowicznie', 'created': '2026-12-03T10:00:00Z'}
        self.assertTrue(vikunja.taken([took, other]))
        self.assertFalse(vikunja.taken([back, took]))  # sorted by time: handed back after it was taken

    def test_due_items_soonest_first_without_old_clutter(self):
        tasks = [{'id': 1, 'title': 'later', 'due_date': iso(NOW + 86400)},
                 {'id': 2, 'title': 'late', 'due_date': iso(NOW - 3600), 'priority': 3},
                 {'id': 3, 'title': 'ancient', 'due_date': iso(NOW - 90 * 86400)},
                 {'id': 4, 'title': 'no date', 'due_date': '0001-01-01T00:00:00Z'}]
        out = vikunja.due_items(tasks, NOW)
        self.assertEqual([(d['id'], d['overdue']) for d in out], [(2, True), (1, False)])

    def test_collector_reads_due_and_candidates_with_the_token(self):
        calls = []
        desc = 'Kto bierze: sesja w repo piwnica (ariku-pc)'

        def fetch(url, headers=None, timeout=None):
            calls.append((url, headers))
            u = urllib.parse.urlsplit(url)
            q = dict(urllib.parse.parse_qsl(u.query))
            if u.path.endswith('/comments'):
                return [{'comment': 'biorę: sesja 9', 'created': 'x'}] if '/tasks/11/' in u.path else []
            if q.get('s') == 'Kto bierze':
                self.assertEqual((q.get('sort_by'), q.get('order_by')), ('priority', 'desc'))
                return [{'id': 10, 'title': 'low', 'priority': 0, 'description': desc, 'updated': 'u10'},
                        {'id': 11, 'title': 'taken', 'priority': 5, 'description': desc},
                        {'id': 12, 'title': 'high', 'priority': 3, 'description': desc, 'updated': 'u12'},
                        {'id': 13, 'title': 'elsewhere', 'priority': 9, 'description': 'Kto bierze: sesja w repo nowhere'}]
            self.assertIn('due_date < now+2d', q['filter'])
            self.assertIn('due_date > now-31d', q['filter'])  # old clutter does not fill the capped page
            return [{'id': 1, 'title': 'pay', 'due_date': iso(NOW + 3600)}]

        tok = os.path.join(self.dir, 'v.token')
        with open(tok, 'w') as f:
            f.write('secret\n')
        c = vikunja.VikunjaCollector('https://v.example/', tok, repos_dir=self.dir, host='ariku-pc', background=False,
                                     fetch=fetch, clock=lambda: NOW)
        d = c.sample()
        self.assertIsNone(d['error'])
        self.assertEqual([x['id'] for x in d['due']], [1])
        self.assertEqual([x['id'] for x in d['candidates']], [12, 10])
        self.assertEqual(d['candidates'][0]['path'], os.path.join(self.dir, 'piwnica'))
        self.assertTrue(all(h == {'Authorization': 'Bearer secret'} for _u, h in calls))
        self.assertTrue(calls[0][0].startswith('https://v.example/api/v1/tasks?'))

    def test_no_token_and_backoff(self):
        c = vikunja.VikunjaCollector('https://v.example', '/nonexistent', background=False, fetch=None, interval=300)
        env = os.environ.pop('VIKUNJA_API_TOKEN', None)
        try:
            self.assertEqual(c.sample()['error'], 'no token')

            def broken(*_a, **_k):
                raise OSError('HTTP 502')
            c2 = vikunja.VikunjaCollector('https://v.example', '/nonexistent', background=False, fetch=broken, interval=300)
            os.environ['VIKUNJA_API_TOKEN'] = 't'
            self.assertIn('HTTP 502', c2.sample()['error'])
            c2.sample()
            self.assertEqual(c2.poller.interval, 600)  # one failure so far: twice the interval
        finally:
            os.environ.pop('VIKUNJA_API_TOKEN', None)
            if env is not None:
                os.environ['VIKUNJA_API_TOKEN'] = env


if __name__ == '__main__':
    unittest.main()
