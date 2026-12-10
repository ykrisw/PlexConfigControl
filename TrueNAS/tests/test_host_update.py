import copy
import json
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import yaml
from plexconfigcontrol import app_branding
from plexconfigcontrol import host_update as update
from plexconfigcontrol.host_install import InstallError, LocalMiddleware
from plexconfigcontrol.locking import operation_lock


class HostUpdateTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.state = folder / 'state'
        self.state.mkdir()
        self.record = folder / update.RECORD
        self.stack.enter_context(patch.object(update, 'STATE', self.state))
        self.compose = {'services': {
            'panel': {'image': 'plexconfigcontrol:old', 'volumes': [{'source': '/unchanged/state'}]},
            'worker': {'image': 'plexconfigcontrol-worker:old', 'command': ['--unchanged']},
            'initialize-plex-sqlite': {'image': 'plex@sha256:fixture', 'environment': {
                'PCC_SQLITE_VERSION': '3.53.3'}},
        }}
        self.old = copy.deepcopy(self.compose)
        self.endpoint = Mock()
        self.status = 'RUNNING'
        self.jobs = []
        self.api = Mock()
        self.api.call.side_effect = self.lookup
        self.api.stop.side_effect = lambda: self.set_status('STOPPED')
        self.api.start.side_effect = lambda: self.set_status('RUNNING')
        self.api.configure.side_effect = self.configure
        mounts = {
            update.APPS_MOUNT: ('pool/ix-apps', update.APPS_MOUNT),
            str(self.state): ('pool/ix-apps/app_mounts/plexconfigcontrol/state', str(self.state)),
        }
        self.stack.enter_context(patch.object(update, '_zfs', side_effect=lambda _, path: mounts[path]))
        self.stack.enter_context(patch.object(update, '_details', return_value=(self.record, self.endpoint)))
        self.stack.enter_context(patch.object(update, 'detect_plex_runtime',
                                            return_value=('plex@sha256:fixture', '3.53.3', 'id', 'image')))
        self.stack.enter_context(patch.object(update, '_inspect_images'))
        self.images = ['sha256:' + digit * 64 for digit in ('1', '2')]
        self.running_images = self.stack.enter_context(patch.object(
            update, '_check_running_images', return_value=self.images))
        self.stack.enter_context(patch('plexconfigcontrol.APP_VERSION', '1.6.4'))
        self.stack.enter_context(patch.object(update, 'APP_VERSION', '1.6.4'))
        self.stack.enter_context(patch('plexconfigcontrol.app_branding.VERSION', '1.6.4'))
        self.prune = self.stack.enter_context(patch.object(update, 'prune_unused'))
        self.build = self.stack.enter_context(patch.object(update.subprocess, 'run'))
        self.confirm = self.stack.enter_context(patch('builtins.input', return_value='tak'))
        self.ready = self.stack.enter_context(patch.object(update, '_ready'))
        self.set_operation('IDLE')
        with sqlite3.connect(self.state / 'execution.sqlite3') as database:
            database.execute('CREATE TABLE requests (state TEXT)')

    def set_status(self, value):
        self.status = value

    def set_operation(self, phase):
        with sqlite3.connect(self.state / 'operations.sqlite3') as database:
            database.execute('CREATE TABLE IF NOT EXISTS operation (id INTEGER PRIMARY KEY, payload TEXT)')
            database.execute('INSERT OR REPLACE INTO operation VALUES (1, ?)',
                             (json.dumps({'phase': phase, 'snapshot_id': None}),))

    def lookup(self, method, *args):
        return {
            'system.version': 'TrueNAS-25.10.8',
            'docker.config': {'dataset': 'pool/ix-apps'},
            'app.query': [{'name': update.APP, 'custom_app': True, 'state': self.status}],
            'app.config': copy.deepcopy(self.compose),
            'core.get_jobs': self.jobs,
            'app.ix_volume.query': [{'app_name': update.APP, 'name': 'state'}],
        }[method]

    def configure(self, compose):
        self.assertEqual(self.status, 'STOPPED')
        self.compose = copy.deepcopy(compose)
        return {'name': update.APP, 'custom_app': True}

    def setup_metadata(self, previous_version):
        metadata = self.state.parent / 'metadata.yaml'
        metadata.write_text(yaml.safe_dump({
            'custom_app': True, 'version': previous_version, 'human_version': previous_version,
            'metadata': {'app_version': previous_version},
        }))
        versions = metadata.parent / 'versions'
        source = versions / previous_version
        (source / 'templates/rendered').mkdir(parents=True)
        (source / 'app.yaml').write_text(yaml.safe_dump({'version': previous_version}))
        self.regenerate = Mock(return_value=None)

        def active_metadata():
            return yaml.safe_load(metadata.read_text())

        def write_compose(compose):
            active = versions / active_metadata()['version']
            for path in ('user_config.yaml', 'templates/rendered/docker-compose.yaml'):
                (active / path).write_text(yaml.safe_dump(compose))

        def configure(compose):
            result = self.configure(compose)
            write_compose(compose)
            return result

        def middleware(command, **_):
            method = command[3] if command[2] == '--job' else command[2]
            if method == 'app.metadata.generate':
                result = self.regenerate()
            elif method == 'app.query':
                result = [{'name': update.APP, **active_metadata()}]
            else:
                self.assertEqual(method, 'app.config')
                result = yaml.safe_load((versions / active_metadata()['version'] / 'user_config.yaml').read_text())
            return SimpleNamespace(stdout=json.dumps(result))

        write_compose(self.old)
        self.api.configure.side_effect = configure
        self.api.brand_icon.side_effect = LocalMiddleware(middleware).brand_icon
        self.stack.enter_context(patch.object(app_branding, 'METADATA', metadata))
        return metadata, versions

    def assert_final_metadata(self, metadata, versions):
        current = yaml.safe_load(metadata.read_text())
        self.assertEqual(current['version'], '1.6.4')
        self.assertEqual(current['human_version'], '1.6.4')
        self.assertEqual(current['metadata']['app_version'], '1.6.4')
        destination = versions / '1.6.4'
        for name in ('user_config.yaml', 'templates/rendered/docker-compose.yaml'):
            self.assertEqual(yaml.safe_load((destination / name).read_text()), self.compose)
        self.assertEqual(yaml.safe_load((destination / 'app.yaml').read_text())['app_version'], '1.6.4')
        self.assertEqual(self.status, 'RUNNING')
        self.assertFalse(self.record.exists())

    def test_stable_upgrade_registers_final_metadata(self):
        metadata, versions = self.setup_metadata('1.6.3')
        update._update(self.api)
        self.assert_final_metadata(metadata, versions)

    def test_164_to_current_preview_registers_matching_metadata(self):
        self.assert_preview_upgrade('1.6.4', '1.6.7-rc.10')

    def test_167_preview3_to_167_preview10(self):
        self.assert_preview_upgrade('1.6.7-rc.3', '1.6.7-rc.10')

    def test_167_preview4_to_167_preview10(self):
        self.assert_preview_upgrade('1.6.7-rc.4', '1.6.7-rc.10')

    def test_167_preview5_to_167_preview10(self):
        self.assert_preview_upgrade('1.6.7-rc.5', '1.6.7-rc.10')

    def test_167_preview6_to_167_preview10(self):
        self.assert_preview_upgrade('1.6.7-rc.6', '1.6.7-rc.10')

    def test_167_preview7_to_167_preview10(self):
        self.assert_preview_upgrade('1.6.7-rc.7', '1.6.7-rc.10')

    def test_167_preview8_to_167_preview10(self):
        self.assert_preview_upgrade('1.6.7-rc.8', '1.6.7-rc.10')

    def test_167_preview9_to_167_preview10(self):
        self.assert_preview_upgrade('1.6.7-rc.9', '1.6.7-rc.10')

    def test_167_preview2_to_167_preview3(self):
        self.assert_preview_upgrade('1.6.7-rc.2', '1.6.7-rc.3')

    def test_166_preview1_to_167_preview3(self):
        self.assert_preview_upgrade('1.6.6-rc.1', '1.6.7-rc.3')

    def test_166_preview1_to_167_preview2(self):
        self.assert_preview_upgrade('1.6.6-rc.1', '1.6.7-rc.2')

    def test_preview1_to_preview2_registers_matching_metadata(self):
        self.assert_preview_upgrade('1.6.5-rc.1', '1.6.5-rc.2')

    def test_preview2_to_preview3_registers_matching_metadata(self):
        self.assert_preview_upgrade('1.6.5-rc.2', '1.6.5-rc.3')

    def assert_preview_upgrade(self, source, target):
        metadata, versions = self.setup_metadata(source)
        with patch('plexconfigcontrol.APP_VERSION', target), patch.object(update, 'APP_VERSION', target), \
                patch('plexconfigcontrol.app_branding.VERSION', target), \
                patch('plexconfigcontrol.host_ownership.Ownership.open', return_value=Mock(record=None)):
            update._update(self.api, managed=True)
        current = yaml.safe_load(metadata.read_text())
        self.assertEqual(current['version'], target)
        self.assertEqual(current['metadata']['app_version'], target)
        self.assertTrue((versions / target / 'user_config.yaml').is_file())
        self.prune.assert_not_called()

    def test_preview_upgrade_registers_final_metadata(self):
        metadata, versions = self.setup_metadata('1.6.4-rc.1')
        update._update(self.api)
        self.assert_final_metadata(metadata, versions)

    def test_preview_interrupted_update_recovers_and_can_be_retried(self):
        metadata, versions = self.setup_metadata('1.6.4-rc.1')
        before = metadata.read_bytes()
        candidate = copy.deepcopy(self.old)
        candidate['services']['panel']['image'] = 'plexconfigcontrol:update-fixture'
        update._write_record(self.record, self.old, candidate)
        self.api.stop()
        self.api.configure(candidate)
        with self.assertRaisesRegex(InstallError, 'przerwaną aktualizację'):
            update._update(self.api, check_only=True)
        self.assertEqual(self.compose, candidate)
        self.assertTrue(self.record.exists())

        update._update(self.api)
        self.assertEqual(self.compose, self.old)
        self.assertEqual(metadata.read_bytes(), before)
        self.assertFalse(self.record.exists())
        self.api.brand_icon.assert_not_called()

        update._update(self.api)
        self.assert_final_metadata(metadata, versions)

    def test_metadata_generation_failure_resumes_without_replacing_images(self):
        metadata, versions = self.setup_metadata('1.6.4-rc.1')
        before = metadata.read_bytes()
        self.regenerate.side_effect = [InstallError('metadata generation unavailable'), None, None]
        with self.assertRaisesRegex(InstallError, 'version metadata could not be confirmed'):
            update._update(self.api)
        saved = json.loads(self.record.read_text())
        self.assertEqual(saved, {
            'previous': self.old, 'candidate': self.compose,
            'metadata': {'version': '1.6.4', 'images': self.images},
        })
        self.assertEqual(self.record.stat().st_mode & 0o777, 0o600)
        self.assertEqual(metadata.read_bytes(), before)
        self.prune.assert_called_once_with(update.compose_images(self.old))

        with self.assertRaisesRegex(InstallError, 'przerwaną aktualizację'):
            update._update(self.api, check_only=True)
        update._update(self.api)
        self.assert_final_metadata(metadata, versions)
        self.assertEqual(self.compose, saved['candidate'])
        self.build.assert_called_once()
        self.api.stop.assert_called_once()
        self.api.start.assert_called_once()
        self.api.configure.assert_called_once()
        self.assertEqual(self.prune.call_args.args, (update.compose_images(saved['candidate']),))

    def test_interruption_after_metadata_confirmation_leaves_retryable_record(self):
        metadata, versions = self.setup_metadata('1.6.3')
        self.regenerate.return_value = None
        with patch.object(update, '_clear_record', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            update._update(self.api)
        self.assertTrue(self.record.exists())
        self.assertEqual(yaml.safe_load(metadata.read_text())['version'], '1.6.4')

        update._update(self.api)
        self.assert_final_metadata(metadata, versions)
        self.build.assert_called_once()
        self.api.configure.assert_called_once()

    def test_metadata_resume_rejects_changes_without_clearing_record(self):
        self.setup_metadata('1.6.3')
        self.regenerate.side_effect = InstallError('metadata generation unavailable')
        with self.assertRaises(InstallError):
            update._update(self.api)
        original = self.record.read_bytes()
        for config, images, version, status in (
            (self.old, self.images, '1.6.4', 'RUNNING'),
            (self.compose, ['sha256:' + '3' * 64, self.images[1]], '1.6.4', 'RUNNING'),
            (self.compose, self.images, '1.6.5', 'RUNNING'),
            (self.compose, self.images, '1.6.4', 'STOPPED'),
        ):
            with self.subTest(images=images, version=version, status=status):
                self.running_images.return_value = images
                self.status = status
                with patch.object(update, 'APP_VERSION', version), patch.object(self, 'compose', config):
                    with self.assertRaises(InstallError):
                        update._update(self.api)
                self.assertEqual(self.record.read_bytes(), original)
        self.api.brand_icon.assert_called_once()
        self.build.assert_called_once()
        self.api.configure.assert_called_once()

    def test_update_changes_only_images_and_clears_recovery_record(self):
        update._update(self.api)
        self.assertEqual(self.status, 'RUNNING')
        self.assertFalse(self.record.exists())
        for service in update.REPOSITORIES:
            self.assertIn(':update-', self.compose['services'][service]['image'])
            self.compose['services'][service]['image'] = self.old['services'][service]['image']
        self.assertEqual(self.compose, self.old)

    def test_failed_new_start_restores_original_configuration(self):
        self.ready.side_effect = [None, InstallError('unhealthy'), None]
        with self.assertRaisesRegex(InstallError, 'Poprzednia wersja działa'):
            update._update(self.api)
        self.assertEqual(self.compose, self.old)
        self.assertEqual(self.status, 'RUNNING')
        self.assertFalse(self.record.exists())

    def test_failed_rollback_retains_record_for_next_run(self):
        self.ready.side_effect = [None, InstallError('unhealthy'), InstallError('unhealthy')]
        with self.assertRaisesRegex(InstallError, 'Uruchom ponownie ten sam kreator'):
            update._update(self.api)
        self.assertEqual(json.loads(self.record.read_text())['previous'], self.old)
        self.assertEqual(self.record.stat().st_mode & 0o777, 0o600)

    def test_interrupted_update_reopens_previous_version(self):
        candidate = copy.deepcopy(self.old)
        candidate['services']['panel']['image'] = 'plexconfigcontrol:update-fixture'
        update._write_record(self.record, self.old, candidate)
        self.compose = candidate
        self.status = 'STOPPED'
        update._update(self.api)
        self.assertEqual(self.compose, self.old)
        self.assertEqual(self.status, 'RUNNING')
        self.assertFalse(self.record.exists())

    def test_operation_in_progress_blocks_update(self):
        with operation_lock(self.state), self.assertRaises(update.OperationBusy):
            update._update(self.api)
        self.api.stop.assert_not_called()
        self.api.configure.assert_not_called()

    def test_recovery_required_blocks_update(self):
        self.set_operation('RECOVERY_REQUIRED')
        with self.assertRaisesRegex(InstallError, 'odzyskiwanie'):
            update._update(self.api)
        self.api.stop.assert_not_called()
        self.api.configure.assert_not_called()

    def test_true_nas_job_for_this_app_blocks_update(self):
        self.jobs = [{'arguments': [update.APP]}]
        with self.assertRaisesRegex(InstallError, 'nadal wykonuje zadanie'):
            update._update(self.api)
        self.api.stop.assert_not_called()
        self.api.configure.assert_not_called()

    def test_check_only_does_not_build_stop_or_change_configuration(self):
        with patch('builtins.input') as prompt:
            update._update(self.api, check_only=True)
        prompt.assert_not_called()
        update.subprocess.run.assert_not_called()
        self.api.stop.assert_not_called()
        self.api.start.assert_not_called()
        self.api.configure.assert_not_called()
        self.assertFalse(self.record.exists())

    def test_stopped_app_can_be_updated_without_remote_api_readiness(self):
        self.status='STOPPED'
        update._update(self.api)
        self.assertEqual(self.status,'RUNNING')
        self.assertNotEqual(self.compose['services']['worker']['image'],self.old['services']['worker']['image'])
        self.assertFalse(self.record.exists())

    def test_old_unhealthy_panel_does_not_prevent_a_verified_new_start(self):
        self.ready.side_effect=[InstallError('old API TLS is unavailable'),None,None]
        update._update(self.api)
        self.assertEqual(self.status,'RUNNING')
        self.assertFalse(self.record.exists())

    def test_trust_only_stop_preserves_recovery_records(self):
        self.set_operation('RECOVERY_REQUIRED')
        before=(self.state/'operations.sqlite3').read_bytes()
        update._stop(self.api,self.compose,trust_only=True)
        self.assertEqual(self.status,'STOPPED')
        self.assertEqual((self.state/'operations.sqlite3').read_bytes(),before)

    def test_trust_only_stop_cannot_interrupt_an_owned_operation(self):
        with operation_lock(self.state), self.assertRaises(Exception):
            update._stop(self.api,self.compose,trust_only=True)
        self.api.stop.assert_not_called()
