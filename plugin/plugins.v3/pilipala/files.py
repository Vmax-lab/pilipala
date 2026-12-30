"""Only write new local files. Never mutate the OpenList tree."""
import hashlib
import os
import re
import xml.etree.ElementTree as ET
from codecs import BOM_UTF8, BOM_UTF16_BE, BOM_UTF16_LE
from collections import Counter
from contextlib import closing
from http.client import HTTPSConnection
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory, TemporaryFile
from urllib.parse import urlsplit

from app.chain.scraping import ScrapingChain
from app.modules.filemanager.storages import alist
from app.schemas.file import FileItem
from app.sdk.logging import logger

SUB = {'.srt', '.ass', '.ssa', '.vtt'}
LIMIT = 16 * 1024 * 1024
TRACKS = 'CREATE TABLE IF NOT EXISTS tracks(path TEXT PRIMARY KEY, size INTEGER, mtime REAL, sha TEXT)'
CHINESE = r'(?:ch[st]|[st]c(?:jp)?|jp[st]c|gb|big5)'
LABEL = re.compile(
    rf'[. _-](?:{CHINESE}(?:[&+](?:eng|jpn?))?|(?:eng|jpn?)[&+]{CHINESE}|'
    r'zh(?:-cn|-tw|-hans|-hant)?|hans|hant|chi|zho|en|eng|jp|jpn|ja|ko|kor|und|'
    r'简中|繁中|简日|繁日|简体|繁体|簡中|簡日|中日|[简繁]体中文|[簡繁]體中文|'
    r'bilingual|双语|中英双语|中英|default|forced|foreign|sdh|[0-9a-f]{8})$', re.I)


def base(path, videos=()):
    """Prefer a complete release name, even when it ends in a label such as TC."""
    stem = path.stem
    while stem not in videos and (match := LABEL.search(stem)):
        stem = stem[:match.start()]
    return stem


def digest(data):
    return hashlib.sha256(data).hexdigest()


def create(path, data):
    """Expose a complete sibling without even a check/replace race with a local editor."""
    if path.is_symlink():
        raise FileExistsError(path)
    if path.exists():
        if path.stat().st_size != len(data) or path.read_bytes() != data:
            raise FileExistsError(path)
        return
    with NamedTemporaryFile(dir=path.parent, prefix='.local-') as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.fchmod(tmp.fileno(), 0o644)
        os.link(tmp.name, path)


def subtitle(data):
    """Return the exact local bytes and text for language detection. Never guess past a BOM."""
    try:
        if data.startswith(BOM_UTF8):
            text = data.decode('utf-8-sig')
            if not text.startswith('\ufeff'):
                return data, text
        elif data.startswith((BOM_UTF16_LE, BOM_UTF16_BE)):
            text = data.decode('utf-16')
        # BOM-less UTF-16 subtitle headers have alternating ASCII and NUL bytes.
        elif re.match(rb'(?:[\t\r\n -~]\0){4}', data):
            text = data.decode('utf-16-le')
        elif re.match(rb'(?:\0[\t\r\n -~]){4}', data):
            text = data.decode('utf-16-be')
        else:
            try:
                return data, data.decode('utf-8')
            except UnicodeDecodeError:
                text = data.decode('gb18030')
    except UnicodeDecodeError:
        return data, ''
    text = text.lstrip('\ufeff')
    return text.encode('utf-8-sig'), text


def languages(path, text):
    if isinstance(text, bytes):
        _, text = subtitle(text)
    counts = Counter()
    for line in text.splitlines():
        if path.suffix.lower() in {'.ass', '.ssa'}:
            if not line.lower().startswith('dialogue:'):
                continue
            line = line.split(',', 9)[-1]
        elif '-->' in line or line.startswith(('WEBVTT', 'NOTE', 'STYLE')):
            continue
        parts = re.split(r'\\[Nn]', re.sub(r'\{[^}]*\}|<[^>]*>', '', line))
        speech = ' '.join(parts)
        found = set()
        if any(len(re.findall(r'[\u3400-\u9fff]', part)) >= 2 and
               not re.search(r'[\u3040-\u30ff\uac00-\ud7af]', part) for part in parts):
            found.add('zh')
        if len(re.findall(r"\b[A-Za-z]{2,}(?:'[A-Za-z]+)?\b", speech)) >= 2:
            found.add('en')
        for lang, pattern in [('ja', r'[\u3040-\u30ff]'), ('ko', r'[\uac00-\ud7af]')]:
            if re.search(pattern, speech):
                found.add(lang)
        if found:
            counts.update(found | {'total'})
    minimum = max(3, int(counts['total'] * .15))
    return [k for k in ('zh', 'ja', 'ko', 'en') if counts[k] >= minimum]


def profile(path, text):
    return track_info(path, text)[:4]


def track_info(path, text, stem=None):
    langs = languages(path, text)
    flags = set(re.split(r'[. _&+-]', path.stem[len(stem or base(path)):].casefold()))
    forced = bool({'forced', 'foreign'} & flags)
    dual = 'zh' in langs and len(langs) > 1
    simplified = bool({'chs', 'hans', 'cn', 'sc', 'gb', 'jpsc', 'scjp', '简体', '简中', '简日',
                       '簡中', '簡日', '简体中文', '簡體中文'} & flags)
    traditional = bool({'cht', 'hant', 'tw', 'tc', 'big5', 'jptc', 'tcjp', '繁体', '繁中', '繁日',
                        '繁体中文', '繁體中文'} & flags)
    label = ''
    if 'zh' in langs and simplified != traditional:
        label = ('简' if simplified else '繁') + ('日' if 'ja' in langs else '中')
    return (langs or ['und'])[0], dual, forced, 'sdh' in flags, label


class InvalidSubtitle(ValueError):
    """An unusable track, not a cloud outage."""


class CloudError(ConnectionError):
    def __init__(self, status=None):
        super().__init__()
        self.status = status


class Alist(alist.Alist):
    """MP 3.4.0 discards both status codes on failed reads. Keep native pagination and all writes."""

    def _read(self, endpoint, **params):
        response = alist.RequestUtils(headers=self._Alist__get_header_with_token()).post_res(
            self._Alist__get_api_url('/api/fs/' + endpoint), json=params)
        if response is None or response.status_code != 200:
            raise CloudError(getattr(response, 'status_code', None))
        try:
            result = response.json()
        except ValueError as error:
            raise CloudError from error
        if not isinstance(result, dict):
            raise CloudError
        if result.get('code') != 200:
            raise CloudError(result.get('code'))
        if not isinstance(result.get('data'), dict):
            raise CloudError
        return result['data']

    def _list_page(self, path, password, page, per_page, refresh):
        return self._read('list', path=path, password=password, page=page, per_page=per_page, refresh=refresh)

    def _resolve_download_url(self, fileitem, password=''):
        if not fileitem.path:
            return None
        data = self._read('get', path=fileitem.path, password=password, page=1, per_page=0, refresh=False)
        if (Path(fileitem.path).suffix.lower() in SUB and fileitem.size and
                data.get('size') is not None and data['size'] != fileitem.size):
            raise InvalidSubtitle('大小不符')
        url = data.get('raw_url')
        if not url:
            url = alist.UrlUtils.adapt_request_url(self._Alist__get_base_url, '/d' + fileitem.path)
            if url and data.get('sign'):
                url += '?sign=' + data['sign']
        return (str(url), data.get('size')) if url else None


def https_host(url):
    """Require an exact HTTPS authority before parsing a signed path."""
    if not isinstance(url, str):
        return None
    match = re.fullmatch(r'(?ai:https://([a-z0-9.-]+))/[^\s\\#\x00-\x1f\x7f]*', url)
    return match[1].lower() if match else None


def cdn_host(url):
    host = https_host(url)
    if not host:
        return None
    if host == os.environ['CDN_TO'].lower() or host in os.getenv('CDN_ALSO', '').lower().split(' '):
        return host
    return None


def blocked(storage, item):
    """Ask only OpenList for the URL. Never fetch or save the provider's notice clip."""
    try:
        stream = storage.get_stream_url(item)
    except CloudError:
        raise
    except OSError as error:
        raise CloudError from error
    if not stream:
        raise CloudError
    return (https_host(stream[0]) == 'pds-system-file.oss-cn-beijing.aliyuncs.com'
            and urlsplit(stream[0]).path == '/illegal.mp4')


def fetch_small(storage, item):
    stream = storage.get_stream_url(item)
    if not stream:
        raise CloudError
    value = stream[0]
    origin = os.getenv('CDN_FROM', '').lower()
    if origin and https_host(value) == origin:
        value = 'https://' + os.environ['CDN_TO'] + value[len('https://' + origin):]
    host = cdn_host(value)
    if not host:
        raise InvalidSubtitle('直链域名或格式不符')
    url = urlsplit(value)
    with closing(HTTPSConnection(host, timeout=15)) as conn:
        try:
            conn.request('GET', url._replace(scheme='', netloc='', fragment='').geturl())
        except UnicodeError as error:
            raise InvalidSubtitle('直链格式不符') from error
        with conn.getresponse() as response:
            if response.status != 200:
                if response.status in (401, 403, 408, 429) or response.status >= 500:
                    raise CloudError(response.status)
                raise InvalidSubtitle('下载响应不符')
            data = response.read(LIMIT + 1)
            if not data or len(data) != item.size:
                raise InvalidSubtitle('大小不符')
            return data


def track_text(data, path):
    data, text = subtitle(data)
    ext = path.suffix.lower()
    # Require a cue, not just an arrow in an HTML comment or a file header.
    if ext in ('.ass', '.ssa'):
        cue = re.search(r'(?im)^[ \t]*Dialogue[ \t]*:(?:[^,\r\n]*,){9}', text)
    else:
        stamp = r'(?:\d+:)?\d{1,2}:\d{2}(?:[.,]\d+)?'
        cue = re.search(rf'(?m)^[ \t]*{stamp}[ \t]*-->[ \t]*{stamp}', text)
        if ext == '.vtt' and not re.match(r'\s*WEBVTT(?:\s|$)', text):
            cue = None
    if not cue or '\x00' in text:
        raise InvalidSubtitle('字幕格式不符')
    return data, text


def subtitles(video, items, storage, db):
    known, preferred, pending = {}, False, []
    # Two source bytes may become three UTF-8 bytes. Keep the download cap unchanged.
    local_limit = LIMIT * 3 // 2 + len(BOM_UTF8)
    siblings = list(video.parent.iterdir())
    videos = {f.stem for f in siblings if f.suffix.lower() == '.strm'} | {video.stem}
    for file in siblings:
        if (file.suffix.lower() in SUB and base(file, videos) == video.stem
                and not file.is_symlink() and file.stat().st_size <= local_limit):
            data, _ = subtitle(file.read_bytes())
            known[digest(data)] = file
            if '.default.' in file.name.casefold():
                preferred = True
    if not items:
        return sorted(known)
    # Sort candidate tracks without keeping every payload in memory.
    with TemporaryFile() as spool:
        for path, item, *stem in items:
            if not 0 < (item.size or 0) <= LIMIT:
                logger.warning(f'跳过字幕 {path.name}，大小超出范围')
                continue
            key = str(path), item.size, item.modify_time
            saved = db.execute('SELECT sha FROM tracks WHERE path=? AND size=? AND mtime=?', key).fetchone()
            if saved and saved[0] in known:
                continue
            try:
                data, text = track_text(fetch_small(storage, item), path)
            except InvalidSubtitle as error:
                logger.warning(f'跳过字幕 {path.name}，{error}')
                continue
            lang, dual, forced, sdh, label = track_info(path, text, *stem)
            pending.append((not dual, forced, label != '简日', path.suffix.lower() != '.ass', path,
                            key, lang, sdh, label, spool.tell(), len(data)))
            spool.write(data)
        for single, forced, _, _, path, key, lang, sdh, label, offset, length in sorted(pending):
            spool.seek(offset)
            data = spool.read(length)
            sha = digest(data)
            if sha not in known:
                default = not (single or forced or preferred)
                name = video.stem + ('.' + label if label else '') + ('' if single else '.bilingual')
                suffix = ('.sdh' if sdh else '') + path.suffix.lower()
                flags = '.forced' if forced else '.default' if default else ''
                dst = video.with_name(f'{name}.{lang}{flags}{suffix}')
                if dst.exists():
                    dst = video.with_name(f'{name}.{sha[:8]}.{lang}{flags}{suffix}')
                create(dst, data)
                known[sha] = dst
                preferred |= default
            db.execute('INSERT OR REPLACE INTO tracks VALUES (?,?,?,?)', (*key, sha))
    return sorted(known)


def verified_nfo(show, video, fact, stage=None):
    """Check the exact show, season and episode before exposing any STRM."""
    season, episodes, ids = fact.get('season'), fact.get('episodes'), fact.get('episode_ids')
    series = fact.get('media_id')
    if (fact.get('root') != 'anime' or fact.get('action') != 'episode' or
            type(season) is not int or season < 0 or not episodes or not ids or
            len(episodes) != len(ids) or len(set(ids)) != len(ids) or
            any(type(n) is not int or n <= 0 for n in (series, *episodes, *ids)) or
            len(ids) > 2 or (len(ids) == 2 and episodes[1] != episodes[0] + 1)):
        return False
    number = f'S{season:02}E{episodes[0]:02}' + (f'-E{episodes[1]:02}' if len(ids) == 2 else '')
    if (not show.name.endswith(f'[tmdbid={series}]') or video.parent.name != f'Season {season:02}' or
            not re.search(r' ' + number + r'(?: - .+)?$', video.stem)):
        return False
    # A merged pair is represented by one episode NFO (the first episode).
    # Its second ID and the inclusive range are verified in the intake record.
    for dest, kind, expected in ((video.with_suffix('.nfo'), 'episodedetails', ids[0]),
                                 (show / 'tvshow.nfo', 'tvshow', series)):
        src = dest
        if stage and not dest.exists() and not dest.is_symlink():
            src = stage / dest.relative_to(show)
        if src.is_symlink() or not src.is_file() or not 0 < src.stat().st_size <= 32 * 1024 * 1024:
            return False
        try:
            node = ET.parse(src).getroot()
        except (ET.ParseError, LookupError):
            return False
        if (node.tag != kind or [e.text for e in node.findall('tmdbid')] != [str(expected)] or
                [e.text for e in node.findall("uniqueid[@type='tmdb']")] != [str(expected)]):
            return False
        if kind == 'episodedetails':
            if ([e.text for e in node.findall('season')] != [str(season)] or
                    [e.text for e in node.findall('episode')] != [str(episodes[0])]):
                return False
        elif src != dest:
            labels = [tag for code, tag in (('JP', '日番'), ('CN', '国漫')) if code in fact.get('countries', [])]
            for tag in labels or ['动画']:
                if not any(e.text == tag for e in node.findall('tag')):
                    ET.SubElement(node, 'tag').text = tag
            src.write_bytes(ET.tostring(node, encoding='utf-8', xml_declaration=True))
    return True


def metadata(video, show, root, link=None, fact=None):
    """Scrape a scratch copy so a host override policy cannot replace curated files."""
    art = show or video.parent
    required = [video.with_suffix('.nfo')]
    if show:
        required.append(show / 'tvshow.nfo')

    def complete(required=required):
        posters = [p for p in art.iterdir() if p.stem.lower() in {'poster', video.stem.lower() + '-poster'}
                   and p.suffix.lower() in {'.jpg', '.jpeg', '.png', '.webp'}]
        return posters and all(not p.is_symlink() and p.is_file() and p.stat().st_size for p in required + posters)
    if complete():
        return not fact or verified_nfo(show, video, fact)
    with TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp) / art.name
        copy = stage / video.relative_to(art)
        copy.parent.mkdir(parents=True)
        copy.write_bytes(link if link is not None else video.read_bytes())
        # A missing episode NFO does not require scraping the entire series again.
        series_needed = show and not complete([show / 'tvshow.nfo'])
        for path in ([stage, copy] if series_needed else [copy]):
            entry = FileItem(storage='local', path=str(path), type='dir' if path.is_dir() else 'file',
                             name=path.name, basename=path.stem, extension=path.suffix[1:])
            if not ScrapingChain().scrape_metadata(entry, overwrite=False, recursive=False)[0]:
                return False
        if fact and not verified_nfo(show, video, fact, stage):
            return False
        for source in stage.rglob('*'):
            if source.is_symlink() or source.suffix.lower() not in {'.nfo', '.jpg', '.jpeg', '.png', '.webp'}:
                continue
            dest = art / source.relative_to(stage)
            if dest.parent in (art, video.parent) and not dest.exists() and 0 < source.stat().st_size <= 32 * 1024 * 1024:
                create(dest, source.read_bytes())
    return bool(complete()) and (not fact or verified_nfo(show, video, fact))
