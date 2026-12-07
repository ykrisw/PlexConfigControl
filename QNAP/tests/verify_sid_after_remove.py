"""Read-only witness for an owner-authorized App Center removal.

Run using QNAP's system Python with -I -B -S and both core limits set to zero.
No code is loaded from PCC.
No credentials are accepted as input, printed, or written.
"""
from contextlib import ExitStack
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import select
import ssl
import stat
import sys
from urllib.parse import urlencode
from xml.etree import ElementTree


DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NONBLOCK
LIMIT = 1024 * 1024
CERTIFICATE = '/etc/stunnel/stunnel.pem'


class SidRejected(RuntimeError):
    pass


def require_core_disabled():
    with open('/proc/self/limits', encoding='ascii') as limits:
        for line in limits:
            if line.startswith('Max core file size'):
                if line[len('Max core file size'):].split()[:2] == ['0', '0']:
                    return
                break
    raise PermissionError('Disable core dumps with ulimit -c 0 before starting the witness.')


def read_sid(package):
    """Require root ownership from var down. Pin each directory by descriptor."""
    with ExitStack() as opened:
        def open_fd(path, flags, *, parent=None):
            fd = os.open(path, flags, dir_fd=parent)
            opened.callback(os.close, fd)
            return fd

        parent = open_fd('/', DIRECTORY_FLAGS)
        for component in package.parts[1:]:
            parent = open_fd(component, DIRECTORY_FLAGS, parent=parent)
        parent = open_fd('var', DIRECTORY_FLAGS, parent=parent)
        info = os.fstat(parent)
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError('Untrusted PCC state directory')
        parent = open_fd('owner', DIRECTORY_FLAGS, parent=parent)
        info = os.fstat(parent)
        if info.st_uid != 0 or info.st_mode & 0o077:
            raise PermissionError('Untrusted PCC owner directory')
        fd = open_fd('qnap-session.json', FILE_FLAGS | os.O_NOFOLLOW, parent=parent)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 4096):
            raise PermissionError('Untrusted PCC session file')
        with os.fdopen(os.dup(fd), 'rb') as stream:
            data = stream.read(4097)
        if len(data) > 4096:
            raise ValueError('Invalid PCC session record')
        record = json.loads(data)
        if not isinstance(record, dict) or set(record) != {'username', 'sid'}:
            raise ValueError('Invalid PCC session record')
        sid = record['sid']
        if not isinstance(sid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,128}', sid):
            raise ValueError('Invalid PCC session record')
        return sid


class SnapshotCounter:
    """Use only QNAP's read-only volume counter over pinned local TLS."""

    def __init__(self, sid):
        self.sid = sid
        with open(CERTIFICATE, 'rb', opener=lambda path, flags: os.open(path, flags | os.O_NONBLOCK)) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise PermissionError('Untrusted NAS certificate file')
            pem = stream.read(LIMIT + 1)
        if len(pem) > LIMIT:
            raise ValueError('NAS certificate file is too large')
        certificates = re.findall(rb'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----', pem, re.DOTALL)
        if not certificates:
            raise ValueError('NAS certificate is missing')
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.check_hostname = False
        self.context.verify_mode = ssl.CERT_REQUIRED
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        self.context.verify_flags |= getattr(ssl, 'VERIFY_X509_PARTIAL_CHAIN', 0)
        self.context.load_verify_locations(cadata=b'\n'.join(certificates).decode('ascii'))
        self.pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(certificates[0].decode('ascii'))).digest()

    def snapshot_count(self, volume):
        fields = {'func': 'extra_get', 'volumeID': str(volume), 'snapshot_count': '1',
                  'by_vol': '1', 'sid': self.sid}
        connection = http.client.HTTPSConnection('127.0.0.1', 443, timeout=15, context=self.context)
        try:
            connection.connect()
            certificate = connection.sock.getpeercert(binary_form=True)
            if not certificate or not hmac.compare_digest(hashlib.sha256(certificate).digest(), self.pin):
                raise ValueError('NAS certificate does not match')
            connection.request('GET', '/cgi-bin/disk/snapshot.cgi?' + urlencode(fields),
                               headers={'Accept': 'application/xml, text/xml'})
            response = connection.getresponse()
            if response.status != 200:
                raise ValueError('Unexpected NAS HTTP status')
            body = response.read(LIMIT + 1)
        finally:
            connection.close()
        if len(body) > LIMIT or b'<!DOCTYPE' in body.upper() or b'<!ENTITY' in body.upper():
            raise ValueError('Invalid NAS XML')
        reply = ElementTree.fromstring(body)
        if reply.findtext('authPassed') == '0':
            raise SidRejected('QNAP_SESSION_EXPIRED')
        if (reply.findtext('authPassed') != '1' or reply.findtext('result') != '0'
                or reply.findtext('volumeID') != str(volume)
                or not re.fullmatch(r'[0-9]{1,6}', reply.findtext('snapshot_count', ''))):
            raise ValueError('Unconfirmed NAS snapshot counter')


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
    if (len(sys.argv) != 3 or os.geteuid() != 0 or not sys.stdin.isatty()
            or not sys.flags.isolated or not sys.flags.no_site or not sys.flags.dont_write_bytecode):
        raise ValueError
    require_core_disabled()
    root = Path(sys.argv[1])
    volume = sys.argv[2]
    if (root.parts[:2] != ('/', 'share') or root.parts[-2:] != ('.qpkg', 'PCC')
            or len(root.parts) < 5 or '..' in root.parts or root != root.resolve(strict=True)
            or not re.fullmatch(r'[1-9][0-9]{0,9}', volume)):
        raise ValueError
    if root in Path(sys.executable).resolve().parents:
        raise ValueError
    return verify(SnapshotCounter(read_sid(root)), SidRejected, int(volume), root)


if __name__ == '__main__':
    try:
        result = main()
    except (Exception, KeyboardInterrupt):
        print('UNCONFIRMED: the witness could not complete both checks.', file=sys.stderr)
        result = 1
    raise SystemExit(result)
