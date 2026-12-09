import io
import json
import unittest
from unittest.mock import patch

from plexconfigcontrol import setup_protocol as protocol


class SetupProtocolTests(unittest.TestCase):
    def test_dataset_context_does_not_turn_password_prompt_into_a_choice(self):
        with patch.object(protocol, '_context', ['  1. Pool/Data (/mnt/Pool/Data)']), \
             patch.object(protocol, 'emit') as emit, \
             patch.object(protocol.sys, 'stdin', io.StringIO('{"answer":"my secret"}\n')):
            self.assertEqual(protocol._ask('Nowe hasło do panelu PlexConfigControl: ', secret=True), 'my secret')
        event = emit.call_args.kwargs
        self.assertEqual(event['choices'], [])
        self.assertTrue(event['secret'])
        self.assertNotIn('my secret', repr(event))

    def test_password_pair_returns_only_matched_value_to_host(self):
        with patch.object(protocol, 'emit') as emit, \
             patch.object(protocol.sys, 'stdin', io.StringIO('{"answer":"matched"}\n')):
            self.assertEqual(protocol.panel_password(), 'matched')
        self.assertEqual(emit.call_args.kwargs['input_kind'], 'password-pair')
        self.assertTrue(emit.call_args.kwargs['secret'])
        self.assertNotIn('matched', repr(emit.call_args))

    def test_confirmation_token_is_sent_as_metadata(self):
        with patch.object(protocol, 'emit') as emit, \
             patch.object(protocol.sys, 'stdin', io.StringIO('{"answer":"od nowa"}\n')):
            self.assertEqual(protocol._ask('Wpisz od nowa, aby utworzyć konto techniczne: '), 'od nowa')
        self.assertEqual(emit.call_args.kwargs['confirmation'], 'od nowa')

    def test_replies_reject_embedded_newlines(self):
        with patch.object(protocol, 'emit'), \
             patch.object(protocol.sys, 'stdin', io.StringIO(json.dumps({'answer': 'one\ntwo'}) + '\n')):
            with self.assertRaises(ValueError):
                protocol._ask('Name: ')

    def test_desktop_proceeds_to_image_check_after_a_valid_repeated_password(self):
        from pathlib import Path
        from types import SimpleNamespace
        from deploy import install_pl
        from plexconfigcontrol import image_bundle

        class ImagesRequested(Exception):
            pass

        args = SimpleNamespace(krok='instaluj', desktop=True, gui=True, ownership=object())
        with patch.object(install_pl, 'preflight', return_value=({}, '')), \
             patch.object(install_pl, 'previous_preparation', return_value=([], [])), \
             patch.object(install_pl, 'require_fresh_app'), \
             patch.object(install_pl, 'check_previous_preparation'), \
             patch.object(install_pl, 'password_verifier', return_value='verified') as verifier, \
             patch.object(protocol.sys, 'stdin', io.StringIO(
                 '\n'.join(json.dumps({'answer': value}) for value in ('', 'first', 'wrong', 'valid', 'valid'))
             )), patch.object(protocol, 'emit') as emit, \
             patch.object(install_pl.getpass, 'getpass', side_effect=lambda text: protocol._ask(text, secret=True)), \
             patch('builtins.input', side_effect=AssertionError('Unexpected extra confirmation')), \
             patch.object(image_bundle, 'verify_delivery', side_effect=ImagesRequested) as delivery:
            with self.assertRaises(ImagesRequested):
                install_pl.settings(None, args, Path('/nonexistent/pcc-verifier-fixture'))
        self.assertEqual(emit.call_count, 5)
        self.assertTrue(all(call.kwargs['secret'] for call in emit.call_args_list))
        verifier.assert_called_once_with('valid')
        delivery.assert_called_once()

    def test_cli_and_legacy_replacement_still_require_confirmation(self):
        from pathlib import Path
        from types import SimpleNamespace
        from deploy import install_pl

        for gui, replacing in ((False, False), (True, True)):
            with self.subTest(gui=gui, replacing=replacing):
                args = SimpleNamespace(krok='instaluj', desktop=gui, gui=gui, ownership=None)
                with patch.object(install_pl, 'preflight', return_value=({}, '')), \
                     patch.object(install_pl, 'previous_preparation', return_value=(['file'] if replacing else [], [])), \
                     patch.object(install_pl, 'verified_preparation'), \
                     patch.object(install_pl, 'ask_password_verifier', return_value='verified'), \
                     patch('builtins.input', return_value='no') as confirm, \
                     patch.object(install_pl, 'reset_previous_preparation') as reset:
                    with self.assertRaisesRegex(ValueError, 'anulowane'):
                        install_pl.settings(None, args, Path('/nonexistent/pcc-verifier-fixture'))
                confirm.assert_called_once()
                reset.assert_not_called()

    def test_desktop_complete_uninstall_requires_an_explicit_yes(self):
        for answer, expected in (('yes', True), ('', False), ('no', False)):
            with self.subTest(answer=answer), patch.object(protocol, '_enabled', True), \
                 patch.object(protocol, 'emit') as emit, \
                 patch.object(protocol.sys, 'stdin', io.StringIO(json.dumps({'answer': answer}))):
                self.assertEqual(protocol.confirm_uninstall('fixture'), expected)
                self.assertEqual(emit.call_args.kwargs['input_kind'], 'uninstall')
                self.assertEqual(emit.call_args.kwargs['confirmation'], 'yes')
