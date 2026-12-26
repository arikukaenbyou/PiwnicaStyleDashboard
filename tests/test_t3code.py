import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from piwnica_dashboard.collect import t3code

NOW = 1_800_000_000.0  # 2027-01-15


def iso(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')


class FakeT3:
    """A T3 Code data directory with the few tables and columns the collector reads."""

    def __init__(self):
        self.home = tempfile.mkdtemp(prefix='piwnica-t3-')
        os.makedirs(os.path.join(self.home, 'userdata'))
        with open(os.path.join(self.home, 'userdata', 'environment-id'), 'w') as f:
            f.write('env-1\n')
        self.db = sqlite3.connect(os.path.join(self.home, 'userdata', 'statev2.sqlite'))
        self.db.executescript("""
            create table orchestration_v2_projection_threads (thread_id text primary key, project_id text, title text,
                interaction_mode text, payload_json text, updated_at text, archived_at text, deleted_at text);
            create table orchestration_v2_projection_runtime_requests (runtime_request_id text, thread_id text, status text);
            create table orchestration_v2_projection_runs (run_id text, thread_id text, ordinal integer, status text,
                completed_at text);
            create table orchestration_v2_projection_plans (plan_id text, thread_id text, run_id text, kind text, status text);
            create table projection_projects (project_id text, title text, workspace_root text);
            insert into projection_projects values ('p1', 'Piwnica', '/repos/piwnica');
        """)

    def thread(self, tid, status='completed', done=NOW - 600, seen=None, mode='default', pending=0, plan=False,
               archived=False, **payload):
        pay = {'lastVisitedAt': iso(seen) if seen else None, **payload}
        self.db.execute('insert into orchestration_v2_projection_threads values (?,?,?,?,?,?,?,?)',
                        (tid, 'p1', f'title {tid}', mode, json.dumps(pay), iso(done), iso(done) if archived else None, None))
        self.db.execute('insert into orchestration_v2_projection_runs values (?,?,?,?,?)', (f'{tid}:old', tid, 1, 'completed', iso(done - 900)))
        self.db.execute('insert into orchestration_v2_projection_runs values (?,?,?,?,?)',
                        (f'{tid}:run', tid, 2, status, iso(done) if status not in ('running',) else None))
        for i in range(pending):
            self.db.execute('insert into orchestration_v2_projection_runtime_requests values (?,?,?)', (f'{tid}:q{i}', tid, 'pending'))
        self.db.execute('insert into orchestration_v2_projection_runtime_requests values (?,?,?)', (f'{tid}:old', tid, 'resolved'))
        if plan:
            self.db.execute('insert into orchestration_v2_projection_plans values (?,?,?,?,?)',
                            (f'{tid}:plan', tid, f'{tid}:run', 'proposed_plan', 'active'))
        self.db.commit()

    def close(self):
        self.db.close()
        shutil.rmtree(self.home, ignore_errors=True)


class TestT3Code(unittest.TestCase):
    def setUp(self):
        self.t3 = FakeT3()

    def tearDown(self):
        self.t3.close()

    def kinds(self):
        r = t3code.waiting(self.t3.home, now=NOW)
        self.assertIsNone(r['error'])
        return {it['id']: it['kind'] for it in r['items']}

    def test_each_kind_of_waiting(self):
        self.t3.thread('ask', status='waiting', pending=1)
        self.t3.thread('plan', mode='plan', plan=True)
        self.t3.thread('boom', status='failed')
        self.t3.thread('done')
        self.assertEqual(self.kinds(), {'ask': 'question', 'plan': 'plan', 'boom': 'failed', 'done': 'finished'})

    def test_most_urgent_first_and_the_link(self):
        self.t3.thread('done')
        self.t3.thread('ask', status='waiting', pending=2)
        r = t3code.waiting(self.t3.home, now=NOW)
        self.assertEqual([it['id'] for it in r['items']], ['ask', 'done'])
        ask = r['items'][0]
        self.assertEqual((ask['project'], ask['path'], ask['run']), ('Piwnica', '/repos/piwnica', 'ask:run'))
        self.assertEqual(ask['link'], 'https://app.t3.codes/threads/env-1/ask')
        self.assertEqual(r['link_base'], 'https://app.t3.codes/threads/env-1')

    def test_a_thread_opens_in_the_app_when_there_is_one(self):
        web = 'https://app.t3.codes/threads/env-1/ask'
        self.assertEqual(t3code.app_link(web, {'t3code': 'app'}.get), 't3code://threads/env-1/ask')
        self.assertEqual(t3code.app_link(web, lambda scheme: None), web)  # no app: the browser, as before
        for other in ('https://time.example/tasks/7', ''):
            self.assertEqual(t3code.app_link(other, {'t3code': 'app'}.get), other)

    def test_nothing_to_ask_about(self):
        self.t3.thread('running', status='running')
        self.t3.thread('seen', seen=NOW - 60)  # opened after the run ended
        self.t3.thread('settled', settledAt=iso(NOW - 100))
        self.t3.thread('snoozed', snoozedUntil=iso(NOW + 3600))
        self.t3.thread('child', lineage={'relationshipToParent': 'subagent', 'parentThreadId': 'x'})
        self.t3.thread('archived', archived=True)
        self.t3.thread('old', done=NOW - 30 * 86400)
        self.t3.thread('plan-seen', mode='default', plan=True, seen=NOW)  # plan accepted: back in default mode
        self.assertEqual(self.kinds(), {})

    def test_a_snooze_that_ended_asks_again(self):
        self.t3.thread('woke', snoozedUntil=iso(NOW - 60))
        self.assertEqual(self.kinds(), {'woke': 'finished'})

    def test_missing_state_or_schema_is_an_error_not_an_exception(self):
        r = t3code.waiting('/nonexistent/t3', now=NOW)
        self.assertEqual(r['items'], [])
        self.assertTrue(r['error'])
        self.t3.db.execute('drop table orchestration_v2_projection_plans')
        self.t3.db.commit()
        r = t3code.waiting(self.t3.home, now=NOW)
        self.assertEqual(r['items'], [])
        self.assertIn('T3 Code state', r['error'])

    def test_the_project_in_hand_and_the_threads_at_work(self):
        self.t3.db.execute("insert into projection_projects values ('p2', 'Luneta', '/repos/luneta')")
        self.t3.thread('work', status='running', seen=NOW - 1200)
        self.t3.thread('child', status='running', seen=NOW - 10, lineage={'relationshipToParent': 'subagent', 'parentThreadId': 'work'})
        self.t3.thread('seen', seen=NOW - 60)
        self.t3.db.execute("update orchestration_v2_projection_threads set project_id = 'p2' where thread_id = 'seen'")
        self.t3.db.commit()
        r = t3code.waiting(self.t3.home, now=NOW)
        self.assertEqual((r['here'], r['working']), ({'project': 'Luneta', 'path': '/repos/luneta'}, 1))
        r = t3code.waiting(self.t3.home, now=NOW + 3600)  # opened too long ago
        self.assertEqual((r['here'], r['working']), (None, 1))

    def test_a_payload_that_is_not_an_object_hides_nothing_else(self):
        self.t3.thread('odd', seen=NOW)
        self.t3.db.execute("update orchestration_v2_projection_threads set payload_json = 'null' where thread_id = 'odd'")
        self.t3.thread('ask', status='waiting', pending=1)
        r = t3code.waiting(self.t3.home, now=NOW)
        self.assertIsNone(r['error'])
        self.assertIn('ask', [it['id'] for it in r['items']])

    def test_collector_answers_without_blocking(self):
        self.t3.thread('ask', status='waiting', pending=1)
        c = t3code.T3Collector(self.t3.home, background=False)
        c.max_age_days = 10_000  # the fake times are in 2027
        self.assertEqual([it['kind'] for it in c.sample()['items']], ['question'])


if __name__ == '__main__':
    unittest.main()
