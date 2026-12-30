"""Reconcile strictly refreshed listings with registered local publications."""
import fcntl
import hashlib
import json
import os
import re
import shutil
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.sdk.config import settings
from app.sdk.logging import logger

from . import alert, intake
from .files import SUB, base


def install(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS viewer(id INTEGER PRIMARY KEY,active INTEGER,until REAL);
        INSERT OR IGNORE INTO viewer VALUES(1,0,0);
        CREATE TABLE IF NOT EXISTS discovery(id INTEGER PRIMARY KEY,quick INTEGER);
        INSERT OR IGNORE INTO discovery VALUES(1,0);
        CREATE TABLE IF NOT EXISTS folders(storage TEXT,path TEXT,PRIMARY KEY(storage,path));
        CREATE TABLE IF NOT EXISTS manual(storage TEXT,path TEXT,plan TEXT,reason TEXT,PRIMARY KEY(storage,path));
        CREATE TABLE IF NOT EXISTS retire_plan(id TEXT PRIMARY KEY,state TEXT,due REAL,plan TEXT);
        CREATE TABLE IF NOT EXISTS retired(storage TEXT,path TEXT,receipt TEXT,PRIMARY KEY(storage,path));
        CREATE TABLE IF NOT EXISTS quarantine(id TEXT PRIMARY KEY,state TEXT,created REAL,due REAL,plan TEXT);
    """)


def returning(app, db, path):
    key = app.storage, str(path)
    row = db.execute('SELECT receipt FROM retired WHERE storage=? AND path=?', key).fetchone()
    if row is None:
        return False
    if db.execute('SELECT 1 FROM intake WHERE storage=? AND dest=? AND slot IS NOT NULL', key).fetchone():
        return intake.scannable(db, path, False)
    if row[0]:
        return db.execute("""UPDATE OR IGNORE intake SET slot=? WHERE id=? AND storage=? AND dest=?
                             AND status='done' AND slot IS NULL""",
                          (intake._key(path.with_suffix('')), row[0], *key)).rowcount == 1
    return True


def _scope(app):
    return [app.storage, app.prefix, *map(str, app.roots)]


def _title(root, path):
    parts = path.relative_to(root).parts
    return root / (parts[0] if len(parts) > 1 else path.stem)


def _gap(root, path, read, quick):
    parent = root
    for part in path.relative_to(root).parts:
        child = parent / part
        rows = read(parent)
        if child not in rows:
            if any(intake._key(p) == intake._key(child) for p in rows):
                return
            if child == path and any(intake._key(p.stem) == intake._key(path.stem) for p in rows):
                return
            if not quick or child != path:
                return str(child)
            return
        if quick or rows[child].type != 'dir':
            return
        parent = child


def replacements(db):
    # A renamed work must not get its second card while the first is still
    # under review or waiting for the local index to acknowledge removal.
    return {p for (data,) in db.execute("""SELECT plan FROM retire_plan UNION ALL
                                           SELECT plan FROM quarantine WHERE state='notify'""")
            for p in json.loads(data)['replacements']}


def _replacements(app, db, whole, candidates):
    old = set()
    for name, _, _ in candidates:
        path = Path(name)
        if any(path.is_relative_to(title) for title in whole):
            fact = intake.publication(db, path)
            if fact and fact.get('media_id'):
                old.add((fact.get('kind', fact['action']), fact['media_id']))
    for title in whole:
        match = re.search(r'\[tmdbid=([1-9]\d*)\]$', title.name)
        if match:
            old.add(('movie' if title.parent == app.movies else 'episode', int(match[1])))
    if not old:
        return []
    waiting = []
    for path, raw in db.execute("""SELECT w.path,m.plan FROM manual m JOIN work w ON w.path=m.path
                                   WHERE w.signature IS NULL AND m.storage=? AND m.plan IS NOT NULL""", (app.storage,)):
        plan = json.loads(raw)
        if (plan['kind'], plan['media_id']) in old:
            waiting.append(path)
    return waiting


def stage(app, db, now, *, quick=False):
    if not app.enabled or not all(app.cache.get(root) for root in app.roots):
        return
    live = set()
    if not quick:
        for entries in app.cache.values():
            for p, item in entries.items():
                if item.type == 'file' and app.video(p) and (item.size or 0) > 0:
                    live.add(_title(next(r for r in app.roots if p.is_relative_to(r)), p))
        if not all(any(t.parent == root for t in live) for root in app.roots):
            return
    titles, missing = defaultdict(set), defaultdict(set)
    candidates, keep = [], set()
    for name, rev in db.execute('SELECT path,rev FROM work WHERE signature IS NOT NULL'):
        path = Path(name)
        if not app.video(path):
            continue
        root = next(r for r in app.roots if path.is_relative_to(r))
        title = _title(root, path)
        titles[root].add(title)
        gap = _gap(root, path, app.cache.__getitem__, quick)
        if not gap:
            keep.add(title)
            continue
        missing[root].add(title)
        candidates.append([name, rev, gap])
        if path.parent == root:
            keep.add(title)
    if not candidates:
        return
    affected = set().union(*missing.values())
    pause = len(affected) > 10 or any(5*len(missing[r]) > len(titles[r]) for r in titles)
    whole = affected - keep - live
    plan = dict(scope=_scope(app), quick=quick, rows=candidates, pause=pause,
                replacements=_replacements(app, db, whole, candidates),
                works=sorted(str(t.relative_to(app.movies.parent)) for t in affected),
                whole=sorted(str(t.relative_to(app.movies.parent)) for t in whole))
    db.execute("INSERT INTO retire_plan VALUES(?,'waiting',?,?)", (uuid4().hex, now+60, json.dumps(plan)))


def review(app, db):
    row = db.execute("SELECT id,plan FROM retire_plan WHERE state='review'").fetchone()
    if row:
        plan = json.loads(row[1])
        if _scope(app) == plan['scope']:
            return dict(id=row[0], works=plan['works'])


def confirm(app, db, key):
    db.execute('BEGIN IMMEDIATE')
    batch = review(app, db)
    if not batch or batch['id'] != key:
        db.rollback()
        return dict(ok=False, message='清单已变化，请刷新后核对。')
    db.execute("UPDATE retire_plan SET state='approved' WHERE id=?", (key,))
    db.commit()
    return dict(ok=True, message='已确认，下一轮将再次核对云盘。')


def _still_missing(app, plan):
    def read(folder):
        if not app.enabled:
            raise InterruptedError
        return app.entries(folder)

    if not all(read(root) for root in app.roots):
        return False
    for name, _, gap in plan['rows']:
        path = Path(name)
        root = next(r for r in app.roots if path.is_relative_to(r))
        if _gap(root, path, read, plan['quick']) != gap:
            return False
    for name in plan['replacements']:
        path = Path(name)
        if path not in app.entries(path.parent):
            return False
    return app.enabled


def _check(ok):
    if not ok:
        raise ValueError('隔离清单已变化')


def _regular(p):
    _check(p.resolve() == p and p.is_file())
    return p


def _hash(p):
    with _regular(p).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def _local_files(app, db, library, plan):
    videos = set()
    for name, _, _ in plan['rows']:
        path = Path(name)
        video = _regular(app.local(path))
        _check(video.read_bytes() == app.strm(path))
        videos.add(video)
    files = set()
    whole = {library / p for p in plan['whole']}
    # Earlier releases attached registered extras beneath the show's folder
    # without making them independent work rows. Never adopt a stray STRM.
    if whole:
        for name, raw in db.execute("""SELECT dest,plan FROM intake WHERE storage=? AND status='done'
                                       AND slot IS NOT NULL""", (app.storage,)):
            if not name or not raw or json.loads(raw).get('action') != 'extra':
                continue
            path = Path(name)
            if not app.video(path) or not any(path.is_relative_to(app.movies.parent / p) for p in plan['whole']):
                continue
            video = app.local(path)
            if video.exists():
                _check(_regular(video).read_bytes() == app.strm(path))
                videos.add(video)
    for folder in whole:
        _check(folder.parent.parent == library and folder.resolve() == folder and folder.is_dir())
        for path in folder.rglob('*'):
            _check(not path.is_symlink())
            if not path.is_dir():
                if path.suffix.lower() in set(settings.RMT_MEDIAEXT) | {'.strm'}:
                    _check(path in videos)
                files.add(_regular(path))
    for video in videos - files:
        siblings = list(video.parent.iterdir())
        stems = {p.stem for p in siblings if p.suffix.lower() == '.strm'}
        for p in siblings:
            ext = p.suffix.lower()
            if (p == video or p == video.with_suffix('.nfo')
                    or (ext in SUB and base(p, stems) == video.stem)
                    or (ext in {'.jpg', '.jpeg', '.webp', '.png'} and
                        p.stem in {video.stem, video.stem + '-thumb', video.stem + '-poster'})):
                files.add(_regular(p))
    _check(videos <= files)
    return {str(p.relative_to(library)): _hash(p) for p in sorted(files)}


def _directory(app, key):
    folder = app.state / 'quarantine' / key
    _check(re.fullmatch('[a-f0-9]{32}', key) and folder.resolve() == folder)
    return folder


def _copy(src, dst, sha):
    dst.parent.mkdir(parents=True, exist_ok=True)
    _check(dst.resolve() == dst)
    with _regular(src).open('rb') as f, dst.open('xb') as out:
        shutil.copyfileobj(f, out)
        out.flush()
        os.fsync(out.fileno())
    shutil.copystat(src, dst)
    _check(_hash(dst) == sha)


def _recover(app, db, library, key, plan):
    # 'ready' is durable before the first unlink. A lost transaction restores
    # missing originals from verified copies without overwriting a new file.
    folder = _directory(app, key)
    for name, sha in plan['files'].items():
        dest = library / name
        _check(dest.is_relative_to(library) and '..' not in dest.parts)
        if not dest.exists():
            _check(_hash(folder / name) == sha)
            _copy(folder / name, dest, sha)
        _check(_hash(dest) == sha)
    db.execute('DELETE FROM retire_plan WHERE id=?', (key,))
    db.execute("UPDATE quarantine SET state='done' WHERE id=?", (key,))


def _isolate(app, db, library, key, plan, now):
    folder = _directory(app, key)
    for name, rev, _ in plan['rows']:
        _check(db.execute('SELECT 1 FROM work WHERE path=? AND rev=?', (name, rev)).fetchone())
    files = plan['files'] = _local_files(app, db, library, plan)
    folder.parent.mkdir(exist_ok=True)
    # Plugin data and /library may be different mounts. Finish and verify
    # every copy before removing any original.
    with TemporaryDirectory(dir=folder.parent) as scratch:
        stage = Path(scratch) / key
        for name, sha in files.items():
            _copy(library / name, stage / name, sha)
        stage.rename(folder)
    db.execute("INSERT INTO quarantine VALUES(?,'ready',?,?,?)", (key, now, now, json.dumps(plan)))
    db.execute('BEGIN IMMEDIATE')
    try:
        for name, rev, _ in plan['rows']:
            _check(db.execute('DELETE FROM work WHERE path=? AND rev=?', (name, rev)).rowcount == 1)
            receipt = db.execute("""UPDATE intake SET slot=NULL WHERE storage=? AND dest=? AND status='done'
                                    AND slot IS NOT NULL RETURNING id""", (app.storage, name)).fetchone()
            db.execute('INSERT OR REPLACE INTO retired VALUES(?,?,?)', (app.storage, name, receipt and receipt[0]))
        _check(app.enabled and files == _local_files(app, db, library, plan))
        for name, sha in files.items():
            src = library / name
            _check(_hash(src) == sha)
            src.unlink()
        for name in plan['whole']:
            root = library / name
            for child in sorted(root.rglob('*'), reverse=True):
                _check(child.is_dir() and not child.is_symlink())
                child.rmdir()
            root.rmdir()
        db.execute("UPDATE quarantine SET state='notify' WHERE id=?", (key,))
        db.execute('DELETE FROM retire_plan WHERE id=?', (key,))
        db.commit()
    except Exception:
        db.rollback()
        _recover(app, db, library, key, plan)
        raise


def _removed(app, library, plan):
    paths = {str(library / name) for name in plan['whole'] if not (library / name).exists()}
    targets = set()
    for name, _, _ in plan['rows']:
        path = Path(name)
        if not app.local(path).exists():
            paths.add(str(app.local(path)))
            targets.add(app.strm(path).decode())
    if not paths:
        return True
    folders = tuple(str(library / name) + '/' for name in plan['whole'] if str(library / name) in paths)
    app.jelly('/Library/Media/Updated', {'Updates': [
        dict(Path=p, UpdateType='Deleted') for p in sorted(paths)]})
    start, total = 0, None
    while app.enabled:
        page = app.jelly('/Items?Recursive=true&IncludeItemTypes=Movie,Series,Season,Episode'
                         f'&Fields=Path,MediaSources&StartIndex={start}&Limit=200')
        if total is not None and total != page['TotalRecordCount']:
            return False
        total = page['TotalRecordCount']
        for item in page['Items']:
            for source in (item, *(item.get('MediaSources') or [])):
                path = source.get('Path') or ''
                if path in paths or path in targets or path.startswith(folders):
                    return False
        start += len(page['Items'])
        if start == page['TotalRecordCount']:
            return True
        if not page['Items'] or start > page['TotalRecordCount']:
            return False


def maintain(app, db, library, now):
    rows = db.execute("""SELECT * FROM quarantine WHERE state='ready' OR (state='notify' AND due<=?)
                         OR (state='done' AND created<=?)""", (now, now-30*86400)).fetchall()
    for row in rows:
        key, plan = row['id'], json.loads(row['plan'])
        if _scope(app) != plan['scope']:
            continue
        if row['state'] == 'ready':
            _recover(app, db, library, key, plan)
        elif row['state'] == 'notify':
            db.execute('UPDATE quarantine SET due=? WHERE id=?', (now+120, key))
            try:
                if _removed(app, library, plan):
                    db.execute("UPDATE quarantine SET state='done' WHERE id=?", (key,))
            except Exception:
                logger.warning('Jellyfin 下架通知或索引核对失败，稍后再试')
        else:
            try:
                folder = _directory(app, key)
                for p in folder.rglob('*'):
                    _check(not p.is_symlink() and (p.is_dir() or _hash(p) == plan['files'][str(p.relative_to(folder))]))
                if folder.exists():
                    shutil.rmtree(folder)
                db.execute('DELETE FROM quarantine WHERE id=?', (key,))
            except (ValueError, OSError, KeyError):
                logger.warning('隔离区内容有变化，保留待核')


def advance(app, db, library, now):
    row = db.execute("SELECT * FROM retire_plan WHERE state!='review' AND due<=?", (now,)).fetchone()
    if not row:
        return
    plan, key = json.loads(row['plan']), row['id']
    with (app.state / 'warm.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        # Never reuse a listing made before the second reading is due.
        app.cache.clear()
        if _scope(app) != plan['scope'] or not _still_missing(app, plan):
            db.execute('DELETE FROM retire_plan WHERE id=?', (key,))
            return
        if plan['pause'] and row['state'] != 'approved':
            db.execute("UPDATE retire_plan SET state='review' WHERE id=?", (key,))
            text = f'拟下架 {len(plan["works"])} 部作品，超过保护上限。整批已暂停，请在插件页面核对并确认下架。'
            app.systemmessage.put(text, level='warning')
            if not alert.endpoint(app.cfg) or not alert.send(app, text):
                logger.warning(text)
            return
        try:
            _isolate(app, db, library, key, plan, now)
        except (ValueError, OSError):
            db.execute('DELETE FROM retire_plan WHERE id=?', (key,))
            logger.warning('本地清单冲突或无法隔离，本批停止下架')
            return
        maintain(app, db, library, now)
