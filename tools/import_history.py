"""Copy viewer history from Emby 4.9 to Jellyfin 12.4. See tools/README.md."""
import argparse
from collections import defaultdict, Counter
from datetime import datetime
from http import client
import json
from pathlib import PurePosixPath
import re
import sys
from urllib.parse import urlencode, urlsplit


class Server:
    def __init__(self, url, key, *, emby=False):
        base = urlsplit(url)
        if (base.scheme not in ('http', 'https') or not base.hostname or base.username is not None
                or base.query or base.fragment or not re.fullmatch(r'[A-Za-z0-9._~-]+', key)):
            raise ValueError
        self.base = base
        self.emby = emby
        self.headers = ({'X-Emby-Token': key} if emby else {'Authorization': f'MediaBrowser Token="{key}"'})

    def request(self, path, query, data=None):
        # No redirects, automatic retries or proxy environment. Never print URLs or response bodies.
        connection = client.HTTPSConnection if self.base.scheme == 'https' else client.HTTPConnection
        conn = connection(self.base.hostname, self.base.port, timeout=30)
        try:
            url = self.base.path.rstrip('/') + path + '?' + urlencode(query)
            if data is None:
                conn.request('GET', url, headers=self.headers)
            else:
                conn.request('POST', url, json.dumps(data).encode(),
                             {**self.headers, 'Content-Type': 'application/json'})
            with conn.getresponse() as reply:
                if reply.status != 200:
                    raise RuntimeError(f'{"Emby" if self.emby else "Jellyfin"} HTTP {reply.status}')
                return json.load(reply)
        finally:
            conn.close()

    def items(self, user):
        query = dict(Recursive='true', Fields='Path,ProviderIds,MediaSourceCount', EnableImages='false',
                     IncludeItemTypes='Movie,Episode,Video,Series,Season', EnableUserData='true', Limit=200)
        if not self.emby:
            query['userId'] = user
        rows = {}
        while True:
            page = self.request(f'/Users/{user}/Items' if self.emby else '/Items',
                                dict(query, StartIndex=len(rows)))
            for item in page['Items']:
                key = item['Id']
                if key in rows or not re.fullmatch(r'[a-zA-Z0-9-]+', key):
                    raise ValueError
                rows[key] = item
            if len(rows) == page['TotalRecordCount']:
                return rows
            if not page['Items'] or len(rows) > page['TotalRecordCount']:
                raise ValueError


def path_key(item, roots):
    path = PurePosixPath((item.get('Path') or '').replace('\\', '/'))
    if '..' not in path.parts:
        for index, root in enumerate(roots):
            if path.is_relative_to(root):
                return item['Type'], index, path.relative_to(root)


def identifiers(item):
    return {name.lower(): str(value).lower() for name, value in (item.get('ProviderIds') or {}).items()
            if name.lower() in ('imdb', 'tmdb', 'tvdb') and value}


def provider_keys(item, items):
    kind = item['Type']
    episode = ()
    if kind == 'Episode':
        episode = (item.get('ParentIndexNumber'), item.get('IndexNumber'), item.get('IndexNumberEnd'))
        if None in episode[:2]:
            return
    elif kind == 'Season':
        episode = (item.get('IndexNumber'),)
        if episode[0] is None:
            return
    sources = [item]
    if episode:
        sources.append(items.get(item.get('SeriesId'), {}))
    for level, source in enumerate(sources):
        for name, value in identifiers(source).items():
            yield kind, episode, level, name, value


def timestamp(value):
    # .NET timestamps have a seventh fractional digit, beyond datetime's microseconds.
    stamp = datetime.fromisoformat(value)
    if not stamp.tzinfo:
        raise ValueError
    digit = re.search(r'\.\d{6}(\d)', value)
    return stamp, int(digit[1]) if digit else 0


def history(item):
    data = item.get('UserData') or {}
    favorite = data.get('IsFavorite', False)
    if item['Type'] not in ('Season', 'Series'):
        count = data.get('PlayCount', 0)
        position = data.get('PlaybackPositionTicks', 0)
        played = data.get('Played', False)
        date = data.get('LastPlayedDate')
        if (type(count) is not int or type(position) is not int or count < 0 or position < 0
                or type(played) is not bool or type(favorite) is not bool):
            raise ValueError
        if played or count or position or date:
            # The direct user-data API takes absolute 100 ns ticks, not a playback event.
            duration = item.get('RunTimeTicks') or 0
            if duration > 0 and position >= duration:
                played = True
            update = dict(Played=played, PlayCount=count, IsFavorite=favorite,
                          PlaybackPositionTicks=0 if played else position)
            if date:
                timestamp(date)
                update['LastPlayedDate'] = date
            return update
    return {'IsFavorite': True} if favorite else {}


def matches(source, target, libraries):
    old, new = zip(*libraries)
    paths, providers = defaultdict(set), defaultdict(set)
    for key, item in target.items():
        path = path_key(item, new)
        if path:
            paths[path].add(key)
            for provider in provider_keys(item, target):
                providers[path[1], provider].add(key)
    plan = {}
    for key, item in source.items():
        data = history(item)
        if not data:
            continue
        path = path_key(item, old)
        found = paths.get(path, set())
        conflict = False
        if path and not found:
            found = set().union(*(providers[path[1], k] for k in provider_keys(item, source)))
            if len(found) == 1:
                left, right = identifiers(item), identifiers(target[next(iter(found))])
                conflict = any(left[k] != right[k] for k in left.keys() & right.keys())
        plan[key] = found, data, conflict

    # Resolve both directions before writing. Two source rows must not overwrite one destination.
    counts = Counter(key for found, _, _ in plan.values() for key in found)
    for key, (found, data, conflict) in plan.items():
        if not found:
            print(f'未匹配 {key}')
            continue
        dest = next(iter(found))
        versions = any((item.get('MediaSourceCount') or 1) > 1 for item in (source[key], target[dest]))
        if len(found) != 1 or counts[dest] != 1 or versions or conflict:
            print(f'歧义 {key} -> {", ".join(sorted(found))}')
        else:
            yield key, dest, data


def same(current, data):
    if not isinstance(current, dict):
        raise ValueError
    for key, value in data.items():
        result = current.get(key)
        if key == 'LastPlayedDate' and result:
            if timestamp(result) == timestamp(value):
                continue
        if result != value:
            return False
    return True


def migrate(emby, jellyfin, old, new, libraries, apply):
    source = emby.items(old)
    target = jellyfin.items(new)
    changes = 0
    for key, dest, data in matches(source, target, libraries):
        path = f'/UserItems/{dest}/UserData'
        query = {'userId': new}
        current = jellyfin.request(path, query)
        if same(current, data):
            continue
        before, after = current.get('LastPlayedDate'), data.get('LastPlayedDate')
        if before and (not after or timestamp(before) >= timestamp(after)):
            print(f'保留较新或同一时间的记录 {key}')
            continue
        if not before and len(data) > 1:
            if any(current.get(k) for k in ('Played', 'PlayCount', 'PlaybackPositionTicks')):
                print(f'时间不明，保留已有进度 {key}')
                continue
            if current.get('IsFavorite'):
                data['IsFavorite'] = True
        if apply and not same(jellyfin.request(path, query, data), data):
            raise RuntimeError('Jellyfin 写入回执不符')
        print(f'{"已写入" if apply else "待写入"} {key} -> {dest}')
        changes += 1
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--emby', required=True)
    parser.add_argument('--jellyfin', required=True)
    parser.add_argument('--user', nargs=2, action='append', required=True, metavar=('OLD_ID', 'NEW_ID'))
    parser.add_argument('--library', nargs=2, action='append', required=True, metavar=('OLD_ROOT', 'NEW_ROOT'))
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    try:
        for ids in zip(*args.user):
            if (any(not re.fullmatch(r'[A-Za-z0-9-]+', uid) for uid in ids)
                    or len({uid.lower().replace('-', '') for uid in ids}) != len(ids)):
                raise ValueError
        libraries = [[PurePosixPath(path.replace('\\', '/')) for path in pair] for pair in args.library]
        for roots in zip(*libraries):
            for index, root in enumerate(roots):
                if not root.is_absolute() or '..' in root.parts or any(
                        r.is_relative_to(root) or root.is_relative_to(r) for r in roots[:index]):
                    raise ValueError
        if sys.stdin.isatty():
            parser.error('请从标准输入管道依次提供两个 API 密钥，每行一个。')
        emby = Server(args.emby, sys.stdin.readline().strip(), emby=True)
        jellyfin = Server(args.jellyfin, sys.stdin.readline().strip())
        total = 0
        for index, (old, new) in enumerate(args.user, 1):
            print(f'映射 {index}')
            total += migrate(emby, jellyfin, old, new, libraries, args.apply)
        print(f'{"已写入" if args.apply else "仅预览，待写入"} {total} 条。')
    except RuntimeError as error:
        parser.exit(1, f'{error}，已停止。核对后可重跑。\n')
    except (OSError, client.HTTPException, KeyError, TypeError, ValueError):
        parser.exit(1, '已停止。请核对映射、路径、服务和数据格式，确认后可重跑。\n')


if __name__ == '__main__':
    main()
