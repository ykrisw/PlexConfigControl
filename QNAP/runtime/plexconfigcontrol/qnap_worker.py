"""Cooperative cancellation for the package's own archive workers."""
import os
import signal
import subprocess


class OperationCancelled(RuntimeError):
    pass


def check_cancelled(cancelled):
    if cancelled.is_set():
        raise OperationCancelled('PCC stopped before the operation was committed')


def run_interruptible(cancelled, argv, *, check=False, capture_output=False, timeout=None, **options):
    check_cancelled(cancelled)
    if capture_output:
        options.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with subprocess.Popen(argv, start_new_session=True, **options) as process:
        remaining = timeout
        try:
            while True:
                check_cancelled(cancelled)
                interval = 0.25 if remaining is None else min(0.25, remaining)
                try:
                    stdout, stderr = process.communicate(timeout=interval)
                    break
                except subprocess.TimeoutExpired:
                    if remaining is not None:
                        remaining -= interval
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(argv, timeout) from None
        except BaseException:
            # Only a process group created for this invocation. Keep the child
            # unreaped until after signaling, so its PID cannot be reused.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.communicate()
            raise
    result = subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
    if check:
        result.check_returncode()
    return result
