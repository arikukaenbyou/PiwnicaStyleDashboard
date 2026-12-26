"""Which model a Vikunja task needs, and whether an agent can do it now: one short `claude -p` call on
Sonnet (effort low) with structured output, on the owner's Claude Code login -- no API key here.

The call has no tools, no MCP servers and no user settings (so no hooks: nothing of it lands in the
Genesis conversation history), and is not saved as a session. Without `claude`, or when it fails, the
answer is the default: Sonnet, ready, "bez oceny".
"""
import json
import os
import shutil
import subprocess

SCHEMA = {
    'type': 'object',
    'properties': {
        'ready': {'type': 'boolean'},
        'model': {'type': 'string', 'enum': ['sonnet', 'opus']},
        'reason': {'type': 'string'},
    },
    'required': ['ready', 'model', 'reason'],
    'additionalProperties': False,
}

PROMPT = """Oceniasz zadanie z kolejki Vikunja dla agenta kodującego (Claude Code w wątku T3 Code).
Odpowiedz polami:
- ready: true, gdy agent może je zrobić teraz sam. false, gdy najpierw czeka na właściciela
  (decyzja, test w grze, wygenerowanie grafik albo wideo, krok fizyczny) albo to nie jest praca w repo.
- model: "opus", gdy zadanie jest trudne: architektura, kontrakt między repo, bezpieczeństwo, migracja danych,
  szukanie przyczyny błędu w nieznanym kodzie, duży refaktor wielu plików, niejasne wymagania.
  W pozostałych przypadkach "sonnet": jasny opis, jeden obszar, UI według wzoru, testy, dokumentacja, zmiany mechaniczne.
- reason: jedno krótkie zdanie po polsku (do 120 znaków), dlaczego.

Repo: {repo}
Tytuł: {title}
Opis:
{text}
"""

DEFAULT = {'ready': True, 'model': 'sonnet', 'reason': 'bez oceny'}


def command(claude, model, prompt):
    return [claude, '-p', '--model', model, '--effort', 'low', '--tools', '', '--strict-mcp-config',
            '--setting-sources', '', '--no-session-persistence', '--output-format', 'json',
            '--json-schema', json.dumps(SCHEMA), prompt]


def parse(stdout):
    """The verdict from `claude -p --output-format json` output, or None."""
    try:
        doc = json.loads(stdout)
    except ValueError:
        return None
    out = doc.get('structured_output') if isinstance(doc, dict) else None
    if not isinstance(out, dict):
        try:
            out = json.loads(doc.get('result') or '')
        except (ValueError, TypeError, AttributeError):
            return None
    if not isinstance(out, dict) or out.get('model') not in ('sonnet', 'opus'):
        return None
    return {'ready': bool(out.get('ready', True)), 'model': out['model'], 'reason': str(out.get('reason') or '')[:160]}


def program(name, home='~'):
    """Where a command is, or None. ~/.local/bin counts too: a dashboard started as a systemd user unit gets a PATH
    without it, and `claude` and `t3` install themselves there."""
    name = os.path.expanduser(name)
    return shutil.which(name) or shutil.which(name, path=os.path.join(os.path.expanduser(home), '.local', 'bin'))


def triage(task, claude='claude', model='claude-sonnet-5-6', timeout=180, run=subprocess.run, cwd=None):
    """{'ready', 'model': 'sonnet' | 'opus', 'reason', 'error'} for a candidate from collect.vikunja."""
    exe = program(claude)
    if not exe:
        return dict(DEFAULT, error='claude not found')
    prompt = PROMPT.format(repo=task.get('repo') or '?', title=task.get('title') or '?',
                           text=(task.get('text') or '')[:2000])
    try:
        p = run(command(exe, model, prompt), capture_output=True, text=True, timeout=timeout, cwd=cwd,
                stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return dict(DEFAULT, error=f'{type(e).__name__}: {e}'[:120])
    verdict = parse(p.stdout)
    if verdict is None:
        return dict(DEFAULT, error=f'claude exit {p.returncode}: {(p.stderr or p.stdout or "")[-100:]}'.strip())
    return dict(verdict, error=None)
