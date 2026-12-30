"""Run in tests/plugin.sh. Real MP schemas and SQLite, synthetic catalog and storage."""
import json
import os
from collections import namedtuple
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from app.schemas.file import FileItem
from app.schemas.transfer import ManualTransferItem
import app.plugins.pilipala as plugin
from app.plugins.pilipala import facts, intake

File = namedtuple('File', 'path size mtime')
Verdict = namedtuple('Verdict', 'path action kind media_id root season episodes dest label reason')
SRC = '/in/pack/Demo.S00E07.mkv'
REL = 'Demo (2024) [tmdbid=91]/Season 00/Demo S00E07.mkv'
DST = '/lib/Anime/' + REL
MID = str(Path(SRC).with_name(Path(DST).name))
SHOW = dict(kind='episode', media_id=91, title='Demo', year=2024, genre_ids=[16], countries=['JP'],
            seasons={'0': {'7': 701}, '1': {'1': 101}})
EXTRA = '/in/pack/Demo NCOP.mkv'


def item(path, folder=False, size=125, stamp=53):
    return FileItem(type='dir' if folder else 'file', storage='remote', path=path, name=Path(path).name,
                    extension=Path(path).suffix[1:], size=None if folder else size, modify_time=stamp)


class Stock:
    def __init__(self):
        self.files = {SRC: item(SRC)}
        self.requests = []
        self.alerts = []
        self.plan = DST
        self.moves = 0
        self.renamed = {}
        self.fail = None

    def get_stream_url(self, file):
        return 'https://media.example.invalid/file', {}

    def list(self, directory, refresh, strict):
        assert refresh and strict and directory.storage == 'remote'
        prefix = directory.path.rstrip('/')+'/'
        children = {}
        for path, row in self.files.items():
            if path.startswith(prefix):
                key = prefix+path[len(prefix):].split('/')[0]
                children[key] = row if key == path else item(key, True)
        return list(children.values())

    def rename(self, source, name):
        target = str(Path(source.path).with_name(name))
        assert target != source.path and target not in self.files
        if self.fail == 'race':
            self.files[target] = item(target, size=321)
            return False
        old = self.files.pop(source.path)
        self.renamed[target] = source.path
        self.files[target] = FileItem.model_validate(dict(old.model_dump(), path=target, name=name,
                                                          basename=Path(name).stem, modify_time=99))
        if self.fail == 'size':
            self.files[target].size += 1
        if self.fail == 'id':
            self.files[target].fileid = 'changed'
        if self.fail == 'power':
            raise SystemExit
        return True

    def manual(self, body):
        data = ManualTransferItem.model_validate(body)
        source = data.fileitem.path
        assert source in (SRC, MID) and source in self.files
        assert data.fileitem.storage == data.target_storage == 'remote'
        assert data.target_path == '/lib/Anime' and data.season == 0 and data.episode_detail == '7'
        assert data.media_id == '91' and data.transfer_type == 'move' and not data.reorganize
        assert data.skip_success and data.scrape is False
        self.requests.append(data.preview)
        reply = dict(source=source, source_storage='remote', target=self.plan, success=True,
                     season=0, episode=7, type='电视剧')
        if data.preview:
            if source == MID and self.fail == 'repreview':
                reply['target'] += '.wrong'
            if source == MID and self.fail == 'changed_after':
                self.files[MID].modify_time += 1
            if self.fail == 'source':
                self.files[SRC].modify_time += 1
            if self.fail == 'skip':
                reply['overwrite_skipped'] = True
            if self.fail == 'episode':
                reply['episode'] = 1
        else:
            assert source == MID and data.fileitem.modify_time == self.files[MID].modify_time
            self.moves += 1
            reply['state'] = 'completed'
            if self.fail == 'rename':
                raise TimeoutError
            if self.fail == 'accepted':
                reply['state'] = 'accepted'
            else:
                self.files.pop(source)
                self.files[DST] = item(DST, size=999 if self.fail == 'overwritten' else 125, stamp=99)
        return dict(success=True, data=dict(items=[reply]))

    def create_folder(self, parent, name):
        path = str(Path(parent.path) / name)
        self.files[path] = item(path, True)
        return self.files[path]

    def move_item(self, source, path, name):
        assert name == source.name and source.path == EXTRA
        self.moves += 1
        self.files.pop(EXTRA)
        key = str(path/name)
        self.files[key] = item(key, size=333 if self.fail == 'extra_replaced' else 125)
        return self.files[key]

    def judge(self, files, evidence, memory):
        output = []
        for f in files:
            if evidence[f.path].get('correction', {}).get('kind') == 'ignore':
                output.append(Verdict(f.path, 'ignore', 'ignore', 0, '', None, (), '', '', ''))
            elif f.path.endswith('NCOP.mkv'):
                dest = REL.split('/')[0]+'/featurettes/Demo NCOP.mkv'
                output.append(Verdict(f.path, 'extra', 'extra', 91, 'anime', None, (), dest, 'featurettes', ''))
            elif self.fail == 'hold' and not evidence[f.path].get('correction'):
                output.append(Verdict(f.path, 'hold', '', 0, '', None, (), '', '', '编号不明'))
            else:
                output.append(Verdict(f.path, 'episode', 'episode', 91, 'anime', 0, (7,), REL, '', ''))
        return output


@contextmanager
def fixture():
    with TemporaryDirectory() as temp:
        root, cloud = Path(temp), Stock()
        config = root/'settings.json'
        config.write_text(json.dumps(dict(storage='remote', incoming='/in', movies='/lib/Movies',
                                          series='/lib/Series', anime='/lib/Anime', jellyfin_key='fake')))
        rules = SimpleNamespace(File=File, judge=cloud.judge, memory_for=lambda *a: None,
                                source_number=lambda *a: '', rememberable=lambda *a: True)
        def gather(files):
            return {f.path: {'candidates': [dict(SHOW)]} for f in files}
        with patch.dict(os.environ, STRM_PREFIX='http://127.0.0.1:9003/d/lab/'), \
             patch.object(plugin, 'CONFIG', config), patch.object(plugin, 'LIBRARY', root/'library'), \
             patch.object(intake, 'Alist', return_value=cloud), patch.object(intake, '_rules', return_value=rules), \
             patch.object(intake, '_manual', cloud.manual), patch.object(facts, 'gather', gather), \
             patch.object(intake.alert, 'send', lambda app, text: cloud.alerts.append(text) or True):
            app = object.__new__(plugin.Pilipala)
            app.get_data_path = lambda: root
            app.jelly = Mock()
            app.init_plugin({'enabled': True})
            app.cfg.update(alert_url='https://example.invalid/post', alert_format='text')
            yield app, cloud


def test_intake_stability_receipt_and_extra():
    with fixture() as (app, cloud):
        intake.round(app)
        assert not cloud.requests
        cloud.files[SRC].modify_time += 1
        intake.round(app)
        assert not cloud.requests
        cloud.files[SRC].modify_time = 53
        intake.round(app)
        assert not cloud.requests
        intake.round(app)
        assert cloud.requests == [True, True, False] and DST in cloud.files
        with closing(app.database()) as db:
            assert intake.publication(db, DST)['episode_ids'] == [701]
            assert db.execute('SELECT src FROM work WHERE path=?', (DST,)).fetchone()[0] == MID
            assert db.execute('SELECT original_src FROM intake WHERE dest=?', (DST,)).fetchone()[0] == SRC
            db.execute("UPDATE work SET signature='published'")
        app.local(Path(DST)).parent.mkdir(parents=True)
        app.local(Path(DST)).touch()
        cloud.files[EXTRA] = item(EXTRA)
        intake.round(app)
        intake.round(app)
        dest = Path(DST).parents[1]/'featurettes'/Path(EXTRA).name
        assert app.local(dest).is_file() and cloud.moves == 2
        with closing(app.database()) as db:
            assert db.execute('SELECT count(*) FROM work').fetchone()[0] == 1


def test_intake_preview_or_fingerprint_mismatch_never_moves():
    for fail in ('path', 'skip', 'episode', 'source', 'busy', 'stem'):
        with fixture() as (app, cloud):
            cloud.fail = fail
            if fail == 'path':
                cloud.plan = DST.replace('07', '01')
            if fail == 'busy':
                key = str(Path(SRC).with_name(Path(DST).name))
                cloud.files[key] = item(key)
            if fail == 'stem':
                key = str(Path(DST).with_suffix('.mp4'))
                cloud.files[key] = item(key)
            intake.round(app)
            intake.round(app)
            assert intake.held(app), fail
            intake.round(app)
            if fail == 'source':
                assert not intake.held(app)  # Fresh fingerprint, first observation only.
            assert cloud.moves == 0 and SRC in cloud.files, fail
            with closing(app.database()) as db:
                intake.alert.flush(app, db)
                intake.alert.flush(app, db)
            assert len(cloud.alerts) == 1 and 'Demo' not in cloud.alerts[0]


def test_intake_intermediate_or_accepted_cannot_resubmit_or_publish():
    for fail in ('accepted', 'rename'):
        with fixture() as (app, cloud):
            cloud.fail = fail
            intake.round(app)
            intake.round(app)
            app.init_plugin({'enabled': True})
            for _ in range(3):
                intake.round(app)
            assert cloud.moves == 1
            assert intake.held(app)[0]['status'] == 'uncertain'
            with closing(app.database()) as db:
                assert not intake.publication(db, DST)
                assert not db.execute('SELECT * FROM work').fetchone()


def test_cdn_blocked_revision_does_not_interfere_with_healthy_sibling():
    with fixture() as (app, cloud):
        extra = '/in/pack/Blocked.S00E07.mkv'
        cloud.files[extra] = item(extra)
        def resolve(file):
            if file.path == extra:
                return 'https://pds-system-file.oss-cn-beijing.aliyuncs.com/illegal.mp4', {}
            return 'https://media.example.invalid/file', {}
        with patch.object(cloud, 'get_stream_url', side_effect=resolve):
            for _ in range(3):
                intake.round(app)
        assert extra in cloud.files and DST in cloud.files and cloud.moves == 1
        row, = intake.held(app)
        assert row['status'] == 'blocked'


def test_cdn_blocked_intake_is_read_only_and_never_moved():
    with fixture() as (app, cloud):
        with patch.object(cloud, 'get_stream_url',
                          return_value=('https://pds-system-file.oss-cn-beijing.aliyuncs.com/illegal.mp4?PRIVATE_signed', {})) as lookup:
            intake.round(app)
            intake.round(app)
            app.init_plugin({'enabled': True})
            intake.round(app)
            assert lookup.call_count == 1
        row, = intake.held(app)
        assert row['reason'] == '网盘已屏蔽此文件' and row['status'] == 'blocked'
        assert 'PRIVATE_signed' not in str(row)
        assert SRC in cloud.files and not cloud.moves and not cloud.requests
        assert not intake.correct(app, row['item_id'], 91, 'episode', 0, [7], False, actor='one')['ok']
        with closing(app.database()) as db:
            assert not db.execute('SELECT retry FROM control').fetchone()[0]


def test_missing_source_pack_during_settlement_keeps_receipt_and_intake_alive():
    with fixture() as (app, cloud):
        cloud.fail = 'accepted'
        intake.round(app)
        intake.round(app)
        assert cloud.moves == 1 and MID in cloud.files
        del cloud.files[MID]
        other = '/in/other/new.mkv'
        cloud.files[other] = item(other)
        original = cloud.list

        def listing(folder, **options):
            if folder.path == '/in/pack':
                raise plugin.files.CloudError(500)
            return original(folder, **options)

        with patch.object(cloud, 'list', listing):
            intake.round(app)
        with closing(app.database()) as db:
            assert not db.execute('SELECT retry FROM control').fetchone()[0]
            assert db.execute('SELECT status FROM intake WHERE src=?', (MID,)).fetchone()[0] == 'uncertain'
            assert db.execute('SELECT status FROM intake WHERE src=?', (other,)).fetchone()[0] == 'waiting'
            assert cloud.moves == 1 and not db.execute('SELECT 1 FROM work').fetchone()


def test_intake_correction_single_use_and_disabled():
    with fixture() as (app, cloud):
        cloud.fail = 'hold'
        intake.round(app)
        intake.round(app)
        key = intake.held(app)[0]['item_id']
        app.enabled = False
        assert not intake.correct(app, key, 91, 'episode', 0, [7], False)['ok']
        app.enabled = True
        assert not intake.correct(app, key, 91, 'episode', 0, [7], True, actor='one')['ok']
        args = (app, key, 91, 'episode', 0, [7], False)
        preview = intake.correct(*args, actor='one')
        assert preview['status'] == 'preview' and not cloud.moves and not intake.memories(app)
        assert not intake.correct(*args, confirm=preview['preview_id'], actor='two')['ok']
        preview = intake.correct(*args, actor='one')
        assert intake.correct(*args, confirm=preview['preview_id'], actor='one')['ok']
        assert not intake.correct(*args, confirm=preview['preview_id'], actor='one')['ok']
        assert cloud.moves == 1 and not intake.held(app)
        assert not intake.memories(app)


def test_facts_preserve_original_ids_and_page_failure():
    client = Mock()
    client.search.page = 1
    client.search.total_pages = 1
    client.search.total_results = 1
    client.search.multi.return_value = [{'media_type': 'tv', 'id': 91, 'name': 'Demo'}]
    client.tv.details.return_value = dict(id=91, name='Demo', original_name='Original', first_air_date='2024-01-01',
        translations={'translations': [{'data': {'name': '译名'}}, {'data': {'name': ''}}]},
        origin_country=['JP'], genres=[{'id': 16}], alternative_titles={'results': [{'title': 'Demo One'}, {'title': '译名'}, {'title': 'Demo'}]},
        seasons=[dict(season_number=0, episode_count=2)])
    client.season_obj.details.return_value = dict(season_number=0, episodes=[
        dict(id=701, season_number=0, episode_number=7, name="Special", air_date="2024-01-03"),
        dict(id=702, season_number=0, episode_number=8)])
    client.tv.episode_groups.return_value = [{'id': 'group1'}]
    client.tv.group_episodes.return_value = [dict(order=2, episodes=[dict(id=701, order=0), dict(id=702, order=0)])]
    files = [File('Demo OVA 01.mkv', 2, '1'), File('Demo OVA 02.mkv', 2, '1')]
    with patch.object(facts, 'TmdbApi', return_value=client), patch.object(facts, 'MediaChain') as chain:
        chain.return_value.recognize_media.return_value = SimpleNamespace(
            media_source='themoviedb', media_id='91', tmdb_id=None, title='Demo', year='2024', type=SimpleNamespace(name='TV'))
        result = facts.gather(files)
        assert result[files[0].path]['mp']['media_id'] == 91
        row = result[files[0].path]['candidates'][0]
        assert row['names'] == ['Demo', 'Original', '译名'] and row['aliases'] == ['Demo One']
        assert row['seasons']['0'] == {'7': 701, '8': 702}
        assert row['episode_details']['0']['7'] == dict(title='Special', date='2024-01-03')
        assert row['groups']['group1']['2']['1'] == [701, 702]
        assert client.tv.details.call_count == client.season_obj.details.call_count == 1
        client.search.total_pages = 2
        client.search.total_results = 3
        client.search.multi.side_effect = [[{'media_type': 'tv', 'id': 91}], []]
        assert facts.gather([File('Another OVA 01.mkv', 1, '1')])['Another OVA 01.mkv']['error']


def test_facts_season_names_reuse_current_and_english_without_extra_requests():
    from unittest.mock import call

    api = Mock()
    summaries = [dict(season_number=1, episode_count=1), dict(season_number=2, episode_count=1, name='第二季'),
                 dict(season_number=3, episode_count=1, name='远行篇'), dict(season_number=4, episode_count=1)]
    rows = {n: dict(season_number=n, episodes=[dict(season_number=n, episode_number=2, id=n*100+2)])
            for n in range(1, 5)}
    rows[3].update(name='远行篇', translations={'translations': [
        dict(iso_639_1='en', data={'name': ''}), dict(iso_639_1='fr', data={'name': 'Autre'})]})
    rows[4].update(name='第 3 季', translations={'translations': [
        dict(iso_639_1='en', data={'name': 'Season 3'}), dict(iso_639_1='en', data={'name': 'Season 3'})]})
    api.season_obj.details.side_effect = lambda tv_id, season_num: rows[season_num]
    candidate = facts._complete(api, 'episode', 91, lambda *_: (dict(kind='episode'), summaries))
    assert candidate['season_names'] == {'2': '第二季', '3': '远行篇', '4': ['第 3 季', 'Season 3']}
    assert candidate['seasons']['3']['2'] == 302 and candidate['seasons']['4']['2'] == 402
    assert api.mock_calls == [call.season_obj.details(tv_id=91, season_num=n) for n in range(1, 5)]


def test_intake_late_version_needs_separate_confirmation():
    for accept in (False, True):
        with fixture() as (app, cloud):
            previous = DST.replace('.mkv', ' - BD.mkv')
            cloud.files[previous] = item(previous)
            intake.round(app)
            intake.round(app)
            held, = intake.held(app)
            assert held['late_version'] and held['reason'] == '这一集已经有了，另一个版本等你决定'
            assert 'S00E07' in held['evidence'] and '701' in held['evidence']
            assert not held['rememberable'] and 'step_id' not in held
            assert not cloud.moves and not app.jelly.called
            args = (app, held['item_id'], 91, 'episode', 0, [7], False)
            assert not intake.correct(*args, actor='one')['ok']
            if not accept:
                args = (app, held['item_id'], 0, 'ignore', None, [], False)
            reply = intake.correct(*args, actor='one', accept_version=accept)
            assert reply['status'] == 'preview'
            assert intake.correct(*args, actor='one', accept_version=accept, confirm=reply['preview_id'])['ok']
            assert cloud.moves == int(accept) and previous in cloud.files
            assert not app.jelly.called


def test_intake_existing_movie_and_same_batch_versions():
    existing = Path('/lib/Movies/Demo (2024) [tmdbid=91]/Demo - Other.mkv')
    with fixture() as (app, cloud), closing(app.database()) as db:
        cloud.files[str(existing)] = item(str(existing))
        movie = dict(action='movie', root='movie', dest=str(existing.parent.name)+'/Another.mkv',
                     media_id=91, episodes=[], season=None)
        assert intake._versions(app, db, cloud, movie, set()) == [existing.name]
        assert not intake._versions(app, db, cloud, movie, {str(existing)})
        episode = dict(action='episode', root='anime', dest=REL.replace('.mkv', ' - WEB.mkv'), media_id=91, episodes=[7], season=0)
        assert not intake._versions(app, db, cloud, episode, set())
        cloud.files[DST] = item(DST)
        assert not intake._versions(app, db, cloud, episode, {DST})
        assert intake._versions(app, db, cloud, episode, set()) == [Path(DST).name]


def test_intake_host_anime_template_only_for_matching_request():
    from app.modules.filemanager import transhandler
    from app.sdk.media import MediaInfo, MetaInfoPath
    from app.schemas.types import MediaSource, MediaType, ChainEventType
    from app.plugins.pilipala import rules

    with fixture() as (app, cloud), patch.object(intake, '_rules', return_value=rules):
        source = cloud.files[SRC]

        def event(kind, data):
            message = SimpleNamespace(event_data=data)
            if kind == ChainEventType.TransferRename:
                app.rename(message)
            return message

        def render(mid, root):
            meta = MetaInfoPath(Path(source.path), force_video=True)
            media = MediaInfo(title='Demo', type=MediaType.TV, media_source=MediaSource.TMDB, media_id=mid)
            return transhandler.TransHandler.get_rename_path('stock.mkv', dict(__meta__=meta, __mediainfo__=media),
                                                              root, source.path, source)

        rendered = []

        def manual(body):
            nonlocal source
            source = FileItem.model_validate(body['fileitem'])
            rendered.append(render('91', app.anime))
            assert render('92', app.anime) == app.anime/'stock.mkv'
            assert render('91', app.shows) == app.shows/'stock.mkv'
            return cloud.manual(body)

        with patch.object(transhandler.eventmanager, 'send_event', event), patch.object(intake, '_manual', manual):
            assert render('91', app.anime) == app.anime/'stock.mkv'
            intake.round(app)
            intake.round(app)
            assert rendered == [Path(DST)] * 3, (rendered, intake.held(app))
            assert cloud.moves == 1
            assert render('91', app.anime) == app.anime/'stock.mkv'


def test_intake_version_catalog_includes_existing_movie_under_old_name():
    with fixture() as (app, cloud), closing(app.database()) as db:
        previous = '/lib/Movies/Other (2024) [tmdbid=91]/Other.mkv'
        cloud.files[previous] = item(previous)
        movie = dict(kind='movie', media_id=91, title='Demo', year=2024)
        episode = dict(SHOW)
        intake._existing(app, db, cloud, {'f': dict(candidates=[movie, episode])})
        assert movie['existing_dir'] == Path(previous).parent.name and 'existing_dir' not in episode


def test_intake_missing_metadata_waits_and_can_recover():
    with fixture() as (app, cloud):
        intake.round(app)
        def failed(files):
            return {f.path: dict(candidates=[], error='资料缺页', retry=1800) for f in files}
        with patch.object(facts, 'gather', failed):
            intake.round(app)
        retry, = intake.held(app)
        assert retry['reason'] == '资料缺页' and retry['status'] == 'retry' and not cloud.moves
        with closing(app.database()) as db:
            db.execute('UPDATE control SET retry=0')
        assert not intake.correct(app, retry['item_id'], 0, 'ignore', None, [], False, actor='one')['ok']
        intake.round(app)
        assert cloud.moves == 1 and not intake.held(app)


def test_intake_release_hash_only_in_inbox():
    with fixture() as (app, cloud):
        path = '/in/pack/Demo #15.mkv'
        cloud.files[path] = item(path)
        other = '/in/pack/Demo#unsafe.mkv'
        cloud.files[other] = item(other)
        package = intake._snapshot(app, cloud)['pack']
        assert Path(path) in package and Path(other) not in package
        assert not plugin.valid(Path('/lib/Anime/Demo #15.mkv'))


def test_intake_roots_and_unregistered_anime():
    with fixture() as (app, cloud), closing(app.database()) as db:
        assert app.roots == (app.movies, app.shows, app.anime)
        assert app.local(Path(DST)) == plugin.LIBRARY/'Anime'/Path(REL).with_suffix('.strm')
        cloud.files[DST] = item(DST)
        app.cache, app.cloud = {}, cloud
        with patch.object(facts, 'by_id', return_value=None):
            app.scan(db)
            assert not db.execute("SELECT path FROM work").fetchone()
            assert [r['path'] for r in intake.held(app)] == [DST]
        for bad in ('/lib/Series', '/lib/Series/Anime', '/in/Anime', '/lib/../Anime', 'Anime'):
            plugin.CONFIG.write_text(json.dumps(dict(app.cfg, anime=bad)))
            try:
                app.init_plugin({'enabled': True})
                raise AssertionError(bad)
            except ValueError:
                assert not app.enabled


def test_intake_version_arriving_during_host_preview_stops_submission():
    with fixture() as (app, cloud):
        previous = DST.replace('.mkv', ' - BD.mkv')
        def changed(body):
            reply = cloud.manual(body)
            if body['preview']:
                cloud.files[previous] = item(previous)
            return reply
        with patch.object(intake, '_manual', changed):
            intake.round(app)
            intake.round(app)
        assert not cloud.moves and cloud.requests == [True] and intake.held(app)


def test_intake_accepted_requires_a_matching_event_and_real_landing():
    with fixture() as (app, cloud), closing(app.database()) as db:
        cloud.fail = 'accepted'
        intake.round(app)
        intake.round(app)
        confirmed_src = cloud.files.pop(MID)
        cloud.files[DST] = item(DST, stamp=99)
        intake.round(app)
        assert not intake.publication(db, DST)
        assert not intake.receipt(db, item(MID, stamp=17), item(DST))
        intake.round(app)
        assert not intake.publication(db, DST)
        assert not intake.receipt(db, confirmed_src, item(DST))
        intake.round(app)
        assert intake.publication(db, DST)['episodes'] == [7] and cloud.moves == 1


def test_intake_same_round_two_editions_not_late():
    from app.plugins.pilipala import rules
    with fixture() as (app, cloud), patch.object(intake, '_rules', return_value=rules):
        cloud.files.clear()
        expected = {}
        for tag in ('BD 1080p', 'WEB 2160p'):
            name = SRC.replace('.mkv', ' '+tag+'.mkv')
            cloud.files[name] = item(name)
            expected[name] = DST.replace('.mkv', ' - '+tag+'.mkv')
        def manual(body):
            source = body['fileitem']['path']
            target = expected[cloud.renamed.get(source, source)]
            reply = dict(source=source, source_storage='remote', target=target, success=True,
                         season=0, episode=7, type='电视剧')
            if not body['preview']:
                del cloud.files[source]
                cloud.files[target] = item(target)
                reply['state'] = 'completed'
            return dict(success=True, data=dict(items=[reply]))
        with patch.object(intake, '_manual', manual):
            intake.round(app)
            intake.round(app)
        assert set(cloud.files) == set(expected.values()), intake.held(app)


def test_intake_package_change_and_extra_preview_row_stop_submit():
    for mode in ('package', 'rows', 'other_source'):
        with fixture() as (app, cloud):
            def preview(body):
                reply = cloud.manual(body)
                if body['preview']:
                    rows = reply['data']['items']
                    if mode == 'package':
                        name = '/in/pack/another/Demo.part'
                        cloud.files[name] = item(name)
                    elif mode == 'rows':
                        rows.append(dict(rows[0]))
                    else:
                        rows[0]['source_item'] = item(SRC, stamp=19).model_dump(mode='json')
                return reply
            with patch.object(intake, '_manual', preview):
                intake.round(app)
                intake.round(app)
            assert not cloud.moves and intake.held(app), mode


def test_intake_conflicting_status_beats_racing_success_event():
    for mode in ('target', 'failed'):
        with fixture() as (app, cloud), closing(app.database()) as db:
            def conflicting(body):
                reply = cloud.manual(body)
                if not body['preview']:
                    intake.receipt(db, item(MID, stamp=99), item(DST))
                    row = reply['data']['items'][0]
                    if mode == 'target':
                        row['target'] = DST+'.wrong'
                    else:
                        row.update(success=False, state='failed')
                        reply['success'] = False
                return reply
            with patch.object(intake, '_manual', conflicting):
                intake.round(app)
                intake.round(app)
                intake.round(app)
            assert cloud.moves == 1 and not intake.publication(db, DST), mode
            assert intake.held(app)[0]['status'] == 'uncertain'


def test_intake_host_recognition_required_for_ordinary_library():
    from app.plugins.pilipala import rules
    with fixture() as (app, cloud), patch.object(intake, '_rules', return_value=rules):
        def unrecognized(files):
            return {f.path: {'candidates': [dict(SHOW, genre_ids=[18])]} for f in files}
        with patch.object(facts, 'gather', unrecognized), patch.object(intake, '_manual') as manual:
            intake.round(app)
            intake.round(app)
            assert not manual.called and intake.held(app)


def test_intake_api_posts_to_loopback_without_following_redirects():
    connection = MagicMock()
    response = connection.getresponse.return_value.__enter__.return_value
    response.status = 302
    config = SimpleNamespace(API_V1_STR='/api/v1', API_TOKEN='synthetic', PORT=3001)
    with patch.object(intake, 'settings', config), patch.object(intake, 'HTTPConnection', return_value=connection) as http:
        try:
            intake._manual({'preview': True})
            raise AssertionError
        except ConnectionError:
            pass
        http.assert_called_once_with('127.0.0.1', 3001, timeout=120)
        connection.request.assert_called_once_with('POST', '/api/v1/transfer/manual', b'{"preview":true}',
            {'X-API-KEY': 'synthetic', 'Content-Type': 'application/json'})
        connection.close.assert_called_once()


def test_intake_movie_and_ordinary_show_preserve_stock_names():
    from app.plugins.pilipala import rules
    for movie in (True, False):
        with fixture() as (app, cloud), patch.object(intake, '_rules', return_value=rules):
            kind = 'movie' if movie else 'episode'
            title = 'Demo (2024)' if movie else 'Demo S01E01'
            source = '/in/'+title+'.mkv'
            root = app.movies if movie else app.shows
            folder = root/'Demo (2024) [tmdbid=91]'
            parent = folder if movie else folder/'Season 1'
            dest = str(parent/('Demo - '+Path(source).name))
            cloud.files = {source: item(source)}

            def gather(files):
                candidate = dict(SHOW, kind=kind, genre_ids=[18])
                return {f.path: dict(candidates=[candidate], mp=dict(kind=kind, media_id=91, season=1,
                                                                       episodes=[1])) for f in files}

            def manual(body):
                request = ManualTransferItem.model_validate(body)
                current = request.fileitem.path
                assert request.target_path == str(root) and cloud.renamed.get(current, current) == source
                assert request.type_name == ('电影' if movie else '电视剧')
                reply = dict(source=current, source_storage='remote', source_item=body['fileitem'], target=dest,
                             type=request.type_name, title='Demo (2024)', success=True)
                if movie:
                    assert 'season' not in body and 'episode_detail' not in body
                else:
                    assert request.season == 1 and request.episode_detail == '1'
                    reply.update(season=1, episode=1)
                if not request.preview:
                    del cloud.files[current]
                    cloud.files[dest] = item(dest)
                    reply['state'] = 'completed'
                return dict(success=True, data=dict(items=[reply]))

            with patch.object(facts, 'gather', gather), patch.object(intake, '_manual', manual):
                intake.round(app)
                intake.round(app)
            assert list(cloud.files) == [dest], intake.held(app)


def test_intake_alert_rolls_back_with_review_and_reuses_opaque_id():
    with fixture() as (app, cloud), closing(app.database()) as db:
        intake.round(app)
        key, = db.execute("SELECT id FROM intake WHERE status='waiting'").fetchone()
        record = intake.alert.hold

        def interrupted(writer, ref):
            record(writer, ref)
            raise InterruptedError

        with patch.object(intake.alert, 'hold', interrupted):
            try:
                intake._hold(db, key, '待核')
            except InterruptedError:
                pass
            else:
                raise AssertionError('missing alert')
        assert not db.in_transaction
        assert db.execute('SELECT status FROM intake').fetchone()[0] == 'waiting'
        assert not db.execute('SELECT ref FROM transfer_alert').fetchone()
        intake._hold(db, key, '待核')
        intake._hold(db, key, '重新核对')
        assert [r[0] for r in db.execute('SELECT ref FROM transfer_alert')] == [key]
        assert intake.held(app)[0]['item_id'] == key


def test_intake_alert_is_not_visible_ahead_of_the_review():
    for mode, status in (('hold', 'hold'), ('accepted', 'uncertain'), ('preview', 'hold')):
        with fixture() as (app, cloud), closing(app.database()) as reader:
            cloud.fail = mode
            intake.round(app)
            key, = reader.execute('SELECT id FROM intake').fetchone()
            if mode == 'preview':
                reader.execute("UPDATE intake SET status='preview',actor='admin'")
            seen = []
            record = intake.alert.hold

            def observe(writer, ref):
                record(writer, ref)
                seen.append((writer.in_transaction, ref, reader.execute('SELECT status FROM intake').fetchone()[0],
                             reader.execute('SELECT count(*) FROM transfer_alert').fetchone()[0]))

            with patch.object(intake.alert, 'hold', observe):
                intake.round(app)
            before = {'preview': 'preview', 'accepted': 'moving'}.get(mode, 'waiting')
            assert seen == [(True, key, before, 0)], (mode, seen)
            assert reader.execute('SELECT status FROM intake').fetchone()[0] == status
            assert reader.execute('SELECT ref FROM transfer_alert').fetchone()[0] == key


def test_intake_review_quotes_release_marks_without_selecting_a_group():
    from app.plugins.pilipala import page

    gather_records = facts.gather
    with fixture() as (app, cloud):
        src = '/in/pack/[Example] Demo OVA 01 #15.mkv'
        cloud.files = {src: item(src)}
        cloud.fail = 'hold'
        meta = SimpleNamespace(name='Demo', year=2024, type=None, begin_season=1, media_id=None,
                               episode_list=[1], resource_team='Example')
        host = Mock()
        host.search.page = host.search.total_pages = 1
        host.search.total_results = 0
        host.search.multi.return_value = []
        with patch.object(facts, 'MetaInfoPath', return_value=meta), patch.object(facts, 'TmdbApi', return_value=host), \
                patch.object(facts, 'MediaChain') as chain, patch.object(facts, 'gather', gather_records):
            chain.return_value.recognize_media.return_value = None
            intake.round(app)
            intake.round(app)
        held, = intake.held(app)
        assert 'Example' in held['group'] and not held.get('number')
        assert not held.get('evidence') and 'step_id' not in held
        assert 'Example' in page._item(app, held)['group']
        with closing(app.database()) as db:
            evidence = json.loads(db.execute('SELECT evidence FROM intake').fetchone()[0])
            assert 'group' not in evidence  # A release team is not a TMDB episode group.
        assert not cloud.moves and host.search.multi.call_count == 1


def test_intake_ignored_sibling_only_leaves_logical_collision_while_unchanged():
    from app.plugins.pilipala import rules
    with fixture() as (app, cloud), patch.object(intake, '_rules', return_value=rules):
        other = SRC.replace('.mkv', '.mp4')
        cloud.files[other] = item(other)
        intake.round(app)
        intake.round(app)
        rows = {Path(r['path']).suffix: r['item_id'] for r in intake.held(app)}
        assert set(rows) == {'.mkv', '.mp4'} and not cloud.requests
        args = (app, rows['.mp4'], 0, 'ignore', None, [], False)
        reply = intake.correct(*args, actor='admin')
        assert reply['ok'] and intake.correct(*args, actor='admin', confirm=reply['preview_id'])['ok']
        selection = (app, rows['.mkv'], 91, 'episode', 0, [7], False)
        preview = intake.correct(*selection, actor='admin')
        assert preview['ok'] and cloud.requests == [True] and other in cloud.files, preview
        cloud.files[other].modify_time += 1
        assert not intake.correct(*selection, actor='admin', confirm=preview['preview_id'])['ok']
        assert not intake.correct(*selection, actor='admin')['ok'] and not cloud.moves


def test_intake_retry_notice_after_day_then_separate_review():
    with fixture() as (app, cloud), closing(app.database()) as db, patch.object(intake, 'time') as clock:
        clock.return_value = 100
        intake.round(app)
        def incomplete(files):
            return {f.path: dict(candidates=[], error='资料缺页', retry=1800) for f in files}
        with patch.object(facts, 'gather', incomplete):
            for elapsed in (0, 86399, 88200, 93000):
                clock.return_value = 400 + elapsed
                intake.round(app)
                retry, = intake.held(app)
                assert retry['status'] == 'retry'
                assert db.execute('SELECT count(*) FROM transfer_alert').fetchone()[0] == int(elapsed > 86400)
        cloud.fail = 'hold'
        clock.return_value += 1900
        intake.round(app)
        held, = intake.held(app)
        assert held['status'] == 'hold' and held['item_id'] == retry['item_id']
        assert db.execute('SELECT count(*) FROM transfer_alert').fetchone()[0] == 2


def test_intake_restart_unsubmitted_automatic_preview_only():
    with fixture() as (app, cloud), closing(app.database()) as db:
        intake.round(app)
        db.execute("UPDATE intake SET status='preview',slot='temporary'")
        intake.round(app)
        assert cloud.moves == 1 and cloud.requests == [True, True, False]
        assert not intake.held(app) and not db.execute('SELECT * FROM transfer_alert').fetchone()


def test_intake_many_names_are_selectable_but_missing_data_is_not():
    with fixture() as (app, cloud):
        def broad(files):
            return {f.path: dict(candidates=[dict(SHOW)], error='同名作品太多，请在文件夹名里写上年份') for f in files}
        with patch.object(facts, 'gather', broad):
            intake.round(app)
            intake.round(app)
            held, = intake.held(app)
            selection = (app, held['item_id'], 91, 'episode', 0, [7], False)
            preview = intake.correct(*selection, actor='admin')
            assert preview['ok'] and cloud.requests == [True] and not cloud.moves


def test_facts_filter_before_seasons_and_handle_year_search():
    from datetime import date
    host = Mock()
    query = host.search
    query.page = query.total_pages = 1
    query.total_results = 12
    query.multi.return_value = [dict(media_type='tv', id=i) for i in range(1, 13)]

    def title(mid, **kwargs):
        alias = 'Demo' if mid == 10 else 'Other'
        translated = 'Demo' if mid == 11 else 'Name'
        return dict(id=mid, name='Show'+str(mid), translations={'translations': [{'data': {'name': translated}}]},
                    first_air_date='2024-01-01', genres=[{'id': 16}],
                    alternative_titles={'results': [dict(title=alias)]}, seasons=[dict(season_number=1, episode_count=1)])
    host.tv.details.side_effect = title
    def season(tv_id, season_num):
        return dict(season_number=1, episodes=[dict(episode_number=1, id=tv_id*100, season_number=1)])
    host.season_obj.details.side_effect = season
    meta = SimpleNamespace(name='Demo', year=2024, type=None, begin_season=1, media_id=None, episode_list=[1])
    picked = SimpleNamespace(media_source='themoviedb', media_id='91', tmdb_id=None, title='Demo', year='2024',
                             type=SimpleNamespace(name='TV'))
    inputs = [File('Demo.2024.S01E01.mkv', 2, '1'), File('Demo.2024.S01E02.mkv', 2, '1')]
    with patch.object(facts, 'TmdbApi', return_value=host), patch.object(facts, 'MediaChain') as chain, \
            patch.object(facts, 'MetaInfoPath', return_value=meta):
        chain.return_value.recognize_media.return_value = picked
        found = facts.gather(inputs)
        entry = found[inputs[0].path]
        assert {c['media_id'] for c in entry['candidates']} == {10, 11, 91}, entry
        date.fromisoformat(entry['today'])
        assert host.tv.details.call_count == 13 and host.season_obj.details.call_count == 3
        query.total_pages, query.total_results = 7, 138
        no_year = File('Demo.S01E01.mkv', 2, '1')
        entry = facts.gather([no_year])[no_year.path]
        assert not entry.get('retry') and '同名作品太多' in entry['error']
        assert [c['media_id'] for c in entry['candidates']] == [91]
        query.movies.assert_not_called()

        def many(**kwargs):
            query.total_pages, query.total_results = 7, 138
            return [dict(media_type='tv', id=1)]
        def empty(**kwargs):
            query.total_pages, query.total_results = 0, 0
            return []
        query.multi.side_effect = many
        query.movies.side_effect = query.tv_shows.side_effect = empty
        entry = facts.gather(inputs)[inputs[0].path]
        assert not entry.get('error') and entry['require_mp'] and [c['media_id'] for c in entry['candidates']] == [91]
        assert str(query.movies.call_args.kwargs['year']) == str(query.tv_shows.call_args.kwargs['release_year']) == '2024'
        query.movies.assert_called_once()
        query.tv_shows.assert_called_once()
        chain.return_value.recognize_media.return_value = None
        assert facts.gather(inputs)[inputs[0].path]['error']


def _stock_release(series):
    """Use the current source name at every render, including after the cloud rename."""
    from app.modules.filemanager import transhandler
    from app.sdk.media import MediaInfo, MetaInfoPath
    from app.schemas.types import MediaSource, MediaType, ChainEventType
    from app.plugins.pilipala import rules

    with fixture() as (app, cloud), patch.object(intake, '_rules', return_value=rules):
        root, kind = (app.shows, 'episode') if series else (app.movies, 'movie')
        src = Path('/in/pack') / ('Demo.S01E01.mkv' if series else 'Demo.2024.mkv')
        folder = 'Demo (2024)/' + ('Season 1/' if series else '')
        dst = root / folder / ('Demo - ' + src.name)
        middle = src.with_name(dst.name)
        cloud.files = {str(src): item(str(src))}
        calls = []

        def gather(files):
            mp = dict(kind=kind, media_id=91)
            if series:
                mp.update(season=1, episodes=[1])
            return {f.path: dict(candidates=[dict(SHOW, kind=kind, genre_ids=[18])], mp=mp) for f in files}

        def event(name, data):
            message = SimpleNamespace(event_data=data)
            if name == ChainEventType.TransferRename:
                app.rename(message)
            return message

        def manual(body):
            request = ManualTransferItem.model_validate(body)
            file = request.fileitem
            meta = MetaInfoPath(Path(file.path), force_video=True)
            media = MediaInfo(title='Demo', type=MediaType.TV if series else MediaType.MOVIE,
                              media_source=MediaSource.TMDB, media_id='91')
            context = dict(__meta__=meta, __mediainfo__=media, title='Demo', original_name=file.name)
            template = folder + '{{title}} - {{original_name}}'
            target = transhandler.TransHandler.get_rename_path(template, context, root, file.path, file)
            calls.append((file.path, request.preview, str(target)))
            result = dict(source=file.path, source_storage='remote', source_item=body['fileitem'],
                          target=str(target), media_id='91', type=media.type.value, title='Demo (2024)', success=True)
            if series:
                result.update(season=1, episode=1)
            if not request.preview:
                assert target == dst and file.path == str(middle)
                assert file.name == dst.name and file.modify_time == 99
                cloud.moves += 1
                cloud.files.pop(file.path)
                cloud.files[str(target)] = item(str(target), stamp=99)
                result['state'] = 'completed'
            return dict(success=True, data=dict(items=[result]))

        with patch.object(transhandler.eventmanager, 'send_event', event), patch.object(facts, 'gather', gather), \
             patch.object(intake, '_manual', manual):
            intake.round(app)
            intake.round(app)
        assert calls == [(str(src), True, str(dst))] * 2 + [
            (str(middle), True, str(dst)), (str(middle), False, str(dst))], (calls, intake.held(app))
        assert list(cloud.files) == [str(dst)] and cloud.moves == 1 and not intake.held(app)
        with closing(app.database()) as db:
            assert tuple(db.execute("SELECT original_src,src,dest,status FROM intake").fetchone()) == (
                str(src), str(middle), str(dst), 'done')
            assert tuple(db.execute('SELECT path,src FROM work').fetchone()) == (str(dst), str(middle))
            assert intake.publication(db, dst)['episode_ids'] == ([101] if series else [])


def test_intake_movie_site_template_on_renamed_source():
    _stock_release(False)


def test_intake_series_site_template_on_renamed_source():
    _stock_release(True)


def test_intake_reuse_requires_the_same_version_root_and_identity():
    from app.sdk.media import MediaInfo, MetaInfoPath
    from app.schemas.types import MediaSource, MediaType

    with fixture() as (app, cloud), closing(app.database()) as db:
        src = '/in/Demo - Demo.S01E01.mkv'
        source = item(src)
        relative = 'Demo (2024)/Season 1/' + source.name
        plan = dict(root='series', action='episode', media_id=91, season=1, episodes=[1], dest=relative)
        db.execute("""INSERT INTO intake(id,storage,src,stamp,status,plan)
                      VALUES('test','remote',?,?,'preview',?)""", (src, intake._stamp(source), json.dumps(plan)))

        def probe(root=app.shows, mid='91', kind=MediaType.TV, path=src, file=source):
            media = MediaInfo(title='Demo', type=kind, media_source=MediaSource.TMDB, media_id=mid)
            meta = MetaInfoPath(Path(path), force_video=True)
            data = SimpleNamespace(source_item=file, source_path=file.path, path=root, updated=False,
                                   rename_dict=dict(__meta__=meta, __mediainfo__=media))
            intake.rename(app, data)
            return data.updated_str if data.updated else None

        assert probe() is None
        db.execute("UPDATE intake SET original_src='/in/Demo.S01E01.mkv'")
        assert probe() == relative
        assert probe(root=app.anime) is None and probe(root=app.movies) is None
        assert probe(mid='92') is None and probe(kind=MediaType.MOVIE) is None
        assert probe(path=src.replace('E01', 'E02')) is None
        assert probe(path=src.replace('S01', 'S02')) is None
        assert probe(file=item(src, stamp=54)) is None
        db.execute("UPDATE intake SET status='hold'")
        assert probe() is None


def test_intake_site_template_adopted_only_after_validated_double_preview():
    from app.plugins.pilipala import rules
    for fail in (None, 'title', 'media_id', 'root', 'level', 'extension', 'file_number', 'season',
                 'changed', 'traversal', 'registered', 'wrong_tag', 'two_numbers'):
        with fixture() as (app, cloud), patch.object(intake, '_rules', return_value=rules):
            source = '/in/Demo.S01E01.mkv'
            target = '/lib/Series/Demo (2024)/Season 1/Demo - S01E01 - Pilot.mkv'
            cloud.files = {source: item(source)}
            if fail == 'registered':
                old = '/lib/Series/Demo original [tmdbid=91]/Season 1/Demo S01E02.mkv'
                cloud.files[old] = item(old)

            def gather(files):
                return {f.path: dict(candidates=[dict(SHOW, genre_ids=[18])], mp=dict(kind='episode', media_id=91, season=1, episodes=[1]))
                        for f in files}

            def manual(body):
                cloud.requests.append(body['preview'])
                destination = {
                    'root': target.replace('/Series/', '/Movies/'), 'level': target.replace('/Season 1/', '/'),
                    'extension': target.replace('.mkv', '.mp4'), 'file_number': target.replace('E01', 'E02'),
                    'two_numbers': target.replace('Pilot', 'S01E02'), 'traversal': target.replace('/Season 1/', '/../'),
                    'wrong_tag': target.replace(' (2024)', ' [tmdbid=92]'),
                }.get(fail, target)
                if fail == 'changed' and len(cloud.requests) > 1:
                    destination = target.replace('Pilot', 'Changed')
                current = body['fileitem']['path']
                reply = dict(source=current, source_storage='remote', source_item=body['fileitem'], target=destination,
                             type='电视剧', title='Other (2024)' if fail == 'title' else 'Demo (2024)',
                             season=2 if fail == 'season' else 1, episode=1, success=True)
                if fail == 'media_id':
                    reply['media_id'] = '99'
                if not body['preview']:
                    cloud.moves += 1
                    del cloud.files[current]
                    cloud.files[destination] = item(destination)
                    reply['state'] = 'completed'
                return dict(success=True, data=dict(items=[reply]))
            with patch.object(facts, 'gather', gather), patch.object(intake, '_manual', manual):
                intake.round(app)
                intake.round(app)
            if fail:
                assert not cloud.moves and intake.held(app) and source in cloud.files, fail
            else:
                assert cloud.requests == [True, True, True, False] and target in cloud.files, intake.held(app)
                with closing(app.database()) as db:
                    assert intake.publication(db, target)['episode_ids'] == [101]


def test_intake_movie_site_template_and_late_version_reason():
    from app.plugins.pilipala import rules
    with fixture() as (app, cloud), patch.object(intake, '_rules', return_value=rules):
        source = '/in/Demo (2024).mkv'
        target = '/lib/Movies/Demo (2024)/Movie Custom.mkv'
        cloud.files = {source: item(source)}

        def gather(files):
            return {f.path: dict(candidates=[dict(SHOW, kind='movie')], mp=dict(kind='movie', media_id=91),
                                 error=facts.TOO_MANY) for f in files}

        def manual(body):
            cloud.requests.append(body['preview'])
            return dict(success=True, data=dict(items=[dict(source=source, source_storage='remote', target=target,
                        type='电影', title='Demo (2024)', success=True)]))

        with patch.object(facts, 'gather', gather), patch.object(intake, '_manual', manual):
            intake.round(app)
            intake.round(app)
            held, = intake.held(app)
            args = (app, held['item_id'], 91, 'movie', None, [], False)
            preview = intake.correct(*args, actor='admin')
            assert preview['dest'] == 'Demo (2024)/Movie Custom.mkv', preview
            assert cloud.requests == [True, True]
            previous = target.replace('Custom', 'Previous')
            cloud.files[previous] = item(previous)
            assert not intake.correct(*args, actor='admin', confirm=preview['preview_id'])['ok']
            assert intake.held(app)[0]['reason'] == '这部电影已经有了，另一个版本等你决定'
            assert all(cloud.requests) and not cloud.moves


def test_intake_same_destination_explains_which_copy_stays():
    with fixture() as (app, cloud), closing(app.database()) as db:
        db.execute("INSERT INTO work(path,size,due,warm) VALUES(?,125,0,0)", (DST,))
        intake.round(app)
        intake.round(app)
        held, = intake.held(app)
        assert held['reason'] == '同名的一份已经收下，这一份等你决定' and not cloud.moves


@contextmanager
def season_batch(count=12, loose=False):
    from app.plugins.pilipala import rules

    with fixture() as (app, cloud), patch.object(intake, '_rules', return_value=rules):
        base = '/in/' if loose else '/in/Pack/'
        cloud.name = lambda n: base+'[Example] Demo S2 - '+str(n)+' [WEB].mkv'
        cloud.files = {cloud.name(n): item(cloud.name(n)) for n in range(25, 25+count)}
        ids = {str(n): 200+n for n in range(1, 13)}
        dates = {str(n): {'date': '2026-09-01'} for n in range(1, 13)}
        cloud.series = dict(SHOW, seasons={'1': {'1': 101}, '2': ids}, episode_details={'2': dates})
        cloud.commits = []

        def gather(files):
            return {f.path: {'candidates': [dict(cloud.series)], 'today': '2026-12-29'} for f in files}

        def manual(body):
            src = body['fileitem']['path']
            with closing(app.database()) as reader:
                target = reader.execute('SELECT dest FROM intake WHERE src=? AND slot IS NOT NULL', (src,)).fetchone()[0]
            episode = int(body['episode_detail'])
            assert body['season'] == 2 and f'S02E{episode:02d}' in target
            reply = dict(source=src, source_storage='remote', target=target, type='电视剧', success=True,
                         season=2, episode=episode)
            cloud.requests.append((src, body['preview']))
            if not body['preview']:
                cloud.commits.append(episode)
                if cloud.fail == 'accepted' and episode == 5:
                    reply['state'] = 'accepted'
                else:
                    assert target not in cloud.files
                    moved = cloud.files.pop(src)
                    cloud.files[target] = moved.model_copy(update=dict(path=target, name=Path(target).name))
                    reply['state'] = 'completed'
            return dict(success=True, data=dict(items=[reply]))

        with patch.object(facts, 'gather', gather), patch.object(intake, '_manual', manual):
            intake.round(app)
            intake.round(app)
            held = intake.held(app)
            assert len(held) == count and not cloud.requests, held[:1]
            anchor = next(r for r in held if r['path'] == cloud.name(29)[4:])
            from app.plugins.pilipala import page
            assert anchor['number'] == '29' and anchor['rememberable'] and page._item(app, anchor)['rememberable']
            args = (app, anchor['item_id'], 91, 'episode', 2, [5], True)
            yield app, cloud, args


def test_intake_remember_season_rechecks_each_listed_sibling_only_after_first_landing():
    for loose in (False, True):
        with season_batch(loose=loose) as (app, cloud, args):
            preview = intake.correct(*args, actor='admin')
            assert preview['ok'] and not cloud.commits, preview
            rule = preview['memory']
            assert '原号 25 至 36' in rule['scope'] and 'S02E06' in rule['next']
            assert len(rule['affected']) == 11 and all('→' in p and ' - 29 ' not in p for p in rule['affected'])
            assert not intake.memories(app)
            result = intake.correct(*args, actor='admin', confirm=preview['preview_id'])
            assert result['ok'] and cloud.commits[0] == 5 and sorted(cloud.commits) == list(range(1, 13)), result
            assert not intake.held(app)
            memory, = intake.memories(app)
            assert 'Example' in memory['scope'] and '《Demo》' in memory['scope']
            assert memory['scope'].endswith('原号 25 起 → 第 2 季第 1 集起'), memory
            assert all((cloud.name(n), True) in cloud.requests for n in range(25, 37))
            assert not intake.correct(*args, actor='admin', confirm=preview['preview_id'])['ok']
            assert intake.revoke(app, memory['id'], 'admin')['ok'] and not intake.memories(app)
            intake.round(app)
            assert len(cloud.commits) == 12


def test_intake_season_confirmation_rejects_changed_fingerprint_and_unlisted_future_airdate():
    with season_batch() as (app, cloud, args):
        cloud.series['episode_details']['2']['7']['date'] = '2027-06-10'
        preview = intake.correct(*args, actor='admin')
        assert preview['ok'] and len(preview['memory']['affected']) == 10
        cloud.files[cloud.name(30)].modify_time += 1
        assert not intake.correct(*args, actor='admin', confirm=preview['preview_id'])['ok']
        assert not cloud.commits and not intake.memories(app)


def test_intake_remember_season_resumes_after_confirmed_event_not_while_accepted():
    with season_batch(count=7) as (app, cloud, args), closing(app.database()) as db:
        cloud.series['episode_details']['2']['7']['date'] = '2027-06-10'
        preview = intake.correct(*args, actor='admin')
        cloud.fail = 'accepted'
        result = intake.correct(*args, actor='admin', confirm=preview['preview_id'])
        assert result['status'] == 'uncertain' and cloud.commits == [5] and not intake.memories(app)
        cloud.series['episode_details']['2']['7']['date'] = '2026-12-01'
        app.init_plugin({'enabled': True})
        intake.round(app)
        assert cloud.commits == [5]
        dst, = db.execute("SELECT dest FROM intake WHERE status='uncertain'").fetchone()
        src = cloud.files.pop(str(Path(cloud.name(29)).with_name(Path(dst).name)))
        cloud.files[dst] = item(dst)
        intake.receipt(db, src, cloud.files[dst])
        intake.round(app)
        assert sorted(cloud.commits) == [1, 2, 3, 4, 5, 6]
        assert cloud.name(31) in cloud.files and len(intake.held(app)) == 1
        intake.round(app)
        assert len(cloud.commits) == 6 and len(intake.memories(app)) == 1
        cloud.files[cloud.name(32)] = item(cloud.name(32))
        intake.round(app)
        intake.round(app)
        assert cloud.commits[-1] == 8 and cloud.name(31) in cloud.files


def test_intake_rename_refusal_never_moves_a_racing_neighbor():
    with fixture() as (app, cloud):
        cloud.fail = 'race'
        intake.round(app)
        intake.round(app)
        assert not cloud.moves and cloud.requests == [True]
        assert set(cloud.files) == {SRC, MID} and cloud.files[MID].size == 321
        assert intake.held(app)[0]['status'] == 'hold'


def test_intake_relisted_source_and_second_preview_protect_renamed_file():
    for failure in ('size', 'id', 'changed_after', 'repreview'):
        with fixture() as (app, cloud):
            cloud.fail = failure
            if failure == 'id':
                cloud.files[SRC].fileid = 'original'
            intake.round(app)
            intake.round(app)
            assert not cloud.moves and set(cloud.files) == {MID}, failure
            row, = intake.held(app)
            assert row['path'] == MID[4:] and row['original_path'] == SRC[4:], row
            assert not row['rememberable']
            assert all(cloud.requests) and len(cloud.requests) == (1 if failure in ('size', 'id') else 2)


def test_intake_power_loss_before_rename_receipt_reobserves_new_name():
    with fixture() as (app, cloud):
        cloud.fail = 'power'
        intake.round(app)
        try:
            intake.round(app)
        except SystemExit:
            pass
        assert set(cloud.files) == {MID} and not cloud.moves
        app.init_plugin({'enabled': True})
        cloud.fail = None
        intake.round(app)
        assert not cloud.moves
        intake.round(app)
        assert cloud.moves == 1 and DST in cloud.files and len(cloud.renamed) == 1


def test_intake_replaced_during_move_never_publishes():
    with fixture() as (app, cloud), closing(app.database()) as db:
        cloud.fail = 'overwritten'
        intake.round(app)
        intake.round(app)
        intake.round(app)
        assert cloud.moves == 1 and not intake.publication(db, DST) and not app.jelly.called
        assert intake.held(app)[0]['status'] == 'uncertain'


def test_intake_extra_different_object_during_move_stays_unpublished():
    with fixture() as (app, cloud), closing(app.database()) as db:
        intake.round(app)
        intake.round(app)
        db.execute("UPDATE work SET signature='published'")
        app.local(Path(DST)).parent.mkdir(parents=True)
        app.local(Path(DST)).touch()
        cloud.fail = 'extra_replaced'
        cloud.files[EXTRA] = item(EXTRA)
        intake.round(app)
        intake.round(app)
        intake.round(app)
        dest = Path(DST).parents[1]/'featurettes'/Path(EXTRA).name
        assert cloud.moves == 2 and not app.local(dest).exists() and not app.jelly.called
        assert intake.held(app)[0]['status'] == 'uncertain'


def test_intake_subtitle_after_rename_keeps_release_name():
    with fixture() as (app, cloud), closing(app.database()) as db:
        intake.round(app)
        intake.round(app)
        sub = Path(SRC).with_suffix('.ass')
        with patch.object(app, 'entries', return_value={sub: item(str(sub))}), \
             patch.object(plugin, 'list_transfer_history', return_value=SimpleNamespace(total=0, items=[])), \
             patch.object(plugin, 'episode', side_effect=AssertionError('expected exact release')):
            matches = app.assignments(db, db.execute('SELECT * FROM work').fetchall(), False)
        assert matches[Path(DST)][0][0] == sub


def test_intake_regular_number_does_not_make_special_rememberable():
    from app.plugins.pilipala import rules

    with fixture() as (app, cloud), patch.object(intake, '_rules', return_value=rules):
        cloud.files = {'/in/[Example] Demo OVA 01.mkv': item('/in/[Example] Demo OVA 01.mkv')}
        intake.round(app)
        intake.round(app)
        row, = intake.held(app)
        assert row['status'] == 'hold' and row['rememberable'] is False


@contextmanager
def renamed_hold(change, remember=True):
    with season_batch(count=5) as (app, cloud, args):
        args = (*args[:-1], remember)
        preview = intake.correct(*args, actor='admin')
        assert preview['ok']
        manual = intake._manual

        def replace_during_preview(body):
            reply = manual(body)
            src = body['fileitem']['path']
            if body['preview'] and src in cloud.renamed:
                if change == 'size':
                    cloud.files[src].size = 1777
                elif change == 'time':
                    cloud.files[src].modify_time += 1
                elif change == 'id':
                    cloud.files[src].fileid = 'other'
                else:
                    reply['data']['items'][0]['target'] += '.changed'
            return reply

        with patch.object(intake, '_manual', replace_during_preview):
            result = intake.correct(*args, actor='admin', confirm=preview['preview_id'])
        assert not result['ok'] and not cloud.commits
        current, = cloud.renamed
        assert 'S02E05' in current
        if change == 'missing':
            saved = cloud.files.pop(current)
            intake.round(app)
            assert not any(row['path'] == current[4:] for row in intake.held(app))
            cloud.files[current] = saved
        app.init_plugin({'enabled': True})
        for _ in range(3):
            intake.round(app)
        assert not cloud.commits and current in cloud.files, (change, cloud.commits)
        assert not intake.memories(app)
        with closing(app.database()) as db:
            assert not db.execute('SELECT * FROM work').fetchone()
            assert not db.execute("SELECT 1 FROM intake WHERE original_src IS NOT NULL AND "
                                  "(preview_id IS NOT NULL OR memory IS NOT NULL OR followups IS NOT NULL)").fetchone()
        row, = [row for row in intake.held(app) if row['path'] == current[4:]]
        assert row['status'] == 'hold' and row['reason'] == '改名后文件有变化，请核对是不是同一份'
        assert row['original_path'] == cloud.name(29)[4:] and row['number'] == '29' and not row['rememberable']
        assert not intake.correct(*args, actor='admin', confirm=preview['preview_id'])['ok']
        yield app, cloud, row, current


def test_intake_renamed_replacements_stay_held_across_rounds_and_restart():
    for change in ('size', 'time', 'missing', 'id'):
        with renamed_hold(change) as (app, cloud, row, current):
            args = (app, row['item_id'], 91, 'episode', 2, [5], False)
            first = intake.correct(*args, actor='admin')
            assert first['ok'], first
            cloud.files[current].modify_time += 2
            intake.round(app)
            assert not intake.correct(*args, actor='admin', confirm=first['preview_id'])['ok']
            assert not cloud.commits and not intake.memories(app)


def test_intake_renamed_replacement_needs_new_confirmation():
    with renamed_hold('size', remember=False) as (app, cloud, row, current):
        args = (app, row['item_id'], 91, 'episode', 2, [5], False)
        preview = intake.correct(*args, actor='admin')
        assert preview['ok'] and not cloud.commits
        result = intake.correct(*args, actor='admin', confirm=preview['preview_id'])
        assert result['status'] == 'done' and cloud.commits == [5], result
        assert current not in cloud.files and not intake.memories(app)
        intake.round(app)
        assert cloud.commits == [5] and all(r['path'] != current[4:] for r in intake.held(app))


def test_intake_renamed_replacement_ignore_releases_path():
    with renamed_hold('time') as (app, cloud, row, current):
        args = (app, row['item_id'], 0, 'ignore', None, [], False)
        preview = intake.correct(*args, actor='admin')
        assert preview['ok']
        assert intake.correct(*args, actor='admin', confirm=preview['preview_id'])['status'] == 'ignored'
        intake.round(app)
        assert current in cloud.files and not cloud.commits
        cloud.files[current].modify_time += 2
        intake.round(app)
        intake.round(app)
        assert cloud.commits == [5]


def test_intake_renamed_replacement_does_not_block_unrelated_episode():
    with renamed_hold('missing') as (app, cloud, row, current):
        other = str(Path(current).with_name('Demo S02E08.mkv'))
        cloud.files[other] = item(other)
        intake.round(app)
        intake.round(app)
        assert cloud.commits == [8] and current in cloud.files
        assert any(r['item_id'] == row['item_id'] for r in intake.held(app))


@contextmanager
def episode_range_fixture():
    from app.plugins.pilipala import rules

    with fixture() as (app, cloud), patch.object(intake, '_rules', return_value=rules):
        cloud.files.clear()
        catalog = dict(SHOW, seasons={'1': {str(i): 100+i for i in range(1, 13)}})

        def gather(files):
            return {f.path: {'candidates': [dict(catalog)]} for f in files}

        def manual(body):
            src = body['fileitem']['path']
            with closing(app.database()) as db:
                dest, = db.execute('SELECT dest FROM intake WHERE src=? AND slot IS NOT NULL', (src,)).fetchone()
            nums = list(map(int, body['episode_detail'].split('-')))
            row = dict(source=src, source_storage='remote', target=dest, type='电视剧', success=True,
                       season=body['season'], episode=nums[0], episode_end=nums[-1])
            cloud.requests.append(body['preview'])
            if not body['preview']:
                assert dest not in cloud.files and Path(src).name == Path(dest).name
                cloud.files[dest] = cloud.files.pop(src).model_copy(update=dict(path=dest))
                cloud.moves += 1
                row['state'] = 'completed'
            return dict(success=True, data=dict(items=[row]))

        def arrive(*names):
            for name in names:
                path = '/in/' + name + '.mkv'
                cloud.files[path] = item(path)
            intake.round(app)
            intake.round(app)

        with patch.object(facts, 'gather', gather), patch.object(intake, '_manual', manual):
            yield app, cloud, arrive


def test_intake_range_split_packages_and_existing_library_both_orders():
    pair = 'Demo S01E07-E08 BD 1080p'
    for apart in (False, True):
        for n in (7, 8):
            single = f'Demo S01E{n:02d} WEB 720p'
            for first, second in ((single, pair), (pair, single)):
                with episode_range_fixture() as (app, cloud, arrive):
                    if apart:
                        arrive(first)
                        arrive(second)
                    else:
                        arrive(first, second)
                    assert cloud.moves == 1, (apart, first, second, cloud.moves)
                    row, = intake.held(app)
                    assert row['reason'] == f'和已收下的 S01E{n:02d} 重叠，不能同时上架', row
                    assert not row.get('late_version') and '/in/'+row['path'] in cloud.files
                    episodes = [7, 8] if second == pair else [n]
                    args = (app, row['item_id'], 91, 'episode', 1, episodes, False)
                    assert not intake.correct(*args, actor='admin', accept_version=True)['ok']
                    assert not intake.correct(*args, actor='admin')['ok']
                    assert cloud.moves == 1


def test_intake_range_same_package_and_identical_editions():
    for order in (('S01E07-E08', 'S01E07'), ('S01E07', 'S01E07-E08')):
        with episode_range_fixture() as (app, cloud, arrive):
            arrive('Pack/Demo '+order[0]+' BD 1080p', 'Pack/Demo '+order[1]+' WEB 720p')
            assert not cloud.requests and len(intake.held(app)) == 2
    for package in ('', 'Pack/'):
        with episode_range_fixture() as (app, cloud, arrive):
            arrive(package+'Demo S01E07-E08 BD 1080p', package+'Demo S01E07-E08 WEB 720p')
            assert cloud.moves == 2 and not intake.held(app)


def test_intake_range_correct_to_disjoint_or_ignore():
    for ignore in (False, True):
        with episode_range_fixture() as (app, cloud, arrive):
            arrive('Demo S01E07-E08 BD 1080p')
            arrive('Demo S01E07 WEB 720p')
            row, = intake.held(app)
            pick = (0, 'ignore', None, []) if ignore else (91, 'episode', 1, [9])
            args = (app, row['item_id'], *pick, False)
            preview = intake.correct(*args, actor='admin')
            assert preview['ok'] and cloud.moves == 1, preview
            assert intake.correct(*args, actor='admin', confirm=preview['preview_id'])['ok']
            assert cloud.moves == (1 if ignore else 2) and not intake.held(app)

def test_intake_range_library_without_intake_record():
    with fixture() as (app, cloud), closing(app.database()) as db:
        plan = dict(action='episode', media_id=91, root='anime', season=0, episodes=[8, 9],
                    dest=REL.replace('E07', 'E08-E09 - WEB'))
        old = Path(DST.replace('E07', 'E07-E08 - BD'))
        cloud.files[str(old)] = item(str(old))
        for source in ('cloud', 'work'):
            if source == 'work':
                cloud.files.pop(str(old))
                db.execute("INSERT INTO work(path,size,due,warm) VALUES(?,125,0,0)", (str(old),))
                local = app.local(old)
                local.parent.mkdir(parents=True)
                local.touch()
            for current in (set(), {str(old)}):
                try:
                    intake._versions(app, db, cloud, plan, current)
                except intake.Hold as err:
                    assert 'S00E08 重叠' in str(err)
                else:
                    raise AssertionError((source, current))
            same = dict(plan, episodes=[7, 8], dest=REL.replace('E07', 'E07-E08 - WEB'))
            assert intake._versions(app, db, cloud, same, set()) == [old.name]
            assert not intake._versions(app, db, cloud, same, {str(old)})
            assert not intake._versions(app, db, cloud, dict(plan, episodes=[9]), set())

def test_intake_range_recheck_after_existing_episode_removed():
    for pending in (True, False):
        with episode_range_fixture() as (app, cloud, arrive):
            arrive('Demo S01E07 WEB 720p')
            old, = cloud.files
            local = app.local(Path(old))
            local.parent.mkdir(parents=True)
            local.touch()
            pair = 'Demo S01E07-E08 BD 1080p'
            if pending:
                arrive(pair)
                row, = intake.held(app)
                args = (app, row['item_id'], 91, 'episode', 1, [7, 8], False)
            cloud.files.pop(old)
            if pending:
                assert not intake.correct(*args, actor='admin')['ok']
            local.unlink()
            if pending:
                preview = intake.correct(*args, actor='admin')
                assert preview['ok'], preview
                assert intake.correct(*args, actor='admin', confirm=preview['preview_id'])['ok']
            else:
                arrive(pair)
            assert cloud.moves == 2 and not intake.held(app)


def test_intake_streaming_tags_require_adjacent_web_source():
    from app.plugins.pilipala import rules
    host = Mock()
    host.search.multi.return_value = []
    host.search.total_results = host.search.total_pages = 0
    host.search.page = 1
    show = dict(SHOW, genre_ids=[18], countries=['GB'])
    picked = SimpleNamespace(media_source='themoviedb', media_id='91', tmdb_id=None, title='Demo', year='2024',
                             type=SimpleNamespace(name='TV'))
    meta = SimpleNamespace(name='Demo', year=2024, type=None, begin_season=1, media_id=None, episode_list=[1],
                           resource_team=None)
    with patch.object(facts, 'TmdbApi', return_value=host), patch.object(facts, 'MediaChain') as chain, \
            patch.object(facts, 'MetaInfoPath', return_value=meta), patch.object(facts, '_complete', return_value=show):
        chain.return_value.recognize_media.return_value = picked
        def check(tag):
            name = f'Demo.S01.2160p.{tag}.DDP5.1.Atmos.DV.HDR.H.265-TestGroup'
            path = f'{name}/Demo.S01E01.First.Night.2160p.{tag}.DDP5.1.Atmos.DV.HDR.H.265-TestGroup.mkv'
            files = [File(path, 2, '1')]
            row, = rules.judge(files, facts.gather(files), [])
            return row

        for tag in ('AMZN.WEB-DL', 'nf_WEBRip', 'DSNP WEB', 'WEB-DL.ATVP'):
            row = check(tag)
            assert row.action == 'episode' and row.episodes == (1,) and row.root == 'series', row
        def edition(release):
            path = f'Demo.S01.1080p.BluRay.x264-{release}[pack]/Demo.S01E01.1080p.BluRay.x264-TestGroup.mkv'
            files = [File(path, 2, '1')]
            return rules.judge(files, facts.gather(files), [])[0]
        assert edition('TestGroup').action == 'episode'
        assert edition('Different').action == 'hold'
        for tag in ('AMZN', 'AMZN.BluRay', 'AMZN.Lake.WEB', 'AMZN.2024.WEB', 'XAMZN.WEB',
                    'AMZNX.WEB', 'AMZN.WEBSTER', 'FakeCode.WEB-DL', 'AMZN.WEB-DL.Unlisted'):
            row = check(tag)
            assert row.action == 'hold' and '片名里还有' in row.reason, row


def test_facts_year_narrowing_uses_premiere_and_protects_numeric_titles():
    host = Mock()
    query = host.search
    query.page = 1

    def broad(**kwargs):
        query.total_pages, query.total_results = 6, 103
        return [dict(media_type='movie', id=1)]

    def movie(**kwargs):
        if 'release_year' not in kwargs:
            return broad()
        assert kwargs['release_year'] == 2024
        query.total_pages = query.total_results = 1
        return [dict(id=91)]

    def no_tv(**kwargs):
        assert kwargs['release_year'] == 2024
        query.total_pages = query.total_results = 0
        return []

    query.multi.side_effect = broad
    query.movies.side_effect = movie
    query.tv_shows.side_effect = no_tv

    def candidates(title, path):
        entry = {}
        matches = facts._candidates(host, facts._search, title, Path(path), ('movie', 91), entry)
        return matches, entry

    for title, path in [('Demo', 'Demo.2024/Demo.2024.1080p.mkv'),
                        ('Signal 2047', 'Signal.2047/Signal.2047.2024.mkv'), ('1991', '1991.2024.mkv')]:
        matches, entry = candidates(title, path)
        assert matches == {('movie', 91)} and entry.get('require_mp') and not entry.get('error'), entry
    query.movies.reset_mock()
    for title, path in [('1991', '1991.1080p.mkv'), ('Signal 2047', 'Signal.2047/Signal.2047.mkv'),
                        ('Demo', 'Demo.2023/Demo.2024.mkv'), ('Demo', 'Demo S01E2024.mkv'),
                        ('Demo', 'Demo [tmdbid=2024].mkv')]:
        matches, entry = candidates(title, path)
        assert not matches and entry['error'] == facts.TOO_MANY, entry
    query.movies.assert_not_called()
    query.movies.side_effect = broad
    matches, entry = candidates('Demo', 'Demo.2024.mkv')
    assert not matches and entry['error'] == facts.TOO_MANY, entry
