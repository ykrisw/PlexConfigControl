"""Turn a release ZIP into a single-file TrueNAS installer."""
import argparse
import base64
import hashlib
import textwrap
from pathlib import Path
from zipfile import ZipFile


ENTRY_POINT = "PlexConfigControl_RC_Install/INSTALUJ.sh"

LAUNCHER = """#!/usr/bin/env python3
# PlexConfigControl installer for TrueNAS x86-64.
import base64
import hashlib
import io
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile


def cleanup_previous_payloads(base=Path('/var/tmp'), proc=Path('/proc')):
    # Only unpacked installer code, never app volumes, archives or settings.
    import shutil
    import stat
    import fcntl
    import re
    removed = 0
    for work in base.glob('pcc-rc.*'):
        if not re.fullmatch(r'pcc-rc\\.[a-z0-9_]{8}', work.name):
            continue
        try:
            info = work.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                continue
            names = {p.name for p in work.iterdir()}
            if names - {'PlexConfigControl_RC_Install', '.pcc-active'}:
                continue
            package = work / 'PlexConfigControl_RC_Install'
            if any(p.is_symlink() or p.lstat().st_uid != os.geteuid() or not (p.is_file() or p.is_dir()) for p in work.rglob('*')):
                continue
            marker = work / '.pcc-active'
            lock = None
            try:
                if marker.exists():
                    lock = os.open(marker, os.O_RDWR | os.O_NOFOLLOW)
                    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError: continue
                signed_workspace = lock is not None and os.read(lock, 64) == b'PCC installer workspace v1\\n'
                if not signed_workspace and not any((package / entry).is_file() for entry in ('INSTALUJ.sh', 'INSTALL.sh')):
                    continue
                busy = False
                needle = str(work).encode()
                for entry in proc.iterdir():
                    if not entry.name.isdigit(): continue
                    try:
                        if needle in (entry / 'cmdline').read_bytes(): busy = True; break
                        cwd = os.readlink(entry / 'cwd')
                        if cwd == str(work) or cwd.startswith(str(work) + '/'): busy = True; break
                    except FileNotFoundError: continue
                    except OSError:
                        # Inability to inspect a process means no deletion.
                        busy = True; break
                if busy: continue
                shutil.rmtree(work)
                removed += 1
            finally:
                if lock is not None: os.close(lock)
        except OSError:
            continue
    return removed



def main():
    if sys.argv[1:] in (["--help"], ["-h"]):
        print("Uruchom w Shell TrueNAS: sudo python3 " + Path(__file__).name)
        print("Możesz też dopisać opcje kreatora, np. sprawdz.")
        return 0
    if os.geteuid() != 0:
        print("Uruchom instalator przez sudo w Shell TrueNAS.", file=sys.stderr)
        return 1
    package = base64.b64decode(PACKAGE)
    if hashlib.sha256(package).hexdigest() != SHA256:
        print("Paczka wewnątrz instalatora jest uszkodzona. Pobierz plik ponownie.", file=sys.stderr)
        return 1
    removed = cleanup_previous_payloads()
    print(f"PCC: removed {removed} unused installer payload directories.", flush=True)
    env = dict(os.environ, PCC_INSTALLER_FILE=str(Path(__file__).resolve()))
    with tempfile.TemporaryDirectory(prefix="pcc-rc.", dir="/var/tmp") as directory:
        work = Path(directory)
        import fcntl
        descriptor = os.open(work / '.pcc-active', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        active = os.fdopen(descriptor, 'wb')
        fcntl.flock(active.fileno(), fcntl.LOCK_EX)
        active.write(b'PCC installer workspace v1\\n')
        active.flush()
        os.fsync(active.fileno())

        def interrupted(signum, frame):
            raise SystemExit(128 + signum)

        previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGHUP, signal.SIGTERM)}
        try:
            with ZipFile(io.BytesIO(package)) as archive:
                archive.extractall(work)
            start = work / ENTRY_POINT
            print("Paczka sprawdzona. Uruchamiam kreator PlexConfigControl.", flush=True)
            return subprocess.call(["sh", str(start), *sys.argv[1:]], env=env)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            active.close()


"""


def build(source, output, *, entry_point=ENTRY_POINT, launcher=LAUNCHER):
    package = source.read_bytes()
    with ZipFile(source) as archive:
        if entry_point not in archive.namelist() or archive.testzip() is not None:
            raise ValueError("Expected a complete PlexConfigControl release ZIP")
    payload = "\n".join(textwrap.wrap(base64.b64encode(package).decode("ascii"), width=76))
    with output.open("x", encoding="utf-8") as file:
        file.write(launcher)
        file.write(f"ENTRY_POINT = {entry_point!r}\n")
        file.write(f"SHA256 = {hashlib.sha256(package).hexdigest()!r}\n")
        file.write(f'PACKAGE = """\n{payload}\n"""\n')
        file.write('\nif __name__ == "__main__":\n    sys.exit(main())\n')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release_zip", type=Path)
    parser.add_argument("installer", type=Path)
    args = parser.parse_args()
    build(args.release_zip, args.installer)
