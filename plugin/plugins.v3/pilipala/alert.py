"""Batch transfer failures and new review items without persisting private messages."""
import json
from contextlib import closing
from http.client import HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit

from app.schemas.file import FileItem
from app.schemas.transfer import TransferInfo
from app.sdk.config import settings
from app.sdk.logging import logger

TABLE = """CREATE TABLE IF NOT EXISTS transfer_alert(
    kind TEXT, ref TEXT, state TEXT NOT NULL DEFAULT 'new', PRIMARY KEY(kind, ref))"""


def failed(app, event):
    if not app.enabled:
        return
    try:
        from . import valid
        data = event.event_data
        if not isinstance(data, dict):
            data = data.model_dump()
        number = data.get('transfer_history_id')
        if type(number) is not int or number <= 0 or not data.get('transferinfo'):
            return
        info = TransferInfo.model_validate(data['transferinfo'])
        src = FileItem.model_validate(data.get('fileitem') or info.fileitem)
        path = Path(src.path or '')
        if (info.success or info.overwrite_skipped or src.type != 'file' or src.storage != app.storage
                or app.inbox not in path.parents or not valid(path)
                or path.suffix.lower() not in set(settings.RMT_MEDIAEXT) - {'.strm'}):
            return
        with closing(app.database()) as db:
            db.execute("INSERT OR IGNORE INTO transfer_alert(kind,ref) VALUES('failure',?)", (number,))
    except Exception:
        logger.warning('整理失败提醒未入账，请去整理历史处理')


def hold(db, item_id):
    try:
        if item_id:
            db.execute("INSERT OR IGNORE INTO transfer_alert(kind,ref) VALUES('hold',?)", (item_id,))
    except Exception:
        logger.warning('新增待核提醒未入账，请查看待核清单')


def retry(db):
    try:
        db.execute("UPDATE transfer_alert SET state='retry' WHERE state='failed'")
    except Exception:
        logger.warning('入库提醒未能排入补发')


def endpoint(cfg):
    url = cfg.get('alert_url')
    if not isinstance(url, str) or cfg.get('alert_format') not in ('text', 'json'):
        return
    try:
        target = urlsplit(url)
        if (target.scheme == 'https' and target.hostname and target.username is None
                and not target.fragment and not any(c.isspace() for c in url)):
            return target
    except ValueError:
        return


def send(app, text):
    target = endpoint(app.cfg)
    if not target:
        logger.warning('入库提醒未配置')
        return False
    plain = app.cfg['alert_format'] == 'text'
    if plain:
        content, body = 'text/plain; charset=utf-8', text.encode()
    else:
        content = 'application/json'
        body = json.dumps({'msgtype': 'text', 'text': {'content': text}}).encode()
    path = (target.path or '/') + ('?' + target.query if target.query else '')
    try:
        with closing(HTTPSConnection(target.netloc, timeout=5)) as connection:
            connection.request('POST', path, body, {'Content-Type': content})
            with connection.getresponse() as response:
                if not 200 <= response.status < 300:
                    return False
                if plain:
                    return True
                result = response.read(4097)
                code = json.loads(result).get('errcode') if len(result) <= 4096 else None
                return type(code) is int and code == 0
    except Exception:
        # Connection errors may include the private URL.
        return False


def message(failures, holds):
    if not failures:
        return f'新增 {holds} 条待核，请查看待核清单。'
    text = f'{failures} 条视频整理失败，请去整理历史处理'
    if holds:
        text += f'，另有 {holds} 条新增待核，请查看待核清单'
    return text + '。'


def flush(app, db):
    if not app.enabled:
        return
    try:
        # Claim attempts before I/O. Events arriving during the POST stay new.
        rows = db.execute("""UPDATE transfer_alert SET state=CASE state WHEN 'new' THEN 'failed' ELSE 'done' END
                             WHERE state IN ('new','retry') RETURNING kind,ref""").fetchall()
        if not rows:
            return
        failures = sum(kind == 'failure' for kind, _ in rows)
        text = message(failures, len(rows) - failures)
        if not endpoint(app.cfg):
            logger.warning('入库提醒未配置，' + text)
        elif not send(app, text):
            logger.warning('入库提醒未确认送达，' + text)
            return
        db.executemany("UPDATE transfer_alert SET state='done' WHERE kind=? AND ref=?", rows)
    except Exception:
        logger.warning('入库提醒处理失败，请核对整理历史和待核清单')
