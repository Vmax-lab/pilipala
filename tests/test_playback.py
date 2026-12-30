"""All HTTP connections are in-memory doubles."""
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'gateway'))
import probe_playback as probe


class Reply(BytesIO):
    def __init__(self, status, data=b'', headers=None):
        super().__init__(data if isinstance(data, bytes) else json.dumps(data).encode())
        self.status, self.headers = status, headers or {}

    def getheader(self, name, default=''):
        return self.headers.get(name, default)


class ProbeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'result.json'
        self.now = 16 * 3600  # Beijing midnight
        self.calls, self.notifications, self.sessions = [], [], []
        self.movie = {'Name': 'private-title', 'Id': 'item', 'MediaStreams': [{'Type': 'Video', 'Codec': 'h264'}]}
        self.items = [self.movie]
        self.url = 'https://video.example.invalid/file?token=signed-value'
        self.fail_at = {}
        config = self.path.parent / 'media.json'
        config.write_text(json.dumps({'probe_token': 'private-token', 'jellyfin_key': 'private-admin'}))
        for p in (patch.dict(os.environ, MEDIA_CONFIG=str(config), OPENLIST_DNS='ok', CDN_TO='video.example.invalid',
                             MEDIA_ALERT_URL='https://alerts.invalid/notify'),
                  patch.object(probe.http, 'HTTPConnection', self.connect),
                  patch.object(probe.http, 'HTTPSConnection', self.connect)):
            p.start()
            self.addCleanup(p.stop)

    def connect(self, host, timeout):
        connection = Mock()
        connection.request.side_effect = lambda *a, **kw: self.calls.append((host, *a, kw))
        connection.getresponse.side_effect = self.reply
        return connection

    def reply(self):
        host, method, path, params = self.calls[-1]
        key = path.split('?')[0]
        if host == 'alerts.invalid':
            if hasattr(self, 'receipt'):
                return self.receipt()
            self.notifications.append(json.loads(params['body'])['text']['content'])
            return Reply(200, {'errcode': 0})
        if key in self.fail_at:
            error = self.fail_at[key]
            if isinstance(error, BaseException):
                raise error
            return error()
        if key == '/Sessions':
            return Reply(200, self.sessions.pop(0) if self.sessions else [])
        if key == '/Items':
            return Reply(200, {'Items': self.items, 'TotalRecordCount': len(self.items)})
        if key == '/Items/item':
            return Reply(200, {**self.movie, 'MediaSources': [{'Id': 'source'}]})
        if key == '/Videos/item/stream':
            return Reply(302, headers={'Location': self.url})
        self.assertEqual((host, method, path), ('video.example.invalid', 'GET', '/file?token=signed-value'))
        self.assertEqual(params['headers'], {'Range': 'bytes=0-1999999', 'Accept-Encoding': 'identity'})
        return Reply(206, b'x' * probe.SIZE, {'Content-Range': 'bytes 0-1999999/3000000'})

    def tick(self, advance=600):
        with patch('time.time', return_value=self.now):
            probe.main(self.path)
        self.now += advance
        return json.loads(self.path.read_text())

    def test_json_alert_default_requires_explicit_success(self):
        for status, payload, expected in [(200, {'errcode': 0}, True), (200, {}, False),
                (200, {'errcode': False}, False), (200, {'errcode': 1}, False), (204, b'', False),
                (200, b'bad', False), (302, {'errcode': 0}, False)]:
            self.receipt = lambda: Reply(status, payload)
            self.assertEqual(probe.alert('一条提醒'), expected)
            params = self.calls[-1][-1]
            self.assertEqual(params['headers']['Content-Type'], 'application/json')
            self.assertEqual(json.loads(params['body']), {'msgtype': 'text', 'text': {'content': '一条提醒'}})

    def test_text_alert_uses_exact_utf8_and_only_2xx(self):
        with patch.dict(os.environ, ALERT_FORMAT='text'):
            for status in (200, 201, 204, 299, 300, 401, 502):
                self.receipt = lambda: Reply(status, b'no JSON')
                self.assertEqual(probe.alert('告警 "测试"\n原文'), 200 <= status < 300)
                params = self.calls[-1][-1]
                self.assertEqual(params['headers'], {'Content-Type': 'text/plain; charset=utf-8'})
                self.assertEqual(params['body'], '告警 "测试"\n原文'.encode())
        self.calls.clear()
        with patch.dict(os.environ, ALERT_FORMAT='typo'):
            self.assertFalse(probe.alert('未发送'))
        self.assertFalse(self.calls)

    def test_manual_check_reports_only_current_timings(self):
        from contextlib import redirect_stdout
        from io import StringIO
        with patch('time.time', return_value=self.now), redirect_stdout(StringIO()) as output:
            self.assertTrue(probe.main(self.path, report=True))
            self.assertIn('读取=', output.getvalue())
            self.assertNotIn('private', output.getvalue())
            with redirect_stdout(StringIO()) as again:
                self.assertIsNone(probe.main(self.path, report=True))
            self.assertNotIn('读取=', again.getvalue())
        self.assertEqual(len(self.calls), 7)

    def test_upgrade_must_read_the_fixture_in_a_fresh_slot(self):
        self.items = []  # No random selection in upgrade mode.
        with patch('time.time', return_value=self.now):
            self.assertEqual(probe.window(self.path), 0)
            self.assertTrue(probe.main(self.path, 'item'))
            self.assertEqual(probe.window(self.path), 600)
            self.assertFalse(probe.main(self.path, 'item'))
            self.sessions = [[{'NowPlayingItem': {'Id': 'active'}}]]
            with self.assertRaises(probe.Failure):
                probe.window(self.path)
        self.assertFalse(any(c[2].startswith('/Items?') for c in self.calls))
        self.assertEqual(json.loads(self.path.read_text())['reserved'], probe.SIZE)
        with patch('time.time', return_value=self.now + 600):
            self.sessions = [[{'NowPlayingItem': {'Id': 'active'}}]]
            self.assertFalse(probe.main(self.path, 'item'))
        with patch('time.time', return_value=self.now + 1200):
            self.movie['Id'] = 'unrelated'
            self.assertFalse(probe.main(self.path, 'item'))
        self.assertEqual(json.loads(self.path.read_text())['reserved'], probe.SIZE)

    def test_range_only_no_token_and_timings(self):
        self.movie['MediaSources'] = [dict(self.movie, Id='source')]
        with patch('time.monotonic', side_effect=range(14)):
            result = self.tick(0)
        self.assertTrue(result['ok'])
        self.assertEqual(result['mbps'], 16)
        self.assertTrue(all(v == 1000 for v in result['ms'].values()))
        self.assertEqual(len(self.calls), 7)
        for call in self.calls[:-1]:
            key = 'private-admin' if call[2] == '/Sessions' else 'private-token'
            self.assertEqual(call[-1]['headers']['Authorization'], f'MediaBrowser Token="{key}"')
        self.assertEqual(self.calls[2][2], '/Items/item')
        self.assertIn('MediaSourceId=source', self.calls[4][2])
        self.assertEqual(self.tick(), result)
        self.assertEqual(len(self.calls), 7)

    def test_skip_viewer_and_uncoded_and_viewer_arriving_midway(self):
        playing = [{'NowPlayingItem': {'Name': 'private-title'}}]
        self.sessions = [playing, [], playing]
        self.assertEqual(self.tick()['skipped'], '观看中')
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.tick()['skipped'], '观看中')
        self.sessions = [[], [], playing]
        self.assertEqual(self.tick()['skipped'], '观看中')
        self.assertFalse(any(c[0] == 'video.example.invalid' for c in self.calls))
        self.items = [{'Id': 'skip', 'MediaStreams': [{'Type': 'Video', 'Codec': 'unknown'},
                                                    {'Type': 'Audio', 'Codec': 'aac'}]}]
        result = self.tick()
        self.assertEqual(result['skipped'], '无编码信息')
        self.assertEqual(result['reserved'], probe.SIZE)
        self.assertFalse(any('/skip/' in c[2] for c in self.calls))

    def test_openlist_dns_timeout_with_healthy_jellyfin(self):
        self.fail_at['/Videos/item/stream'] = TimeoutError('private-title')
        os.environ['OPENLIST_DNS'] = 'timeout'
        for n in range(1, 5):
            failed = self.tick()
            self.assertEqual(failed['failures'], n)
            self.assertEqual(len(self.notifications), int(n >= 3))
            self.assertEqual(failed['step'], '取直链')
            self.assertIn('DNS', failed['error'])
        self.assertIn('OpenList', self.notifications[0])
        self.sessions = [[{'NowPlayingItem': {}}]]
        self.assertEqual(self.tick()['failures'], 4)
        self.fail_at.clear()
        self.assertTrue(self.tick()['ok'])
        self.assertTrue(self.tick()['ok'])
        self.assertEqual(self.notifications[1:], ['媒体播放探测已恢复'])
        for private in ('private-title', 'signed-value', 'private-token', 'private-admin', 'example.invalid', '/Videos', 'source'):
            self.assertNotIn(private, str(self.notifications) + self.path.read_text())

    def test_no_admin_fallback_or_playback_refresh(self):
        self.fail_at['/Items/item'] = lambda: Reply(403)
        self.assertFalse(self.tick()['ok'])
        self.assertEqual([call[2].split('?')[0] for call in self.calls],
                         ['/Sessions', '/Items', '/Items/item'])
        self.assertNotIn('private-admin', str(self.calls[1:]))
        self.fail_at.clear()
        Path(os.environ['MEDIA_CONFIG']).write_text('{"probe_token": "private-token"}')
        self.calls.clear()
        self.now += 3600
        self.assertFalse(self.tick()['ok'])
        self.assertFalse(self.calls)

    def test_extra_cdn_requires_exact_https_host(self):
        with patch.dict(os.environ, CDN_ALSO='east.example.invalid  west.example.invalid'):
            for host in ('east.example.invalid', 'WEST.example.invalid'):
                self.url = 'https://' + host + '/file?signed'
                self.assertEqual(probe.direct('item', 'source'), self.url)
            for value in ('https://east.example.invalid:443/a', 'https://x.east.example.invalid/a',
                          'https://x@east.example.invalid/a', 'https://video.example.invalid:443/a',
                          'http://west.example.invalid/a', 'https://notice.example.invalid/a',
                          'https://west.example.invalid/a#fragment', 'https://east.example.invalid.bad/a'):
                self.url = value
                with self.assertRaises(probe.Failure):
                    probe.direct('item', 'source')
        with patch.dict(os.environ, CDN_ALSO=''):
            self.url = 'https://west.example.invalid/file'
            with self.assertRaises(probe.Failure):
                probe.direct('item', 'source')

    def test_distinguishes_layer_and_bad_cdn_response(self):
        redirect = '/Videos/item/stream'
        for path, reply, layer in (
                ('/Sessions', lambda: Reply(500), 'Jellyfin'),
                (redirect, TimeoutError(), 'OpenList'),
                (redirect, lambda: Reply(502, b'lookup host.invalid: i/o timeout'), 'DNS'),
                (redirect, lambda: Reply(302, headers={'Location': 'http://localhost/secret'}), 'OpenList'),
                ('/file', socket.gaierror(), 'DNS'),
                ('/file', lambda: Reply(200), '云盘'),
                ('/file', lambda: Reply(206, b'short', {'Content-Range': 'bytes 0-1999999/3000000'}), '云盘'),
                ('/file', lambda: Reply(206, b''), '云盘')):
            with self.subTest(path=path, layer=layer):
                self.fail_at = {path: reply}
                result = self.tick()
                self.assertFalse(result['ok'])
                self.assertTrue(result['error'].startswith(layer))

    def test_backoff_no_retry_even_on_reentry(self):
        self.fail_at['/Videos/item/stream'] = lambda: Reply(429)
        self.assertEqual(self.tick()['failures'], 1)
        count = len(self.calls)
        self.assertEqual(self.tick()['failures'], 1)
        self.assertEqual(len(self.calls), count)
        self.assertEqual(self.tick()['failures'], 2)

    def test_failed_delivery_does_not_emit_false_recovery(self):
        self.fail_at['/Sessions'] = TimeoutError()
        for _ in range(3):
            self.tick()
        with patch.object(probe, 'alert', return_value=False) as send:
            self.fail_at.clear()
            self.assertFalse(self.tick()['notify_ok'])
            self.fail_at['/Sessions'] = TimeoutError()
            self.tick()
            send.assert_called_once_with('媒体播放探测已恢复')
        self.fail_at.clear()
        self.tick()
        self.tick()
        self.assertEqual(self.notifications[1:], ['媒体播放探测已恢复'])

    def test_complete_beijing_day_and_rollover(self):
        for _ in range(144):
            result = self.tick()
        self.assertEqual(result['reserved'], 288_000_000)
        self.assertEqual(self.tick()['reserved'], probe.SIZE)

    def test_day_limit_after_interruption_restart_and_lock(self):
        self.fail_at['/file'] = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.tick()
        self.assertEqual(self.tick()['reserved'], probe.SIZE)
        self.fail_at.clear()
        with self.path.with_suffix('.lock').open('a') as lock:
            probe.fcntl.flock(lock, probe.fcntl.LOCK_EX)
            self.assertEqual(self.tick()['reserved'], probe.SIZE)
        for _ in range(141):
            result = self.tick()
        self.assertEqual(result['reserved'], 142 * probe.SIZE)
        result['reserved'] = 300_000_000
        probe.save(self.path, result)
        before = len(self.calls)
        self.assertEqual(self.tick()['reserved'], 300_000_000)
        self.assertEqual(len(self.calls), before)
        self.assertEqual(self.tick()['reserved'], probe.SIZE)


if __name__ == '__main__':
    unittest.main()
