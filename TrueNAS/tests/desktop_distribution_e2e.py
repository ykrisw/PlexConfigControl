"""Test the installer downloaded from the distribution job, with no NAS connection."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'deploy/desktop'))
from package import IMAGE_ARCHIVE, MACOS_BUNDLE, NAME, TOP_LEVEL

RESOURCE = f'{MACOS_BUNDLE}/Contents/Resources/{IMAGE_ARCHIVE}'
PREVIEW1_SHA256 = 'ab0db8500670fc6ad9ef2e6a2557282d9dab3b6652a6121ee1aef74302eb42ca'


def digest(file):
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def inspect_previous(distribution):
    assert digest(distribution) == PREVIEW1_SHA256
    with ZipFile(distribution) as archive:
        names = archive.namelist()
        assert IMAGE_ARCHIVE in names
        assert RESOURCE not in names
        assert 'Windows/PlexConfigControl Setup.exe' in names
        assert 'Linux/PlexConfigControl Setup' in names
        print(f'::notice title=Preview 1 ZIP bytes::{distribution.stat().st_size}')
        print(f'::notice title=Preview 1 top-level entries::{len({path.split("/")[0] for path in names})}')
        with TemporaryDirectory() as temporary:
            # Recreate Finder exposing a relocated bundle without its outer siblings.
            original = Path(temporary) / 'download'
            executable_name = f'{MACOS_BUNDLE}/Contents/MacOS/PlexConfigControl Setup'
            archive.extract(executable_name, original)
            archive.extract(IMAGE_ARCHIVE, original)
            moved = Path(temporary) / 'AppTranslocation' / 'fixture' / 'd'
            moved.mkdir(parents=True)
            (original / MACOS_BUNDLE).rename(moved / MACOS_BUNDLE)
            executable = moved / executable_name
            assert (original / IMAGE_ARCHIVE).is_file() and executable.is_file()
            # Preview 1 Installer.send_images uses exactly this lookup on macOS.
            assert not (executable.resolve().parents[3] / IMAGE_ARCHIVE).exists()
            print('Preview 1: relocating only .app reproduces the missing image archive')


def extract(distribution, destination):
    if sys.platform == 'darwin':
        subprocess.run(['ditto', '-x', '-k', str(distribution), str(destination)], check=True)
    elif sys.platform == 'win32':
        environment = os.environ | {'PCC_ZIP': str(distribution), 'PCC_DESTINATION': str(destination)}
        subprocess.run(['pwsh', '-NoProfile', '-Command',
                        'Expand-Archive -LiteralPath $env:PCC_ZIP -DestinationPath $env:PCC_DESTINATION'],
                       env=environment, check=True)
    else:
        subprocess.run(['unzip', '-q', str(distribution), '-d', str(destination)], check=True)


def run_setup(root, result, expected, *, app_launch=False):
    args = ['--distribution-test', str(result), expected]
    if sys.platform == 'darwin':
        app = root / MACOS_BUNDLE
        executable = app / 'Contents/MacOS/PlexConfigControl Setup'
        command = ['open', '-n', '-W', str(app), '--args', *args] if app_launch else [str(executable), *args]
    elif sys.platform == 'win32':
        command = [str(root / 'PlexConfigControl Setup.exe'), *args]
    else:
        command = ['xvfb-run', '-a', str(root / 'PlexConfigControl Setup'), *args]
    result.unlink(missing_ok=True)
    subprocess.run(command, cwd=result.parent, check=True, timeout=150)
    assert result.read_text(encoding='utf-8').strip() == expected, expected
    print(f'{sys.platform}: {expected}, in both installer languages', flush=True)


def qualify(distribution):
    record = distribution.with_name('SHA256SUMS').read_text().strip()
    assert record == f'{digest(distribution)}  {NAME}'
    with ZipFile(distribution) as archive:
        names = archive.namelist()
        assert {path.split('/')[0] for path in names} == TOP_LEVEL
        assert [path for path in names if path.endswith('/' + IMAGE_ARCHIVE)] == [RESOURCE]
    with TemporaryDirectory() as temporary:
        directory = Path(temporary).resolve()
        root = directory / 'Extracted Setup'
        extract(distribution, root)
        assert {path.name for path in root.iterdir()} == TOP_LEVEL
        image = root / RESOURCE
        assert image.is_file() and not image.is_symlink()
        result = directory / 'result.txt'
        if sys.platform == 'darwin':
            subprocess.run(['codesign', '--verify', '--deep', '--strict', str(root / MACOS_BUNDLE)], check=True)
        run_setup(root, result, 'verified', app_launch=True)
        saved = directory / IMAGE_ARCHIVE
        image.rename(saved)
        run_setup(root, result, 'MISSING_PAYLOAD')
        image.write_bytes(b'Corrupt image archive fixture')
        run_setup(root, result, 'DAMAGED_PAYLOAD')
        saved.replace(image)
        if sys.platform == 'darwin':
            relocated = directory / 'AppTranslocation' / 'fixture' / 'd'
            relocated.mkdir(parents=True)
            shutil.move(root / MACOS_BUNDLE, relocated / MACOS_BUNDLE)
            assert {path.name for path in relocated.iterdir()} == {MACOS_BUNDLE}
            subprocess.run(['codesign', '--verify', '--deep', '--strict', str(relocated / MACOS_BUNDLE)], check=True)
            run_setup(relocated, result, 'verified', app_launch=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('distribution', type=Path)
    parser.add_argument('--previous', action='store_true')
    args = parser.parse_args()
    (inspect_previous if args.previous else qualify)(args.distribution.resolve())
