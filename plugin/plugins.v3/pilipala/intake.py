"""Single-writer intake. Never retry a submitted move, even after a lost response."""
from collections import defaultdict
from contextlib import closing, contextmanager
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from time import time
from uuid import uuid4
import fcntl
import json
import re
import sqlite3
import unicodedata

from app.schemas.file import FileItem
from app.sdk.config import settings
from app.sdk.logging import logger

from . import alert, facts
from .files import Alist, CloudError, blocked as is_blocked, create

EXTRAS = {'trailers', 'featurettes', 'interviews', 'behind the scenes', 'extras', 'deleted scenes', 'scenes'}
VERSION = '1.2.0'
BLOCKED = '网盘已屏蔽此文件'
WARM_BLOCKED = 3  # Terminal review, distinct from 2 (retry on the next reconciliation).


def _rules():
    from . import rules
    return rules


def install(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS backoff(step TEXT PRIMARY KEY, failures INTEGER, until REAL);
        CREATE TABLE IF NOT EXISTS intake(
            id TEXT PRIMARY KEY, storage TEXT, src TEXT, stamp TEXT, bundle TEXT, seen REAL,
            status TEXT, reason TEXT, evidence TEXT, plan TEXT, dest TEXT, slot TEXT, actual TEXT,
            confirmed INTEGER DEFAULT 0, memory TEXT, activated REAL, version TEXT,
            actor TEXT, preview_id TEXT, selection TEXT, revoked TEXT,
            UNIQUE(storage, src, stamp), UNIQUE(storage, slot));
        CREATE INDEX IF NOT EXISTS intake_dest ON intake(dest);
    """)
    columns = {row[1] for row in db.execute('PRAGMA table_info(intake)')}
    if 'retry_since' not in columns:
        db.execute('ALTER TABLE intake ADD COLUMN retry_since REAL')
    if 'original_src' not in columns:
        db.execute('ALTER TABLE intake ADD COLUMN original_src TEXT')
    if 'followups' not in columns:
        db.execute('ALTER TABLE intake ADD COLUMN followups TEXT')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _key(path):
    return unicodedata.normalize('NFC', str(path)).casefold()


def _stamp(item):
    return _json([item.size, item.modify_time, item.fileid])


def _roots(app):
    return dict(movie=app.movies, series=app.shows, anime=app.anime)


class Hold(Exception):
    """Local reason safe for the administrator page."""


def _require(ok, message):
    if not ok:
        raise Hold(message)


def incoming_name(path):
    from . import valid
    # A publisher's " #15" can be a source episode number. Never relax target URL checks.
    return valid(path.with_name(re.sub(r'(?<= )#(?=\d{1,4}\b)', '', path.name))) if path.name else False


def _listing(cloud, storage, folder, *, incoming=False):
    from . import valid
    found = {}
    parent = FileItem(storage=storage, type='dir', path=str(folder))
    for row in cloud.list(parent, refresh=True, strict=True):
        path = Path(row.path or '')
        if (row.storage != storage or row.type not in ('file', 'dir') or
                path.parent != folder or path.name != row.name or path in found):
            raise ValueError('目录回包不完整。')
        if valid(path) or (incoming and row.type == 'file' and incoming_name(path)):
            found[path] = row
    return found


def _incoming(app, cloud, folder):
    # A saved source path may outlive a package. Recheck it before reading that directory.
    parent = app.inbox
    for part in folder.relative_to(parent).parts:
        child = parent / part
        item = _listing(cloud, app.storage, parent).get(child)
        if not item or item.type != 'dir':
            return {}
        parent = child
    return _listing(cloud, app.storage, folder, incoming=True)


def _walk(app, cloud, folder, *, observed=False):
    rows = _listing(cloud, app.storage, folder, incoming=True) if observed else _incoming(app, cloud, folder)
    for path, item in rows.items():
        if not app.enabled:
            raise InterruptedError
        if item.type == 'dir':
            yield from _walk(app, cloud, path, observed=True)
        else:
            yield path, item


def _manual(body):
    with closing(HTTPConnection('127.0.0.1', settings.PORT, timeout=120)) as conn:
        conn.request('POST', settings.API_V1_STR+'/transfer/manual', _json(body).encode(),
                     {'X-API-KEY': settings.API_TOKEN, 'Content-Type': 'application/json'})
        with conn.getresponse() as response:
            if response.status != 200:
                raise ConnectionError
            return json.load(response)


def _request(item, plan, root):
    tv = plan['action'] == 'episode'
    body = dict(fileitem=item.model_dump(mode='json', exclude={'children', 'thumbnail', 'url'}, exclude_none=True),
                media_source='themoviedb', media_id=str(plan['media_id']), type_name='电视剧' if tv else '电影',
                target_storage=item.storage, target_path=str(root), transfer_type='move', scrape=False,
                library_type_folder=False, library_category_folder=False, skip_success=True, reorganize=False)
    if tv:
        body.update(season=plan['season'], episode_detail='-'.join(map(str, plan['episodes'])))
    return body


def _result(reply, src):
    rows = (reply.get('data') or {}).get('items')
    _require(reply.get('success') is True and isinstance(rows, list) and len(rows) == 1,
             '整理器没有返回唯一的成功明细。')
    row = rows[0]
    _require(row.get('source') == src and row.get('success') is True and not row.get('overwrite_skipped'),
             '来源不符、被跳过或整理失败。')
    return row


def _preview(db, key, body, plan, dst):
    row = _result(_manual(dict(body, preview=True)), body['fileitem']['path'])
    actual = row.get('target')
    db.execute('UPDATE intake SET actual=? WHERE id=?', (actual, key))
    _require(row.get('source_storage') == body['target_storage'], '预览源存储不一致。')
    if row.get('source_item') is not None:
        original, returned = (FileItem.model_validate(f) for f in (body['fileitem'], row['source_item']))
        _require(returned.type == 'file' and returned.path == original.path and returned.storage == original.storage
                 and _stamp(returned) == _stamp(original), '预览返回的来源或版本不一致。')
    _require(row.get('type') == body['type_name'], '预览作品类型不一致。')
    if plan['action'] == 'episode':
        numbers = plan['episodes']
        _require(row.get('season') == plan['season'] and row.get('episode') == numbers[0] and
                 (row.get('episode_end') if row.get('episode_end') is not None else row.get('episode')) == numbers[-1],
                 '预览的季号、起始集或结束集不符。')
    if plan['root'] != 'anime':
        _require(row.get('title') == plan['title_year'] and str(row.get('media_id', plan['media_id'])) ==
                 str(plan['media_id']), '预览作品与裁决不符。')
        if plan['action'] == 'movie':
            _require(all(row.get(k) is None for k in ('season', 'episode', 'episode_end')), '电影预览不应出现季集。')
    if dst is not None:
        _require(actual == str(dst), '预览路径与裁决不符，请对照预期和实际落点。')
    return actual


def _plan(app, db, row, package, verdict, entry):
    """For stock templates verify a first proposal, then reserve it for a second exact preview."""
    from . import valid
    plan = _describe(verdict, entry)
    if plan['root'] == 'anime' or plan['action'] == 'extra':
        return plan
    root = _roots(app)[plan['root']]
    src = Path(row['src'])
    body = _request(package[src], plan, root)
    actual = _preview(db, row['id'], body, plan, None)
    dst = Path(actual or '')
    _require(valid(dst) and dst.is_relative_to(root) and str(dst) == actual and dst.suffix == src.suffix,
             '预览落点越界、名称不安全或扩展名变化。')
    relative = dst.relative_to(root)
    tv = plan['action'] == 'episode'
    _require(len(relative.parts) == (3 if tv else 2), '预览目录层级不符。')
    ids = re.findall(r'(?i)tmdb(?:id)?[= :_-]+(\d+)\b', str(relative))
    _require(all(int(mid) == plan['media_id'] for mid in ids), '预览路径里的作品编号冲突。')
    _require(not plan.get('existing_dir') or relative.parts[0] == plan['existing_dir'], '预览未沿用已有作品目录。')
    if tv:
        labels = re.findall(r'(?i)S(\d+)E(\d+)(?:-?E?(\d+))?', dst.stem)
        _require(len(labels) == 1, '剧集文件名缺少唯一季集号。')
        season, first, last = labels[0]
        _require((int(season), int(first), int(last or first)) ==
                 (plan['season'], plan['episodes'][0], plan['episodes'][-1]), '剧集文件名里的季集不符。')
    plan['dest'] = str(relative)
    return plan


def publication(db, path):
    row = db.execute("SELECT plan FROM intake WHERE dest=? AND status='done' AND slot IS NOT NULL", (str(path),)).fetchone()
    if not row:
        row = db.execute('SELECT plan FROM manual WHERE path=? AND plan IS NOT NULL', (str(path),)).fetchone()
    return json.loads(row[0]) if row else None


def receipt(db, src, dest):
    """Events may race the synchronous manual response. They cannot certify a landing."""
    params = (src.storage, src.path, dest.path)
    row = db.execute('SELECT * FROM intake WHERE storage=? AND src=? AND dest=? AND slot IS NOT NULL',
                     params).fetchone()
    if not row or dest.storage != src.storage or _stamp(src) != row['stamp']:
        return False
    if row['status'] in ('moving', 'uncertain'):
        db.execute('UPDATE intake SET confirmed=1 WHERE id=? AND confirmed=0', (row['id'],))
    return row['status'] == 'done' and json.loads(row['plan'])['action'] != 'extra'


def _library_plan(app, path, lookup):
    root = next(k for k, p in _roots(app).items() if path.is_relative_to(p))
    parts = path.relative_to(_roots(app)[root]).parts
    movie = root == 'movie'
    _require(len(parts) == (2 if movie else 3), '请核对作品目录和季目录。')
    found = re.search(r'\[tmdbid=([1-9]\d{0,9})\]$', parts[0])
    _require(found and parts[0].casefold().count('[tmdbid=') == 1, '请在作品目录末尾标明唯一的 [tmdbid=编号]。')
    identity = int(found[1])
    kind = 'movie' if movie else 'episode'
    plan = dict(action=kind, kind=kind, root=root, media_id=identity)
    if not movie:
        matches = list(re.finditer(r'(?i)(?:^|[ ._-])S(\d+)E(\d+)(?:-E(\d+))?(?=$|[ ._-])', path.stem))
        _require(len(matches) == 1, '请标明唯一的季集号，例如 S01E02。')
        number, first, last = matches[0].groups()
        season = int(number)
        episodes = [int(first)] + ([int(last)] if last else [])
        # Imported shows use 'Season 1'. Verified anime metadata requires two digits.
        folders = {f'Season {season:02}'} | (set() if root == 'anime' else {f'Season {season}'})
        _require(parts[1] in folders and episodes[0] > 0 and
                 (not last or episodes[1] == episodes[0]+1) and
                 not re.match(r'(?i)[ ._-]+E?\d{1,3}\b', path.stem[matches[0].end():]),
                 '请核对季目录和集号。')
        if root == 'anime':
            tag = f'S{season:02}E{episodes[0]:02}' + (f'-E{episodes[1]:02}' if last else '')
            _require(re.search(' ' + tag + r'(?: - .+)?$', path.stem), '请按番剧季集格式命名。')
        plan.update(season=season, episodes=episodes)
    data = lookup(kind, identity)
    _require(data and (data['kind'], data['media_id']) == (kind, identity), '作品编号未核实。')
    if not movie:
        table = data['seasons'][str(season)]
        ids = [table[str(n)] for n in episodes]
        _require(all(type(i) is int and i > 0 for i in ids) and len(set(ids)) == len(ids), '季集未核实。')
        plan.update(episode_ids=ids, countries=data.get('countries', []))
    return plan


def scannable(db, path, baseline, *, app=None, lookup=None):
    row = db.execute('SELECT status,plan FROM intake WHERE dest=? AND slot IS NOT NULL', (str(path),)).fetchone()
    if row:
        db.execute('DELETE FROM manual WHERE path=?', (str(path),))
        return row['status'] == 'done' and json.loads(row['plan'])['action'] != 'extra'
    if baseline or db.execute('SELECT 1 FROM work WHERE path=?', (str(path),)).fetchone():
        return True
    if not app or any(part.casefold() in EXTRAS for part in path.parent.parts):
        return False
    key = app.storage, str(path)
    try:
        plan = _json(_library_plan(app, path, lookup))
        reason = None
    except Exception as error:
        plan = None
        reason = str(error) if isinstance(error, Hold) else '作品编号或季集尚未核实，请核对后重新扫描。'
        alert.hold(db, 'manual-' + sha256(str(path).encode()).hexdigest())
    db.execute('INSERT OR REPLACE INTO manual VALUES(?,?,?,?)', (*key, plan, reason))
    return plan is not None


def rename(app, data):
    """Keep the verified destination when a new source name would reapply the site template."""
    source = data.source_item
    if (not app.enabled or not source or source.storage != app.storage or source.path != data.source_path
            or data.path not in app.roots or data.updated):
        return
    with closing(app.database()) as db:
        row = db.execute("""SELECT plan,original_src FROM intake WHERE storage=? AND src=? AND stamp=?
                            AND status IN ('preview','moving')""",
                         (app.storage, source.path, _stamp(source))).fetchone()
    if not row:
        return
    plan = json.loads(row['plan'])
    root = plan['root']
    if data.path != _roots(app).get(root):
        return
    if root != 'anime' and (not row['original_src'] or source.name != Path(plan['dest']).name):
        return
    meta, media = (data.rename_dict.get(key) for key in ('__meta__', '__mediainfo__'))
    if not meta or not media or facts.tmdb_id(media) != plan['media_id']:
        return
    if root == 'movie':
        if (plan['action'] != 'movie' or media.type.value != '电影'
                or meta.begin_season is not None or meta.episode_list):
            return
    elif (plan['action'] != 'episode' or media.type.value != '电视剧'
          or meta.begin_season != plan['season'] or list(meta.episode_list or []) != plan['episodes']):
        return
    data.updated, data.updated_str, data.source = True, plan['dest'], 'Pilipala'


def _describe(verdict, entry):
    from . import valid
    plan = verdict._asdict()
    relative = Path(verdict.dest)
    _require(verdict.dest and not relative.is_absolute() and str(relative) == verdict.dest and valid(Path('/')/relative)
             and relative.suffix == Path(verdict.path).suffix, '目标名或扩展名不合法。')
    candidates = [m for m in entry['candidates'] if m['media_id'] == verdict.media_id and
                  m['kind'] == ('movie' if verdict.root == 'movie' else 'episode')]
    _require(len(candidates) == 1, '作品类型或编号不唯一。')
    media = candidates[0]
    if entry.get('require_mp') or (verdict.root in ('series', 'movie') and verdict.action != 'extra'
                                  and not entry.get('correction')):
        mp = entry.get('mp') or {}
        _require((mp.get('kind'), mp.get('media_id')) == (media['kind'], media['media_id']),
                 '整理器尚未确定影片或剧集身份。')
    if verdict.root != 'anime' and verdict.action != 'extra':
        plan.update(title_year=f"{media['title']} ({media['year']})",
                    existing_dir=media.get('registered_dir') or media.get('existing_dir'))
    ids = []
    if verdict.action == 'episode':
        eps = list(verdict.episodes)
        _require(type(verdict.season) is int and verdict.season >= 0 and len(eps) in (1, 2)
                 and all(type(n) is int and n > 0 for n in eps) and eps[-1] - eps[0] == len(eps)-1, '季集范围不明确。')
        table = media.get('seasons', {}).get(str(verdict.season), {})
        ids = [table.get(str(n)) for n in eps]
        _require(all(ids) and len(set(ids)) == len(ids), '默认季表缺少对应的单集。')
    if verdict.action == 'extra':
        _require(relative.parent.name in EXTRAS and relative.name == Path(verdict.path).name and
                 len(relative.parts) in (3, 4), '附加内容不能改名或跨目录。')
    plan.update(episode_ids=ids, countries=media.get('countries', []))
    return plan


def _parents(app, cloud, root, dst, create_extra=False):
    """Refresh in parent order. A missing parent is not an empty directory returned from cache."""
    parent = root
    for part in dst.parent.relative_to(root).parts:
        directory = _listing(cloud, app.storage, parent)
        child = parent/part
        _require(not any(p != child and _key(p) == _key(child) for p in directory), '目录名存在近似冲突。')
        if child not in directory:
            if not create_extra:
                return {}
            _require(child == dst.parent and part in EXTRAS, '附加内容所属目录尚未入库。')
            _require(cloud.create_folder(FileItem(storage=app.storage, path=str(parent), type='dir'), part),
                     '创建附加目录失败。')
            directory = _listing(cloud, app.storage, parent)
        _require(child in directory and directory[child].type == 'dir', '父目录无法确认。')
        parent = child
    return _listing(cloud, app.storage, parent)


def _validate(app, cloud, src, stamp, root, dst, *, former=None):
    rows = _incoming(app, cloud, src.parent)
    _require(former not in rows, '原名文件重新出现，请核对来源。')
    _require(src in rows and _stamp(rows[src]) == stamp and rows[src].type == 'file', '来件已经变化，请重新核对。')
    middle = src.with_name(dst.name)
    _require(not any(p != src and _key(p) == _key(middle) for p in rows), '源目录已存在改名后的文件。')
    target = _parents(app, cloud, root, dst)
    _require(not any(_key(p.with_suffix('')) == _key(dst.with_suffix('')) for p in target),
             '目标已有同名文件或相同 STRM 名。')
    local = app.local(dst)
    _require(not local.exists() and not local.is_symlink() and not (local.parent.is_dir() and
             any(_key(p) == _key(local) for p in local.parent.iterdir())), '本地已有同名条目。')
    return rows[src]


def _parent_item(app, db, dst, plan):
    parent = dst.parent.parent
    for row in db.execute('SELECT path FROM work WHERE signature IS NOT NULL'):
        path = Path(row[0])
        if path.parent == parent or path.parent.parent == parent:
            info = publication(db, path)
            if (info and info['media_id'] == plan['media_id'] and info['root'] == plan['root']
                    and app.local(path).is_file()):
                return app.local(path).parent if path.parent == parent else app.local(path).parent.parent
    raise Hold('请先核实附加内容所属的正片已入库。')


def _settle(app, db, cloud, key):
    row = db.execute('SELECT * FROM intake WHERE id=?', (key,)).fetchone()
    src, dst, plan = Path(row['src']), Path(row['dest']), json.loads(row['plan'])
    source = _incoming(app, cloud, src.parent)
    target = _parents(app, cloud, _roots(app)[plan['root']], dst)
    size, _, fid = json.loads(row['stamp'])
    item = target.get(dst)
    if (row['confirmed'] != 1 or src in source or src.with_name(dst.name) in source or not item
            or (row['original_src'] and Path(row['original_src']) in source)
            or item.type != 'file' or item.size != size or (fid and item.fileid != fid)
            or sum(_key(p.with_suffix('')) == _key(dst.with_suffix('')) for p in target) != 1):
        _hold(db, key, '移动结果未核实，禁止重提。')
        return False
    if plan['action'] == 'extra':
        parent = _parent_item(app, db, dst, plan)
        local = app.local(dst)
        local.parent.mkdir(parents=True, exist_ok=True)
        create(local, app.strm(dst))
        app.jelly('/Library/Media/Updated', {'Updates': [{'Path': str(parent), 'UpdateType': 'Modified'}]})
    db.execute('BEGIN IMMEDIATE')
    try:
        if plan['action'] != 'extra':
            db.execute('INSERT INTO work(path,src,size,due,warm) VALUES(?,?,?,?,1)',
                       (str(dst), str(src), size, int(time())+60))
        db.execute("UPDATE intake SET status='done',activated=?,reason='' WHERE id=?", (time(), key))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return True


def _hold(db, key, reason, *, retry=False, renamed=None):
    # The connection autocommits. Enqueue the opaque review ID before publishing the state change.
    with db:
        db.execute('BEGIN IMMEDIATE')
        if renamed:
            # Transfer the unresolved name, never the old confirmation or sibling approvals.
            db.execute("""UPDATE intake SET original_src=NULL,selection=NULL,memory=NULL,followups=NULL
                          WHERE id=?""", (renamed['id'],))
            db.execute("""UPDATE intake SET original_src=?,evidence=?,plan=NULL,actor=NULL,selection=NULL,
                          memory=NULL,followups=NULL WHERE id=?""",
                       (renamed['original_src'], renamed['evidence'], key))
        changed = db.execute("""UPDATE intake SET reason=?,preview_id=NULL,
            status=CASE WHEN status IN ('moving','uncertain') THEN 'uncertain' ELSE ? END,
            slot=CASE WHEN status IN ('moving','uncertain') THEN slot END WHERE id=?""",
            (reason, 'retry' if retry else 'hold', key))
        if not changed.rowcount:
            return
        if retry:
            now = time()
            since, = db.execute("""UPDATE intake SET retry_since=coalesce(retry_since,?)
                                   WHERE id=? RETURNING retry_since""", (now, key)).fetchone()
            if now - since > 86400:
                # A later, actionable hold must still receive its own reminder.
                alert.hold(db, sha256(('retry:'+key).encode()).hexdigest())
        else:
            alert.hold(db, key)


def _rename_source(app, db, cloud, row, source, package, dst):
    """Alist.move ignores rename failure. Submit only a verified, same-name move."""
    src = Path(row['src'])
    middle = src.with_name(dst.name)
    _require(app.enabled and cloud.rename(source, dst.name) is True, '改名未成功，未提交移动。')
    rows = _incoming(app, cloud, src.parent)
    _require(src not in rows and middle in rows and rows[middle].type == 'file'
             and sum(_key(p) == _key(middle) for p in rows) == 1, '改名后未确认唯一来源。')
    renamed = rows[middle]
    stamp = _stamp(renamed)
    revised = dict(package)
    revised.pop(src)
    revised[middle] = renamed
    try:
        updated = db.execute("""UPDATE intake SET original_src=coalesce(original_src,src),src=?,stamp=?,bundle=?
                                WHERE id=? AND status='preview'""",
                             (str(middle), stamp, _bundle(revised), row['id']))
    except sqlite3.IntegrityError:
        raise Hold('新名字已有记录，未提交移动。') from None
    size, _, fid = json.loads(row['stamp'])
    _require(updated.rowcount == 1 and renamed.size == size and renamed.modify_time
             and (not fid or renamed.fileid == fid), '改名后文件信息不符，未提交移动。')
    return middle, renamed, stamp, revised


def _submit(app, db, cloud, row, plan, package, *, preview=False, memory=None, actor=None, current=(),
            followups=None):
    """Reserve both names before preview. Only the moving state can submit a move."""
    key, src = row['id'], Path(row['src'])
    root = _roots(app)[plan['root']]
    dst = root / plan['dest']
    slot = _key(dst.with_suffix(''))
    _require(not db.execute('SELECT 1 FROM work WHERE path=?', (str(dst),)).fetchone(), '同名的一份已经收下，这一份等你决定')
    try:
        db.execute("""UPDATE intake SET plan=?,dest=?,slot=?,status='preview',actual=NULL,
                      memory=?,actor=?,version=?,followups=? WHERE id=?""",
                   (_json(plan), str(dst), slot, _json(memory) if memory else None, actor, VERSION,
                    _json(followups) if followups and not preview else None, key))
    except sqlite3.IntegrityError:
        raise Hold('另一来源已占用目标名。') from None
    source = _validate(app, cloud, src, row['stamp'], root, dst)
    extra = plan['action'] == 'extra'
    if extra:
        _parent_item(app, db, dst, plan)
    else:
        body = _request(source, plan, root)
        _preview(db, key, body, plan, dst)
    if preview:
        db.execute("UPDATE intake SET status='hold',slot=NULL WHERE id=?", (key,))
        return
    _require(app.enabled, '插件已停用。')
    _require(_versions(app, db, cloud, plan, current) == plan.get('versions', []),
             '已有版本发生变化，请重新核对。')
    # The preview may have outlived an upload. Check all siblings, including nested partial files.
    top = app.inbox / src.relative_to(app.inbox).parts[0]
    if top != src:
        _require(_bundle(dict(_walk(app, cloud, top))) == _bundle(package), '同一包来件已经变化，请重新核对。')
    source = _validate(app, cloud, src, row['stamp'], root, dst)
    if extra:
        _parents(app, cloud, root, dst, create_extra=True)
        source = _validate(app, cloud, src, row['stamp'], root, dst)
    elif src.name != dst.name:
        former = src
        src, source, stamp, revised = _rename_source(app, db, cloud, row, source, package, dst)
        body = _request(source, plan, root)
        _preview(db, key, body, plan, dst)
        _require(_versions(app, db, cloud, plan, current) == plan.get('versions', []),
                 '已有版本发生变化，请重新核对。')
        if top != former:
            _require(_bundle(dict(_walk(app, cloud, top))) == _bundle(revised), '改名后同包来件已经变化。')
        _validate(app, cloud, src, stamp, root, dst, former=former)
    _require(app.enabled and db.execute("""UPDATE intake SET status='moving',preview_id=NULL
             WHERE id=? AND status='preview' AND slot=?""", (key, slot)).rowcount == 1, '提交条件已变化。')
    if extra:
        _require(cloud.move_item(source, dst.parent, dst.name), '附加内容移动结果不明。')
    else:
        reply = _manual(dict(body, preview=False))
        try:
            result = _result(reply, str(src))
            _require(result.get('target') in (None, str(dst)), '整理回执目标冲突。')
            _require(result.get('state') in ('completed', 'accepted'), '整理未完成，请核对原任务。')
        except Hold:
            # A conflicting reply cannot be cleared by an earlier or later success event.
            db.execute('UPDATE intake SET confirmed=-1 WHERE id=?', (key,))
            raise
        if result['state'] == 'accepted':
            return _settle(app, db, cloud, key)
    db.execute('UPDATE intake SET confirmed=1 WHERE id=?', (key,))
    return _settle(app, db, cloud, key)


LATE = '这一集已经有了，另一个版本等你决定'
LATE_MOVIE = '这部电影已经有了，另一个版本等你决定'


def _versions(app, db, cloud, plan, current):
    """Only identical episode sets can share a listing as different editions."""
    if plan['action'] not in ('movie', 'episode'):
        return []
    root = _roots(app)[plan['root']]
    dst = root / plan['dest']
    matched = set()
    wanted = set(plan.get('episodes') or ())
    folder = _parents(app, cloud, root, dst)

    def compare(path, episodes=None):
        if episodes is not None:
            shared = [n for n in wanted if n in episodes]
            if not shared:
                return
            if len(shared) != len(wanted) or len(shared) != len(episodes):
                # A retired file can leave both a receipt and a work row behind.
                if (str(path) not in current and path.parent == dst.parent and path not in folder
                        and not app.local(path).exists()):
                    return
                number = f"S{plan['season']:02d}E{min(shared):02d}"
                raise Hold(f'和已收下的 {number} 重叠，不能同时上架')
        if str(path) not in current:
            matched.add(path.name)

    recorded = set()
    for record in db.execute("SELECT dest,plan FROM intake WHERE storage=? AND status='done' AND slot IS NOT NULL", (app.storage,)):
        old = json.loads(record['plan'])
        path = Path(record['dest'])
        recorded.add(path)
        if old.get('media_id') != plan['media_id'] or old['action'] != plan['action']:
            continue
        if old['action'] == 'movie':
            compare(path)
        elif old['season'] == plan['season']:
            compare(path, set(old['episodes']))

    # Use the filename only when no verified plan describes this library file.
    known = {Path(r[0]) for r in db.execute('SELECT path FROM work') if Path(r[0]).parent == dst.parent}
    for path in known | {p for p, obj in folder.items() if obj.type == 'file' and p.suffix.lower() in settings.RMT_MEDIAEXT}:
        if path in recorded or path == dst:
            continue
        if plan['action'] == 'movie':
            compare(path)
            continue
        number = re.search(r'(?i)S(\d+)E(\d+)(?:(?:-E?|E)(\d+))?', path.stem)
        if not number:
            matched.add(path.name)
        elif int(number[1]) == plan['season']:
            compare(path, range(int(number[2]), int(number[3] or number[2]) + 1))
    return sorted(matched)


def _existing(app, db, cloud, evidence):
    # Existing TV series stay in the same library. A numerical movie ID is unrelated.
    catalog = defaultdict(set)
    for root in ('movie', 'series', 'anime'):
        for folder, item in _listing(cloud, app.storage, _roots(app)[root]).items():
            if item.type != 'dir':
                continue
            match = re.search(r'(?i)tmdb(?:id)?[= :_-]+(\d+)\b', folder.name)
            if match:
                kind = 'movie' if root == 'movie' else 'episode'
                catalog[kind, int(match[1])].add((root, folder.name))
    for row in db.execute("SELECT plan FROM intake WHERE storage=? AND status='done' AND slot IS NOT NULL", (app.storage,)):
        plan = json.loads(row[0])
        if plan['action'] in ('episode', 'movie'):
            catalog[plan['action'], plan['media_id']].add((plan['root'], Path(plan['dest']).parts[0]))
    for entry in evidence.values():
        for m in entry.get('candidates', []):
            dirs = list(catalog[m['kind'], m['media_id']])
            if len(dirs) > 1:
                entry['error'] = '同一作品已在多个目录出现。'
            elif dirs:
                root, folder = dirs[0]
                m.update(existing_roots=[root], registered_dir=folder)
                if re.search(r'(?i)tmdb(?:id)?[= :_-]+\d+\b', folder):
                    m['existing_dir'] = folder


def _batch(app, db, cloud, package, first_seen, correction=None, proposed=None):
    rules = _rules()
    # Ignore only the exact revision in logical collisions. Keep every physical file in package.
    ignored = {tuple(row) for row in db.execute(
        "SELECT src,stamp FROM intake WHERE storage=? AND status IN ('ignored','blocked')", (app.storage,))}
    files = [rules.File(str(path.relative_to(app.inbox)), obj.size, str(obj.modify_time))
             for path, obj in sorted(package.items()) if (str(path), _stamp(obj)) not in ignored]
    evidence = facts.gather(files)
    if correction:
        path, choice = correction
        entry = evidence[path]
        if entry.get('error') == facts.TOO_MANY and not entry.get('retry'):
            del entry['error']
        entry['correction'] = choice
    if not any(entry.get('retry') for entry in evidence.values()):
        _existing(app, db, cloud, evidence)
    memories = [json.loads(r[0]) for r in db.execute("""SELECT memory FROM intake WHERE storage=?
                AND status='done' AND memory IS NOT NULL AND revoked IS NULL AND version=? AND activated<?""",
                (app.storage, VERSION, first_seen))]
    # Single-number mappings from earlier previews are not seasonal authorizations.
    memories = [m for m in memories if 'offset' in m and 'ids' in m]
    if proposed:
        memories.append(proposed)
    verdicts = rules.judge(files, evidence, memories)
    _require([v.path for v in verdicts] == [f.path for f in files], '来件清单与裁决不一致。')
    slots = defaultdict(list)
    for v in verdicts:
        if v.dest:
            slots[(v.root, _key(Path(v.dest).with_suffix('')))].append(v.path)
    for paths in slots.values():
        if len(paths) > 1:
            for path in paths:
                evidence[path]['error'] = '同一包的多个文件将生成相同落点。'
    return files, evidence, verdicts


def _snapshot(app, cloud):
    packages = defaultdict(dict)
    for path, obj in _walk(app, cloud, app.inbox):
        packages[path.relative_to(app.inbox).parts[0]][path] = obj
    return packages


def _bundle(package):
    return sha256(_json(sorted((str(p), _stamp(x)) for p, x in package.items())).encode()).hexdigest()


def _observe(app, db, package, blocked):
    bundle = _bundle(package)
    stable = True
    waiting = {}
    for path, item in package.items():
        if not item.size or item.size < 0 or not item.modify_time or path.suffix.lower() in ('.part', '.tmp', '.!qb', '.crdownload'):
            stable = False
        if path.suffix.lower() not in settings.RMT_MEDIAEXT or path.suffix.lower() == '.strm':
            continue
        if _key(path) in blocked:
            continue
        identity = (app.storage, str(path), _stamp(item))
        db.execute("""INSERT OR IGNORE INTO intake(storage,src,stamp,id,seen,status)
                   VALUES(?,?,?,?,?,'waiting')""", (*identity, uuid4().hex, time()))
        row = db.execute('SELECT * FROM intake WHERE storage=? AND src=? AND stamp=?', identity).fetchone()
        if row['status'] in ('waiting', 'gone', 'retry'):
            # A plugin-generated name is not evidence for a replacement, even after a gap.
            renamed = db.execute("""SELECT id,original_src,evidence FROM intake
                                  WHERE storage=? AND src=? AND status='gone' AND original_src IS NOT NULL""",
                                 identity[:2]).fetchone()
            if renamed:
                _hold(db, row['id'], '改名后文件有变化，请核对是不是同一份', renamed=renamed)
                continue
            if row['bundle'] != bundle or row['status'] == 'gone':
                stable = False
                db.execute("UPDATE intake SET bundle=?,status='waiting' WHERE id=?", (bundle, row['id']))
            waiting[str(path.relative_to(app.inbox))] = row
    return waiting if stable else {}


def _pending(db, store):
    return db.execute("""SELECT * FROM intake WHERE storage=? AND status IN ('moving','uncertain')""",
                      (store,)).fetchall()


def _related(app, db, cloud, packages, anchor, memory, *, approved=None):
    """Calculate the other eligible holds in this release. Never authorize a whole folder."""
    rules = _rules()
    groups = defaultdict(dict)
    for row in db.execute("""SELECT * FROM intake WHERE storage=? AND status='hold' AND id<>?
                             AND original_src IS NULL ORDER BY src""",
                          (app.storage, anchor['id'])):
        if approved is not None and row['id'] not in approved:
            continue
        src = Path(row['src'])
        if src.parent != Path(anchor['src']).parent or json.loads(row['plan'] or '{}').get('late_version'):
            continue
        relative = src.relative_to(app.inbox)
        key = relative.parts[0]
        item = packages.get(key, {}).get(src)
        if item and _stamp(item) == row['stamp']:
            groups[key][str(relative)] = row

    current = set()
    for key, rows in groups.items():
        package = packages[key]
        files, evidence, verdicts = _batch(app, db, cloud, package, float('inf'), proposed=memory)
        for file, verdict in zip(files, verdicts):
            row = rows.get(file.path)
            if not row:
                continue
            entry = evidence[file.path]
            if entry.get('retry'):
                db.execute('UPDATE control SET retry=?', (time()+entry['retry'],))
                raise Hold('资料未取全，稍后再核对同季来件。')
            if (entry.get('error') or verdict.action != 'episode' or not rules.matches(file, evidence, memory)
                    or verdict.season != memory['season'] or len(verdict.episodes) != 1):
                continue
            try:
                plan = _plan(app, db, row, package, verdict, entry)
                dst = _roots(app)[plan['root']] / plan['dest']
                if _versions(app, db, cloud, plan, current):
                    continue
                _validate(app, cloud, Path(row['src']), row['stamp'], _roots(app)[plan['root']], dst)
            except Hold:
                continue
            spec = dict(id=row['id'], path=file.path, stamp=row['stamp'], target=str(dst),
                        media=plan['media_id'], season=plan['season'], episodes=list(plan['episodes']),
                        ids=plan['episode_ids'])
            if approved is None or approved[row['id']] == spec:
                yield spec, row, plan, package, current


def _resume(app, db, cloud, packages, anchor_id=None):
    """Re-judge after the anchor is done, including a late completion after restart."""
    ready = db.execute("""SELECT * FROM intake WHERE storage=? AND status='done' AND version=?
                         AND memory IS NOT NULL AND revoked IS NULL AND followups IS NOT NULL
                         AND (? IS NULL OR id=?)""", (app.storage, VERSION, anchor_id, anchor_id)).fetchall()
    for anchor in ready:
        approved = {p['id']: p for p in json.loads(anchor['followups'])}
        try:
            for spec, row, plan, package, current in _related(
                    app, db, cloud, packages, anchor, json.loads(anchor['memory']), approved=approved):
                try:
                    if _submit(app, db, cloud, row, plan, package, current=current, actor=anchor['actor']):
                        package.pop(Path(row['src']))
                        current.add(spec['target'])
                except Hold as error:
                    _hold(db, row['id'], str(error))
                except Exception:
                    _hold(db, row['id'], '整理接口中断，请核对原任务。')
                    raise
        except Hold:
            # Incomplete upstream evidence. Keep the exact approved list for the next round.
            return
        db.execute('UPDATE intake SET followups=NULL WHERE id=?', (anchor['id'],))


def _run(app, db, cloud):
    # A preview can rename but never move. Re-observe the actual names after interruption.
    db.execute("""UPDATE intake SET status='waiting',slot=NULL,actual=NULL,preview_id=NULL
                  WHERE storage=? AND status='preview' AND actor IS NULL""", (app.storage,))
    interrupted = db.execute("SELECT id FROM intake WHERE status='preview' AND storage=?", (app.storage,)).fetchall()
    for key, in interrupted:
        _hold(db, key, '预览中断，请重新核对。')
    blocked = set()
    for row in _pending(db, app.storage):
        _settle(app, db, cloud, row['id'])
        src = Path(row['src'])
        blocked.update((_key(src), _key(src.with_name(Path(row['dest']).name))))
        if row['original_src']:
            blocked.add(_key(row['original_src']))
    current = set()
    packages = _snapshot(app, cloud)
    _resume(app, db, cloud, packages)
    seen = {(str(p), _stamp(x)) for package in packages.values() for p, x in package.items()}
    for row in db.execute("SELECT * FROM intake WHERE storage=? AND status IN ('waiting','hold','retry','blocked')",
                          (app.storage,)):
        if (row['src'], row['stamp']) not in seen:
            db.execute("UPDATE intake SET status='gone',preview_id=NULL,retry_since=NULL WHERE id=?", (row['id'],))
    # Do not let one package with incomplete metadata monopolize every post-backoff attempt.
    retries = {Path(r[0]) for r in db.execute("SELECT src FROM intake WHERE storage=? AND status='retry'",
                                            (app.storage,))}
    for package in sorted(packages.values(), key=lambda group: not retries.isdisjoint(group)):
        waiting = _observe(app, db, package, blocked)
        for relative, row in list(waiting.items()):
            if not app.enabled:
                return
            src = Path(row['src'])
            try:
                if not is_blocked(cloud, package[src]):
                    continue
            except CloudError as error:
                if str(error.status) not in ('404', '500') or src in _incoming(app, cloud, src.parent):
                    raise
                # Re-observe this package next round. No move was submitted.
                waiting.clear()
                break
            db.execute("UPDATE intake SET status='blocked',reason=?,preview_id=NULL WHERE id=?",
                       (BLOCKED, row['id']))
            alert.hold(db, row['id'])
            del waiting[relative]
        if not waiting:
            continue
        files, evidence, verdicts = _batch(app, db, cloud, package, min(r['seen'] for r in waiting.values()))
        delay = max((entry.get('retry', 0) for entry in evidence.values()), default=0)
        if delay:
            db.execute('UPDATE control SET retry=?', (time()+delay,))
            for row in waiting.values():
                reason = evidence[str(Path(row['src']).relative_to(app.inbox))]['error']
                _hold(db, row['id'], reason, retry=True)
            return
        for v in verdicts:
            if v.path not in waiting:
                continue
            row, entry = waiting[v.path], evidence[v.path]
            key = row['id']
            db.execute('UPDATE intake SET evidence=?,plan=?,retry_since=NULL WHERE id=?', (_json(entry), _json(v._asdict()), key))
            if v.action == 'ignore':
                db.execute("UPDATE intake SET status='ignored' WHERE id=?", (key,))
                continue
            if entry.get('error') or v.action == 'hold':
                _hold(db, key, entry.get('error') or v.reason)
                continue
            try:
                plan = _plan(app, db, row, package, v, entry)
                versions = _versions(app, db, cloud, plan, current)
                if versions:
                    plan.update(late_version=True, versions=versions)
                    db.execute('UPDATE intake SET plan=? WHERE id=?', (_json(plan), key))
                    raise Hold(LATE if v.action == 'episode' else LATE_MOVIE)
                if _submit(app, db, cloud, row, plan, package, current=current):
                    package.pop(Path(row['src']))
                    current.add(str(_roots(app)[plan['root']]/plan['dest']))
            except Hold as error:
                _hold(db, key, str(error))
            except Exception:
                _hold(db, key, '整理接口中断，请核对原任务。')
                raise


def cloud_ok(db, now):
    # Idle queue ticks and local Jellyfin successes cannot clear a cloud failure.
    db.execute("DELETE FROM backoff WHERE step='cloud'")
    db.execute('UPDATE control SET retry=0 WHERE retry>0 AND retry<=?', (now,))


def backoff(db, error, now):
    limited = False
    while error is not None:
        response = getattr(error, 'response', None)
        if any(str(getattr(obj, key, None)) in ('403', '429')
               for obj in (error, response) for key in ('status', 'status_code', 'code')):
            limited = True
            break
        error = error.__cause__
    count, = db.execute("""INSERT INTO backoff VALUES('cloud',?,0)
        ON CONFLICT(step) DO UPDATE SET failures=min(3,max(failures+1,excluded.failures))
        RETURNING failures""", (3 if limited else 1,)).fetchone()
    wait = (120, 600, 1800)[count-1]
    db.execute('UPDATE control SET retry=max(retry,?)', (now+wait,))
    return wait


@contextmanager
def _locked(app):
    if not app.enabled:
        raise Hold('插件已停用。')
    with (app.state/'run.lock').open('a') as lock, closing(app.database()) as db:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Hold('整理进行中，请稍后再试。') from None
        if db.execute('SELECT 1 FROM control WHERE retry>?', (time(),)).fetchone():
            raise Hold('上游退避中，请稍后再试。')
        with facts.batch():
            try:
                yield db
            except CloudError as error:
                if not db.execute('SELECT 1 FROM control WHERE retry>?', (time(),)).fetchone():
                    backoff(db, error, time())
                raise


def round(app):
    try:
        with _locked(app) as db:
            try:
                _run(app, db, Alist(app.storage))
            except Exception as error:
                wait = backoff(db, error, time())
                logger.error(f'取件中断，{wait//60} 分钟后复查 ({type(error).__name__})')
            else:
                cloud_ok(db, time())
    except Hold:
        return


def _review_marks(path, stamp, entry, plan):
    """Display literal release marks and verified IDs. These fields never drive a decision."""
    fields = {}
    if entry.get('release_team'):
        fields['group'] = entry['release_team'] + '（MP 识别，待核）'
    size, mtime, _ = json.loads(stamp)
    rules = _rules()
    file = rules.File(str(path), size, str(mtime))
    evidence = {str(path): entry}
    fields['number'] = rules.source_number(file, evidence)
    fields['rememberable'] = not plan.get('late_version') and rules.rememberable(file, evidence)
    if plan.get('episode_ids'):
        numbers = '、'.join(f"S{plan['season']:02d}E{n:02d} 对应单集 {eid}"
                           for n, eid in zip(plan['episodes'], plan['episode_ids']))
        fields['evidence'] = f"TMDB 剧集 {plan['media_id']} 的默认季表，{numbers}"
    elif plan.get('action') == 'movie' and plan.get('media_id'):
        fields['evidence'] = f"TMDB 电影 {plan['media_id']}"
    return fields


def held(app):
    if not app.enabled:
        return []
    items = []
    with closing(app.database()) as db:
        for row in db.execute("""SELECT * FROM intake WHERE storage=?
                             AND status IN ('hold','retry','moving','uncertain','blocked') ORDER BY seen""", (app.storage,)):
            entry = json.loads(row['evidence'] or '{}')
            plan = json.loads(row['plan'] or '{}')
            path = Path(row['src']).relative_to(app.inbox)
            original = Path(row['original_src']).relative_to(app.inbox) if row['original_src'] else None
            marks = _review_marks(original or path, row['stamp'], entry, plan)
            if original or row['status'] != 'hold':
                marks['rememberable'] = False
            items.append(dict(plan, **marks, id=row['id'], item_id=row['id'], path=str(path),
                              original_path=str(original) if original else None, actual=row['actual'],
                              status=row['status'] if row['status'] in ('hold', 'retry', 'blocked') else 'uncertain',
                              reason=row['reason'] or '等待核实移动结果。', mp=entry.get('mp'),
                              candidates=entry.get('candidates', [])))
        for path, reason in db.execute('SELECT path,reason FROM manual WHERE storage=? AND reason IS NOT NULL',
                                       (app.storage,)):
            key = 'manual-' + sha256(path.encode()).hexdigest()
            items.append(dict(id=key, item_id=key, path=path, reason=reason, status='manual',
                              rememberable=False, candidates=[]))
        for path, in db.execute('SELECT path FROM work WHERE warm=?', (WARM_BLOCKED,)):
            key = 'blocked-' + sha256(path.encode()).hexdigest()
            items.append(dict(id=key, item_id=key, path=path, reason=BLOCKED, status='blocked',
                              rememberable=False, candidates=[]))
    return items


def _scope(app, row):
    memory = json.loads(row['memory'])
    if 'offset' in memory and 'ids' in memory:
        offset = memory['offset']
        first = min(int(n) for n in memory['ids'] if int(n) > 0 and int(n) + offset > 0)
        return (f"{memory['label']}《{memory['title']}》原号 {first + offset} 起 → "
                f"第 {memory['season']} 季第 {first} 集起")
    return f"{Path(row['src']).relative_to(app.inbox)}（旧版单号，已停用）"


def memories(app):
    if not app.enabled:
        return []
    with closing(app.database()) as db:
        return [dict(id=r['id'], scope=_scope(app, r), actor=r['actor'], created_at=r['activated'], version=r['version'])
                for r in db.execute("""SELECT * FROM intake WHERE storage=? AND status='done'
                        AND memory IS NOT NULL AND revoked IS NULL""", (app.storage,))]


def revoke(app, memory_id, actor):
    try:
        with _locked(app) as db:
            _require(actor and db.execute("""UPDATE intake SET revoked=? WHERE id=? AND storage=?
                     AND memory IS NOT NULL AND status='done' AND revoked IS NULL""",
                     (_json([actor, time()]), memory_id, app.storage)).rowcount, '记录不存在或已经撤销。')
            return dict(ok=True, message='已停用，不改变已入库文件。')
    except Hold as error:
        return dict(ok=False, message=str(error))


def correct(app, item_id, media_id, kind, season, episodes, remember, *, confirm=None, actor=None, accept_version=False):
    """The client never chooses a storage, path, filename, expression or episode offset."""
    try:
        with _locked(app) as db:
            row = db.execute("SELECT * FROM intake WHERE id=? AND storage=? AND status='hold'",
                             (item_id, app.storage)).fetchone()
            _require(row and actor and kind in ('movie', 'episode', 'extra', 'ignore') and
                     type(media_id) is int and type(remember) is bool and isinstance(episodes, list)
                     and all(type(n) is int for n in episodes) and (season is None or type(season) is int),
                     '选择无效或条目已更新。')
            saved = json.loads(row['plan'] or '{}')
            late = saved.get('late_version', False)
            _require(type(accept_version) is bool and accept_version == (late and kind != 'ignore')
                     and (not late or (not remember and (kind == 'ignore' or
                          (kind, media_id, season, episodes) == (saved['kind'], saved['media_id'],
                                                                 saved['season'], saved['episodes'])))),
                     '已有版本不能静默替换，请重新选择。')
            if confirm is not None:
                _require(confirm and row['preview_id'] == confirm and row['actor'] == str(actor), '请重新预览。')
            db.execute('UPDATE intake SET preview_id=NULL WHERE id=?', (item_id,))
            cloud = Alist(app.storage)
            src = Path(row['src'])
            relative = src.relative_to(app.inbox)
            packages = _snapshot(app, cloud)
            package = packages.get(relative.parts[0], {})
            _require(src in package and _stamp(package[src]) == row['stamp'], '来件变化，请重新核对。')
            choice = dict(media_id=media_id, kind=kind, season=season, episodes=episodes)
            files, evidence, verdicts = _batch(app, db, cloud, package, row['seen'], (str(relative), choice))
            file, v = next((f, v) for f, v in zip(files, verdicts) if f.path == str(relative))
            entry = evidence[v.path]
            if entry.get('retry'):
                db.execute('UPDATE control SET retry=?', (time()+entry['retry'],))
            _require(not entry.get('error') and v.action == kind and (kind == 'ignore' or
                     (v.media_id == media_id and v.season == season and list(v.episodes) == episodes)),
                     entry.get('error') or v.reason or '选择和核实结果不符。')
            plan = v._asdict() if kind == 'ignore' else _plan(app, db, row, package, v, entry)
            versions = _versions(app, db, cloud, plan, set())
            if kind != 'ignore' and bool(versions) != late:
                plan.update(late_version=bool(versions), versions=versions)
                db.execute('UPDATE intake SET plan=?,reason=? WHERE id=?',
                           (_json(plan), (LATE_MOVIE if kind == 'movie' else LATE) if versions else '已有版本变化，请重新核对。', item_id))
                raise Hold('已有版本变化，请重新核对。')
            plan.update(late_version=late, versions=versions)
            _require(not (remember and row['original_src']), '改名后的文件不能作为原始发行编法。')
            memory = _rules().memory_for(file, evidence, v) if remember else None
            _require(not remember or memory and kind == 'episode' and season and len(episodes) == 1,
                     '只可记住普通季的单集整数编法。')
            followups = []
            if memory:
                followups = [spec for spec, *_ in _related(app, db, cloud, packages, row, memory)]
            selection = _json([choice, plan, memory, followups, _bundle(package), VERSION])
            if confirm is not None:
                _require(row['selection'] == selection, '本次条件已变化，请重新预览。')
            try:
                if kind != 'ignore':
                    complete = _submit(app, db, cloud, row, plan, package, preview=confirm is None,
                                       memory=memory, actor=str(actor), followups=followups)
                elif confirm is not None:
                    db.execute("UPDATE intake SET status='ignored' WHERE id=?", (item_id,))
                    return dict(ok=True, status='ignored', message='已忽略，原件未动。')
                if confirm is None:
                    token = uuid4().hex
                    db.execute('UPDATE intake SET preview_id=?,actor=?,selection=? WHERE id=?',
                               (token, str(actor), selection, item_id))
                    result = dict(ok=True, status='preview', preview_id=token, root=plan['root'], dest=plan['dest'],
                                  message='请核对预览后确认。')
                    if memory:
                        result['memory'] = dict(_rules().memory_preview(memory),
                                                affected=[f"{r['path']} → {r['target']}" for r in followups])
                    return result
                if complete and followups:
                    # A failed sibling must never change the confirmed anchor back to hold.
                    try:
                        _resume(app, db, cloud, _snapshot(app, cloud), item_id)
                    except Exception as error:
                        backoff(db, error, time())
                        logger.warning(f'同季待核清单稍后复查 ({type(error).__name__})')
                return dict(ok=True, status='done' if complete else 'uncertain',
                            message='已核实落点。' if complete else '等待核实落点，请勿重复提交。')
            except Hold as error:
                _hold(db, item_id, str(error))
                raise
            except Exception as error:
                _hold(db, item_id, '整理接口中断，请核对原任务。')
                backoff(db, error, time())
                raise
    except Hold as error:
        return dict(ok=False, status='hold', message=str(error))
    except Exception:
        return dict(ok=False, status='uncertain', message='暂时无法核实，请刷新待核清单。')
