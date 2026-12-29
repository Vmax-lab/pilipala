"""Operator-only upgrade check. Fixed synthetic sample, no caller-supplied paths."""
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep

from app.modules.filemanager.storages.alist import Alist
from app.schemas.file import FileItem

from . import files

CHECK = '_pilipala-check'


def require(ok):
    if not ok:
        raise ValueError('验收样本不匹配')


def verify(app, library, move):
    root = app.movies.parent / CHECK
    for tree in (app.inbox, app.movies, app.shows, app.anime):
        require(not (root.is_relative_to(tree) or tree.is_relative_to(root)))
    cloud = Alist(app.storage)
    source, dest = root / 'in', root / 'out'
    original, renamed, track = source / 'clip.mp4', source / 'trial.mp4', source / 'clip.srt'
    away = dest / renamed.name

    def inventory():
        rows = {}
        for parent in (source, dest):
            folder = FileItem(storage=app.storage, type='dir', path=str(parent))
            for item in cloud.list(folder, refresh=True, strict=True):
                path = Path(item.path)
                require(item.type == 'file' and item.name == path.name and path.parent == parent
                        and path not in rows and 0 < item.size <= files.LIMIT)
                rows[path] = item
        return rows

    rows = inventory()
    require(rows.keys() == {original, track})
    size = rows[original].size
    require(size >= 2_000_000 and files.digest(files.fetch_small(cloud, rows[original])) == app.cfg['sample_sha256'])

    if move:
        # Exactly one write per transition. A delayed listing only retries reads.
        for old, new in ((original, renamed), (renamed, away), (away, renamed), (renamed, original)):
            video = rows[old]
            if old.parent == new.parent:
                require(cloud.rename(video, new.name))
            else:
                require(cloud.move(video, new.parent, new.name))
            for delay in (0, 1, 3, 6):
                if delay:
                    sleep(delay)
                rows = inventory()
                if rows.keys() == {new, track} and rows[new].size == size:
                    break
            else:
                raise TimeoutError
            if new in (away, original):
                require(files.digest(files.fetch_small(cloud, rows[new])) == app.cfg['sample_sha256'])
        return 'returned'

    # Compare the pre-indexed sample with the URL we would actually publish.
    title, item_id = app.cfg['sample_title'], app.cfg['sample_item']
    require(re.fullmatch('[0-9a-f]{32}', item_id) and title and Path(title).name == title
            and not title.startswith('.') and '\\' not in title)
    local = library / CHECK / 'clip.strm'
    url = app.strm(original)
    require(local.resolve() == local and local.read_bytes().rstrip(b'\r\n') == url)
    with TemporaryDirectory(dir=app.state) as tmp, closing(sqlite3.connect(':memory:')) as db:
        db.execute(files.TRACKS)
        video = Path(tmp) / title / (title + '.strm')
        video.parent.mkdir()
        files.create(video, url)
        require(files.subtitles(video, [(track, rows[track])], cloud, db))
        require(files.metadata(video, None, app.state))
    query = '/Items?Ids=' + item_id + '&Fields=Path&Recursive=true'
    item, = app.jelly(query)['Items']
    require(item['Id'] == item_id and item['Path'] == str(local))
    app.jelly('/Library/Media/Updated', {'Updates': [{'Path': str(local), 'UpdateType': 'Modified'}]})
    item, = app.jelly(query)['Items']
    require(item['Id'] == item_id and item['Path'] == str(local))
    return item_id
