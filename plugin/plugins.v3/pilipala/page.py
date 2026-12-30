"""Admin-only MoviePilot adapter. Intake owns all writes and revalidates under its lock."""
import re
from pathlib import Path
from typing import Annotated, Literal

from fastapi import BackgroundTasks, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import get_current_active_superuser

Identifier = Annotated[str, Field(min_length=1)]
Number = Annotated[int, Field(ge=0)]


class Correction(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    item_id: Identifier
    kind: Literal['movie', 'episode', 'extra', 'ignore']
    media_id: Number
    season: Number | None
    episodes: list[Annotated[int, Field(gt=0)]] = Field(max_length=2)
    remember: bool = False
    accept_version: bool = False
    confirm: Identifier | None = None


class Revocation(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    memory_id: Identifier


class Retirement(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    batch_id: Identifier


def get_page(app):
    # MoviePilot checks has_page when listing plugins. Never read private data there.
    return [{'component': 'VCardTitle', 'text': '待核番剧'}]


def _select(data, keys):
    return {k: data[k] for k in keys.split() if k in data}


def _locations(app, data):
    dest = data.get('dest')
    folder = {'movie': 'movies', 'series': 'shows', 'anime': 'anime'}.get(data.get('root'))
    if not folder or not dest or Path(dest).is_absolute() or '..' in Path(dest).parts:
        return {}
    base = getattr(app, folder)
    from . import LIBRARY
    return {'cloud': str(base / dest), 'local': str((LIBRARY / base.name / dest).with_suffix('.strm'))}


def _rememberable(row):
    # Intake checks the original release and scope. A selected season cannot turn an OVA into a regular file.
    number = row.get('number')
    return (row['status'] == 'hold' and not row.get('late_version') and row.get('rememberable') is True
            and isinstance(number, str) and re.fullmatch(r'0*[1-9][0-9]*', number) is not None)


def _item(app, row):
    item = _select(row, 'item_id path original_path status reason actual group number evidence versions step_id late_version '
                        'kind media_id season episodes label')
    # Quote a group mark for display only. Source numbers always come from intake.
    if not item.get('group'):
        mark = re.search(r'(?:^|/)\[([^\[\]/]+)\]', row.get('original_path') or row['path'])
        if mark and not re.match(r'\d|bd|web|dvd|hevc|avc|[xh]26|ova|oad|sp\b', mark[1], re.I):
            item['group'] = mark[1] + '（原名标记，待核）'
    item['rememberable'] = _rememberable(row)
    item.update(_locations(app, row))
    item['mp'] = _select(row.get('mp') or {}, 'title year kind media_id season episodes')
    item['candidates'] = [_select(c, 'kind media_id title year seasons season_years episode_details')
                          for c in row.get('candidates') or []]
    return item


def _matches(row, pick):
    """Refuse stale forms, ambiguous parents and choices not offered for this file."""
    if pick.kind == 'ignore':
        return not (pick.accept_version or pick.remember or pick.media_id or
                    pick.season is not None or pick.episodes)
    if pick.accept_version != bool(row.get('late_version')):
        return False
    if pick.accept_version:
        return (not pick.remember and pick.kind in ('episode', 'movie') and
                (pick.media_id, pick.kind, pick.season, pick.episodes) ==
                (row.get('media_id'), row.get('kind'), row.get('season'), row.get('episodes')))
    candidates = [c for c in row.get('candidates') or [] if c['media_id'] == pick.media_id
                  and (pick.kind == 'extra' or c['kind'] == pick.kind)]
    if len(candidates) != 1 or not pick.media_id:
        return False
    seasons = candidates[0].get('seasons', {})
    if pick.kind == 'extra':
        return not pick.episodes and not pick.remember and (pick.season is None or str(pick.season) in seasons)
    if pick.kind == 'movie':
        return pick.season is None and not pick.episodes and not pick.remember
    if pick.remember and (not _rememberable(row) or not pick.season or len(pick.episodes) != 1):
        return False
    table = seasons.get(str(pick.season), {})
    return (bool(pick.episodes) and all(table.get(str(n)) for n in pick.episodes)
            and (len(pick.episodes) == 1 or pick.episodes[1] == pick.episodes[0] + 1))


def _actor(app, user):
    actor = str(getattr(user, 'id', None) or '').strip()
    if not actor:
        raise HTTPException(403, '缺少管理员编号，请重新登录')
    if not app.enabled:
        raise HTTPException(409, '本地直放库已停用')
    return actor


def get_api(app):
    admin = Depends(get_current_active_superuser)

    def held(response: Response, user=admin):
        response.headers['Cache-Control'] = 'private, no-store'
        if not app.enabled:
            return dict(enabled=False, items=[], memories=[])
        from . import intake
        return dict(enabled=True, items=[_item(app, row) for row in intake.held(app)],
                    retirement=app.retirement(),
                    memories=[_select(m, 'id scope actor created_at version') for m in intake.memories(app)])

    def correct(pick: Correction, user=admin):
        actor = _actor(app, user)
        from . import intake
        row = next((r for r in intake.held(app) if r['item_id'] == pick.item_id), None)
        if not row or row['status'] != 'hold' or not _matches(row, pick):
            raise HTTPException(409, '条目或选择已变化，请刷新后重新核对')
        options = {'accept_version': True} if pick.accept_version else {}
        result = intake.correct(app, pick.item_id, pick.media_id, pick.kind, pick.season, pick.episodes,
                                pick.remember, actor=actor, confirm=pick.confirm, **options)
        reply = _select(result, 'ok status message preview_id')
        reply.update(_locations(app, result))
        if result.get('memory'):
            reply['memory'] = _select(result['memory'], 'scope affected next')
        return reply

    def rescan(background: BackgroundTasks, user=admin):
        _actor(app, user)
        background.add_task(app.reconcile)
        return dict(ok=True, message='已提交完整核对。若发现缺失，至少 60 秒后复查。')

    def retire(request: Retirement, user=admin):
        _actor(app, user)
        return app.confirm_retirement(request.batch_id)

    def revoke(request: Revocation, user=admin):
        actor = _actor(app, user)
        from . import intake
        return _select(intake.revoke(app, request.memory_id, actor), 'ok message')

    return [{'path': '/' + handler.__name__, 'endpoint': handler, 'methods': [method], 'auth': 'bear'}
            for handler, method in [(held, 'GET'), (correct, 'POST'), (revoke, 'POST'), (retire, 'POST'), (rescan, 'POST')]]
