"""Only write new local files. Never mutate the OpenList tree."""
import hashlib
import os
import re
from codecs import BOM_UTF8, BOM_UTF16_BE, BOM_UTF16_LE
from collections import Counter
from contextlib import closing
from http.client import HTTPSConnection
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory, TemporaryFile
from urllib.parse import urlsplit

from app.chain.scraping import ScrapingChain
from app.schemas.file import FileItem
from app.sdk.logging import logger

SUB = {'.srt', '.ass', '.ssa', '.vtt'}
LIMIT = 8 * 1024 * 1024
TRACKS = 'CREATE TABLE IF NOT EXISTS tracks(path TEXT PRIMARY KEY, size INTEGER, mtime REAL, sha TEXT)'
LABEL = re.compile(
    r'(?:[. _-](?:zh(?:-cn|-tw)?|chs|cht|chi|zho|en|eng|jp|jpn|ja|ko|kor|und|'
    r'ch[st][&_ ]eng|zh-en|bilingual|双语|中英双语|中英|default|forced|foreign|sdh|[0-9a-f]{8}))+$', re.I)


def base(path):
    return LABEL.sub('', path.stem)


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


def subtitle(data, source=None):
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
        if source:
            logger.warning(f'字幕无法解码，保留原始字节 {source.name}')
        return data, ''
    text = text.lstrip('\ufeff')
    return text.encode('utf-8-sig'), text


def profile(path, text):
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
    langs = [k for k in ('zh', 'ja', 'ko', 'en') if counts[k] >= minimum]
    flags = re.split('[. _-]', path.stem.casefold())
    return (langs or ['und'])[0], 'zh' in langs and len(langs) > 1, bool({'forced', 'foreign'} & set(flags)), 'sdh' in flags


def fetch_small(storage, item):
    stream = storage.get_stream_url(item)
    if not stream:
        raise ConnectionError
    url = urlsplit(stream[0])
    if url.scheme != 'https' or url.netloc not in (os.environ['CDN_FROM'], os.environ['CDN_TO']):
        raise ConnectionError
    with closing(HTTPSConnection(url.netloc, timeout=15)) as conn:
        conn.request('GET', url._replace(scheme='', netloc='', fragment='').geturl())
        with conn.getresponse() as response:
            if response.status != 200:
                raise ConnectionError
            data = response.read(LIMIT + 1)
            if len(data) != item.size:
                raise ConnectionError
            return data


def subtitles(video, items, storage, db):
    known, preferred, pending = {}, False, []
    # Two source bytes may become three UTF-8 bytes. Keep the download cap unchanged.
    local_limit = LIMIT * 3 // 2 + len(BOM_UTF8)
    for file in video.parent.iterdir():
        if (file.suffix.lower() in SUB and base(file) == video.stem
                and not file.is_symlink() and file.stat().st_size <= local_limit):
            data, text = subtitle(file.read_bytes())
            known[digest(data)] = file
            if '.default.' in file.name:
                _, dual, forced, _ = profile(file, text)
                preferred |= dual and not forced
    if not items:
        return sorted(known)
    # Sort candidate tracks without keeping every payload in memory.
    with TemporaryFile() as spool:
        for path, item in items:
            if not 0 < (item.size or 0) <= LIMIT:
                continue
            key = str(path), item.size, item.modify_time
            saved = db.execute('SELECT sha FROM tracks WHERE path=? AND size=? AND mtime=?', key).fetchone()
            if saved and saved[0] in known:
                continue
            data, text = subtitle(fetch_small(storage, item), path)
            lang, dual, forced, sdh = profile(path, text)
            pending.append((not dual, forced, path.suffix.lower() != '.ass', path, key, lang, sdh,
                            spool.tell(), len(data)))
            spool.write(data)
        for single, forced, _, path, key, lang, sdh, offset, length in sorted(pending):
            spool.seek(offset)
            data = spool.read(length)
            sha = digest(data)
            if sha not in known:
                default = not (single or forced or preferred)
                name = video.stem + ('' if single else '.bilingual')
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


def metadata(video, show, root):
    """Scrape a scratch copy so a host override policy cannot replace curated files."""
    art = show or video.parent
    required = [video.with_suffix('.nfo')]
    if show:
        required.append(show / 'tvshow.nfo')
    def complete():
        posters = [p for p in art.iterdir() if p.stem.lower() in {'poster', video.stem.lower() + '-poster'}
                   and p.suffix.lower() in {'.jpg', '.jpeg', '.png', '.webp'}]
        return posters and all(not p.is_symlink() and p.is_file() and p.stat().st_size for p in required + posters)
    if complete():
        return True
    with TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp) / art.name
        copy = stage / video.relative_to(art)
        copy.parent.mkdir(parents=True)
        copy.write_bytes(video.read_bytes())
        for path in ([stage, copy] if show else [copy]):
            entry = FileItem(storage='local', path=str(path), type='dir' if path.is_dir() else 'file',
                             name=path.name, basename=path.stem, extension=path.suffix[1:])
            if not ScrapingChain().scrape_metadata(entry, overwrite=False, recursive=False)[0]:
                return False
        for source in stage.rglob('*'):
            if source.is_symlink() or source.suffix.lower() not in {'.nfo', '.jpg', '.jpeg', '.png', '.webp'}:
                continue
            dest = art / source.relative_to(stage)
            if dest.parent in (art, video.parent) and not dest.exists() and 0 < source.stat().st_size <= 32 * 1024 * 1024:
                create(dest, source.read_bytes())
    return bool(complete())
