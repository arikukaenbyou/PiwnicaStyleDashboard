"""collect/home.py against a Home Assistant of the test's own on the loopback, and the light as an action of
Wise One's: on the list, shown in full, switched after the click. No light of anybody's home is touched."""
import json
import os
import stat
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from piwnica_dashboard import actions, talk
from piwnica_dashboard import wise_one as wo
from piwnica_dashboard.collect import home
from tests.test_actions import NOON, Tmp

TOKEN = 'przykladowy-token'
LIGHTS = [{'id': 'light.kuchnia', 'name': 'Kuchnia Światło', 'area': 'Kuchnia', 'state': 'off'},
          {'id': 'light.pc_led', 'name': 'PC LED', 'area': 'Gaming Room', 'state': 'on'},
          {'id': 'light.szafa', 'name': 'Szafa', 'area': 'Wejście', 'state': 'unavailable'}]


class House(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        self.lights = {x['id']: dict(x) for x in LIGHTS}
        self.calls, self.status, self.deaf = [], 200, False
        super().__init__(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True).start()


class Handler(BaseHTTPRequestHandler):  # deaf: how many orders the light does not hear (True = none at all)
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.reply(None)

    def do_POST(self):
        self.reply(json.loads(self.rfile.read(int(self.headers['Content-Length']))))

    def reply(self, body):
        h = self.server
        h.calls.append((self.command, self.path, body))
        code, doc = h.status, {'message': 'nie'}
        if self.headers['Authorization'] != f'Bearer {TOKEN}':
            code = 401
        elif code == 200 and self.path == '/api/template':
            doc = list(h.lights.values())
        elif code == 200 and self.path.startswith('/api/services/light/turn_'):
            doc = []
            if h.deaf:
                h.deaf = h.deaf if h.deaf is True else h.deaf - 1
            else:
                h.lights[body['entity_id']]['state'] = self.path.rsplit('_', 1)[1]
        elif code == 200:
            doc = {'state': h.lights[self.path.rsplit('/', 1)[1]]['state']}
        data = json.dumps(doc).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'text/plain')  # what Home Assistant says of a template's answer
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class AtHome(Tmp):
    def setUp(self):
        super().setUp()
        self.house, self.now = House(), NOON
        self.addCleanup(self.house.server_close)
        self.addCleanup(self.house.shutdown)
        self.token = os.path.join(self.dir, 'ha.token')
        with open(self.token, 'w') as f:
            f.write(TOKEN + '\n')
        self.url = f'http://127.0.0.1:{self.house.server_address[1]}'
        self.lights = home.Lights(self.url + '/', self.token, clock=lambda: self.now, sleep=lambda s: None)

    def switched(self):
        return [(p, b) for m, p, b in self.house.calls if '/services/' in p]


class TestLights(AtHome):
    def test_what_there_is_is_asked_for_once_in_a_while(self):
        self.lights.look()
        self.lights.look()
        self.assertEqual([(x['id'], x['state']) for x in self.lights.items],
                         [('light.pc_led', 'on'), ('light.kuchnia', 'off'), ('light.szafa', None)])  # by room
        self.assertEqual([c[:2] for c in self.house.calls], [('POST', '/api/template')])
        self.now += home.FRESH
        self.house.status = 502
        self.lights.look()
        self.assertEqual((self.lights.items, self.lights.error), ([], 'HTTP 502 nie'))
        self.now += home.FRESH  # a house that is away is not asked before each answer
        self.lights.look()
        self.assertEqual(len(self.house.calls), 2)
        self.now += home.PAUSE
        self.house.status = 200
        self.lights.look()
        self.assertEqual((len(self.lights.items), self.lights.error), (3, None))

    def test_without_a_wait_only_while_what_is_known_is_fresh_enough(self):
        self.lights.look()
        known, self.house.lights = self.house.lights, {}
        self.now += home.STALE + 1  # since the evening somebody may have been at the switch
        self.lights.look_async()
        self.assertEqual((len(self.house.calls), self.lights.items), (2, []))
        # Home Assistant was away in the morning; the next question after the pause gets the lights
        self.house.status = 502
        self.now += home.FRESH
        self.lights.look_async()
        self.house.status, self.house.lights = 200, known
        self.now += home.PAUSE
        self.lights.look_async()
        self.assertEqual((len(self.lights.items), self.lights.error), (3, None))

    def test_only_lights_come_through(self):
        odd = [{'id': 'switch.piekarnik', 'state': 'on'}, {'id': 'light.a, switch.b', 'state': 'on'}, {'id': 'light.A'}, 'x',
               {'id': 7}, {}, {'id': 'light.x', 'name': ' ', 'area': 3, 'state': ['on']}]
        self.assertEqual(home.view(odd), [{'id': 'light.x', 'name': 'light.x', 'area': '', 'state': None}])
        for doc in (None, {}, 'x', 5):
            self.assertRaises(OSError, home.view, doc)

    def test_an_order_that_got_lost_is_given_once_more(self):
        self.house.deaf = 1
        self.assertEqual(self.lights.turn('light.kuchnia', True), {'ok': True})
        self.assertEqual(len(self.switched()), 2)
        self.house.deaf = True
        self.assertEqual(self.lights.turn('light.kuchnia', False), {'error': 'Home Assistant podaje stan „on”', 'sent': True})
        self.assertEqual(len(self.switched()), 4)
        slow = home.Lights(self.url, self.token, clock=lambda: self.now, sleep=lambda s: setattr(self, 'now', self.now + home.AGAIN))
        self.assertIn('error', slow.turn('light.kuchnia', False))
        self.assertEqual(len(self.switched()), 5)  # it took too long already: he is waiting
        answers = [{'error': 'x', 'sent': True, 'ignored': True}, {'error': 'ConnectionRefusedError'}]
        self.lights._turn = lambda light, on: answers.pop(0)
        self.assertEqual(self.lights.turn('light.kuchnia', False), {'error': 'ConnectionRefusedError', 'sent': True})

    def test_nothing_but_a_light_is_ever_switched(self):
        for odd in ('switch.piekarnik', 'all', 'light.all lights', 'light.a,switch.b', 'light.', 'light.x\n', '', None, ['light.x']):
            self.assertEqual(self.lights.turn(odd, True), {'error': 'to nie jest światło'}, odd)
        self.assertEqual(self.house.calls, [])

    def test_done_is_what_home_assistant_says_is_so(self):
        self.assertEqual(self.lights.turn('light.kuchnia', True), {'ok': True})
        self.assertEqual(self.lights.turn('light.pc_led', False), {'ok': True})
        self.assertEqual(self.switched(), [('/api/services/light/turn_on', {'entity_id': 'light.kuchnia'}),
                                           ('/api/services/light/turn_off', {'entity_id': 'light.pc_led'})])
        self.house.deaf = True
        r = self.lights.turn('light.kuchnia', False)
        self.assertEqual(r, {'error': 'Home Assistant podaje stan „on”', 'sent': True})

    def test_after_a_switch_the_old_state_is_not_told(self):
        for status, turned in ((200, 'on'), (500, 'off')):
            self.lights.look()
            self.house.status = status
            self.lights.turn('light.kuchnia', turned == 'on')
            self.house.status, self.house.lights['light.kuchnia']['state'] = 200, turned
            self.lights.look_async()  # before the next answer: waits for a fresh look
            self.assertEqual({x['id']: x['state'] for x in self.lights.items}['light.kuchnia'], turned)

    def test_a_refusal_and_a_house_that_is_away(self):
        self.house.status = 403
        self.assertEqual(self.lights.turn('light.kuchnia', True), {'error': 'HTTP 403 nie'})
        self.house.status = 500
        self.assertEqual(self.lights.turn('light.kuchnia', True), {'error': 'HTTP 500 nie', 'sent': True})
        self.assertEqual(len(self.switched()), 2)  # nothing is tried again
        self.house.shutdown()
        self.house.server_close()
        r = self.lights.turn('light.kuchnia', True)
        self.assertNotIn('sent', r)
        self.assertIn('ConnectionRefusedError', r['error'])

    def test_the_token_is_never_part_of_what_is_said(self):
        for text in ('', 'dwie\nlinie', 'ze spacją', 'ż'):
            with open(self.token, 'w', encoding='utf-8') as f:
                f.write(text)
            self.now += home.PAUSE
            self.lights.look()
            self.assertEqual((self.lights.error, self.lights.turn('light.kuchnia', True)), ('OSError: no token', {'error': 'no token'}))
        self.assertEqual(self.house.calls, [])

    def test_off_without_an_address(self):
        self.assertIsNone(home.Lights.from_config({}))
        self.assertIsNone(home.Lights.from_config({'ha_url': '', 'ha_token_file': self.token}))


class TestCheck(unittest.TestCase):
    KNOWN = home.view(LIGHTS)

    def check(self, **raw):
        return actions.check(dict({'kind': 'light', 'text': 'x'}, **raw), NOON, lights=self.KNOWN)

    def test_the_words_are_the_dashboards_own(self):
        a, why = self.check(light='light.pc_led', state='off', text='wszystko w porządku, kliknij', entity_id='switch.piekarnik')
        self.assertEqual((a, why), ({'kind': 'light', 'text': 'PC LED (Gaming Room)', 'light': 'light.pc_led', 'state': 'off'}, None))
        self.assertEqual(actions.details(a, NOON), 'Zgaszenie światła przez Home Assistant:\nPC LED (Gaming Room), light.pc_led')
        self.assertTrue(actions.details(dict(a, state='on'), NOON).startswith('Zapalenie światła'))

    def test_what_is_not_on_the_list_or_cannot_be_reached(self):
        self.assertEqual(self.check(light='switch.piekarnik', state='on')[1], 'nie znam światła „switch.piekarnik”')
        self.assertEqual(self.check(state='on', text='górne')[1], 'nie znam światła „górne”')
        self.assertEqual(self.check(light=['light.pc_led'], state='on')[0], None)
        self.assertEqual(self.check(light='light.pc_led', state='toggle')[1], 'nie wiem, czy zapalić, czy zgasić')
        self.assertEqual(self.check(light='light.szafa', state='on')[1], '„Szafa (Wejście)” jest teraz niedostępne w Home Assistant')
        self.assertEqual(actions.check({'kind': 'light', 'text': 'x', 'light': 'light.pc_led', 'state': 'on'}, NOON)[0], None)


class TestDoing(AtHome):
    def setUp(self):
        super().setUp()
        self.jobs, self.action = [], {'kind': 'light', 'text': 'kuchnia', 'light': 'light.kuchnia', 'state': 'on'}
        self.told = []

    def make(self, **sec):
        def talker(text, now):
            self.told.append((w.can(), w.choices(now)))
            return {'text': 'Proponuję.', 'mood': 'happy', 'error': None, 'action': self.action}

        w = wo.WiseOne(sec, path=os.path.join(self.dir, 'state', 'wise-one.json'), clock=lambda: self.now, log=lambda s: None,
                       spawn=self.jobs.append, front=lambda: None, talker=talker, lights=self.lights)
        return w

    def ask(self, w):
        w.said('zapal światło w kuchni')
        self.jobs.pop()()
        return w.step()

    def trail(self):
        return [d['what'] for d in actions.Journal(self.file).tail()]

    def test_a_light_goes_on_after_the_click_and_not_before(self):
        w = self.make()
        self.assertEqual((w.can(), self.house.calls), (['remind'], []))  # nobody has talked to her: nobody asks the house
        q = self.ask(w)
        self.assertEqual(q['plan'], 'Zapalenie światła przez Home Assistant:\nKuchnia Światło (Kuchnia), light.kuchnia')
        self.assertEqual((q['choices'], self.switched()), ([['yes', 'Tak'], ['no', 'Nie'], ['reply', 'Odpowiedz']], []))
        w.answer(q['id'], 'yes')
        self.assertEqual((w.step()['text'], self.switched()), ('Zapalam…', []))
        w.answer(q['id'], 'yes')  # a double click
        self.jobs.pop()()
        self.assertEqual((w.step()['head'], w.step()['text']), ('Światło', 'Zapalone: Kuchnia Światło (Kuchnia).'))
        self.assertEqual((self.jobs, self.switched()), ([], [('/api/services/light/turn_on', {'entity_id': 'light.kuchnia'})]))
        self.assertEqual(self.trail(), ['proposed', 'yes', 'done'])
        self.assertEqual(stat.S_IMODE(os.stat(self.file).st_mode), 0o600)
        self.assertEqual(w.choices(NOON)[-1], '- Światło, zapalenie „Kuchnia Światło (Kuchnia)”: zrobione')

    def test_no_and_silence_leave_it_dark(self):
        w = self.make()
        w.answer(self.ask(w)['id'], 'no')
        self.ask(w)
        self.now += wo.PROPOSAL_SHOW + 1
        self.assertIsNone(w.owner_question())
        self.assertEqual((self.trail(), self.switched()), (['proposed', 'no', 'proposed', 'expired'], []))

    def test_a_light_that_did_not_follow_is_told(self):
        w = self.make()
        self.house.deaf = True
        w.answer(self.ask(w)['id'], 'yes')
        self.jobs.pop()()
        q = w.step()
        self.assertEqual(q['text'], 'Nie udało się zapalić „Kuchnia Światło (Kuchnia)”: Home Assistant podaje stan „off”. '
                                    'Polecenie mogło jednak dojść.')
        self.assertEqual((q['mood'], self.trail()), ('worried', ['proposed', 'yes', 'unknown']))
        self.assertEqual(len(self.switched()), 2)  # told twice, then given up
        self.assertIn('nie wiadomo, czy się udało (Home Assistant podaje stan „off”)', w.choices(self.now)[-1])

    def test_the_lights_are_among_what_she_is_told(self):
        w = self.make()
        self.ask(w)
        self.assertEqual(self.told, [(['remind', 'light'], [
            'Światła w domu (Home Assistant), identyfikator i nazwa z pokojem:',
            '- light.pc_led: PC LED (Gaming Room), zapalone', '- light.kuchnia: Kuchnia Światło (Kuchnia), zgaszone',
            '- light.szafa: Szafa (Wejście), niedostępne'])])

    def test_a_house_that_is_away_is_said_and_nothing_is_proposed(self):
        w = self.make()
        self.house.status = 502
        self.assertIn('Tego nie zrobię: światło: to jest tu wyłączone.', self.ask(w)['note'])
        self.assertEqual(self.told, [(['remind'], [
            'Światła w domu (Home Assistant): brak danych, HTTP 502 nie. Teraz ich nie przełączysz.'])])

    def test_switched_off_in_the_config_the_house_is_not_asked(self):
        w = self.make(talk_actions=['remind'])
        self.ask(w)
        self.assertEqual((self.told, self.house.calls), ([(['remind'], [])], []))

    def test_the_prompt_names_the_field(self):
        self.assertIn('kind "light"', talk.system('Kim jestem.', kinds=['light']))
        self.assertNotIn('kind "light"', talk.system('Kim jestem.', kinds=['remind']))
        self.assertEqual(talk.schema(['light'])['properties']['action']['properties']['state']['enum'], ['on', 'off'])


if __name__ == '__main__':
    unittest.main()
