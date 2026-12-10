import hashlib
import importlib.util
import json
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(importlib.util.find_spec('paramiko'), 'Desktop dependency is installed in the native build jobs')
class DesktopSetupTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / 'deploy/desktop/setup_app.py'
        spec = importlib.util.spec_from_file_location('desktop_setup', path)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def make_resources(self, directory):
        payload = directory / 'payload'
        payload.mkdir()
        image = directory / self.module.IMAGE_ARCHIVE
        image.write_bytes(b'blobs')
        proof = {'images': {'sha256': hashlib.sha256(image.read_bytes()).hexdigest()}, 'installers': {}}
        for name in self.module.PAYLOAD_FILES.values():
            content = name.encode()
            (payload / name).write_bytes(content)
            proof['installers'][name] = hashlib.sha256(content).hexdigest()
        (payload / 'local-resources.json').write_text(json.dumps(proof))
        return image

    def test_relocated_macos_bundle_is_independent_of_outer_zip_directory(self):
        bundle = Path('/private/AppTranslocation/identifier/d') / 'PlexConfigControl Setup.app'
        executable = bundle / 'Contents/MacOS/PlexConfigControl Setup'
        expected = bundle / 'Contents/Resources' / self.module.IMAGE_ARCHIVE
        self.assertEqual(self.module.image_path(executable, 'darwin'), expected)
        self.assertNotEqual(executable.parents[3] / self.module.IMAGE_ARCHIVE, expected)

    def test_rsa_ssh_negotiation_keeps_sha2_and_excludes_sha1(self):
        transport = self.module.paramiko.Transport
        for algorithms in (transport._preferred_keys, transport._preferred_pubkeys):
            self.assertNotIn('ssh-rsa', algorithms)
            self.assertIn('rsa-sha2-256', algorithms)
            self.assertIn('rsa-sha2-512', algorithms)

    def test_preflight_rejects_missing_or_tampered_local_files_before_ssh(self):
        for filename in ('image', 'en', 'pl', 'manifest'):
            for missing in (True, False):
                with self.subTest(filename=filename, missing=missing), tempfile.TemporaryDirectory() as folder:
                    directory = Path(folder)
                    image = self.make_resources(directory)
                    target = {'image': image, 'manifest': directory / 'payload/local-resources.json'}
                    target.update({lang: directory / 'payload' / name
                                   for lang, name in self.module.PAYLOAD_FILES.items()})
                    if missing:
                        target[filename].unlink()
                    else:
                        target[filename].write_bytes(b'tampered')
                    events = queue.Queue()
                    installer = self.module.Installer(events, threading.Event(), set(), {})
                    with patch.object(self.module, '__file__', str(directory / 'setup_app.py')), \
                         patch.object(self.module, 'image_path', return_value=image), \
                         patch.object(installer, 'connect') as connect:
                        installer.run('192.0.2.10', 'admin', 'en', qualify_images=True)
                    connect.assert_not_called()
                    expected = 'MISSING_PAYLOAD' if missing else 'DAMAGED_PAYLOAD'
                    self.assertEqual(list(events.queue), [{'type': 'stage', 'code': 'VERIFY_PACKAGE'},
                                                          {'type': 'failure', 'error': expected}])

    def test_installation_exchange_handles_split_utf8_and_sudo_without_echoing_password(self):
        events = queue.Queue()
        credentials = {'password': 'account-secret'}
        installer = self.module.Installer(events, threading.Event(), set(), credentials)
        channel = Mock()
        prompt = self.module.PREFIX + json.dumps({
            'type': 'prompt', 'message': 'Wybór folderu kopii', 'secret': False,
            'choices': [], 'confirmation': None,
        }, ensure_ascii=False) + '\n'
        text = (self.module.PREFIX + json.dumps({'type': 'stage', 'code': 'BUILD_PANEL'}) + '\n'
                + 'PlexConfigControl gotowy. Otwórz https://192.0.2.10:8787\n').encode()
        prompt_bytes = prompt.encode()
        split = prompt_bytes.index('ó'.encode()) + 1
        request_images = (self.module.PREFIX + '{"type":"images"}\n').encode()
        channel.recv.side_effect = [b'PCC_SUDO_PASSWORD:', prompt_bytes[:split], prompt_bytes[split:],
                                    request_images, text, b'']
        channel.recv_exit_status.return_value = 0
        client = Mock()
        stdout = Mock()
        stdout.read.return_value = b'/var/tmp/pcc-gui.aabbccdd\n'
        stdout.channel.recv_exit_status.return_value = 0
        client.exec_command.return_value = (None, stdout, None)
        client.get_transport.return_value.open_session.return_value = channel
        sftp = Mock()
        client.open_sftp.return_value.__enter__ = Mock(return_value=sftp)
        client.open_sftp.return_value.__exit__ = Mock(return_value=False)
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'setup_app.py'
            image = self.make_resources(Path(folder))
            with patch.object(self.module, '__file__', str(source)), \
                 patch.object(self.module, 'image_path', return_value=image), \
                 patch.object(installer, 'connect', return_value=client), \
                 patch.object(installer, 'ask', return_value='Moje kopie') as ask:
                installer.run('192.0.2.10', 'admin', 'pl')
        self.assertEqual(ask.call_args.args[0]['message'], 'Wybór folderu kopii')
        self.assertIn('stty -echo -icanon min 1 time 0 && sudo -S', channel.exec_command.call_args.args[0])
        self.assertEqual(channel.sendall.call_args_list[0].args[0], b'account-secret\n')
        delivered = []
        while not events.empty():
            delivered.append(events.get_nowait())
        self.assertEqual(delivered[-1], {'type': 'complete', 'url': 'https://192.0.2.10:8787'})
        self.assertNotIn('account-secret', repr(delivered))
        self.assertIn(b'{"images":true}\n', [call.args[0] for call in channel.sendall.call_args_list])
        self.assertEqual(sftp.put.call_args.args[0], str(image))

    def test_uninstall_does_not_open_or_send_the_image_bundle(self):
        events = queue.Queue()
        installer = self.module.Installer(events, threading.Event(), set(), {})
        client, channel, stdout = Mock(), Mock(), Mock()
        client.get_transport.return_value.open_session.return_value = channel
        stdout.read.return_value = b'/var/tmp/pcc-gui.aabbccdd\n'
        stdout.channel.recv_exit_status.return_value = channel.recv_exit_status.return_value = 0
        client.exec_command.return_value = (None, stdout, None)
        channel.recv.side_effect = [
            (self.module.PREFIX + json.dumps(event) + '\n').encode()
            for event in (
                {'type':'prompt','input_kind':'action'},
                {'type':'stage','code':'UNINSTALL_CHECK'},
                {'type':'stage','code':'UNINSTALL_CONFIRM'},
                {'type':'prompt','input_kind':'uninstall','confirmation':'yes'},
                {'type':'stage','code':'UNINSTALL_REMOVE'},
                {'type':'stage','code':'UNINSTALL_CLEANUP'},
                {'type':'uninstalled'},
            )
        ] + [b'']
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            image = self.make_resources(directory)
            image.unlink()
            with patch.object(self.module, '__file__', str(directory/'setup_app.py')), \
                 patch.object(self.module, 'image_path', return_value=image), \
                 patch.object(installer, 'connect', return_value=client), \
                 patch.object(installer, 'ask', side_effect=['odinstaluj','yes']), \
                 patch.object(installer, 'upload') as upload, \
                 patch.object(installer, 'send_images') as send_images:
                installer.run('192.0.2.10', 'admin', 'en')
            send_images.assert_not_called()
            upload.assert_called_once()
        self.assertEqual(list(events.queue)[-1], {'type':'uninstalled'})

    def test_renamed_folder_prompt_has_a_stable_retry_key(self):
        a = {'message': 'Nazwa nowego folderu kopii [Plex Config]: ', 'choices': [], 'secret': False}
        b = {**a, 'message': 'Nazwa nowego folderu kopii [Plex Config 2]: '}
        self.assertEqual(self.module.classify_prompt(a), self.module.classify_prompt(b))

    def test_password_prompt_is_available_without_any_ssh_key(self):
        installer = self.module.Installer(queue.Queue(), threading.Event(), set(), {})
        client = Mock()
        client.connect.side_effect = [self.module.paramiko.SSHException('No authentication methods available'), None]
        with patch.object(self.module.paramiko, 'SSHClient', return_value=client), \
             patch.object(installer, 'ask', return_value='account-secret') as ask:
            self.assertIs(installer.connect('192.0.2.10', 'admin'), client)
        self.assertEqual(ask.call_args.args[0]['type'], 'ssh-password')
        self.assertEqual(client.connect.call_args.kwargs['password'], 'account-secret')

    def test_rejected_entries_show_the_specific_correction_in_both_languages(self):
        for message in ('Hasła się różnią. Wpisz je ponownie.',
                        'The passwords do not match. Enter them again.',
                        'Folder /mnt/Pool/Kopie już istnieje. Wpisz inną nazwę.'):
            self.assertEqual(self.module.prompt_feedback({'context': 'Earlier context\n' + message}), message)
        self.assertEqual(self.module.prompt_feedback({'context': 'Folder kopii: /mnt/Pool/Kopie'}), '')
