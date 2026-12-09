import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from plexconfigcontrol import APP_VERSION
from plexconfigcontrol.host_install import InstallError
from plexconfigcontrol.host_ownership import Ownership, fingerprint, maintenance_lock
from plexconfigcontrol.host_uninstall import identity_snapshot, remove_identity, remove_owned_app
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

    def test_stops_then_revokes_and_uses_nonrecursive_dataset_deletion(self):
        module = 'plexconfigcontrol.host_uninstall.'
        mount = self.parent / 'state'
        mount.mkdir()
        dataset = 'source/ix-apps/app_mounts/plexconfigcontrol/state'
        app = {'name': 'plexconfigcontrol', 'custom_app': True, 'state': 'RUNNING'}
        self.journal.record.update(app='compose-proof', datasets={dataset: '345'})
        self.journal.save()
        events = []
        initial_call = self.client.call

        def identity_call(method, *args):
            if method == 'api_key.delete':
                events.append(method)
            return initial_call(method, *args)

        api = Mock()
        api.call.return_value = {'services': {}}
        api.stop.side_effect = lambda: events.append('stop')
        api._call.side_effect = lambda method, *args, **kwargs: events.append(method)
        status = [app, app, dict(app, state='STOPPED'), None, None]
        with patch(module + 'STATE', self.parent), \
                patch(module + '_zfs', return_value=(dataset, str(mount))), \
                patch(module + 'app_status', side_effect=status), \
                patch(module + 'app_datasets', side_effect=[{dataset: '345'}] * 3 + [{}]), \
                patch(module + '_ensure_no_app_job'), patch(module + '_ensure_idle'), \
                patch(module + 'compose_identity', return_value='compose-proof'), \
                patch(module + '_details', return_value=(self.parent / 'update.json', None)), \
                patch(module + 'command', return_value=''), \
                patch(module + 'docker_project', return_value=([], [], [])), \
                patch(module + 'confirm_uninstall', return_value=True), \
                patch.object(self.client, 'call', side_effect=identity_call):
            remove_owned_app(api, self.client, self.journal)
        self.assertEqual(events, ['stop', 'api_key.delete', 'app.delete', 'pool.dataset.delete'])
        api._call.assert_any_call('app.delete', ('plexconfigcontrol', {'remove_ix_volumes': False, 'remove_images': False}), job=True)
        api._call.assert_any_call('pool.dataset.delete', (dataset, {'recursive': False, 'force': False}))
        self.assertFalse(self.journal.directory.exists())

    def test_retry_removes_only_the_verified_residual_container_without_force(self):
        module = 'plexconfigcontrol.host_uninstall.'
        self.journal.record['uninstall_services'] = ['worker']
        self.journal.save()
        api = Mock()
        orphan = 'a'*64
        inventory = [([orphan], [], []), ([orphan], [], []), ([], [], []), ([], [], [])]
        with patch(module + 'STATE', self.parent), \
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
