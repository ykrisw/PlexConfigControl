"""Import the two release images without invoking a builder on the NAS."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile

from . import APP_VERSION

REPOSITORIES = ('plexconfigcontrol', 'plexconfigcontrol-worker')
ARCHIVE = 'PlexConfigControl-images.tar.gz'
MANIFEST = Path(__file__).resolve().parents[1] / 'deploy' / 'images.json'
ID = re.compile(r'sha256:[a-f0-9]{64}')


def docker(*args, **kwargs):
    return subprocess.check_output(['docker', *args], text=True, **kwargs)


def manifest(path=MANIFEST):
    record = json.loads(path.read_text())
    sha = record['commit']
    tags = [f'{repo}:bundle-{sha}' for repo in REPOSITORIES]
    if (record['version'] != APP_VERSION or not re.fullmatch(r'[a-f0-9]{40}', sha)
            or not re.fullmatch(r'[a-f0-9]{64}', record['sha256'])
            or list(record['images']) != tags
            or not all(ID.fullmatch(value) for value in record['images'].values())):
        raise ValueError('Invalid embedded PCC image manifest')
    return record


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def inspect(reference):
    result = subprocess.run(
        ['docker', 'image', 'inspect', reference], text=True, capture_output=True, check=False)
    if result.returncode:
        if 'No such image' in result.stderr or 'No such object' in result.stderr:
            return None
        raise RuntimeError('Docker image inventory unavailable')
    return json.loads(result.stdout)[0]


def verify_payload(path, record):
    if digest(path) != record['sha256']:
        raise ValueError('PCC image archive SHA-256 mismatch')
    with tarfile.open(path, 'r:gz') as archive:
        entries = json.load(archive.extractfile('manifest.json'))
        if len(entries) != 2:
            raise ValueError('Expected two PCC images')
        actual = {}
        for entry in entries:
            tag, = entry['RepoTags']
            config = archive.extractfile(entry['Config']).read(1048577)
            if len(config) > 1048576 or tag in actual:
                raise ValueError('Unexpected PCC image configuration')
            metadata = json.loads(config)
            labels = metadata['config']['Labels']
            if (metadata['architecture'] != 'amd64' or metadata['os'] != 'linux'
                    or labels.get('org.opencontainers.image.revision') != record['commit']
                    or labels.get('org.opencontainers.image.version') != APP_VERSION):
                raise ValueError('Wrong PCC image architecture or provenance')
            actual[tag] = 'sha256:' + hashlib.sha256(config).hexdigest()
        if actual != record['images']:
            raise ValueError('Unexpected PCC image IDs or tags')


def imported_images(source, targets, record, *, own=None, known=None):
    """Validate a private copy before Docker sees it, and never overwrite a tag."""
    if tuple(name.split(':', 1)[0] for name in targets) != REPOSITORIES:
        raise ValueError('Unexpected PCC destination tags')
    known = known or {}
    for reference in (*targets, *record['images']):
        image = inspect(reference)
        if image is not None and known.get(reference) != image['Id']:
            raise ValueError('A PCC image tag has unconfirmed ownership; review the previous image import')
    descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        with os.fdopen(descriptor, 'rb') as stream, tempfile.TemporaryDirectory(prefix='pcc-images-', dir='/var/tmp') as directory:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError('PCC image archive must be a regular file')
            private = Path(directory) / ARCHIVE
            with private.open('xb') as output:
                shutil.copyfileobj(stream, output)
            verify_payload(private, record)
            try:
                if own:
                    for reference, expected in record['images'].items():
                        own(reference, expected)
                docker('load', '--input', str(private))
                for (source_tag, expected), target in zip(record['images'].items(), targets):
                    image = inspect(source_tag)
                    if image is None or image['Id'] != expected:
                        raise ValueError('Docker did not import the verified PCC image')
                    current = inspect(target)
                    if current is not None and (known.get(target) != expected or current['Id'] != expected):
                        raise ValueError('A destination tag conflicts with the verified PCC image')
                    if current is None:
                        if own:
                            own(target, expected)
                        docker('tag', expected, target)
                    if inspect(target)['Id'] != expected:
                        raise ValueError('Docker did not assign the PCC image tag')
            finally:
                for reference, expected in record['images'].items():
                    image = inspect(reference)
                    if image and image['Id'] == expected:
                        docker('image', 'rm', reference)
    except (OSError, tarfile.TarError, subprocess.SubprocessError) as error:
        raise RuntimeError('Could not import the verified PCC images') from error


def create(output, commit):
    """Build only on the Linux CI runner; the host installer never calls this."""
    output.mkdir(parents=True, exist_ok=True)
    panel, worker = (f'{repo}:bundle-{commit}' for repo in REPOSITORIES)
    labels = ['--label', f'org.opencontainers.image.revision={commit}',
              '--label', f'org.opencontainers.image.version={APP_VERSION}']
    docker('build', '--platform=linux/amd64', '-t', panel, *labels, '.')
    docker('build', '--platform=linux/amd64', '-f', 'Dockerfile.worker', '--target', 'worker-base',
           '--build-arg', f'PCC_PANEL_IMAGE={panel}', '-t', worker, *labels, '.')
    path = output / ARCHIVE
    with gzip.open(path, 'wb', compresslevel=3) as stream:
        with subprocess.Popen(['docker', 'save', panel, worker], stdout=subprocess.PIPE) as process:
            shutil.copyfileobj(process.stdout, stream)
            if process.wait():
                raise RuntimeError('Docker save failed')
    record = {'version': APP_VERSION, 'commit': commit, 'sha256': digest(path),
              'images': {tag: inspect(tag)['Id'] for tag in (panel, worker)}}
    verify_payload(path, record)
    (output / 'images.json').write_text(json.dumps(record) + '\n')


def delivery():
    from .setup_protocol import emit
    import sys

    record = manifest()
    source = Path(os.environ.get('PCC_INSTALLER_FILE', str(Path.cwd() / 'setup.py'))).parent / ARCHIVE
    if os.environ.get('PCC_SETUP_PROTOCOL') == '1' and not source.is_file():
        emit('images')
        if json.loads(sys.stdin.readline()) != {'images': True}:
            raise ValueError('The desktop installer did not deliver the PCC images')
    return source, record


def verify_delivery():
    source, record = delivery()
    # Early read-only validation makes a missing or damaged delivery fail before
    # credential creation. Import still validates a new root-owned copy.
    info = source.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('PCC image archive must be a regular file')
    verify_payload(source, record)


def load_on_host(targets):
    from .host_install import LocalMiddleware
    from .host_ownership import Ownership

    source, record = delivery()
    journal = Ownership.open(LocalMiddleware())
    owner = journal.own_image if journal.record is not None else None
    imported_images(source, targets, record, own=owner,
                    known=journal.record['images'] if journal.record is not None else None)


def probe_volume(mode, name):
    from .host_install import LocalMiddleware
    from .host_ownership import LABEL, Ownership

    journal = Ownership.open(LocalMiddleware())
    if journal.record is None:
        if mode == 'probe-create':
            print(docker('volume', 'create', name).strip())
        else:
            docker('volume', 'rm', name)
        return
    record = journal.record
    resources = record.setdefault('probes', [])
    if mode == 'probe-create':
        if docker('volume', 'ls', '--format', '{{.Name}}', '--filter', 'name=' + name).split():
            raise ValueError('The transient PCC volume name already exists')
        resources.append(name)
        journal.save()
        print(docker('volume', 'create', '--label', f'{LABEL}={journal.instance}', name).strip())
    else:
        remove_probe(name, journal.instance)
        resources.remove(name)
        journal.save()


def remove_probe(name, instance):
    from .host_ownership import LABEL

    if not re.fullmatch(r'pcc-probe-[a-f0-9]{32}', name):
        raise ValueError('Invalid PCC probe volume name')
    if name not in docker('volume', 'ls', '--format', '{{.Name}}', '--filter', 'name=' + name).split():
        return
    volume, = json.loads(docker('volume', 'inspect', name))
    if (volume.get('Labels', {}).get(LABEL) != instance
            or docker('ps', '-aq', '--filter', 'volume=' + name).strip()):
        raise ValueError('The transient PCC volume cannot be removed safely')
    docker('volume', 'rm', name)


if __name__ == '__main__':
    import sys

    mode, *arguments = sys.argv[1:]
    if mode == 'build':
        create(Path(arguments[0]), arguments[1])
    elif mode == 'load':
        load_on_host(tuple(arguments))
    elif mode in ('probe-create', 'probe-remove'):
        probe_volume(mode, *arguments)
    else:
        raise SystemExit('Use build, load, probe-create or probe-remove')
