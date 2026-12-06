"""Combine tested native installers into one portable download."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

NAME = 'PlexConfigControl_TrueNAS_x86-64v1.6.5_PREVIEW2.zip'
IMAGE_ARCHIVE = 'PlexConfigControl-images.tar.gz'
MACOS_BUNDLE = 'PlexConfigControl Setup.app'
DOCS = ('Install Manual.md', 'Instrukcja Instalacji.md', 'LICENSE')
TOP_LEVEL = set(DOCS) | {MACOS_BUNDLE, 'PlexConfigControl Setup', 'PlexConfigControl Setup.exe'}
ROOT = Path(__file__).resolve().parents[2]


def package(artifacts, output):
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as temporary:
        work = Path(temporary)
        bundle = work / 'bundle'
        bundle.mkdir()
        for platform in ('windows', 'linux', 'macos-arm64'):
            with tarfile.open(artifacts / f'{platform}.tar.gz') as archive:
                archive.extractall(bundle, filter='data')
        for name in DOCS:
            (bundle / name).write_bytes((ROOT / name).read_bytes())
        if {path.name for path in bundle.iterdir()} != TOP_LEVEL:
            raise ValueError('Unexpected TrueNAS installer layout')
        image = bundle / MACOS_BUNDLE / 'Contents/Resources' / IMAGE_ARCHIVE
        proof = json.loads((artifacts / 'images.json').read_text(encoding='utf-8'))
        with image.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != proof['sha256']:
                raise ValueError('Wrong images archive inside the macOS bundle')
        result = output / NAME
        with ZipFile(result, 'w', compression=ZIP_DEFLATED, compresslevel=6) as archive:
            for path in sorted(bundle.rglob('*')):
                member = path.relative_to(bundle).as_posix()
                if path.is_symlink():
                    entry = ZipInfo(member)
                    entry.create_system = 3
                    entry.external_attr = path.lstat().st_mode << 16
                    archive.writestr(entry, os.readlink(path).encode())
                elif path.is_file():
                    archive.write(path, member, compress_type=ZIP_STORED if path == image else ZIP_DEFLATED)
        with result.open('rb') as stream:
            checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
        (output / 'SHA256SUMS').write_text(f'{checksum}  {NAME}\n')
        print(result, checksum)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('artifacts', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    package(args.artifacts, args.output)
