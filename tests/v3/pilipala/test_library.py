"""These run inside the unmodified MoviePilot image without network access."""
import json
import os
from codecs import BOM_UTF8, BOM_UTF16_BE, BOM_UTF16_LE
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, quote, urlsplit

import app.plugins.pilipala as plugin
from app.modules.filemanager.storages.alist import Alist
from app.monitor.snapshot import SnapshotStore
from app.plugins.pilipala import Pilipala, files
from app.schemas.file import FileItem
from app.schemas.query import QueryPage, TransferHistorySnapshot
from app.schemas.transfer import TransferInfo
from app.schemas.types import EventType
from app.sdk.events import Event
from app.sdk.services import StorageHelper

MOVIE = '/media/Movies/Test (2026)/合成 (2026).mkv'
SHOW = '/media/Shows/Test Series (2026)/Season 01/Series S01E02.mp4'
SRC = '/incoming/Original.2026.mkv'
PREFIX = 'http://127.0.0.1:9003/d/lab/media/'


def item(path, size=42):
    p = Path(path)
    return FileItem(storage='alist', type='file', path=str(p), name=p.name,
                    extension=p.suffix[1:], size=size, basename=p.stem)


class Remote:
    """OpenList transport only. Exercise real MoviePilot storage methods."""
    def __init__(self):
        self.files = {}
        self.calls = []
        self.reject = {}
        self.list_errors = {}

    def post_res(self, url, json):
        op = url.split('/')[-1]
        self.calls.append((op, json))
        def result(code=200, data=None):
            response = Mock(status_code=200)
            response.json.return_value = {'code': code, 'message': 'mock', 'data': data}
            return response
        if op in self.reject:
            return result(self.reject[op])
        if op == 'rename':
            old = Path(json['path'])
            new = old.with_name(json['name'])
        elif op == 'move':
            assert not json.get('overwrite')
            old = Path(json['src_dir']) / json['names'][0]
            new = Path(json['dst_dir']) / old.name
        elif op == 'remove':
            return result(403)
        elif op == 'list':
            assert json['refresh']
            folder = Path(json['path'])
            if folder in self.list_errors:
                error = self.list_errors[folder]
                if isinstance(error, Exception):
                    raise error
                return result(error)
            rows = {}
            for f, size in self.files.items():
                if not f.is_relative_to(folder) or folder == f:
                    continue
                name = f.relative_to(folder).parts[0]
                rows[name] = dict(name=name, is_dir=f.parent != folder, size=size, thumb='',
                                  modified='2026-01-01T00:00:00Z')
            return result(data={'content': list(rows.values()), 'total': len(rows)})
        elif op == 'get':
            path = Path(json['path'])
            if path not in self.files:
                return result(404)
            return result(data=dict(name=path.name, size=self.files[path], is_dir=False, thumb='',
                                    modified='2026-01-01T00:00:00Z', raw_url='https://cdn.example.invalid/sub'))
        else:
            raise AssertionError(op)
        if new in self.files:
            return result(403)
        if old not in self.files:
            return result(404)
        self.files[new] = self.files.pop(old)
        return result()


@contextmanager
def store():
    remote = Remote()
    with patch.object(StorageHelper, 'get_storage_id', return_value='alist'), \
            patch.object(Alist, 'get_conf', return_value={'url': 'http://list.example.invalid', 'token': 'fake'}), \
            patch('app.modules.filemanager.storages.alist.RequestUtils', return_value=remote):
        yield Alist('alist'), remote


def test_stock_move_refuses_collision_without_overwrite():
    with store() as (alist, remote):
        remote.files = {Path(SRC): 42, Path(MOVIE): 70}
        assert not alist.move_item(item(SRC), Path(MOVIE).parent, Path(MOVIE).name)
        assert remote.files[Path(MOVIE)] == 70
        assert remote.files[Path(SRC).with_name(Path(MOVIE).name)] == 42
        assert [op for op, _ in remote.calls] == ['rename', 'move']
        assert 'overwrite' not in remote.calls[-1][1]


def test_stock_rename_then_move_failure_preserves_source():
    with store() as (alist, remote):
        remote.files[Path(SRC)] = 42
        remote.reject['move'] = 429
        assert not alist.move_item(item(SRC), Path(MOVIE).parent, Path(MOVIE).name)
        assert remote.files == {Path(SRC).with_name(Path(MOVIE).name): 42}
        assert [op for op, _ in remote.calls] == ['rename', 'move']


DUAL = ('Dialogue: 0,0,1,a,b,c,d,e,f,{\\b1}测试字幕\\Nhello world\n' * 4).encode()
TEXT = ('1\n00:01 --> 00:02\n测试字幕\n\n' * 5).encode()


class Trial:
    now = 5000
    reject_probe = False
    not_indexed = False
    scraped = True

    def __init__(self, root, remote):
        self.root, self.remote = root, remote
        self.index = {}
        self.updates, self.reads, self.images, self.subs = [], [], [], {}
        self.history = []
        self.messages = Mock()
        self.restart()

    def restart(self):
        self.app = object.__new__(Pilipala)
        self.app.systemmessage = self.messages
        self.app.get_data_path = lambda: self.root
        self.app.jelly = self.jelly
        self.app.init_plugin({'enabled': True})

    def row(self, sql='SELECT * FROM work'):
        with closing(self.app.database()) as db:
            return db.execute(sql).fetchone()

    def advance(self, seconds=61):
        self.now += seconds
        self.app.tick()

    def approve(self, dst, src=SRC, size=42):
        # These publication fixtures start after intake has verified the final file.
        with closing(self.app.database()) as db:
            db.execute("""INSERT OR IGNORE INTO intake(id,storage,src,stamp,status,dest,slot,plan)
                          VALUES(?,?,?,?,'done',?,?,?)""",
                       (dst, self.app.storage, src, plugin.intake._stamp(item(src, size)), dst, dst, '{"action":"movie"}'))

    def send(self, dst=MOVIE, src=SRC, size=42, success=True, storage='alist'):
        self.approve(dst, src, size)
        source, dest = item(src, size), item(dst, size)
        dest.storage = storage
        info = TransferInfo(fileitem=source, target_item=dest, transfer_type='move', success=success)
        self.app.transferred(Event(EventType.TransferComplete, {'fileitem': source, 'transferinfo': info}))

    def local(self, dest=MOVIE):
        return (plugin.LIBRARY / Path(dest).relative_to('/media')).with_suffix('.strm')

    def sidecar(self, path, data):
        self.subs[Path(path)] = data
        self.remote.files[Path(path)] = len(data)

    def scrape_metadata(self, entry, *, recursive, overwrite):
        assert entry.storage == 'local' and not recursive and not overwrite
        p = Path(entry.path)
        assert p.is_relative_to(self.root)
        self.images.append(p.name)
        if self.scraped:
            if p.is_dir():
                (p / 'tvshow.nfo').write_text('<tvshow/>')
                (p / 'poster.jpg').write_bytes(b'show')
            else:
                p.with_suffix('.nfo').write_text('<movie/>')
                (p.parent / 'poster.jpg').write_bytes(b'art')
        return self.scraped, 'fake'

    def jelly(self, path, body=None):
        if path == '/Sessions':
            return []
        if path.startswith('/Items?'):
            rows = [] if self.not_indexed else list(self.index.values())
            return {'Items': rows, 'TotalRecordCount': len(rows)}
        if path == '/Library/Media/Updated':
            self.updates.extend(body['Updates'])
            for u in body['Updates']:
                if u['UpdateType'] == 'Deleted':
                    self.index.pop(u['Path'], None)
                    continue
                self.index.setdefault(u['Path'], dict(Path=u['Path'], Id=str(len(self.index)), MediaStreams=[]))
            return {}
        assert path.endswith('/PlaybackInfo')
        self.reads.append(path)
        if self.reject_probe:
            raise ConnectionError
        return {'MediaSources': [{'MediaStreams': [{'Type': 'Video'}]}]}


@contextmanager
def trial():
    with TemporaryDirectory() as tmp, store() as (_, remote):
        root = Path(tmp)
        (root / 'settings.json').write_text(json.dumps({'storage': 'alist', 'incoming': '/incoming',
            'movies': '/media/Movies', 'series': '/media/Shows', 'anime': '/media/anime', 'jellyfin_key': 'fake'}))
        with patch.dict(os.environ, STRM_PREFIX=PREFIX), patch.object(plugin, 'CONFIG', root / 'settings.json'), \
             patch.object(plugin, 'LIBRARY', root / 'library'):
            t = Trial(root, remote)
            with patch.object(plugin, 'time', lambda: t.now), patch.object(plugin, 'sleep', create=True), \
                 patch.object(files, 'ScrapingChain', lambda: t), \
                 patch.object(plugin, 'list_transfer_history', lambda *a: QueryPage(items=t.history, total=len(t.history))), \
                 patch.object(files, 'fetch_small', lambda cloud, f: t.subs[Path(f.path)]), \
                 patch.object(plugin, 'MediaChain') as lookup:
                lookup.return_value.recognize_media.return_value = None
                yield t


def test_movie_one_preview_duplicate_event_and_empty_cleanup_refused():
    with trial() as t:
        assert SnapshotStore.adjust_interval(99) == 5
        assert SnapshotStore.adjust_interval(100) == 10
        assert {s['id'] for s in t.app.get_service()} == {'PilipalaQueue', 'PilipalaCheck', 'PilipalaIntake'}
        t.remote.files[Path(MOVIE)] = 42
        t.sidecar('/incoming/Original.2026.zh.ass', DUAL)
        t.send()
        t.send()
        assert not t.local().exists()
        t.restart()
        t.advance()
        assert t.local().read_text() == PREFIX + quote(MOVIE.removeprefix('/media/'))
        assert t.local().with_suffix('.nfo').is_file()
        assert (t.local().parent / 'poster.jpg').is_file()
        assert t.local().with_suffix('.bilingual.zh.default.ass').read_bytes() == DUAL
        assert t.updates == [{'Path': str(t.local()), 'UpdateType': 'Created'}]
        assert not Alist('alist').delete(item('/incoming'))
        t.restart()
        t.send()
        t.advance()
        t.advance()
        t.app.reconcile()
        assert len(t.images) == len(t.updates) == len(t.reads) == 1
        assert t.row()['warm'] == 0
        assert [op for op, _ in t.remote.calls if op != 'list'] == ['rename', 'move', 'remove', 'get']
        assert [r['path'] for op, r in t.remote.calls if op == 'get'] == [MOVIE]


def test_show_late_subtitles_and_unchanged_full_sweep():
    with trial() as t:
        t.remote.files[Path(SHOW)] = 42
        t.send(SHOW, '/incoming/pack/Original.S01E02.mkv')
        t.advance()
        video = t.local(SHOW)
        assert video.is_file()
        assert (video.parent.parent / 'tvshow.nfo').is_file()
        assert (video.parent.parent / 'poster.jpg').is_file()
        assert not list(video.parent.glob('*.ass'))
        assert [r['path'] for op, r in t.remote.calls if op == 'list'] == [
            '/incoming', '/media/Shows', '/media/Shows/Test Series (2026)', str(Path(SHOW).parent)]
        t.sidecar('/incoming/later/Original.S01E02.eng.ass', DUAL)
        t.sidecar('/incoming/later/Original.S01E02.forced.ass', DUAL + b'\n')
        t.sidecar('/incoming/later/Original.S01E02.zh.srt', TEXT)
        t.sidecar('/incoming/later/Original.S01E03.zh.srt', TEXT + b'\n')
        t.app.reconcile()
        assert video.with_suffix('.bilingual.zh.default.ass').read_bytes() == DUAL
        assert video.with_suffix('.bilingual.zh.forced.ass').is_file()
        assert video.with_suffix('.zh.srt').read_bytes() == TEXT
        t.app.reconcile()
        assert [u['UpdateType'] for u in t.updates] == ['Created', 'Modified']
        assert len(t.reads) == 1
        assert [op for op, _ in t.remote.calls if op != 'list'] == ['rename', 'move'] * 3 + ['get']
        assert [r['path'] for op, r in t.remote.calls if op == 'get'] == [SHOW]
        assert Path('/incoming/later/Original.S01E03.zh.srt') in t.remote.files


def test_delay_and_fabricated_target_only_actual_name_may_publish():
    with trial() as t:
        t.remote.files[Path(MOVIE).with_name('other.mp4')] = 42
        t.send()
        t.advance()
        assert not t.local().exists()
        assert 'other.mp4' in str(t.messages.put.call_args)
        assert not t.updates
        t.remote.files[Path(MOVIE)] = 19
        t.restart()
        t.advance(301)
        assert not t.local().exists()
        t.remote.files[Path(MOVIE)] = 42
        t.advance(1801)
        assert t.local().is_file() and len(t.updates) == 1


def test_failed_identification_foreign_storage_and_untrusted_name():
    with trial() as t:
        t.send(success=False)
        t.send(storage='other')
        t.send('/media/Movies/../../evil.mp4')
        t.send('/media/Movies/Title?#.mp4')
        t.send(src='/other/name.mp4')
        t.send('/media/Movies/old.strm')
        t.advance()
        assert not t.row() and not t.remote.calls


def test_scraper_failure_leaves_playable_movie_and_one_pending_art_update():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.scraped = False
        t.send()
        def updates():
            return [u['UpdateType'] for u in t.updates]
        def check_order(entry, **kwargs):
            assert t.local().exists() and updates() == ['Created']
            return False, 'missing'
        with patch.object(t, 'scrape_metadata', side_effect=check_order):
            t.advance()
        assert t.row()['misses'] == 1 and t.row()['due'] and updates() == ['Created']
        t.restart()
        t.advance()
        assert len(t.reads) == 1 and not t.local().with_suffix('.nfo').exists()
        t.advance(301)
        assert updates() == ['Created'] and t.row()['misses'] == 2
        t.scraped = True
        t.advance(1801)
        t.app.reconcile()
        assert t.local().with_suffix('.nfo').exists() and t.row()['due'] is None
        assert updates() == ['Created', 'Modified'] and len(t.reads) == 1


def test_restart_in_middle_and_newer_event_not_lost():
    class Kill(BaseException):
        pass

    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.send()
        with patch.object(plugin, 'metadata', side_effect=Kill):
            try:
                t.advance()
            except Kill:
                pass
            else:
                assert False
        assert t.local().exists() and [u['UpdateType'] for u in t.updates] == ['Created']
        t.restart()
        def resend(path, body=None):
            if body:
                t.send()
            return t.jelly(path, body)
        t.app.jelly = resend
        t.advance()
        assert t.row()['due'] is not None
        t.restart()
        t.advance()
        assert t.row()['due'] is None and len(t.reads) == 1
        assert [u['UpdateType'] for u in t.updates] == ['Created', 'Modified']


def test_empty_library_import_does_not_probe_back_catalog_but_lost_event_recovers():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.app.reconcile()
        t.advance()
        assert not t.reads and t.local().exists()
        t.restart()
        t.remote.files[Path(SHOW)] = 42
        t.app.reconcile()
        assert not t.local(SHOW).exists()
        t.approve(SHOW)
        t.app.reconcile()
        t.advance()
        assert len(t.reads) == 1
        t.app.reconcile()
        assert len(t.reads) == 1


def test_numbered_storage_event_through_stock_dispatcher():
    from threading import Lock
    from app.application.plugin.storage import storage_event_scope
    from app.runtime.event.binding import EventBindingResolver
    from app.runtime.event.dispatch import EventDispatcher
    from app.runtime.extensions.plugin.manager import PluginManager
    from app.schemas.system import StorageConf

    stores = [StorageConf(id=f'storage-{n}', type='alist') for n in (1, 2)]
    with trial() as t, patch.object(StorageHelper, 'get_storagies', return_value=stores):
        t.app.storage = 'storage-2'
        manager = object.__new__(PluginManager)
        manager._plugins = {'Pilipala': Pilipala}
        manager._running_plugins = {'Pilipala': t.app}
        manager._plugin_runtime = SimpleNamespace(event_scope=storage_event_scope)
        binding = EventBindingResolver(lock=Lock(), resolvers=lambda: {'plugins': manager.resolve_event_handler_instance})
        dispatch = EventDispatcher(registry=Mock(), binding_resolver=binding, event_factory=Event,
                                   error_handler=Mock(), async_handle_sink=Mock(), sync_handle_sink=Mock())
        t.approve(MOVIE)
        for storage in ('storage-1', 'storage-2'):
            source, dest = item(SRC), item(MOVIE)
            source.storage = dest.storage = storage
            info = TransferInfo(fileitem=source, target_item=dest, transfer_type='move', success=True)
            event = Event(EventType.TransferComplete, {'fileitem': source, 'transferinfo': info})
            dispatch.invoke_sync_strict(Pilipala.transferred, event)
            assert bool(t.row()) == (storage == 'storage-2')
            assert event.event_data['fileitem'].storage == storage


def test_first_missing_index_waits_for_jellyfin_and_survives_restart():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.not_indexed = True
        t.send()
        t.advance()
        os.utime(t.local(), (t.now, t.now))
        t.advance(60)
        assert t.row()['warm'] == 1 and not t.reads
        t.restart()
        t.not_indexed = False
        t.advance(60)
        assert t.row()['warm'] == 0 and len(t.reads) == 1
        assert len(t.updates) == 1


def test_missing_index_waits_fifteen_minutes_before_daily_reconciliation():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.not_indexed = True
        t.send()
        t.advance()
        os.utime(t.local(), (t.now, t.now))
        t.advance(900)
        assert t.row()['warm'] == 1
        t.advance(1)
        assert t.row()['warm'] == 2
        t.not_indexed = False
        t.advance()
        assert not t.reads
        with patch.object(t.app, '_morning', return_value=True):
            t.app.reconcile()
        assert len(t.reads) == 1


def test_local_failed_read_retries_after_two_minutes_without_full_scan():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.send()
        t.advance()
        t.reject_probe = True
        t.advance()
        assert len(t.reads) == 1
        t.restart()
        t.reject_probe = False
        t.advance(119)
        assert len(t.reads) == 1
        t.advance(1)
        assert len(t.reads) == 2 and t.row()['warm'] == 0
        assert len(t.updates) == 1


def test_warm_is_serial_and_fast_responses_stay_one_second_apart():
    with trial() as t:
        for path in (MOVIE, SHOW):
            t.remote.files[Path(path)] = 42
            t.send(path, '/incoming/' + Path(path).name)
        t.advance()
        starts = []
        def clock(path, body=None):
            if path.endswith('/PlaybackInfo'):
                starts.append(t.now)
            return t.jelly(path, body)
        t.app.jelly = clock
        plugin.sleep.side_effect = lambda delay: setattr(t, 'now', t.now + delay)
        t.advance()
        assert len(starts) == 2 and starts[1] - starts[0] >= 1


def test_only_one_delayed_retry_even_for_an_empty_probe_result():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.send()
        t.advance()
        def empty(path, body=None):
            response = t.jelly(path, body)
            return {'MediaSources': []} if path.endswith('/PlaybackInfo') else response
        t.app.jelly = empty
        t.advance()
        t.advance(1799)
        assert len(t.reads) == 1
        t.advance(1)
        assert len(t.reads) == 2
        t.restart()
        t.advance(3600)
        assert len(t.reads) == 2


def test_lost_success_response_does_not_repeat_completed_probe():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.send()
        t.advance()
        t.reject_probe = True
        t.advance()
        t.restart()
        t.index[str(t.local())]['MediaStreams'] = [{'Type': 'Video'}]
        t.advance(1801)
        assert len(t.reads) == 1 and t.row()['warm'] == 0


def test_429_and_refusal_stop_batch_survive_restart_and_preserve_pending():
    for code in (429, 403):
        with trial() as t:
            t.remote.files[Path(MOVIE)] = 42
            t.remote.reject['list'] = code
            t.send()
            t.send()
            t.advance()
            assert len(t.remote.calls) == 1 and not t.updates
            t.restart()
            t.app.reconcile()
            t.advance(1798)
            assert len(t.remote.calls) == 1 and not t.local().exists()
            t.remote.reject.clear()
            t.advance(3)
            assert t.local().is_file() and len(t.updates) == 1


def test_ambiguous_history_and_late_different_content():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        track = '/incoming/Original.2026.srt'
        t.sidecar(track, TEXT)
        t.history.append(TransferHistorySnapshot(id=1, status=True, src=SRC, dest=MOVIE.replace('2026', '2025'),
                                               src_storage='alist', dest_storage='alist'))
        t.send()
        t.advance()
        assert t.local().exists() and not list(t.local().parent.glob('*.srt'))
        t.history.clear()
        t.app.reconcile()
        t.sidecar(track, TEXT + b'\r\n')
        t.app.reconcile()
        t.app.reconcile()
        assert {f.read_bytes() for f in t.local().parent.glob('*.srt')} == {TEXT, TEXT + b'\r\n'}
        assert len(t.updates) == 3


def test_cannot_replace_existing_files_or_escape_through_links():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.local().parent.mkdir(parents=True)
        t.local().write_text('curated')
        t.send()
        t.advance()
        assert not t.updates and t.local().read_text() == 'curated'
        (plugin.LIBRARY / 'Shows').symlink_to(t.root, target_is_directory=True)
        t.remote.files[Path(SHOW)] = 42
        t.send(SHOW, '/incoming/Other.S01E02.mp4')
        t.advance()
        assert not t.updates and not t.local(SHOW).exists()


def test_subtitle_profile_uses_content_not_label():
    assert files.profile(Path('C.zh-en.ass'), b'Style: English Name\n' * 30) == ('und', False, False, False)
    assert files.profile(Path('C.en.srt'), TEXT.decode().encode('gb18030')) == ('zh', False, False, False)
    assert files.profile(Path('C.bilingual.zh.srt'), ('漢字です\n' * 8).encode()) == ('ja', False, False, False)
    assert files.profile(Path('C.en.ass'), DUAL.decode().encode('utf-16')) == ('zh', True, False, False)
    assert files.profile(Path('C.foreign.sdh.ass'), DUAL) == ('zh', True, True, True)


def test_ass_keeps_utf8_and_collapses_only_leading_boms():
    content = DUAL.replace(b'\n', b'\r\n') + b'\n' + BOM_UTF8 + b'end'
    for count in (0, 1, 2, 3):
        with trial() as t:
            t.remote.files[Path(MOVIE)] = 42
            t.sidecar('/incoming/Original.2026.ass', BOM_UTF8 * count + content)
            t.send()
            t.advance()
            out = t.local().with_suffix('.bilingual.zh.default.ass')
            assert out.read_bytes() == (BOM_UTF8 if count else b'') + content


def test_ssa_utf16_byte_orders_preserve_text_and_mixed_newlines():
    text = '[Script Info]\r\n[Events]\n' + DUAL.decode() + '尾行 🟢'
    for bom, encoding in ((BOM_UTF16_LE, 'utf-16-le'), (BOM_UTF16_BE, 'utf-16-be')):
        for prefix in (bom, b''):
            with trial() as t:
                t.remote.files[Path(MOVIE)] = 42
                t.sidecar('/incoming/Original.2026.ssa', prefix + text.encode(encoding))
                t.send()
                t.advance()
                assert t.local().with_suffix('.bilingual.zh.default.ssa').read_bytes() == BOM_UTF8 + text.encode()


def test_subtitle_spool_uses_converted_lengths_and_restart_keeps_fingerprints():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        srt = TEXT.replace(b'\n', b'\r\n') + '𠀀'.encode()
        raw = srt.decode().encode('gb18030')
        vtt = b'WEBVTT\n\n' + TEXT
        t.sidecar('/incoming/Original.2026.srt', raw)
        t.sidecar('/incoming/Original.2026.vtt', BOM_UTF8 * 2 + vtt)
        t.send()
        t.advance()
        a, b = (t.local().with_suffix('.zh.' + ext) for ext in ('srt', 'vtt'))
        assert a.read_bytes() == BOM_UTF8 + srt and b.read_bytes() == BOM_UTF8 + vtt
        saved = t.row("SELECT * FROM tracks WHERE path LIKE '%.srt'")
        assert saved['size'] == len(raw) and saved['sha'] == files.digest(a.read_bytes())
        before = [p.stat().st_mtime_ns for p in (a, b)]
        t.restart()
        with patch.object(files, 'fetch_small') as fetch:
            t.app.reconcile()
            fetch.assert_not_called()
        assert [p.stat().st_mtime_ns for p in (a, b)] == before
        assert [u['UpdateType'] for u in t.updates] == ['Created']
        assert not t.row('SELECT retry FROM control')[0]


def test_normalized_subtitle_matches_existing_copy_without_overwriting():
    for source, existing in ((2, 1), (1, 2)):
        with trial() as t:
            t.remote.files[Path(MOVIE)] = 42
            t.local().parent.mkdir(parents=True)
            old = t.local().with_suffix('.bilingual.zh.default.ass')
            old.write_bytes(BOM_UTF8 * existing + DUAL)
            t.sidecar('/incoming/Original.2026.ass', BOM_UTF8 * source + DUAL)
            t.send()
            t.advance()
            t.app.reconcile()
            assert list(old.parent.glob('*.ass')) == [old]
            assert old.read_bytes() == BOM_UTF8 * existing + DUAL
            assert t.row('SELECT sha FROM tracks')[0] == files.digest(BOM_UTF8 + DUAL)


def test_subtitle_expansion_does_not_relax_download_limit_or_trigger_refetch():
    text = '00:01 --> 00:02\n' + '测试字幕' * 12
    raw = text.encode('gb18030')
    with trial() as t, patch.object(files, 'LIMIT', len(raw)):
        t.remote.files[Path(MOVIE)] = 42
        t.sidecar('/incoming/Original.2026.srt', raw)
        t.sidecar('/incoming/Original.2026.vtt', raw + b'\n')
        t.send()
        t.advance()
        assert t.local().with_suffix('.und.srt').read_bytes() == BOM_UTF8 + text.encode()
        assert not list(t.local().parent.glob('*.vtt'))
        with patch.object(files, 'fetch_small') as fetch:
            t.app.reconcile()
            fetch.assert_not_called()
        assert len(t.updates) == 1


def test_broken_subtitle_stays_in_inbox_without_blocking_video():
    for raw in (b'\xff', BOM_UTF16_LE + b'A', BOM_UTF8 + b'\x80'):
        with trial() as t, patch.object(plugin.logger, 'warning') as warn:
            t.remote.files[Path(MOVIE)] = 42
            t.sidecar('/incoming/Original.2026.srt', raw)
            t.send()
            t.advance()
            assert t.local().is_file() and not list(t.local().parent.glob('*.srt'))
            assert Path('/incoming/Original.2026.srt') in t.remote.files
            assert not t.row('SELECT 1 FROM tracks') and not t.row('SELECT retry FROM control')[0]
            warn.assert_called_once()
            assert '字幕' in str(warn.call_args)
            assert len(t.updates) == 1


def test_actual_openlist_subtitle_get_has_no_credentials_or_redirects():
    with store() as (cloud, remote), patch.object(files, 'HTTPSConnection') as conn, \
            patch.dict(os.environ, CDN_FROM='old.example.invalid', CDN_TO='cdn.example.invalid'):
        sub = item('/incoming/example.ass', size=len(DUAL))
        remote.files[Path(sub.path)] = sub.size
        stream = conn.return_value.getresponse.return_value.__enter__.return_value
        stream.status, stream.read.return_value = 200, DUAL
        assert files.fetch_small(cloud, sub) == DUAL
        conn.return_value.request.assert_called_once_with('GET', '/sub')
        stream.status = 302
        try:
            files.fetch_small(cloud, sub)
        except files.InvalidSubtitle:
            pass
        else:
            assert False
        assert [op for op, _ in remote.calls] == ['get', 'get']


def test_stock_filter_and_denied_empty_cleanup_cannot_change_settlement():
    from app.chain.transfer.history import TransferHistoryOwner
    from app.chain.transfer.request import _TransferCandidatePlanner
    from app.chain.transfer.settlement import TransferSettlementOwner
    from app.chain.transfer.filter import FileFilterMixin
    planner = SimpleNamespace(_continue_callback=None, _has_episode_format_template=False,
                              _chain=TransferHistoryOwner, _transfer_exclude_words=[r'\.(srt|ass|ssa|vtt|sub|idx|sup|mks)$'])
    for suffix in ['.srt', '.ASS', '.ssa', '.sup', '.VTT']:
        assert not _TransferCandidatePlanner._is_allowed_transfer_item(planner, item(SRC + suffix), False)
    assert _TransferCandidatePlanner._is_allowed_transfer_item(planner, item(SRC), False)
    task = SimpleNamespace(download_hash=None, fileitem=item(SRC), mediainfo=None, meta=SimpleNamespace(begin_season=None))
    app = Mock()
    app.jobview.success_tasks.return_value = [task]
    app._should_delete_empty_source_directories = FileFilterMixin._should_delete_empty_source_directories
    with patch('app.chain.transfer.settlement.get_configured_system_config') as config, \
            patch('app.chain.transfer.settlement.StorageChain') as storage:
        config.return_value.get.return_value = False
        storage.return_value.delete_media_file.side_effect = PermissionError('synthetic refusal')
        TransferSettlementOwner._cleanup_successful_transfer(app, task, Mock(), Mock())
        storage.return_value.delete_media_file.assert_called_once_with(task.fileitem, delete_self=False)
        app._record_downloader_cleanup_failure.assert_not_called()


def test_stock_scraper_handles_local_strm_without_recursing_or_writing_to_storage():
    from app.chain.scraping import ScrapingChain
    from app.sdk.media import MediaInfo
    from app.schemas.types import MediaType, MediaSource
    host = object.__new__(ScrapingChain)
    host._scrape_images_generic = Mock()
    host._scrape_nfo_generic = Mock()
    host.storagechain = Mock()
    runtime = SimpleNamespace(video_extensions=plugin.settings.RMT_MEDIAEXT, audio_extensions=[])
    with patch.object(ScrapingChain, 'runtime_config', runtime), \
            patch.object(StorageHelper, 'get_storagies', return_value=[]), \
            patch('app.chain.scraping.MediaChain') as lookup:
        for source, kind in ((MOVIE, MediaType.MOVIE), (SHOW, MediaType.TV)):
            entry = item(str(Path(source).with_suffix('.strm')))
            entry.storage = 'local'
            media = MediaInfo(title='Synthetic', type=kind, media_source=MediaSource.TMDB, media_id='99')
            lookup.return_value.recognize_by_meta.return_value = media
            lookup.return_value.recognize_media.return_value = media
            assert host.scrape_metadata(entry, overwrite=False, recursive=False)[0]
            assert host._scrape_nfo_generic.call_args.kwargs['current_fileitem'].storage == 'local'
            assert not host._scrape_images_generic.call_args.kwargs['overwrite']
        assert host._scrape_images_generic.call_count == host._scrape_nfo_generic.call_count == 2
        host.storagechain.list_files.assert_not_called()


def test_typed_event_payload_and_verified_remote_size():
    from app.sdk.events import TransferResultContractData
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        data = TransferResultContractData(fileitem=item(SRC), transferinfo=TransferInfo(target_item=item(MOVIE)))
        t.app.transferred(Event(EventType.TransferComplete, data))
        assert t.row() is None
        t.approve(MOVIE)
        t.app.transferred(Event(EventType.TransferComplete, data))
        t.advance()
        assert t.local().exists()
        t.app.stop_service()
        t.send(SHOW)
        assert t.row('SELECT count(*) FROM work')[0] == 1


def test_different_default_track_and_existing_art_are_not_overwritten():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.local().parent.mkdir(parents=True)
        poster = t.local().parent / 'poster.jpg'
        poster.write_bytes(b'custom')
        t.sidecar('/incoming/Original.2026.ass', DUAL)
        t.sidecar('/incoming/Original.2026.eng.srt', ('00:01 --> 00:02\n合成试验\nTest lines\n' * 6).encode())
        t.send()
        t.advance()
        t.sidecar('/incoming/Original.2026.ass', DUAL + b'\n')
        t.app.reconcile()
        assert len(list(t.local().parent.glob('*.default.*'))) == 1
        assert len(list(t.local().parent.glob('*.ass'))) == 2
        assert t.local().with_suffix('.bilingual.zh.default.ass').read_bytes() == DUAL
        assert poster.read_bytes() == b'custom'


def test_package_is_visible_to_stock_local_repository():
    from app.adapters.external.plugin.client import PluginMarketTransport
    candidate = PluginMarketTransport().get_local_plugin_candidates()['Pilipala']
    assert candidate['name'] == Pilipala.plugin_name
    assert candidate['version'] == Pilipala.plugin_version
    assert candidate['path'] == Path('/snapshot/plugin/plugins.v3/pilipala')


def test_local_jellyfin_auth_and_response_codes():
    with trial() as t, patch.object(plugin, 'HTTPConnection') as http:
        conn = http.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status, response.read.return_value = 204, b''
        body = {'Updates': [{'Path': '/library/example.strm', 'UpdateType': 'Created'}]}
        assert Pilipala.jelly(t.app, '/Library/Media/Updated', body) == {}
        http.assert_called_once_with('127.0.0.1', 8097, timeout=75)
        assert conn.request.call_args.args[:3] == ('POST', '/Library/Media/Updated', json.dumps(body))
        assert conn.request.call_args.args[3]['Authorization'] == 'MediaBrowser Token="fake"'
        response.status = 429
        try:
            Pilipala.jelly(t.app, '/Items/example/PlaybackInfo')
        except ConnectionError:
            pass
        else:
            assert False


def test_typed_history_must_match_one_release_not_one_directory():
    with trial() as t:
        t.remote.files[Path(SHOW)] = 42
        t.history.append(TransferHistorySnapshot(
            id=1, src='/incoming/Alpha.House.S01E02.1080p.mkv', dest=SHOW, src_storage='alist',
            dest_storage='alist', status=True, media_source='themoviedb', media_id='91'))
        t.sidecar('/incoming/Alpha House S01E02.zh.srt', TEXT)
        t.app.reconcile()
        assert t.local(SHOW).with_suffix('.zh.srt').read_bytes() == TEXT
        assert not t.reads


def test_locked_sweep_and_restart_after_partial_publication():
    class Kill(BaseException):
        pass

    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        with patch.object(plugin, 'metadata', side_effect=Kill):
            try:
                t.app.reconcile()
            except Kill:
                pass
            else:
                assert False
        assert t.row('SELECT scan FROM control')[0]
        t.restart()
        with (t.root / 'run.lock').open('a') as held:
            plugin.fcntl.flock(held, plugin.fcntl.LOCK_EX)
            t.advance()
            assert [u['UpdateType'] for u in t.updates] == ['Created']
        t.advance()
        assert not t.row('SELECT scan FROM control')[0]
        assert [u['UpdateType'] for u in t.updates] == ['Created', 'Modified'] and not t.reads


def test_late_subtitle_for_existing_import_needs_a_unique_release():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.app.reconcile()
        t.restart()
        t.sidecar('/incoming/合成 (2026).srt', TEXT)
        t.app.reconcile()
        assert t.local().with_suffix('.zh.srt').read_bytes() == TEXT
        other = MOVIE.replace('Test (2026)', 'Edition B (2026)')
        t.remote.files[Path(other)] = 51
        t.sidecar('/incoming/合成 (2026).ass', DUAL)
        t.app.reconcile()
        assert not list(plugin.LIBRARY.rglob('*.ass'))


@contextmanager
def fixture():
    with trial() as t:
        media = b'0' * 2_000_000
        t.check = Path('/media/_pilipala-check')
        t.clip = t.check / 'in/clip.mp4'
        t.track = t.check / 'in/clip.srt'
        t.sidecar(t.clip, media)
        t.subs[t.check / 'out/trial.mp4'] = media
        t.sidecar(t.track, TEXT)
        t.app.cfg.update(sample_title='Fixture (2026)', sample_sha256=files.digest(media), sample_item='1'*32)
        t.registered = plugin.LIBRARY / '_pilipala-check/clip.strm'
        t.registered.parent.mkdir(parents=True)
        t.registered.write_bytes(t.app.strm(t.clip))
        t.index[str(t.registered)] = {'Path': str(t.registered), 'Id': t.app.cfg['sample_item']}
        t.remote.files[Path(MOVIE)] = 42
        yield t


def test_upgrade_sample_is_read_only_and_not_a_real_job():
    with fixture() as t:
        before = dict(t.remote.files)
        api = t.app.get_api()[:2]
        assert [a['path'] for a in api] == ['/check', '/roundtrip']
        assert all(a['methods'] == ['POST'] and not a.get('allow_anonymous') for a in api)
        assert api[0]['endpoint']() == '1'*32
        assert t.images == ['Fixture (2026).strm']
        assert t.updates == [{'Path': str(t.registered), 'UpdateType': 'Modified'}]
        assert t.remote.files == before and {op for op, _ in t.remote.calls} == {'list'}
        assert not t.row() and not t.row('SELECT * FROM tracks')
        assert not list(plugin.LIBRARY.rglob('*.nfo'))
        t.updates.clear()
        t.index[str(t.registered)]['Path'] = str(t.local())
        assert not t.app.check_sample() and not t.updates
        t.registered.write_text('unrelated')
        assert not t.app.check_sample() and not t.updates


def test_upgrade_move_roundtrip_only_exact_sample():
    with fixture() as t:
        before = dict(t.remote.files)
        assert t.app.move_sample() == 'returned'
        writes = [(op, data) for op, data in t.remote.calls if op != 'list']
        assert [op for op, _ in writes] == ['rename', 'move', 'move', 'rename']
        assert all('/media/_pilipala-check/' in json.dumps(d) and 'overwrite' not in d for _, d in writes)
        assert t.remote.files == before and not t.updates and not t.row()


def test_upgrade_move_rejects_wrong_hash_extra_entries_overlap_and_lock():
    with fixture() as t:
        before = dict(t.remote.files)
        with patch.dict(t.app.cfg, sample_sha256='0'*64):
            assert not t.app.move_sample()
        for extra in ('in/trial.mp4', 'out/trial.mp4', 'out/.unrelated'):
            with patch.dict(t.remote.files, {t.check / extra: 4}):
                assert not t.app.move_sample()
        with patch.object(t.app, 'inbox', t.check / 'in'):
            assert not t.app.move_sample()
        with (t.root / 'run.lock').open('a') as held:
            plugin.fcntl.flock(held, plugin.fcntl.LOCK_EX)
            assert not t.app.move_sample()
        with closing(t.app.database()) as db:
            db.execute('UPDATE control SET retry=?', (t.now+600,))
        assert not t.app.move_sample()
        assert t.remote.files == before and {op for op, _ in t.remote.calls} == {'list'}


def test_upgrade_unexpected_content_must_not_be_moved_back():
    with fixture() as t:
        t.subs[t.check / 'out/trial.mp4'] = b'x' * 2_000_000
        assert not t.app.move_sample()
        assert [op for op, _ in t.remote.calls if op != 'list'] == ['rename', 'move']


def test_upgrade_return_refused_stops_without_retry_or_delete():
    with fixture() as t:
        request = t.remote.post_res
        def fail_once(url, json):
            if json.get('dst_dir') == str(t.clip.parent):
                t.remote.reject['move'] = 403
            return request(url, json)
        t.remote.post_res = fail_once
        assert not t.app.move_sample()
        assert [op for op, _ in t.remote.calls if op != 'list'] == ['rename', 'move', 'move']
        assert t.clip not in t.remote.files and t.check / 'out/trial.mp4' in t.remote.files
        assert t.remote.files[Path(MOVIE)] == 42


def test_upgrade_endpoints_use_stock_auth_and_response_format():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.adapters.web.plugin.routes import FastAPIDynamicRouteRegistry
    from app.adapters.web.security import access
    from app.runtime.extensions.plugin.projection import PluginProjection
    with fixture() as t, patch.object(access, 'get_runtime_setting', return_value='test_key'), \
            patch.object(access, 'validate_api_credential_identity') as active:
        web = FastAPI()
        pid = type(t.app).__name__
        routes = FastAPIDynamicRouteRegistry(web, lambda: [pid], PluginProjection({pid: t.app}).apis,
                                            access.verify_token, access.verify_apikey, '/api/v1/plugin', plugin.logger)
        routes.update(pid, 'add')
        with TestClient(web) as client:
            url = '/api/v1/plugin/Pilipala/'
            headers = {'X-API-KEY': 'test_key'}
            for name in ('held', 'correct', 'revoke'):
                assert any(route.path == url+name for route in web.routes)
            assert client.post(url+'check').status_code == 401
            assert client.post(url+'roundtrip', headers={'X-API-KEY': 'incorrect'}).status_code == 401
            assert not t.remote.calls
            assert client.post(url+'check', headers=headers).text == '"'+('1'*32)+'"'
            assert client.post(url+'roundtrip', headers=headers).text == '"returned"'
            assert active.call_count == 2


def test_local_notify_errors_keep_subtitles_later_strm_and_intake_running():
    for failure in (TimeoutError, ConnectionRefusedError, 503):
        with trial() as t, patch.object(plugin, 'HTTPConnection') as http:
            t.remote.files.update({Path(MOVIE): 42, Path(SHOW): 42})
            t.sidecar('/incoming/Original.2026.zh.ass', DUAL)
            t.sidecar('/incoming/Serie.S01E02.srt', TEXT)
            t.send()
            t.send(SHOW, '/incoming/Serie.S01E02.mp4')
            if failure == 503:
                http.return_value.getresponse.return_value.__enter__.return_value.status = failure
            else:
                http.return_value.request.side_effect = failure
            t.app.jelly = Pilipala.jelly.__get__(t.app)
            t.advance()
            assert not t.row('SELECT retry FROM control')[0]
            assert http.call_count == 1
            assert t.local().is_file() and t.local(SHOW).is_file()
            assert t.local().with_suffix('.bilingual.zh.default.ass').read_bytes() == DUAL
            assert t.local(SHOW).with_suffix('.zh.srt').read_bytes() == TEXT
            assert len([op for op, _ in t.remote.calls if op == 'move']) == 2
            t.restart()
            with patch.object(plugin.intake, 'time', lambda: t.now), patch.object(plugin.intake, '_run') as collect:
                t.app.collect()
                collect.assert_called_once()
            reads = len(t.remote.calls)
            t.advance(119)
            assert not t.updates and not t.reads
            t.advance(1)
            t.advance()
            assert {u['Path'] for u in t.updates} == {str(t.local()), str(t.local(SHOW))}
            assert [u['UpdateType'] for u in t.updates] == ['Created', 'Created']
            assert len(t.reads) == 2
            assert sorted((op, r['path']) for op, r in t.remote.calls[reads:]) == [('get', MOVIE), ('get', SHOW)]


def test_local_modified_retry_after_restart_does_not_rescrape_or_repeat_transfer():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.send()
        t.advance()
        t.advance()
        t.sidecar('/incoming/Original.2026.zh.ass', DUAL)
        t.app.jelly = Mock(side_effect=TimeoutError)
        t.app.reconcile()
        assert not t.row('SELECT retry FROM control')[0] and t.app.jelly.call_count == 1
        count = len(t.remote.calls)
        t.restart()
        t.advance(119)
        assert len(t.updates) == 1
        t.advance(1)
        t.advance(60)
        assert [u['UpdateType'] for u in t.updates] == ['Created', 'Modified']
        assert len(t.remote.calls) == count and len(t.images) == len(t.reads) == 1


def test_local_index_failure_does_not_block_new_publication():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = t.remote.files[Path(SHOW)] = 42
        t.send()
        t.advance()
        t.send(SHOW, '/incoming/Episode.mkv')
        def offline(path, body=None):
            if path.startswith('/Items?'):
                raise TimeoutError
            return t.jelly(path, body)
        t.app.jelly = offline
        t.advance()
        assert t.local(SHOW).is_file() and len(t.updates) == 2
        assert not t.row('SELECT retry FROM control')[0]
        t.restart()
        t.advance(119)
        assert not t.reads
        t.advance(1)
        assert len(t.reads) == 2


def test_local_fifth_failure_alerts_once_until_recovery():
    with trial() as t, patch.object(plugin.alert, 'send', return_value=True) as send:
        t.remote.files[Path(MOVIE)] = 42
        t.send()
        for cycle in range(2):
            for n in range(1, 8):
                t.restart()
                t.app.cfg.update(alert_url='https://example.invalid/hook', alert_format='text')
                t.app.jelly = Mock(side_effect=TimeoutError('sensitive'))
                t.advance(120)
                assert t.app.jelly.call_count == 1
                assert not t.row('SELECT retry FROM control')[0]
                assert send.call_count == cycle + int(n >= 5)
            text = send.call_args.args[1]
            assert 'Jellyfin' in text and 'sensitive' not in text and Path(MOVIE).stem not in text
            t.restart()
            t.advance(120)
            assert len(t.updates) == cycle + 1
            if not cycle:
                t.send(SHOW, '/incoming/Episode.mkv')
                t.remote.files[Path(SHOW)] = 42
                t.advance(1)


def test_local_probe_timeout_does_not_hold_intake_or_delay_next_video():
    with trial() as t:
        for path in (MOVIE, SHOW):
            t.remote.files[Path(path)] = 42
            t.send(path, '/incoming/' + Path(path).name)
        t.advance()
        slow = '/Items/' + t.index[str(t.local())]['Id'] + '/PlaybackInfo'
        def probe(path, body=None):
            if path == slow:
                with patch.object(plugin.intake, '_run') as collect:
                    t.app.collect()
                    collect.assert_called_once()
                t.reads.append(path)
                raise TimeoutError
            return t.jelly(path, body)
        t.app.jelly = probe
        t.advance()
        assert len(t.reads) == 2 and t.reads[0] == slow
        assert t.row('SELECT count(*) FROM work WHERE warm=0')[0] == 1
        assert not t.row('SELECT retry FROM control')[0]
        for delay, count in ((120, 3), (600, 4)):
            t.restart()
            t.app.jelly = probe
            t.advance(delay-1)
            assert len(t.reads) == count-1
            t.advance(1)
            assert t.reads[-1] == slow and len(t.reads) == count
        t.restart()
        t.advance(3600)
        assert len(t.reads) == 4 and t.row('SELECT count(*) FROM work WHERE warm=2')[0] == 1
        with patch.object(t.app, '_morning', return_value=True):
            t.app.reconcile()
        assert t.reads[-1] == slow and len(t.reads) == 5
        assert not t.row('SELECT count(*) FROM work WHERE warm!=0')[0]


def test_local_playback_failed_requests_count_even_with_successful_index():
    with trial() as t, patch.object(plugin.alert, 'send', return_value=True) as send:
        for i in range(6):
            path = MOVIE.replace('Test', f'Fixture{i}')
            t.remote.files[Path(path)] = 42
            t.send(path, f'/incoming/Fixture{i}.mkv')
        t.advance()
        t.app.cfg.update(alert_url='https://example.invalid/hook', alert_format='text')
        t.reject_probe = True
        t.advance()
        assert len(t.reads) == 6 and send.call_count == 1
        assert not t.row('SELECT retry FROM control')[0]
        t.reject_probe = False
        for item in t.index.values():
            item['MediaStreams'] = [{'Type': 'Video'}]
        t.advance(120)
        assert len(t.reads) == 6 and not t.row('SELECT count(*) FROM work WHERE warm!=0')[0]


def test_local_warm_budget_leaves_unstarted_jobs_ready_for_next_round():
    with trial() as t, patch.object(plugin, 'monotonic', lambda: t.now, create=True):
        for i in range(10):
            path = MOVIE.replace('Test', f'Film{i}')
            t.remote.files[Path(path)] = 42
            t.send(path, f'/incoming/Film{i}.mkv')
        t.advance()
        def clock(path, body=None):
            if path.endswith('/PlaybackInfo'):
                t.now += 9
            return t.jelly(path, body)
        t.app.jelly = clock
        plugin.sleep.side_effect = lambda delay: setattr(t, 'now', t.now + delay)
        for n in range(4):
            start = t.now
            t.app.tick()
            assert t.now-start <= 60
            if n == 0:
                assert 0 < len(t.reads) < 10
                assert t.row('SELECT count(*) FROM work WHERE warm=1 AND warm_after IS NULL')[0] == 10-len(t.reads)
            if len(t.reads) == 10:
                break
            t.now += 60
        assert len(set(t.reads)) == len(t.reads) == 10


def test_paged_warm_350_ordinary_ticks_one_timeout():
    with trial() as t, patch.object(plugin, 'monotonic', lambda: t.now):
        for i in range(350):
            path = f'/media/Movies/Batch/Fixture {i:03}.mkv'
            t.remote.files[Path(path)] = 42
            t.send(path, f'/incoming/Fixture {i:03}.mkv')
        t.advance()
        assert len(t.index) == 350
        for name in t.index:
            os.utime(name, (t.now, t.now))
        t.remote.calls.clear()
        items = list(t.index.values())
        failed = '/Items/162/PlaybackInfo'
        attempts, pages = [], []
        def jelly(path, body=None):
            if path.startswith('/Items?'):
                args = parse_qs(urlsplit(path).query)
                assert args['Limit'] == ['100']
                start = int(args['StartIndex'][0])
                pages.append(start)
                t.now += 1
                return dict(Items=items[start:start+100], TotalRecordCount=len(items))
            if path == '/Sessions':
                return []
            attempts.append((path, t.now, tick))
            if path == failed and failed not in t.reads:
                t.reads.append(path)
                t.now += plugin.PROBE_TIMEOUT
                raise TimeoutError
            return t.jelly(path, body)
        t.app.jelly = jelly
        plugin.sleep.side_effect = lambda seconds: setattr(t, 'now', t.now + seconds)
        first = t.now + 901
        for tick in range(16):
            start = t.now = first + 60*tick
            t.app.tick()
            assert t.now - start <= 60
            assert not t.row('SELECT retry FROM control')[0]
            assert not t.row('SELECT count(*) FROM work WHERE warm=2')[0], (tick, pages, len(t.reads))
            if not t.row('SELECT count(*) FROM work WHERE warm!=0')[0]:
                break
        assert t.row('SELECT count(*) FROM work WHERE warm=0')[0] == 350
        assert len(t.reads) == 351 and len(set(t.reads)) == 350 and t.reads.count(failed) == 2
        assert {0, 100, 200, 300} <= set(pages)
        assert all(b[1] - a[1] >= 1 for a, b in zip(attempts, attempts[1:]))
        i = t.reads.index(failed)
        assert attempts[i+1][2] == attempts[i][2] and attempts[i+1][0] != failed
        assert attempts[t.reads.index(failed, i+1)][1] - attempts[i][1] >= 120
        assert [op for op, _ in t.remote.calls] == ['get'] * 351


def test_paged_warm_resumes_after_slow_index_and_spares_new_work():
    with trial() as t, patch.object(plugin, 'monotonic', lambda: t.now):
        for path in (MOVIE, SHOW):
            t.remote.files[Path(path)] = 42
            t.send(path, '/incoming/' + Path(path).name)
        t.advance()
        for name in t.index:
            os.utime(name, (t.now, t.now))
        t.now += 901
        # The first page's reservation expires while the scan is on a later page.
        with closing(t.app.database()) as db:
            db.execute('UPDATE work SET warm_after=? WHERE path=?', (t.now+60, SHOW))
        items = [t.index[str(t.local(SHOW))]] + [{} for _ in range(599)] + [t.index[str(t.local())]]
        pages = []
        def slow(path, body=None):
            if path.startswith('/Items?'):
                start = int(parse_qs(urlsplit(path).query)['StartIndex'][0])
                pages.append(start)
                t.now += 10
                return dict(Items=items[start:start+100], TotalRecordCount=len(items))
            return t.jelly(path, body)
        t.app.jelly = slow
        t.app.tick()
        assert not t.reads and t.row()['warm'] == 1
        t.advance()
        assert t.row('SELECT count(*) FROM work WHERE warm=1')[0] == 1
        assert t.reads == ['/Items/0/PlaybackInfo'] and 600 in pages
        t.advance()
        assert t.reads == ['/Items/0/PlaybackInfo', '/Items/1/PlaybackInfo']
        assert not t.row('SELECT count(*) FROM work WHERE warm!=0')[0]


def test_paged_warm_incomplete_index_never_confirms_absence():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.send()
        t.advance()
        os.utime(t.local(), (t.now, t.now))
        t.app.jelly = Mock(return_value=dict(Items=[], TotalRecordCount=1))
        t.advance(901)
        assert t.row()['warm'] == 1 and not t.reads
        t.app.jelly = Mock(side_effect=[dict(Items=[{}] * 100, TotalRecordCount=102),
                                        dict(Items=[{}], TotalRecordCount=101)])
        t.advance()
        assert t.row()['warm'] == 1 and not t.reads
        t.app.jelly = t.jelly
        t.advance(120)
        assert len(t.reads) == 1 and t.row()['warm'] == 0


def test_paged_warm_legacy_recovery_once_keeps_reservations_and_blocks():
    with trial() as t:
        for path in (MOVIE, SHOW):
            t.remote.files[Path(path)] = 42
            t.send(path, '/incoming/' + Path(path).name)
        t.advance()
        with closing(t.app.database()) as db:
            # Version 1.2.5 leaves user_version at SQLite's default.
            db.execute('PRAGMA user_version=0')
            db.execute('UPDATE work SET warm=2 WHERE path=?', (MOVIE,))
            db.execute('UPDATE work SET warm_after=? WHERE path=?', (t.now+1800, SHOW))
            db.execute('INSERT INTO work(path,warm,signature) VALUES(?,3,?)', (MOVIE+'.mp4', 'created'))
            db.execute('INSERT INTO work(path,warm,signature,warm_failures) VALUES(?,2,?,3)', (SHOW+'.mp4', 'created'))
        t.remote.calls.clear()
        t.restart()
        t.advance()
        assert t.reads == ['/Items/0/PlaybackInfo']
        assert t.row('SELECT count(*) FROM work WHERE warm=3')[0] == 1
        assert t.row('SELECT count(*) FROM work WHERE warm=2 AND warm_failures=3')[0] == 1
        with closing(t.app.database()) as db:
            db.execute('UPDATE work SET warm=2 WHERE path=?', (MOVIE,))
        t.restart()
        t.advance(1738)
        assert len(t.reads) == 1
        t.advance(1)
        assert t.reads == ['/Items/0/PlaybackInfo', '/Items/1/PlaybackInfo']
        assert [op for op, _ in t.remote.calls] == ['get', 'get']


def test_paged_warm_daytime_reconciliation_schedule():
    with trial() as t:
        check = next(s for s in t.app.get_service() if s['id'] == 'PilipalaCheck')
        fields = {f.name: str(f) for f in check['trigger'].fields}
        assert (fields['hour'], fields['minute']) == ('6-23', '20')
        with patch.object(plugin, 'datetime') as clock, patch.object(t.app, 'reconcile') as full, \
                patch.object(t.app, 'quick') as quick:
            for hour in range(6,24):
                clock.now.return_value.hour = hour
                check['func']()
                assert full.called == (hour in (7,13,19))
                assert quick.called != full.called
                full.reset_mock()
                quick.reset_mock()


def test_missing_show_does_not_block_publication_warming_or_daily_recovery():
    with trial() as t:
        gone = Path(SHOW).parents[1]
        t.remote.list_errors[gone] = 500
        t.send(SHOW, '/incoming/episode.mkv')
        t.send()
        t.remote.files[Path(MOVIE)] = 42
        t.advance()
        assert t.local().is_file() and not t.local(SHOW).exists()
        assert not t.row('SELECT retry FROM control')[0]
        assert tuple(t.row("SELECT misses,due FROM work WHERE misses>0")) == (1, t.now+300)
        t.restart()
        t.advance(299)
        assert len(t.reads) == 1 and not t.row("SELECT 1 FROM backoff WHERE step='cloud'")
        t.advance(1)
        assert tuple(t.row("SELECT misses,due FROM work WHERE misses>0")) == (2, t.now+1800)
        t.advance(1800)
        assert tuple(t.row("SELECT misses,due FROM work WHERE misses>0")) == (3, None)
        assert not any(Path(r['path']).is_relative_to(gone) for op, r in t.remote.calls if op == 'list')
        assert t.messages.put.call_count == 1
        t.remote.list_errors.clear()
        t.remote.files[Path(SHOW)] = 42
        t.app.reconcile()
        assert t.local(SHOW).is_file() and not t.row('SELECT 1 FROM work WHERE misses>0')


def test_missing_season_and_old_inbox_skip_only_absent_directories():
    with trial() as t:
        old = Path('/incoming/pack/retired')
        gone = Path(SHOW).parent
        live = SHOW.replace('Season 01', 'Season 02').replace('S01E02', 'S02E02')
        t.remote.list_errors = {gone: 500, old: 500}
        t.remote.files[old.parent / 'keep.txt'] = 1
        t.remote.files[Path(live)] = 42
        t.send(SHOW, '/incoming/first.mkv')
        t.send(live, str(old / 'second.mkv'))
        t.advance()
        assert not t.row('SELECT retry FROM control')[0] and t.local(live).exists()
        assert not t.local(SHOW).exists()
        listed = [Path(r['path']) for op, r in t.remote.calls if op == 'list']
        assert listed.count(gone.parent) == listed.count(old.parent) == 1
        assert old not in listed and gone not in listed
        t.now += 300
        t.app.reconcile()
        assert tuple(t.row('SELECT scan,retry FROM control')) == (0, 0)
        assert t.row('SELECT misses FROM work WHERE misses>0')[0] == 2


def test_listed_folder_error_is_not_absence_even_for_500():
    for error, wait in [(500, 120), (TimeoutError(), 120), (ConnectionError(), 120),
                        (401, 120), (403, 1800), (429, 1800)]:
        with trial() as t:
            t.remote.files = {Path(SHOW): 42, Path(MOVIE): 42}
            t.remote.list_errors[Path(SHOW).parent] = error
            t.send(SHOW, '/incoming/episode.mkv')
            t.send()
            t.advance()
            assert t.row('SELECT retry FROM control')[0] == t.now+wait
            assert not t.row('SELECT 1 FROM work WHERE misses>0') and not t.updates
            t.remote.list_errors.clear()
            t.advance(wait)
            assert t.local().is_file() and t.local(SHOW).is_file()


def test_missing_source_pack_does_not_block_publish_or_fake_subtitles():
    with trial() as t:
        t.remote.list_errors = {Path('/incoming/removed'): 500, Path('/incoming/removed/nested'): 500}
        t.remote.files[Path(MOVIE)] = 42
        t.send(MOVIE, '/incoming/removed/nested/take.mkv')
        t.advance()
        assert t.local().exists() and not t.row('SELECT retry FROM control')[0]
        assert [req['path'] for op, req in t.remote.calls if op == 'list'] == [
            '/incoming', '/media/Movies', str(Path(MOVIE).parent)]


def test_cloud_listing_backoff_increases_survives_restart_and_resets():
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.send()
        t.remote.reject['list'] = 500
        t.now += 61
        for n, wait in enumerate((120, 600, 1800, 1800), 1):
            t.app.tick()
            assert t.row('SELECT retry FROM control')[0] == t.now + wait
            t.restart()
            t.advance(wait-1)
            assert len(t.remote.calls) == n
            t.now += 1
        t.remote.reject.clear()
        t.app.tick()
        assert t.local().exists() and not t.row('SELECT retry FROM control')[0]
        t.remote.reject['list'] = 502
        t.app.reconcile()
        assert t.row('SELECT retry FROM control')[0] == t.now + 120


def test_cloud_listing_preserves_http_status_and_intake_backoff():
    with trial() as t, patch.object(plugin.intake, 'time', lambda: t.now):
        for code, wait in [(503, 120), (502, 600), (403, 1800), (429, 1800)]:
            with patch.object(t.remote, 'post_res', return_value=Mock(status_code=code)) as request:
                t.app.collect()
                assert t.row('SELECT retry FROM control')[0] == t.now + wait
                t.restart()
                t.advance(wait-1)
                t.app.collect()
                assert request.call_count == 1
                t.now += 1
        t.app.collect()
        assert not t.row('SELECT retry FROM control')[0]
        t.remote.reject['list'] = 429
        t.app.collect()
        assert t.row('SELECT retry FROM control')[0] == t.now + 1800


def test_cdn_exact_host_rewrite_and_no_unapproved_requests():
    with patch.dict(os.environ, CDN_FROM='old.example.invalid', CDN_TO='video.example.invalid',
                    CDN_ALSO='east.example.invalid  west.example.invalid'), \
            patch.object(files, 'HTTPSConnection') as conn:
        cloud = Mock()
        sub = item('/incoming/sample.srt', len(TEXT))
        stream = conn.return_value.getresponse.return_value.__enter__.return_value
        stream.status, stream.read.return_value = 200, TEXT
        for host in ('old', 'video', 'east', 'WEST'):
            cloud.get_stream_url.return_value = ('https://' + host + '.example.invalid/sub?x=1', {})
            assert files.fetch_small(cloud, sub) == TEXT
            expected = 'video' if host == 'old' else host.lower()
            conn.assert_called_with(expected + '.example.invalid', timeout=15)
            conn.return_value.request.assert_called_with('GET', '/sub?x=1')
        conn.reset_mock()
        for bad in ('https://east.example.invalid:443/a', 'https://user@east.example.invalid/a',
                    'https://east.example.invalid.bad/x', 'http://east.example.invalid/a',
                    'https://x.east.example.invalid/a', 'https://notice.example.invalid/a',
                    'https://east.example.invalid/a#hash', 'https://[bad/a'):
            cloud.get_stream_url.return_value = (bad, {})
            try:
                files.fetch_small(cloud, sub)
            except files.InvalidSubtitle:
                pass
            else:
                assert False
        conn.assert_not_called()


def test_cdn_bad_subtitle_only_skips_that_track_and_does_not_move_it():
    fetch = files.fetch_small
    for fault in ('host', 'size', 'html', 'comment', 'invalid-url', 'limit', 'encoding', 'vtt', 'ass'):
        with trial() as t, patch.object(files, 'fetch_small', fetch), patch.object(files, 'HTTPSConnection') as conn, \
                patch.dict(os.environ, CDN_FROM='old.invalid', CDN_TO='cdn.example.invalid', CDN_ALSO=''), \
                patch.object(files.logger, 'warning') as warn:
            t.remote.files[Path(MOVIE)] = 42
            ext = fault if fault in ('ass', 'vtt') else 'srt'
            bad = Path('/incoming/Original.2026.tc.' + ext)
            good = Path('/incoming/Original.2026.sc.srt')
            t.sidecar(good, TEXT)
            data = {'html': b'<html>notice</html>', 'encoding': b'\xff', 'comment': b'<!-- error -->',
                    'vtt': b'WEBVTT\n\nnot a cue', 'ass': b'Dialogue: error'}.get(fault, TEXT)
            t.sidecar(bad, data)
            if fault == 'limit':
                t.remote.files[bad] = files.LIMIT + 1
            stream = conn.return_value.getresponse.return_value.__enter__.return_value
            stream.status = 200

            def url(entry):
                if Path(entry.path) == bad:
                    if fault == 'host':
                        return 'https://other.invalid/PRIVATE_signed_value', {}
                    if fault == 'invalid-url':
                        return 'https://[bad/x', {}
                    stream.read.return_value = b'short' if fault == 'size' else data
                else:
                    stream.read.return_value = TEXT
                return 'https://cdn.example.invalid/sub', {}

            with patch.object(files.Alist, 'get_stream_url', side_effect=url):
                t.send()
                t.advance()
            assert not t.row('SELECT retry FROM control')[0] and t.row()['due'] is None, fault
            assert t.local().is_file() and t.local().with_suffix('.简中.zh.srt').is_file()
            assert bad in t.remote.files and good not in t.remote.files and t.row('SELECT count(*) FROM tracks')[0] == 1
            assert warn.called and 'PRIVATE_' not in str(warn.call_args_list)


def test_cdn_subtitle_transport_failure_still_defers():
    fetch = files.fetch_small
    for error in (TimeoutError(), ConnectionError()):
        with trial() as t, patch.object(files, 'fetch_small', fetch), patch.object(files, 'HTTPSConnection', side_effect=error), \
                patch.dict(os.environ, CDN_FROM='old.invalid', CDN_TO='cdn.example.invalid'):
            t.remote.files[Path(MOVIE)] = 42
            t.sidecar('/incoming/Original.2026.srt', TEXT)
            t.send()
            t.advance()
            assert t.row('SELECT retry FROM control')[0] == t.now + 120


def test_cdn_notice_requires_exact_host_and_path():
    cloud = Mock()
    host = 'pds-system-file.oss-cn-beijing.aliyuncs.com'
    for path in ('/illegal.mp4', '/illegal.mp4?Expires=123&x=1'):
        cloud.get_stream_url.return_value = ('https://' + host + path, {})
        assert files.blocked(cloud, item(MOVIE))
    for other in (host + '/illegal.mp4.bak', host + '/Illegal.mp4', host + '/x/illegal.mp4',
                  host + '/file?target=/illegal.mp4', host + ':443/illegal.mp4',
                  host + '.example.invalid/illegal.mp4', 'x.' + host + '/illegal.mp4',
                  'video.example.invalid/illegal.mp4', 'user@' + host + '/illegal.mp4'):
        cloud.get_stream_url.return_value = ('https://' + other, {})
        assert not files.blocked(cloud, item(MOVIE)), other


def test_cdn_warm_distinguishes_missing_source_from_cloud_limit():
    for fault in (500, 429):
        with trial() as t:
            t.remote.files[Path(MOVIE)] = 42
            t.send()
            t.advance()
            if fault == 500:
                del t.remote.files[Path(MOVIE)]
            t.remote.reject['get'] = fault
            t.advance()
            assert not t.reads and not plugin.intake.held(t.app)
            assert t.row('SELECT retry FROM control')[0] == (0 if fault == 500 else t.now + 1800)
            assert t.row()['warm'] == (2 if fault == 500 else 1)


def test_cdn_blocked_warm_visible_once_preserves_published_files():
    with trial() as t:
        for path in (MOVIE, SHOW):
            t.remote.files[Path(path)] = 42
            t.send(path, '/incoming/' + Path(path).name)
        t.advance()
        before = t.local().read_bytes(), t.local().with_suffix('.nfo').read_bytes()
        def resolve(file):
            if file.path == MOVIE:
                return 'https://pds-system-file.oss-cn-beijing.aliyuncs.com/illegal.mp4?PRIVATE_signed', {}
            return 'https://video.example.invalid/file', {}
        with patch.object(files.Alist, 'get_stream_url', side_effect=resolve) as lookup:
            t.advance()
            assert len(t.reads) == 1 and t.reads[0].endswith('/1/PlaybackInfo')
            t.restart()
            t.app.reconcile()
            t.advance()
            assert len(t.reads) == 1 and lookup.call_count == 2
        row, = plugin.intake.held(t.app)
        assert row['reason'] == '网盘已屏蔽此文件' and row['status'] == 'blocked'
        assert row['path'].endswith(Path(MOVIE).name) and 'PRIVATE_signed' not in str(row)
        assert before == (t.local().read_bytes(), t.local().with_suffix('.nfo').read_bytes())
        assert not t.row('SELECT retry FROM control')[0]


def test_cloud_download_backoff_distinguishes_refusal_from_transport():
    fetch = files.fetch_small
    for step in ('get', 'cdn'):
        for code, wait in ((503, 120), (408, 120), (403, 1800), (429, 1800)):
            with trial() as t, patch.object(files, 'fetch_small', fetch), patch.object(files, 'HTTPSConnection') as conn, \
                    patch.dict(os.environ, CDN_FROM='old.example.invalid', CDN_TO='cdn.example.invalid'):
                t.remote.files[Path(MOVIE)] = 42
                t.sidecar('/incoming/Original.2026.zh.ass', DUAL)
                if step == 'get':
                    t.remote.reject['get'] = code
                stream = conn.return_value.getresponse.return_value.__enter__.return_value
                stream.status = code
                t.send()
                t.advance()
                assert t.row('SELECT retry FROM control')[0] == t.now + wait
                assert not t.local().with_suffix('.bilingual.zh.default.ass').exists()
                t.remote.reject.clear()
                stream.status, stream.read.return_value = 200, DUAL
                t.advance(wait)
                assert t.local().with_suffix('.bilingual.zh.default.ass').read_bytes() == DUAL
                assert not t.row('SELECT retry FROM control')[0]


def test_show_scrape_skips_only_existing_series_art_and_nfo():
    with trial() as t:
        show = t.local(SHOW).parent.parent
        for n in (2, 3, 4, 5):
            if n == 4:
                (show / 'poster.jpg').unlink()
            if n == 5:
                (show / 'tvshow.nfo').unlink()
            episode = SHOW.replace('E02', f'E{n:02}')
            t.remote.files[Path(episode)] = 42
            t.send(episode, f'/incoming/Serie.S01E{n:02}.mp4')
            t.advance()
            assert t.local(episode).with_suffix('.nfo').is_file()
            assert (show / 'poster.jpg').is_file() and (show / 'tvshow.nfo').is_file()
            assert t.images.count(show.name) == {2:1, 3:1, 4:2, 5:3}[n]
