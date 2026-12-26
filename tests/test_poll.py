"""collect/poll.py's HTTP: get_json and send_json against a server on this machine's loopback, the only
network these tests touch."""
import http.client
import http.server
import json
import threading
import time
import unittest

from piwnica_dashboard.collect import poll


class Handler(http.server.BaseHTTPRequestHandler):
    """Answers a path with what the test put into the server's `routes`: (status, body, {'pause', 'location',
    'length', 'chunked'}). A body given as a list goes out piece by piece, `pause` seconds apart. `length`
    is the Content-Length to claim instead of the true one; `chunked` sends the body as it is under
    Transfer-Encoding: chunked (the test writes the chunks, or breaks them off)."""

    def log_message(self, *args):  # nothing on the test's stderr
        pass

    def answer(self):
        sent = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        self.server.seen.append({'method': self.command, 'path': self.path, 'headers': dict(self.headers.items()),
                                 'body': sent})
        status, body, more = self.server.routes.get(self.path, (404, b'', {}))
        parts = body if isinstance(body, list) else [body]
        self.send_response(status)
        if more.get('chunked'):
            self.send_header('Transfer-Encoding', 'chunked')
        else:
            self.send_header('Content-Length', str(more.get('length', sum(map(len, parts)))))
        self.send_header('Connection', 'close')
        if more.get('location'):
            self.send_header('Location', more['location'])
        self.end_headers()
        try:
            for i, part in enumerate(parts):
                if i:
                    time.sleep(more.get('pause', 0))
                self.wfile.write(part)
                self.wfile.flush()
        except OSError:
            pass  # the client gave up on a slow or a long answer: that is what the test asked for

    do_GET = do_POST = answer


class TestSendJson(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.server.daemon_threads = True
        cls.server.routes, cls.server.seen = {}, []
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f'http://127.0.0.1:{cls.server.server_address[1]}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.server.routes.clear()
        self.server.seen.clear()

    def route(self, path, status=200, body=b'', **more):
        if isinstance(body, (dict, list)) and not (isinstance(body, list) and body and isinstance(body[0], bytes)):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.server.routes[path] = (status, body, more)
        return self.base + path

    def trouble(self, *args, **kw):
        with self.assertRaises(OSError) as c:
            poll.send_json(*args, **kw)
        return str(c.exception)

    def test_a_get_reads_the_document_and_carries_the_headers(self):
        url = self.route('/doc?kind=a%20b', body={'name': 'zażółć', 'n': 1})
        self.assertEqual(poll.get_json(url, {'Authorization': 'Bearer t'}), {'name': 'zażółć', 'n': 1})
        seen = self.server.seen[0]
        self.assertEqual((seen['method'], seen['path'], seen['body']), ('GET', '/doc?kind=a%20b', b''))
        self.assertEqual((seen['headers']['Authorization'], seen['headers']['Accept']), ('Bearer t', 'application/json'))
        self.assertNotIn('Content-Type', seen['headers'])

    def test_a_post_carries_the_document_as_json(self):
        url = self.route('/memory', body={'saved': 1})
        said = {'turns': [{'you': 'zażółć gęślą jaźń', 'she': '„Tak”.'}], 'notes': []}
        self.assertEqual(poll.send_json(url, {'Authorization': 'Bearer t'}, method='POST', body=said), {'saved': 1})
        seen = self.server.seen[0]
        self.assertEqual((seen['method'], seen['headers']['Content-Type'], json.loads(seen['body'])),
                         ('POST', 'application/json', said))
        self.assertIn('zażółć gęślą jaźń'.encode(), seen['body'])  # as it is, not escaped
        self.assertEqual(int(seen['headers']['Content-Length']), len(seen['body']))

    def test_an_answer_to_a_post_may_be_empty_or_plain_words_a_get_has_to_be_a_document(self):
        self.assertIsNone(poll.send_json(self.route('/empty', 204), method='POST', body={}))
        self.assertIsNone(poll.send_json(self.route('/words', 200, b'OK'), method='POST', body={}))
        self.assertIsNone(poll.send_json(self.route('/blank', 201, b' \n'), method='POST', body={}))
        with self.assertRaises(ValueError):
            poll.get_json(self.route('/nothing', 200, b''))
        with self.assertRaises(ValueError):
            poll.get_json(self.route('/page', 200, b'<html>'))

    def test_every_status_but_2xx_is_an_error_with_the_servers_own_words(self):
        for status, body, said in ((403, {'message': 'not the owner'}, 'HTTP 403 not the owner'),
                                   (400, {'error': 'bad turns'}, 'HTTP 400 bad turns'),
                                   (404, b'<html>Not Found</html>', 'HTTP 404'), (500, [1], 'HTTP 500'), (503, b'', 'HTTP 503')):
            with self.subTest(status=status):
                url = self.route(f'/s{status}', status, body)
                self.assertEqual(self.trouble(url), said)
                self.assertEqual(self.trouble(url, method='POST', body={'a': 1}), said)

    def test_a_redirect_is_an_error_and_is_not_followed(self):
        self.route('/there', body={'reached': True})
        for status in (301, 302, 307, 308):
            with self.subTest(status=status):
                url = self.route(f'/moved{status}', status, b'', location='/there')
                self.assertEqual(self.trouble(url, {'Authorization': 'Bearer t'}), f'HTTP {status}')
                # not "done" either: an empty answer to a POST is None only with a 2xx
                self.assertEqual(self.trouble(url, {'Authorization': 'Bearer t'}, method='POST', body={'a': 1}),
                                 f'HTTP {status}')
        self.assertNotIn('/there', [s['path'] for s in self.server.seen])  # the token went nowhere else

    def test_an_answer_longer_than_asked_for_is_not_read_to_its_end(self):
        url = self.route('/long', body=b'{"x": "' + b'a' * 5000 + b'"}')
        self.assertEqual(self.trouble(url, max_bytes=1000), 'the answer is longer than 1000 bytes')
        self.assertEqual(len(poll.send_json(url, max_bytes=6000)['x']), 5000)
        self.assertEqual(len(poll.send_json(url)['x']), 5000)  # no bound unless asked for
        # the status is the trouble to tell, however long the page that came with it
        self.assertEqual(self.trouble(self.route('/long-no', 502, b'x' * 5000), max_bytes=1000), 'HTTP 502')

    def test_a_body_that_comes_too_slowly_is_given_up(self):
        parts = [b'{"x": "'] + [b'a' * 10] * 20 + [b'"}']
        url = self.route('/slow', body=parts, pause=0.2)  # four seconds in all, no single wait near `timeout`
        started = time.monotonic()
        self.assertEqual(self.trouble(url, timeout=5, total=0.3), 'the answer took longer than 0.3 s')
        self.assertLess(time.monotonic() - started, 2.5)  # long before its end
        self.assertEqual(poll.send_json(self.route('/slowish', body=parts, pause=0.005), timeout=5, total=5)['x'], 'a' * 200)

    def test_a_body_that_stops_is_given_up_when_the_time_is_out_not_when_it_moves_again(self):
        url = self.route('/stall', body=[b'{"x": "', b'a"}'], pause=2)
        started = time.monotonic()
        self.assertEqual(self.trouble(url, timeout=5, total=0.4), 'the answer took longer than 0.4 s')
        self.assertLess(time.monotonic() - started, 1.5)  # not after the two seconds the next piece took
        # the limit of a single read is still its own trouble, when that one comes first
        started = time.monotonic()
        self.assertEqual(self.trouble(url, timeout=0.3, total=5, max_bytes=1000), 'timed out')
        self.assertLess(time.monotonic() - started, 1.5)
        # ... and a status that is no 2xx is told as it is, however its page stalls
        started = time.monotonic()
        self.assertEqual(self.trouble(self.route('/stall-no', 403, [b'<html>', b'</html>'], pause=2), timeout=5, total=0.4),
                         'HTTP 403')
        self.assertLess(time.monotonic() - started, 1.5)

    def test_a_refusal_whose_page_breaks_off_is_still_that_refusal(self):
        for name, more in (('chunk', {'chunked': True}), ('length', {'length': 500})):
            body = b'5\r\nhel' if name == 'chunk' else b'{"message": "not the ow'
            with self.subTest(broken=name):
                url = self.route(f'/cut-{name}', 403, body, **more)
                self.assertEqual(self.trouble(url), 'HTTP 403')
                self.assertEqual(self.trouble(url, method='POST', body={'a': 1}, max_bytes=1000, total=5), 'HTTP 403')
        # with a 2xx it is the answer itself that broke: an error of its own kind
        for kw in ({}, {'max_bytes': 1000, 'total': 5}):
            with self.subTest(kw=kw), self.assertRaises((OSError, ValueError, http.client.HTTPException)):
                poll.send_json(self.route('/cut-ok', 200, b'5\r\n{"a":', chunked=True), **kw)

    def test_nobody_listening_is_an_error_and_not_a_hang(self):
        dead = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        port = dead.server_address[1]
        dead.server_close()
        with self.assertRaises(OSError):
            poll.get_json(f'http://127.0.0.1:{port}/doc', timeout=2)


if __name__ == '__main__':
    unittest.main()
