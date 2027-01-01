"""T3 Code threads that wait for the owner: a question or an approval, a plan to accept, a run that failed,
or a finished run nobody has looked at yet. Also what is going on there: the project of the thread looked at
last and how many threads are at work.

Read straight from T3 Code's state database (~/.t3/userdata/statev2.sqlite) opened read-only: one query
for every project, a few milliseconds. The `t3` CLI would cost ~0.9 s of CPU per call (it mounts the
AppImage and boots Electron) and lists one project at a time. The schema is T3 Code's own and not a
public API: every column used here is optional in effect -- a missing table or column becomes an
`error` in the result (health.json shows it), never an exception in the dashboard.
"""
import json
import os
import sqlite3
import time
from datetime import datetime, timezone

from .afterlife import iso as iso_ts
from .poll import Poller

DEFAULT_HOME = '~/.t3'
WEB = 'https://app.t3.codes/threads/'
LINK = WEB + '{env}/{thread}'
APP_SCHEME = 't3code'
# what the owner is asked about, most urgent first
KINDS = ('question', 'plan', 'failed', 'finished')
HERE_MIN = 30  # a thread opened longer ago says nothing about what the owner does now

QUERY = """
select t.thread_id, t.project_id, t.title, t.interaction_mode, t.payload_json, t.updated_at,
       (select count(*) from orchestration_v2_projection_runtime_requests q
         where q.thread_id = t.thread_id and q.status = 'pending') as pending,
       r.run_id, r.status, r.completed_at,
       exists(select 1 from orchestration_v2_projection_plans p
               where p.thread_id = t.thread_id and p.run_id = r.run_id
                 and p.kind = 'proposed_plan' and p.status = 'active') as has_plan,
       p.title as project, p.workspace_root
  from orchestration_v2_projection_threads t
  left join orchestration_v2_projection_runs r
    on r.thread_id = t.thread_id
   and r.ordinal = (select max(ordinal) from orchestration_v2_projection_runs where thread_id = t.thread_id)
  left join projection_projects p on p.project_id = t.project_id
 where t.archived_at is null and t.deleted_at is null and t.updated_at >= ?
"""


def environment_id(home):
    try:
        with open(os.path.join(home, 'userdata', 'environment-id'), encoding='utf-8') as f:
            return f.read().strip() or None
    except OSError:
        return None


def classify(row, now):
    """('question' | 'plan' | 'failed' | 'finished', why) for a thread row that waits for the owner, or None.

    row: dict with the QUERY's columns, payload_json already parsed into 'payload'."""
    pay = row.get('payload') or {}
    lineage = pay.get('lineage') or {}
    if lineage.get('relationshipToParent') or lineage.get('parentThreadId'):
        return None  # a subagent / delegated child: its parent speaks for it
    snoozed = iso_ts(pay.get('snoozedUntil'))
    if snoozed and snoozed > now:
        return None
    if row.get('pending'):
        return 'question'
    status = row.get('status')
    if status in ('running', 'queued', 'preparing', 'starting', None):
        return None
    if pay.get('settledAt') or pay.get('settledOverride') in ('settled', True):
        return None
    done = iso_ts(row.get('completed_at')) or iso_ts(row.get('updated_at')) or 0
    seen = iso_ts(pay.get('lastVisitedAt')) or 0
    if status == 'failed' and done > seen:
        return 'failed'
    if status != 'completed':
        return None
    if row.get('interaction_mode') == 'plan' and row.get('has_plan'):
        return 'plan'
    if done > seen:
        return 'finished'
    return None


def in_hand(rows, now):
    """({'project', 'path'} of the thread the owner opened last, within HERE_MIN, or None; threads at work)."""
    here, seen, working = None, now - HERE_MIN * 60, 0
    for r in rows:
        if (r['payload'].get('lineage') or {}).get('parentThreadId'):
            continue  # a subagent works for its parent, which is counted already
        working += r.get('status') == 'running'
        at = iso_ts(r['payload'].get('lastVisitedAt')) or 0
        if at > seen and r.get('project'):
            here, seen = {'project': r['project'], 'path': r.get('workspace_root') or ''}, at
    return here, working


def app_link(link, has_app):
    """The same thread in the desktop app when `has_app(scheme)` says one opens such links: xdg-open hands the
    https address to the browser. Without the app, and for any other link, `link` as it is."""
    if link.startswith(WEB) and has_app(APP_SCHEME):
        return f'{APP_SCHEME}://threads/{link[len(WEB):]}'
    return link


def waiting(home=DEFAULT_HOME, now=None, max_age_days=7, connect=sqlite3.connect):
    """{'items': [{'id', 'kind', 'title', 'project', 'path', 'link', 'run', 'at'}], 'here', 'working', 'error'} --
    the threads that wait for the owner, most urgent kind first, newest first within a kind, and in_hand()."""
    now = time.time() if now is None else now
    home = os.path.expanduser(home)
    db = os.path.join(home, 'userdata', 'statev2.sqlite')
    if not os.path.exists(db):
        return {'items': [], 'error': 'T3 Code state not found'}
    since = datetime.fromtimestamp(now - max_age_days * 86400, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
    env = environment_id(home)
    try:
        con = connect(f'file:{db}?mode=ro', uri=True, timeout=2)
        try:
            con.row_factory = sqlite3.Row
            rows = [dict(r) for r in con.execute(QUERY, (since,))]
        finally:
            con.close()
    except sqlite3.Error as e:
        return {'items': [], 'error': f'T3 Code state: {e}'[:120]}
    items, threads = [], []
    for r in rows:
        try:
            pay = json.loads(r.get('payload_json') or '{}')
        except ValueError:
            pay = None
        r['payload'] = pay if isinstance(pay, dict) else {}
        lineage = r['payload'].get('lineage') or {}
        if not lineage.get('relationshipToParent') and not lineage.get('parentThreadId'):
            threads.append({'id': r['thread_id'], 'title': r.get('title') or '?', 'project': r.get('project') or '',
                            'status': r.get('status') or '', 'at': iso_ts(r.get('updated_at')) or 0})
        kind = classify(r, now)
        if kind is None:
            continue
        items.append({'id': r['thread_id'], 'kind': kind, 'title': r.get('title') or '?',
                      'project': r.get('project') or '', 'path': r.get('workspace_root') or '',
                      'link': LINK.format(env=env, thread=r['thread_id']) if env else '',
                      'run': r.get('run_id') or '', 'at': iso_ts(r.get('completed_at')) or iso_ts(r.get('updated_at')) or 0})
    items.sort(key=lambda it: (KINDS.index(it['kind']), -it['at']))
    threads.sort(key=lambda t: -t['at'])
    here, working = in_hand(rows, now)
    return {'items': items, 'threads': threads[:25], 'here': here, 'working': working,
            'link_base': LINK.format(env=env, thread='').rstrip('/') if env else '', 'error': None}


class T3Collector:
    """Polls waiting() in a background thread every `interval` s; sample() never blocks."""

    def __init__(self, home=DEFAULT_HOME, interval=30, max_age_days=7, background=True):
        self.home, self.max_age_days = home, max_age_days
        self.poller = Poller(self._fetch, interval, background=background)

    def _fetch(self):
        return waiting(self.home, max_age_days=self.max_age_days)

    def sample(self):
        p = self.poller.poll()
        if p.value is None:
            return {'items': [], 'error': p.error or 'connecting…'}
        return dict(p.value, error=p.value.get('error') or p.error)
