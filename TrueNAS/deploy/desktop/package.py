"""Package each self-contained desktop installer independently."""
import argparse
import hashlib
import os
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

IMAGE_ARCHIVE = 'PlexConfigControl-images.tar.gz'
MACOS_BUNDLE = 'PlexConfigControl Setup.app'
DOCS = ('Install Manual.md', 'Instrukcja Instalacji.md', 'LICENSE')
PLATFORMS = {'macOS': MACOS_BUNDLE, 'Windows': 'PlexConfigControl Setup.exe',
             'Linux': 'PlexConfigControl Setup'}
ROOT = Path(__file__).resolve().parents[2]


ARCHITECTURES = {'macOS': 'ARM64', 'Windows': 'x86-64', 'Linux': 'x86-64'}


def filename(platform):
    return f'PlexConfigControl_TrueNAS_v1.6.8_{platform}_{ARCHITECTURES[platform]}.zip'


def package(source, output, platform):
    output.mkdir(parents=True, exist_ok=True)
    installer = PLATFORMS[platform]
    with TemporaryDirectory() as temporary:
        bundle = Path(temporary)
        with tarfile.open(source) as archive:
            archive.extractall(bundle, filter='data')
        if {path.name for path in bundle.iterdir()} != {installer}:
            raise ValueError('Unexpected native installer layout')
        for name in DOCS:
            (bundle / name).write_bytes((ROOT / name).read_bytes())
        result = output / filename(platform)
        with ZipFile(result, 'w', compression=ZIP_DEFLATED, compresslevel=6) as archive:
            for path in sorted(bundle.rglob('*')):
                member = path.relative_to(bundle).as_posix()
                if path.is_symlink():
                    entry = ZipInfo(member)
                    entry.create_system = 3
                    entry.external_attr = path.lstat().st_mode << 16
                    archive.writestr(entry, os.readlink(path).encode())
                elif path.is_file():
                    archive.write(path, member, compress_type=ZIP_STORED if path.name == IMAGE_ARCHIVE else ZIP_DEFLATED)
    with result.open('rb') as stream:
        checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
    (output / 'SHA256SUMS').write_text(f'{checksum}  {result.name}\n', encoding='ascii')
    print(result, checksum)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('platform', choices=PLATFORMS)
    args = parser.parse_args()
    package(args.source, args.output, args.platform)
