"""The dispatcher and transfer contract are stock v3. Only HTTPS is mocked."""
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from app.plugins.pilipala import alert
from app.schemas.file import FileItem
from app.schemas.transfer import TransferInfo
from app.schemas.types import EventType
from app.sdk.events import Event, TransferResultContractData

URL = 'https://example.invalid/private?key=secret'
SOURCE = '/incoming/sub/private-video.MKV'


def failure(number, path=SOURCE, *, storage='storage-2', kind='file', typed=False, **extra):
    src = FileItem(storage=storage, type=kind, path=path, name=Path(path).name, size=42)
    info = TransferInfo(fileitem=src, success=False, message=URL)
    data = dict(transfer_history_id=number, fileitem=src, transferinfo=info)
    data.update(extra)
    return Event(EventType.TransferFailed, TransferResultContractData(**data) if typed else data)


@contextmanager
def trial(**options):
    with TemporaryDirectory() as root, patch.object(alert, 'HTTPSConnection') as https:
        path = Path(root) / 'library.sqlite'
        app = SimpleNamespace(enabled=True, storage='storage-2', inbox=Path('/incoming'), cfg=options,
                              database=lambda: sqlite3.connect(path, isolation_level=None))
        connection = https.return_value
        reply = connection.getresponse.return_value.__enter__.return_value
        reply.status = 204
        with closing(app.database()) as db:
            db.row_factory = sqlite3.Row
            db.execute(alert.TABLE)
            yield app, db, connection.request, reply


def test_video_scope_typed_events_and_both_counts():
    with trial(alert_url=URL, alert_format='text') as (app, db, post, _):
        for path in ('/incoming-other/a.mkv', '/media/Movies/x.mkv', '/incoming/../x.mkv',
                     '/incoming/.hidden/a.mp4', '/incoming/x.srt', '/incoming/x.strm',
                     '/incoming/x.mp3', 'relative.mp4'):
            alert.failed(app, failure(20, path))
        alert.failed(app, failure(21, storage='storage-1'))
        alert.failed(app, failure(22, kind='dir'))
        alert.failed(app, failure(23, transferinfo=TransferInfo(success=True)))
        alert.failed(app, failure(24, transferinfo=TransferInfo(success=False, overwrite_skipped=True)))
        for invalid in (None, '25', -1, 0, True):
            alert.failed(app, failure(invalid))
        alert.flush(app, db)
        post.assert_not_called()
        alert.failed(app, failure(4, typed=True))
        alert.failed(app, failure(4))
        alert.failed(app, failure(5, '/incoming/second.mp4'))
        alert.hold(db, '4')
        alert.hold(db, '4')
        post.assert_not_called()
        with closing(app.database()) as reopened:
            alert.flush(app, reopened)
            alert.failed(app, failure(4))
            alert.hold(reopened, '4')
            alert.retry(reopened)
            alert.flush(app, reopened)
        post.assert_called_once_with('POST', '/private?key=secret',
                                     '2 条视频整理失败，请去整理历史处理，另有 1 条新增待核，请查看待核清单。'.encode(),
                                     {'Content-Type': 'text/plain; charset=utf-8'})
        assert 'private' not in str(list(db.iterdump()))


def test_notify_failure_never_retries_every_minute_and_retries_only_once():
    with trial(alert_url=URL, alert_format='text') as (app, db, post, _), patch.object(alert, 'logger') as log:
        alert.failed(app, failure(1))
        post.side_effect = OSError(URL)
        alert.flush(app, db)
        alert.failed(app, failure(1))
        with closing(app.database()) as reopened:
            alert.flush(app, reopened)
            assert post.call_count == 1 and not reopened.in_transaction
            alert.retry(reopened)
            alert.flush(app, reopened)
            assert post.call_count == 2
        alert.retry(db)
        alert.flush(app, db)
        assert post.call_count == 2
        assert log.warning.called and 'private' not in str(log.mock_calls)


def test_one_retry_per_entry_even_when_batched_with_new_events():
    with trial(alert_url=URL, alert_format='text') as (app, db, post, reply):
        reply.status = 503
        alert.failed(app, failure(1))
        alert.flush(app, db)
        alert.failed(app, failure(2))
        alert.retry(db)
        alert.flush(app, db)
        reply.status = 202
        alert.retry(db)
        alert.flush(app, db)
        alert.retry(db)
        alert.flush(app, db)
        assert [c.args[2] for c in post.call_args_list] == [
            f'{n} 条视频整理失败，请去整理历史处理。'.encode() for n in (1, 2, 1)]


def test_only_json_integer_zero_confirms():
    with trial(alert_url=URL, alert_format='json') as (app, db, post, reply):
        reply.status = 200
        for result in (b'{"errcode":false}', b'{"errcode":1}', b'{"errcode":0.0}', b'[]',
                       b'private', b'{"errcode":0}' + b' ' * 4096):
            reply.read.return_value = result
            assert alert.send(app, '新增 1 条待核，请查看待核清单。') is False
        reply.read.return_value = b'{"errcode":0}'
        alert.hold(db, 'opaque')
        alert.flush(app, db)
        alert.retry(db)
        alert.flush(app, db)
        assert post.call_count == reply.read.call_count == 7
        assert json.loads(post.call_args.args[2]) == {
            'msgtype': 'text', 'text': {'content': '新增 1 条待核，请查看待核清单。'}}
        assert post.call_args.args[3]['Content-Type'] == 'application/json'


def test_no_redirect_and_new_event_during_send():
    with trial(alert_url=URL, alert_format='text') as (app, db, post, reply):
        alert.failed(app, failure(5))
        reply.status = 302
        post.side_effect = lambda *_: alert.failed(app, failure(6))
        alert.flush(app, db)
        post.side_effect = None
        assert post.call_count == 1
        reply.status = 200
        alert.flush(app, db)
        alert.retry(db)
        alert.flush(app, db)
        assert [c.args[2] for c in post.call_args_list] == ['1 条视频整理失败，请去整理历史处理。'.encode()] * 3


def test_no_secret_in_logs_and_disabled_plugin():
    for options in ({}, dict(alert_url=URL), dict(alert_format='text'),
                    dict(alert_url=URL, alert_format='other'),
                    dict(alert_url='http://example.invalid/private', alert_format='text')):
        with trial(**options) as (app, db, post, _), patch.object(alert, 'logger') as log:
            alert.failed(app, failure(42))
            alert.hold(db, 'hold')
            alert.flush(app, db)
            app.cfg.update(alert_url=URL, alert_format='text')
            alert.retry(db)
            alert.flush(app, db)
            assert log.warning.called and 'private' not in str(log.mock_calls)
            post.assert_not_called()
    with trial(alert_url=URL, alert_format='text') as (app, db, post, _):
        app.enabled = False
        alert.failed(app, failure(43))
        app.enabled = True
        alert.flush(app, db)
        post.assert_not_called()


def test_numbered_instances_use_stock_event_scope():
    from app.application.plugin.storage import storage_event_scope
    from app.plugins.pilipala import Pilipala
    from app.schemas.system import StorageConf
    from app.sdk.services import StorageHelper

    stores = [StorageConf(id=f'storage-{i}', type='alist') for i in (1, 2)]
    with trial(alert_url=URL, alert_format='text') as (app, db, post, _), \
            patch.object(StorageHelper, 'get_storagies', return_value=stores):
        app.supports_storage_instances = Pilipala.supports_storage_instances
        for i in (1, 2):
            source = failure(i, storage=f'storage-{i}')
            with storage_event_scope(app, source) as event:
                assert event is not None
                alert.failed(app, event)
            assert source.event_data['fileitem'].storage == f'storage-{i}'
        alert.flush(app, db)
        post.assert_called_once()
        assert post.call_args.args[2] == '1 条视频整理失败，请去整理历史处理。'.encode()


def test_rolled_back_hold_and_unavailable_ledger_do_not_abort_intake():
    with trial(alert_url=URL, alert_format='text') as (app, db, post, _), patch.object(alert, 'logger') as log:
        db.execute('BEGIN')
        alert.hold(db, 'cancelled')
        db.rollback()
        alert.flush(app, db)
        db.execute('DROP TABLE transfer_alert')
        alert.hold(db, 'ignored')
        alert.failed(app, failure(1))
        alert.retry(db)
        alert.flush(app, db)
        post.assert_not_called()
        assert log.warning.called and 'private' not in str(log.mock_calls)
