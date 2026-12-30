"""Publish verified transfers to the local Jellyfin library."""
import fcntl
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from functools import cache
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from time import monotonic, sleep, time
from urllib.parse import quote

from apscheduler.triggers.cron import CronTrigger
from app.chain.media import MediaChain
from app.schemas.file import FileItem
from app.schemas.transfer import TransferInfo
from app.schemas.types import ChainEventType, EventType
from app.sdk.config import settings
from app.sdk.events import eventmanager
from app.sdk.logging import logger
from app.sdk.media import MetaInfoPath, resolve_media_identity
from app.sdk.plugin import _PluginBase
from app.sdk.queries import list_transfer_history

from . import alert, intake, retire
from .acceptance import verify
from .files import Alist, CloudError, TRACKS, SUB, base, blocked, create, digest, metadata, subtitles

LIBRARY = Path('/library')
CONFIG = Path('/run/secrets/pilipala.json')
PROBE_TIMEOUT = 12
SKIP = {'@Recycle', '#recycle', '@eaDir', 'extrafanart'}


def valid(path):
    return path.is_absolute() and all(not p.startswith('.') and p not in SKIP and
                                      not re.search(r'[\x00-\x1f\x7f-\x9f\\?#]|%[\da-fA-F]{2}', p)
                                      for p in path.parts)


def publication(db, path):
    from .intake import publication as verified
    return verified(db, str(path))


def episode(stem):
    meta = MetaInfoPath(Path(stem + '.mkv'))
    return re.sub(r'[. _-]+', '.', meta.name or '').casefold(), meta.begin_season, meta.begin_episode


RELEASE = re.compile(
    r'\[|【| - |(?:^|[^a-z])(?:v\d+|repack\d*|web|bd(?:rip)?|bluray|dvd|\d{3,4}p|4k|hdr\d*|[xh]26[45])'
    r'(?![a-z0-9])', re.I)


def release_stems(history):
    # Some releases include the original video extension before the subtitle suffix.
    return {s for src, dst, _ in history for p in (src, dst) for s in (p.stem, p.name)}


def target(sub, history, stem=None):
    """Do not use a weaker match to break a tie between releases."""
    if stem is None:
        stem = base(sub, release_stems(history))
    hits = {dst for src, dst, _ in history if src.parent == sub.parent and stem in (src.stem, src.name)}
    if not hits:
        hits = {dst for src, dst, _ in history if stem in (src.stem, src.name, dst.stem, dst.name)}
    # A version-qualified track needs its original release. Never infer
    # a revision from an episode number or an unrelated edition.
    if not hits and Path(stem).suffix.lower() not in settings.RMT_MEDIAEXT and not RELEASE.search(stem):
        name, season, number = episode(stem)
        if name and season is not None and number is not None:
            hits = {dst for src, dst, _ in history if (name, season, number) in (episode(src.stem), episode(dst.stem))}
        if name and not hits:
            identity = resolve_media_identity(MediaChain().recognize_media(meta=MetaInfoPath(Path(stem + '.mkv'))))
            if all(identity):
                hits = {dst for _, dst, key in history if key == identity and
                        episode(dst.stem)[1:] == (season, number)}
        if len(hits) == 1 and any(re.search(r'v\d+\b', p.stem, re.I)
                                  for src, dst, _ in history if dst in hits for p in (src, dst)):
            hits.clear()
    if len(hits) == 1:
        return hits.pop()
    logger.warning(f'字幕未匹配到唯一版本，保留原件 {sub.name}')


class Pilipala(_PluginBase):
    plugin_name = '本地直放库'
    plugin_desc = '预览电影、剧集和番剧，核对整理落点，在本地生成 STRM、字幕和图文，通知 Jellyfin 并预读新片。'
    plugin_icon = 'scraper.svg'
    plugin_version = '1.2.7'
    plugin_author = 'pilipala'
    plugin_config_prefix = 'pilipala_'
    supports_storage_instances = True
    auth_level = 1
    enabled = False

    def init_plugin(self, config=None):
        self.enabled = False
        if (config or {}).get('enabled') is not True:
            return
        self.state = self.get_data_path()
        self.cfg = json.loads(CONFIG.read_text())
        self.storage = self.cfg['storage']
        self.inbox = Path(self.cfg['incoming'])
        self.roots = tuple(Path(self.cfg[k]) for k in ('movies', 'series', 'anime'))
        self.movies, self.shows, self.anime = self.roots
        self.prefix = os.environ['STRM_PREFIX']
        if (not all(valid(p) and p.name for p in (self.inbox, *self.roots)) or
                len({p.parent for p in self.roots}) != 1 or len({p.name.casefold() for p in self.roots}) != 3 or
                any(p.is_relative_to(self.inbox) or self.inbox.is_relative_to(p) or
                    p.name.casefold() == '_pilipala-check' for p in self.roots) or not self.storage or
                not re.fullmatch(r'http://127\.0\.0\.1:9003/d/.+/', self.prefix) or not self.cfg['jellyfin_key']):
            raise ValueError('请检查存储、目录、回环前缀与入库密钥')
        with closing(self.database()) as db:
            db.execute(alert.TABLE)
            intake.install(db)
            retire.install(db)
            db.execute(TRACKS)
            db.executescript("""
                CREATE TABLE IF NOT EXISTS work(path TEXT PRIMARY KEY, src TEXT, size INTEGER, due INTEGER,
                    rev INTEGER DEFAULT 1, signature TEXT, warm INTEGER, misses INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS control(id INTEGER PRIMARY KEY, scan INTEGER, retry INTEGER, established INTEGER);
                INSERT OR IGNORE INTO control VALUES(1,0,0,0);
            """)
            columns = {r[1] for r in db.execute('PRAGMA table_info(work)')}
            if 'warm_after' not in columns:
                db.execute('ALTER TABLE work ADD COLUMN warm_after REAL')
            if 'notify' not in columns:
                db.execute('ALTER TABLE work ADD COLUMN notify TEXT')
            if 'warm_failures' not in columns:
                db.execute('ALTER TABLE work ADD COLUMN warm_failures INTEGER NOT NULL DEFAULT 0')
            # Older releases deferred even unvisited index pages. Requeue once,
            # preserving reservations and the cutoff after three failed probes.
            db.execute('BEGIN IMMEDIATE')
            if db.execute('PRAGMA user_version').fetchone()[0] == 0:
                db.execute('UPDATE work SET warm=1 WHERE warm=2 AND warm_failures<3')
                db.execute('PRAGMA user_version=1')
            db.commit()
        self._warm_scan = None
        self.enabled = True

    def database(self):
        db = sqlite3.connect(self.state / 'library.sqlite', isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    def video(self, path):
        return (valid(path) and path.suffix.lower() in set(settings.RMT_MEDIAEXT) - {'.strm'}
                and any(path.is_relative_to(root) for root in self.roots))

    @eventmanager.register(EventType.TransferComplete)
    def transferred(self, event):
        if not self.enabled:
            return
        data = event.event_data
        if not isinstance(data, dict):
            data = data.model_dump()
        if not data.get('transferinfo'):
            return
        info = TransferInfo.model_validate(data['transferinfo'])
        dest = info.target_item
        if (not info.success or info.overwrite_skipped or not dest or dest.type != 'file'
                or dest.storage != self.storage or not self.video(Path(dest.path or ''))):
            return
        if not (data.get('fileitem') or info.fileitem):
            return
        src = FileItem.model_validate(data.get('fileitem') or info.fileitem)
        origin = Path(src.path or '')
        if src.storage != self.storage or not intake.incoming_name(origin) or not origin.is_relative_to(self.inbox):
            return
        with closing(self.database()) as db:
            if not intake.receipt(db, src, dest):
                return
            db.execute("""INSERT INTO work(path,src,size,due,warm) VALUES(?,?,?,?,1)
                          ON CONFLICT(path) DO UPDATE SET src=excluded.src,size=excluded.size,
                          warm=CASE WHEN src IS NULL AND signature IS NULL THEN 1 ELSE warm END,
                          due=coalesce(due,excluded.due),rev=rev+1""",
                       (dest.path, str(origin), src.size or dest.size, int(time()) + 60))

    @eventmanager.register(ChainEventType.TransferRename)
    def rename(self, event):
        if self.enabled:
            intake.rename(self, event.event_data)

    @eventmanager.register(EventType.TransferFailed)
    def failed(self, event):
        alert.failed(self, event)

    def entries(self, folder):
        # Use only this round's strict, refreshed listings. A failed read is never an empty folder.
        if folder not in self.cache:
            if any(root in folder.parents for root in (*self.roots, self.inbox)):
                child = self.entries(folder.parent).get(folder)
                if not child or child.type != 'dir':
                    return {}
            try:
                self.cache[folder] = intake._listing(self.cloud, self.storage, folder)
            except Exception as error:
                raise ConnectionError from error
        return self.cache[folder]

    def walk(self, folder):
        for path, entry in self.entries(folder).items():
            if not self.enabled:
                raise InterruptedError
            if entry.type == 'dir':
                yield from self.walk(path)
            else:
                yield path, entry

    @staticmethod
    def _morning():
        now = datetime.now(ZoneInfo(str(settings.TZ)))
        return (now.hour, now.minute) == (7, 20)

    def reconcile(self):
        if self.enabled:
            with closing(self.database()) as db:
                alert.retry(db)
                db.execute('BEGIN IMMEDIATE')
                if self._morning():
                    db.execute('UPDATE work SET warm=1,warm_failures=0,warm_after=NULL WHERE warm=2')
                db.execute('UPDATE control SET scan=scan+1')
                db.commit()
            self.tick()

    def scheduled(self):
        if datetime.now(ZoneInfo(str(settings.TZ))).hour in (7, 13, 19):
            self.reconcile()
        else:
            self.quick()

    def quick(self):
        if self.enabled:
            with closing(self.database()) as db:
                db.execute('UPDATE discovery SET quick=quick+1')
            self.tick()

    def retirement(self):
        with closing(self.database()) as db:
            return retire.review(self, db)

    def confirm_retirement(self, key):
        with closing(self.database()) as db:
            return retire.confirm(self, db, key)

    def scan(self, db, *, quick=False):
        established, = db.execute("SELECT established FROM control").fetchone()
        lookup = cache(intake.facts.by_id)
        known = set()
        if quick:
            known.update(Path(r[0]) for r in db.execute('SELECT path FROM folders WHERE storage=?', (self.storage,)))
            for name, in db.execute('SELECT path FROM work'):
                path = Path(name)
                if self.video(path):
                    known.add(self.movies.parent / Path(*path.relative_to(self.movies.parent).parts[:2]))
        directories = {p for root in self.roots for p, item in self.entries(root).items() if item.type == 'dir'}
        for folder in sorted(directories - known) if quick else self.roots:
            for path, item in self.walk(folder):
                root = next(r for r in self.roots if path.is_relative_to(r))
                if not self.video(path):
                    continue
                restored = retire.returning(self, db, path)
                baseline = not established and not quick and root in (self.movies, self.shows)
                if restored or intake.scannable(db, path, baseline, app=self, lookup=lookup):
                    db.execute("""INSERT INTO work(path,size,due,warm) VALUES(?,?,0,?)
                               ON CONFLICT(path) DO UPDATE SET due=coalesce(due,0),misses=0""",
                               (str(path), item.size, 1 if restored else established))
                    if restored:
                        db.execute('DELETE FROM retired WHERE storage=? AND path=?', (self.storage, str(path)))

        if not self.enabled:
            raise InterruptedError
        db.execute('BEGIN IMMEDIATE')
        db.execute('DELETE FROM folders WHERE storage=?', (self.storage,))
        db.executemany('INSERT INTO folders VALUES(?,?)', [(self.storage, str(p)) for p in directories])
        db.commit()
        for name, in db.execute('SELECT path FROM manual WHERE storage=? AND reason IS NOT NULL',
                                (self.storage,)).fetchall():
            path = Path(name)
            if (not quick and path not in self.cache.get(path.parent, {})) or (
                    quick and not any(path.is_relative_to(d) for d in directories)):
                db.execute('DELETE FROM manual WHERE storage=? AND path=?', (self.storage, name))

    def assignments(self, db, jobs, full):
        sources = {Path(row['src']).parent for row in jobs if row['src']}
        incoming = self.walk(self.inbox) if full else (p for d in sources for p in self.entries(d).items())
        subs, pending = [], []
        for path, item in incoming:
            if item.type != 'file':
                continue
            if path.suffix.lower() in SUB:
                subs.append((path, item))
            elif path.suffix.lower() in settings.RMT_MEDIAEXT:
                pending.append((path, path, None))
        result = defaultdict(list)
        if subs:
            history = [(Path(r[0]), Path(r[1]), None) for r in db.execute("""
                SELECT coalesce(i.original_src,w.src,w.path),w.path FROM work w
                LEFT JOIN intake i ON i.dest=w.path AND i.status='done' AND i.slot IS NOT NULL""")]
            # An unprocessed video can still own the track, even on a partial sweep.
            history.extend(pending)
            if full:
                history.extend((path, path, None) for entries in self.cache.values()
                               for path, item in entries.items() if item.type == 'file' and self.video(path))
            page = 1
            while True:
                rows = list_transfer_history({'status': True}, {'page': page, 'count': 200})
                history.extend((Path(r.src), Path(r.dest), (r.media_source, r.media_id)) for r in rows.items
                               if r.src and r.dest and r.src_storage == r.dest_storage == self.storage
                               and self.video(Path(r.dest)) and Path(r.src).is_relative_to(self.inbox))
                if page * 200 >= rows.total:
                    break
                page += 1
            stems = release_stems(history)
            for path, item in subs:
                stem = base(path, stems)
                dest = target(path, history, stem)
                if dest:
                    result[dest].append((path, item, stem))
        return result

    def local(self, path):
        if not self.video(path):
            raise ValueError
        file = LIBRARY / path.relative_to(self.movies.parent).with_suffix('.strm')
        if file.resolve() != file:
            raise ValueError
        return file

    def jelly(self, path, body=None):
        with closing(HTTPConnection('127.0.0.1', 8097, timeout=75 if body else PROBE_TIMEOUT)) as conn:
            headers = {'Authorization': 'MediaBrowser Token="' + self.cfg['jellyfin_key'] + '"',
                       'Content-Type': 'application/json'}
            conn.request('POST' if body else 'GET', path, json.dumps(body) if body else None, headers)
            with conn.getresponse() as response:
                if response.status not in (200, 204):
                    raise ConnectionError
                return json.loads(response.read() or b'{}')

    @staticmethod
    def _ready(db, step):
        return not db.execute('SELECT 1 FROM backoff WHERE step=? AND until>?', (step, time())).fetchone()

    def _defer(self, db, step):
        failures, = db.execute("""INSERT INTO backoff VALUES(?,1,?)
            ON CONFLICT(step) DO UPDATE SET failures=failures+1,until=excluded.until
            RETURNING failures""", (step, 0 if step == 'probe' else time()+120)).fetchone()
        if failures == 5:
            name = '通知' if step == 'notify' else '预读'
            text = f'本机 Jellyfin {name}连续五次失败，请检查服务。'
            if not alert.endpoint(self.cfg) or not alert.send(self, text):
                logger.warning(text)

    def _notify(self, db, path, kind):
        # A pending creation also covers subsequent metadata or subtitle changes.
        db.execute("UPDATE work SET notify=coalesce(notify,?) WHERE path=?", (kind, str(path)))
        if not self._ready(db, 'notify'):
            return
        kind, = db.execute('SELECT notify FROM work WHERE path=?', (str(path),)).fetchone()
        try:
            self.jelly('/Library/Media/Updated', {'Updates': [{'Path': str(self.local(path)), 'UpdateType': kind}]})
        except (OSError, HTTPException, ValueError):
            self._defer(db, 'notify')
            return
        db.execute('UPDATE work SET notify=NULL WHERE path=?', (str(path),))
        db.execute("DELETE FROM backoff WHERE step='notify'")

    def _retry_notifications(self, db):
        if not self._ready(db, 'notify'):
            return
        for key, kind in db.execute('SELECT path,notify FROM work WHERE notify IS NOT NULL').fetchall():
            if not self.enabled or not self._ready(db, 'notify'):
                return
            path = Path(key)
            try:
                local = self.local(path)
                if not local.is_file() or local.stat().st_size != len(self.strm(path)) or local.read_bytes() != self.strm(path):
                    continue
            except (OSError, ValueError):
                continue
            self._notify(db, path, kind)

    def strm(self, path):
        return (self.prefix + quote(str(path.relative_to(self.movies.parent)))).encode()

    def folder_tracks(self, folder):
        videos = {p.name: p.stem for p, f in folder.items() if f.type == 'file' and self.video(p)}
        versions = Counter(videos.values())
        stems = videos.keys() | versions.keys()
        tracks = defaultdict(list)
        for p, f in folder.items():
            if f.type != 'file' or p.suffix.lower() not in SUB:
                continue
            stem = base(p, stems)
            release = videos.get(stem, stem)
            if versions[release] == 1 and not (stem in videos and stem in versions):
                tracks[release].append((p, f, stem))
            else:
                logger.warning(f'字幕未匹配到唯一版本，保留原件 {p.name}')
        return versions, tracks

    def publish(self, db, row, tracks, folders=None):
        path = Path(row['path'])
        local = self.local(path)
        folder = self.entries(path.parent)
        video = folder.get(path)
        if (not video or video.type != 'file' or (video.size or 0) <= 0
                or (row['size'] and video.size != row['size'])):
            if not row['misses']:
                names = json.dumps(sorted(p.name for p in folder), ensure_ascii=False)
                self.systemmessage.put(f'未核实目标 {path.name}，实际目录 {names}', level='warning')
            raise FileNotFoundError
        if folders is None:
            folders = {}
        if path.parent not in folders:
            folders[path.parent] = self.folder_tracks(folder)
        versions, sidecars = folders[path.parent]
        if versions[path.stem] != 1:
            raise FileExistsError
        anime = path.is_relative_to(self.anime)
        show = None
        if anime or path.is_relative_to(self.shows):
            show = local.parent.parent if re.fullmatch(r'(?i)Season[ ._-]*\d+', local.parent.name) else local.parent
        link = self.strm(path)
        fact = publication(db, path) if anime else None
        if anime and (not fact or len(path.relative_to(self.anime).parts) != 3):
            raise ValueError
        local.parent.mkdir(parents=True, exist_ok=True)
        manual = db.execute('SELECT 1 FROM manual WHERE storage=? AND path=?', (self.storage, str(path))).fetchone()
        if manual:
            tracks = []  # Never relocate incoming tracks on behalf of a manual library addition.
        tracks.extend(sidecars[path.stem])
        if anime:
            # The first scan must see this version's verified NFO and sidecars.
            if not metadata(local, show, self.state, link, fact):
                if manual:
                    db.execute('UPDATE manual SET reason=? WHERE storage=? AND path=?',
                               ('图文与番剧编号或季集未核实，请检查后重新核对。', self.storage, str(path)))
                raise ValueError
            if manual:
                db.execute('UPDATE manual SET reason=NULL WHERE storage=? AND path=?', (self.storage, str(path)))
            hashes = subtitles(local, tracks, self.cloud, db)
        create(local, link)
        # Publication and warming must survive a failed or interrupted scrape.
        if not row['signature']:
            self._notify(db, path, 'Created')
            db.execute("UPDATE work SET signature='created' WHERE path=?", (row['path'],))
        if not anime:
            hashes = subtitles(local, tracks, self.cloud, db)
            if not metadata(local, show, self.state):
                raise ValueError
        stamp = digest(repr((local.stat().st_mtime_ns, hashes, local.with_suffix('.nfo').stat().st_mtime_ns,
                             sorted((f.name, f.stat().st_mtime_ns) for f in (show or local.parent).iterdir()
                                    if not f.is_symlink() and f.stem in ('poster', 'tvshow', local.stem + '-poster')))).encode())
        if row['signature'] and stamp != row['signature']:
            self._notify(db, path, 'Modified')
        db.execute('UPDATE work SET signature=?,due=CASE WHEN rev=? THEN NULL ELSE due END,misses=0 WHERE path=?',
                   (stamp, row['rev'], row['path']))
        self.return_tracks(db, path, video, tracks, hashes)

    def return_tracks(self, db, video, item, tracks, hashes):
        # Only tracks actually present in this local video, including those copied on a previous run.
        pending = [(p, f, video.with_name(video.stem + p.name[len(stem):]))
                   for p, f, stem in tracks if p.is_relative_to(self.inbox)]
        counts = Counter(intake._key(dst) for _, _, dst in pending)
        for src, sub, dst in pending:
            if not self.enabled:
                return
            try:
                key = str(src), sub.size, sub.modify_time
                saved = db.execute('SELECT sha FROM tracks WHERE path=? AND size=? AND mtime=?', key).fetchone()
                if not saved or saved[0] not in hashes:
                    continue
                if not valid(dst) or counts[intake._key(dst)] != 1:
                    raise ValueError
                landed = self.move_track(video, item, src, sub, dst)
                db.execute('UPDATE OR REPLACE tracks SET path=?,mtime=? WHERE path=? AND size=? AND mtime=?',
                           (str(dst), landed.modify_time, *key))
            except Exception as error:
                logger.warning(f'字幕归位未核实，保留视频，请核对 {src.name} ({type(error).__name__})')

    def move_track(self, video, item, src, sub, dst):
        """OpenList move ignores implicit rename failures. Only submit a verified same-name move."""
        def source():
            return intake._listing(self.cloud, self.storage, src.parent, incoming=True)

        def occupied(rows, path):
            return any(intake._key(p) == intake._key(path) for p in rows)

        def matches(file):
            return (file and file.type == 'file' and file.size == sub.size and file.modify_time
                    and (not sub.fileid or file.fileid == sub.fileid))

        def destination():
            rows = intake._listing(self.cloud, self.storage, dst.parent)
            releases = [p for p, f in rows.items() if f.type == 'file' and self.video(p)]
            stem = base(dst, {r.stem for r in releases})
            if ([p for p in releases if p.stem == stem] != [video]
                    or intake._stamp(rows[video]) != intake._stamp(item)):
                raise ValueError
            return rows

        middle = src.with_name(dst.name)
        incoming = source()
        if (not self.enabled or not matches(incoming.get(src)) or intake._stamp(incoming[src]) != intake._stamp(sub)
                or (middle != src and occupied(incoming, middle)) or occupied(destination(), dst)):
            raise FileExistsError
        current, submitted = sub, False
        try:
            if middle != src:
                if not self.cloud.rename(sub, middle.name):
                    raise OSError
                incoming = source()
                if src in incoming or not matches(incoming.get(middle)):
                    raise ValueError
                current = incoming[middle]
                if occupied(destination(), dst):
                    raise FileExistsError
            if self.enabled:
                submitted = True
                self.cloud.move(current, dst.parent, dst.name)
        except Exception:
            # A lost response may hide a successful operation. Settle from both listings below.
            pass
        incoming = source()
        if not submitted or src in incoming or middle in incoming:
            # Restore only the same verified revision. Never replace a new arrival.
            if (middle != src and middle in incoming and not occupied(incoming, src)
                    and intake._stamp(incoming[middle]) == intake._stamp(current)):
                self.cloud.rename(incoming[middle], src.name)
            raise OSError
        landed = destination().get(dst)
        if not matches(landed):
            raise OSError
        media = set(settings.RMT_MEDIAEXT) | SUB | {'.sup', '.sub', '.idx', '.mks', '.part', '.tmp', '.crdownload'}
        if not any(f.type == 'dir' or not p.suffix or p.suffix.lower() in media for p, f in incoming.items()):
            logger.info(f'来件目录 {src.parent.name} 的视频和字幕已收完，保留目录及其他附件')
        return landed

    def _warm_rows(self, db):
        return db.execute("""SELECT path,warm_after,warm_failures FROM work WHERE signature IS NOT NULL
                             AND warm=1 AND notify IS NULL AND (warm_after IS NULL OR warm_after<=?)
                             ORDER BY warm_after""", (time(),)).fetchall()

    def warm(self, db, full, eligible=None):
        # A long probe must never own the lock used by intake and publication.
        with (self.state / 'warm.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            if not self.enabled or not self._ready(db, 'warm'):
                return
            pending = {r['path']: r for r in self._warm_rows(db) if eligible is None or r['path'] in eligible}
            if not pending:
                return
            try:
                self._warm(db, full, pending, monotonic()+60)
            except InterruptedError:
                return
            except CloudError as error:
                wait = intake.backoff(db, error, time())
                logger.warning(f'预读时云盘读取失败，{wait//60} 分钟后复查')
                return
            except (OSError, HTTPException, ValueError, KeyError, TypeError):
                self._defer(db, 'warm')
            else:
                db.execute("DELETE FROM backoff WHERE step='warm'")

    def _can_probe(self, db, cloud, job):
        path = Path(job)
        try:
            if not blocked(cloud, FileItem(storage=self.storage, path=job, name=path.name, type='file')):
                return True
        except CloudError as error:
            # A publication can disappear between the local scan and the OpenList URL lookup.
            root = next(r for r in self.roots if path.is_relative_to(r))
            if str(error.status) not in ('404', '500') or path in intake._parents(self, cloud, root, path):
                raise
            db.execute('UPDATE work SET warm=2 WHERE path=?', (job,))
            return False
        db.execute('UPDATE work SET warm=?,warm_after=NULL,warm_failures=0 WHERE path=?',
                   (intake.WARM_BLOCKED, job))
        alert.hold(db, 'blocked-' + digest(job.encode()))
        return False

    def _viewer_busy(self, db):
        # Store no identities or titles. A missing session after active playback
        # starts a conservative two minutes of quiet, even across a restart.
        try:
            sessions = self.jelly('/Sessions')
            if not isinstance(sessions, list) or any(not isinstance(s, dict) for s in sessions):
                raise ValueError
            active = any(s.get('NowPlayingItem') is not None for s in sessions)
            recent = 0
            for session in sessions:
                stamp = session.get('LastPlaybackCheckIn')
                if stamp:
                    dt = datetime.fromisoformat(stamp)
                    recent = max(recent, (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())
        except (OSError, HTTPException, ValueError, TypeError, OverflowError):
            active, recent = True, 0
        previous = db.execute('SELECT active,until FROM viewer WHERE id=1').fetchone()
        was_active, until = previous
        if not active:
            until = max(until, recent + 120 if recent else 0, time() + 120 if was_active else 0)
        if (active, until) != tuple(previous):
            db.execute('UPDATE viewer SET active=?,until=? WHERE id=1', (active, until))
        return active or time() < until

    def _warm(self, db, full, pending, deadline):
        cloud = Alist(self.storage)
        targets = {self.strm(Path(p)).decode(): p for p in pending}
        local = {str(self.local(Path(p))): p for p in pending}

        def has_video(source):
            return any(t.get('Type') == 'Video' for t in source.get('MediaStreams', []))

        def unique(sources):
            return all(len({s.get(field) for s in sources if s.get(field)}) == len(sources)
                       for field in ('Id', 'Path'))

        def done(job):
            pending.pop(job, None)
            db.execute('UPDATE work SET warm=0, warm_after=NULL, warm_failures=0 WHERE path=?', (job,))

        # Resume at the first unfinished Jellyfin page. A restart can safely
        # rescan from zero because each completed source is settled in SQLite.
        if full or self._warm_scan is None:
            start, total, unseen = 0, None, set(pending)
        else:
            start, total, unseen = self._warm_scan
            unseen.intersection_update(pending)
        while pending:
            self._warm_scan = (start, total, unseen) if start else None
            if monotonic() + PROBE_TIMEOUT >= deadline:
                return
            page = self.jelly('/Items?Recursive=true&IncludeItemTypes=Movie,Episode&Fields=Path,MediaStreams,MediaSources'
                              '&EnableImages=false&EnableUserData=false&SortBy=DateCreated&SortOrder=Descending'
                              f'&StartIndex={start}&Limit=100')
            # A changing index can shift offsets. Still warm matches, but
            # never infer absence from this pass or for newly eligible jobs.
            if total is not None and total != page['TotalRecordCount']:
                unseen.clear()
            total = page['TotalRecordCount']
            for item in page['Items']:
                if not self.enabled:
                    raise InterruptedError
                # A single Episode can change its primary Path. Match each
                # version by its own STRM target, never by position or bitrate.
                sources = item.get('MediaSources') or []
                matches = []
                if sources:
                    unseen.difference_update(targets.get(s.get('Path')) for s in sources)
                    if not unique(sources):
                        continue
                    for source in sources:
                        job = targets.get(source.get('Path'))
                        if job in pending:
                            matches.append((job, source))
                elif item.get('Path') in local:
                    job = local[item['Path']]
                    unseen.discard(job)
                    if job in pending:
                        matches.append((job, item))
                cold = []
                for job, source in matches:
                    if has_video(source):
                        done(job)
                    else:
                        cold.append((job, source))
                if not cold:
                    continue
                # Jellyfin 12.4 probes all versions in one GET. Reserve the
                # retry for the whole request, settle only verified sources.
                if monotonic() + 1 + PROBE_TIMEOUT >= deadline:
                    return
                sleep(1)
                if not self.enabled:
                    raise InterruptedError
                if (monotonic() + PROBE_TIMEOUT >= deadline or self._viewer_busy(db)
                        or not self.enabled or monotonic() + PROBE_TIMEOUT >= deadline):
                    return
                for job, source in cold[:]:
                    if not self._can_probe(db, cloud, job):
                        pending.pop(job)
                        cold.remove((job, source))
                    if not self.enabled or monotonic() + PROBE_TIMEOUT >= deadline:
                        return
                if not cold:
                    continue
                batch = {job: pending.pop(job) for job, _ in cold}
                for job, row in batch.items():
                    if row['warm_after'] is None or row['warm_failures']:
                        db.execute('UPDATE work SET warm_after=? WHERE path=?', (time() + 1800, job))
                    else:
                        db.execute('UPDATE work SET warm=2, warm_after=NULL WHERE path=?', (job,))
                try:
                    result = self.jelly('/Items/' + item['Id'] + '/PlaybackInfo')['MediaSources']
                except (OSError, HTTPException, ValueError, KeyError, TypeError):
                    # Only the sources of this PlaybackInfo call wait. Check the index before retrying.
                    for job, row in batch.items():
                        n = row['warm_failures']
                        after = time() + (120, 600)[n] if n < 2 else None
                        db.execute('UPDATE work SET warm=?,warm_after=?,warm_failures=? WHERE path=?',
                                   (1 if after else 2, after, n+1, job))
                    self._defer(db, 'probe')
                    continue
                db.execute("DELETE FROM backoff WHERE step='probe'")
                db.executemany('UPDATE work SET warm_failures=0 WHERE path=?', [(job,) for job in batch])
                if sources and not unique(result):
                    continue
                for job, source in cold:
                    if sources:
                        if any(s.get('Id') == source['Id'] and s.get('Path') == source['Path']
                               and has_video(s) for s in result):
                            done(job)
                    elif (len(result) == 1 and has_video(result[0]) and
                          result[0].get('Id', item['Id']) == item['Id']):
                        done(job)
            start += len(page['Items'])
            if not page['Items'] or start >= total:
                break
        self._warm_scan = None
        if start != total or not unseen:
            return
        # Only a complete pass can confirm absence after the index grace period.
        db.executemany('UPDATE work SET warm=2 WHERE path=?',
                       [(job,) for name, job in local.items() if job in unseen
                        and (not Path(name).is_file() or time() - Path(name).stat().st_mtime > 900)])

    def tick(self):
        if not self.enabled:
            return
        with (self.state / 'run.lock').open('a') as lock, closing(self.database()) as db:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            alert.flush(self, db)
            full, retry = db.execute('SELECT scan,retry FROM control').fetchone()
            if time() < retry:
                return
            self.cache = {}
            try:
                self.cloud = Alist(self.storage)
                retire.maintain(self, db, LIBRARY, time())
                self._retry_notifications(db)
                eligible = {r['path'] for r in self._warm_rows(db)}
                quick, = db.execute('SELECT quick FROM discovery').fetchone()
                if full or quick:
                    if full:
                        db.execute('DELETE FROM retire_plan')
                    self.scan(db, quick=not full)
                    if not db.execute('SELECT 1 FROM retire_plan').fetchone():
                        retire.stage(self, db, time(), quick=not full)
                else:
                    retire.advance(self, db, LIBRARY, time())
                waiting = retire.replacements(db)
                jobs = [r for r in db.execute('SELECT * FROM work WHERE due<=?', (int(time()),))
                        if r['path'] not in waiting]
                tracks = self.assignments(db, jobs, full)
                folders = {}
                for row in jobs:
                    if not self.enabled:
                        raise InterruptedError
                    try:
                        self.publish(db, row, tracks[Path(row['path'])], folders)
                    except (FileNotFoundError, FileExistsError, ValueError) as error:
                        logger.warning(f'目标未就绪，保留待办 {Path(row["path"]).name} ({type(error).__name__})')
                        delay = 300 if not row['misses'] else 1800
                        db.execute('UPDATE work SET misses=misses+1,due=? WHERE path=? AND rev=?',
                                   (None if row['misses'] >= 2 else int(time()) + delay, row['path'], row['rev']))
                if not self.enabled:
                    raise InterruptedError
                if full:
                    db.execute('UPDATE control SET scan=scan-?, established=1', (full,))
                if quick:
                    db.execute('UPDATE discovery SET quick=quick-?', (quick,))
                if self.cache:
                    intake.cloud_ok(db, time())
            except InterruptedError:
                db.execute("DELETE FROM retire_plan WHERE state!='review'")
                return
            except Exception as error:
                db.execute("DELETE FROM retire_plan WHERE state!='review'")
                wait = intake.backoff(db, error, time())
                logger.error(f'本地入库中断，{wait//60} 分钟后再试 ({type(error).__name__})')
                return
            finally:
                self.cache.clear()
        if eligible and self.enabled:
            with closing(self.database()) as db:
                self.warm(db, full, eligible)

    def collect(self):
        intake.round(self)

    def get_service(self):
        return [{'id': 'PilipalaIntake', 'name': '直放取件',
                 'trigger': CronTrigger(minute='*/5', second=35, timezone=settings.TZ), 'func': self.collect},
                {'id': 'PilipalaQueue', 'name': '直放入库待办',
                 'trigger': CronTrigger(second=10, timezone=settings.TZ), 'func': self.tick},
                {'id': 'PilipalaCheck', 'name': '直放库对账',
                 'trigger': CronTrigger(hour='6-23', minute=20, timezone=settings.TZ), 'func': self.scheduled}]

    def get_form(self):
        return [{'component': 'VSwitch', 'props': {'model': 'enabled', 'label': '启用本地直放库'}}], {'enabled': False}

    def get_state(self):
        return self.enabled

    def stop_service(self):
        self.enabled = False

    @staticmethod
    def get_render_mode():
        return 'vue', 'dist/assets'

    def get_page(self):
        from . import page
        return page.get_page(self)

    def _accept(self, move):
        if self.enabled:
            try:
                with (self.state / 'run.lock').open('a') as lock, closing(self.database()) as db:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if db.execute('SELECT 1 FROM control WHERE retry>? OR scan>0', (time(),)).fetchone():
                        return None
                    return verify(self, LIBRARY, move)
            except Exception as error:
                logger.warning(f'入库验收失败，请检查专用样本 ({type(error).__name__})')
        return None

    def check_sample(self):
        return self._accept(False)

    def move_sample(self):
        return self._accept(True)

    def get_api(self):
        from . import page
        return [{'path': '/check', 'endpoint': self.check_sample, 'methods': ['POST']},
                {'path': '/roundtrip', 'endpoint': self.move_sample, 'methods': ['POST']}] + page.get_api(self)
