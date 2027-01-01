"""Real nginx runs beside these loopback fakes in a namespace without a NIC."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
from statistics import median
from threading import Thread
import time
import unittest
from urllib.parse import parse_qs, quote, urlsplit

LIBRARY = 'http://127.0.0.1:9003/d/lab/media/'
ITEM = 'a' * 32
PLAY = '/Videos/' + ITEM + '/stream.mkv'
SUB = '/Videos/' + ITEM + '/' + ITEM + '/Subtitles/'
SAMPLE = "合成 测试 (2)/A&B + It's a Test (合成).mp4"
INFO = '/Items/' + ITEM + '/PlaybackInfo'
TOKEN = '0123456789abcdef' * 2
OTHER = TOKEN[::-1]
KEY = 'MediaBrowser Client="Test", Device="Player", DeviceId="fixture", Version="1", Token="' + TOKEN + '"'
SWIFT = 'MediaBrowser DeviceId=fixture, Token=' + TOKEN + ', Device=Test Device, Client=Swiftfin, Version=1.7.2'
SIGN = 'PRIVATE_redirect'
CALLS = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, data=None, **headers):
        body = json.dumps(data).encode() if data is not None else b''
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        self.server.posted = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        self.do_GET()

    do_DELETE = do_POST

    def do_GET(self):
        CALLS.append((self.server.server_port, self.path, dict(self.headers)))
        if self.server.server_port == 5244:
            if self.server.delay:
                time.sleep(6)
                return
            return self.reply(self.server.status, Location=self.server.target)
        path = urlsplit(self.path).path
        if path == '/sso/login' and self.headers.get('Host') == 'offline.example':
            return self.reply(503)
        if path == '/sso/callback' and self.server.server_port == 8098:
            return self.reply(303, Location='/web/')
        if path in ('/web/', '/web/index.html'):
            body = b'<html><head></head><body>fixture</body></html>'
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == INFO and self.server.cold:
            return self.reply(200, self.server.cold)
        if '/Subtitles/' in path:
            if self.server.sub_delay:
                time.sleep(self.server.sub_delay)
            return self.reply(self.server.sub_status, {'converted': path})
        if path == '/socket':
            return self.reply(101, Connection='Upgrade', Upgrade='websocket')
        if path == '/Users/Me' or path == '/Items/' + ITEM:
            query = parse_qs(urlsplit(self.path).query)
            good = self.headers.get('Authorization') in (KEY, SWIFT) or query.get('ApiKey') in ([TOKEN], [OTHER])
            if self.server.legacy:
                good |= self.headers.get('X-Emby-Token') == TOKEN or query.get('api_key') == [TOKEN]
            if not good:
                return self.reply(401, {'error': LIBRARY})
            if path == '/Users/Me':
                return self.reply(self.server.status, {'Id': 'c' * 32, 'Policy': self.server.policy})
            return self.reply(self.server.detail, self.server.item)
        return self.reply(200, {'test': path, 'Path': LIBRARY + 'a', 'other': LIBRARY + 'b'})


def fetch(path=PLAY, method='GET', auth=KEY, body=None, port=9002, response_headers=None, **extra):
    c = HTTPConnection('127.0.0.1', port, timeout=9)
    try:
        h = {'Authorization': auth} if auth else {}
        c.request(method, path, body=body, headers={**h, **extra})
        r = c.getresponse()
        if response_headers is not None:
            response_headers.update(r.getheaders())
        return r.status, r.getheader('Location'), r.read()
    finally:
        c.close()


class Gateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for name, port in [('jf', 8097), ('ol', 5244), ('sso', 8098)]:
            srv = ThreadingHTTPServer(('127.0.0.1', port), Handler)
            Thread(target=srv.serve_forever, daemon=True).start()
            setattr(cls, name, srv)
            cls.addClassCleanup(srv.server_close)
            cls.addClassCleanup(srv.shutdown)

    def setUp(self):
        CALLS.clear()
        self.jf.status = self.jf.detail = 200
        self.jf.policy = {'EnableMediaPlayback': True, 'IsDisabled': False}
        self.jf.cold = None
        self.jf.legacy = False
        self.jf.sub_status, self.jf.sub_delay = 200, 0
        self.jf.posted = None
        self.source = {'Id': ITEM, 'Path': LIBRARY + SAMPLE}
        self.jf.item = {'Id': ITEM, 'MediaSources': [self.source]}
        self.ol.delay, self.ol.status = False, 302
        self.ol.target = 'https://origin.example.invalid/a?Expires=4102444800&Signature=' + SIGN

    def denied(self, status, *args, **kwargs):
        code, location, body = fetch(*args, **kwargs)
        self.assertEqual(code, status)
        self.assertIsNone(location)
        for marker in [LIBRARY, SIGN, TOKEN, '127.0.0.1']:
            self.assertNotIn(marker.encode(), body)

    def issue(self, **options):
        self.jf.item.update(Type='Episode', UserData={'PlaybackPositionTicks': 127500000})
        body = dict(item=ITEM, source=ITEM, **options)
        return fetch('/local-player/issue', 'POST', body=json.dumps(body))

    def test_resume_script(self):
        headers = {}
        status, _, body = fetch('/resume.js', response_headers=headers)
        self.assertEqual((status, headers['Content-Type']), (200, 'application/javascript'))
        self.assertTrue(body.strip())
        for path in ('/web/', '/web/index.html'):
            self.assertEqual(fetch(path)[2].count(b'import("/resume.js")'), 1)
        self.assertNotIn(b'/resume.js', fetch('/web/main.js')[2])

    def test_local_player_assets(self):
        theme = b'<link rel="stylesheet" href="/theme.css">'
        for path in ('/web/', '/web/index.html'):
            self.assertEqual(fetch(path)[2].count(theme + b'</head>'), 1)
        headers = {}
        status, _, css = fetch('/theme.css', response_headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(headers['Content-Type'], 'text/css')
        self.assertIn('no-store', headers['Cache-Control'])
        self.assertTrue(css.strip())
        self.assertNotIn(theme, fetch('/web/main.js')[2])
        if os.environ.get('TEST_PLAYER_OFF'):
            original = b'<script defer src="/sso.js" data-auto="auto" data-finish="0"></script>'
            for path in ('/web/', '/web/index.html'):
                html = fetch(path)[2]
                self.assertIn(original, html)
                self.assertNotIn(b'/local-player', html)
                self.assertIn(b'/resume.js', html)
            for path in ('/local-player.js', '/local-player.css', '/local-player/issue'):
                self.denied(404, path)
            return
        for path in ('/web/', '/web/index.html'):
            html = fetch(path)[2]
            self.assertIn(b'/sso.js', html)
            for asset in ('/local-player.js', '/local-player.css'):
                self.assertEqual(html.count(asset.encode()), 1)
                self.assertEqual(fetch(asset)[0], 200)
        self.assertNotIn(b'/local-player', fetch('/web/main.js')[2])
        self.denied(404, '/_player_check/Users/Me')

    def test_local_player_version_resume_and_sidecar(self):
        self.jf.item['MediaSources'].insert(0, dict(Id='b'*32, Path=LIBRARY+'wrong.mp4'))
        self.source['MediaStreams'] = [
            dict(Index=2, Type='Subtitle', IsExternal=True, IsTextSubtitleStream=True,
                 Path='/library/sample.srt', Codec='subrip')]
        status, _, body = self.issue(subtitle=2)
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data['start'], 12.75)
        for marker in (TOKEN, 'b7'*32, LIBRARY, 'ApiKey', '?', '/library/', SIGN):
            self.assertNotIn(marker.encode(), body)
        self.assertTrue(data['subtitle'].endswith('.srt'))
        self.assertEqual(fetch(data['subtitle'], auth=None)[::2], (200, b'local text'))
        for method in ('GET', 'HEAD'):
            headers = {}
            result = fetch(data['video'], method, auth=None, response_headers=headers,
                           **{'User-Agent': 'External', 'Range': 'bytes=1-2'})
            self.assertEqual(result[:2], (302, self.ol.target.replace('origin.', 'video.')))
            self.assertIn('no-store', headers['Cache-Control'])
            self.assertEqual([c[1] for c in CALLS[-3:]],
                             ['/Users/Me', '/Items/' + ITEM, '/d/lab/media/' + quote(SAMPLE)])
            self.assertNotIn('Authorization', CALLS[-1][2])
            self.assertEqual(CALLS[-1][2]['User-Agent'], 'External')
        track = self.source['MediaStreams'][0]
        track['Path'] = '/library/fixture.en.srt'
        self.denied(403, data['subtitle'], auth=None)
        track['Path'] = '/library/link.srt'
        self.assertEqual(fetch(json.loads(self.issue(subtitle=2)[2])['subtitle'], auth=None)[0], 403)

    def test_local_player_playlist(self):
        name = '样片, 其一;上'
        self.jf.item.update(Name=name, SeriesName='示例', ParentIndexNumber=1, IndexNumber=2)
        self.source['MediaStreams'] = [
            dict(Index=4, Type='Subtitle', IsExternal=False), dict(Index=3, Type='Subtitle', IsExternal=False),
            dict(Index=1, Type='Video', VideoRangeType='DOVI'),
            dict(Index=0, Type='Subtitle', IsExternal=True, IsTextSubtitleStream=True,
                 Path='/library/sample.srt', Codec='subrip')]
        quote = lambda text: '%' + str(len(text.encode())) + '%' + text
        for index, sid in ((0, 3), (3, 1), (4, 2), (-1, 'auto')):
            data = json.loads(self.issue(subtitle=index)[2])
            self.assertEqual((data['sid'], data['dolby']), (sid, True))
            headers = {}
            status, _, body = fetch(data['playlist'], auth=None, response_headers=headers, Host='media.example.invalid')
            self.assertEqual(status, 200)
            self.assertIn('no-store', headers['Cache-Control'])
            title = quote('示例 S01E02 ' + name)
            lines = ['# mpv EDL v0', '!global_tags,title=' + title,
                     quote('https://media.example.invalid' + data['video']) + ',title=' + title]
            if index == 0:
                first = data
                lines += ['!new_stream', quote('https://media.example.invalid' + data['subtitle'])]
            self.assertEqual(body.decode().splitlines(), lines)
        self.source['MediaStreams'][-1]['Path'] = '/library/other.srt'
        self.assertNotIn(b'new_stream', fetch(first['playlist'], auth=None)[2])
        self.assertEqual(fetch(first['playlist'], auth=None, Host='bad host')[0], 400)
        self.denied(403, data['playlist'].replace('play.edl', 'play.m3u'), auth=None)
        self.jf.policy['EnableMediaPlayback'] = False
        self.denied(403, data['playlist'], auth=None)

    def test_local_player_scope_and_expiry(self):
        self.source['MediaStreams'] = [dict(Index=1, Type='Subtitle', IsExternal=True,
            IsTextSubtitleStream=True, Path='/library/sample.ass', Codec='ass')]
        status, _, body = self.issue(subtitle=1)
        self.assertEqual(status, 200)
        data = json.loads(body)
        video = data['video']
        prefix, route, item, source, exp, nonce, sig, file = video.split('/')
        self.assertEqual((prefix, route, item, source), ('', 'local-player', ITEM, ITEM))
        self.assertAlmostEqual(int(exp)-time.time(), 43200, delta=3)
        expected = hmac.digest(bytes.fromhex('b7'*32), '/'.join([item, source, exp, nonce, file]).encode(), 'sha256')
        self.assertEqual(sig, expected.hex())
        changed = ('1' if sig[0] == '0' else '0') + sig[1:]
        CALLS.clear()
        for path in [video.replace(sig, changed), video.replace(ITEM, 'd'*32, 1),
                     video.replace('/'+source+'/'+exp, '/other/'+exp),
                     video.replace(file, 'subtitle-1.ass'), video.replace(file, 'Users/Me'),
                     data['subtitle'].replace('subtitle-1', 'subtitle-2'),
                     video+'?MediaSourceId=other', video+'?ApiKey='+TOKEN]:
            self.denied(403, path, auth=None)
        # A correctly signed past deadline must fail with the original entry still live.
        old = str(int(time.time())-1)
        mac = hmac.digest(bytes.fromhex('b7'*32), '/'.join([item, source, old, nonce, file]).encode(), 'sha256').hex()
        self.denied(403, video.replace(exp, old).replace(sig, mac), auth=None)
        self.denied(405, video, 'POST')
        self.assertEqual(CALLS, [])

    def test_local_player_login_and_revocation(self):
        request = json.dumps(dict(item=ITEM, source=ITEM))
        for bad in (None, 'Bearer expired'):
            self.denied(401, '/local-player/issue', 'POST', auth=bad, body=request)
        self.denied(405, '/local-player/issue')
        self.denied(400, '/local-player/issue', 'POST', body='{}')
        self.denied(400, '/local-player/issue', 'POST', body='{')
        self.denied(403, '/local-player/issue?ApiKey='+TOKEN, 'POST', auth=None, body=request)
        self.source['MediaStreams'] = [dict(Index=4, Type='Subtitle', IsExternal=True,
            IsTextSubtitleStream=True, Path='/library/sample.srt', Codec='srt')]
        status, _, body = self.issue(subtitle=4)
        self.assertEqual(status, 200)
        data = json.loads(body)
        for field, value in [('IsDisabled', True), ('EnableMediaPlayback', False)]:
            self.jf.policy[field] = value
            self.assertEqual(self.issue()[0], 403)
            for target in ('video', 'subtitle'):
                self.denied(403, data[target], auth=SWIFT)
            self.jf.policy[field] = not value
        self.jf.status = 401
        self.denied(401, data['video'], auth=SWIFT, **{'X-Emby-Token': OTHER})
        self.assertEqual(CALLS[-1][2]['Authorization'], KEY)
        self.assertNotIn('X-Emby-Token', CALLS[-1][2])
        self.jf.status = 200
        self.jf.item['PlayAccess'] = 'None'
        self.assertEqual(self.issue()[0], 403)
        self.denied(403, data['video'], auth=None)
        self.assertFalse(any(port == 5244 for port, _, _ in CALLS))

    def test_local_player_source_and_cdn_checks(self):
        status, _, body = self.issue()
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertIsNone(data['subtitle'])
        self.ol.target = 'https://other.example.invalid/movie'
        self.denied(502, data['video'], auth=None)
        self.source['Path'] = LIBRARY+'different.mp4'
        self.denied(403, data['video'], auth=None)
        self.source['Id'] = 'other'
        self.assertEqual(self.issue()[0], 403)
        self.denied(403, data['video'], auth=None)
        self.source['Id'] = ITEM
        self.jf.item['MediaSources'].append(self.source.copy())
        self.assertEqual(self.issue()[0], 403)
        self.jf.item['MediaSources'].pop()
        self.source['Path'] = 'https://other.example.invalid/test'
        self.assertEqual(self.issue()[0], 403)

    def test_sso(self):
        cookie = '__Host-media-sso=f.' + 'A'*43
        for path in ('/', '/System/Info/Public', '/QuickConnect/Connect', '/web/main.js'):
            status, _, body = fetch(path, Cookie=cookie)
            self.assertEqual((status, CALLS[-1][0]), (200, 8097))
            self.assertNotIn('Cookie', CALLS[-1][2])
            self.assertNotIn(b'/sso.js', body)
        self.assertIn(b'data-auto="auto"', fetch('/web/')[2])
        self.assertIn(b'data-finish="1"', fetch('/web/index.html', Cookie=cookie)[2])
        self.assertNotIn(cookie.encode(), fetch('/web/', Cookie=cookie)[2])
        self.assertIn(b'NativeShell', fetch('/sso.js')[2])
        for path, method in (('login','GET'),('pair','GET'),('callback','POST'),('finish','POST'),('ack','POST')):
            response = fetch('/sso/'+path, method=method, Cookie=cookie, Origin='https://media.example',
                             **{'X-Forwarded-For':'192.0.2.88', 'X-Media-SSO':'1', 'Host':'media.example'})
            self.assertEqual(response[:2], (303, '/web/') if path == 'callback' else (200, None))
            port, _, headers = CALLS[-1]
            self.assertEqual(port, 8098)
            self.assertEqual(headers['Cookie'], cookie)
            self.assertNotIn('Authorization', headers)
            self.assertEqual(headers['Origin'], 'https://media.example')
        self.assertEqual(fetch('/sso/login', Host='offline.example',
                               **{'X-Forwarded-For':'192.0.2.90'})[:2], (303, '/web/?password=1&reason=failed'))
        for i in range(7):
            self.assertEqual(fetch('/sso/login', **{'X-Forwarded-For':'192.0.2.89'})[0], 200 if i<6 else 429)
        fetch(PLAY, Cookie=cookie)
        for port, _, headers in CALLS:
            if port == 8097:
                self.assertNotIn('Cookie', headers)

    def test_forwarded_address_on_login_and_playback_checks(self):
        host = 'media.example.invalid'
        for client in ('198.51.100.8', '2001:db8::8'):
            CALLS.clear()
            # The trusted ingress replaces XFF. Even with a prefix only its last address counts.
            headers = {'Host': host, 'X-Forwarded-For': '192.0.2.1, ' + client,
                       'X-Real-IP': '192.0.2.2', 'X-Forwarded-Host': 'bad.invalid',
                       'X-Forwarded-Proto': 'http', 'Forwarded': 'for=192.0.2.3'}
            login = '/Users/AuthenticateByName'
            self.assertEqual(fetch(login, method='POST', auth=None, **headers)[0], 200)
            self.assertEqual(fetch(**headers)[0], 302)
            calls = [(urlsplit(url).path, h) for port, url, h in CALLS if port == 8097]
            self.assertEqual([path for path, _ in calls], [login, '/Users/Me', '/Items/' + ITEM])
            for _, h in calls:
                self.assertEqual(h.get('Host'), host)
                self.assertEqual(h.get('X-Forwarded-Host'), host)
                self.assertEqual(h.get('X-Forwarded-Proto'), 'https')
                self.assertEqual(h.get('X-Forwarded-For'), client)
                self.assertEqual(h.get('X-Real-IP'), client)
                self.assertNotIn('Forwarded', h)

    def test_untrusted_peer_cannot_choose_client_ip(self):
        conn = HTTPConnection('127.0.0.1', 9002, timeout=3, source_address=('127.0.0.2', 0))
        self.addCleanup(conn.close)
        conn.request('GET', '/System/Info/Public',
                     headers={'X-Forwarded-For': '192.0.2.1', 'X-Real-IP': '192.0.2.2'})
        self.assertEqual(conn.getresponse().status, 200)
        for name in ('X-Forwarded-For', 'X-Real-IP'):
            self.assertEqual(CALLS[-1][2].get(name), '127.0.0.2')

    def test_login_burst_is_shared_only_by_authentication_requests(self):
        client = {'X-Forwarded-For': '198.51.100.22'}
        login = '/Users/AuthenticateByName'
        paths = [login, '/EMBY/uSeRs/AuthenticateByName/?a=1', '/quickconnect/authorize',
                 '/Users/AuthenticateWithQuickConnect', '/emby/QuickConnect/Authorize',
                 '/Users/' + ITEM + '/Authenticate']
        for i in range(16):
            status = fetch(paths[i % len(paths)], method='POST', **client)[0]
            self.assertEqual(status, 200 if i < 6 else 429, i + 1)
        self.assertEqual(fetch(login, method='POST', **{'X-Forwarded-For': '198.51.100.23'})[0], 200)
        for path in ['/Items/' + ITEM + '/Images/Primary', '/QuickConnect/Connect', '/Users/Me']:
            self.assertEqual(fetch(path, **client)[0], 200)
        self.assertEqual(fetch('/QuickConnect/Initiate', method='POST', **client)[0], 200)
        self.assertEqual(fetch(**client)[0], 302)

    def test_login_ipv6_uses_the_first_64_bits(self):
        def login(address):
            return fetch('/Users/AuthenticateByName', method='POST', **{'X-Forwarded-For': address})[0]

        # Include zero and newline bytes in the binary address.
        for i in range(1, 7):
            self.assertEqual(login(f'2001:db8:a:1::{i}'), 200)
        self.assertEqual(login('2001:db8:a:1:ffff::a'), 429)
        self.assertEqual(login('2001:db8:a:2::1'), 200)

    def test_login_ten_per_minute_plus_five(self):
        headers = {'X-Forwarded-For': '192.0.2.77'}

        def login():
            return fetch('/Users/AuthenticateByName', method='POST', **headers)[0]

        # Real nginx clock. Space ten arrivals over ~55 s, then use the five extra slots.
        for i in range(10):
            if i:
                time.sleep(6.1)
            self.assertEqual(login(), 200, i + 1)
        for i in range(5):
            self.assertEqual(login(), 200, i + 11)
        self.assertEqual(login(), 429)
        self.assertEqual(login(), 429)

    def test_login_and_revocation_no_cache(self):
        self.denied(401, auth=None)
        self.denied(401, auth=KEY + 'bad')
        self.jf.status = 403
        self.denied(403)
        self.jf.status = 200
        self.jf.policy['IsDisabled'] = True
        self.denied(403)
        self.jf.policy = {}
        self.denied(403)
        self.jf.policy['EnableMediaPlayback'] = True
        self.assertEqual(fetch()[0], 302)
        self.jf.policy['EnableMediaPlayback'] = False
        self.denied(403)
        self.assertEqual(sum(c[0] == 5244 for c in CALLS), 1)

    def test_item_not_visible_or_foreign_source(self):
        self.jf.detail = 404
        self.denied(404)
        self.jf.detail = 200
        self.denied(404, PLAY + '?mediaSourceID=foreign')
        self.denied(400, PLAY + '?MediaSourceId=a&mediasourceid=b')
        self.denied(400, PLAY + '?MediaSourceId=a&MediaSourceId=b')
        self.assertFalse(any(c[0] == 5244 for c in CALLS))

    def test_no_download_file_or_internal_endpoint(self):
        for suffix in ['Download', 'file/', 'DOWNLOAD?ApiKey=' + TOKEN]:
            self.denied(403, '/Items/' + ITEM + '/' + suffix)
        self.denied(404, '/_check/Users/Me')
        self.denied(404, '/_native' + PLAY)
        self.denied(405, PLAY, method='POST')
        self.assertFalse(CALLS)

    def test_token_format_decided_only_by_jellyfin(self):
        for path, headers in [(PLAY + '?api_key=' + TOKEN, {}), (PLAY, {'X-Emby-Token': TOKEN})]:
            self.jf.legacy = False
            self.denied(401, path, auth=None, **headers)
            self.jf.legacy = True
            self.assertEqual(fetch(path, auth=None, **headers)[0], 302)
        self.jf.legacy = False
        self.assertEqual(fetch(PLAY + '?ApiKey=' + TOKEN, auth=None)[0], 302)

    def test_head_range_multi_source_and_audio(self):
        self.jf.item['MediaSources'].append({'Id': 'b', 'Path': LIBRARY + 'two.mp4'})
        self.denied(404)
        CALLS.clear()
        for method in ['GET', 'HEAD']:
            code, location, body = fetch(PLAY + '?MediaSourceId=b', method, Range='bytes=8-11',
                                         Cookie='PRIVATE_cookie', **{'User-Agent': 'Infuse-Direct/1'})
            self.assertEqual(code, 302)
            self.assertEqual(location, self.ol.target.replace('origin.', 'video.'))
            if method == 'HEAD':
                self.assertEqual(body, b'')
            self.assertEqual([url.split('?')[0] for _, url, _ in CALLS[-3:]],
                             ['/Users/Me', '/Items/' + ITEM, '/d/lab/media/two.mp4'])
            for _, _, headers in CALLS[-3:]:
                self.assertNotIn('Range', headers)
                self.assertEqual(headers.get('User-Agent'), 'Infuse/1')
            self.assertNotIn('PRIVATE_', str(CALLS[-1]))
            self.assertNotIn(TOKEN, str(CALLS[-1]))
        self.jf.item['MediaSources'].pop()
        self.ol.target = self.ol.target.replace('origin.', 'video.')
        self.assertEqual(fetch('/Audio/' + ITEM + '/stream')[0], 302)
        self.assertEqual(CALLS[-1][1], '/d/lab/media/' + quote(SAMPLE))

    def test_seek_always_rechecks(self):
        elapsed = []
        for offset in range(20):
            start = time.monotonic()
            self.assertEqual(fetch(Range=f'bytes={offset}-')[0], 302)
            elapsed.append(1000 * (time.monotonic() - start))
        self.assertEqual([url for _, url, _ in CALLS], [
            '/Users/Me', '/Items/' + ITEM, '/d/lab/media/' + quote(SAMPLE)] * 20)
        print(f'Loopback redirect, n=20, median={median(elapsed):.2f} ms, peak={max(elapsed):.2f} ms')

    def test_openlist_timeout(self):
        self.ol.delay = True
        self.denied(502)

    def test_extra_cdn_exact_https_names(self):
        for host in ('east.example.invalid', 'WEST.example.invalid'):
            self.ol.target = 'https://' + host + '/file?Expires=4102444800&Signature=' + SIGN
            self.assertEqual(fetch()[:2], (302, self.ol.target))
            self.assertEqual(fetch('/d/lab/media/a', port=9003)[:2], (302, self.ol.target))
        for target in ('https://east.example.invalid:443/a', 'https://user@east.example.invalid/a',
                       'http://east.example.invalid/a', 'https://x.east.example.invalid/a',
                       'https://east.example.invalid.bad/a', 'https://notice.example.invalid/a',
                       'https://west.example.invalid/a?Expires=1'):
            self.ol.target = target
            self.denied(502)
            self.denied(502, '/d/lab/media/a', port=9003)

    def test_unknown_domain_expired_or_no_redirect(self):
        original = self.ol.target
        for target in ['https://video.example.invalid.bad/a', 'http://origin.example.invalid/a',
                       'https://origin.example.invalid@other.invalid/a', 'https://other.invalid/a',
                       original.split('?')[0] + '?x-oss-date=20000101T000000Z&x-oss-expires=600',
                       original.replace('4102444800', '1'), original.replace('4102444800', 'bad')]:
            self.ol.target = target
            self.denied(502)
        self.ol.target = original
        self.ol.status = 429
        self.denied(429)
        self.ol.status = 200
        self.denied(502)

    def test_internal_strm_only_downloads(self):
        for path in ['/', '/d', '/api/fs/list', '/d/../api/fs/get', '/d/%2e%2e/api/me']:
            self.denied(403, path, port=9003)
        self.denied(403, '/d/test.mp4', method='POST', port=9003)
        self.assertFalse(CALLS)
        for method in ('GET', 'HEAD'):
            url = '/d/lab/media/A%20B/%E4%BE%8B.mp4'
            status, target, _ = fetch(url, method=method, port=9003, Range='bytes=0-99',
                                      Cookie='PRIVATE_cookie', **{'X-Emby-Token': TOKEN})
            self.assertEqual((status, target), (302, self.ol.target.replace('origin.', 'video.')))
            self.assertEqual(CALLS[-1][:2], (5244, url))
            self.assertEqual(CALLS[-1][2]['Range'], 'bytes=0-99')
            self.assertNotIn('PRIVATE_', str(CALLS[-1]))
            self.assertNotIn(TOKEN, str(CALLS[-1]))

    def test_encode_path_segments_exactly_once(self):
        for path in (SAMPLE, quote(SAMPLE), SAMPLE.replace(' ', '%20')):
            self.source['Path'] = LIBRARY + path
            self.assertEqual(fetch()[0], 302)
            self.assertEqual(CALLS[-1][:2], (5244, '/d/lab/media/' + quote(SAMPLE)))
        count = len(CALLS)
        for bad in ('\r\n', '\t', '\x7f', '\x00', '\\', '?', '#', '%3F', '%23', '%252e%252e',
                    '%255c', '%00', '%0A', '%5C', '%252f', '%2f', '%253F', '%2E.', '.'):
            self.source['Path'] = LIBRARY + 'test/' + bad + '/file'
            self.denied(502)
        self.assertFalse(any(c[0] == 5244 for c in CALLS[count:]))

    def test_universal_and_attachments_never_reach_server(self):
        for path in ('/Audio/' + ITEM + '/universal', '/audio/' + ITEM + '/UNIVERSAL/?static=true',
                     '/Videos/' + ITEM + '/b/Attachments/2', '/VIDEOS/' + ITEM + '/a/attachments/7/'):
            for method in ('GET', 'HEAD'):
                for auth in (KEY, None):
                    self.denied(403, path, method=method, auth=auth)
        self.assertFalse(CALLS)

    def test_video_audio_streams_and_segment_families(self):
        for kind, suffixes in [('Audio', ['hls/5/stream.mp3', 'hls/1/stream.aac']),
                               ('Videos', ['live.m3u8', 'hls/x/stream.m3u8', 'hls/x/1.ts'])]:
            for tail in suffixes + ['stream', 'stream.mp4', 'master.m3u8', 'main.m3u8', 'hls1/v/1.ts']:
                address = f'/{kind}/{ITEM}/{tail}'
                self.denied(401, address, auth=None)
                self.assertEqual(fetch(address)[0], 302)
                self.assertEqual([c[1] for c in CALLS[-3:-1]], ['/Users/Me', '/Items/' + ITEM])

    def test_external_delivery_for_web_and_native_players(self):
        track = dict(Index=2, Type='Subtitle', Codec='subrip', IsExternal=True, IsTextSubtitleStream=True,
                     Path='/library/fixture.en.srt')
        self.source.update(MediaStreams=[{'Type': 'Video'}, track])
        for auth, query, formats, expected in [(KEY, '', ['vtt', 'ass'], 'vtt'),
                                               (SWIFT, '', ['subrip', 'ass', 'ssa', 'vtt'], 'srt'),
                                               (None, '?ApiKey=' + TOKEN, ['vtt', 'srt'], 'srt')]:
            body = {'DeviceProfile': {'SubtitleProfiles': [{'Method': 'External', 'Format': f} for f in formats]}}
            headers = {}
            code, _, raw = fetch(INFO + query, 'POST', auth, json.dumps(body), response_headers=headers)
            self.assertEqual(code, 200)
            self.assertIn('no-store', headers['Cache-Control'])
            self.assertNotIn(b'fixture.en.srt', raw)
            self.assertEqual(raw.count(TOKEN.encode()), 1)
            sub = json.loads(raw)['MediaSources'][0]['MediaStreams'][1]
            self.assertEqual(sub['DeliveryMethod'], 'External')
            self.assertFalse(sub['IsExternalUrl'])
            url = SUB + '2/0/Stream.' + expected + '?ApiKey=' + TOKEN
            self.assertEqual(sub['DeliveryUrl'], url)
            if expected == 'vtt':
                url = url.replace('.vtt', '.js')
            before = len(CALLS)
            self.assertEqual(fetch(url, auth=None)[0], 200)
            expected_calls = ['/Users/Me', '/Items/' + ITEM]
            if expected == 'vtt':
                expected_calls.append(url.split('?')[0])
            self.assertEqual([u.split('?')[0] for _, u, _ in CALLS[before:]], expected_calls)
            self.jf.policy['EnableMediaPlayback'] = False
            self.denied(403, url, auth=None)
            self.jf.policy['EnableMediaPlayback'] = True
        self.assertFalse(any(port == 5244 or '/PlaybackInfo' in u for port, u, _ in CALLS))

    def test_subtitle_format_and_user_are_selected_per_request(self):
        self.sidecar('/library/sample.ssa', 'ssa')
        self.source['MediaStreams'].insert(0, {'Type': 'Video'})
        profile = {'SubtitleProfiles': [{'Method': 'External', 'Format': 'ass'}]}
        for auth, query, expected in [(KEY, '?ApiKey=' + OTHER, TOKEN), (None, '?ApiKey=' + OTHER, OTHER)]:
            raw = fetch(INFO + query, 'POST', auth, json.dumps({'DeviceProfile': profile}))[2]
            url = json.loads(raw)['MediaSources'][0]['MediaStreams'][1]['DeliveryUrl']
            self.assertEqual(url, SUB + '6/0/Stream.ass?ApiKey=' + expected)
            self.assertEqual(fetch(url, auth=None)[2], b'local text')

    def test_subtitle_never_forwards_untrusted_paths_or_tokens(self):
        sub = dict(Index=2, Type='Subtitle', Codec='srt', IsExternal=True, IsTextSubtitleStream=True,
                   Path='/library/sample.srt', DeliveryUrl='https://other.invalid/file')
        self.source['MediaStreams'] = [{'Type': 'Video'}, sub]
        for change in [dict(Path='https://other.invalid/sample.srt'), dict(Path='//other.invalid/sample.srt'),
                       dict(IsTextSubtitleStream=False), dict(Codec='dvdsub'), dict(Path=None)]:
            self.source['MediaStreams'][1] = dict(sub, **change)
            raw = fetch(INFO)[2]
            self.assertNotIn(b'other.invalid', raw)
            self.assertNotIn(b'DeliveryUrl', raw)
            self.assertNotIn(TOKEN.encode(), raw)
            self.denied(403, SUB + '2/Stream.srt')
        self.source['MediaStreams'][1] = sub
        self.jf.legacy = True
        for q in ('?api_key=' + TOKEN, '?ApiKey=PRIVATE_bad%26x%3D1', '?ApiKey=a&ApiKey=b'):
            raw = fetch(INFO + q, auth=None, **{'X-Emby-Token': TOKEN})[2]
            self.assertNotIn(b'DeliveryUrl', raw)
            self.assertNotIn(b'PRIVATE_', raw)
        for invalid_id in ('../escape', None):
            self.source['Id'] = invalid_id
            self.assertNotIn(b'DeliveryUrl', fetch(INFO)[2])

    def sidecar(self, path='/library/sample.srt', codec='subrip', index=6):
        self.source['MediaStreams'] = [dict(Index=index, Type='Subtitle', IsExternal=True,
                                           IsTextSubtitleStream=True, Path=path, Codec=codec)]
        return SUB + str(index) + '/0/Stream.'

    def test_local_subtitles_skip_probe_and_are_internal(self):
        cases = [('A & B/字幕 #1.srt', 'subrip', 'srt', 'application/x-subrip'),
                 ('sample.ass', 'ass', 'ass', 'text/x-ssa'), ('sample.ssa', 'ssa', 'ass', 'text/x-ssa'),
                 ('sample.ssa', 'ssa', 'ssa', 'text/x-ssa'), ('sample.vtt', 'webvtt', 'vtt', 'text/vtt')]
        for path, codec, target, mime in cases:
            url = self.sidecar('/library/' + path, codec) + target
            headers = {}
            self.assertEqual(fetch(url, response_headers=headers), (200, None, b'local text'))
            self.assertEqual(headers['Content-Type'], mime)
            self.assertIn('no-store', headers['Cache-Control'])
            self.assertEqual(fetch(url, Range='bytes=2-4'), (206, None, b'cal'))
        self.assertEqual([u for _, u, _ in CALLS], ['/Users/Me', '/Items/' + ITEM] * (2 * len(cases)))
        url = self.sidecar() + 'srt'
        for path in [url.replace('/0/', '/1234/'), url + '?startPositionTicks=1234', url + '?DeviceId=viewer']:
            self.assertEqual(fetch(path)[2], b'local text')
        self.assertFalse(any('/Subtitles/' in u for _, u, _ in CALLS))
        self.denied(404, '/_sidecar.srt')
        self.denied(404, '/_subtitle' + SUB + '6/Stream.vtt')

    def test_subtitle_file_boundaries_apply_before_conversion(self):
        for path in ['/library-old/sample.srt', '/library/../library/sample.srt', '/library/sample.strm',
                     '/library/link.srt', '/library/link/字幕 #1.srt', '/library/sample.ass', '/etc/file.srt']:
            for fmt in ('srt', 'vtt'):
                self.denied(403, self.sidecar(path) + fmt)
        self.denied(403, self.sidecar() + 'vtt?Format=srt')
        self.assertFalse(any('/Subtitles/' in u for _, u, _ in CALLS))

    def test_cached_subtitle_checks_each_viewer_and_only_caches_200(self):
        url = self.sidecar() + 'vtt?ApiKey='
        self.jf.sub_status = 503
        self.assertEqual(fetch(url + TOKEN, auth=None)[0], 503)
        self.jf.sub_status = 200
        first = fetch(url + TOKEN, auth=None)
        self.assertEqual(first[0], 200)
        self.denied(401, url + 'bad', auth=None)
        self.jf.policy['EnableMediaPlayback'] = False
        self.denied(403, url + OTHER, auth=None)
        self.jf.policy['EnableMediaPlayback'] = True
        self.jf.detail = 404
        self.denied(404, url + OTHER, auth=None)
        self.jf.detail = 200
        self.assertEqual(fetch(url + OTHER, auth=None), first)
        self.assertEqual([u for _, u, _ in CALLS[-2:]],
                         ['/Users/Me?ApiKey=' + OTHER, '/Items/' + ITEM + '?ApiKey=' + OTHER])
        self.sidecar('/library/link.srt')
        self.denied(403, url + OTHER, auth=None)
        self.assertEqual(sum('/Subtitles/' in u for _, u, _ in CALLS), 2)

    def test_conversion_cache_lock_formats_and_offsets(self):
        url = self.sidecar(index=7)
        self.jf.sub_delay = 0.15
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(lambda _: fetch(url + 'js')[0], range(4))), [200] * 4)
        self.jf.sub_delay = 0
        self.assertEqual(sum('/Subtitles/' in u for _, u, _ in CALLS), 1)
        self.assertEqual(fetch(url + 'vtt')[0], 200)
        self.assertEqual(fetch(url + 'vtt?StartPositionTicks=0')[0], 200)
        self.assertEqual(sum('/Subtitles/' in u for _, u, _ in CALLS), 2)
        for path in [url.replace('/0/', '/300/') + 'js', url + 'js?startPositionTicks=9',
                     url + 'vtt?EndPositionTicks=12', url + 'vtt?AddVttTimeMap=true']:
            for _ in range(2):
                self.assertEqual(fetch(path)[0], 200)
                self.assertEqual(CALLS[-1][1], path)
        self.assertEqual(sum('/Subtitles/' in u for _, u, _ in CALLS), 10)

    def test_external_subtitle_only_including_ticks_and_playlist(self):
        self.source['MediaStreams'] = [{'Index': 0, 'Type': 'Video', 'IsExternal': True},
                                       {'Index': 1, 'Type': 'Subtitle', 'IsExternal': False},
                                       {'Index': 2, 'Type': 'Subtitle', 'IsExternal': True, 'Codec': 'srt',
                                        'IsTextSubtitleStream': True, 'Path': '/library/sample.srt'},
                                       {'Index': 3, 'Type': 'Subtitle'}]
        self.jf.item['MediaSources'].append(dict(self.source, Id='alt', MediaStreams=[]))
        for tail in ['Stream.ass', '1234/stream.vtt', 'subtitles.m3u8?segmentLength=8']:
            external = SUB + '2/' + tail
            self.denied(401, external, auth=None)
            self.jf.detail = 404
            self.denied(404, external)
            self.jf.detail = 200
            self.assertEqual(fetch(external)[0], 200)
            self.assertEqual(CALLS[-1][1], external)
            for index in (0, 1, 3, 4):
                self.denied(403, SUB + str(index) + '/' + tail)
        before = len(CALLS)
        for query in ['Index=1', 'In%64ex=1', 'Index=2&INDEX=1', 'MediaSourceId=alt', 'ItemId=other']:
            self.denied(403, SUB + '2/Stream.vtt?' + query)
        self.denied(403, SUB.replace('/' + ITEM + '/Subtitles', '/alt/Subtitles') + '2/Stream.ass')
        self.assertFalse(any('/Subtitles/' in c[1] or c[0] == 5244 for c in CALLS[before:]))
        self.assertEqual(fetch(SUB + '2/Stream.vtt?Index=2&MediaSourceId=' + ITEM)[0], 200)

    def test_prefix_and_parent_paths(self):
        for bad in ['file:///file', LIBRARY.replace('9003', '5244') + 'a', LIBRARY[:-1] + '-alt/a', LIBRARY + '%2e%2e/file',
                    LIBRARY + 'a%2f../file', LIBRARY + '%zz', LIBRARY + 'a?bad', LIBRARY + '../x']:
            self.source['Path'] = bad
            self.denied(502)
        self.assertFalse(any(c[0] == 5244 for c in CALLS))

    def test_web_desktop_and_shim_use_the_gateway_for_strm(self):
        streams = [{'Type': 'Video', 'Index': 0, 'Codec': 'h264'},
                   {'Type': 'Subtitle', 'Index': 1, 'IsExternal': False, 'Codec': 'srt'}]
        self.source.update(Protocol='Http', IsRemote=True, Container='mkv', RequiredHttpHeaders={'Authorization': 'PRIVATE_server'},
                           EncoderPath='/library/sample.strm', TranscodingUrl='http://127.0.0.1:8097/private',
                           MediaStreams=streams, SupportsDirectPlay=True, SupportsDirectStream=False,
                           SupportsTranscoding=True)
        self.jf.cold = {'MediaSources': [dict(self.source)], 'PlaySessionId': ITEM}
        for hot in (True, False):
            self.source['MediaStreams'] = streams if hot else []
            with self.subTest(hot=hot):
                code, _, raw = fetch(INFO, 'POST', body=json.dumps({'MediaSourceId': ITEM}))
                self.assertEqual(code, 200)
                for hidden in (LIBRARY, SAMPLE, '/library', 'PRIVATE_server', '127.0.0.1'):
                    self.assertNotIn(hidden, json.dumps(json.loads(raw), ensure_ascii=False))
                source = json.loads(raw)['MediaSources'][0]
                # Web 12.4 and Desktop otherwise play the redacted Path as a URL.
                self.assertFalse(source['Protocol'] == 'Http' and source['SupportsDirectPlay'])
                self.assertTrue(source['SupportsDirectStream'])
                self.assertFalse(source['SupportsTranscoding'])
                self.assertEqual(source['MediaStreams'][1]['DeliveryMethod'], 'Embed')
                self.assertNotIn('DeliveryUrl', source['MediaStreams'][1])
        self.assertEqual(sum(url == INFO for _, url, _ in CALLS), 1)
        self.source.update(MediaStreams=streams, SupportsDirectPlay=False)
        direct = json.loads(fetch(INFO)[2])['MediaSources'][0]
        self.assertTrue(direct['SupportsDirectStream'] and direct['SupportsDirectPlay'])
        self.assertFalse(any(port == 5244 for port, _, _ in CALLS))

    def test_client_static_urls_require_playback_permission(self):
        for tail in ('stream.mkv?Static=true&mediaSourceId=' + ITEM + '&deviceId=fixture',
                     'stream?Static=true&PlaySessionId=session&MediaSourceId=' + ITEM,
                     'stream.?Static=true&mediaSourceId=' + ITEM):
            url = f'/Videos/{ITEM}/' + tail
            self.denied(401, url, auth=None)
            self.denied(401, url + '&api_key=' + TOKEN, auth=None)
            self.jf.policy['EnableMediaPlayback'] = False
            self.denied(403, url + '&ApiKey=' + TOKEN, auth=None)
            self.jf.policy['EnableMediaPlayback'] = True
            self.assertEqual(fetch(url + '&ApiKey=' + TOKEN, auth=None, Range='bytes=0-')[0], 302)
            self.assertNotIn(TOKEN, str(CALLS[-1]))
        self.assertEqual(sum(port == 5244 for port, _, _ in CALLS), 3)

    def test_playback_info_hot_get_and_post(self):
        streams = [{'Type': 'Video', 'Index': 0, 'Codec': 'hevc'}, {'Type': 'Audio', 'Index': 1}]
        self.source.update(MediaStreams=streams, SupportsTranscoding=True, SupportsDirectPlay=True)
        second = dict(self.source, Id='second', Path=LIBRARY + 'two.mp4')
        self.jf.item['MediaSources'].append(second)
        sessions, elapsed = set(), []
        for query, method, body, ids in [
                ('', 'GET', None, [ITEM, 'second']),
                ('?MediaSourceId=SECOND', 'GET', None, ['second']),
                ('?mediaSourceId=second', 'POST', '{"MediaSourceId":"other"}', ['second']),
                ('', 'POST', '{"mediaSourceId":"second"}', ['second']),
                ('', 'POST', None, [ITEM, 'second'])]:
            start = time.monotonic()
            status, _, raw = fetch(INFO + query, method, body=body, **{'Content-Type': 'application/json'})
            elapsed.append(1000 * (time.monotonic() - start))
            self.assertEqual(status, 200)
            self.assertNotIn(LIBRARY.encode(), raw)
            data = json.loads(raw)
            self.assertRegex(data['PlaySessionId'], r'^[0-9a-f]{32}$')
            sessions.add(data['PlaySessionId'])
            self.assertEqual([s['Id'] for s in data['MediaSources']], ids)
            for source in data['MediaSources']:
                self.assertEqual(source['MediaStreams'], streams)
                self.assertTrue(source['SupportsDirectPlay'])
                self.assertFalse(source['SupportsTranscoding'])
        print(f'PlaybackInfo hot, n=5, median={median(elapsed):.2f} ms, peak={max(elapsed):.2f} ms')
        self.assertEqual(len(sessions), 5)
        self.assertEqual([u.split('?')[0] for _, u, _ in CALLS], ['/Users/Me', '/Items/' + ITEM] * 5)

    def test_playback_info_rechecks_and_rejects_foreign_source(self):
        self.source['MediaStreams'] = [{'Type': 'Video'}]
        self.denied(401, INFO, auth=None)
        self.jf.policy['EnableMediaPlayback'] = False
        self.denied(403, INFO, 'POST')
        self.jf.policy['EnableMediaPlayback'] = True
        self.jf.detail = 404
        self.denied(404, INFO)
        self.jf.detail = 200
        self.denied(400, INFO + '?MediaSourceId=a&MediaSourceId=b')
        self.denied(400, INFO, 'POST', body='{')
        self.denied(403, INFO, 'POST', body='{"UserId":"other"}')
        self.assertEqual(json.loads(fetch(INFO + '?MediaSourceId=other')[2]),
                         {'MediaSources': [], 'ErrorCode': 'NoCompatibleStream'})
        self.assertFalse(any('/PlaybackInfo' in url or port == 5244 for port, url, _ in CALLS))

    def test_episode_mixed_sources_refresh_and_select_only_the_requested_version(self):
        sources = [dict(self.source, Id=str(i), Path=LIBRARY + 'episode/' + label + '.mkv',
                        MediaStreams=[{'Type': 'Video'}] if i == 0 else [])
                   for i, label in enumerate(('BD', 'WEB', 'WEB v2', '4K'))]
        self.jf.item['MediaSources'] = sources
        # Native GET in 12.4 returns the whole episode, even with MediaSourceId.
        self.jf.cold = {'MediaSources': [dict(s, MediaStreams=[{'Type': 'Video', 'Codec': 'h264'}])
                                        for s in sources] + [dict(self.source, Id='unrelated')]}
        for args, ids in (('', ['0', '1', '2', '3']), ('?MediaSourceId=2', ['2'])):
            code, _, raw = fetch(INFO + args)
            self.assertEqual(code, 200)
            self.assertNotIn(LIBRARY.encode(), raw)
            rows = json.loads(raw)['MediaSources']
            self.assertEqual([s['Id'] for s in rows], ids)
            self.assertTrue(all(s['MediaStreams'][0].get('Codec') == 'h264' for s in rows))
        before = len(CALLS)
        self.assertEqual(fetch(INFO + '?MediaSourceId=0')[0], 200)
        self.assertEqual(len(CALLS), before + 2)
        for i, label in enumerate(('BD', 'WEB', 'WEB v2', '4K')):
            self.assertEqual(fetch(PLAY + '?MediaSourceId=' + str(i), Range='bytes=10-')[0], 302)
            self.assertEqual(CALLS[-1][1], '/d/lab/media/episode/' + quote(label) + '.mkv')
        self.jf.cold['MediaSources'] = self.jf.cold['MediaSources'][-1:]
        self.assertEqual(json.loads(fetch(INFO + '?MediaSourceId=1')[2])['ErrorCode'], 'NoCompatibleStream')
        self.denied(404)
        self.denied(404, PLAY + '?MediaSourceId=unrelated')

    def test_episode_duplicate_source_id_is_not_a_selection(self):
        self.source['MediaStreams'] = [{'Type': 'Video'}]
        self.jf.item['MediaSources'].append(dict(self.source, Id=ITEM.upper(), Path=LIBRARY + 'two.mp4'))
        self.assertEqual(json.loads(fetch(INFO + '?MediaSourceId=' + ITEM)[2])['ErrorCode'], 'NoCompatibleStream')
        self.denied(404, PLAY + '?MediaSourceId=' + ITEM)

    def test_playback_info_cold_uses_original_method_query_and_body(self):
        self.jf.item['MediaSources'].append(dict(self.source, Id='b', MediaStreams=[{'Type': 'Video'}]))
        for method in ['GET', 'POST']:
            self.source['MediaStreams'] = [{'Type': 'Audio'}]
            query = '?ApiKey=' + TOKEN + '&MediaSourceId=' + ITEM
            payload = json.dumps({'DeviceProfile': {'Name': 'x' * 20000}}) if method == 'POST' else None
            status, _, raw = fetch(INFO + query, method, auth=None, body=payload,
                                   **{'Content-Type': 'application/json'})
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)['test'], INFO)
            self.assertNotIn(LIBRARY.encode(), raw)
            self.assertEqual(CALLS[-1][1], INFO + query)
            if payload:
                self.assertEqual(self.jf.posted, payload.encode())
        self.assertEqual(sum('/PlaybackInfo' in url for _, url, _ in CALLS), 2)

    def test_catalog_management_and_fonts_stay_native(self):
        for method, path in [
                ('GET', '/Videos/a/AdditionalParts'), ('DELETE', '/Videos/a/AlternateSources'),
                ('POST', '/Videos/MergeVersions'), ('DELETE', '/Videos/ActiveEncodings'),
                ('DELETE', '/Videos/a/Subtitles/1'), ('POST', '/Videos/a/Subtitles'),
                ('GET', '/Items/a/RemoteSearch/Subtitles/en'), ('POST', '/Items/a/RemoteSearch/Subtitles/id'),
                ('GET', '/Providers/Subtitles/Subtitles/id'), ('GET', '/FallbackFont/Fonts'),
                ('GET', '/FallbackFont/Fonts/sample')]:
            self.assertEqual(fetch(path, method)[0], 200)
            self.assertEqual(CALLS[-1][:2], (8097, path))
        self.assertEqual(len(CALLS), 11)

    def test_no_internal_prefix_and_no_playback_probe(self):
        for path in ['/Items/' + ITEM, '/web/index.html',
                     '/Items/a/Images/Primary']:
            status, _, body = fetch(path, **{'User-Agent': 'Infuse-Direct/2'})
            self.assertEqual(status, 200)
            self.assertNotIn(LIBRARY.encode(), body)
            self.assertEqual(CALLS[-1][1], path)
            self.assertEqual(CALLS[-1][2]['User-Agent'], 'Infuse/2')
        self.assertEqual(fetch('/socket', Upgrade='websocket', Connection='upgrade')[0], 101)
        self.assertEqual(CALLS[-1][2]['Upgrade'], 'websocket')
        self.assertEqual(len(CALLS), 4)


if __name__ == '__main__':
    unittest.main()
