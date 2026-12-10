"""Build a native desktop executable including both server installer payloads."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import plistlib
from tempfile import TemporaryDirectory
from zipfile import ZipFile

IMAGE_ARCHIVE = 'PlexConfigControl-images.tar.gz'
PAYLOAD_FILES = ('PlexConfigControl_Instalator.py', 'PlexConfigControl_Installer.py')
ROOT = Path(__file__).resolve().parents[2]


def build(output, images_manifest):
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as temporary:
        work = Path(temporary)
        args = [sys.executable, 'deploy/build_release.py', 'HEAD', str(work / 'release'),
                '--images-manifest', str(images_manifest.resolve())]
        subprocess.run(args, cwd=ROOT, check=True)
        payload = work / 'payload'
        payload.mkdir()
        proof = {'images': json.loads(images_manifest.read_text(encoding='utf-8')), 'installers': {}}
        with ZipFile(next((work / 'release').glob('*.zip'))) as archive:
            for filename in PAYLOAD_FILES:
                content = archive.read(filename)
                (payload / filename).write_bytes(content)
                proof['installers'][filename] = hashlib.sha256(content).hexdigest()
        (payload / 'local-resources.json').write_text(json.dumps(proof) + '\n', encoding='utf-8')
        image = images_manifest.with_name(IMAGE_ARCHIVE)
        with image.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != proof['images']['sha256']:
                raise ValueError('Wrong archive for the embedded image manifest')
        if sys.platform != 'darwin':
            shutil.copyfile(image, payload / IMAGE_ARCHIVE)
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
            data.update(CFBundleVersion='1.6.7', CFBundleShortVersionString='1.6.7',
                        CFBundleGetInfoString='PlexConfigControl 1.6.7 TrueNAS Scale Preview 10')
            info.write_bytes(plistlib.dumps(data))
            shutil.copyfile(image, bundle / 'Contents/Resources' / IMAGE_ARCHIVE)
            subprocess.run(['codesign', '--force', '--deep', '--sign', '-', str(bundle)], check=True)
            subprocess.run(['codesign', '--verify', '--deep', '--strict', str(bundle)], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--images-manifest', type=Path, required=True)
    args = parser.parse_args()
    build(args.output, args.images_manifest)
