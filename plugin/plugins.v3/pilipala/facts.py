"""One package of MoviePilot evidence. Keep default episode IDs, never infer a new numbering."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from functools import cache
from zoneinfo import ZoneInfo
import unicodedata
from pathlib import Path
import re

from app.chain.media import MediaChain
from app.domain.meta.streamingplatform import StreamingPlatforms
from app.modules.themoviedb.tmdbapi import TmdbApi
from app.schemas.types import MediaSource
from app.sdk.config import settings
from app.sdk.media import MetaInfoPath

from . import rules

_PLATFORMS = frozenset(code.casefold() for code, _ in StreamingPlatforms.STREAMING_PLATFORMS if code)


def _check(ok):
    if not ok:
        raise ValueError('元数据不完整。')


def _year(value):
    text = str(value or '')[:4]
    return int(text) if text.isdecimal() else None


def tmdb_id(media):
    # In v3 the auxiliary tmdb_id is optional. Only trust the primary TMDB identity.
    if media and media.media_source == MediaSource.TMDB and media.media_id:
        identity = int(media.media_id)
        _check(identity > 0 and (media.tmdb_id is None or int(media.tmdb_id) == identity))
        return identity


TOO_MANY = '同名作品太多，请在文件夹名里写上年份'
_session = ContextVar('intake_evidence', default=None)


@contextmanager
def batch():
    """Share lookups across packages during one scan, never across preview/confirm."""
    token = _session.set({})
    try:
        yield
    finally:
        _session.reset(token)


def _search(api, title, kind=None, year=None):
    results = []
    page = 1
    movie_filter = {'year': year}
    while True:
        if kind == 'movie':
            rows = api.search.movies(term=title, page=page, **movie_filter)
        elif kind == 'episode':
            rows = api.search.tv_shows(term=title, release_year=year, page=page)
        else:
            rows = api.search.multi(term=title, page=page)
        pages = api.search.total_pages
        _check(isinstance(rows, list) and api.search.page == page and type(pages) is int and
               pages >= 0 and type(api.search.total_results) is int and (rows or pages <= 1))
        if pages > 5:
            # TMDB's year includes later releases. Our film identity uses the original premiere.
            if kind == 'movie' and year and page == 1 and 'year' in movie_filter:
                movie_filter = {'release_year': year}
                continue
            return None  # A broad query is not a broken page.
        results.extend(rows)
        if page >= pages:
            _check(len(results) == api.search.total_results)
            return results
        page += 1


def _normalize(text):
    return re.sub(r'[\W_]', '', unicodedata.normalize('NFKC', text).casefold())


def _candidates(api, search, title, path, picked, entry):
    rows = search(api, title)
    if rows is not None:
        return {('movie' if r['media_type'] == 'movie' else 'episode', int(r['id']))
                for r in rows if r['media_type'] in ('movie', 'tv')}
    year = rules.search_year(str(path.with_suffix('')), title)
    if year:
        entry['search_year'] = year
        entry['require_mp'] = True
        narrowed = set()
        for kind in ('movie', 'episode'):
            rows = search(api, title, kind, year)
            if rows is None:
                break
            narrowed.update((kind, int(r['id'])) for r in rows)
        else:
            if not picked:
                entry['error'] = '按年份检索后整理器仍未确认作品。'
            return narrowed
    entry['error'] = TOO_MANY
    return set()


def _groups(api, identity):
    result = {}
    for group in api.tv.episode_groups(identity):
        gid = group['id']
        _check(gid and gid not in result)
        seasons = result[gid] = {}
        for segment in api.tv.group_episodes(gid):
            order = str(segment['order'])
            mapping = seasons.setdefault(order, {})
            for entry in segment['episodes']:
                position = str(int(entry['order']) + 1)
                mapping.setdefault(position, []).append(int(entry['id']))
    return result


def _detail(api, kind, identity):
    tv = kind == 'episode'
    raw = (api.tv if tv else api.movie).details(identity, append_to_response='alternative_titles,translations')
    _check(raw and raw['id'] == identity)
    field = 'name' if tv else 'title'
    alt = raw['alternative_titles']['results' if tv else 'titles']
    names = {raw[field], raw.get('original_'+field)}
    names.update(r['data'].get(field) for r in raw.get('translations', {}).get('translations', []))
    aliases = {r['title'] for r in alt if r.get('title')} - names
    media = dict(kind=kind, media_id=identity, title=raw[field], names=sorted(filter(None, names)),
                 aliases=sorted(aliases),
                 year=_year(raw.get('first_air_date' if tv else 'release_date')),
                 genre_ids=[g['id'] for g in raw.get('genres', [])], countries=raw.get('origin_country') or [])
    return media, raw['seasons'] if tv else []


def _complete(api, kind, identity, lookup):
    basic, rows = lookup(api, kind, identity)
    media = dict(basic)
    if kind == 'episode':
        seasons, years, details, names = {}, {}, {}, {}
        for season in rows:
            number = season['season_number']
            _check(type(number) is int and number >= 0 and str(number) not in seasons)
            if not season['episode_count']:
                if season.get('name'):
                    names[str(number)] = season['name']
                continue
            row = api.season_obj.details(tv_id=identity, season_num=number)
            _check(row['season_number'] == number and len(row['episodes']) == season['episode_count'])
            # Season.details already includes translations. Keep the official season index unchanged.
            labels = [row.get('name'), season.get('name')]
            labels.extend((t.get('data') or {}).get('name')
                          for t in (row.get('translations') or {}).get('translations', [])
                          if t.get('iso_639_1') == 'en')
            labels = list(dict.fromkeys(s.strip() for s in labels if isinstance(s, str) and s.strip()))
            if labels:
                names[str(number)] = labels[0] if len(labels) == 1 else labels
            years[str(number)] = _year(row.get('air_date') or season.get('air_date'))
            episodes = seasons[str(number)] = {}
            summaries = details[str(number)] = {}
            for episode in row['episodes']:
                key = str(episode['episode_number'])
                _check(key not in episodes and episode['season_number'] == number and
                       episode.get('show_id', identity) == identity and int(episode['id']) > 0)
                episodes[key] = int(episode['id'])
                summaries[key] = dict(title=episode.get('name'), date=episode.get('air_date'))
        media.update(seasons=seasons, season_names=names, season_years=years, episode_details=details)
    return media


def by_id(kind, identity):
    """An explicit library ID uses the same default season map as intake."""
    return _complete(TmdbApi(), kind, identity, _detail)


def gather(files):
    """The host caches TMDB responses. These additional caches live only for this batch and locale."""
    session = _session.get()
    if session is None:
        session = {}
    if not session:
        session.update(api=TmdbApi(), chain=MediaChain(), search=cache(_search), basic=cache(_detail),
                       complete=cache(_complete), groups=cache(_groups), recognized={})
    api, chain, recognized = session['api'], session['chain'], session['recognized']
    today = datetime.now(ZoneInfo(str(settings.TZ))).date().isoformat()
    result = {f.path: {'today': today, 'candidates': []} for f in files}
    for file in files:
        path = Path(file.path)
        if path.suffix.lower() not in settings.RMT_MEDIAEXT or path.suffix.lower() == '.strm':
            continue
        entry = result[file.path]
        try:
            meta = MetaInfoPath(Path('/incoming') / path, force_video=True)
            # Keep the release team separate from the optional TMDB episode group.
            team = getattr(meta, 'resource_team', None)
            if isinstance(team, str) and team.strip() and team in path.stem:
                entry['release_team'] = team
            platforms = _PLATFORMS.intersection(re.findall(r'[^\W_]+', str(path).casefold()))
            if platforms:
                entry['platforms'] = sorted(platforms)
            title = meta.name
            key = (title, meta.year, meta.type, meta.begin_season, meta.media_id)
            if key not in recognized:
                recognized[key] = chain.recognize_media(meta=meta, media_source=MediaSource.TMDB)
            found = recognized[key]
            picked = None
            identity = tmdb_id(found)
            if identity and found.type.name in ('TV', 'MOVIE'):
                kind = 'episode' if found.type.name == 'TV' else 'movie'
                picked = (kind, identity)
                entry['mp'] = dict(kind=kind, media_id=picked[1], title=found.title, year=_year(found.year),
                                   season=meta.begin_season, episodes=list(meta.episode_list or []))
            title = title or (found and found.title)
            if not title:
                continue
            hits = _candidates(api, session['search'], title, path, picked, entry)
            candidates = {picked} if picked else set()
            source = _normalize(str(path.with_suffix('')))
            for kind, identity in sorted(hits):
                basic, _ = session['basic'](api, kind, identity)
                if any((key := _normalize(name)) and key in source for name in basic['names'] + basic['aliases']):
                    candidates.add((kind, identity))
            if len(candidates) > 20:
                entry['error'] = TOO_MANY
                candidates = {picked} if picked else set()
            for kind, identity in sorted(candidates):
                candidate = dict(session['complete'](api, kind, identity, session['basic']))
                if (kind == 'episode' and 16 in candidate['genre_ids'] and
                        (re.search(r'(?i)part|分割|クール|下半|final|ova|oad|特典|特别|绝对|第.+部', file.path)
                         or not re.search(r'(?i)S\d+E\d+', file.path))):
                    candidate['groups'] = session['groups'](api, identity)
                entry['candidates'].append(candidate)
        except Exception as error:
            # A missing page is not a negative search result. Stop querying this package.
            retry = getattr(getattr(error, 'response', None), 'headers', {}).get('Retry-After', '')
            for row in result.values():
                row.update(error='上游元数据未取全，稍后再核。', retry=max(1800, int(retry) if str(retry).isdigit() else 0))
            break
    return result
