"""Build a native desktop executable including both server installer payloads."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import plistlib
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]


def build(output, images_manifest=None):
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as temporary:
        work = Path(temporary)
        args = [sys.executable, 'deploy/build_release.py', 'HEAD', str(work / 'release')]
        if images_manifest:
            args += ['--images-manifest', str(images_manifest.resolve())]
        subprocess.run(args, cwd=ROOT, check=True)
        payload = work / 'payload'
        payload.mkdir()
        with ZipFile(next((work / 'release').glob('*.zip'))) as archive:
            for filename in ('PlexConfigControl_Instalator.py', 'PlexConfigControl_Installer.py'):
                (payload / filename).write_bytes(archive.read(filename))
        command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean',
                   '--windowed', '--name', 'PlexConfigControl Setup',
                   '--add-data', str(payload) + ':payload',
                   '--distpath', str(output), '--workpath', str(work / 'build'),
                   '--specpath', str(work), str(ROOT / 'deploy/desktop/setup_app.py')]
        if sys.platform != 'darwin':
            command.insert(5, '--onefile')
        if sys.platform == 'win32':
            command[3:3] = ['--version-file', str(ROOT/'deploy/desktop/windows-version.txt')]
        subprocess.run(command, cwd=ROOT, check=True)
        if sys.platform == 'darwin':
            shutil.rmtree(output / 'PlexConfigControl Setup', ignore_errors=True)
            bundle = output / 'PlexConfigControl Setup.app'
            info = bundle / 'Contents/Info.plist'
            data = plistlib.loads(info.read_bytes())
            data.update(CFBundleVersion='1.6.5', CFBundleShortVersionString='1.6.5',
                        CFBundleGetInfoString='PlexConfigControl 1.6.5 PREVIEW 1')
            info.write_bytes(plistlib.dumps(data))
            subprocess.run(['codesign','--force','--deep','--sign','-',str(bundle)],check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--images-manifest', type=Path)
    args = parser.parse_args()
    build(args.output, args.images_manifest)
