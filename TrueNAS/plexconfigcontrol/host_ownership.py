"""Administrator-side ownership records. No credentials are written here."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
from uuid import uuid4

from .catalog_bundle import APP
from .host_install import APPS_MOUNT, InstallError

LOCK = Path('/run/plexconfigcontrol-update.lock')
LABEL = 'org.plexconfigcontrol.instance'
STATE = Path(APPS_MOUNT) / 'app_mounts' / APP
PRIVATE_FILES = {'truenas-key': (568, 0o600), 'panel-verifier': (568, 0o600),
                 'truenas-ca.pem': (0, 0o644), 'settings.json': (0, 0o600)}
FIELDS = {
    'group': ('id', 'name', 'gid', 'builtin', 'smb', 'local', 'sudo_commands', 'sudo_commands_nopasswd'),
    'privilege': ('id', 'name', 'builtin_name', 'roles', 'web_shell', 'local_groups', 'ds_groups'),
    'user': ('id', 'username', 'uid', 'full_name', 'group', 'groups', 'password_disabled',
             'shell', 'home', 'builtin', 'smb', 'local', 'locked', 'sshpubkey', 'sudo_commands', 'sudo_commands_nopasswd'),
    'api_key': ('id', 'name', 'user_identifier', 'username', 'created_at', 'local'),
}
ORDER = ('api_key', 'privilege', 'user', 'group')


@contextmanager
def maintenance_lock():
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077 or info.st_nlink != 1:
            raise InstallError('Invalid PCC maintenance lock')
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise InstallError('Another PCC maintenance operation is active') from error
        yield


def sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fingerprint(kind, row):
    result = {key: row[key] for key in FIELDS[kind]}
    if type(result['id']) is not int or result['id'] < 1:
        raise InstallError('Invalid TrueNAS ownership ID')
    # Group membership can legitimately change when removing the owned user.
    if kind == 'user':
        result['group'] = row['group']['id']
    if kind == 'api_key' and hasattr(result['created_at'], 'isoformat'):
        result['created_at'] = result['created_at'].isoformat()
    if kind == 'privilege':
        result['local_groups'] = sorted(group['gid'] for group in row['local_groups'])
    return result


def query_one(client, kind, field, value):
    rows = client.call(f'{kind}.query', [[field, '=', value]])
    if not isinstance(rows, list) or len(rows) > 1 or any(row.get(field) != value for row in rows):
        raise InstallError(f'Cannot confirm ownership of {kind}')
    return rows[0] if rows else None


def command(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.PIPE, timeout=60).strip()


def pool_identity(api):
    dataset = api.call('docker.config')['dataset']
    if not isinstance(dataset, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]+/ix-apps', dataset):
        raise InstallError('The configured Apps pool cannot be identified')
    pool = dataset.split('/')[0]
    if pool in ('.', '..') or pool.startswith('.'):
        raise InstallError('Invalid Apps pool name')
    guid = command('zpool', 'get', '-Hp', '-o', 'value', 'guid', pool)
    machine = Path('/etc/machine-id').read_text().strip()
    if not guid.isdecimal() or not re.fullmatch(r'[a-f0-9]{32}', machine):
        raise InstallError('Cannot confirm the NAS and Apps pool identity')
    directory = Path('/mnt') / pool
    info = directory.lstat()
    if (directory.resolve(strict=True) != directory or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 0 or info.st_mode & 0o022):
        raise InstallError('The Apps pool root is not safe for the PCC ownership record')
    return directory, dataset, hashlib.sha256(f'{machine}:{guid}'.encode()).hexdigest()


class Ownership:
    def __init__(self, parent, identity, dataset):
        self.directory = parent / '.plexconfigcontrol-maintenance'
        self.path = self.directory / 'ownership.json'
        self.identity, self.dataset = identity, dataset
        self.record = None

    @classmethod
    def open(cls, api):
        parent, dataset, identity = pool_identity(api)
        journal = cls(parent, identity, dataset)
        journal.read()
        return journal

    def secure_directory(self):
        if self.directory.resolve() != self.directory:
            raise InstallError('Unexpected PCC ownership directory')
        info = self.directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
            raise InstallError('Unexpected PCC ownership directory permissions')

    def read(self):
        if not os.path.lexists(self.directory):
            return
        self.secure_directory()
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            if any(self.directory.iterdir()):
                raise InstallError('Incomplete PCC ownership directory requires review')
            return
        with os.fdopen(fd, 'r') as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077
                    or info.st_nlink != 1 or info.st_size > 131072):
                raise InstallError('Invalid PCC ownership file')
            record = json.load(stream)
        if (record['schema'] != 1 or record['nas'] != self.identity or record['dataset'] != self.dataset
                or not re.fullmatch(r'[a-f0-9]{32}', record['instance'])):
            raise InstallError('Ownership record belongs to a different NAS or Apps pool')
        self.record = record

    def begin(self):
        if self.record is not None:
            raise InstallError('Inspect or complete the previous PCC installation before reinstalling')
        self.directory.mkdir(mode=0o700, exist_ok=True)
        self.secure_directory()
        sync(self.directory.parent)
        self.record = {'schema': 1, 'nas': self.identity, 'dataset': self.dataset, 'instance': uuid4().hex,
                       'pending_create': None, 'identities': {}, 'images': {}, 'private': {},
                       'datasets': {}, 'app': False, 'stage': 'installing', 'removed': []}
        self.save()

    @property
    def instance(self):
        return self.record['instance']

    def save(self):
        self.secure_directory()
        file = tempfile.NamedTemporaryFile(mode='w', prefix='.write-', dir=self.directory, delete=False)
        temporary = Path(file.name)
        try:
            with file:
                json.dump(self.record, file, sort_keys=True, separators=(',', ':'))
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
            sync(self.directory)
        finally:
            temporary.unlink(missing_ok=True)

    def create(self, client, kind, values):
        field = 'username' if kind == 'user' else 'name'
        if query_one(client, kind, field, values[field]) is not None:
            raise InstallError(f'Pre-existing TrueNAS {kind}; no ownership claimed')
        self.record['pending_create'] = kind
        self.save()
        result = client.call(f'{kind}.create', values)
        identifier = result['id'] if isinstance(result, dict) else result
        row = query_one(client, kind, 'id', identifier)
        if row is None or row[field] != values[field]:
            raise InstallError(f'TrueNAS did not confirm the created {kind}')
        self.record['identities'][kind] = fingerprint(kind, row)
        self.record['pending_create'] = None
        self.save()
        return result

    def own_image(self, reference, image):
        self.record['images'][reference] = image
        self.save()

    def own_file(self, path):
        if STATE in path.parents:
            return  # Managed files disappear with the verified dataset.
        info = path.lstat()
        self.record['private'][str(path)] = [info.st_dev, info.st_ino]
        self.save()

    def finish(self):
        self.secure_directory()
        temporaries = []
        for entry in self.directory.iterdir():
            if entry == self.path:
                continue
            info = entry.lstat()
            if (not re.fullmatch(r'\.write-[a-z0-9_]{8}', entry.name)
                    or not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                raise InstallError('An unverified file remains in the PCC ownership directory')
            temporaries.append(entry)
        for entry in temporaries:
            entry.unlink()
        self.path.unlink()
        sync(self.directory)
        self.directory.rmdir()
        sync(self.directory.parent)


def app_datasets(api, dataset):
    root = f'{dataset}/app_mounts/{APP}'
    if api.call('docker.config')['dataset'] != dataset:
        raise InstallError('The Apps pool changed')
    rows = command('zfs', 'list', '-Hp', '-o', 'name,guid', '-r', f'{dataset}/app_mounts')
    result = {}
    for line in rows.splitlines():
        name, guid = line.split('\t')
        if name != root and not name.startswith(root + '/'):
            continue
        if not guid.isdecimal() or name not in {root, root + '/state', root + '/pcc'}:
            raise InstallError('Unexpected PCC dataset or dataset identity')
        result[name] = guid
    return result
