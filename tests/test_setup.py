"""No network. Model the three stock APIs, including their different envelopes."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qsl
import json
import os
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'deploy'))
import setup

SECRET = 'PRIVATE_test_only_1234'
PROBE, OTHER, OLD = ('1' * 32, '2' * 32, '3' * 32)
LDAP = '958aad6637844d2ab89aa7b6fab6e25c'
KEY = 'b' * 32


class Installation(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / 'library'
        self.root.mkdir()
        self.file = Path(temp.name) / 'pilipala.json'
        self.file.write_text((Path(setup.__file__).parent / 'plugin.json.example').read_text()
                             .replace('EXACT_OPENLIST_STORAGE_ID', 'intake-test'))
        self.file.chmod(0o600)
        self.cfg = json.loads((Path(setup.__file__).parent / 'setup.json.example').read_text()
                              .replace('REPLACE_ME', SECRET))
        self.cfg['jellyfin']['probe_id'] = PROBE
        self.changes, self.folders, self.accounts, self.keys = [], [], [], []
        self.initialized = self.complete = self.installed = False
        self.updates = [{'Key': 'PluginUpdates', 'Id': 'task', 'Triggers': [1]}]
        self.users = {uid: {'IsAdministrator': uid == 'a'*32, 'EnableAllFolders': uid != OLD,
                            'EnabledFolders': [] if uid != OLD else ['4'*32], 'EnableDownload': False}
                      for uid in ('a'*32, PROBE, OTHER, OLD)}
        self.plugins, self.ldap, self.plugin = [], {'Other': 'keep'}, {}
        self.settings = {'TransferExcludeWords': ['existing'], 'Storages': [{'id': 'local'}]}
        self.fault = None
        self.scan = {'Key': 'RefreshLibrary', 'State': 'Idle'}
        self.started, self.finished = None, False
        self.missing_path = self.ignore_policy = self.fail_scan = self.inactive = self.ignore_triggers = False

    def respond(self, port, method, uri, body, headers):
        url = urlsplit(uri)
        path, query = url.path, dict(parse_qsl(url.query))
        self.assertFalse(url.netloc)
        change = method != 'GET' or '/install/' in path
        if change:
            self.changes.append(path)
        if self.fault == path:
            return 200, {'success': False, 'code': 403, 'message': SECRET}
        if port == 5244:
            self.assertEqual(headers['Authorization'], SECRET)
            if path == '/api/admin/user/list':
                data = {'content': self.accounts, 'total': len(self.accounts)}
            else:
                self.assertEqual((method, path), ('POST', '/api/admin/user/create'))
                self.assertEqual(body.pop('password'), SECRET)
                self.accounts.append(body)
                data = None
            return 200, {'code': 200, 'data': data}
        if port == 3001:
            self.assertTrue(path.startswith('/api/v1/'))
            data = None
            if path.endswith('/login/initialization'):
                if change:
                    self.assertEqual(body['password'], body['confirm_password'])
                    self.assertEqual(body['api_key'], SECRET)
                    self.initialized = True
                else:
                    data = {'initialized': self.initialized}
            else:
                self.assertTrue(self.initialized)
                self.assertEqual(headers['X-API-KEY'], SECRET)
                if '/system/setting/' in path:
                    key = path.split('/')[-1]
                    if change:
                        self.settings[key] = body
                    else:
                        data = {'value': self.settings.get(key)}
                elif path.endswith('/plugin/'):
                    self.assertEqual(query['state'], 'installed')
                    data = [dict(id='Pilipala', state=not self.inactive, installed=self.installed)]
                elif path.endswith('/plugin/installed'):
                    data = ['Pilipala'] if self.installed else []
                elif path.endswith('/plugin/install/Pilipala'):
                    self.assertEqual(method, 'GET')
                    self.assertEqual(query['repo_url'], 'local://Pilipala?path=/opt/pilipala&version=v3')
                    self.installed = True
                else:
                    self.assertTrue(self.installed and path.endswith('/plugin/Pilipala'))
                    if change:
                        self.assertEqual(method, 'PUT')
                        self.plugin = body
                    else:
                        data = self.plugin
            return 200, {'success': True, 'data': data}
        self.assertEqual(port, 8097)
        if path == '/System/Info/Public':
            return 200, {'StartupWizardCompleted': self.complete}
        if path == '/Startup/User':
            if change:
                self.assertEqual(body['Password'], SECRET)
            return 200, {}
        if path == '/Users/AuthenticateByName':
            self.assertEqual(body['Pw'], SECRET)
            return 200, {'AccessToken': SECRET, 'User': {'Policy': {'IsAdministrator': True}}}
        self.assertIn('Token="', headers['Authorization'])
        if path == '/Startup/Complete':
            self.complete = True
        elif path == '/Auth/Keys':
            if not change:
                return 200, {'Items': self.keys}
            self.keys.append({'AppName': query['app'], 'AccessToken': KEY})
        elif path == '/ScheduledTasks':
            if self.started is not None:
                self.started += 1
                if self.started == 2:
                    self.scan['State'] = 'Running'
                if self.started == 3:
                    self.finished = True
                    self.scan.update(State='Idle', LastExecutionResult={'EndTimeUtc': 'new', 'Status': 'Failed' if self.fail_scan else 'Completed'})
            return 200, [*self.updates, self.scan]
        elif path == '/Library/Refresh':
            self.assertEqual(len(self.folders), 4)
            self.assertEqual(method, 'POST')
            self.started = 0
        elif path == '/Library/PhysicalPaths':
            return 200, [f['Locations'][0] for f in self.folders] if self.finished and not self.missing_path else []
        elif path == '/ScheduledTasks/task/Triggers':
            if not self.ignore_triggers:
                self.updates[0]['Triggers'] = body
        elif path == '/Library/VirtualFolders':
            if not change:
                return 200, self.folders
            if 'check' in query['paths']:
                self.assertFalse(self.users[OTHER]['EnableAllFolders'])
            self.folders.append({'Name': query['name'], 'ItemId': str(4+len(self.folders))*32,
                                 'Locations': [query['paths']], 'CollectionType': query['collectionType']})
        elif path == '/Users':
            return 200, [{'Id': uid, 'Policy': pol} for uid, pol in self.users.items()]
        elif path.endswith('/Policy'):
            if not self.ignore_policy:
                self.users[path.split('/')[2]] = body
        elif path == '/Plugins':
            return 200, self.plugins
        elif path == '/Packages/Installed/LDAP%20Authentication':
            self.assertEqual(query['version'], '24.0.0.0')
            self.assertEqual(query['assemblyGuid'].replace('-', ''), LDAP)
            self.assertEqual(query['repositoryUrl'], 'https://repo.jellyfin.org/files/plugin/manifest.json')
            self.plugins.append({'Id': LDAP, 'Version': '24.0.0.0', 'Status': 'Restart'})
        elif path == '/System/Restart':
            self.plugins[0]['Status'] = 'Active'
        elif path.replace('-', '') == f'/Plugins/{LDAP}/Configuration':
            self.assertEqual(self.plugins[0]['Status'], 'Active')
            if not change:
                return 200, self.ldap
            self.ldap = body
        else:
            self.assertEqual(path, '/Sessions/Logout')
        return 204, None

    def invoke(self, ok=True):
        def connect(host, port, **kwargs):
            self.assertEqual(host, '127.0.0.1')
            self.assertGreater(kwargs['timeout'], 0)
            def request(method, uri, body=None, headers=None):
                req = json.loads(body) if body else None
                conn.status, payload = self.respond(port, method, uri, req, headers)
                conn.payload = json.dumps(payload).encode() if payload is not None else b''
            conn = type('Connection', (), {'close': lambda *_: None, 'read': lambda c, *args: c.payload})()
            conn.request = request
            conn.getresponse = lambda: conn
            return conn
        out, err = StringIO(), StringIO()
        with patch.object(setup, 'HTTPConnection', connect), patch.object(setup, 'sleep'), \
                patch.object(sys, 'stdin', StringIO(json.dumps(self.cfg))), \
                redirect_stdout(out), redirect_stderr(err):
            rc = setup.main(self.file, self.root)
        for marker in (KEY, SECRET):
            self.assertNotIn(marker, out.getvalue()+err.getvalue())
        if not ok:
            self.assertNotEqual(rc, 0)
            self.assertTrue(err.getvalue())
            return
        self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(json.loads(out.getvalue())['enabled_folders'], ['4'*32, '5'*32, '6'*32])

    def test_empty_then_second_run_makes_no_changes(self):
        self.invoke()
        self.assertTrue(self.complete)
        self.assertEqual(len(self.keys), 1)
        self.assertEqual(json.loads(self.file.read_text())['jellyfin_key'], KEY)
        self.assertEqual(self.accounts[0]['permission'], 56)
        self.assertEqual(self.accounts[0]['role'], 0)
        self.assertEqual(self.accounts[0]['base_path'], self.cfg['openlist']['base_path'])
        self.assertEqual(self.settings['Storages'][0], {'id': 'local'})
        store = self.settings['Storages'][1]
        self.assertEqual(store['config']['username'], self.accounts[0]['username'])
        self.assertEqual(store['config']['password'], SECRET)
        self.assertEqual(self.settings['TransferExcludeWords'], ['existing', r'\.(srt|ass|ssa|vtt|sub|idx|sup|mks)$'])
        scrape = self.settings['ScrapingSwitchs']
        self.assertEqual(set(scrape.values()), {'仅缺失', '跳过'})
        self.assertEqual({k for k, v in scrape.items() if v == '仅缺失'},
                         {'movie_nfo', 'movie_poster', 'tv_nfo', 'tv_poster', 'episode_nfo'})
        self.assertTrue(self.plugin['enabled'])
        self.assertLess(self.changes.index('/api/v1/system/setting/Directories'),
                        self.changes.index('/api/v1/plugin/Pilipala'))
        rules = self.settings['Directories']
        self.assertEqual([r['media_type'] for r in rules], [None, '电视剧'])
        for rule in rules:
            self.assertEqual(rule['storage'], 'intake-test')
            self.assertEqual(rule['storage'], rule['library_storage'])
            self.assertIsNone(rule['monitor_type'])
            self.assertEqual(rule['transfer_type'], 'move')
            self.assertTrue(rule['renaming'])
            self.assertFalse(rule['scraping'])
            self.assertEqual(rule['overwrite_mode'], 'never')
        self.assertEqual([f['Locations'][0] for f in self.folders],
                         ['/library/Movies', '/library/Shows', '/library/anime', '/library/_pilipala-check'])
        self.assertEqual(self.users[OTHER]['EnabledFolders'], ['4'*32, '5'*32, '6'*32])
        self.assertEqual(self.users[OLD]['EnabledFolders'], ['4'*32])
        self.assertFalse(self.users[OTHER]['EnableDownload'])
        self.assertEqual(self.users[PROBE]['EnabledFolders'], ['4'*32, '5'*32, '7'*32])
        self.assertEqual(self.ldap['EnabledFolders'], ['4'*32, '5'*32, '6'*32])
        self.assertEqual([f['CollectionType'] for f in self.folders], ['movies', 'tvshows', 'tvshows', 'movies'])
        self.assertFalse(self.users[PROBE]['EnableAllFolders'])
        self.assertEqual(self.updates[0]['Triggers'], [])
        self.assertEqual(self.ldap['Other'], 'keep')
        self.assertEqual(self.ldap['LdapAdminFilter'], '_disabled_')
        self.assertEqual(self.ldap['LdapBindPassword'], SECRET)
        for field in ('CreateUsersFromLdap', 'EnableAllFolders', 'AllowPassChange', 'SkipSslVerify'):
            self.assertIs(self.ldap[field], False)
        self.changes.clear()
        stamp = self.file.stat().st_mtime_ns
        self.invoke()
        self.assertEqual(self.changes, [])
        self.assertEqual(self.file.stat().st_mtime_ns, stamp)

    def test_old_watchers_are_off_even_when_plugin_install_fails(self):
        rules = setup.directory_rules(json.loads(self.file.read_text()))
        unrelated = dict(name='unrelated', storage='other', download_path='/other', monitor_type='monitor')
        self.settings['Directories'] = [unrelated, *(dict(r, monitor_type='monitor') for r in rules)]
        self.fault = '/api/v1/plugin/install/Pilipala'
        self.invoke(False)
        saved = self.settings['Directories']
        self.assertEqual(saved[0], unrelated)
        self.assertEqual([x['monitor_type'] for x in saved[1:]], [None, None])
        self.fault = None
        self.invoke()
        self.assertEqual(self.settings['Directories'], saved)

    def test_old_rule_must_not_redirect_a_verified_target(self):
        rule = setup.directory_rules(json.loads(self.file.read_text()))[1]
        self.settings['Directories'] = [dict(rule, library_category_folder=True)]
        self.invoke(False)
        self.assertFalse(self.plugin.get('enabled'))

    def test_foreign_watcher_cannot_take_over_inbox(self):
        rule = dict(name='other', storage='intake-test', download_path='/incoming/sub', monitor_type='monitor')
        self.settings['Directories'] = [rule]
        self.invoke(False)
        self.assertEqual(self.settings['Directories'], [rule])
        self.assertFalse(self.plugin.get('enabled'))

    def test_anime_must_be_an_independent_sibling(self):
        lib = json.loads(self.file.read_text())
        for bad in ('/', '/incoming', '/media/Shows', '/media/shows', '/media/Shows/anime',
                    '/media/_pilipala-check', '/media/Movies', '/elsewhere/anime'):
            with self.subTest(directory=bad):
                self.file.write_text(json.dumps(dict(lib, anime=bad)))
                self.invoke(False)
                self.assertFalse(self.changes)

    def test_previously_restricted_user_is_not_granted_anime(self):
        self.users[OLD]['EnabledFolders'] = ['4'*32,'5'*32]
        self.invoke()
        self.assertEqual(self.users[OLD]['EnabledFolders'], ['4'*32,'5'*32])
        self.assertFalse(self.users[OLD]['EnableAllFolders'])

    def test_unsafe_account_or_root_rejected(self):
        for path in ('/', '/x/../', '/x//data', 'relative'):
            self.cfg['openlist']['base_path'] = path
            self.invoke(False)
        self.assertFalse(self.changes)
        self.cfg['openlist']['base_path'] = '/demo'
        self.accounts.append(dict(username=self.cfg['openlist']['username'], base_path='/demo',
                                  role=0, permission=120, disabled=False))
        self.invoke(False)
        self.assertNotIn('Directories', self.settings)
        self.assertEqual(len(self.accounts), 1)

    def test_failed_install_then_restart_uses_same_key_and_preserves_other_users(self):
        self.fault = '/api/v1/plugin/install/Pilipala'
        self.invoke(False)
        self.assertEqual(len(self.keys), 1)
        self.assertTrue(all(not r['monitor_type'] for r in self.settings.get('Directories', [])))
        self.fault = None
        self.invoke()
        self.assertEqual(len(self.keys), 1)
        self.users[OLD]['EnabledFolders'].append('7'*32)
        self.invoke()
        self.assertEqual(self.users[OLD]['EnabledFolders'], ['4'*32])

    def test_conflicting_folder_or_key_never_rewritten(self):
        self.invoke()
        self.changes.clear()
        self.keys[0]['AccessToken'] = 'c'*32
        self.invoke(False)
        self.keys[0]['AccessToken'] = KEY
        self.folders[0]['Locations'] = ['/library']
        self.invoke(False)
        self.assertFalse(self.changes)

    def test_scan_after_creation_waits_for_fresh_idle_and_verifies_registered_paths(self):
        self.scan['LastExecutionResult'] = {'EndTimeUtc': 'old', 'Status': 'Completed'}
        self.invoke()
        self.assertTrue(self.finished)
        self.assertEqual(self.changes.count('/Library/Refresh'), 1)
        self.invoke()
        self.assertEqual(self.changes.count('/Library/Refresh'), 1)

    def test_incomplete_registration_cannot_start_directory_monitor(self):
        self.missing_path = True
        self.invoke(False)
        self.assertNotIn('Directories', self.settings)
        self.assertEqual(self.changes.count('/Library/Refresh'), 1)

    def test_nonempty_local_folders_are_not_modified(self):
        shows = self.root / 'Shows'
        shows.mkdir()
        (shows / 'notes.txt').write_text('keep')
        self.invoke()
        self.assertEqual([p.name for p in shows.iterdir()], ['notes.txt'])
        for name in ('Movies', 'anime', '_pilipala-check'):
            self.assertEqual((self.root / name / '.keep').read_bytes(), b'')
        stamp = (self.root / 'Movies/.keep').stat().st_mtime_ns
        self.invoke()
        self.assertEqual(stamp, (self.root / 'Movies/.keep').stat().st_mtime_ns)

    def test_reject_redirected_library_before_any_write(self):
        (self.root / 'Movies').symlink_to(self.root.parent)
        self.invoke(False)
        self.assertFalse(self.changes)

    def test_failed_scan_does_not_start_monitor(self):
        self.fail_scan = True
        self.invoke(False)
        self.assertNotIn('Directories', self.settings)

    def test_overlapping_legacy_library_rejected_before_adding_sample(self):
        self.folders.append({'Name': 'legacy', 'Locations': ['/library'], 'ItemId': '7'*32})
        self.invoke(False)
        self.assertNotIn('Directories', self.settings)
        self.assertFalse(any('check' in f['Locations'][0] for f in self.folders))

    def test_read_back_permissions_before_sample(self):
        self.ignore_policy = True
        self.invoke(False)
        self.assertNotIn('Directories', self.settings)
        self.assertEqual(len(self.folders), 3)

    def test_enabled_but_inactive_plugin_cannot_start_monitor(self):
        self.inactive = True
        self.invoke(False)
        self.assertTrue(all(not r['monitor_type'] for r in self.settings['Directories']))

    def test_plugin_update_triggers_read_back(self):
        self.ignore_triggers = True
        self.invoke(False)
        self.assertNotIn('Directories', self.settings)

    def test_alert_rotation_and_initial_key_use_one_verified_write(self):
        url = 'https://example.invalid/notify?key=' + SECRET
        original = self.file.stat()
        with patch.dict(os.environ, MEDIA_ALERT_URL=url, ALERT_FORMAT='text'), \
                patch.object(os, 'pwrite', wraps=os.pwrite) as write:
            self.invoke()
            write.assert_called_once()
            self.assertEqual(write.call_args.args[2], 0)
            first = json.loads(self.file.read_bytes())
            self.assertEqual((first['jellyfin_key'], first['alert_url'], first['alert_format']), (KEY, url, 'text'))
            length = self.file.stat().st_size
            self.invoke()
            write.assert_called_once()
            os.environ.update(MEDIA_ALERT_URL='https://example.invalid/n', ALERT_FORMAT='json')
            self.invoke()
            self.assertEqual(write.call_count, 2)
            data = self.file.read_bytes()
            self.assertEqual(data, write.call_args.args[1])
            self.assertEqual(len(data), length)
            self.assertNotIn(SECRET.encode(), data)
            self.assertEqual(json.loads(data), dict(first, alert_url='https://example.invalid/n', alert_format='json'))
            self.assertEqual(self.file.stat().st_ino, original.st_ino)
            self.assertEqual(self.file.stat().st_mode, original.st_mode)
            os.environ.pop('ALERT_FORMAT')
            self.invoke()
            current = json.loads(self.file.read_bytes())
            self.assertFalse({'alert_url', 'alert_format'} & current.keys())
            self.assertTrue(self.plugin['enabled'])

    def test_invalid_optional_alert_settings_do_not_prevent_intake(self):
        for url, fmt in (('https://', 'text'), ('http://example.invalid/path', 'text'),
                         ('https://user@example.invalid/path', 'text'), ('https://example.invalid/n', 'xml')):
            with patch.dict(os.environ, MEDIA_ALERT_URL=url, ALERT_FORMAT=fmt):
                self.invoke()
                self.assertFalse({'alert_url', 'alert_format'} & json.loads(self.file.read_bytes()).keys())
                self.assertTrue(self.plugin['enabled'])

    def test_plugin_file_short_write_or_changed_readback_stops_setup(self):
        with patch.object(os, 'pwrite', return_value=1):
            self.invoke(False)
        self.assertNotIn('Directories', self.settings)
        with patch.object(os, 'pread', return_value=b'{}'):
            self.invoke(False)
        self.assertNotIn('Directories', self.settings)

    def test_private_output_required(self):
        self.file.chmod(0o644)
        self.invoke(False)
        self.assertFalse(self.changes)


if __name__ == '__main__':
    main()
