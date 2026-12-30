"""Three libraries, one item with several independent playback sources."""
import runpy
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

import app.plugins.pilipala as plugin
from app.plugins.pilipala import files

fixtures = runpy.run_path(str(Path(__file__).with_name('test_library.py')))
trial = fixtures['trial']
BASE = '/media/anime/Fixture (2026) [tmdbid=900001]/Season 00/Fixture S00E07'
VIDEO = BASE + ' - BD 1080p.mkv'
FACT = dict(root='anime', action='episode', media_id=900001, season=0, episodes=[7],
            episode_ids=[701], countries=['CN', 'JP'])


@contextmanager
def anime(fact=FACT, season=0, episode=7, unique=701, tmdb=701, series=900001):
    with trial() as t, closing(t.app.database()) as db:
        def scrape(entry, **kw):
            p = Path(entry.path)
            if p.is_dir():
                (p / 'tvshow.nfo').write_text(f'<tvshow><tmdbid>{series}</tmdbid>'
                                               f'<uniqueid type="tmdb">{series}</uniqueid></tvshow>')
                (p / 'poster.jpg').write_bytes(b'art')
            else:
                assert p.read_bytes() == t.app.strm(Path(VIDEO))
                p.with_suffix('.nfo').write_text(f'<episodedetails><season>{season}</season>'
                    f'<episode>{episode}</episode><uniqueid type="tmdb">{unique}</uniqueid>'
                    f'<tmdbid>{tmdb}</tmdbid></episodedetails>')
            return True, ''
        t.remote.files[Path(VIDEO)] = 42
        t.app.cache = {}
        t.app.cloud = plugin.Alist(t.app.storage)
        db.execute('INSERT INTO work(path,size,due,warm) VALUES(?,42,0,1)', (VIDEO,))
        def publish():
            t.app.publish(db, t.row(), [])
        with patch.object(plugin, 'publication', return_value=fact), patch.object(t, 'scrape_metadata', scrape):
            yield t, publish


def test_special_checks_ids_and_tags_before_strm_and_does_not_rewrite():
    with anime() as (t, publish):
        video = t.local(VIDEO)
        assert t.app.video(Path(VIDEO)) and t.app.anime in t.app.roots
        track = Path(VIDEO).with_suffix('.srt')
        caption = b'1\n00:01 --> 00:02\ntest\n'
        t.remote.files[track] = len(caption)
        def ordered(dest, data):
            if dest == video:
                assert dest.with_suffix('.nfo').is_file()
                assert dest.with_suffix('.und.srt').read_bytes() == caption
                assert (dest.parent.parent / 'tvshow.nfo').is_file()
            files.create(dest, data)
        with patch.object(plugin, 'create', ordered), patch.object(files, 'fetch_small', return_value=caption):
            publish()
        assert video.read_bytes() == t.app.strm(Path(VIDEO))
        nfo = (video.parent.parent / 'tvshow.nfo').read_text()
        assert '<tag>日番</tag>' in nfo and '<tag>国漫</tag>' in nfo
        stamp = video.stat().st_mtime_ns
        publish()
        assert len(t.updates) == 1 and video.stat().st_mtime_ns == stamp


def test_unknown_anime_or_wrong_series_episode_or_season_stay_pending():
    for bad in [dict(fact=None), dict(unique=900001), dict(tmdb=900001), dict(series=900002),
                dict(season=1), dict(episode=6), dict(fact=dict(FACT, episode_ids=[])),
                dict(fact=dict(FACT, episodes=[7, 8], episode_ids=[701, 702]))]:
        with anime(**bad) as (t, publish):
            try:
                publish()
            except ValueError:
                pass
            else:
                raise AssertionError(bad)
            assert not t.local(VIDEO).exists() and not t.updates and not t.row()['signature']


def test_multi_source_warm_by_path_and_id_only_one_request_per_episode():
    with trial() as t, closing(t.app.database()) as db:
        paths = [BASE + ' - ' + version + '.mkv' for version in ('BD', 'WEB', 'WEB v2', '4K')]
        t.remote.files.update({Path(p): 42 for p in paths})
        db.executemany("INSERT INTO work(path,warm,signature) VALUES(?,1,'created')", [(p,) for p in paths])
        streams = [{'Type': 'Video'}]
        sources = [dict(Id=str(i), Path=t.app.strm(Path(p)).decode(), MediaStreams=[]) for i, p in enumerate(paths)]
        sources[3]['MediaStreams'] = streams
        reads = []
        def index(url):
            if url == '/Sessions':
                return []
            if url.startswith('/Items?'):
                assert 'MediaSources' in url
                return dict(Items=[dict(Id='3', Path=str(t.local(paths[3])), MediaSources=sources,
                                        MediaStreams=streams)], TotalRecordCount=1)
            reads.append(url)
            return dict(MediaSources=[dict(s, MediaStreams=streams) for s in sources if s['Id'] != '1']
                       + [dict(sources[1], Id='wrong', MediaStreams=streams)])
        t.app.jelly = index
        def pending():
            return [r[0] for r in db.execute('SELECT path FROM work WHERE warm!=0')]
        t.app.warm(db, True)
        assert pending() == [paths[1]] and reads == ['/Items/3/PlaybackInfo']
        t.app.warm(db, True)
        assert len(reads) == 1
        sources[1]['MediaStreams'] = streams
        t.now += 1801
        t.app.warm(db, True)
        assert not pending() and len(reads) == 1


def test_subtitle_labels_roundtrip_and_reject_other_versions():
    original = Path('/incoming/A/Fixture S00E07 - WEB v2 1080p.mkv')
    other = Path('/incoming/A/Fixture S00E07 - WEB 1080p.mkv')
    for label in ('chs_jpn', 'cht_jpn', 'zh-Hans.forced', 'zh-Hant', 'zh.sdh', 'CHS&JPN', '繁日.bilingual.zh'):
        assert files.base(original.with_suffix('.' + label + '.ass')) == original.stem
    with trial():
        assert plugin.target(original.with_suffix('.chs_jpn.ass'), [(other, Path(VIDEO), None)]) is None
        assert plugin.target(other.with_suffix('.zh.srt'), [(original, Path(VIDEO), None)]) is None
        assert plugin.target(original.with_suffix('.cht.ass'), [(original, Path('ok'), None),
                             (Path('/incoming/B') / original.name, Path('ambiguous'), None)]) == Path('ok')


def test_bilingual_language_labels_default_priority_and_dedup():
    with trial() as t, closing(t.app.database()) as db:
        local = t.local(VIDEO)
        local.parent.mkdir(parents=True)
        tracks = []
        dual = ('Dialogue: 0,0,0,0,0,0,0,0,0,合成字幕\\Nひらがな\n'*5).encode()
        for i, (ext, data) in enumerate([('cht_jpn.ass', dual), ('chs_jpn.ass', dual + b'\n'),
                    ('zh-Hans.forced.srt', fixtures['TEXT']), ('zh-Hant.srt', fixtures['TEXT'] + b'\n'),
                    ('ja.srt', ('00:01 --> 00:02\nはい\n'*6).encode()), ('chs_jpn.srt', ('00:01 --> 00:02\n漢字\n'*5).encode())]):
            p = Path('/incoming/Fixture.' + ext)
            t.sidecar(p, data)
            tracks.append((p, fixtures['item'](p, len(data))))
        first = files.subtitles(local, tracks, None, db)
        for ext in ('.简日.bilingual.zh.default.ass', '.繁日.bilingual.zh.ass', '.简中.zh.forced.srt',
                    '.繁中.zh.srt', '.ja.srt'):
            assert local.with_suffix(ext).is_file(), ext
        assert len(list(local.parent.glob('*.default.*'))) == 1
        assert len(list(local.parent.glob('*.bilingual.*'))) == 2
        assert files.subtitles(local, tracks, None, db) == first


def test_sample_must_not_overlap_anime():
    with fixtures['fixture']() as t:
        with patch.object(t.app, 'anime', t.check):
            assert not t.app.move_sample()
        assert not t.remote.calls


def test_real_moviepilot_writer_with_zero_season_and_double_episode():
    from unittest.mock import Mock
    from app.modules.themoviedb.scraper import TmdbScraper
    from app.sdk.media import MediaInfo
    from app.schemas.types import MediaSource, MediaType
    scraper = TmdbScraper()
    scraper._meta_tmdb = Mock()
    scraper._meta_tmdb.get_tv_season_detail.return_value = {'episodes': [{'episode_number': 7, 'id': 701}]}
    media = MediaInfo(title='Fixture', type=MediaType.TV, media_source=MediaSource.TMDB, media_id='900001', tmdb_id=900001)
    with trial() as t:
        video = t.local(VIDEO.replace('E07', 'E07-E08'))
        show = video.parent.parent
        video.parent.mkdir(parents=True)
        meta = plugin.MetaInfoPath(video)
        assert (meta.begin_season, meta.begin_episode) == (0, 7)
        (show / 'tvshow.nfo').write_text(scraper.get_metadata_nfo(meta, media))
        video.with_suffix('.nfo').write_text(scraper.get_metadata_nfo(meta, media, 0, 7))
        pair = dict(FACT, episodes=[7, 8], episode_ids=[701, 702])
        assert files.verified_nfo(show, video, pair)
        assert not files.verified_nfo(show, video, dict(pair, episode_ids=[701, 701]))
        assert not files.verified_nfo(show, video, dict(pair, episodes=[7, 9]))
        assert not files.verified_nfo(show, video, dict(pair, episode_ids=[702, 701]))


def test_invalid_series_on_disk_is_never_replaced_or_published():
    with anime() as (t, publish):
        video = t.local(VIDEO)
        series = video.parent.parent / 'tvshow.nfo'
        series.parent.mkdir(parents=True)
        series.write_text('<tvshow><tmdbid>123</tmdbid></tvshow>')
        try:
            publish()
        except ValueError:
            pass
        else:
            raise AssertionError
        assert series.read_text() == '<tvshow><tmdbid>123</tmdbid></tvshow>'
        assert not video.exists() and not video.with_suffix('.nfo').exists() and not t.updates


def test_duplicate_source_ids_or_paths_never_clear_version_work():
    with trial() as t, closing(t.app.database()) as db:
        db.execute("INSERT INTO work(path,warm,signature) VALUES(?,1,'created')", (VIDEO,))
        local = t.local(VIDEO)
        local.parent.mkdir(parents=True)
        local.write_bytes(t.app.strm(Path(VIDEO)))
        src = dict(Id='primary', Path=t.app.strm(Path(VIDEO)).decode(), MediaStreams=[{'Type':'Video'}])
        for other in (dict(src, Id='alt'), dict(src, Path=fixtures['PREFIX']+'other.mp4')):
            t.index['data'] = dict(Id='primary', Path=str(local), MediaSources=[src, other])
            t.app.warm(db, True)
            assert t.row()['warm'] != 0 and not t.reads
