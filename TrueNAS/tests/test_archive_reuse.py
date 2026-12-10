"""Exercise the reviewed archive folder through the production Setup path."""
import os
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import Mock, patch

from deploy.install_pl import archive_plan
from plexconfigcontrol.archive_store import ArchiveStore
from plexconfigcontrol.host_install import (
    APP, ArchiveReuseError, LocalMiddleware, _prepare, check_archive_reuse,
    destination_identity, form_settings, prepare_compose,
)
from plexconfigcontrol.plex_storage import PlexStorage
from plexconfigcontrol.storage import UnsafeDestination, reuse_destination


class ArchiveReuseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.parent = base / 'storage'
        self.folder = self.parent / 'Plex Config'
        self.logs = self.folder / 'Logs'
        self.logs.mkdir(parents=True)
        self.archive = self.folder / 'PreviousPrefix_2026.12.09_12.00.00.tar.gz'
        self.log = self.logs / 'previous.log'
        self.archive.write_bytes(b'previous archive')
        self.log.write_bytes(b'previous log')
        self.apps = base / 'apps'
        self.state = self.apps / 'app_mounts' / APP / 'state'
        self.state.mkdir(parents=True)
        self.plex = PlexStorage('host_path', str(base / 'Plex'), 'tank/plex', str(base / 'Plex'), '.')
        self.filesystem = ('tank/archive', str(self.parent))
        self.provisioned = False
        self.api = Mock(spec=LocalMiddleware)
        self.api.call.side_effect = self.call
        filesystem = patch('plexconfigcontrol.host_install._zfs', side_effect=self.zfs)
        filesystem.start()
        self.addCleanup(filesystem.stop)

    def zfs(self, api, path):
        info = api.call('filesystem.statfs', path)
        return info['source'], info['dest']

    def call(self, method, *arguments):
        if method == 'system.version':
            return 'TrueNAS-25.10.8'
        if method == 'app.query':
            return []
        if method == 'docker.config':
            return {'dataset': 'tank/ix-apps'}
        if method == 'app.ix_volume.query':
            return ([{'app_name': APP, 'name': 'pcc'}, {'app_name': APP, 'name': 'state'}]
                    if self.provisioned else [])
        if method == 'filesystem.statfs':
            source, mount = {
                self.apps: ('tank/ix-apps', self.apps),
                self.state: (f'tank/ix-apps/app_mounts/{APP}/state', self.state),
            }.get(Path(arguments[0]), self.filesystem)
            return {'fstype': 'zfs', 'source': source, 'dest': str(mount)}
        raise AssertionError(method)

    def settings(self, identity):
        values = {
            'panel': {'host_ip': '192.168.1.120', 'host_port': 8787,
                      'verifier_file': '/mnt/tank/private/panel-verifier'},
            'backup': {'archive_parent': str(self.parent), 'folder_name': self.folder.name,
                       'archive_prefix': 'PlexConfig', 'destination_identity': identity},
            'connection': {'api_user': 'pcc', 'api_key_file': '/mnt/tank/private/truenas-key',
                           'api_ca_file': '/mnt/tank/private/truenas-ca.pem'},
            'plex': {'storage_mode': 'automatic'},
        }
        return form_settings(values, panel_image='plexconfigcontrol:local',
                             worker_image='plexconfigcontrol-worker:local', sqlite_version='3.53.3')

    def test_desktop_reuses_verified_folder_and_lists_archives_with_a_previous_prefix(self):
        paths = [self.folder, self.logs, self.archive, self.log]
        before = {path: path.stat() for path in paths}
        with (patch('plexconfigcontrol.installation_storage.discover_plex_storage', return_value=self.plex),
                patch('plexconfigcontrol.host_install.APPS_MOUNT', str(self.apps)),
                patch('plexconfigcontrol.deployment._path', side_effect=PurePosixPath),
                patch('plexconfigcontrol.host_install._verify_private_file'),
                patch('plexconfigcontrol.host_install._verify_local_images'),
                patch('plexconfigcontrol.host_install.os.chown'),
                patch('plexconfigcontrol.host_install.os.fchown'),
                patch('plexconfigcontrol.host_install.os.geteuid', return_value=0),
                patch('plexconfigcontrol.host_install.subprocess.run',
                      return_value=SimpleNamespace(returncode=0))):
            plan = archive_plan(self.api, self.parent, self.folder.name, 'PlexConfig',
                                self.filesystem, reuse_existing=True)
            settings = self.settings(destination_identity(plan.existing))
            expected = _prepare(self.api, settings, managed_private=True)
            self.provisioned = True
            compose = prepare_compose(self.api, settings, expected, confirmed=True, managed_private=True)
        self.assertIn(str(self.folder), [mount['source'] for mount in compose['services']['panel']['volumes']])
        self.assertEqual([entry.name for entry in ArchiveStore(self.folder, self.state).list()], [self.archive.name])
        self.assertEqual(self.archive.read_bytes(), b'previous archive')
        self.assertEqual(self.log.read_bytes(), b'previous log')
        for path, original in before.items():
            current = path.stat()
            for attr in ('st_mode', 'st_uid', 'st_gid', 'st_mtime_ns', 'st_ctime_ns', 'st_ino'):
                self.assertEqual(getattr(current, attr), getattr(original, attr), (path, attr))

    def test_install_rejects_replaced_directory_or_unreviewed_reuse(self):
        old = reuse_destination(self.parent, folder_name=self.folder.name)
        self.folder.rename(self.parent / 'retained-original')
        self.logs.mkdir(parents=True)
        with (patch('plexconfigcontrol.installation_storage.discover_plex_storage', return_value=self.plex),
                patch('plexconfigcontrol.host_install.APPS_MOUNT', str(self.apps))):
            for identity in (destination_identity(old), None):
                with self.assertRaisesRegex(ArchiveReuseError, 'zmienił się'):
                    _prepare(self.api, self.settings(identity), managed_private=True)
        self.assertEqual((self.parent / 'retained-original' / self.archive.name).read_bytes(), b'previous archive')

    def test_reports_logs_missing_and_rejects_symlink(self):
        moved = self.folder / 'old-logs'
        self.logs.rename(moved)
        with self.assertRaisesRegex(UnsafeDestination, 'Brakuje katalogu Logs'):
            reuse_destination(self.parent, folder_name=self.folder.name)
        self.logs.symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(UnsafeDestination, 'dowiązania symbolicznego'):
            reuse_destination(self.parent, folder_name=self.folder.name)

    def test_reports_different_dataset_before_access_probe(self):
        destination = reuse_destination(self.parent, folder_name=self.folder.name)
        with (patch('plexconfigcontrol.host_install._zfs', side_effect=[self.filesystem, ('tank/elsewhere', str(self.logs))]),
                patch('plexconfigcontrol.host_install.subprocess.run') as probe):
            with self.assertRaisesRegex(ArchiveReuseError, 'wybranym datasecie ZFS'):
                check_archive_reuse(self.api, destination, self.filesystem)
        probe.assert_not_called()

    @unittest.skipUnless(os.geteuid() == 0, 'real panel UID check requires root')
    def test_actual_uid_568_read_access_is_checked_without_repairing_permissions(self):
        destination = reuse_destination(self.parent, folder_name=self.folder.name)
        self.folder.chmod(0o755)
        check_archive_reuse(self.api, destination, self.filesystem)
        self.folder.chmod(0o700)
        before = self.folder.stat()
        with self.assertRaisesRegex(ArchiveReuseError, 'UID 568'):
            check_archive_reuse(self.api, destination, self.filesystem)
        self.assertEqual(self.folder.stat().st_mode, before.st_mode)
        self.assertEqual(self.folder.stat().st_ctime_ns, before.st_ctime_ns)
