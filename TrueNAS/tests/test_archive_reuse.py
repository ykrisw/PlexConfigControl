"""Exercise the reviewed archive folder through the production Setup path."""
import json
import os
import subprocess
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


PANEL_ARCHIVE_REQUEST = """
import json
import os
import sys
from pathlib import Path
from plexconfigcontrol.web import Web

uid, gid = map(int, sys.argv[3].split(':'))
assert os.getresuid() == (uid, uid, uid)
assert os.getresgid() == (gid, gid, gid)
assert not set(os.getgroups()) - {gid}
web = Web(Path(sys.argv[1]), archive_directory=Path(sys.argv[2]), archive_logs_enabled=False)
web.account.initialize('archive-fixture-password')
token, _ = web.sessions.create()
statuses = []
response = b''.join(web({'REQUEST_METHOD': 'GET', 'PATH_INFO': '/api/archives',
                         'HTTP_COOKIE': 'pcc_session=' + token},
                        lambda status, headers: statuses.append(status)))
assert statuses == ['200 OK'], response
print(json.dumps([row['name'] for row in json.loads(response)]))
"""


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

    def prepare_reused_folder(self):
        with (patch('plexconfigcontrol.installation_storage.discover_plex_storage', return_value=self.plex),
                patch('plexconfigcontrol.host_install.APPS_MOUNT', str(self.apps)),
                patch('plexconfigcontrol.deployment._path', side_effect=PurePosixPath),
                patch('plexconfigcontrol.host_install._verify_private_file'),
                patch('plexconfigcontrol.host_install._verify_local_images')):
            plan = archive_plan(self.api, self.parent, self.folder.name, 'PlexConfig',
                                self.filesystem, reuse_existing=True)
            settings = self.settings(destination_identity(plan.existing))
            expected = _prepare(self.api, settings, managed_private=True)
            self.provisioned = True
            return prepare_compose(self.api, settings, expected, confirmed=True, managed_private=True)

    def test_desktop_reuses_verified_folder_and_lists_archives_with_a_previous_prefix(self):
        paths = [self.folder, self.logs, self.archive, self.log]
        before = {path: path.stat() for path in paths}
        with (patch('plexconfigcontrol.host_install.os.chown'),
                patch('plexconfigcontrol.host_install.os.fchown'),
                patch('plexconfigcontrol.host_install.os.geteuid', return_value=0),
                patch('plexconfigcontrol.host_install.subprocess.run',
                      return_value=SimpleNamespace(returncode=0))):
            compose = self.prepare_reused_folder()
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

    def reported_permissions(self):
        for path, owner in ((self.parent, 568), (self.folder, 0), (self.logs, 0)):
            os.chown(path, owner, 568)
            path.chmod(0o070)

    @unittest.skipUnless(os.geteuid() == 0, 'real panel credentials require root')
    def test_actual_credentials_respect_primary_group_and_owner_precedence(self):
        self.reported_permissions()
        destination = reuse_destination(self.parent, folder_name=self.folder.name)
        paths = [self.parent, self.folder, self.logs, self.archive, self.log]
        before = {path: path.stat() for path in paths}
        check_archive_reuse(self.api, destination, self.filesystem)
        for path, original in before.items():
            actual = path.stat()
            for field in ('st_uid', 'st_gid', 'st_mode', 'st_ctime_ns', 'st_mtime_ns'):
                self.assertEqual(getattr(actual, field), getattr(original, field), (path, field))

        for uid, gid, mode in ((568, 568, 0o070), (0, 569, 0o070), (0, 568, 0o040), (0, 568, 0o010)):
            with self.subTest(uid=uid, gid=gid, mode=oct(mode)):
                os.chown(self.folder, uid, gid)
                self.folder.chmod(mode)
                original = self.folder.stat()
                with self.assertRaisesRegex(ArchiveReuseError, '568:568'):
                    check_archive_reuse(self.api, destination, self.filesystem)
                self.assertEqual(self.folder.stat().st_ctime_ns, original.st_ctime_ns)

    @unittest.skipUnless(os.geteuid() == 0 and os.environ.get('PCC_PANEL_TEST_IMAGE'),
                         'requires the built panel image and privileged fixture setup')
    def test_reviewed_folder_is_listed_by_the_built_panel_under_its_compose_identity(self):
        self.reported_permissions()
        paths = [self.parent, self.folder, self.logs, self.archive, self.log]
        before = {path: path.stat() for path in paths}
        panel = self.prepare_reused_folder()['services']['panel']
        user = panel['user']
        self.assertEqual(user, '568:568')
        archives = panel['environment']['PCC_ARCHIVE_DIRECTORY']
        mounts = {entry['target']: entry for entry in panel['volumes']}
        self.assertTrue(mounts[archives]['read_only'])
        self.assertEqual(mounts[archives]['source'], str(self.folder))
        state = next(entry['target'] for entry in panel['volumes'] if entry['source'] == str(self.state))
        result = subprocess.run(
            ['docker', 'run', '--rm', '--network', 'none', '--read-only',
             '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--user', user,
             '--mount', f'type=bind,src={self.folder},dst={archives},readonly',
             '--mount', f'type=bind,src={self.state},dst={state}', '--entrypoint', 'python',
             os.environ['PCC_PANEL_TEST_IMAGE'], '-B', '-c', PANEL_ARCHIVE_REQUEST, state, archives, user],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [self.archive.name])
        self.assertEqual(self.archive.read_bytes(), b'previous archive')
        self.assertEqual(self.log.read_bytes(), b'previous log')
        for path, original in before.items():
            actual = path.stat()
            for field in ('st_uid', 'st_gid', 'st_mode', 'st_ctime_ns', 'st_mtime_ns'):
                self.assertEqual(getattr(actual, field), getattr(original, field), (path, field))
