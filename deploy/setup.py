"""Configure loopback services using stdin and optional alert settings from the environment."""
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from time import sleep
from urllib.parse import urlencode, urlsplit
import fcntl
import json
import os
import re
import stat
import sys

LDAP = '958aad66-3784-4d2a-b89a-a7b6fab6e25c'
VERSION = '24.0.0.0'
KEY_NAME = 'Pilipala'
EMPTY_KEY = 'REPLACE_WITH_LIBRARY_API_KEY'
SUBTITLES = r'\.(srt|ass|ssa|vtt|sub|idx|sup|mks)$'


class Refused(Exception):
    """Only fixed, non-sensitive diagnostics may leave the process."""


class HttpError(Refused):
    def __init__(self, port, status):
        super().__init__(f'本机接口 {port} 返回 HTTP {status}')
        self.status = status


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def client(port, prefix='', **headers):
    def call(path, body=None, method=None, **params):
        url = prefix + path + ('?' + urlencode(params) if params else '')
        data = None if body is None else json.dumps(body).encode()
        with closing(HTTPConnection('127.0.0.1', port, timeout=90)) as conn:
            conn.request(method or ('GET' if data is None else 'POST'), url, data,
                         {'Content-Type': 'application/json', **headers})
            response = conn.getresponse()
            if response.status not in (200, 201, 204):
                raise HttpError(port, response.status)
            result = json.loads(response.read() or b'null')
        if port == 8097:
            return result
        if port == 3001:
            require(result['success'] is True, 'MoviePilot 拒绝配置')
        else:
            require(result['code'] == 200, 'OpenList 拒绝配置')
        return result.get('data')
    return call


def folder(value):
    p = Path(value)
    require(p.anchor == '/' and str(p) == value and p != Path('/') and
            not re.search(r'[\x00-\x1f\x7f-\x9f\\?#,]|%[\da-fA-F]{2}', value) and
            all(not s.startswith('.') and s not in ('@Recycle', '#recycle', '@eaDir', 'extrafanart')
                for s in p.parts), '请检查目录范围')
    return p


def validate(cfg, lib):
    ol, mp, jf, ldap = (cfg[k] for k in ('openlist', 'moviepilot', 'jellyfin', 'ldap'))
    for value in [ol['admin_token'], mp['api_key'], ldap['LdapBindPassword']] + [
            s[k] for s in (ol, mp, jf) for k in ('username', 'password')]:
        require(isinstance(value, str) and value.strip() and value != 'REPLACE_ME', '请填完私有配置')
    require(re.fullmatch(r'[a-zA-Z0-9._~-]{16,256}', mp['api_key']), '请检查 MoviePilot API 密钥格式')
    require(not jf.get('probe_id') or re.fullmatch('[a-f0-9]{32}', jf['probe_id']), '请检查探测账号 ID')
    require(set(ldap) == set('LdapServer LdapPort UseSsl UseStartTls LdapBindUser LdapBindPassword '
                             'LdapBaseDn LdapSearchFilter LdapSearchAttributes LdapUsernameAttribute LdapUidAttribute'.split())
            and all(v for k, v in ldap.items() if k not in ('UseSsl', 'UseStartTls'))
            and not (ldap['UseSsl'] and ldap['UseStartTls'])
            and (ldap['LdapServer'] == '127.0.0.1' or ldap['UseSsl'] is True or ldap['UseStartTls'] is True),
            '请检查 LDAP 参数和传输保护')
    folder(ol['base_path'])
    inbox = folder(lib['incoming'])
    roots = [folder(lib[k]) for k in ('movies', 'series', 'anime')]
    roots.append(roots[0].parent / '_pilipala-check')
    require(len({p.parent for p in roots}) == 1 and len({p.name.casefold() for p in roots}) == len(roots)
            and all(not p.is_relative_to(inbox) and not inbox.is_relative_to(p) for p in roots),
            '请分开来件、电影、剧集、番剧和验收目录')
    require(re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,47}', lib['storage']) and
            lib['storage'] not in ('EXACT_OPENLIST_STORAGE_ID', 'local', 'alist'), '请指定独立存储 ID')
    require(lib['jellyfin_key'] == EMPTY_KEY or re.fullmatch('[a-f0-9]{32}', lib['jellyfin_key']),
            '请检查入库密钥格式')


def local_folders(lib):
    return [Path(lib[k]).name for k in ('movies', 'series', 'anime')] + ['_pilipala-check']


def prepare(lib, root):
    # Jellyfin 12.4 silently skips an entirely empty top-level directory.
    require(root.is_dir() and root.resolve() == root, '请挂载本地库')
    for name in local_folders(lib):
        path = root / name
        require(not path.is_symlink(), '本地库不能是软链接')
        path.mkdir(exist_ok=True)
        if not any(path.iterdir()):
            (path / '.keep').touch(exist_ok=False)


def openlist(cfg):
    api = client(5244, '/api', Authorization=cfg['admin_token'])
    account = dict(username=cfg['username'], base_path=cfg['base_path'], permission=56, role=0, disabled=False)

    def exists():
        users = []
        page = 1
        while True:
            data = api('/admin/user/list', page=page, per_page=100)
            users.extend(data['content'])
            if len(users) == data['total']:
                break
            require(data['content'] and len(users) < data['total'], 'OpenList 用户列表不完整')
            page += 1
        found = [u for u in users if u['username'].casefold() == cfg['username'].casefold()]
        require(not found or (len(found) == 1 and matches(found[0], account)), '已有 OpenList 账号的权限或目录不符')
        return found

    if not exists():
        api('/admin/user/create', {**account, 'password': cfg['password']})
        require(exists(), 'OpenList 账号未生效')


def matches(row, expected):
    return all(row.get(k) == v for k, v in expected.items())


def initialize(cfg):
    login = client(3001, '/api/v1/login')
    status = login('/initialization')
    if status['initialized'] is False:
        require(status.get('configured_username') in (None, '', cfg['username']), 'MoviePilot 固定管理员不符')
        login('/initialization', dict(username=cfg['username'], password=cfg['password'],
                                      confirm_password=cfg['password'], api_key=cfg['api_key']))
    api = client(3001, '/api/v1', **{'X-API-KEY': cfg['api_key']})
    require(isinstance(api('/plugin/installed'), list), '无法确认 MoviePilot 管理权限')
    return api


def directory_rules(lib):
    storage = lib['storage']
    # Manual transfers still use these defaults. Only the plugin may take incoming files.
    return [dict(name='Pilipala ' + key, media_type=kind, priority=i, storage=storage, library_storage=storage,
                  download_path=lib['incoming'], library_path=lib[key], monitor_type=None,
                  transfer_type='move', renaming=True, overwrite_mode='never', scraping=False,
                  library_type_folder=False, library_category_folder=False)
            for i, (kind, key) in enumerate([(None, 'movies'), ('电视剧', 'series')])]


def configure_mp(mp, ol, lib):
    def setting(key, update):
        path = '/system/setting/' + key
        current = mp(path)['value']
        wanted = update(current)
        if current != wanted:
            mp(path, wanted)
            saved = mp(path)['value']
            require(saved == update(saved), 'MoviePilot 设置未生效')

    def add(rows, entries, key):
        out = list(rows or [])
        for entry in entries:
            found = [r for r in out if r[key] == entry[key]]
            if not found:
                out.append(entry)
            else:
                require(len(found) == 1 and matches(found[0], entry), 'MoviePilot 同名配置不符')
        return out

    storage = lib['storage']
    store = dict(id=storage, name='Pilipala', type='alist',
                 config=dict(url='http://127.0.0.1:5244', username=ol['username'], password=ol['password']))
    def manual_only(current):
        # Disable existing rules before loading the plugin. Do not silently
        # inherit another watcher on the same input, including a parent path.
        rules, rows = directory_rules(lib), []
        inbox = Path(lib['incoming'])
        for row in current or []:
            if row.get('storage') == storage and row.get('download_path'):
                src = Path(row['download_path'])
                if src.is_relative_to(inbox) or inbox.is_relative_to(src):
                    dst = Path(row.get('library_path') or '')
                    expected = next((r for r in rules if Path(r['library_path']) == dst), None)
                    require(src == inbox and expected and row.get('library_storage') == storage
                            and (row.get('media_type') == expected['media_type'] or
                                 (expected['media_type'] is None and row.get('media_type') == '电影'))
                            and all(row.get(k, False) is False for k in ('library_type_folder', 'library_category_folder'))
                            and all(row.get(k) == expected[k] for k in
                                    ('transfer_type', 'renaming', 'overwrite_mode', 'scraping')),
                            '来件目录有冲突的整理规则')
                    rules.remove(expected)
                    row = {**row, 'monitor_type': None}
            rows.append(row)
        return add(rows, rules, 'name')

    setting('Directories', manual_only)
    setting('Storages', lambda old: add(old, [store], 'id'))
    setting('TransferExcludeWords', lambda old: old if SUBTITLES in (old or []) else [*(old or []), SUBTITLES])
    targets = {'movie': 'nfo poster backdrop logo disc banner thumb clearart landscape',
               'tv': 'nfo poster backdrop logo banner thumb clearart landscape', 'episode': 'nfo thumb',
               'season': 'nfo poster backdrop banner thumb landscape', 'music': 'nfo poster lyrics'}
    policy = {f'{kind}_{key}': '跳过' for kind, keys in targets.items() for key in keys.split()}
    policy.update(dict.fromkeys(('movie_nfo', 'movie_poster', 'tv_nfo', 'tv_poster', 'episode_nfo'), '仅缺失'))
    setting('ScrapingSwitchs', lambda old: {**(old or {}), **policy})

    if 'Pilipala' not in mp('/plugin/installed'):
        mp('/plugin/install/Pilipala', repo_url='local://Pilipala?path=/opt/pilipala&version=v3')
        require('Pilipala' in mp('/plugin/installed'), '本地插件安装未成功')
    path = '/plugin/Pilipala'
    plugin = mp(path)
    if plugin.get('enabled') is not True:
        mp(path, {**plugin, 'enabled': True}, method='PUT')
    active = [p for p in mp('/plugin/', state='installed') if p['id'] == 'Pilipala']
    require(len(active) == 1 and active[0]['state'] is True, '本地插件未实际启用')


def save_plugin(output, lib):
    # Keep the single-file bind mount readable throughout the update.
    fd = output.fileno()
    data = (json.dumps(lib, ensure_ascii=False, indent=2) + '\n').encode()
    data = data.ljust(os.fstat(fd).st_size)
    require(os.pwrite(fd, data, 0) == len(data), '入库配置写入不完整')
    os.fsync(fd)
    require(os.pread(fd, len(data) + 1, 0) == data, '入库配置回读不符')


def configure_alerts(lib):
    url, fmt = os.getenv('MEDIA_ALERT_URL', ''), os.getenv('ALERT_FORMAT')
    previous = lib.copy()
    try:
        target = urlsplit(url)
        valid = (target.scheme == 'https' and target.hostname and target.username is None
                 and not target.fragment and not any(c.isspace() for c in url))
    except ValueError:
        valid = False
    if valid and fmt in ('json', 'text'):
        lib.update(alert_url=url, alert_format=fmt)
    else:
        lib.pop('alert_url', None)
        lib.pop('alert_format', None)
    return lib != previous


def jellyfin(cfg, lib, output):
    auth = 'MediaBrowser Client="Pilipala", Device="Setup", DeviceId="pilipala-setup", Version="1"'

    def authorized(token):
        return client(8097, Authorization=f'{auth}, Token="{token}"')

    key = lib['jellyfin_key']
    fresh = key == EMPTY_KEY
    if fresh:
        jf = client(8097, Authorization=auth)
        completed = jf('/System/Info/Public')['StartupWizardCompleted']
        if not completed:
            jf('/Startup/User')
            try:
                jf('/Startup/User', dict(Name=cfg['username'], Password=cfg['password']))
            except HttpError as error:
                # A previous run may have set the password just before interruption.
                if error.status != 403:
                    raise
        login = jf('/Users/AuthenticateByName', dict(Username=cfg['username'], Pw=cfg['password']))
        require(login['User']['Policy']['IsAdministrator'] is True, '请使用 Jellyfin 初始管理员')
        jf = authorized(login['AccessToken'])
        if not completed:
            jf('/Startup/Complete', {})
    else:
        jf = authorized(key)

    def keys():
        return [k['AccessToken'] for k in jf('/Auth/Keys')['Items'] if k['AppName'] == KEY_NAME]

    tokens = keys()
    if fresh and not tokens:
        jf('/Auth/Keys', {}, app=KEY_NAME)
        tokens = keys()
    require(len(tokens) == 1 and re.fullmatch('[a-f0-9]{32}', tokens[0]) and
            (fresh or tokens[0] == key), '入库专用密钥不唯一或不匹配')
    if fresh:
        lib['jellyfin_key'] = tokens[0]
    alerts_changed = configure_alerts(lib)
    if fresh or alerts_changed:
        save_plugin(output, lib)
    if fresh:
        jf('/Sessions/Logout', {})
    return authorized(tokens[0])


def libraries(jf, lib, probe):
    path = '/Library/VirtualFolders'
    created = False

    def ensure(name, directory, kind):
        nonlocal created
        location = '/library/' + directory
        for attempt in range(2):
            folders = jf(path)
            for f in folders:
                if f['Name'] != name:
                    require(not any(Path(location).is_relative_to(p) or Path(p).is_relative_to(location)
                                    for p in f['Locations']), '已有库与新目录重叠')
            for f in folders:
                if f['Name'] == name:
                    require(f['Locations'] == [location] and f['CollectionType'].lower() == kind
                            and re.fullmatch('[a-f0-9]{32}', f['ItemId']) and int(f['ItemId'], 16),
                            '已有库与预期不符')
                    return f['ItemId']
            require(not attempt, '请核对 Jellyfin 库和目录')
            jf(path, {}, name=name, collectionType=kind, paths=location, refreshLibrary='false')
            created = True

    films, shows, anime, check = local_folders(lib)
    public = [ensure('电影', films, 'movies'), ensure('剧集', shows, 'tvshows'),
              ensure('番剧', anime, 'tvshows')]
    require(len(set(public)) == len(public), '观影库编号重复')

    def viewers():
        return {u['Id']: u['Policy'] for u in jf('/Users') if not u['Policy']['IsAdministrator']}

    def restrict(uid, policy, ids):
        if policy['EnableAllFolders'] or policy['EnabledFolders'] != ids:
            jf(f'/Users/{uid}/Policy', {**policy, 'EnableAllFolders': False, 'EnabledFolders': ids})

    # Before creating the sample library, close inherited access. Preserve
    # existing per-library restrictions and all unrelated policy fields.
    users = viewers()
    require(not probe or probe in users, '找不到指定的普通探测账号')
    for uid, policy in users.items():
        if policy['EnableAllFolders'] and uid != probe:
            restrict(uid, policy, public)
    users = viewers()
    require(all(not p['EnableAllFolders'] for uid, p in users.items() if uid != probe), '普通用户权限未收窄')
    sample = ensure('验收', check, 'movies')
    require(sample not in public, '验收库编号与观影库重复')
    preview = public[:2] + [sample]
    for uid, policy in users.items():
        allowed = preview if uid == probe else [x for x in policy['EnabledFolders'] if x != sample]
        restrict(uid, policy, allowed)
    saved = viewers()
    require(saved.keys() == users.keys() and all(
        not p['EnableAllFolders'] and ((set(p['EnabledFolders']) == set(preview)) if uid == probe
                                      else sample not in p['EnabledFolders'])
        for uid, p in saved.items()), '验收库权限未生效')
    return public, created


def registered(jf, lib, created):
    paths = {'/library/' + name for name in local_folders(lib)}

    def mapped():
        return paths.issubset(p.rstrip('/') for p in jf('/Library/PhysicalPaths'))

    # A 204 only means queued. Do not cancel a scan, or accept an old Idle result.
    submitted = False
    for _ in range(180):
        task, = (t for t in jf('/ScheduledTasks') if t.get('Key') == 'RefreshLibrary')
        last = task.get('LastExecutionResult') or {}
        if task['State'] == 'Idle':
            if not submitted:
                if not created and last.get('Status') == 'Completed' and mapped():
                    return
                previous = last.get('EndTimeUtc')
                jf('/Library/Refresh', {})
                submitted = True
            elif last.get('EndTimeUtc') and last['EndTimeUtc'] != previous:
                require(last['Status'] == 'Completed' and mapped(), '扫描未成功或媒体目录未全部登记')
                return
        sleep(2)
    raise Refused('媒体库扫描仍未完成，请等扫描结束后重试')


def configure_ldap(jf, ldap, folders):
    def updates():
        task, = (t for t in jf('/ScheduledTasks') if t.get('Key') == 'PluginUpdates')
        return task

    task = updates()
    if task['Triggers']:
        jf('/ScheduledTasks/' + task['Id'] + '/Triggers', [])

    def plugin():
        rows = [p for p in jf('/Plugins') if p['Id'].replace('-', '') == LDAP.replace('-', '')]
        if not rows:
            return None
        require(len(rows) == 1 and rows[0]['Version'] == VERSION, 'LDAP 版本或数量不符')
        return rows[0]['Status']

    status = plugin()
    if not status:
        jf('/Packages/Installed/LDAP%20Authentication', {}, assemblyGuid=LDAP, version=VERSION,
           repositoryUrl='https://repo.jellyfin.org/files/plugin/manifest.json')
    if not status or status == 'Restart':
        jf('/System/Restart', {})
        for _ in range(60):
            sleep(2)
            try:
                status = plugin()
            except (OSError, HTTPException, Refused):
                continue
            if status == 'Active':
                break
    require(status == 'Active', '请检查 LDAP 插件和 Jellyfin 重启状态')
    require(updates()['Triggers'] == [], '插件仍会自动更新')
    path = f'/Plugins/{LDAP}/Configuration'
    expected = dict(ldap, SkipSslVerify=False, LdapAdminFilter='_disabled_', CreateUsersFromLdap=False,
                    AllowPassChange=False, EnableAllFolders=False, EnabledFolders=folders)
    current = jf(path)
    if not matches(current, expected):
        jf(path, {**current, **expected})
        require(matches(jf(path), expected), 'LDAP 配置未生效')


def main(path=Path('/run/secrets/pilipala.json'), root=Path('/library')):
    step = '输入文件'
    try:
        cfg = json.load(sys.stdin)
        with os.fdopen(os.open(path, os.O_RDWR | os.O_NOFOLLOW), 'r+', encoding='utf-8') as output:
            meta = os.fstat(output.fileno())
            require(stat.S_ISREG(meta.st_mode) and stat.S_IMODE(meta.st_mode) == 0o600
                    and meta.st_uid == os.geteuid() and meta.st_nlink == 1, '请检查入库配置属主与权限')
            fcntl.flock(output, fcntl.LOCK_EX | fcntl.LOCK_NB)
            lib = json.load(output)
            validate(cfg, lib)
            prepare(lib, root)
            step = 'MoviePilot 初始化'
            mp = initialize(cfg['moviepilot'])
            step = 'OpenList 受限账号'
            openlist(cfg['openlist'])
            step = 'Jellyfin 初始化与入库密钥'
            jf = jellyfin(cfg['jellyfin'], lib, output)
            step = '独立媒体库'
            folders, created = libraries(jf, lib, cfg['jellyfin'].get('probe_id'))
            step = '插件更新与 LDAP'
            configure_ldap(jf, cfg['ldap'], folders)
            step = 'Jellyfin 首次扫描'
            registered(jf, lib, created)
            step = 'MoviePilot 入库设置'
            configure_mp(mp, cfg['openlist'], lib)
            print(json.dumps({'enabled_folders': folders}))
        return 0
    except Refused as error:
        print(step, error, file=sys.stderr)
    except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        print(step, '失败', type(error).__name__, file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
