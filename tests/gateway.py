"""Real nginx runs beside these loopback fakes in a namespace without a NIC."""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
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
TOKEN = 'PRIVATE_user'
KEY = 'MediaBrowser Token="' + TOKEN + '"'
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
        if path == '/socket':
            return self.reply(101, Connection='Upgrade', Upgrade='websocket')
        if path == '/Users/Me' or path == '/Items/' + ITEM:
            query = parse_qs(urlsplit(self.path).query)
            good = self.headers.get('Authorization') == KEY or query.get('ApiKey') == [TOKEN]
            if self.server.legacy:
                good |= self.headers.get('X-Emby-Token') == TOKEN or query.get('api_key') == [TOKEN]
            if not good:
                return self.reply(401, {'error': LIBRARY})
            if path == '/Users/Me':
                return self.reply(self.server.status, {'Policy': self.server.policy})
            return self.reply(self.server.detail, self.server.item)
        return self.reply(200, {'test': path, 'Path': LIBRARY + 'a', 'other': LIBRARY + 'b'})


def fetch(path=PLAY, method='GET', auth=KEY, body=None, port=9002, **extra):
    c = HTTPConnection('127.0.0.1', port, timeout=9)
    try:
        h = {'Authorization': auth} if auth else {}
        c.request(method, path, body=body, headers={**h, **extra})
        r = c.getresponse()
        return r.status, r.getheader('Location'), r.read()
    finally:
        c.close()


class Gateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for name, port in [('jf', 8097), ('ol', 5244)]:
            srv = ThreadingHTTPServer(('127.0.0.1', port), Handler)
            Thread(target=srv.serve_forever, daemon=True).start()
            setattr(cls, name, srv)
            cls.addClassCleanup(srv.server_close)
            cls.addClassCleanup(srv.shutdown)

    def setUp(self):
        CALLS.clear()
        self.jf.status = self.jf.detail = 200
        self.jf.policy = {'EnableMediaPlayback': True, 'IsDisabled': False}
        self.jf.legacy = False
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

    def test_external_subtitle_only_including_ticks_and_playlist(self):
        self.source['MediaStreams'] = [{'Index': 0, 'Type': 'Video', 'IsExternal': True},
                                       {'Index': 1, 'Type': 'Subtitle', 'IsExternal': False},
                                       {'Index': 2, 'Type': 'Subtitle', 'IsExternal': True},
                                       {'Index': 3, 'Type': 'Subtitle'}]
        self.jf.item['MediaSources'].append(dict(self.source, Id='alt', MediaStreams=[]))
        for tail in ['Stream.ass', '1234/stream.srt', 'subtitles.m3u8?segmentLength=8']:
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
