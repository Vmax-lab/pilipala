"""One package of MoviePilot evidence. Keep default episode IDs, never infer a new numbering."""
from functools import cache
from pathlib import Path
import re

from app.chain.media import MediaChain
from app.modules.themoviedb.tmdbapi import TmdbApi
from app.schemas.types import MediaSource
from app.sdk.config import settings
from app.sdk.media import MetaInfoPath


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


def _search(api, title):
    """Do not let an incomplete first page turn a remake into a unique match."""
    results = []
    page = 1
    while True:
        rows = api.search.multi(term=title, page=page)
        pages = api.search.total_pages
        _check(isinstance(rows, list) and api.search.page == page and type(pages) is int and
               0 <= pages <= 5 and (rows or pages <= 1))
        results.extend(rows)
        if page >= pages:
            _check(len(results) == api.search.total_results)
            return results
        page += 1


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
    names = {raw.get('original_'+field), *(r.get('title') for r in alt)}
    names.update(r['data'].get(field) for r in raw.get('translations', {}).get('translations', []))
    media = dict(kind=kind, media_id=identity, title=raw[field], aliases=sorted(filter(None, names)),
                 year=_year(raw.get('first_air_date' if tv else 'release_date')),
                 genre_ids=[g['id'] for g in raw.get('genres', [])], countries=raw.get('origin_country') or [])
    if tv:
        seasons, years, details = {}, {}, {}
        for season in raw['seasons']:
            number = season['season_number']
            _check(type(number) is int and number >= 0 and str(number) not in seasons)
            if not season['episode_count']:
                continue
            row = api.season_obj.details(tv_id=identity, season_num=number)
            _check(row['season_number'] == number and len(row['episodes']) == season['episode_count'])
            years[str(number)] = _year(row.get('air_date') or season.get('air_date'))
            episodes = seasons[str(number)] = {}
            summaries = details[str(number)] = {}
            for episode in row['episodes']:
                key = str(episode['episode_number'])
                _check(key not in episodes and episode['season_number'] == number and
                       episode.get('show_id', identity) == identity and int(episode['id']) > 0)
                episodes[key] = int(episode['id'])
                summaries[key] = dict(title=episode.get('name'), date=episode.get('air_date'))
        media.update(seasons=seasons, season_years=years, episode_details=details)
    return media


def gather(files):
    """The host caches TMDB responses. These additional caches live only for this batch and locale."""
    api, chain = TmdbApi(), MediaChain()
    search, detail, groups = cache(_search), cache(_detail), cache(_groups)
    recognized = {}
    result = {f.path: {'candidates': []} for f in files}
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
            candidates = {picked} if picked else set()
            for row in search(api, title):
                if row['media_type'] not in ('tv', 'movie'):
                    continue
                kind = 'episode' if row['media_type'] == 'tv' else 'movie'
                candidates.add((kind, int(row['id'])))
            # Never truncate an ambiguous result set to the likeliest few hits.
            if len(candidates) > 8:
                entry['error'] = '候选过多，请补充准确片名或首播年份。'
                continue
            for kind, identity in sorted(candidates):
                candidate = dict(detail(api, kind, identity))
                if (kind == 'episode' and 16 in candidate['genre_ids'] and
                        (re.search(r'(?i)part|分割|クール|下半|final|ova|oad|特典|特别|绝对|第.+部', file.path)
                         or not re.search(r'(?i)S\d+E\d+', file.path))):
                    candidate['groups'] = groups(api, identity)
                entry['candidates'].append(candidate)
        except Exception as error:
            # A missing page is not a negative search result. Stop querying this package.
            retry = getattr(getattr(error, 'response', None), 'headers', {}).get('Retry-After', '')
            for row in result.values():
                row.update(error='上游元数据未取全，稍后再核。', retry=max(1800, int(retry) if str(retry).isdigit() else 0))
            break
    return result
