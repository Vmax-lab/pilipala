"""One inbox. Use the actual v3 dispatcher and destination selector."""
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.application.directory import DirectoryHelper
from app.application.storage import StorageHelper
from app.monitor.dispatcher import TransferDispatcher
from app.schemas.system import TransferDirectoryConf
from app.schemas.types import MediaType


def test_inbox_has_no_automatic_route_but_keeps_both_manual_targets():
    rules = runpy.run_path('/snapshot/deploy/setup.py')['directory_rules'](
        dict(storage='intake', incoming='/incoming', movies='/media/Movies', series='/media/Shows', anime='/media/anime'))
    dirs = [TransferDirectoryConf(**r) for r in rules]
    assert len(dirs) == 2 and {d.download_path for d in dirs} == {'/incoming'}
    with patch.object(DirectoryHelper, 'get_dirs', return_value=dirs), \
            patch.object(StorageHelper, 'get_storage_references', return_value={}):
        for media, leaf, target in [(MediaType.MOVIE, 'Sample.2026.mkv', '/media/Movies'),
                                    (MediaType.TV, 'Sample.S01E03.mkv', '/media/Shows')]:
            source = Path('/incoming') / leaf
            assert TransferDispatcher._get_monitor_media_type('intake', source) is None
            assert not any(d.monitor_type for d in dirs)
            args = dict(storage='intake', src_path=source)
            assert DirectoryHelper().get_dir(SimpleNamespace(type=media), **args) is None
            result = DirectoryHelper().get_dir(SimpleNamespace(type=media), include_unsorted=True, **args)
            assert result.library_path == target and result.overwrite_mode == 'never'
