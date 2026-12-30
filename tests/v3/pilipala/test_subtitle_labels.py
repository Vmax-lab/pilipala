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
        assert local.stat().st_mtime_ns == original and sub not in t.remote.files
        assert Path(video).with_suffix('.sc.srt') in t.remote.files
        assert [op for op, _ in t.remote.calls].count('move') == 1
        t.remote.calls.clear()
        with patch.object(files, 'fetch_small') as fetch:
            t.app.reconcile()
            fetch.assert_not_called()
        assert [u['UpdateType'] for u in t.updates] == ['Created', 'Modified']
        assert all(op == 'list' for op, _ in t.remote.calls)


def test_subtitle_relocates_only_verified_local_tracks():
    with trial() as t:
        video = Path('/media/Shows/Marsh/Season 01/Marsh S01E02.mkv')
        source = Path('/incoming/pack/Marsh.S01E02.1080p.mkv')
        chinese = ('Dialogue: 0,0,0,0,0,0,0,0,0,字幕測試\n' * 5).encode()
        sidecars = {source.with_suffix('.sc.srt'): TEXT,
                    Path(str(source) + '.ass'): DUAL,
                    Path(str(source) + '.tc.forced.ssa'): chinese}
        untouched = [source.with_suffix(ext) for ext in ('.txt', '.ttf', '.torrent', '.sup', '.new.srt')]
        for path in untouched:
            t.sidecar(path, b'keep')
        for path, data in sidecars.items():
            t.sidecar(path, data)
        t.send(str(video), str(source))
        t.advance()
        assert not t.local(video).exists() and all(p in t.remote.files for p in sidecars)
        t.remote.files[video] = 42
        t.advance(301)
        local = t.local(video)
        assert local.is_file()
        assert local.with_suffix('.简中.zh.srt').read_bytes() == TEXT
        assert local.with_suffix('.bilingual.zh.default.ass').read_bytes() == DUAL
        assert local.with_suffix('.繁中.zh.forced.ssa').read_bytes() == chinese
        assert all(path in t.remote.files for path in untouched)
        assert not any(path in t.remote.files for path in sidecars)
        relocated = {video.with_suffix(ext) for ext in ('.sc.srt', '.ass', '.tc.forced.ssa')}
        assert set(t.remote.files) == set(untouched) | relocated | {video}
        assert len([op for op, _ in t.remote.calls if op == 'move']) == 3
        t.restart()
        t.remote.calls.clear()
        with patch.object(files, 'fetch_small') as fetch:
            t.app.reconcile()
            t.app.reconcile()
            fetch.assert_not_called()
        assert [(op, r['path']) for op, r in t.remote.calls if op != 'list'] == [('get', str(video))]
        assert len([f for f in local.parent.iterdir() if f.suffix in files.SUB]) == 3


def test_subtitle_move_failure_or_name_conflict_preserves_source():
    for failure in ('rename', 'move', 'middle', 'destination', 'lost'):
        with trial() as t:
            video = Path('/media/Movies/Town/Town HD.mkv')
            source = Path('/incoming/pack/Town.1080p.mkv')
            sub = source.with_suffix('.tc.ass')
            dst = video.with_suffix('.tc.ass')
            t.send(str(video), str(source))
            t.sidecar(sub, DUAL)
            t.remote.files[video] = 42
            if failure in ('rename', 'move'):
                t.remote.reject[failure] = 403
            elif failure == 'lost':
                transport = t.remote.post_res
                def respond(url, json):
                    response = transport(url, json)
                    if url.endswith('/move'):
                        raise ConnectionError
                    return response
                t.remote.post_res = respond
            else:
                t.remote.files[sub.with_name(dst.name) if failure == 'middle' else dst] = files.LIMIT + 1
            before = dict(t.remote.files)
            t.advance()
            assert t.local(video).is_file() and t.local(video).with_suffix('.繁日.bilingual.zh.default.ass').is_file()
            assert t.row()['signature'] and t.row()['due'] is None
            assert not t.row('SELECT retry FROM control')[0]
            assert not any(op == 'remove' for op, _ in t.remote.calls)
            if failure == 'lost':
                assert sub not in t.remote.files and dst in t.remote.files
                t.app.reconcile()
                assert [op for op, _ in t.remote.calls].count('move') == 1
            else:
                assert t.remote.files == before, failure
                if failure in ('middle', 'destination'):
                    assert all(op == 'list' for op, _ in t.remote.calls)


def test_subtitle_does_not_move_when_copy_fails_or_matching_video_still_incoming():
    for pending in (True, False):
        with trial() as t:
            video = Path('/media/Movies/Town/Town.mkv')
            source = Path('/incoming/pack/Town.1080p.mkv')
            sub = source.with_suffix('.sc.srt')
            t.send(str(video), str(source))
            t.sidecar(sub, TEXT)
            t.remote.files[video] = 42
            if pending:
                t.remote.files[source] = 101
            before = dict(t.remote.files)
            real_create = files.create
            def fail_track(path, content):
                if path.suffix in files.SUB:
                    raise OSError
                return real_create(path, content)
            with patch.object(files, 'create', side_effect=fail_track) as create:
                t.advance()
                writes = [call for call in create.call_args_list if call.args[0].suffix in files.SUB]
                assert bool(writes) != pending
            assert t.remote.files == before
            assert all(op == 'list' for op, _ in t.remote.calls)


def test_subtitle_rechecks_after_rename_and_recovers_destination_conflict():
    for issue in ('lost_rename', 'new_target', 'video_changed', 'source_changed'):
        with trial() as t:
            video = Path('/media/Movies/Town/Town HD.mkv')
            source = Path('/incoming/pack/Town.1080p.mkv')
            sub = source.with_suffix('.sc.srt')
            dst = video.with_suffix('.sc.srt')
            t.send(str(video), str(source))
            t.sidecar(sub, TEXT)
            t.remote.files[video] = 42
            transport = t.remote.post_res

            def intervene(url, json):
                result = transport(url, json)
                if url.endswith('/rename') and json['path'] == str(sub):
                    if issue == 'lost_rename':
                        raise ConnectionError
                    if issue == 'new_target':
                        t.remote.files[dst] = 109
                    elif issue == 'video_changed':
                        t.remote.files[video] = 119
                    else:
                        t.remote.files[sub.with_name(dst.name)] = 129
                return result

            t.remote.post_res = intervene
            t.advance()
            assert t.local(video).with_suffix('.简中.zh.srt').read_bytes() == TEXT
            assert t.row()['signature'] and not t.row('SELECT retry FROM control')[0]
            assert not any(op in ('remove', 'move') for op, _ in t.remote.calls), issue
            if issue == 'source_changed':
                assert t.remote.files[sub.with_name(dst.name)] == 129 and sub not in t.remote.files
            else:
                assert t.remote.files.get(sub) == len(TEXT), issue
            assert t.remote.files.get(dst) == (109 if issue == 'new_target' else None)


def test_subtitle_ambiguous_target_markers_and_late_second_copy_do_not_move():
    with trial() as t:
        video = Path('/media/Movies/Town/Town.mkv')
        source = Path('/incoming/pack/Town.1080p.mkv')
        t.send(str(video), str(source))
        t.remote.files[video] = 42
        for sub in (source.with_suffix('.sc.srt'), Path(str(source) + '.sc.srt')):
            t.sidecar(sub, TEXT)
        before = dict(t.remote.files)
        t.advance()
        t.app.reconcile()
        assert t.remote.files == before
        assert [(op, r['path']) for op, r in t.remote.calls if op != 'list'] == [('get', str(video))]
        assert len(list(t.local(video).parent.glob('*.srt'))) == 1


def test_subtitle_directory_complete_only_after_last_media():
    with trial() as t:
        video = Path('/media/Movies/Town/Town.mkv')
        source = Path('/incoming/pack/Town.1080p.mkv')
        sub = source.with_suffix('.sc.srt')
        t.send(str(video), str(source))
        t.remote.files[video] = 42
        t.sidecar(sub, TEXT)
        for ext in ('.torrent', '.ttf', '.txt'):
            t.sidecar(source.with_suffix(ext), b'keep')
        poster = source.with_suffix('.jpg')
        t.sidecar(poster, b'art')
        pending = source.with_name('Other.mkv')
        t.remote.files[pending] = 12
        with patch.object(plugin.logger, 'info') as info:
            def complete():
                return sum('视频和字幕已收完' in str(c) for c in info.call_args_list)
            t.advance()
            assert complete() == 0
            t.remote.files.pop(pending)
            track = source.with_suffix('.tc.srt')
            t.sidecar(track, TEXT + b'\n')
            leftover = source.with_name('Other.sup')
            t.sidecar(leftover, b'keep')
            t.app.reconcile()
            assert complete() == 0
            t.remote.files.pop(leftover)
            t.sidecar(source.with_suffix('.tc.sdh.srt'), TEXT + b'\n\n')
            t.app.reconcile()
            assert complete() == 1
            assert all(t.remote.files[source.with_suffix(ext)] == 4 for ext in ('.torrent', '.ttf', '.txt'))
            assert t.remote.files[poster] == 3
