"""Claude plan limits: the 5-hour session, the weekly limits (the shared one and the scoped per-model ones) and
extra usage, as Claude Code's /usage shows them, plus the local Antigravity CLI (`agy usage --json`, the same login
T3 Code's antigravity provider uses), the 228 and 228-2 CLIProxyAPI accounts when configured -- each account on its
own rows, so it is clear which one still has quota -- ChatGPT (Codex) and GitHub Copilot limits.

GET https://api.anthropic.com/api/oauth/usage with Claude Code's own OAuth access token from
~/.claude/.credentials.json. The endpoint is not documented, so every field is optional here. The file is
re-read on every poll (Claude Code refreshes the token about every 8 h) and never written: refreshing the
token here would rotate it and log Claude Code out. An expired token keeps the last numbers on screen.
"""
import json
import os
import re
import shutil
import subprocess
import time
from urllib.parse import urlparse

from .afterlife import iso
from .poll import Poller, get_json

USAGE_URL = 'https://api.anthropic.com/api/oauth/usage'
CODEX_USAGE_URL = 'https://chatgpt.com/backend-api/wham/usage'
COPILOT_USAGE_URL = 'https://api.github.com/copilot_internal/user'  # undocumented, what the Copilot extension asks
OPENCODE_MODELS_URL = 'https://models.dev/api.json'
COPILOT_QUOTAS = (('premium_interactions', 'copilot premium', 'premium'), ('chat', 'copilot chat', 'chat'),
                  ('completions', 'copilot completions', 'compl.'))
LIMIT_LABELS = {'session': '5h session', 'weekly_all': 'week', 'weekly_opus': 'week opus',
                'weekly_sonnet': 'week sonnet', 'weekly_scoped': 'week scoped'}
# older responses without limits[]
WINDOWS = (('five_hour', '5h session'), ('seven_day', 'week'), ('seven_day_opus', 'week opus'),
           ('seven_day_sonnet', 'week sonnet'))
EXPIRED = 'token expired · Claude Code refreshes it on its next use'
LOCAL_AGY_PATHS = ('~/.local/bin/agy', '~/.gemini/bin/agy')
LOCAL_OPENCODE_PATHS = ('~/.local/bin/opencode',)


def resolve_antigravity_cli(path='auto', env=None):
    """Path of the Antigravity CLI (`agy`) that T3 Code's antigravity provider uses, or None."""
    if not path:
        return None
    if path != 'auto':
        p = os.path.expanduser(path)
        return p if os.path.isfile(p) and os.access(p, os.X_OK) else None
    for cand in LOCAL_AGY_PATHS:
        p = os.path.expanduser(cand)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return shutil.which('agy', path=(env or os.environ).get('PATH'))


def scan_local_antigravity(binary, timeout=20, runner=subprocess.run):
    """Antigravity quota from the local CLI (`agy usage --json`) -- the same login T3 Code uses.
    Returns the same account/group/bucket shape as the remote CLIProxyAPI scan."""
    if not binary:
        raise OSError('no Antigravity CLI (agy) found')
    proc = runner([binary, 'usage', '--json'], capture_output=True, text=True, timeout=timeout)
    if proc.returncode:
        detail = (proc.stderr or proc.stdout or f'agy exited {proc.returncode}').strip()
        raise OSError(detail[:120])
    try:
        doc = json.loads(proc.stdout)
    except ValueError as e:
        raise ValueError('invalid JSON from agy usage') from e
    data = doc.get('command', {}).get('data') if isinstance(doc, dict) else None
    groups = data.get('groups') if isinstance(data, dict) else None
    if not isinstance(groups, list):
        why = doc.get('response') or doc.get('status') or 'agy usage returned no groups'
        raise OSError(str(why).strip()[:120])
    out = []
    for g in groups:
        if not isinstance(g, dict):
            continue
        buckets = []
        for b in g.get('buckets') or []:
            if not isinstance(b, dict):
                continue
            buckets.append({'window': b.get('window'),
                            'remainingFraction': b.get('remaining_fraction', b.get('remainingFraction')),
                            'resetTime': b.get('reset_time', b.get('resetTime'))})
        out.append({'displayName': g.get('name') or g.get('displayName') or '?', 'buckets': buckets})
    return {'accounts': [{'name': 't3', 'groups': out}]}


REMOTE_QUOTA_SCRIPT = r'''
import glob
import json
import os
import urllib.request

ACCOUNTS = (('228', '/root/.cli-proxy-api'), ('228-2', '/root/.cli-proxy-api-second'))
URLS = (
    'https://daily-cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary',
    'https://daily-cloudcode-pa.sandbox.googleapis.com/v1internal:retrieveUserQuotaSummary',
    'https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary',
)
UA = 'antigravity/cli/1.0.13 (aidev_client; os_type=darwin; arch=arm64)'

out = []
for name, directory in ACCOUNTS:
    paths = sorted(glob.glob(os.path.join(directory, 'antigravity-*.json')))
    if not paths:
        out.append({'name': name, 'error': 'no credentials'})
        continue
    try:
        with open(paths[0]) as f:
            cred = json.load(f)
    except (OSError, ValueError) as e:
        out.append({'name': name, 'error': f'{type(e).__name__}: {e}'[:80]})
        continue
    tok = cred.get('access_token')
    proj = cred.get('project_id') or 'aicode-consumers'
    if not isinstance(tok, str) or not tok:
        out.append({'name': name, 'error': 'no access token'})
        continue
    body = json.dumps({'project': proj}).encode()
    headers = {'Authorization': f'Bearer {tok}', 'Content-Type': 'application/json', 'User-Agent': UA}
    groups, last_err = None, None
    for url in URLS:
        try:
            req = urllib.request.Request(url, data=body, headers=headers, method='POST')
            with urllib.request.urlopen(req, timeout=5) as resp:
                doc = json.loads(resp.read().decode())
            if isinstance(doc.get('groups'), list):
                groups = doc['groups']
                break
        except Exception as e:
            last_err = str(e).replace(tok, '…')[:80]
    models = {}
    if groups is not None:
        # Gemini quota is no longer a group in the summary; it is only in each model's quotaInfo
        for url in URLS:
            try:
                req = urllib.request.Request(url.replace('retrieveUserQuotaSummary', 'fetchAvailableModels'),
                                             data=body, headers=headers, method='POST')
                with urllib.request.urlopen(req, timeout=5) as resp:
                    mdoc = json.loads(resp.read().decode())
                for mid, m in (mdoc.get('models') or {}).items():
                    qi = m.get('quotaInfo') if isinstance(m, dict) else None
                    if mid.startswith('gemini-') and isinstance(qi, dict):
                        models[mid] = {'remainingFraction': qi.get('remainingFraction'),
                                       'resetTime': qi.get('resetTime')}
                break
            except Exception:
                pass
        out.append({'name': name, 'groups': groups, 'models': models})
    else:
        out.append({'name': name, 'error': last_err or 'quota unavailable'})
claude_cache = None
try:
    with open('/root/.claude/vscode-claude-status-cache.json') as f:
        claude_cache = json.load(f)
except (OSError, ValueError):
    pass
print(json.dumps({'accounts': out, 'claude_cache': claude_cache}))
'''


def read_credentials(path):
    """{'token', 'expires_at', 'plan'} from Claude Code's credentials file, or None."""
    try:
        with open(os.path.expanduser(path)) as f:
            o = json.load(f).get('claudeAiOauth') or {}
    except (OSError, ValueError, AttributeError):
        return None
    tok = o.get('accessToken')
    if not isinstance(tok, str) or not tok:
        return None
    exp = o.get('expiresAt')
    return {'token': tok, 'expires_at': exp / 1000 if isinstance(exp, (int, float)) else None,
            'plan': o.get('subscriptionType') if isinstance(o.get('subscriptionType'), str) else None}


def read_codex_credentials(path='~/.codex/auth.json'):
    """{'token', 'account_id'} from Codex's auth.json, or None."""
    if not path:
        return None
    try:
        with open(os.path.expanduser(path)) as f:
            d = json.load(f)
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(d, dict):
        return None
    tokens = d.get('tokens') if isinstance(d.get('tokens'), dict) else d
    tok = tokens.get('access_token')
    if not isinstance(tok, str) or not tok:
        return None
    acc = tokens.get('account_id')
    return {'token': tok, 'account_id': acc if isinstance(acc, str) and acc else None}


def read_gh_token(runner=subprocess.run):
    """The GitHub CLI's OAuth token (`gh auth token`, from the keyring), or None. Never stored or logged."""
    try:
        r = runner(['gh', 'auth', 'token'], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    tok = r.stdout.strip() if r.returncode == 0 else ''
    return tok or None


def resolve_proxy_host(proxy_host='auto', settings_path='~/.claude/settings.json', env=None):
    """Hostname of the CLIProxyAPI host from config or ~/.claude/settings.json, or None."""
    if not proxy_host:
        return None
    if proxy_host != 'auto':
        return proxy_host if re.fullmatch(r'[A-Za-z0-9.-]+', str(proxy_host)) else None
    env = env if env is not None else os.environ
    urls = [env.get('ARIKU_GEMINI_URL'), env.get('ARIKU_GEMINI_URL_FALLBACK')]
    try:
        with open(os.path.expanduser(settings_path)) as f:
            s_env = (json.load(f).get('env') or {})
        urls.extend([s_env.get('ARIKU_GEMINI_URL'), s_env.get('ARIKU_GEMINI_URL_FALLBACK')])
    except (OSError, ValueError, AttributeError):
        pass
    for u in urls:
        if isinstance(u, str) and u:
            host = urlparse(u).hostname
            if host and re.fullmatch(r'[A-Za-z0-9.-]+', host):
                return host
    return None


def scan_antigravity_quota(host, ssh_user='root', timeout=15, runner=subprocess.run):
    """Read-only quota check for the 228 and 228-2 CLIProxyAPI accounts over SSH."""
    if not host or not re.fullmatch(r'[A-Za-z0-9.-]+', host):
        raise ValueError('invalid proxy host')
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*', ssh_user):
        raise ValueError('invalid SSH user')
    command = [
        'ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5',
        '-o', 'StrictHostKeyChecking=yes', f'{ssh_user}@{host}', 'python3', '-',
    ]
    proc = runner(command, input=REMOTE_QUOTA_SCRIPT, capture_output=True, text=True, timeout=timeout)
    if proc.returncode:
        detail = (proc.stderr or proc.stdout or f'ssh exited {proc.returncode}').strip()
        raise OSError(detail[:120])
    try:
        result = json.loads(proc.stdout)
    except ValueError as e:
        raise ValueError('invalid JSON from proxy quota scan') from e
    if not isinstance(result.get('accounts'), list):
        raise ValueError('proxy quota response has no accounts list')
    return result


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _ts(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v) / 1000 if v > 1e11 else float(v)
    return iso(v)


def _group_max_pct(group):
    pcts = [1.0 - _num(b.get('remainingFraction')) for b in (group.get('buckets') or [])
            if isinstance(b, dict) and _num(b.get('remainingFraction')) is not None]
    return max(pcts, default=-1.0)


def status_cache_limits(cache_doc):
    """Fallback Claude Code 5h/week limits from vscode-claude-status-cache.json when /api/oauth/usage 429s."""
    u = (cache_doc or {}).get('usageData') if isinstance(cache_doc, dict) else None
    if not isinstance(u, dict):
        return []
    out = []
    for key, rkey, kind, label in (('utilization5h', 'reset5hAt', 'session', '5h session'),
                                   ('utilization7d', 'reset7dAt', 'weekly_all', 'week')):
        val = _num(u.get(key))
        if val is None:
            continue
        pct = round(val * 100, 1) if val <= 1.0 else round(val, 1)
        out.append({
            'kind': kind, 'label': label, 'short_label': label, 'group': 'Claude', 'pct': pct,
            'severity': 'critical' if pct >= 90 else 'warning' if pct >= 70 else 'normal',
            'resets_at': _ts(u.get(rkey)),
        })
    return out


def _append_buckets(limits, buckets_list, kind_prefix, label_5h, label_week, short_5h, short_week, pool_name, group_title):
    buckets = {b.get('window'): b for b in (buckets_list or []) if isinstance(b, dict)}
    for win_key, kind_suf, label, short in (('5h', '5h', label_5h, short_5h),
                                            ('weekly', 'weekly', label_week, short_week)):
        b = buckets.get(win_key)
        if not b or _num(b.get('remainingFraction')) is None:
            continue
        pct = max(0.0, min(100.0, round((1.0 - _num(b['remainingFraction'])) * 1000) / 10))
        limits.append({
            'kind': f'{kind_prefix}_{kind_suf}',
            'label': label,
            'short_label': short,
            'group': group_title,
            'pct': pct,
            'severity': 'critical' if pct >= 90 else 'warning' if pct >= 70 else 'normal',
            'resets_at': iso(b.get('resetTime')),
            'pool': pool_name,
        })


def _scope_name(scope):
    """The model name from a weekly_scoped limit's scope (a string or an object, also nested)."""
    if isinstance(scope, str):
        return scope.strip() or None
    if isinstance(scope, dict):
        for key in ('model', 'display_name', 'name', 'id', 'scope'):
            v = _scope_name(scope.get(key))  # {'model': {'display_name': 'Sonnet'}} too
            if v:
                return v
    return None


def _short_scope(name):
    """'claude-sonnet-4-5-20250929' -> 'sonnet-4-5', so the row label stays readable."""
    s = re.sub(r'^claude[-_ ]', '', name.lower()).replace('_', ' ')
    return re.sub(r'-\d{8}$', '', s)


def antigravity_view(doc, pool='auto'):
    """(limits, error) for the Antigravity accounts, one group per account (228, 228-2) so the
    remaining quota of each is visible and a task can go to the account that still has room."""
    limits, errors = [], []
    for acc in (doc or {}).get('accounts') or []:
        if not isinstance(acc, dict):
            continue
        name = str(acc.get('name') or '?')
        if acc.get('error'):
            errors.append(f'{name}: {acc["error"]}')
            continue
        title = f'Antigravity {name}'
        key = re.sub(r'[^a-z0-9]+', '_', name.lower()).strip('_') or 'acct'
        models = acc.get('models') if isinstance(acc.get('models'), dict) else {}
        gemini_g, claude_g = [], []
        for g in (acc.get('groups') or []):
            if not isinstance(g, dict):
                continue
            dn = str(g.get('displayName') or '').lower()
            if 'gemini' in dn:
                gemini_g.append(g)
            elif 'claude' in dn:
                claude_g.append(g)
        if pool in ('auto', 'gemini'):
            if gemini_g:
                group = max(gemini_g, key=_group_max_pct)
                _append_buckets(limits, group.get('buckets'), f'antigravity_{key}_gemini',
                                'gemini 5h', 'gemini week', 'gemini 5h', 'gemini week', 'gemini', title)
            elif models:
                # Gemini quota is not a group in the summary any more; one shared value for all gemini-* models
                m = models.get('gemini-3.8-flash-tiered') or next(iter(models.values()), None)
                if isinstance(m, dict) and _num(m.get('remainingFraction')) is not None:
                    pct = max(0.0, min(100.0, round((1.0 - _num(m['remainingFraction'])) * 1000) / 10))
                    limits.append({
                        'kind': f'antigravity_{key}_gemini', 'label': 'gemini 3.8', 'short_label': 'gemini 3.8',
                        'group': title, 'pct': pct,
                        'severity': 'critical' if pct >= 90 else 'warning' if pct >= 70 else 'normal',
                        'resets_at': iso(m.get('resetTime')), 'pool': 'gemini',
                    })
        if pool in ('auto', 'claude') and claude_g:
            cgrp = max(claude_g, key=_group_max_pct)
            _append_buckets(limits, cgrp.get('buckets'), f'antigravity_{key}_opus_5_5',
                            'opus 5.5 5h', 'opus 5.5 wk', 'opus 5.5 5h', 'opus 5.5 wk', 'claude', title)
    return limits, (' · '.join(errors) or None)


def codex_view(doc):
    """ChatGPT / Codex rate limits from https://chatgpt.com/backend-api/wham/usage."""
    rl = (doc or {}).get('rate_limit') if isinstance(doc, dict) else None
    if not isinstance(rl, dict):
        return []
    pw, sw = rl.get('primary_window'), rl.get('secondary_window')
    both = isinstance(pw, dict) and isinstance(sw, dict)
    out = []
    for key, w in (('primary', pw), ('secondary', sw)):
        if not isinstance(w, dict) or _num(w.get('used_percent')) is None:
            continue
        pct = max(0.0, min(100.0, _num(w['used_percent'])))
        secs = _num(w.get('limit_window_seconds')) or 0
        if secs and secs <= 5 * 3600:
            label, short = 'chatgpt 5h', '5h'
        elif secs and secs <= 7 * 86400:
            label, short = 'chatgpt week', 'week'
        elif both:
            label, short = 'chatgpt 30d', '30d'
        else:
            label, short = 'chatgpt', ('30d' if secs >= 20 * 86400 else 'limit')
        out.append({
            'kind': f'chatgpt_{key}',
            'label': label,
            'short_label': short,
            'group': 'ChatGPT',
            'pct': pct,
            'severity': 'critical' if pct >= 90 or rl.get('limit_reached') else 'warning' if pct >= 70 else 'normal',
            'resets_at': _ts(w.get('reset_at')),
        })
    return out


def resolve_opencode_cli(path='auto', env=None):
    """Path of the local `opencode` CLI, or None."""
    if not path:
        return None
    if path != 'auto':
        p = os.path.expanduser(path)
        return p if os.path.isfile(p) and os.access(p, os.X_OK) else None
    for cand in LOCAL_OPENCODE_PATHS:
        p = os.path.expanduser(cand)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return shutil.which('opencode', path=(env or os.environ).get('PATH'))


def scan_opencode_models(binary=None, fetch=get_json, timeout=15, runner=subprocess.run):
    """Local `opencode models` list + OpenCode catalog from models.dev (status, context limits, deprecation)."""
    local, errs = [], []
    if binary:
        try:
            proc = runner([binary, 'models'], capture_output=True, text=True, timeout=timeout)
            if proc.returncode:
                errs.append((proc.stderr or proc.stdout or f'opencode exited {proc.returncode}').strip()[:80])
            else:
                local = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        except OSError as e:
            errs.append(str(e)[:80])
    catalog = {}
    if fetch:
        try:
            doc = fetch(OPENCODE_MODELS_URL, {}, timeout=timeout)
            if isinstance(doc, dict):
                oc = doc.get('opencode')
                if isinstance(oc, dict) and isinstance(oc.get('models'), dict):
                    catalog = oc['models']
        except OSError as e:
            errs.append(str(e)[:80])
    if not local and not catalog:
        raise OSError(' · '.join(errs) or 'opencode models unavailable')
    return {'local': local, 'catalog': catalog, 'error': ' · '.join(errs) or None}


def _fmt_ctx(tokens):
    n = _num(tokens)
    if not n or n <= 0:
        return ''
    if n >= 1_000_000:
        m = round(n / 1_048_576, 1) if n % 1_048_576 == 0 or n >= 1_048_576 else round(n / 1_000_000, 1)
        return f'{m:g}M'
    return f'{round(n / 1000):.0f}K'


def _opencode_short(mid):
    name = mid.split('/', 1)[-1]
    return name[:-5] if name.endswith('-free') else name


def _opencode_row(mid, entry, missing_local=False):
    lbl = _opencode_short(mid)
    if not isinstance(entry, dict):
        if missing_local:
            return {'kind': f'opencode_{mid}', 'label': mid, 'short_label': lbl, 'group': 'OpenCode',
                    'pct': 100.0, 'severity': 'critical', 'resets_at': None, 'value': 'inactive'}
        return {'kind': f'opencode_{mid}', 'label': mid, 'short_label': lbl, 'group': 'OpenCode',
                'pct': 0.0, 'severity': 'normal', 'resets_at': None, 'value': 'local'}
    status = entry.get('status')
    ctx = _fmt_ctx((entry.get('limit') or {}).get('context'))
    if status == 'deprecated' or missing_local:
        rel, upd = entry.get('release_date'), entry.get('last_updated')
        deact = upd if isinstance(upd, str) and upd and upd != rel else None
        val = f'off · {deact}' if deact else 'deprecated'
        return {'kind': f'opencode_{mid}', 'label': mid, 'short_label': lbl, 'group': 'OpenCode',
                'pct': 100.0, 'severity': 'critical', 'resets_at': None, 'value': val}
    if status == 'beta':
        val = f'beta · {ctx}' if ctx else 'beta'
    else:
        val = f'ok · {ctx}' if ctx else 'ok'
    return {'kind': f'opencode_{mid}', 'label': mid, 'short_label': lbl, 'group': 'OpenCode',
            'pct': 0.0, 'severity': 'normal', 'resets_at': None, 'value': val}


def opencode_view(doc, tracked=(), max_deprecated=3):
    """OpenCode models: availability, context limits and recently deprecated free models."""
    if not isinstance(doc, dict):
        return []
    local = [m for m in (doc.get('local') or []) if isinstance(m, str) and m.startswith('opencode/')]
    local_keys = {m.split('/', 1)[1] for m in local}
    catalog = doc.get('catalog') if isinstance(doc.get('catalog'), dict) else {}
    seen, out = set(), []
    for full in local:
        key = full.split('/', 1)[1]
        seen.add(key)
        out.append(_opencode_row(full, catalog.get(key)))
    for raw in tracked or ():
        key = raw.split('/', 1)[-1] if isinstance(raw, str) else ''
        if not key or key in seen:
            continue
        seen.add(key)
        missing = bool(local_keys) and key not in local_keys
        out.append(_opencode_row(f'opencode/{key}', catalog.get(key), missing_local=missing))
    if max_deprecated and catalog:
        dep = [(k, v) for k, v in catalog.items()
               if isinstance(v, dict) and v.get('status') == 'deprecated' and k.endswith('-free') and k not in seen]
        dep.sort(key=lambda kv: (kv[1].get('last_updated') or '', kv[1].get('release_date') or '', kv[0]), reverse=True)
        for key, entry in dep[:max_deprecated]:
            out.append(_opencode_row(f'opencode/{key}', entry))
    return out


def copilot_view(doc):
    """GitHub Copilot monthly quotas from api.github.com/copilot_internal/user; quotas the plan does not have
    (entitlement 0) or has without a limit are left out."""
    snaps = (doc or {}).get('quota_snapshots') if isinstance(doc, dict) else None
    if not isinstance(snaps, dict):
        return []
    resets = _ts(doc.get('quota_reset_date_utc'))
    out = []
    for key, label, short in COPILOT_QUOTAS:
        q = snaps.get(key)
        if not isinstance(q, dict) or q.get('unlimited') or not _num(q.get('entitlement')):
            continue
        left = _num(q.get('percent_remaining'))
        if left is None:
            continue
        pct = max(0.0, min(100.0, 100.0 - left))
        out.append({'kind': f'copilot_{key}', 'label': label, 'short_label': short, 'group': 'Copilot', 'pct': pct,
                    'severity': 'critical' if pct >= 90 else 'warning' if pct >= 70 else 'normal',
                    'resets_at': resets})
    return out


MAX_BACKOFF = 900
CALM = 3600  # seconds without a refusal before the usage request is tried twice as often


def _rolled(limits, now):
    """A window whose reset has passed starts again from zero, even when the refresh failed."""
    for lim in limits:
        if lim.get('resets_at') and lim['resets_at'] <= now:
            lim.update(pct=0.0, severity='normal', resets_at=None)
    return limits


def view(doc, now, fetched_at=None):
    """The panel's data from an /api/oauth/usage document."""
    shares = {s.get('limit_index'): s for s in (doc.get('weekly_scoped_shares') or []) if isinstance(s, dict)}
    limits = []
    for idx, lim in enumerate(doc.get('limits') or []):
        if not isinstance(lim, dict):
            continue
        pct = _num(lim.get('percent_precise'))
        if pct is None:
            pct = _num(lim.get('percent'))
        if pct is None:
            continue
        kind = lim.get('kind') or '?'
        lbl = LIMIT_LABELS.get(kind, kind.replace('_', ' '))
        rec = {'kind': kind, 'label': lbl, 'short_label': lbl, 'group': 'Claude',
               'pct': pct, 'severity': lim.get('severity') or 'normal',
               'resets_at': iso(lim.get('resets_at'))}
        if kind == 'weekly_scoped':
            # e.g. Sonnet has its own weekly allowance; name it so a task can be sent there on purpose
            scope = _scope_name(lim.get('scope'))
            if scope:
                rec['label'] = rec['short_label'] = f'week {_short_scope(scope)}'
            sh = shares.get(idx)
            used, allow = _num((sh or {}).get('used_percent_of_weekly')), _num((sh or {}).get('allowance_percent_of_weekly'))
            if used is not None and allow:
                rec['share'] = {'used': used, 'allowance': allow}
        limits.append(rec)
    if not limits:
        for key, label in WINDOWS:
            w = doc.get(key)
            if isinstance(w, dict) and _num(w.get('utilization')) is not None:
                limits.append({'kind': key, 'label': label, 'short_label': label, 'group': 'Claude',
                               'pct': _num(w['utilization']), 'severity': 'normal',
                               'resets_at': iso(w.get('resets_at'))})
    ex = doc.get('extra_usage') or {}
    extra = None
    if isinstance(ex, dict) and ex.get('is_enabled'):
        extra = {'pct': _num(ex.get('utilization')), 'used': _num(ex.get('used_credits')),
                 'limit': _num(ex.get('monthly_limit')), 'currency': ex.get('currency') or ''}
    rows = ((doc.get('seven_day_breakdown') or {}).get('rows') or [])
    breakdown = sorted(({'name': r.get('display_name') or r.get('key') or '?', 'pct': _num(r.get('percent'))}
                        for r in rows if isinstance(r, dict) and _num(r.get('percent'))),
                       key=lambda r: -r['pct'])
    return {'limits': _rolled(limits, now), 'extra': extra, 'breakdown': breakdown,
            'age': now - fetched_at if fetched_at else None}


class ClaudeCollector:
    def __init__(self, credentials='~/.claude/.credentials.json', interval=60, background=True, fetch=get_json,
                 clock=time.time, proxy_host='', ssh_user='root', pool='auto', proxy_fetch=scan_antigravity_quota,
                 antigravity_cli='', local_fetch=scan_local_antigravity,
                 codex_credentials='', copilot=False, gh_token=read_gh_token,
                 opencode=False, opencode_cli='auto', opencode_models=(), opencode_fetch=scan_opencode_models):
        self.path, self.fetch, self.clock = credentials, fetch, clock
        self.proxy_host_cfg, self.ssh_user, self.pool = proxy_host, ssh_user, pool
        self.proxy_fetch = proxy_fetch
        self.antigravity_cli = resolve_antigravity_cli(antigravity_cli)
        self.local_fetch = local_fetch
        self.codex_path = codex_credentials
        self.creds = None
        self.codex_creds = None
        self.interval = interval
        self.pace, self.paced_at = interval, 0.0  # seconds between usage requests, see _keep_pace
        self.poller = Poller(self.fetch_usage, interval, background, clock)
        self.proxy_poller = Poller(self.fetch_proxy_usage, interval, background, clock) if proxy_host else None
        # the local `agy usage` call takes a couple of seconds and quota moves slowly
        self.local_poller = Poller(self.fetch_local_usage, max(interval, 120), background, clock) if self.antigravity_cli else None
        self.codex_poller = Poller(self.fetch_codex_usage, interval, background, clock) if codex_credentials else None
        self.gh_token = gh_token
        # monthly quotas move slowly: every 5 minutes is plenty
        self.copilot_poller = Poller(self.fetch_copilot_usage, max(interval, 300), background, clock) if copilot else None
        self.opencode_cli = resolve_opencode_cli(opencode_cli) if opencode else None
        self.opencode_models = tuple(opencode_models or ())
        self.opencode_fetch = opencode_fetch
        # models.dev catalog & opencode CLI change slowly: every 15 minutes is plenty
        self.opencode_poller = Poller(self.fetch_opencode_usage, max(interval, 900), background, clock) if opencode else None

    def fetch_usage(self):
        c = self.creds
        if not c:
            raise OSError('no credentials')
        if c['expires_at'] and c['expires_at'] <= self.clock():
            raise OSError(EXPIRED)
        try:
            doc = self.fetch(USAGE_URL, {'Authorization': f'Bearer {c["token"]}', 'anthropic-beta': 'oauth-2025-04-20',
                                         'User-Agent': 'piwnica-dashboard'}, timeout=10)
        except OSError as e:
            msg = str(e).replace(c['token'], '…')
            if msg.startswith('HTTP 429'):
                self._keep_pace(refused=True)
            raise OSError(EXPIRED if msg.startswith('HTTP 401') else msg) from None
        self._keep_pace(refused=False)
        return doc

    def _keep_pace(self, refused):
        """HTTP 429: every refusal halves the rate, down to one request per 15 min. The rate that got an answer
        stays for an hour; going straight back to a minute got every second request refused."""
        now = self.clock()
        if refused:
            self.pace, self.paced_at = min(self.pace * 2, MAX_BACKOFF), now
        elif self.pace > self.interval and now - self.paced_at >= CALM:
            self.pace, self.paced_at = max(self.pace / 2, self.interval), now

    def fetch_proxy_usage(self):
        host = resolve_proxy_host(self.proxy_host_cfg)
        if not host:
            return {'accounts': []}
        return self.proxy_fetch(host, ssh_user=self.ssh_user)

    def fetch_local_usage(self):
        return self.local_fetch(self.antigravity_cli)

    def fetch_codex_usage(self):
        c = self.codex_creds
        if not c:
            raise OSError('no codex credentials')
        headers = {'Authorization': f'Bearer {c["token"]}', 'Content-Type': 'application/json',
                   'User-Agent': 'codex-tui/0.149.1 (Linux; x86_64)'}
        if c.get('account_id'):
            headers['ChatGPT-Account-Id'] = c['account_id']
        try:
            return self.fetch(CODEX_USAGE_URL, headers, timeout=10)
        except OSError as e:
            raise OSError(str(e).replace(c['token'], '…')) from None

    def fetch_copilot_usage(self):
        tok = self.gh_token()
        if not tok:
            raise OSError('no gh login (gh auth login)')
        try:
            return self.fetch(COPILOT_USAGE_URL, {'Authorization': f'token {tok}', 'Accept': 'application/json',
                                                  'User-Agent': 'piwnica-dashboard'}, timeout=10)
        except OSError as e:
            raise OSError(str(e).replace(tok, '…')) from None

    def fetch_opencode_usage(self):
        return self.opencode_fetch(self.opencode_cli, fetch=self.fetch)

    def sample(self):
        self.creds = read_credentials(self.path)
        self.codex_creds = read_codex_credentials(self.codex_path) if self.codex_path else None
        local_limits, local_err, local_at = [], None, None
        if self.local_poller:
            lp = self.local_poller.poll()
            local_err = lp.error.split(': ', 1)[-1] if lp.error else None
            if lp.value:
                local_limits, acc_err = antigravity_view(lp.value, self.pool)
                local_err = local_err or acc_err
                local_at = lp.at
        proxy_limits, proxy_err, proxy_at, fallback_claude = [], None, None, []
        if self.proxy_poller and resolve_proxy_host(self.proxy_host_cfg):
            pp = self.proxy_poller.poll()
            proxy_err = pp.error.split(': ', 1)[-1] if pp.error else None
            if pp.value:
                proxy_limits, acc_err = antigravity_view(pp.value, self.pool)
                fallback_claude = status_cache_limits(pp.value.get('claude_cache'))
                proxy_err = proxy_err or acc_err
                proxy_at = pp.at
        codex_limits, codex_err, codex_at = [], None, None
        if self.codex_poller and self.codex_creds:
            cp = self.codex_poller.poll()
            codex_err = cp.error.split(': ', 1)[-1] if cp.error else None
            if cp.value:
                codex_limits = codex_view(cp.value)
                codex_at = cp.at
        copilot_limits, copilot_err, copilot_at = [], None, None
        if self.copilot_poller:
            gp = self.copilot_poller.poll()
            copilot_err = gp.error.split(': ', 1)[-1] if gp.error else None
            if gp.value:
                copilot_limits = copilot_view(gp.value)
                copilot_at = gp.at
        opencode_limits, opencode_err, opencode_at = [], None, None
        if self.opencode_poller:
            op = self.opencode_poller.poll()
            opencode_err = op.error.split(': ', 1)[-1] if op.error else None
            if op.value:
                opencode_limits = opencode_view(op.value, self.opencode_models)
                opencode_err = opencode_err or op.value.get('error')
                opencode_at = op.at
        extra_limits = local_limits + proxy_limits + codex_limits + copilot_limits + opencode_limits
        extra_at = local_at or proxy_at or codex_at or copilot_at or opencode_at
        extra_err = ' · '.join(filter(None, (local_err, proxy_err, codex_err, copilot_err, opencode_err))) or None
        if not self.creds:
            if fallback_claude or extra_limits:
                now = self.clock()
                return {'limits': fallback_claude + extra_limits, 'extra': None, 'breakdown': [],
                        'age': now - extra_at if extra_at else None, 'plan': None,
                        'error': ' · '.join(filter(None, ('no local credentials', extra_err)))}
            return {'error': 'no credentials'}
        p = self.poller.poll()
        p.interval = max(self.pace, self.interval)
        err = p.error.split(': ', 1)[-1] if p.error else None  # Poller prefixes the exception type
        if err and not p.value and fallback_claude and err.startswith('HTTP 429'):
            err = None
        combined_err = ' · '.join(filter(None, (err, extra_err))) or None
        if not p.value:
            if fallback_claude or extra_limits:
                now = self.clock()
                return {'limits': fallback_claude + extra_limits, 'extra': None, 'breakdown': [],
                        'age': now - extra_at if extra_at else None, 'plan': self.creds['plan'],
                        'error': combined_err}
            return {'error': err or 'connecting…', 'plan': self.creds['plan']}
        out = view(p.value, self.clock(), p.at)
        out['limits'].extend(extra_limits)
        out['plan'] = self.creds['plan']
        out['error'] = combined_err  # a failed refresh keeps the last numbers, with the error underneath
        return out
