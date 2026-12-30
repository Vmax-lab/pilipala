"""One local, authenticated Jellyfin -> redirect -> ranged cloud read per cron tick."""
from contextlib import contextmanager
import fcntl
import http.client as http
import json
import os
from pathlib import Path
import random
import re
import socket
import time
from urllib.parse import urlencode, urlsplit

STATE = Path('/data/media-playback.json')
GATEWAY = 'http://127.0.0.1:9002'
SIZE = 2_000_000
RANGE = {'Range': f'bytes=0-{SIZE - 1}', 'Accept-Encoding': 'identity'}


@contextmanager
def request(url, headers=None, body=None):
    # No ambient proxies, cookies, redirect following or credentials on the CDN leg.
    target = urlsplit(url)
    connection = (http.HTTPSConnection if target.scheme == 'https' else http.HTTPConnection)(
        target.netloc, timeout=12)
    try:
        path = target.path or '/'
        if target.query:
            path += '?' + target.query
        connection.request('POST' if body else 'GET', path, body=body, headers=headers or {})
        with connection.getresponse() as response:
            yield response
    finally:
        connection.close()


def alert(message):
    url = os.environ.get('MEDIA_ALERT_URL')
    fmt = os.getenv('ALERT_FORMAT', 'json')
    if not url or not url.startswith('https://') or fmt not in ('json', 'text'):
        return False
    if fmt == 'text':
        content, body = 'text/plain; charset=utf-8', message.encode()
    else:
        content = 'application/json'
        body = json.dumps({'msgtype': 'text', 'text': {'content': message}}).encode()
    try:
        with request(url, {'Content-Type': content}, body) as response:
            if not 200 <= response.status < 300:
                return False
            if fmt == 'text':
                return True
            result = response.read(4097)
            code = json.loads(result).get('errcode') if len(result) <= 4096 else None
            return type(code) is int and code == 0
    except (OSError, http.HTTPException, ValueError, AttributeError):
        return False


class Failure(Exception):
    pass


def check(response, expected):
    if response.status != expected:
        if response.status in (401, 403, 429):
            wait = response.getheader('Retry-After', '')
            error = Failure('拒绝或限流')
            error.delay = int(wait) if wait.isdigit() and len(wait) <= 9 else 0
            raise error
        if response.status >= 500:
            if re.search(rb'lookup [^\r\n]+(?:i/o timeout|no such host|server misbehaving)', response.read(4096)):
                raise socket.gaierror()
        raise Failure(f'HTTP {response.status}')


def auth(path=None):
    # Jellyfin hides other viewers from ordinary accounts on this one endpoint.
    field = 'jellyfin_key' if path == '/Sessions' else 'probe_token'
    key = json.loads(Path(os.environ['MEDIA_CONFIG']).read_text())[field]
    if not isinstance(key, str) or not key:
        raise Failure('播放探测未配置')
    return {'Authorization': f'MediaBrowser Token="{key}"'}


def jellyfin(path):
    with request(GATEWAY + path, auth(path)) as response:
        check(response, 200)
        return json.loads(response.read(16_000_000))


def busy():
    sessions = jellyfin('/Sessions')
    if not isinstance(sessions, list):
        raise Failure('会话状态未知')
    return any(s.get('NowPlayingItem') is not None for s in sessions)


def encoded(item):
    return any(stream.get('Type') == 'Video'
               and (stream.get('Codec') or '').strip().lower() not in ('', 'unknown', 'none')
               for stream in item.get('MediaStreams') or [])


def choose():
    # Bound the response and peak memory even for libraries with many streams.
    start, choices = 0, []
    while True:
        page = jellyfin('/Items?Recursive=true&IncludeItemTypes=Movie,Episode'
                        '&Fields=MediaStreams,MediaSources&EnableImages=false&EnableUserData=false'
                        f'&StartIndex={start}&Limit=24&SortBy=SortName')
        for item in page['Items']:
            sources = item.get('MediaSources') or []
            known = next((s for s in sources if encoded(s)), None)
            if known or (len(sources) <= 1 and encoded(item)):
                choices.append((item['Id'], known['Id'] if known else None))
        start += len(page['Items'])
        if not page['Items'] or start >= page['TotalRecordCount']:
            return random.choice(choices) if choices else None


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


def direct(item, source):
    url = GATEWAY + f'/Videos/{item}/stream?' + urlencode({'Static': 'true', 'MediaSourceId': source})
    with request(url, {**RANGE, **auth()}) as response:
        check(response, 302)
        url = response.getheader('Location', '')
        if not cdn_host(url):
            raise Failure('无有效云盘直链')
        return url


def sample(url):
    with request(url, RANGE) as response:
        check(response, 206)
        if response.getheader('Content-Type', '').lower().startswith(('text/', 'application/json')):
            raise Failure('返回非视频内容')
        if not re.fullmatch(rf'bytes 0-{SIZE-1}/[0-9]+', response.getheader('Content-Range', '')):
            raise Failure('范围错误')
        if len(response.read(SIZE)) != SIZE:
            raise Failure('读取不完整')


def save(path, state):
    tmp = path.with_suffix('.new')
    with tmp.open('w') as out:
        json.dump(state, out, ensure_ascii=False)
        out.flush()
        os.fsync(out.fileno())
    tmp.replace(path)


def run(path, now, sample_id=None):
    state = json.loads(path.read_text()) if path.exists() else {}
    slot, day = now // 600, (now + 8 * 3600) // 86400
    if slot <= state.get('slot', -1) or now < state.get('retry_at', 0):
        return
    if day > state.get('day', -1):
        state.update(day=day, reserved=0)
    if state['reserved'] + SIZE > 300_000_000:
        return
    durations = {}
    state.update(slot=slot, checked_at=now, skipped='未完成', ms=durations, ok=None, mbps=None)
    save(path, state)

    def measure(step, operation, *args):
        state['step'] = step
        start = time.monotonic()
        try:
            return operation(*args)
        finally:
            durations[step] = max(1, round((time.monotonic() - start) * 1000))

    try:
        if measure('会话', busy):
            state.update(skipped='观看中')
            return save(path, state)
        choice = (sample_id, None) if sample_id else measure('片库', choose)
        if not choice:
            state.update(skipped='无编码信息')
            return save(path, state)
        item, source = choice
        info = measure('条目', jellyfin, f'/Items/{item}')
        if sample_id and info['Id'] != sample_id:
            raise Failure('验收条目不匹配')
        sources = info['MediaSources']
        if not source and len(sources) == 1:
            source = sources[0]['Id']
        if not source or not any(s['Id'] == source and (encoded(s) or (len(sources) == 1 and encoded(info)))
                             for s in sources):
            raise Failure('片源不匹配')
        if measure('复查会话', busy):
            state.update(skipped='观看中')
            return save(path, state)
        # Account for the entire read before either endpoint can send bytes.
        state['reserved'] += SIZE
        save(path, state)
        url = measure('取直链', direct, item, source)
        if measure('读取前会话', busy):
            state.update(skipped='观看中')
            return save(path, state)
        measure('读取', sample, url)
    except (OSError, http.HTTPException, ValueError, KeyError, TypeError, AttributeError, Failure) as exc:
        stage = {'取直链': 'OpenList', '读取': '云盘'}.get(state['step'], 'Jellyfin')
        reason = (str(exc) if isinstance(exc, Failure) else
                  '超时' if isinstance(exc, TimeoutError) else '请求或响应异常')
        if isinstance(exc, socket.gaierror) or (stage == 'OpenList' and reason != '拒绝或限流'
                                                and os.getenv('OPENLIST_DNS') == 'timeout'):
            reason, stage = stage + ' 域名解析失败', 'DNS'
        failures = state.get('failures', 0) + 1
        state.update(failures=failures, error=stage + ' · ' + reason, mbps=None)
        if reason == '拒绝或限流':
            state['retry_at'] = now + max(exc.delay, min(7200, 600 * 2 ** min(failures, 4)))
    else:
        state.update(failures=0, error='', last_ok=now, mbps=round(SIZE * 8 / durations['读取'] / 1000, 2))
    state.update(skipped='', measured_at=now, ok=not state['failures'])
    bad = state['failures'] >= 3
    if (bad or state['ok']) and bad != state.get('alerted', False):
        message = f"媒体播放探测连续失败，{state['step']} · {state['error']}" if bad else '媒体播放探测已恢复'
        state['notify_ok'] = alert(message)
        if state['notify_ok']:
            state['alerted'] = bad
    save(path, state)
    return state['ok']


def window(path=STATE):
    now = int(time.time())
    state = json.loads(path.read_text()) if path.exists() else {}
    if busy() or now < state.get('retry_at', 0) or state.get('slot', -1) > now // 600:
        raise Failure('当前不能升级')
    return max(0, (state.get('slot', -1) + 1) * 600 - now)


def main(path=STATE, sample_id=None, report=False):
    os.umask(0o077)
    with path.with_suffix('.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        result = run(path, int(time.time()), sample_id)
        if report and result is not None:
            state = json.loads(path.read_text())
            print('抽查成功' if result else '抽查失败', *(f'{k}={ms}ms' for k, ms in state['ms'].items()))
        return result


if __name__ == '__main__':
    import signal
    import sys
    signal.alarm(120)
    if len(sys.argv) == 1:
        main()
    elif sys.argv[1] == 'notify':
        signal.alarm(15)
        sys.exit(0 if alert(os.environ['MEDIA_ALERT_MESSAGE']) else 1)
    elif sys.argv[1] == '--check':
        signal.alarm(36)
        ok = main(report=True)
        if ok is None:
            print('本轮跳过，请检查播放状态、时段、退避或额度。')
            sys.exit(2)
        sys.exit(0 if ok else 1)
    elif sys.argv[1] == 'window':
        print(window())
    elif not re.fullmatch('[0-9a-f]{32}', sys.argv[1]) or not main(sample_id=sys.argv[1]):
        sys.exit(1)
