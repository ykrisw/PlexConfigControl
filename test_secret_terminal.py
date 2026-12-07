"""Exercise terminal echo and restoration without a NAS or real credentials."""
from contextlib import contextmanager
import os
from pathlib import Path
import pty
import select
import signal
import subprocess
import sys
import termios
import time
import unittest


SCRIPT = Path(__file__).with_name('pcc-qnap-snapshot47.py')
CHILD = r'''
import errno, fcntl, os, runpy, sys, termios
mode = sys.argv[2]
if mode != 'no-tty':
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
script = runpy.run_path(sys.argv[1])
if mode in ('fallback', 'ignore-echo'):
    real_set = termios.tcsetattr
    def set_terminal(fd, when, attrs):
        if not attrs[3] & termios.ECHO:
            if mode == 'fallback' and fd == 0:
                raise termios.error(errno.EINVAL, 'synthetic failure')
            if mode == 'ignore-echo':
                return
        real_set(fd, when, attrs)
    termios.tcsetattr = set_terminal
if mode == 'read-error':
    def failed_read(fd, size):
        raise OSError(errno.EIO, 'synthetic failure')
    os.read = failed_read

try:
    if mode == 'diagnostic':
        sys.argv = [sys.argv[1], '--check-terminal']
        script['main']()
        sys.exit(0)
    first = script['read_secret']('Password: ')
    if mode in ('success', 'fallback'):
        second = script['read_secret']('TOTP: ')
        assert first == 'fixture-only-pass' and second == '173254'
    else:
        raise AssertionError('unexpected acceptance')
except script['Stop'] as error:
    print(error)
    sys.exit(3)
'''


class SecretTerminalTests(unittest.TestCase):
    @contextmanager
    def terminal(self, mode):
        master, slave = pty.openpty()
        before = termios.tcgetattr(slave)
        process = subprocess.Popen([sys.executable, '-I', '-B', '-c', CHILD, str(SCRIPT), mode],
                                   stdin=slave, stdout=slave, stderr=slave,
                                   start_new_session=True)
        try:
            yield master, slave, before, process
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            os.close(slave)
            os.close(master)

    def receive(self, master, expected=None, timeout=3):
        deadline = time.monotonic() + timeout
        data = b''
        while time.monotonic() < deadline and (expected is None or expected not in data):
            delay = max(0, deadline - time.monotonic()) if expected else 0
            if not select.select([master], [], [], delay)[0]:
                break
            data += os.read(master, 4096)
        if expected is not None:
            self.assertIn(expected, data)
        return data

    def test_password_and_totp_do_not_echo_and_terminal_is_restored(self):
        for mode in ('success', 'fallback'):
            with self.subTest(mode=mode), self.terminal(mode) as (master, slave, before, process):
                output = self.receive(master, b'Password: ')
                self.assertFalse(termios.tcgetattr(slave)[3] & (termios.ECHO | termios.ECHONL))
                os.write(master, b'fixture-only-pass\n')
                output += self.receive(master, b'TOTP: ')
                self.assertFalse(termios.tcgetattr(slave)[3] & (termios.ECHO | termios.ECHONL))
                os.write(master, b'173254\n')
                self.assertEqual(process.wait(timeout=5), 0)
                output += self.receive(master)
                self.assertNotIn(b'fixture-only-pass', output)
                self.assertNotIn(b'173254', output)
                self.assertEqual(termios.tcgetattr(slave), before)

    def test_signals_restore_terminal_instead_of_suspending_with_echo_off(self):
        for signum in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM, signal.SIGTSTP):
            with self.subTest(signum=signum), self.terminal('interrupt') as (master, slave, before, process):
                self.receive(master, b'Password: ')
                os.write(master, b'fixture-partial')
                process.send_signal(signum)
                self.assertEqual(process.wait(timeout=5), 3)
                output = self.receive(master)
                self.assertIn(signum.name.encode(), output)
                self.assertNotIn(b'fixture-partial', output)
                self.assertEqual(termios.tcgetattr(slave), before)
                self.assertFalse(select.select([slave], [], [], 0)[0])

    def test_eof_and_read_failure_restore_terminal(self):
        for mode in ('eof', 'read-error'):
            with self.subTest(mode=mode), self.terminal(mode) as (master, slave, before, process):
                output = self.receive(master, b'Password: ')
                if mode == 'eof':
                    os.write(master, b'\x04')
                self.assertEqual(process.wait(timeout=5), 3)
                output += self.receive(master)
                self.assertEqual(termios.tcgetattr(slave), before)
                if mode == 'read-error':
                    self.assertIn(b'EIO', output)
                    self.assertNotIn(b'synthetic failure', output)

    def test_no_prompt_if_terminal_does_not_confirm_echo_is_off(self):
        with self.terminal('ignore-echo') as (master, slave, before, process):
            self.assertEqual(process.wait(timeout=5), 3)
            result = self.receive(master)
            self.assertIn(b'stdin', result)
            self.assertIn(b'/dev/tty', result)
            self.assertNotIn(b'Password:', result)
            self.assertEqual(termios.tcgetattr(slave), before)

    def test_diagnostic_checks_terminal_without_reading_any_credentials(self):
        with self.terminal('diagnostic') as (master, slave, before, process):
            self.assertEqual(process.wait(timeout=5), 0)
            result = self.receive(master)
            self.assertIn(b'stdin: echo', result)
            self.assertNotIn(b'Has', result)
            self.assertEqual(termios.tcgetattr(slave), before)

    def test_no_terminal_reports_operation_and_errno_without_prompting(self):
        result = subprocess.run([sys.executable, '-I', '-B', '-c', CHILD, str(SCRIPT), 'no-tty'],
                                stdin=subprocess.DEVNULL, capture_output=True,
                                start_new_session=True, timeout=5)
        self.assertEqual(result.returncode, 3)
        self.assertIn(b'stdin', result.stdout)
        self.assertIn(b'ENOTTY', result.stdout)
        self.assertIn(b'/dev/tty', result.stdout)
        self.assertIn(b'ENXIO', result.stdout)
        self.assertNotIn(b'Password:', result.stderr)


if __name__ == '__main__':
    unittest.main()
