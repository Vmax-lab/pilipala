"""Offline MoviePilot endpoints. Only the intake boundary and signed-in principal are simulated."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.adapters.web.plugin.routes import FastAPIDynamicRouteRegistry
from app.adapters.web.security import access
from app.api.deps import get_current_user
from app.runtime.extensions.plugin.projection import PluginProjection
import app.plugins.pilipala as plugin
from app.plugins.pilipala import page


SHOW = dict(kind='episode', media_id=97, title='云灯环线', year=2024,
            seasons={'0': {'7': 703}, '1': {'1': 101, '2': 102}})
MOVIE = dict(kind='movie', media_id=97, title='云灯环线', year=2026)
PICK = dict(item_id='rev|a', media_id=97, kind='episode', season=0, episodes=[7])
IGNORE = dict(item_id='rev|a', media_id=0, kind='ignore', season=None, episodes=[])


@contextmanager
def review(admin=True, user_id=25, **fields):
    app = SimpleNamespace(enabled=True, retirement=lambda: None, movies=Path('/media/Movies'), shows=Path('/media/Shows'),
                          anime=Path('/media/Anime'))
    row = dict(path='[星组] 云灯环线/OVA 01.mkv', status='hold', candidates=[SHOW], storage='private',
               mp=dict(kind='episode', media_id=97, season=1, episodes=[1]), **PICK)
    row.update(fields)
    intake = Mock()
    intake.held.return_value = [row]
    intake.memories.return_value = [dict(id='memo', actor='1', scope='星组《云灯环线》原号 25 起 → 第 2 季第 1 集起', version=3,
                                          created_at='2026-12-29', storage='private')]
    intake.correct.return_value = dict(ok=True, status='preview', preview_id='p/5', root='anime',
                                       dest='云灯环线/特别篇/云灯环线 S00E07.mkv', storage='private')
    intake.revoke.return_value = dict(ok=True, message='已撤销')
    api = FastAPI()
    principal = SimpleNamespace(id=user_id, is_superuser=admin, is_active=True)
    api.dependency_overrides[get_current_user] = lambda: principal
    app.get_api = lambda: page.get_api(app)
    with patch.object(plugin, 'intake', intake, create=True):
        assert page.get_page(app) and not intake.mock_calls
        registry = FastAPIDynamicRouteRegistry(api, lambda: ['Pilipala'], PluginProjection({'Pilipala': app}).apis,
                                               access.verify_token, access.verify_apikey, '/api/v1/plugin', plugin.logger)
        registry.update('Pilipala', 'add')
        with TestClient(api, base_url='http://testserver/api/v1/plugin/Pilipala/') as client:
            assert client.get('/held').status_code == 401
            api.dependency_overrides[access.verify_token] = lambda: principal
            principal.is_active = False
            assert client.get('/held').status_code == 401
            principal.is_active = True
            yield client, app, intake


def test_release_retire_admin_only_and_server_batch():
    with review(False) as (client, _, _):
        assert client.post('/retire', json={'batch_id': 'x'}).status_code == 403
    with review() as (client, app, _):
        app.retirement = lambda: dict(id='abc', works=['Sample'])
        app.confirm_retirement = Mock(return_value={'ok':True, 'message':'等待复查'})
        assert client.get('/held').json()['retirement']['id'] == 'abc'
        assert client.post('/retire', json={'batch_id':'abc','path':'/tmp'}).status_code == 422
        assert client.post('/retire', json={'batch_id':'abc'}).json()['ok']
        app.confirm_retirement.assert_called_once_with('abc')


def test_review_admin_and_disabled():
    with review(False) as (client, _, intake):
        assert client.get('/held').status_code == 403
        assert client.post('/correct', json=PICK).status_code == 403
        assert client.post('/revoke', json={'memory_id': 'memo'}).status_code == 403
        assert not intake.mock_calls
    with review() as (client, app, intake):
        app.enabled = False
        assert not client.get('/held').json()['enabled']
        assert client.post('/correct', json=PICK).status_code == 409
        assert client.post('/revoke', json={'memory_id': 'memo'}).status_code == 409
        assert not intake.mock_calls


def test_review_requires_administrator_id():
    for user_id in (None, '', '   '):
        with review(user_id=user_id) as (client, _, intake):
            assert client.post('/correct', json=PICK).status_code == 403
            assert client.post('/correct', json=dict(PICK, confirm='p/5')).status_code == 403
            assert client.post('/revoke', json={'memory_id': 'memo'}).status_code == 403
            assert not intake.mock_calls


def test_review_special_preview_confirmation_and_revoke():
    with review(group='星组', number='1', rememberable=False) as (client, app, intake):
        listing = client.get('/held')
        assert 'private' not in listing.text and 'no-store' in listing.headers['cache-control']
        row, = listing.json()['items']
        assert row['mp']['season'] == 1 and row['number'] == '1' and '星组' in row['group']
        assert not intake.correct.called and not intake.revoke.called
        result = client.post('/correct', json=PICK)
        assert 'private' not in result.text
        preview = result.json()
        assert preview['cloud'] == '/media/Anime/云灯环线/特别篇/云灯环线 S00E07.mkv'
        assert preview['local'] == '/library/Anime/云灯环线/特别篇/云灯环线 S00E07.strm'
        intake.correct.assert_called_once_with(app, 'rev|a', 97, 'episode', 0, [7], False, actor='25', confirm=None)
        intake.correct.return_value = dict(ok=True, status='queued', message='等待核对')
        sent = client.post('/correct', json=dict(PICK, confirm=preview['preview_id']))
        assert sent.json()['status'] == 'queued'
        intake.correct.assert_called_with(app, 'rev|a', 97, 'episode', 0, [7], False, actor='25', confirm='p/5')
        assert client.post('/revoke', json={'memory_id': 'memo', 'actor': '1'}).status_code == 422
        assert client.post('/revoke', json={'memory_id': 'memo'}).json()['ok']
        intake.revoke.assert_called_once_with(app, 'memo', '25')


def test_review_number_only_from_intake():
    with review(path='[星组] 云灯环线/S01E01 OVA 01 第12话.mkv') as (client, _, _):
        row, = client.get('/held').json()['items']
        assert not row.get('number') and not row['rememberable']


def test_review_renamed_source_keeps_current_and_original_paths():
    current = '来件/云灯环线 S02E05.mkv'
    original = '来件/[星组] 云灯环线 - 29.mkv'
    with review(path=current, original_path=original, number='29') as (client, _, intake):
        row, = client.get('/held').json()['items']
        assert (row['path'], row['original_path'], row['number']) == (current, original, '29')
        assert client.post('/correct', json=dict(PICK, original_path=original)).status_code == 422
        assert not intake.correct.called


def test_review_season_preview_uses_intake_list_and_confirm_id():
    table = dict(SHOW, seasons={'2': {str(n): 200 + n for n in range(1, 13)}})
    pick = dict(PICK, season=2, episodes=[5], remember=True)
    affected = [f'[星组] 云灯环线 - {n + 24}.mkv → 云灯环线 S02E{n:02}.mkv'
                for n in range(1, 13) if n != 5]
    memory = dict(scope='星组《云灯环线》原号 25 至 36 → S02E01 至 E12',
                  affected=affected, next='原号 30 → S02E06')
    with review(path='[星组] 云灯环线 - 29.mkv', number='29', rememberable=True,
                candidates=[table], error='同名作品太多') as (client, app, intake):
        listing = client.get('/held').json()
        row, = listing['items']
        assert row['number'] == '29' and row['rememberable']
        assert listing['memories'][0]['scope'] == '星组《云灯环线》原号 25 起 → 第 2 季第 1 集起'
        intake.correct.return_value.update(dest='云灯环线/Season 02/云灯环线 S02E05.mkv',
                                           memory=dict(memory, ids='private'))
        preview = client.post('/correct', json=pick).json()
        assert preview['memory'] == memory
        intake.correct.assert_called_once_with(app, 'rev|a', 97, 'episode', 2, [5], True, actor='25', confirm=None)
        assert client.post('/correct', json=dict(pick, affected=[])).status_code == 422
        assert client.post('/correct', json=dict(pick, offset=24)).status_code == 422
        intake.correct.return_value = dict(ok=True, status='queued')
        assert client.post('/correct', json=dict(pick, confirm=preview['preview_id'])).json()['ok']
        intake.correct.assert_called_with(app, 'rev|a', 97, 'episode', 2, [5], True, actor='25', confirm='p/5')


def test_review_remember_only_for_eligible_single_regular_episodes():
    pick = dict(PICK, season=1, episodes=[1], remember=True)
    for fields in [dict(number='29', rememberable=False), dict(number='29'),
                   *(dict(number=n, rememberable=True) for n in ('', '0', '12.5', '11-12'))]:
        with review(**fields) as (client, _, intake):
            row, = client.get('/held').json()['items']
            assert not row['rememberable']
            assert client.post('/correct', json=pick).status_code == 409
            assert client.post('/correct', json=dict(pick, confirm='p/5')).status_code == 409
            assert not intake.correct.called
    with review(number='29', rememberable=True) as (client, _, intake):
        for invalid in (dict(PICK, remember=True), dict(pick, episodes=[1, 2])):
            assert client.post('/correct', json=invalid).status_code == 409
        assert not intake.correct.called


def test_review_read_only_or_changed():
    for status in ('retry', 'uncertain'):
        with review(status=status) as (client, _, intake):
            assert client.get('/held').json()['items'][0]['status'] == status
            for choice in (PICK, IGNORE, dict(PICK, confirm='old')):
                assert client.post('/correct', json=choice).status_code == 409
            assert not intake.correct.called
    with review() as (client, _, intake):
        for change in (dict(dest='any'), dict(path='any'), dict(storage='any'), dict(actor='1'),
                       dict(item_id='rev|b'), dict(confirm=''), dict(episodes=[1]), dict(season=False),
                       dict(episodes=[7, 9]), dict(media_id=98), dict(kind='movie', season=None, episodes=[]),
                       dict(accept_version=True), dict(remember='true')):
            assert client.post('/correct', json=dict(PICK, **change)).status_code in (409, 422), change
        assert not intake.correct.called


def test_review_late_versions_are_explicit():
    for work, choice in [(SHOW, PICK), (MOVIE, dict(PICK, kind='movie', season=None, episodes=[]))]:
        with review(candidates=[work], late_version=True, **choice) as (client, app, intake):
            for wrong in (choice, dict(choice, accept_version=True, remember=True),
                          dict(choice, accept_version=True, season=1, episodes=[1])):
                assert client.post('/correct', json=wrong).status_code in (409, 422)
            assert not intake.correct.called
            client.post('/correct', json=dict(choice, accept_version=True))
            intake.correct.assert_called_once_with(app, choice['item_id'], 97, choice['kind'], choice['season'],
                                                   choice['episodes'], False, actor='25', confirm=None,
                                                   accept_version=True)
            client.post('/correct', json=IGNORE)
            intake.correct.assert_called_with(app, 'rev|a', 0, 'ignore', None, [], False, actor='25', confirm=None)

def test_review_candidate_types_pairs_and_extras():
    with review(candidates=[SHOW, MOVIE]) as (client, app, intake):
        movie = dict(PICK, kind='movie', season=None, episodes=[])
        assert client.post('/correct', json=dict(movie, kind='extra')).status_code == 409
        assert client.post('/correct', json=dict(movie, remember=True)).status_code == 409
        assert not intake.correct.called
        assert client.post('/correct', json=movie).json()['ok']
        intake.correct.assert_called_with(app, 'rev|a', 97, 'movie', None, [], False, actor='25', confirm=None)
        assert client.post('/correct', json=dict(PICK, season=1, episodes=[1, 2])).json()['ok']
        intake.correct.assert_called_with(app, 'rev|a', 97, 'episode', 1, [1, 2], False, actor='25', confirm=None)
    with review() as (client, app, intake):
        extra = dict(PICK, kind='extra', episodes=[])
        assert client.post('/correct', json=dict(extra, season=9)).status_code == 409
        assert client.post('/correct', json=extra).json()['ok']
        intake.correct.assert_called_once_with(app, 'rev|a', 97, 'extra', 0, [], False, actor='25', confirm=None)


def test_release_admin_immediate_full_scan():
    with review(False) as (client, _, _):
        assert client.post('/rescan', json={}).status_code == 403
    with review() as (client, app, _):
        app.reconcile = Mock()
        assert client.post('/rescan', json={}).json()['ok']
        app.reconcile.assert_called_once_with()
