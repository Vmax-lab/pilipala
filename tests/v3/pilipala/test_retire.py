"""Offline publication, two refreshed readings, reversible retirement and playback priority."""
import runpy
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import app.plugins.pilipala as plugin

samples = runpy.run_path(str(Path(__file__).with_name('test_library.py')))
trial, MOVIE, SHOW = (samples[k] for k in ('trial', 'MOVIE', 'SHOW'))


def episode(n, series=0):
    return f'/media/Shows/Batch {series}/Season 01/Batch {series} S01E{n:02}.mp4'


@contextmanager
def library(works=5, count=2):
    with trial() as t:
        t.remote.files[Path(MOVIE)] = 42
        t.remote.files[Path('/media/anime/Existing/Season 01/Existing S01E01.mkv')] = 42
        for show in range(works):
            for n in range(1, 1+(count if not show else 1)):
                path = episode(n, show)
                t.remote.files[Path(path)] = 42
                t.send(path, '/incoming/' + Path(path).name)
        t.advance()
        with closing(t.app.database()) as db:
            db.execute("UPDATE work SET warm=0")
            db.execute("UPDATE control SET established=1")
            db.execute("UPDATE intake SET memory='{}' WHERE dest=?", (episode(1),))
        t.updates.clear()
        t.remote.calls.clear()
        yield t


def remove(t, *paths):
    for path in paths:
        del t.remote.files[Path(path)]


def quarantine(t):
    return t.root/'quarantine'


def test_release_whole_series_by_work_threshold_retention_and_republish():
    with library(count=32) as t:
        video = t.local(episode(1))
        root = video.parent.parent
        assert (root/'tvshow.nfo').exists()
        remove(t, *(episode(n) for n in range(1, 33)))
        t.app.reconcile()
        t.advance(59)
        assert root.exists()
        t.restart()
        t.advance(1)
        assert not root.exists() and len(list(quarantine(t).rglob('*.strm'))) == 32
        assert len(list(quarantine(t).rglob('tvshow.nfo'))) == 1
        assert t.row('SELECT count(*) FROM work')[0] == 4
        assert t.row("SELECT count(*) FROM intake WHERE status='done' AND memory IS NOT NULL")[0] == 1
        assert any(u['UpdateType']=='Deleted' and u['Path']==str(video) for u in t.updates)
        assert not any(op != 'list' for op, _ in t.remote.calls)
        assert sum(op == 'list' and req['path'] == '/media/Shows' for op, req in t.remote.calls) == 2
        assert all(str(video) != item['Path'] for item in t.index.values())
        t.remote.files[Path(episode(1))] = 42
        t.app.reconcile()
        assert video.is_file() and t.updates[-1] == dict(Path=str(video), UpdateType='Created')
        t.advance(30*86400-1)
        assert list(quarantine(t).rglob('*.strm'))
        t.advance(1)
        assert not list(quarantine(t).rglob('*.strm')) and video.is_file()


def test_release_partial_only_own_sidecars_and_baseline_recovery():
    with library() as t:
        video, other = t.local(episode(1)), t.local(episode(2))
        track = video.with_suffix('.简中.zh.srt')
        thumb = video.with_name(video.stem+'-thumb.jpg')
        shared = video.parent/'season.nfo'
        near = video.with_name(video.stem+'0.zh.srt')
        for p in (track, thumb, shared, near):
            p.write_bytes(b'x')
        with closing(t.app.database()) as db:
            db.execute('DELETE FROM intake WHERE dest=?', (episode(1),))
        remove(t, episode(1))
        t.app.reconcile()
        t.advance(60)
        assert all(not p.exists() for p in (video, video.with_suffix('.nfo'), track, thumb))
        assert all(p.exists() for p in (other, near, shared, video.parent.parent/'tvshow.nfo'))
        assert len(list(quarantine(t).rglob('*.strm'))) == 1
        t.remote.files[Path(episode(1))] = 42
        t.app.reconcile()
        assert video.is_file()


def test_release_cancel_on_empty_error_return_or_changed_local_link():
    for reason in ('empty', 'root', 'later', 'return', 'link', 'symlink', 'interrupted', 'incomplete'):
        with library() as t:
            video = t.local(episode(1))
            remove(t, episode(1))
            if reason == 'empty':
                remove(t, MOVIE)
            if reason == 'root':
                t.remote.list_errors[t.app.anime] = 500
            if reason == 'link':
                video.write_text('manual')
            if reason == 'symlink':
                video.with_suffix('.eng.srt').symlink_to(video)
            if reason == 'interrupted':
                t.remote.list_errors[t.app.anime] = TimeoutError()
            if reason == 'incomplete':
                t.remote.list_errors[Path(episode(2)).parent] = 500
            t.app.reconcile()
            if reason == 'return':
                t.remote.files[Path(episode(1))] = 42
            if reason == 'later':
                t.remote.list_errors[Path(episode(2)).parent] = 500
            t.advance(61)
            assert video.exists() and not list(quarantine(t).rglob('*.strm')), reason
            assert not any(u['UpdateType']=='Deleted' for u in t.updates)


def test_release_large_batch_requires_exact_confirmation_and_rechecks_after_it():
    for works, victims in ((6, 2), (55, 11)):
        with library(works, 1) as t, patch.object(plugin.alert, 'send', return_value=True) as sent:
            t.app.cfg.update(alert_url='https://example.invalid/post', alert_format='text')
            deleted = [episode(1, i) for i in range(victims)]
            remove(t, *deleted)
            t.app.reconcile()
            t.advance(60)
            assert all(t.local(p).exists() for p in deleted)
            batch = t.app.retirement()
            assert len(batch['works']) == victims
            assert sent.called and '下架' in str(sent.call_args) and 'Batch' not in str(sent.call_args)
            assert not t.app.confirm_retirement('stale')['ok']
            assert t.app.confirm_retirement(batch['id'])['ok']
            assert not t.app.confirm_retirement(batch['id'])['ok']
            if victims == 2:
                t.remote.files[Path(deleted[0])] = 42
            t.advance(60)
            assert all(t.local(p).exists() == (victims == 2) for p in deleted)
            assert not t.app.retirement()


def test_release_pending_notification_rechecks_card_no_second_move():
    with library() as t:
        video = t.local(episode(1))
        remove(t, episode(1))
        t.app.reconcile()
        def lag(path, body=None):
            if body and body['Updates'][0]['UpdateType'] == 'Deleted':
                return {}
            return t.jelly(path, body)
        t.app.jelly = lag
        t.advance(60)
        assert not video.exists() and str(video) in t.index
        assert t.row("SELECT count(*) FROM quarantine WHERE state='notify'")[0] == 1
        t.restart()
        t.advance(121)
        assert str(video) not in t.index and len(list(quarantine(t).rglob('*.strm'))) == 1
        assert t.row("SELECT count(*) FROM quarantine WHERE state='done'")[0] == 1


def test_release_sessions_each_item_stop_resume_across_restart():
    with trial() as t:
        for path in (MOVIE, SHOW):
            t.remote.files[Path(path)] = 42
            t.send(path, '/incoming/' + Path(path).name)
        t.advance()
        t.remote.calls.clear()
        sessions = [[], [{'NowPlayingItem': {'Id':'active'}}]]
        def viewer(path, body=None):
            return sessions.pop(0) if path == '/Sessions' else t.jelly(path, body)
        t.app.jelly = viewer
        t.advance()
        assert not sessions and len(t.reads) == len(t.remote.calls) == 1
        assert t.row('SELECT count(*) FROM work WHERE warm=1 AND warm_after IS NULL')[0] == 1
        t.restart()
        t.advance()
        t.advance(119)
        assert len(t.reads) == 1
        t.advance(1)
        assert len(t.reads) == 2 and not t.row('SELECT retry FROM control')[0]


def test_release_sessions_unknown_and_recent_playback_preserve_queue():
    for result in (TimeoutError(), None, {}, [None], [{'NowPlayingItem': {}}], 'recent'):
        with trial() as t:
            t.remote.files[Path(MOVIE)] = 42
            t.send()
            t.advance()
            t.remote.calls.clear()
            def sessions(path, body=None):
                if path != '/Sessions':
                    return t.jelly(path, body)
                if isinstance(result, Exception):
                    raise result
                if result == 'recent':
                    return [{'LastPlaybackCheckIn': datetime.fromtimestamp(t.now-119, timezone.utc).isoformat()}]
                return result
            t.app.jelly = sessions
            t.advance()
            assert not t.reads and not t.remote.calls, result
            assert t.row()['warm'] == 1 and t.row()['warm_after'] is None
            assert not t.row('SELECT retry FROM control')[0]


def test_release_only_morning_reopens_failed_probes():
    with trial() as t, closing(t.app.database()) as db:
        t.remote.files[Path(MOVIE)] = 42
        t.send()
        t.advance()
        db.execute('UPDATE work SET warm=2,warm_failures=3')
        for hour in (13,19,7):
            with patch.object(t.app, '_morning', return_value=hour==7, create=True):
                t.app.reconcile()
            assert len(t.reads) == int(hour==7)


def test_release_quick_refresh_three_roots_then_only_new_folder_and_rename():
    with library(count=1) as t, patch.object(plugin.intake.facts, 'by_id', return_value={
            'media_id': 93, 'kind': 'episode', 'seasons': {'1': {'1': 101, '2': 102}}}):
        t.app.reconcile()
        t.remote.calls.clear()
        t.app.quick()
        assert [req['path'] for op, req in t.remote.calls] == list(map(str, t.app.roots))
        changed = '/media/Shows/Renamed [tmdbid=93]/Season 01/Sample S01E01.mp4'
        remove(t, episode(1))
        t.remote.files[Path(changed)] = 42
        t.remote.calls.clear()
        t.app.quick()
        assert {r['path'] for op,r in t.remote.calls} == set(map(str, t.app.roots)) | {
            str(Path(changed).parent), str(Path(changed).parent.parent)}
        assert t.local(episode(1)).exists()
        t.advance(60)
        assert not t.local(episode(1)).exists() and t.local(changed).exists()
        assert str(t.local(changed)) in t.index and str(t.local(episode(1))) not in t.index
        later = changed.replace('E01', 'E02')
        t.remote.files[Path(later)] = 42
        t.app.quick()
        assert not t.local(later).exists()
        t.app.reconcile()
        assert t.local(later).exists()
        remove(t, later)
        t.app.quick()
        t.advance(60)
        assert t.local(later).exists()
        t.app.reconcile()
        t.advance(60)
        assert not t.local(later).exists() and t.local(changed).exists()


def test_release_manual_show_accepts_the_imported_season_folder_name():
    with library(count=1) as t, patch.object(plugin.intake.facts, 'by_id', return_value={
            'media_id': 93, 'kind': 'episode', 'seasons': {'1': {'2': 102}}}):
        t.app.reconcile()
        added = '/media/Shows/Plain [tmdbid=93]/Season 1/Plain S01E02.mp4'
        t.remote.files[Path(added)] = 42
        t.app.quick()
        assert t.local(added).exists()


def test_release_manual_validated_unknown_held_extra_ignored_no_cloud_changes():
    with library() as t, closing(t.app.database()) as db:
        sample = '/media/anime/Sample [tmdbid=91]/Season 01/Sample S01E01.mkv'
        unknown = sample.replace('S01E01', 'S01E08')
        wrong = sample.replace('S01E01', 'S02E01')
        ambiguous = sample.replace('S01E01', '01')
        extra = sample.replace('S01E01', 'NCOP')
        invalid = sample.replace('=91', '=0')
        movie = '/media/Movies/Example [tmdbid=92]/Example.mkv'
        for p in (sample, unknown, wrong, ambiguous, extra, invalid, movie):
            t.remote.files[Path(p)] = 42
        t.approve(extra)
        db.execute("""UPDATE intake SET plan='{"action":"extra"}' WHERE dest=?""", (extra,))
        def known(kind, identity):
            assert (kind, identity) in [('episode',91), ('movie',92)]
            return dict(media_id=identity, kind=kind, countries=['JP'], seasons={'1': {'1': 101}})
        published = []
        def scrape(video, show, state, link=None, fact=None):
            if fact:
                assert fact['episode_ids'] == [101] and fact['root'] == 'anime'
                published.append(video)
            video.with_suffix('.nfo').write_text('<movie/>')
            return True
        with patch.object(plugin.intake.facts, 'by_id', known), patch.object(plugin, 'metadata', scrape):
            t.app.reconcile()
        assert published == [t.local(sample)] and t.local(movie).is_file()
        held = [r['path'] for r in plugin.intake.held(t.app) if r['status']=='manual']
        for p in (unknown, wrong, ambiguous, invalid):
            assert p in held and not t.local(p).exists(), p
        assert extra not in held and not t.local(extra).exists()
        assert all(op == 'list' for op, _ in t.remote.calls)
        remove(t, unknown)
        t.app.reconcile()
        assert unknown not in [r['path'] for r in plugin.intake.held(t.app)]


def test_release_quick_empty_root_error_and_full_batch_protection():
    with library(count=1) as t:
        t.app.reconcile()
        remove(t, episode(1))
        t.remote.list_errors[t.app.anime] = TimeoutError()
        t.app.quick()
        t.advance(60)
        assert t.local(episode(1)).exists()
        t.remote.list_errors.clear()
        remove(t, MOVIE)
        t.advance(121)
        t.advance(61)
        assert t.local(episode(1)).exists()
    with library() as t:
        remove(t, episode(1), episode(2), episode(1, 1))
        t.app.reconcile()
        t.advance(60)
        batch = t.app.retirement()
        assert len(batch['works']) == 2
        t.app.quick()
        t.advance(61)
        assert t.local(episode(1)).exists() and t.app.retirement() == batch


def test_release_second_read_failure_invalidates_candidate():
    with library() as t:
        remove(t, episode(1))
        t.app.reconcile()
        t.remote.list_errors[Path(episode(1)).parent] = TimeoutError()
        t.advance(60)
        t.remote.list_errors.clear()
        t.advance(1801)
        assert t.local(episode(1)).exists()


def test_release_rename_by_id_never_exposes_both_and_does_not_dilute_threshold():
    with library(count=1, works=3) as t, patch.object(plugin.intake.facts, 'by_id', return_value={
            'media_id': 93, 'kind': 'episode', 'seasons': {'1': {'1': 101}}}):
        old = '/media/Shows/Original [tmdbid=93]/Season 01/Example S01E01.mkv'
        new = old.replace('Original', 'Updated')
        t.remote.files[Path(old)] = 42
        t.app.reconcile()
        assert t.local(old).is_file()
        remove(t, old)
        t.remote.files[Path(new)] = 42
        t.app.quick()
        assert not t.local(new).exists() and t.local(old).exists()
        t.advance(60)
        assert not t.local(new).exists() and t.local(old).exists()
        batch = t.app.retirement()
        assert len(batch['works']) == 1
        assert t.app.confirm_retirement(batch['id'])['ok']
        t.restart()
        t.advance(60)
        assert t.local(new).exists() and not t.local(old).exists()
        changes = [x['UpdateType'] for x in t.updates if x['Path'] in {str(t.local(new)),str(t.local(old))}]
        assert changes == ['Created', 'Deleted', 'Created']


def test_release_interrupted_local_move_rolls_back_safely():
    with library() as t:
        video = t.local(episode(1))
        before = {p:p.read_bytes() for p in video.parent.rglob('*') if p.is_file()}
        remove(t, episode(1))
        t.app.reconcile()
        real = Path.unlink
        def interrupt(p, *args, **kwargs):
            if p == video:
                raise OSError
            return real(p, *args, **kwargs)
        with patch.object(Path, 'unlink', interrupt):
            t.advance(60)
        assert all(p.read_bytes() == data for p, data in before.items())
        assert not t.updates
        assert t.row('SELECT count(*) FROM work')[0] == 6
        assert not t.row('SELECT count(*) FROM retired')[0]


def test_release_full_unsafe_symlink_or_revision_and_confirmed_whole_path():
    for reason in ('revision', 'other', 'whole'):
        with library(count=1) as t:
            video = t.local(episode(1))
            root = video.parent.parent
            remove(t, episode(1))
            t.app.reconcile()
            if reason == 'revision':
                with closing(t.app.database()) as db:
                    db.execute('UPDATE work SET rev=rev+1 WHERE path=?', (episode(1),))
            if reason == 'other':
                (root/'unmanaged.strm').write_text('manual')
            if reason == 'whole':
                t.index[str(root)] = dict(Path=str(root), Id='series')
            t.advance(61)
            if reason == 'whole':
                assert not root.exists() and str(root) not in t.index
            else:
                assert video.is_file() and not t.updates


def test_release_registered_supplement_can_follow_whole_folder_only():
    with library(count=1) as t, closing(t.app.database()) as db:
        parent = Path(episode(1)).parent.parent
        extra = parent/'featurettes'/'Opening.mkv'
        t.approve(str(extra), '/incoming/Opening.mkv')
        db.execute("""UPDATE intake SET plan='{"action":"extra"}' WHERE dest=?""", (str(extra),))
        local = t.local(extra)
        local.parent.mkdir()
        local.write_bytes(t.app.strm(extra))
        remove(t, episode(1))
        t.app.reconcile()
        t.advance(60)
        assert not local.parent.parent.exists()
        assert len(list(quarantine(t).rglob('Opening.strm'))) == 1
        t.remote.files[extra] = 42
        t.app.reconcile()
        assert not local.exists() and not db.execute('SELECT 1 FROM work WHERE path=?', (str(extra),)).fetchone()
        assert str(extra) not in [row['path'] for row in plugin.intake.held(t.app)]
