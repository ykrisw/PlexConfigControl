from contextlib import closing
import gc
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from plexconfigcontrol import APP_VERSION
from plexconfigcontrol.host_install import InstallError, LocalMiddleware
from plexconfigcontrol.host_ownership import Ownership, fingerprint, maintenance_lock
from plexconfigcontrol.host_uninstall import (confirm_app_absent, identity_snapshot, remove_identity,
                                             operation_state, remove_images, remove_owned_app,
                                             verify_dataset_users, verify_mounts)
from plexconfigcontrol.host_uninstall_snapshots import obsolete_snapshots, remove_obsolete_snapshot
from plexconfigcontrol.host_update import _ensure_idle
from plexconfigcontrol.locking import operation_lock
from plexconfigcontrol.image_bundle import REPOSITORIES, digest, verify_payload


def write_operation_databases(state, *, phase='IDLE', outstanding=None, proof=None):
    with closing(sqlite3.connect(state / 'operations.sqlite3')) as db, db:
        db.execute('CREATE TABLE operation (id, payload)')
        db.execute('INSERT INTO operation VALUES (1, ?)', (json.dumps({'phase': phase, 'snapshot_id': outstanding}),))
        db.execute('CREATE TABLE snapshot_creation (id, snapshot, txg)')
        if proof:
            db.execute('INSERT INTO snapshot_creation VALUES (1, ?, ?)', proof)
    with closing(sqlite3.connect(state / 'execution.sqlite3')) as db, db:
        db.execute('CREATE TABLE requests (state)')


def open_state_files(state):
    paths = []
    for descriptor in Path('/proc/self/fd').iterdir():
        try:
            path = Path(os.readlink(descriptor))
        except FileNotFoundError:
            continue
        if path.is_absolute() and path.is_relative_to(state):
            paths.append(path)
    return paths


class OwnedRows:
    def __init__(self):
        self.rows = {
            'group': dict(id=145, name='pcc-group', gid=3000, builtin=False, smb=False, local=True,
                          sudo_commands=[], sudo_commands_nopasswd=[], users=[105]),
            'user': dict(id=105, username='plexconfigcontrol', uid=3001, full_name='unique owner',
                         group={'id': 145}, groups=[], password_disabled=True, shell='/usr/sbin/nologin',
                         home='/var/empty', builtin=False, smb=False, local=True, locked=False,
                         sshpubkey=None, sudo_commands=[], sudo_commands_nopasswd=[]),
            'privilege': dict(id=34, name='pcc-privilege', builtin_name=None, roles=['APPS_READ'],
                              web_shell=False, local_groups=[{'gid': 3000}], ds_groups=[]),
            'api_key': dict(id=34, name='pcc-key', user_identifier=105, username='plexconfigcontrol',
                            created_at='2026-12-06T00:00:00Z', local=True),
        }
        self.deleted = []
        self.fail_after = None

    def call(self, method, filters=None, options=None):
        kind, action = method.split('.')
        row = self.rows.get(kind)
        if action == 'query':
            if not row or filters and row.get(filters[0][0]) != filters[0][-1]:
                return []
            return [{'id': row['id']}] if options else [row]
        if action == 'delete':
            self.deleted.append(kind)
            del self.rows[kind]
            if kind == 'user':
                self.rows['group']['users'] = []
            if kind == self.fail_after:
                raise ConnectionError('lost response')
            return True
        raise AssertionError(method)


class UninstallMiddlewareTests(unittest.TestCase):
    def test_midclt_boolean_results(self):
        for method in ('app.stop', 'app.delete'):
            for stdout, expected in [('True\n', True), ('true\n', True), ('False\n', False)]:
                with self.subTest(method=method, stdout=stdout):
                    runner = Mock(return_value=subprocess.CompletedProcess([], 0, stdout, ''))
                    self.assertIs(LocalMiddleware(runner)._call(method, ('plexconfigcontrol',), job=True),
                                  expected)

    def test_midclt_failure_reports_status_without_dumping_response(self):
        runner = Mock(side_effect=subprocess.CalledProcessError(3, ['midclt'], stderr='sample secret'))
        with self.assertRaisesRegex(InstallError, r'app.delete \(midclt exit 3\)\.$') as error:
            LocalMiddleware(runner)._call('app.delete', ('plexconfigcontrol',), job=True)
        self.assertNotIn('sample secret', str(error.exception))

    def test_idle_check_closes_both_sqlite_files_without_garbage_collection(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory).resolve()
            write_operation_databases(state)
            previous = gc.isenabled()
            gc.disable()
            self.addCleanup(gc.enable if previous else gc.disable)
            with patch('plexconfigcontrol.host_update.STATE', state):
                _ensure_idle()
            self.assertEqual(open_state_files(state), [])

    def test_recovery_state_blocks_uninstall(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory).resolve()
            write_operation_databases(state, phase='RECOVERY_REQUIRED', outstanding='tank/plex@pcc')
            with patch('plexconfigcontrol.host_update.STATE', state):
                with self.assertRaisesRegex(InstallError, 'odzyskiwanie'):
                    _ensure_idle()

    def test_obsolete_snapshot_requires_exact_id_and_txg_and_preserves_other_snapshots(self):
        name = 'tank/plex@pcc-backup-' + 'a' * 32
        owned = {'id': name, 'createtxg': '123'}
        user = {'id': 'tank/plex@pcc-user-managed', 'createtxg': '456'}
        client = Mock()
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory).resolve()
            write_operation_databases(state, proof=(name, '123'))
            client.call.return_value = [owned, user]
            self.assertEqual(obsolete_snapshots(Mock(), client, state, 'tank/plex'), {name: '123'})
            client.call.return_value = [dict(owned, createtxg='124'), user]
            with self.assertRaisesRegex(InstallError, 'weryfikacji administratora'):
                obsolete_snapshots(Mock(), client, state, 'tank/plex')
            client.reset_mock()
            client.call.side_effect = [[owned], True, [], []]
            remove_obsolete_snapshot(client, name, '123')
            remove_obsolete_snapshot(client, name, '123')
            deletes = [call.args for call in client.call.call_args_list if call.args[0].endswith('.delete')]
            self.assertEqual(deletes, [('pool.snapshot.delete', name, {'defer': False, 'recursive': False})])

    def test_mount_inventory_rejects_nested_or_reused_pcc_mounts(self):
        name = 'tank/ix-apps/app_mounts/plexconfigcontrol'
        root = '/mnt/.ix-apps/app_mounts/plexconfigcontrol'
        mount = f'23 20 0:25 / {root}/state rw - zfs {name}/state rw'
        with patch.object(Path, 'read_text', return_value=mount):
            verify_mounts({name + '/state': '123'})
        for extra in (f'24 23 0:26 / {root}/state/foreign rw - tmpfs tmpfs rw',
                      f'24 23 0:25 / /mnt/foreign rw - zfs {name}/state rw'):
            with patch.object(Path, 'read_text', return_value=mount + '\n' + extra):
                with self.assertRaisesRegex(InstallError, 'podmontowań'):
                    verify_mounts({name + '/state': '123'})

    def test_legacy_unmounted_state_mounts_only_the_recorded_guid_and_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'pcc'
            state = root / 'state'
            name = 'tank/ix-apps/app_mounts/plexconfigcontrol/state'
            journal = Mock(dataset='tank/ix-apps', record={})
            with patch('plexconfigcontrol.host_uninstall.STATE', root), \
                    patch('plexconfigcontrol.host_uninstall._zfs', return_value=(name, str(state))), \
                    patch('plexconfigcontrol.host_uninstall.command') as command:
                command.return_value = f'456\t{state}\tno'
                with self.assertRaisesRegex(InstallError, 'punktu montowania'):
                    operation_state(Mock(), journal, {name: '123'})
                command.assert_called_once_with('zfs', 'list', '-Hp', '-o', 'guid,mountpoint,mounted', name)
                command.side_effect = [f'123\t{state}\tno', None]
                with patch('plexconfigcontrol.host_uninstall.zfs_change',
                           side_effect=lambda *_: state.mkdir(parents=True)) as change:
                    self.assertEqual(operation_state(Mock(), journal, {name: '123'}), state)
                    change.assert_called_once_with('mount', name)

    def test_absence_requires_empty_inventory_no_active_job_and_no_app_config(self):
        api = Mock()
        api.call.side_effect = lambda method, *args: jobs if method == 'core.get_jobs' else inventory
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'plexconfigcontrol'
            with patch('plexconfigcontrol.host_uninstall.APP_CONFIG', config):
                jobs, inventory = [], None
                with self.assertRaisesRegex(InstallError, 'inventory'):
                    confirm_app_absent(api)
                jobs, inventory = [{'arguments': ['plexconfigcontrol']}], []
                with self.assertRaisesRegex(InstallError, 'nadal wykonuje'):
                    confirm_app_absent(api)
                jobs = []
                config.mkdir()
                with self.assertRaisesRegex(InstallError, 'Pozostała konfiguracja'):
                    confirm_app_absent(api)
                config.rmdir()
                confirm_app_absent(api)

    def test_image_removal_uses_only_recorded_tag_and_preserves_foreign_use(self):
        module = 'plexconfigcontrol.host_uninstall.'
        tag = 'plexconfigcontrol:pcc-' + '1' * 32
        identity = 'sha256:' + '2' * 64
        owned = {'Id': identity, 'RepoTags': [tag]}
        record = {'images': {tag: identity}}
        for image, users in [(dict(owned, RepoTags=[tag, 'foreign:v1']), ''),
                             (dict(owned, RepoDigests=['foreign@' + identity]), ''),
                             (dict(owned, Id='sha256:' + '3' * 64), ''),
                             (owned, 'foreign-container')]:
            with self.subTest(image=image, users=users), \
                    patch(module + 'inspect', return_value=image), \
                    patch(module + 'docker', return_value=users) as docker_call:
                with self.assertRaisesRegex(InstallError, 'shared or has changed'):
                    remove_images(record)
                self.assertNotIn('rm', [arg for call in docker_call.call_args_list for arg in call.args])
        with patch(module + 'inspect', side_effect=[owned, None]), \
                patch(module + 'docker', return_value='') as docker_call:
            remove_images(record)
        self.assertEqual(docker_call.call_args.args, ('image', 'rm', '--no-prune', tag))

    def test_stopped_foreign_container_using_pcc_dataset_blocks_removal(self):
        module = 'plexconfigcontrol.host_uninstall.'
        row = {'Id': 'foreign', 'Mounts': [{'Source': '/mnt/.ix-apps/app_mounts/plexconfigcontrol/pcc'}]}
        with patch(module + 'docker', side_effect=['owned\nforeign\n', json.dumps([row])]) as docker_call:
            with self.assertRaisesRegex(InstallError, 'Inny kontener'):
                verify_dataset_users(['owned'])
        docker_call.assert_any_call('inspect', '--type', 'container', 'foreign')


@unittest.skipUnless(os.geteuid() == 0, 'root permissions are used by the host journal')
class OwnershipTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name)
        self.client = OwnedRows()
        self.journal = Ownership(self.parent, 'test-nas', 'source/ix-apps')
        self.journal.begin()
        self.journal.record['identities'] = {key: fingerprint(key, row) for key, row in self.client.rows.items()}
        self.journal.save()

    def test_resume_after_delete_committed_but_response_lost(self):
        self.client.fail_after = 'api_key'
        with self.assertRaises(ConnectionError):
            remove_identity(self.client, self.journal, 'api_key')
        resumed = Ownership(self.parent, 'test-nas', 'source/ix-apps')
        resumed.read()
        for kind in ('api_key', 'privilege', 'user', 'group'):
            remove_identity(self.client, resumed, kind)
        self.assertEqual(self.client.deleted, ['api_key', 'privilege', 'user', 'group'])
        resumed.finish()
        self.assertFalse(resumed.directory.exists())

    def test_same_name_and_reused_id_does_not_authorize_delete(self):
        self.client.rows['api_key']['created_at'] = '2026-12-06T09:00:00Z'
        with self.assertRaisesRegex(InstallError, 'Identity changed'):
            remove_identity(self.client, self.journal, 'api_key')
        self.assertEqual(self.client.deleted, [])

    def test_additional_group_member_blocks_every_delete(self):
        self.client.rows['group']['users'].append(313)
        with self.assertRaisesRegex(InstallError, 'other members'):
            identity_snapshot(self.client, self.journal.record)
        self.assertEqual(self.client.deleted, [])

    def test_journal_rejects_other_host_and_exposed_permissions(self):
        with self.assertRaisesRegex(InstallError, 'different NAS'):
            Ownership(self.parent, 'other-nas', 'source/ix-apps').read()
        self.journal.path.chmod(0o644)
        with self.assertRaisesRegex(InstallError, 'ownership file'):
            self.journal.read()

    def test_final_cleanup_preserves_journal_when_unknown_file_remains(self):
        unknown = self.journal.directory / 'not-a-PCC-file'
        unknown.write_text('keep')
        with self.assertRaisesRegex(InstallError, 'unverified file'):
            self.journal.finish()
        self.assertTrue(self.journal.path.exists())
        self.assertEqual(unknown.read_text(), 'keep')
        unknown.unlink()
        temporary = self.journal.directory / '.write-abcd_123'
        temporary.touch(mode=0o600)
        self.journal.finish()
        self.assertFalse(self.journal.directory.exists())

    def test_maintenance_lock_excludes_other_caller(self):
        with patch('plexconfigcontrol.host_ownership.LOCK', self.parent / 'lock'):
            with maintenance_lock():
                with self.assertRaisesRegex(InstallError, 'maintenance operation'):
                    with maintenance_lock():
                        self.fail('lock acquired twice')

    def test_finish_when_app_was_already_removed(self):
        api = Mock()
        api.call.return_value = []
        with patch('plexconfigcontrol.host_uninstall.app_datasets', return_value={}), \
                patch('plexconfigcontrol.host_uninstall.docker_project', return_value=([], [], [])), \
                patch('plexconfigcontrol.host_uninstall.confirm_uninstall', return_value=True):
            remove_owned_app(api, self.client, self.journal)
        api._call.assert_not_called()
        self.assertFalse(self.journal.directory.exists())
        self.assertFalse(self.client.rows)

    def test_lost_app_delete_response_and_resume_after_partial_dataset_removal(self):
        module = 'plexconfigcontrol.host_uninstall.'
        root = self.parent / 'app-mount'
        mount = root / 'state'
        mount.mkdir(parents=True)
        prefix = 'source/ix-apps/app_mounts/plexconfigcontrol'
        dataset, private = prefix + '/state', prefix + '/pcc'
        datasets = {prefix: '344', dataset: '345', private: '346'}
        app = {'name': 'plexconfigcontrol', 'custom_app': True, 'state': 'RUNNING'}
        self.journal.record.update(app='compose-proof', datasets=datasets.copy())
        self.journal.save()
        events = []
        initial_call = self.client.call

        def identity_call(method, *args):
            if method == 'api_key.delete':
                events.append(method)
            return initial_call(method, *args)

        api = Mock()
        api.call.return_value = {'services': {'worker': {'command': ['--dataset', 'tank/plex']}}}
        current_app = app
        fail_state_removal = True

        def stop():
            nonlocal current_app
            events.append('stop')
            current_app = dict(app, state='STOPPED')

        def delete(method, *args, **kwargs):
            nonlocal current_app
            events.append(method)
            current_app = None
            raise InstallError('TrueNAS did not confirm app.delete')

        def zfs(*args):
            if args[:2] == ('zfs', 'list'):
                return ''
            self.assertEqual(args[:2], ('zfs', 'destroy'))
            name, = args[2:]
            if mount.exists():
                with operation_lock(mount):
                    pass  # The uninstaller must release open ZFS state handles first.
            if name == dataset and fail_state_removal:
                raise subprocess.CalledProcessError(1, args, stderr='cannot unmount: pool or dataset is busy\n')
            events.append(name)
            del datasets[name]
            if name == dataset:
                (mount / 'operation.lock').unlink()
                mount.rmdir()

        api.stop.side_effect = stop
        api._call.side_effect = delete
        with patch(module + 'STATE', root), \
                patch(module + 'APP_CONFIG', self.parent / 'app-config'), \
                patch(module + '_zfs', return_value=(dataset, str(mount))), \
                patch(module + 'app_status', side_effect=lambda api: current_app), \
                patch(module + 'app_datasets', side_effect=lambda *args: datasets.copy()), \
                patch(module + '_ensure_no_app_job'), patch(module + '_ensure_idle'), \
                patch(module + 'compose_identity', return_value='compose-proof'), \
                patch(module + '_details', return_value=(self.parent / 'update.json', None)), \
                patch(module + 'command', side_effect=zfs), \
                patch(module + 'verify_dataset_users'), \
                patch(module + 'obsolete_snapshots', return_value={}), \
                patch(module + 'docker_project', return_value=([], [], [])), \
                patch(module + 'confirm_uninstall', return_value=True), \
                patch.object(self.client, 'call', side_effect=identity_call):
            with self.assertRaisesRegex(InstallError, 'pool or dataset is busy'):
                remove_owned_app(api, self.client, self.journal)
            self.assertTrue(self.journal.path.exists())
            self.assertEqual(set(datasets), {prefix, dataset})
            resumed = Ownership(self.parent, 'test-nas', 'source/ix-apps')
            resumed.read()
            self.assertIn('pool or dataset is busy', resumed.record['uninstall_error'])
            fail_state_removal = False
            remove_owned_app(api, self.client, resumed)
        self.assertEqual(events, ['stop', 'api_key.delete', 'app.delete', private, dataset, prefix])
        api._call.assert_called_once_with('app.delete', ('plexconfigcontrol', {'remove_ix_volumes': False, 'remove_images': False}), job=True)
        self.assertFalse(self.journal.directory.exists())

    def test_retry_removes_only_the_verified_residual_container_without_force(self):
        module = 'plexconfigcontrol.host_uninstall.'
        self.journal.record['uninstall_services'] = ['worker']
        self.journal.save()
        api = Mock()
        orphan = 'a'*64
        inventory = [([orphan], [], []), ([orphan], [], []), ([], [], []), ([], [], [])]
        with patch(module + 'STATE', self.parent / 'app-mount'), \
                patch(module + 'app_status', return_value=None), \
                patch(module + 'app_datasets', return_value={}), \
                patch(module + '_ensure_no_app_job'), \
                patch(module + 'docker_project', side_effect=inventory) as project, \
                patch(module + 'docker') as docker_call, \
                patch(module + 'confirm_uninstall', return_value=True):
            remove_owned_app(api, self.client, self.journal)
        docker_call.assert_called_once_with('container', 'rm', orphan)
        self.assertEqual(project.call_args.args[0]['services'], {'worker': None})
        api._call.assert_not_called()
        self.assertFalse(self.journal.directory.exists())

    def test_dataset_snapshot_prevents_any_removal(self):
        dataset = 'source/ix-apps/app_mounts/plexconfigcontrol/state'
        self.journal.record['datasets'] = {dataset: '345'}
        api = Mock()
        api.call.return_value = []
        with patch('plexconfigcontrol.host_uninstall.app_datasets', return_value={dataset: '345'}), \
                patch('plexconfigcontrol.host_uninstall.docker_project', return_value=([], [], [])), \
                patch('plexconfigcontrol.host_uninstall.command', return_value=dataset + '@user'):
            with self.assertRaisesRegex(InstallError, 'contain snapshots'):
                remove_owned_app(api, self.client, self.journal)
        api._call.assert_not_called()
        self.assertEqual(self.client.deleted, [])


class ImageBundleTests(unittest.TestCase):
    def make_archive(self, path, *, architecture='amd64'):
        commit = 'a' * 40
        entries, images = [], {}
        with tarfile.open(path, 'w:gz') as tar:
            def write(name, data):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            for repo in REPOSITORIES:
                tag = f'{repo}:bundle-{commit}'
                config = json.dumps({'architecture': architecture, 'os': 'linux', 'config': {'Labels': {
                    'org.opencontainers.image.revision': commit, 'org.opencontainers.image.version': APP_VERSION,
                }}, 'fixture': repo}).encode()
                write(repo + '.json', config)
                images[tag] = 'sha256:' + hashlib.sha256(config).hexdigest()
                entries.append({'RepoTags': [tag], 'Config': repo + '.json'})
            write('manifest.json', json.dumps(entries).encode())
        return {'commit': commit, 'images': images, 'sha256': digest(path)}

    def test_rejects_wrong_archive_sha_image_id_and_architecture(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'images.tar.gz'
            record = self.make_archive(archive)
            verify_payload(archive, record)
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                verify_payload(archive, dict(record, sha256='b' * 64))
            wrong_ids = dict.fromkeys(record['images'], 'sha256:' + 'b' * 64)
            with self.assertRaisesRegex(ValueError, 'image IDs'):
                verify_payload(archive, dict(record, images=wrong_ids))
            with self.assertRaisesRegex(ValueError, 'architecture'):
                verify_payload(archive, self.make_archive(archive, architecture='arm64'))
