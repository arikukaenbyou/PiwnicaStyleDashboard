import http.client
import os
import shutil
import socket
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
            if u.path.endswith('/projects'):
                return [{'id': 1, 'title': 'Inbox'}, {'id': -2, 'title': 'Ja'}, {'id': 9, 'title': 'Stare', 'is_archived': True},
                        {'id': 15, 'title': 'Luneta'}, {'id': 16, 'title': 'Luneta'}]
            if u.path.endswith('/comments'):
                return [{'comment': 'biorę: sesja 9', 'created': 'x'}] if '/tasks/11/' in u.path else []
            if q.get('s') == 'Kto bierze':
                self.assertEqual((q.get('sort_by'), q.get('order_by')), ('priority', 'desc'))
                return [{'id': 10, 'title': 'low', 'priority': 0, 'description': desc, 'updated': 'u10'},
                        {'id': 11, 'title': 'taken', 'priority': 5, 'description': desc},
                        {'id': 12, 'title': 'high', 'priority': 3, 'description': desc, 'updated': 'u12'},
                        {'id': 13, 'title': 'elsewhere', 'priority': 9, 'description': 'Kto bierze: sesja w repo nowhere'}]
            if q['filter'] == 'done = false':
                self.assertEqual(q['sort_by'], 'updated')
                return {'1': [{'id': 77, 'title': 'bez terminu'}], '2': [{'id': 78, 'title': 'starsze'}]}.get(q['page'], [])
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
        self.assertEqual(d['projects'], {'Inbox': 1, 'Luneta': 15})
        self.assertEqual(d['open'], {77: 'bez terminu', 78: 'starsze'})

    def test_the_names_of_the_projects_once_an_hour_and_their_trouble_costs_nothing_else(self):
        asked, self.now, self.down = [], NOW, False

        def fetch(url, headers=None, timeout=None):
            if '/projects' not in url:
                return []
            asked.append(url)
            if self.down:
                raise OSError('HTTP 502')
            return [{'id': 1, 'title': 'Inbox'}]

        token = os.path.join(self.dir, 'token')
        with open(token, 'w') as f:
            f.write('secret')
        c = vikunja.VikunjaCollector('https://v.example', token, repos_dir=self.dir, host='x', background=False, fetch=fetch,
                                     clock=lambda: self.now)
        c._fetch()
        self.assertEqual((c._fetch()['projects'], len(asked)), ({'Inbox': 1}, 1))
        self.now, self.down = NOW + 3601, True
        doc = c._fetch()
        self.assertEqual((doc.pop('at'), doc.pop('open_at')), (self.now, self.now))
        self.assertEqual(doc, {'due': [], 'candidates': [], 'projects': {'Inbox': 1}, 'open': {}, 'error': None})  # the last known
        c._fetch()
        self.assertEqual(len(asked), 3)  # asked again with every look until it works

    def test_closing_a_task_keeps_everything_else_in_it(self):
        task = {'id': 7, 'title': 'HUD', 'description': '<p>plan</p>', 'priority': 3, 'due_date': '2027-01-20T10:00:00Z',
                'repeat_after': 86400, 'reminders': [{'reminder': '2027-01-20T09:00:00Z'}], 'assignees': [{'id': 1}], 'done': False}
        sent, answer = [], task

        def send(url, headers=None, method='GET', body=None, **kw):
            sent.append((method, url, body))
            if method == 'GET' and isinstance(answer, Exception):
                raise answer
            return answer if method == 'GET' else body

        self.assertTrue(vikunja.close_task('https://v', 'tok', 7, send=send)['ok'])
        self.assertEqual(sent, [('GET', 'https://v/api/v1/tasks/7', None), ('POST', 'https://v/api/v1/tasks/7', dict(task, done=True))])
        for answer in (OSError('HTTP 502'), None, {'id': 8}, []):  # not read: then nothing is written either
            sent.clear()
            self.assertIn('error', vikunja.close_task('https://v', 'tok', 7, send=send))
            self.assertEqual([m for m, _u, _b in sent], ['GET'])

    def test_a_new_task_is_one_put_with_the_text_escaped(self):
        sent = []

        def send(url, **kw):
            sent.append((url, kw))
            return {'id': 77, 'title': 'x'}

        r = vikunja.create_task('https://v.example/', 'secret', 15, 'Kup <b>chleb</b>', 'raz\n\n<script>x</script> & dwa', send=send)
        self.assertEqual(r, {'id': 77, 'link': 'https://v.example/tasks/77'})
        (url, kw), = sent
        self.assertEqual((url, kw['method'], kw['headers']), ('https://v.example/api/v1/projects/15/tasks', 'PUT',
                                                              {'Authorization': 'Bearer secret'}))
        self.assertEqual(kw['body'], {'title': 'Kup <b>chleb</b>',  # Vikunja keeps a title as plain text
                                      'description': '<p>raz</p><p>&lt;script&gt;x&lt;/script&gt; &amp; dwa</p>'})

    def test_a_task_that_may_have_been_made_all_the_same_is_said_to_be_unsure(self):
        def broken(e):
            def send(*_a, **_k):
                raise e
            return vikunja.create_task('https://v.example', 't', 1, 'x', send=send)

        self.assertEqual(broken(OSError('HTTP 403 Forbidden')), {'error': 'HTTP 403 Forbidden'})
        self.assertNotIn('unsure', broken(ConnectionRefusedError('nikt nie słucha')))
        self.assertNotIn('unsure', broken(socket.gaierror('nie ma takiej nazwy')))
        self.assertEqual(broken(OSError('HTTP 502')), {'error': 'HTTP 502', 'unsure': True})
        self.assertTrue(broken(TimeoutError('timed out'))['unsure'])
        self.assertTrue(broken(http.client.IncompleteRead(b''))['unsure'])
        self.assertTrue(vikunja.create_task('https://v.example', 't', 1, 'x', send=lambda *a, **k: None)['unsure'])
        self.assertEqual(vikunja.create_task('https://v.example', None, 1, 'x', send=None), {'error': 'no token'})
        self.assertEqual(vikunja.create_task('', 't', 1, 'x', send=None), {'error': 'no vikunja_url'})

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
