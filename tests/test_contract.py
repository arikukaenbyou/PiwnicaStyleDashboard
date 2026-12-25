"""docs/CONTRACT.md against the code: the listed /api/ routes and the example documents."""
import ast
import copy
import json
import pathlib
import re
import unittest

from piwnica_dashboard.collect import afterlife, updater_status, updates
from piwnica_dashboard.draw import Dashboard

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOC = (ROOT / 'docs' / 'CONTRACT.md').read_text(encoding='utf-8')
NOW = afterlife.iso('2026-01-05T12:00:00Z')
ROUTE = re.compile(r'/api/[\w\-./{}]*')


def normalized(path):
    # two fields in a row (path and then the query variable) are one placeholder
    return re.sub(r'(\{[^}]*\})+', '{}', path).rstrip('/.')


def literals(tree):
    """(source text of every string literal with {} for f-string fields, the enclosing calls' names)."""
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef)) and n.body
            and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    inner = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
    for n in ast.walk(tree):
        if isinstance(n, ast.JoinedStr):
            yield ''.join(v.value if isinstance(v, ast.Constant) else '{}' for v in n.values)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs | inner:
            yield '\n'.join(ln for ln in n.value.splitlines() if not ln.lstrip().startswith('#'))


def code_routes():
    found = set()
    for path in sorted((ROOT / 'piwnica_dashboard').rglob('*.py')) + sorted((ROOT / 'scripts').glob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for text in literals(tree):
            found.update(normalized(m) for m in ROUTE.findall(text))
            if text.endswith('actions/runners'):  # builds.py joins these onto /api/v1/
                found.add(f'/api/v1/{text}')
        # vikunja.py: self._get('/tasks…', …) is joined onto /api/v1
        for n in ast.walk(tree):
            if path.name == 'vikunja.py' and isinstance(n, ast.Call) and getattr(n.func, 'attr', '') == '_get':
                arg = n.args[0]
                parts = arg.values if isinstance(arg, ast.JoinedStr) else [arg]
                found.add(normalized('/api/v1' + ''.join(v.value if isinstance(v, ast.Constant) else '{}' for v in parts)))
    return found - {'/api/v1{}', '/api/v1/{}', '/api/v1'}  # the joining templates themselves


def example(name):
    m = re.search(rf'<!-- przyklad: {name} -->\n```json\n(.*?)\n```', DOC, re.S)
    return json.loads(m.group(1))


def draw_now(doc):
    dash = object.__new__(Dashboard)
    out = []
    dash.panel = lambda cr, rect, title: None
    dash.fit = lambda cr, s, size, w, bold=False: s
    dash.text = lambda cr, x, y, s, size, color, bold=False, align='left': out.append(s)
    dash.row_bar = lambda cr, x, y, w, label, pct, value, color=None, lw=None: out.append(f'{label}: {value}')
    dash.draw_now(None, (0, 0, 440, 220), {'now': doc})
    return out


def without_each_field(doc):
    """Copies of the document, each with one field removed (at any depth)."""
    def paths(node, at=()):
        items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
        for k, v in items:
            if isinstance(node, dict):
                yield at + (k,)
            yield from paths(v, at + (k,))

    for p in paths(doc):
        d = copy.deepcopy(doc)
        node = d
        for k in p[:-1]:
            node = node[k]
        del node[p[-1]]
        yield p, d


class TestRoutes(unittest.TestCase):
    def test_the_table_lists_exactly_the_routes_in_the_code(self):
        documented = {normalized(m.split('?')[0]) for m in re.findall(r'^\| `GET (/api/[^`]+)` \|', DOC, re.M)}
        self.assertEqual(documented, code_routes())


class TestExamples(unittest.TestCase):
    def test_inventory(self):
        v = updates.view(example('inventory'), NOW)
        self.assertEqual((v['counts']['attention'], v['counts']['ok'], v['total'], v['age']), (1, 1, 2, 0))
        self.assertEqual([(i['id'], i['latestVersion']) for i in v['items']], [('svc:przyklad', '2.0')])

    def test_updater_status(self):
        v = updater_status.view(example('updater'), NOW, NOW, 300)
        run = v['run']
        self.assertEqual((run['kind'], run['state'], run['duration'], run['error']),
                         ('apply', 'failed', 180, 'apt zakończył się błędem'))
        self.assertEqual([(t['name'], t['state']) for t in v['targets']], [('Host', 'failed')])
        self.assertEqual((v['last_check']['pending'], v['last_check']['security']), (2, 1))

    def test_now(self):
        doc = example('now')
        got = afterlife.AfterlifeCollector(token_file='/nie/ma', background=False,
                                           fetch=lambda url, headers=None: doc).fetch_now()
        self.assertEqual(draw_now(got), [
            'Przykładowe zadanie', '~25 min · termin dziś', 'or: Zapasowe zadanie',
            'next fixed: Przykładowe spotkanie', 'chaos: 34 sporo w powietrzu', 'most: 3 rzeczy po terminie (3)',
            'dzień: 60% · zapas 0,2 d', 'majster 4: 1234 XP'])

    def test_state(self):
        g = afterlife.game_view(example('state'), NOW)
        # the optional task does not count; the one with its own reset does, though its periodKey differs
        self.assertEqual((g['done'], g['tasks'], g['critical_left']), (1, 2, 1))
        self.assertEqual((g['premium']['pulls'], g['event']['name'], g['advice']),
                         (10, 'Przykładowy event', 'Przykładowa rada'))

    def test_a_task_with_its_own_reset_is_undone_after_it(self):
        state = example('state')
        state['tasks'][1]['done'] = True
        self.assertEqual(afterlife.game_view(state, NOW)['done'], 2)
        self.assertEqual(afterlife.game_view(state, afterlife.iso('2026-01-06T06:00:00Z'))['done'], 0)

    def test_a_missing_field_never_raises(self):
        readers = {'inventory': lambda d: updates.view(d, NOW),
                   'updater': lambda d: updater_status.view(d, NOW, NOW, 300),
                   'now': draw_now,
                   'state': lambda d: afterlife.game_view(d, NOW)}
        for name, read in readers.items():
            for path, doc in without_each_field(example(name)):
                with self.subTest(name, path=path):
                    read(doc)


if __name__ == '__main__':
    unittest.main()
