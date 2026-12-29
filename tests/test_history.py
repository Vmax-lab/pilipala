"""Offline Emby and Jellyfin API doubles. No media files or network required."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from http import client
from io import StringIO, BytesIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import import_history as history


OLD = '1' * 32
NEW = '2' * 32
DATE = '2026-01-02T03:04:05.1234567Z'
SECOND = 10_000_000
EMPTY = dict(Played=False, PlayCount=0, PlaybackPositionTicks=0, IsFavorite=False)
DATA = dict(EMPTY, LastPlayedDate=DATE, PlayCount=3, IsFavorite=True, PlaybackPositionTicks=125 * SECOND)


def item(key, path, data=None, kind='Movie', ids=None, **more):
    return dict(Id=key, Path=path, Type=kind, ProviderIds=ids or {}, UserData=deepcopy(data or EMPTY),
                RunTimeTicks=600 * SECOND, **more)


class History(unittest.TestCase):
    def setUp(self):
        self.args = ['--emby', 'https://old.invalid/emby', '--jellyfin', 'https://new.invalid',
                     '--library', '/old', '/library', '--user', OLD, NEW]
        self.source = [item('100', '/old/x/a.strm', dict(DATA, Likes=True, Rating=7))]
        self.target = [item('a', '/library/x/a.strm')]
        self.posts, self.pages = [], []
        self.lose_reply = False
        self.status = 200
        self.change = None

    def request(self, method, url, body=None, headers=None, **kwargs):
        url = urlsplit(url)
        query = parse_qs(url.query)
        self.assertNotIn('fixture', url.query)
        if url.path.startswith('/emby/'):
            self.assertEqual(method, 'GET')
            self.assertEqual(url.path, f'/emby/Users/{OLD}/Items')
            self.assertEqual(headers['X-Emby-Token'], 'fixture-old')
            self.assertNotIn('Authorization', headers)
            rows = self.source
        else:
            self.assertEqual(headers['Authorization'], 'MediaBrowser Token="fixture-new"')
            self.assertNotIn('X-Emby-Token', headers)
            self.assertEqual(query['userId'], [NEW])
            rows = self.target
            if url.path != '/Items':
                key = url.path.split('/')[2]
                self.assertEqual(url.path, f'/UserItems/{key}/UserData')
                row = next(row for row in rows if row['Id'] == key)
                if method == 'POST':
                    self.assertEqual(headers['Content-Type'], 'application/json')
                    update = json.loads(body)
                    self.posts.append((key, update))
                    if not getattr(self, 'ignore_update', False):
                        row['UserData'].update(update)
                    if self.lose_reply:
                        self.lose_reply = False
                        raise ConnectionResetError('fixture-new')
                else:
                    self.assertEqual(method, 'GET')
                    if self.change:
                        row['UserData'].update(self.change)
                self.reply = row['UserData']
                return
        self.assertEqual(method, 'GET')
        self.assertEqual(query['Recursive'], ['true'])
        self.assertIn('ProviderIds', query['Fields'][0])
        self.assertIn('Path', query['Fields'][0])
        offset = int(query['StartIndex'][0])
        self.pages.append((url.path, offset))
        self.reply = {'TotalRecordCount': len(rows), 'Items': rows[offset:offset+1]}

    def response(self):
        data = self.reply if self.status == 200 else {'error': 'fixture-new'}
        stream = BytesIO(json.dumps(data).encode())
        stream.status = self.status
        return stream

    def run_cli(self, *flags, success=True):
        output = StringIO()
        with (patch.object(sys, 'argv', ['import_history.py', *self.args, *flags]),
              patch.object(sys, 'stdin', StringIO('fixture-old\nfixture-new\n')),
              patch.object(client.HTTPSConnection, 'request', side_effect=self.request),
              patch.object(client.HTTPSConnection, 'getresponse', side_effect=self.response),
              redirect_stdout(output), redirect_stderr(output)):
            try:
                result = history.main()
            except SystemExit as exc:
                result = exc.code
        self.assertEqual(not result, success, output.getvalue())
        self.assertNotIn('fixture-', output.getvalue())
        self.assertNotIn('.strm', output.getvalue())
        return output.getvalue()

    def test_preview_then_apply_only_the_five_fields_then_repeat(self):
        self.run_cli()
        self.assertFalse(self.posts)
        self.run_cli('--apply')
        self.run_cli('--apply')
        self.assertEqual(self.posts, [('a', DATA)])

    def test_exact_relative_path_has_priority_over_provider_and_pages_are_exhausted(self):
        self.source[0]['ProviderIds'] = {'Tmdb': '123'}
        self.target.insert(0, item('b', '/library/different.strm', ids={'TMDB': '123'}))
        self.run_cli('--apply')
        self.assertIn(('/Items', 1), self.pages)
        self.assertEqual(self.posts, [('a', DATA)])

    def test_provider_needs_matching_episode_and_season_even_for_specials(self):
        for provider in ('IMDB', 'Tmdb', 'Tvdb'):
            with self.subTest(provider=provider):
                self.posts.clear()
                def episode(key, season, number, data=None):
                    return item(key, '/library/' + key + '.strm', data, 'Episode',
                                {provider: '12'}, ParentIndexNumber=season, IndexNumber=number)
                self.source = [item('101', '/old/z.strm', DATA, 'Episode', {provider.lower(): '12'},
                                    ParentIndexNumber=0, IndexNumber=2)]
                self.target = [episode('a', 1, 2), episode('b', 0, 1), episode('c', 0, 2)]
                self.run_cli('--apply')
                self.assertEqual(self.posts, [('c', DATA)])
                del self.source[0]['IndexNumber']
                self.target[2]['UserData'] = EMPTY.copy()
                self.run_cli('--apply')
                self.assertEqual(len(self.posts), 1)

    def test_ambiguous_paths_conflicting_ids_and_many_to_one_are_listed(self):
        self.source[0]['ProviderIds'] = {'Imdb': 'tt1', 'Tmdb': '3'}
        self.target[0]['ProviderIds'] = {'Imdb': 'tt1'}
        self.target.append(item('b', '/library/x/a.strm', ids={'Tmdb': '3'}))
        for path in ('/old/x/a.strm', '/old/renamed.strm'):
            self.source[0]['Path'] = path
            report = self.run_cli('--apply')
            self.assertIn('歧义', report)
            self.assertIn('100', report)
        self.target.pop()
        self.source.append(item('102', '/old/b.strm', DATA, ids={'Imdb': 'tt1'}))
        report = self.run_cli('--apply')
        self.assertIn('102', report)
        self.assertIn('100', report)
        self.assertFalse(self.posts)

    def test_series_id_and_favorite_fallback_without_episode_id(self):
        self.source = [
            item('10', '/old/one', dict(EMPTY, IsFavorite=True), 'Series', {'Tvdb': '123'}),
            item('11', '/old/one/p.strm', DATA, 'Episode', SeriesId='10', ParentIndexNumber=1, IndexNumber=3),
        ]
        self.target = [
            item('a', '/library/two', kind='Series', ids={'Tvdb': '123'}),
            item('b', '/library/two/q.strm', kind='Episode', SeriesId='a', ParentIndexNumber=1, IndexNumber=3),
        ]
        self.run_cli('--apply')
        self.assertEqual(self.posts, [('a', {'IsFavorite': True}), ('b', DATA)])

    def test_multiple_versions_and_conflicting_provider_are_not_guessed(self):
        self.target[0]['MediaSourceCount'] = 2
        self.assertIn('歧义', self.run_cli('--apply'))
        self.target[0].update(Path='/library/b.strm', MediaSourceCount=1, ProviderIds={'Tmdb': '7', 'Imdb': 'tt2'})
        self.source[0]['ProviderIds'] = {'Tmdb': '7', 'Imdb': 'tt1'}
        self.assertIn('歧义', self.run_cli('--apply'))
        self.assertFalse(self.posts)

    def test_provider_must_belong_to_the_paired_library(self):
        self.args += ['--library', '/second', '/alternate']
        self.target[0].update(Path='/alternate/x/a.strm', ProviderIds={'Tmdb': '7'})
        self.source[0]['ProviderIds'] = {'Tmdb': '7'}
        self.run_cli('--apply')
        self.assertFalse(self.posts)

    def test_unknown_new_progress_and_malformed_response_fail_safe(self):
        self.target[0]['UserData'] = dict(EMPTY, PlaybackPositionTicks=100)
        self.run_cli('--apply')
        self.assertFalse(self.posts)
        self.target[0]['UserData'] = None
        self.run_cli('--apply', success=False)
        self.assertFalse(self.posts)

    def test_ignored_update_is_not_reported_as_success(self):
        self.ignore_update = True
        self.run_cli('--apply', success=False)
        self.assertEqual(len(self.posts), 1)

    def test_no_guess_outside_root_or_without_match(self):
        self.source[0].update(Path='/old-copy/x/a.strm', ProviderIds={'Imdb': 'tt1'})
        self.target[0]['ProviderIds'] = {'Imdb': 'tt1'}
        self.source.append(item('103', '/old/other.strm', DATA))
        report = self.run_cli('--apply')
        self.assertIn('103', report)
        self.assertFalse(self.posts)

    def test_played_end_of_file_and_resume_in_ticks(self):
        for played, ticks, expected in (
            (True, SECOND, 0), (False, 600 * SECOND, 0), (False, 601 * SECOND, 0),
            (False, 540 * SECOND, 540 * SECOND), (False, 125 * SECOND + 1, 125 * SECOND + 1),
        ):
            with self.subTest(ticks=ticks):
                self.source[0]['UserData'] = dict(DATA, Played=played, PlaybackPositionTicks=ticks)
                self.target[0]['UserData'] = EMPTY.copy()
                self.run_cli('--apply')
                self.assertEqual(self.posts[-1][1], dict(DATA, Played=not expected, PlaybackPositionTicks=expected))

    def test_favorite_only_and_no_empty_writes(self):
        self.source[0]['UserData'] = dict(EMPTY, IsFavorite=True)
        self.source.append(item('102', '/old/z.strm'))
        self.target.append(item('b', '/library/z.strm'))
        self.run_cli('--apply')
        self.run_cli('--apply')
        self.assertEqual(self.posts, [('a', {'IsFavorite': True})])

    def test_newer_or_equal_instant_is_not_overwritten_even_on_last_read(self):
        for stamp in ('2026-01-02T11:04:05.1234567+08:00', '2026-01-02T03:04:05.1234568Z', '2027-01-01T00:00:00Z'):
            self.change = dict(PlayCount=7, LastPlayedDate=stamp)
            self.target[0]['UserData'] = EMPTY.copy()
            self.run_cli('--apply')
        self.assertFalse(self.posts)
        self.change = dict(LastPlayedDate='2026-01-02T03:04:05.1234566Z')
        self.run_cli('--apply')
        self.assertEqual(self.posts, [('a', DATA)])

    def test_lost_post_reply_does_not_increment_again(self):
        self.lose_reply = True
        self.run_cli('--apply', success=False)
        self.run_cli('--apply')
        self.assertEqual(self.posts, [('a', DATA)])

    def test_duplicate_user_mapping_rejected_before_requests(self):
        self.run_cli('--user', '3' * 32, NEW, '--apply', success=False)
        self.assertFalse(self.pages)

    def test_errors_do_not_disclose_tokens_or_follow_redirects(self):
        for self.status in (302, 403, 429):
            self.pages.clear()
            self.run_cli('--apply', success=False)
            self.assertEqual(len(self.pages), 1)
        self.assertFalse(self.posts)


if __name__ == '__main__':
    unittest.main()
