import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from plexconfigcontrol import APP_VERSION
from plexconfigcontrol.host_install import InstallError, LocalMiddleware
from plexconfigcontrol.host_ownership import Ownership, fingerprint, maintenance_lock
from plexconfigcontrol.host_uninstall import (confirm_app_absent, identity_snapshot, remove_identity,
                                             remove_images, remove_owned_app, verify_dataset_users)
from plexconfigcontrol.locking import operation_lock
from plexconfigcontrol.image_bundle import REPOSITORIES, digest, verify_payload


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
        for stdout, expected in [('True\n', True), ('true\n', True), ('False\n', False)]:
            with self.subTest(stdout=stdout):
                runner = Mock(return_value=subprocess.CompletedProcess([], 0, stdout, ''))
                self.assertIs(LocalMiddleware(runner)._call('app.delete', ('plexconfigcontrol',), job=True),
                              expected)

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
        api.call.return_value = {'services': {}}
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
                raise subprocess.CalledProcessError(1, args)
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
                patch(module + 'docker_project', return_value=([], [], [])), \
                patch(module + 'confirm_uninstall', return_value=True), \
                patch.object(self.client, 'call', side_effect=identity_call):
            with self.assertRaisesRegex(InstallError, 'Nie usunięto datasetu'):
                remove_owned_app(api, self.client, self.journal)
            self.assertTrue(self.journal.path.exists())
            self.assertEqual(set(datasets), {prefix, dataset})
            resumed = Ownership(self.parent, 'test-nas', 'source/ix-apps')
            resumed.read()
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
