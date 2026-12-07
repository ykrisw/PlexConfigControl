"""Read-only witness for an owner-authorized App Center removal.

Run using the installed package's private Python with -I -B -S. No credentials
are accepted as input, printed, or written. Do not enable tracing.
"""
import os
from pathlib import Path
import resource
import select
import sys


def wait_for_removal(prompt):
    print(prompt, flush=True)
    if not select.select([sys.stdin], [], [], 300)[0] or sys.stdin.readline() == '':
        raise TimeoutError


def verify(api, expired_error, volume, package, *, wait=wait_for_removal, show=print):
    api.snapshot_count(volume)
    show('BEFORE: the PCC SID is valid.', flush=True)
    wait('After App Center confirms removal, press Enter. Ctrl+C cancels this check. ')
    if os.path.lexists(package):
        show('UNCONFIRMED: the PCC installation directory is still present.', flush=True)
        return 1
    try:
        api.snapshot_count(volume)
    except expired_error as error:
        if str(error) != 'QNAP_SESSION_EXPIRED':
            raise
        show('AFTER: QNAP rejected the same PCC SID.', flush=True)
        return 0
    show('FAIL: QNAP still accepts the PCC SID.', flush=True)
    return 1


def main():
    if len(sys.argv) != 2 or os.geteuid() != 0 or not sys.stdin.isatty():
        raise ValueError
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    root = Path(sys.argv[1]).resolve(strict=True)
    if (not root.is_relative_to('/share') or root.parts[-2:] != ('.qpkg', 'PCC')
            or root.stat().st_uid != 0 or root.stat().st_mode & 0o022
            or Path(sys.executable).resolve().parent != root/'python/bin'):
        raise ValueError
    sys.path[:0] = [str(root/'lib'), str(root/'app')]
    from plexconfigcontrol.qnap_api import QnapApiError
    from plexconfigcontrol.qnap_discovery import discover_qnap_plex
    from plexconfigcontrol.qnap_session import local_api, read_session

    volume = discover_qnap_plex().volume_id
    api = local_api(read_session(root/'var/owner/qnap-session.json')['sid'])
    return verify(api, QnapApiError, volume, root)


if __name__ == '__main__':
    try:
        result = main()
    except (Exception, KeyboardInterrupt):
        print('UNCONFIRMED: the witness could not complete both checks.', file=sys.stderr)
        result = 1
    raise SystemExit(result)
