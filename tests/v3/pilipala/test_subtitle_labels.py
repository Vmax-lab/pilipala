"""Offline subtitle matching and late reconciliation against the same stored video."""
from contextlib import closing
from pathlib import Path
import runpy
from unittest.mock import patch

import app.plugins.pilipala as plugin
from app.plugins.pilipala import files

lib = runpy.run_path(str(Path(__file__).with_name('test_lib3.py')))
trial = lib['trial']
TEXT = lib['fixtures']['TEXT']
DUAL = ('Dialogue: 0,0,0,0,0,0,0,0,0,测试字幕\\Nこんにちは\n' * 5).encode()
SOURCE = Path('/incoming/pack/[组] 云岸 - 01 [BDRip 1080p HEVC].mp4')


def test_subtitle_markers_and_language():
    for simple, traditional in (('sc', 'tc'), ('gb', 'big5'), ('jpsc', 'jptc'), ('scjp', 'tcjp')):
        for code, label in ((simple, '简'), (traditional, '繁')):
            p = SOURCE.with_suffix('.' + code.upper() + '.ass')
            assert files.base(p) == SOURCE.stem, p
            assert files.track_info(p, DUAL) == ('zh', True, False, False, label + '日')
            for other in ('jp', 'jpn', 'eng'):
                for separator in '&+_':
                    for pair in ((code, other), (other, code)):
                        p = SOURCE.with_suffix('.' + separator.join(pair) + '.forced.sdh.ass')
                        assert files.base(p) == SOURCE.stem, p
                        assert files.track_info(p, DUAL) == ('zh', True, True, True, label + '日')
    for code, tag in (('sc', '简中'), ('tc', '繁中'), ('gb', '简中'), ('big5', '繁中'),
                      ('简体中文', '简中'), ('簡體中文', '简中'), ('繁体中文', '繁中'), ('繁體中文', '繁中')):
        p = SOURCE.with_suffix('.' + code + '.srt')
        assert files.base(p) == SOURCE.stem
        assert files.track_info(p, TEXT) == ('zh', False, False, False, tag)
    english = ('中文测试\nThis is a test\n' * 4).encode()
    assert files.track_info(SOURCE.with_suffix('.sc_eng.srt'), english) == ('zh', True, False, False, '简中')
    assert files.track_info(SOURCE.with_suffix('.jptc.srt'), TEXT) == ('zh', False, False, False, '繁中')
    for code in ('scenery', 'big50', 'music', 'tc2', 'jpsc2', 'gbk'):
        p = SOURCE.with_suffix('.' + code + '.ass')
        assert files.base(p) == p.stem


def test_subtitle_exact_release_first_and_log_basename_only():
    original = Path('/incoming/one/Film.2024.TC.mp4')
    plain = original.with_name('Film.2024.mp4')
    dst, alt = Path('/media/Movies/Film/Telecine.mkv'), Path('/media/Movies/Film/Other.mkv')
    history = [(original, dst, None), (plain, alt, None)]
    with trial(), patch.object(plugin, 'episode', side_effect=AssertionError('no weaker match')):
        for rows in (history, history[::-1]):
            assert plugin.target(original.with_suffix('.srt'), rows) == dst
            assert plugin.target(original.with_suffix('.sc.srt'), rows) == dst
            assert plugin.target(plain.with_suffix('.tc.ass'), rows) == alt
        other = original.with_name('Film.2024.TC.mkv')
        sub = original.with_suffix('.srt')
        with patch.object(plugin.logger, 'warning') as warn:
            assert plugin.target(sub, history + [(other, alt, None)]) is None
            message = warn.call_args.args[0]
            assert sub.name in message and str(sub.parent) not in message and str(dst.parent) not in message


def test_subtitle_target_directory_tc_and_stable_local_tracks():
    with trial() as t:
        plain = Path('/media/Movies/Film/Film.2024.mp4')
        tc = plain.with_name('Film.2024.TC.mp4')
        for path in (plain, tc):
            t.remote.files[path] = 42
            t.send(str(path), '/incoming/' + path.name)
        t.sidecar(tc.with_suffix('.srt'), TEXT)
        t.sidecar(tc.with_suffix('.sc.srt'), TEXT + b'\n')
        t.sidecar(plain.with_suffix('.sc.ass'), DUAL)
        t.advance()
        a, b = t.local(plain), t.local(tc)
        assert b.with_suffix('.zh.srt').read_bytes() == TEXT
        assert b.with_suffix('.简中.zh.srt').read_bytes() == TEXT + b'\n'
        assert a.with_suffix('.简日.bilingual.zh.default.ass').read_bytes() == DUAL
        assert not a.with_suffix('.繁中.zh.srt').exists()
        with patch.object(files, 'fetch_small') as fetch:
            t.app.reconcile()
            fetch.assert_not_called()
        assert len(list(a.parent.glob('*.srt'))) == 2 and len(t.updates) == 2


def test_subtitle_directory_reports_once_when_only_second_video_due():
    with trial() as t:
        first = Path('/media/Movies/Film/Film.2024.mp4')
        second = first.with_name('Film.2024.TC.mp4')
        t.remote.files[first] = t.remote.files[second] = 42
        t.send(str(second), '/incoming/' + second.name)
        unmatched = first.with_name('Film.2024.V2.sc.srt')
        t.sidecar(unmatched, TEXT)
        with patch.object(plugin.logger, 'warning') as warn:
            t.advance()
            warn.assert_called_once()
            message = warn.call_args.args[0]
            assert unmatched.name in message and str(unmatched.parent) not in message
        with patch.object(plugin.logger, 'warning') as warn:
            t.app.reconcile()
            warn.assert_called_once()


def test_subtitle_upgrade_repairs_an_existing_unmatched_track():
    with lib['anime']() as (t, publish), closing(t.app.database()) as db:
        video = lib['VIDEO']
        sub = SOURCE.with_suffix('.sc.srt')
        t.sidecar(sub, TEXT)
        t.approve(video, str(SOURCE))
        db.execute('UPDATE work SET src=? WHERE path=?', (str(SOURCE), video))
        # The old resolver saw the file on first publication, but found no match.
        with patch.object(plugin, 'target', return_value=None) as old:
            t.app.tick()
            assert old.call_args.args[0] == sub
        local = t.local(video)
        track = local.with_suffix('.简中.zh.srt')
        assert local.is_file() and not track.exists()
        original = local.stat().st_mtime_ns
        t.restart()
        t.app.reconcile()
        assert track.read_bytes() == TEXT
        assert local.stat().st_mtime_ns == original and sub in t.remote.files
        with patch.object(files, 'fetch_small') as fetch:
            t.app.reconcile()
            fetch.assert_not_called()
        assert [u['UpdateType'] for u in t.updates] == ['Created', 'Modified']
        assert all(op == 'list' for op, _ in t.remote.calls)
