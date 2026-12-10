"""OpenZFS integration on a disposable CI runner with a temporary file-backed pool."""
from contextlib import closing
import gc
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from plexconfigcontrol.host_install import InstallError
from plexconfigcontrol.host_uninstall import zfs_change
from plexconfigcontrol.host_update import _ensure_idle
from test_host_ownership import open_state_files, write_operation_databases


def command(*args):
    subprocess.run(args, check=True, timeout=45)


def validate():
    if os.environ.get('GITHUB_ACTIONS') != 'true' or Path('/mnt/.ix-apps').exists():
        raise RuntimeError('Use a disposable GitHub Actions runner')
    with TemporaryDirectory() as temporary:
        area = Path(temporary)
        disk = area / 'disk'
        with disk.open('wb') as stream:
            stream.truncate(128 * 1024 * 1024)
        pool = 'pcc_ci_' + uuid4().hex[:16]
        command('zpool', 'create', '-o', 'cachefile=none', '-m', 'none', pool, str(disk))
        try:
            state = area / 'state'
            dataset = pool + '/state'
            command('zfs', 'create', '-o', f'mountpoint={state}', '-o', 'canmount=noauto', dataset)
            command('zfs', 'mount', dataset)
            write_operation_databases(state)
            with closing(sqlite3.connect(state / 'operations.sqlite3')) as held:
                held.execute('SELECT payload FROM operation').fetchone()
                try:
                    zfs_change('destroy', dataset)
                except InstallError as error:
                    if 'busy' not in str(error).lower():
                        raise
                else:
                    raise AssertionError('ZFS removed a mounted dataset with an open database')
            with patch('plexconfigcontrol.host_update.STATE', state):
                gc.disable()
                try:
                    _ensure_idle()
                    assert not open_state_files(state)
                    zfs_change('destroy', dataset)
                finally:
                    gc.enable()
            print('OpenZFS reproduced the busy dataset and removed it after the fixed idle check.')
        finally:
            command('zpool', 'destroy', pool)


if __name__ == '__main__':
    validate()
