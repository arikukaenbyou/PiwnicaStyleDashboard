"""Forgejo Actions CI builds: monitor build progress, status, and versions
for long-running builds (afterlife, luneta, companion_app), and the whole queue: what runs and what
waits for a runner in every repository.
"""
import os
import re
import socket
import time
from datetime import datetime

from .poll import Poller, get_json, send_json

DISPLAY_NAMES = {
    'luneta': 'Luneta',
    'afterlife': 'Afterlife',
    'companion_app': 'Companion (Android)',
}

# Runner names as registered in Forgejo -> what the panel shows.
RUNNER_NAMES = {'lxc-runner': 'proxmox'}
ONLINE = ('active', 'idle')
NEW_RUNS = 12  # runs looked up in one round: a long queue fills in over a few of them
RUN_PATH = re.compile(r'/([^/]+/[^/]+)/actions/runs/(\d+)')


def _online(doc):
    rows = doc if isinstance(doc, list) else (doc or {}).get('runners') or []
    return [r for r in rows if isinstance(r, dict) and r.get('status') in ONLINE]


def online_runners(doc):
    """Runners that are up right now (Forgejo status active/idle), busy ones first; offline ones are dropped."""
    out = [{'name': RUNNER_NAMES.get(r.get('name'), r.get('name') or '?'), 'status': r['status']} for r in _online(doc)]
    out.sort(key=lambda r: (r['status'] != 'active', r['name']))
    return out


def takes(runner, job):
    """Can this runner take the job: it has every label the job asks for and is not kept for somebody else's repository."""
    labels = {str(x).split(':')[0] for x in runner.get('labels') or ()}
    return (set(job.get('runs_on') or ()) <= labels
            and all(not runner.get(k) or runner[k] == job.get(k) for k in ('owner_id', 'repo_id')))


def iso(s):
    if not s:
        return None
    try:
        t = datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp()
        return t if t > 86400 else None
    except (AttributeError, ValueError):
        return None


def read_token(path):
    try:
        with open(os.path.expanduser(path)) as f:
            tok = f.read().strip()
            if tok:
                return tok
    except OSError:
        pass
    tok = os.environ.get('FORGEJO_API_KEY')
    if tok:
        return tok.strip()
    try:
        with open('/opt/afterlife/.env.local') as f:
            for line in f:
                if line.startswith('FORGEJO_API_KEY='):
                    return line.split('=', 1)[1].strip().strip('"\'')
    except OSError:
        pass
    return None


class BuildsCollector:
    def __init__(self, forgejo_url='https://git.ariku.pl', token_file='~/.config/piwnica-dashboard/forgejo.token',
                 repos=None, interval=30, background=True, fetch=get_json, clock=time.time):
        self.base = forgejo_url.rstrip('/')
        self.token_file = token_file
        self.token = read_token(token_file)
        self.repos = repos if repos is not None else ['afterlife', 'luneta', 'companion_app']
        self.fetch = fetch
        self.clock = clock
        self.runs = {}  # run id -> what the queue shows of it (branch, times); only the runs in the queue now
        self.seen = {}  # (job, attempt, status) -> since when
        self.poller = Poller(self.fetch_builds, interval, background, clock)

    def _fetch_repo_build(self, repo_key, headers, now):
        full = repo_key if '/' in repo_key else f'ariku/{repo_key}'
        short = repo_key.split('/')[-1]
        display_name = DISPLAY_NAMES.get(short, short.replace('_', ' ').replace('-', ' ').title())

        # 1. Fetch recent workflow runs
        runs_doc = self.fetch(f'{self.base}/api/v1/repos/{full}/actions/runs?limit=8', headers, timeout=10)
        runs = runs_doc.get('workflow_runs') or []
        if not runs:
            return {
                'repo': short, 'full_name': full, 'name': display_name,
                'version': 'unknown', 'ref': '', 'status': 'no runs',
                'workflow': '', 'job': '', 'jobs_total': 0, 'jobs_done': 0,
                'pct': 0, 'elapsed': None, 'duration': None, 'queued_time': None,
                'queued_runs': 0, 'age': None, 'commit_title': '', 'commit_sha': '',
            }

        # 2. Fetch latest tag if available
        tags_doc = []
        try:
            tags_doc = self.fetch(f'{self.base}/api/v1/repos/{full}/tags?limit=1', headers, timeout=5)
        except Exception:  # noqa: BLE001
            pass
        latest_tag = tags_doc[0].get('name') if tags_doc and isinstance(tags_doc, list) else None

        active_running = [r for r in runs if r.get('status') == 'running']
        active_waiting = [r for r in runs if r.get('status') == 'waiting']

        primary = active_running[0] if active_running else (active_waiting[0] if active_waiting else runs[0])
        status = primary.get('status') or 'unknown'

        # Count other runs in queue
        other_queued = len(active_running) + len(active_waiting)
        if primary in active_running or primary in active_waiting:
            other_queued -= 1

        # 3. Fetch jobs for primary run
        jobs = []
        try:
            jobs = self.fetch(f'{self.base}/api/v1/repos/{full}/actions/runs/{primary["id"]}/jobs', headers, timeout=8)
            if not isinstance(jobs, list):
                jobs = []
        except Exception:  # noqa: BLE001
            pass

        total_jobs = len(jobs)
        done_jobs = sum(1 for j in jobs if j.get('status') in ('success', 'failure', 'skipped'))
        running_job = next((j.get('name') for j in jobs if j.get('status') == 'running'), None)
        waiting_job = next((j.get('name') for j in jobs if j.get('status') == 'waiting'), None)
        job_name = running_job or waiting_job or (jobs[0].get('name') if jobs else '')

        # 4. Resolve version
        pref = primary.get('prettyref') or ''
        title = primary.get('title') or ''
        sha = (primary.get('commit_sha') or '')[:8]

        version = None
        if pref.startswith('v'):
            version = pref
        elif latest_tag:
            version = latest_tag
        else:
            m = re.match(r'^(v?\d+\.\d+(?:\.\d+)?):', title)
            if m:
                version = m.group(1)

        # Fallback to inspecting manifest if no tag or title version found
        if not version:
            for manifest_path in ('package.json', 'app/build.gradle.kts'):
                try:
                    ref_arg = f'?ref={pref}' if pref else ''
                    doc = self.fetch(f'{self.base}/api/v1/repos/{full}/contents/{manifest_path}{ref_arg}',
                                     headers, timeout=5)
                    if doc and 'content' in doc:
                        import base64
                        decoded = base64.b64decode(doc['content']).decode('utf-8', errors='replace')
                        if manifest_path.endswith('.json'):
                            import json
                            pv = json.loads(decoded).get('version')
                            if pv:
                                version = f'v{pv}' if not pv.startswith('v') else pv
                                break
                        else:
                            mv = re.search(r'versionName\s*=\s*["\']([^"\']+)["\']', decoded)
                            if mv:
                                pv = mv.group(1)
                                version = f'v{pv}' if not pv.startswith('v') else pv
                                break
                except Exception:  # noqa: BLE001
                    pass

        if not version:
            version = pref or sha or 'main'

        # 5. Timings & progress pct
        started = iso(primary.get('started'))
        stopped = iso(primary.get('stopped'))
        created = iso(primary.get('created'))

        elapsed = None
        duration = None
        queued_time = None
        age = None
        pct = 0

        if status == 'running':
            elapsed = (now - started) if started else ((now - created) if created else 0)
            pct = (100 * done_jobs / total_jobs) if total_jobs > 1 else None
        elif status == 'waiting':
            queued_time = (now - created) if created else 0
            pct = 0
        elif status in ('success', 'failure', 'cancelled', 'skipped'):
            duration = (stopped - started) if (started and stopped) else None
            age = (now - stopped) if stopped else None
            pct = 100

        return {
            'repo': short,
            'full_name': full,
            'name': display_name,
            'run_id': primary.get('id'),
            'version': version,
            'ref': pref,
            'status': status,
            'workflow': primary.get('workflow_id') or '',
            'job': job_name,
            'jobs_total': total_jobs,
            'jobs_done': done_jobs,
            'pct': pct,
            'elapsed': elapsed,
            'duration': duration,
            'queued_time': queued_time,
            'queued_runs': other_queued,
            'age': age,
            'commit_title': title,
            'commit_sha': sha,
        }

    def fetch_builds(self):
        if not self.token:
            raise ValueError('no token')
        headers = {'Authorization': f'token {self.token}'}
        now = self.clock()
        items = []
        for rk in self.repos:
            try:
                items.append(self._fetch_repo_build(rk, headers, now))
            except Exception as e:  # noqa: BLE001
                short = rk.split('/')[-1]
                items.append({
                    'repo': short, 'full_name': rk,
                    'name': DISPLAY_NAMES.get(short, short.title()),
                    'version': '?', 'ref': '', 'status': 'error',
                    'workflow': '', 'job': '', 'jobs_total': 0, 'jobs_done': 0,
                    'pct': 0, 'elapsed': None, 'duration': None, 'queued_time': None,
                    'queued_runs': 0, 'age': None, 'commit_title': f'{type(e).__name__}: {e}',
                    'commit_sha': '',
                })
        active = sum(1 for it in items if it.get('status') in ('running', 'waiting'))
        runners, every = self._fetch_runners(headers)
        return {'items': items, 'total': len(items), 'active': active,
                'runners': None if runners is None else online_runners(runners),
                'queue': self._fetch_queue(headers, now, runners if every else None)}

    def _fetch_runners(self, headers):
        """(Forgejo's list of runners, is it all of them). The list is None when the token may not see it (the panel
        then skips the line)."""
        # Global runners need the admin endpoint; the user one covers a non-admin token.
        for path in ('admin/actions/runners', 'user/actions/runners'):
            try:
                return self.fetch(f'{self.base}/api/v1/{path}', headers, timeout=8), path.startswith('admin')
            except Exception:  # noqa: BLE001
                continue
        return None, False

    def _fetch_queue(self, headers, now, runners):
        """Jobs running and waiting for a runner in all repositories: the running ones first, then the longest waiting.
        None when it cannot be read. `runners`: Forgejo's list when it is complete; only then is it known that
        no runner can take a job."""
        for path in ('admin/actions/runners/jobs', 'user/actions/runners/jobs'):
            try:
                doc = self.fetch(f'{self.base}/api/v1/{path}', headers, timeout=8)
                break
            except Exception:  # noqa: BLE001
                continue
        else:
            return None
        if doc is not None and not isinstance(doc, list):
            return None
        jobs = [j for j in doc or () if isinstance(j, dict) and isinstance(j.get('id'), int)
                and j.get('status') in ('running', 'waiting')]
        fresh, seen, out = set(), {}, []
        for j in sorted(jobs, key=lambda j: j['id']):
            m = RUN_PATH.search(j.get('html_url') or '')
            full, number = (m[1], int(m[2])) if m else ('', None)
            rid, waiting = j.get('run_id'), j['status'] == 'waiting'
            if rid not in self.runs and full and len(fresh) < NEW_RUNS:
                fresh.add(rid)
                try:
                    r = self.fetch(f'{self.base}/api/v1/repos/{full}/actions/runs/{rid}', headers, timeout=8)
                    self.runs[rid] = {'ref': r.get('prettyref') or '',
                                      **{k: iso(r.get(k)) for k in ('created', 'started', 'updated')}}
                except Exception:  # noqa: BLE001 -- the job is listed without them, asked again next time
                    pass
            run = self.runs.get(rid) or {}
            # Forgejo keeps no time for a single job. One that waits from the start of its run has the run's; one
            # that had to wait for others (or is run again) waits since the run last moved, or since it was seen here.
            first = waiting and not j.get('needs') and (j.get('attempt') or 1) == 1
            key = (j['id'], j.get('attempt'), j['status'])
            since = self.seen.get(key)
            if since is None:
                known = (run.get('started') if not waiting and not j.get('needs') else None) or run.get('updated')
                since = min(now, known) if rid in fresh and known else now
            seen[key] = since
            if first and run.get('created'):
                since = min(since, run['created'])
            link = (j.get('html_url') or '')[:m.end()] if m else ''
            out.append({
                'id': j['id'], 'repo': full.split('/')[-1] or '?', 'full_name': full, 'run': number,
                'job': j.get('name') or '?', 'status': j['status'], 'ref': run.get('ref') or '', 'since': since,
                'runs_on': [str(x) for x in j.get('runs_on') or ()],
                # None = not known, True = no runner that is up can take it
                'stuck': None if runners is None or not waiting else not any(takes(r, j) for r in _online(runners)),
                'link': link if link.startswith(f'{self.base}/') else None,
            })
        self.seen = seen
        self.runs = {k: v for k, v in self.runs.items() if k in {j.get('run_id') for j in jobs}}
        out.sort(key=lambda q: (q['status'] != 'running', q['since'], q['id']))
        return out

    def sample(self):
        if self.token is None:
            self.token = read_token(self.token_file)
        if not self.token:
            return {'error': 'no token'}
        p = self.poller.poll()
        if not p.value:
            return {'error': p.error or 'connecting…'}
        out = dict(p.value)
        out['age'] = self.clock() - p.at if p.at else None
        out['error'] = p.error
        return out


def rerun_build(forgejo_url, tok, full_name, run_id, send=send_json):
    """Reruns an existing Forgejo Actions workflow run: {'ok': True} or {'error'}, with
    'unsure' when the run may have started all the same."""
    base = (forgejo_url or '').rstrip('/')
    if not base or not tok:
        return {'error': 'no token' if base else 'no forgejo_url'}
    if not isinstance(full_name, str) or not re.fullmatch(r'[A-Za-z0-9._-]+/[A-Za-z0-9._-]+', full_name):
        return {'error': 'nieprawidłowe repozytorium'}
    try:
        rid = int(run_id)
    except (TypeError, ValueError):
        return {'error': 'nieprawidłowy numer builda'}
    if rid <= 0:
        return {'error': 'nieprawidłowy numer builda'}
    try:
        send(f'{base}/api/v1/repos/{full_name}/actions/runs/{rid}/rerun',
             headers={'Authorization': f'token {tok}'}, timeout=12, method='POST', body={}, max_bytes=1 << 20, total=15)
    except (ConnectionRefusedError, socket.gaierror) as e:  # it never got there
        return {'error': f'{type(e).__name__}: {e}'[:120]}
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if msg.startswith('HTTP 403'):
            return {'error': 'token Forgejo nie ma uprawnień do ponowienia builda'}
        return dict({'error': f'{msg if msg.startswith("HTTP ") else f"{type(e).__name__}: {e}"}'[:120]},
                    **({} if msg.startswith('HTTP 4') else {'unsure': True}))
    return {'ok': True, 'repo': full_name, 'run_id': rid}
