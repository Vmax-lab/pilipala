"""Remove incoming folders that have held no file for a day. OpenList sends them to the drive's recycle bin."""
from datetime import datetime, timedelta, timezone
from urllib.request import Request, ProxyHandler, build_opener
import json
import re
import sys

BASE = 'http://127.0.0.1:5244/api/fs/'
KEEP = timedelta(days=1)
OPEN = build_opener(ProxyHandler({})).open


def call(token, action, **body):
    request = Request(BASE + action, json.dumps(body).encode(),
                      {'Authorization': token, 'Content-Type': 'application/json'})
    with OPEN(request, timeout=40) as response:
        answer = json.load(response)
    # A failed listing must never look like an empty folder.
    if answer.get('code') != 200:
        raise RuntimeError(f'{action} {answer.get("code")}')
    return answer.get('data') or {}


def entries(token, folder):
    data = call(token, 'list', path=folder, page=1, per_page=0, refresh=True)
    rows = data.get('content') or []
    if data.get('total') != len(rows):
        raise RuntimeError('list incomplete')
    return rows


def stale(token, folder, row, now):
    """True only when nothing below holds a file and every level is older than a day."""
    if not row['is_dir'] or now - datetime.fromisoformat(row['modified']) < KEEP:
        return False
    path = f'{folder}/{row["name"]}'
    return all(stale(token, path, child, now) for child in entries(token, path))


def tidy(token, root, now):
    if not re.fullmatch(r'(/[^/]+){2,}', root):
        raise SystemExit('来件目录须为完整路径。')
    names = [row['name'] for row in entries(token, root) if stale(token, root, row, now)]
    if names:
        call(token, 'remove', dir=root, names=names)
    return len(names)


if __name__ == '__main__':
    key = re.search(r'openlist-[A-Za-z0-9_-]{20,}|[A-Za-z0-9_-]{40,}', sys.stdin.read())
    if not key or len(sys.argv) != 2:
        raise SystemExit('用法见 deploy/README.md。')
    print('清理空文件夹', tidy(key.group(), sys.argv[1], datetime.now(timezone.utc)))
