import json
import os
import subprocess
import tempfile
import unittest

from piwnica_dashboard import triage

TASK = {'id': 7, 'title': 'Przycisk odśwież', 'repo': 'piwnica', 'text': 'Dodać przycisk {jak inne}.'}


class Done:
    def __init__(self, stdout, code=0, stderr=''):
        self.stdout, self.returncode, self.stderr = stdout, code, stderr


class TestTriage(unittest.TestCase):
    def test_parse_structured_output_then_result_text(self):
        out = {'structured_output': {'ready': True, 'model': 'opus', 'reason': 'kontrakt API'}}
        self.assertEqual(triage.parse(json.dumps(out)), {'ready': True, 'model': 'opus', 'reason': 'kontrakt API'})
        out = {'result': json.dumps({'ready': False, 'model': 'sonnet', 'reason': 'czeka na grafiki'})}
        self.assertEqual(triage.parse(json.dumps(out))['ready'], False)
        self.assertIsNone(triage.parse('not json'))
        self.assertIsNone(triage.parse(json.dumps({'structured_output': {'model': 'haiku'}})))

    def test_command_has_no_tools_no_mcp_no_settings_and_the_schema(self):
        cmd = triage.command('/bin/claude', 'claude-sonnet-5-6', 'P')
        self.assertEqual(cmd[:4], ['/bin/claude', '-p', '--model', 'claude-sonnet-5-6'])
        for flag, value in (('--tools', ''), ('--setting-sources', ''), ('--effort', 'low'), ('--output-format', 'json')):
            self.assertEqual(cmd[cmd.index(flag) + 1], value)
        self.assertIn('--strict-mcp-config', cmd)
        self.assertIn('--no-session-persistence', cmd)
        self.assertEqual(json.loads(cmd[cmd.index('--json-schema') + 1])['required'], ['ready', 'model', 'reason'])
        self.assertEqual(cmd[-1], 'P')

    def test_triage_sends_the_task_and_reads_the_verdict(self):
        seen = {}

        def run(cmd, **kw):
            seen['prompt'], seen['kw'] = cmd[-1], kw
            return Done(json.dumps({'structured_output': {'ready': True, 'model': 'sonnet', 'reason': 'jasne UI'}}))

        v = triage.triage(TASK, claude='/bin/true', run=run)
        self.assertEqual(v, {'ready': True, 'model': 'sonnet', 'reason': 'jasne UI', 'error': None})
        self.assertIn('Przycisk odśwież', seen['prompt'])
        self.assertIn('{jak inne}', seen['prompt'])  # braces in a description are text, not a template
        self.assertEqual(seen['kw']['stdin'], subprocess.DEVNULL)

    def test_a_program_in_local_bin_is_found_without_it_in_path(self):
        with tempfile.TemporaryDirectory() as home:
            exe = os.path.join(home, '.local', 'bin', 'no-such-tool-xyz')
            os.makedirs(os.path.dirname(exe))
            with open(exe, 'w') as f:
                f.write('#!/bin/sh\n')
            self.assertIsNone(triage.program('no-such-tool-xyz', home=home))  # not executable
            os.chmod(exe, 0o755)
            self.assertEqual(triage.program('no-such-tool-xyz', home=home), exe)
        self.assertEqual(triage.program('/bin/sh'), '/bin/sh')

    def test_falls_back_to_sonnet_on_any_trouble(self):
        def boom(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, 1)
        for v in (triage.triage(TASK, claude='/bin/true', run=boom),
                  triage.triage(TASK, claude='/bin/true', run=lambda c, **k: Done('', 1, 'rate limited')),
                  triage.triage(TASK, claude='no-such-claude-here')):
            self.assertEqual((v['model'], v['ready']), ('sonnet', True))
            self.assertTrue(v['error'])


if __name__ == '__main__':
    unittest.main()
