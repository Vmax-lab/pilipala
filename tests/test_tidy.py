"""No network. A small tree stands in for the drive."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'deploy'))
import tidy_incoming as tidy

NOW = datetime(2026, 1, 3, tzinfo=timezone.utc)
OLD, NEW = NOW - timedelta(days=2), NOW - timedelta(hours=3)
ROOT = '/drive/incoming'


class Tidy(TestCase):
    def run_on(self, tree, broken=None, short=None):
        self.removed = []

        def call(token, action, **body):
            if action == 'remove':
                self.removed += [f"{body['dir']}/{n}" for n in body['names']]
                return {}
            self.assertTrue(body['refresh'])
            if body['path'] == broken:
                raise RuntimeError('list 500')
            rows = [dict(name=n, is_dir=d, modified=m.isoformat().replace('+00:00', 'Z'))
                    for n, d, m in tree.get(body['path'], [])]
            return {'content': rows or None, 'total': len(rows) + (body['path'] == short)}
        with patch.object(tidy, 'call', call):
            return tidy.tidy('t', ROOT, NOW)

    def test_only_old_folders_without_any_file_go(self):
        count = self.run_on({
            ROOT: [('empty', True, OLD), ('fresh', True, NEW), ('nested', True, OLD), ('kept', True, OLD),
                   ('filling', True, OLD), ('loose.mkv', False, OLD)],
            ROOT + '/nested': [('Season 1', True, OLD)],
            ROOT + '/kept': [('Subs', True, OLD)], ROOT + '/kept/Subs': [('a.ass', False, OLD)],
            ROOT + '/filling': [('Season 2', True, NEW)]})
        self.assertEqual((count, self.removed), (2, [ROOT + '/empty', ROOT + '/nested']))

    def test_unreadable_or_incomplete_listing_removes_nothing(self):
        tree = {ROOT: [('empty', True, OLD), ('other', True, OLD)]}
        for fault in ({'broken': ROOT + '/other'}, {'short': ROOT + '/other'}, {'short': ROOT}):
            with self.subTest(fault), self.assertRaises(RuntimeError):
                self.run_on(tree, **fault)
            self.assertEqual(self.removed, [])

    def test_refuses_a_whole_drive(self):
        for root in ('/', '/drive', 'drive/incoming', '/drive/incoming/'):
            with self.subTest(root), self.assertRaises(SystemExit):
                tidy.tidy('t', root, NOW)


if __name__ == '__main__':
    main()
