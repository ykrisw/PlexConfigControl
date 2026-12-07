"""Experimental, read-only QNAP management session over fixed loopback HTTPS.

No storage mutations are implemented here. CGI compatibility on QuTS hero is
not established by the fixture tests. Passwords are sent only in POST bodies.
The snapshot CGI uses a session parameter in its GET query over verified local
HTTPS. Request targets and session values must never be logged or returned in
diagnostic exceptions. This client does not persist credentials or sessions.
"""
import base64
import hashlib
import hmac
import http.client
import re
import ssl
import os
import stat
from urllib.parse import urlencode
from xml.etree import ElementTree


class QnapApiError(RuntimeError):
    pass


def local_certificate_context(trusted_pem):
    """Build trust from an administrator-controlled local NAS certificate.

    Caller must read this from trusted local configuration, never from the
    network or a browser upload. Only public certificate blocks are loaded;
    a co-located server private key is neither used nor returned. The exact
    leaf pin replaces DNS-name matching for the fixed 127.0.0.1 connection.
    Certificate-chain/signature/expiry verification remains enabled.
    """
    certificates = re.findall(r'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----',
                              trusted_pem, re.DOTALL)
    if not certificates:
        raise ValueError('Trusted local NAS certificate is required')
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_REQUIRED
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    context.load_verify_locations(cadata='\n'.join(certificates))
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(certificates[0])).hexdigest()
    return context, fingerprint


class QnapLocalReadOnlyApi:
    def __init__(self, port, *, tls_context=None, certificate_sha256=None,
                 connection_factory=http.client.HTTPSConnection, local_certificate_path=None):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('Invalid QNAP local management port')
        context = tls_context if tls_context is not None else ssl.create_default_context()
        context.minimum_version = max(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        if (context.verify_mode != ssl.CERT_REQUIRED
                or (not context.check_hostname and certificate_sha256 is None)
                or (certificate_sha256 is not None
                    and not re.fullmatch(r'[0-9a-f]{64}', certificate_sha256))):
            raise ValueError('Verified QNAP HTTPS identity is required')
        if local_certificate_path not in (None, "/etc/stunnel/stunnel.pem"):
            raise ValueError("Only the local QNAP certificate configuration is allowed")
        self._local_certificate_path = local_certificate_path
        self.port = port
        self._tls_context = context
        self._certificate_sha256 = certificate_sha256
        self._connection_factory = connection_factory
        self._session = None
        self.last_login_diagnostics = None

    def _xml(self, method, path, fields=None):
        if path not in ('/cgi-bin/authLogin.cgi', '/cgi-bin/disk/snapshot.cgi'):
            raise QnapApiError('QNAP_ENDPOINT_NOT_ALLOWED')
        if path == '/cgi-bin/authLogin.cgi':
            if method not in ('GET', 'POST') or (method == 'GET' and fields is not None):
                raise QnapApiError('QNAP_ENDPOINT_NOT_ALLOWED')
        else:
            list_fields = {'func', 'volumeID', 'snapshot_list', 'start', 'end', 'sid'}
            count_fields = {'func', 'volumeID', 'snapshot_count', 'by_vol', 'sid'}
            if (method != 'GET' or not isinstance(fields, dict)
                    or fields.get('func') != 'extra_get'
                    or set(fields) not in (list_fields, count_fields)):
                raise QnapApiError('QNAP_ENDPOINT_NOT_ALLOWED')
        return self._exchange_xml(method, path, fields)

    def _exchange_xml(self, method, path, fields=None):
        """Private verified transport; operation policy belongs to its caller.

        Public read methods always go through _xml's read-only operation guard.
        The developer lifecycle probe supplies its own stricter ownership guard.
        This transport is not a web/RPC endpoint.
        """
        if method not in ('GET', 'POST') or path not in (
                '/cgi-bin/authLogin.cgi', '/cgi-bin/disk/snapshot.cgi'):
            raise QnapApiError('QNAP_ENDPOINT_NOT_ALLOWED')
        target = path
        body = None
        if fields is not None:
            encoded = urlencode(fields)
            if method == 'GET':
                target += '?'+encoded
            else:
                body = encoded.encode('ascii')
        connection = None
        try:
            context, pin = self._tls_context, self._certificate_sha256
            if self._local_certificate_path is not None:
                with open(self._local_certificate_path, 'r', encoding='utf-8') as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > 1024*1024:
                        raise QnapApiError('QNAP_LOCAL_CERTIFICATE_UNTRUSTED_FILE')
                    pem = stream.read(1024*1024+1)
                context, pin = local_certificate_context(pem)
            connection = self._connection_factory('127.0.0.1', self.port, timeout=15,
                                                  context=context)
            connection.set_debuglevel(0)
            connection.connect()
            if pin is not None:
                certificate = connection.sock.getpeercert(binary_form=True)
                if not certificate or not hmac.compare_digest(
                        hashlib.sha256(certificate).hexdigest(), pin):
                    raise QnapApiError('QNAP_LOCAL_CERTIFICATE_MISMATCH')
            connection.request(method, target, body=body, headers={
                'Content-Type': 'application/x-www-form-urlencoded',
                'Accept': 'application/xml, text/xml',
            })
            response = connection.getresponse()
            if response.status != 200:
                # Never follow a redirect, especially with credentials/session.
                raise QnapApiError('QNAP_LOCAL_API_HTTP_ERROR')
            data = response.read(1024*1024+1)
        except ssl.SSLCertVerificationError:
            raise QnapApiError('QNAP_LOCAL_CERTIFICATE_INVALID') from None
        except ssl.SSLError:
            raise QnapApiError('QNAP_LOCAL_TLS_FAILED') from None
        except (OSError, http.client.HTTPException):
            raise QnapApiError('QNAP_LOCAL_API_UNAVAILABLE') from None
        finally:
            if connection is not None:
                try:
                    connection.close()
                except OSError:
                    pass
        if (len(data) > 1024*1024 or b'<!DOCTYPE' in data.upper()
                or b'<!ENTITY' in data.upper()):
            raise QnapApiError('QNAP_API_INVALID_XML')
        try:
            return ElementTree.fromstring(data)
        except ElementTree.ParseError:
            raise QnapApiError('QNAP_API_INVALID_XML') from None

    def probe(self):
        """Return only nonsensitive shape information; no login attempt."""
        root = self._xml('GET', '/cgi-bin/authLogin.cgi')
        return {'root': root.tag, 'authentication_field': root.find('authPassed') is not None}

    def login(self, username, password, *, security_code_provider=None):
        self._session = None
        self.last_login_diagnostics = None
        if (not isinstance(username, str) or not username or len(username) > 256
                or not isinstance(password, str) or not password or len(password) > 4096):
            raise QnapApiError('QNAP_CREDENTIALS_REQUIRED')
        fields = {
            'user': username, 'pwd': base64.b64encode(password.encode('utf-8')).decode('ascii'),
            'serviceKey': '1', 'force_to_check_2sv': '1',
        }
        root = self._xml('POST', '/cgi-bin/authLogin.cgi', fields)
        self._record_login_diagnostics(root)
        if (root.findtext('authPassed') == '0' and root.findtext('need_2sv') == '1'
                and root.findtext('errorValue', '').strip() in ('', '0')):
            if security_code_provider is None:
                raise QnapApiError('QNAP_SECOND_FACTOR_REQUIRED')
            code = security_code_provider()
            if not isinstance(code, str) or not re.fullmatch(r'[0-9]{6}', code):
                raise QnapApiError('QNAP_SECURITY_CODE_MUST_HAVE_SIX_DIGITS')
            fields['security_code'] = code
            try:
                # One challenge response only. Never automatically retry codes,
                # request recovery messages, remember devices or disable MFA.
                root = self._xml('POST', '/cgi-bin/authLogin.cgi', fields)
            finally:
                fields.pop('security_code', None)
                del code
            self._record_login_diagnostics(root)
        sid = root.findtext('authSid', '')
        if root.findtext('authPassed') != '1' or not re.fullmatch(r'[A-Za-z0-9_-]{8,128}', sid):
            raise QnapApiError('QNAP_AUTHENTICATION_FAILED')
        self._session = sid

    def _record_login_diagnostics(self, root):
        sid = root.findtext('authSid', '')
        # Only schema names and explicitly allowed numeric status codes leave
        # the XML response. Never retain tokens, usernames or arbitrary text.
        self.last_login_diagnostics = {
            'fields': sorted({node.tag for node in root
                              if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}', node.tag)})[:50],
            'session_present': bool(sid),
            'session_format_valid': bool(re.fullmatch(r'[A-Za-z0-9_-]{8,128}', sid)),
        }
        for name in ('authPassed', 'errorValue', 'result', 'need_2sv', 'need_otp',
                     'need_2stepAuth', 'need_2step_auth', 'authType'):
            value = root.findtext(name, '').strip()
            if re.fullmatch(r'-?[0-9]{1,10}', value):
                self.last_login_diagnostics[name] = value

    def _read_inventory(self, volume_id, fields):
        if type(volume_id) is not int or not 1 <= volume_id <= 9999999999:
            raise ValueError('Invalid QNAP volume ID')
        if self._session is None:
            raise QnapApiError('QNAP_LOGIN_REQUIRED')
        root = self._xml('GET', '/cgi-bin/disk/snapshot.cgi', {
            'func': 'extra_get', 'volumeID': str(volume_id),
            **fields, 'sid': self._session,
        })
        if root.findtext('authPassed') == '0':
            self._session = None
            raise QnapApiError('QNAP_SESSION_EXPIRED')
        if root.findtext('authPassed') != '1' or root.findtext('result') != '0':
            raise QnapApiError('QNAP_SNAPSHOT_SCHEMA_UNVERIFIED')
        return root

    def snapshot_count(self, volume_id):
        """Read the native volume-scoped counter independently of list presence."""
        root = self._read_inventory(volume_id, {'snapshot_count': '1', 'by_vol': '1'})
        if root.findtext('volumeID') != str(volume_id):
            raise QnapApiError('QNAP_SNAPSHOT_VOLUME_MISMATCH')
        count = root.findtext('snapshot_count', '')
        if not re.fullmatch(r'[0-9]{1,6}', count):
            raise QnapApiError('QNAP_SNAPSHOT_SCHEMA_UNVERIFIED')
        return int(count)

    def snapshots(self, volume_id):
        """Read one bounded page; missing XML needs an independently verified zero.

        Native QuTS hero may omit SnapshotList for a zero/failed enumeration.
        The success code alone is not proof that no snapshots exist.
        """
        root = self._read_inventory(volume_id, {'snapshot_list': '1', 'start': '0', 'end': '99'})
        listing = root.find('SnapshotList')
        if listing is None:
            if self.snapshot_count(volume_id) == 0:
                return []
            raise QnapApiError('QNAP_SNAPSHOT_SCHEMA_UNVERIFIED')
        nodes = listing.findall('row')
        if len(nodes) >= 100:
            raise QnapApiError('QNAP_SNAPSHOT_PAGE_LIMIT')
        rows = []
        identifiers = set()
        for node in nodes:
            identifier = node.findtext('snapshot_id', '')
            name = node.findtext('snapshot_name', '')
            if (not re.fullmatch(r'[1-9][0-9]{0,19}', identifier)
                    or identifier in identifiers or not name or len(name) > 256
                    or any(ord(char) < 32 for char in name)):
                raise QnapApiError('QNAP_SNAPSHOT_SCHEMA_UNVERIFIED')
            declared_volume = node.findtext('volume_id')
            if declared_volume is not None and declared_volume != str(volume_id):
                raise QnapApiError('QNAP_SNAPSHOT_VOLUME_MISMATCH')
            identifiers.add(identifier)
            rows.append({'id': identifier, 'name': name})
        return rows

    def forget_session(self):
        """Drop this client's session reference; server expiry remains server-owned."""
        self._session = None


# One-off owner procedure. The QNAP transport above is identical to Preview 3.
import argparse
import errno
from pathlib import PurePosixPath
import signal
import subprocess
import sys
import time

DATASET = 'zpool1/zfs530'
TARGET = DATASET + '@snapshot47'
MANUAL = DATASET + '@before-PCC-PREVIEW3-restore'
NATIVE_NAME = 'pcc-backup-927e598b120f4cabadfc72bf99677c58'
CERTIFICATE = '/etc/stunnel/stunnel.pem'


class Stop(RuntimeError):
    pass


class TerminalUnavailable(Stop):
    """A terminal can be rejected before a secret is read."""


def terminal_call(source, stage, function, *args, failure=Stop):
    try:
        return function(*args)
    except OSError as error:
        code = error.args[0] if error.args else None
        name = errno.errorcode.get(code, 'UNKNOWN')
        raise failure(f'{source}: {stage} ({name}).') from None


STTY_COMMANDS = (('/bin/stty',), ('/usr/bin/stty',), ('/sbin/stty',), ('/usr/sbin/stty',),
                 ('/bin/busybox', 'stty'), ('/usr/bin/busybox', 'stty'), ('/sbin/busybox', 'stty'))
PROMPT_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT,
                  signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU)
HIDDEN_FLAGS = {'-echo', '-echonl'}


def find_stty():
    for command in STTY_COMMANDS:
        if os.path.isfile(command[0]) and os.access(command[0], os.X_OK):
            return command
    raise Stop('Brak wykonywalnego stty w katalogach systemowych.')


def stty(command, fd, source, stage, *options, failure=Stop):
    context = f'{source}, {" ".join(command)}: {stage}'
    try:
        result = subprocess.run((*command, *options), stdin=fd, capture_output=True, timeout=5,
                                env={'LC_ALL': 'C', 'COLUMNS': '80'})
    except subprocess.TimeoutExpired:
        raise failure(f'{context}: przekroczono limit czasu.') from None
    except OSError as error:
        name = errno.errorcode.get(error.errno, 'UNKNOWN')
        raise failure(f'{context} ({name}).') from None
    if result.returncode:
        raise failure(f'{context}: kod wyjścia {result.returncode}.')
    return result.stdout


def verify_stty(command, fd, source, stage, required):
    state = stty(command, fd, source, stage, '-a')
    flags = set(re.split(rb'[;\s]+', state))
    wanted = {flag.encode('ascii') for flag in required}
    opposites = {flag[1:] if flag.startswith(b'-') else b'-' + flag for flag in wanted}
    if not wanted <= flags or opposites & flags:
        raise Stop(f'{source}: {stage}: nie potwierdzono oczekiwanych flag terminala.')
    return state


def discard_input(command, fd, source):
    # Noncanonical min=0,time=0 makes read return immediately once the queue is empty.
    # Verify the mode and both numeric fields before reading even one byte.
    stty(command, fd, source, 'ustawienie trybu czyszczenia wejścia',
         '-echo', '-echonl', '-icanon', 'min', '0', 'time', '0')
    state = verify_stty(command, fd, source, 'weryfikacja trybu czyszczenia wejścia',
                        HIDDEN_FLAGS | {'-icanon'})
    for field in (b'min', b'time'):
        if re.findall(rb'(?<![\w-])' + field + rb'\s*=\s*(\d+)', state) != [b'0']:
            raise Stop(f'{source}: stty nie potwierdziło parametrów nieblokującego odczytu.')
    for _ in range(16):
        try:
            if not os.read(fd, 4096):
                return
        except BlockingIOError:
            return
        except OSError as error:
            name = errno.errorcode.get(error.errno, 'UNKNOWN')
            raise Stop(f'{source}: czyszczenie kolejki wejściowej ({name}).') from None
    raise Stop(f'{source}: kolejka wejściowa nie została opróżniona w limicie.')


def read_secret_on_terminal(command, fd, source, prompt):
    try:
        foreground = os.tcgetpgrp(fd)
    except OSError as error:
        if error.errno != errno.ENOTTY:
            name = errno.errorcode.get(error.errno, 'UNKNOWN')
            raise TerminalUnavailable(f'{source}: odczyt grupy terminala ({name}).') from None
        # Sudo can pass a usable PTY even without a controlling terminal.
    else:
        if foreground != os.getpgrp():
            raise TerminalUnavailable(f'{source}: proces nie jest w grupie pierwszoplanowej.')
    saved = stty(command, fd, source, 'zapis ustawień terminala', '-g',
                 failure=TerminalUnavailable).strip()
    if not re.fullmatch(rb'[0-9A-Fa-f]+(?::[0-9A-Fa-f]+)+', saved) or len(saved) > 1024:
        raise TerminalUnavailable(f'{source}: nieobsługiwany format stty -g.')

    mask = signal.pthread_sigmask(signal.SIG_BLOCK, PROMPT_SIGNALS)
    try:
        discard_input(command, fd, source)
        stty(command, fd, source, 'ustawienie ukrytego trybu liniowego',
             '-echo', '-echonl', 'icanon', 'isig', 'icrnl', '-igncr', '-inlcr')
        verify_stty(command, fd, source, 'weryfikacja ukrytego trybu liniowego',
                    HIDDEN_FLAGS | {'icanon', 'isig', 'icrnl', '-igncr', '-inlcr'})
        if prompt is None:
            return f'{source}, {" ".join(command)}'
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        print(prompt, end='', file=sys.stderr, flush=True)
        data = terminal_call(source, 'odczyt ukrytego pola', os.read, fd, 4096)
    finally:
        signal.pthread_sigmask(signal.SIG_BLOCK, PROMPT_SIGNALS)
        try:
            try:
                discard_input(command, fd, source)
            finally:
                stty(command, fd, source, 'przywrócenie ustawień terminala', saved.decode('ascii'))
                restored = stty(command, fd, source, 'sprawdzenie przywrócenia ustawień', '-g').strip()
                if restored != saved:
                    raise Stop(f'{source}: terminal nie potwierdził przywrócenia ustawień.')
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)

    print(file=sys.stderr, flush=True)
    if not data.endswith(b'\n') or len(data) >= 4096:
        raise Stop('Ukryte pole przerwane albo przekroczono limit terminala.')
    try:
        return data[:-1].decode('utf-8')
    except UnicodeDecodeError:
        raise Stop('Ukryte pole zawiera niepoprawne dane UTF-8.') from None


def read_secret(prompt):
    if not callable(getattr(signal, 'pthread_sigmask', None)):
        raise Stop('Python nie udostępnia maskowania sygnałów niezbędnego do przywracania terminala.')
    command = find_stty()

    def interrupted(signum, _frame):
        raise Stop(f'Przerwano odczyt ukrytego pola ({signal.Signals(signum).name}).')

    previous = {}
    try:
        for signum in PROMPT_SIGNALS:
            previous[signum] = signal.signal(signum, interrupted)
        try:
            return read_secret_on_terminal(command, 0, 'stdin', prompt)
        except TerminalUnavailable as error:
            first_error = str(error)
        try:
            tty = terminal_call('/dev/tty', 'otwarcie terminala sterującego',
                                os.open, '/dev/tty', os.O_RDWR | os.O_NOCTTY,
                                failure=TerminalUnavailable)
            try:
                selected = read_secret_on_terminal(command, tty, '/dev/tty', prompt)
                if prompt is None:
                    print(first_error, file=sys.stderr)
                return selected
            finally:
                os.close(tty)
        except TerminalUnavailable as error:
            raise Stop(f'Brak bezpiecznego wejścia. {first_error} {error}') from None
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def read(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=20, check=False)
    if result.returncode:
        raise Stop('Nie powiódł się odczyt przez ' + PurePosixPath(args[0]).name)
    return result.stdout


def volume_id():
    fields = read('/sbin/zfs', 'list', '-H', '-t', 'filesystem', '-o', 'name,mountpoint',
                  DATASET).strip().split('\t')
    if (len(fields) != 2 or fields[0] != DATASET or not fields[1].startswith('/')
            or fields[1] == '/' or not os.path.isdir(fields[1])):
        raise Stop('Nie potwierdzono punktu montowania datasetu')
    mount = fields[1]
    value = read('/sbin/snapshot_util', 'get_volume_id', mount).strip()
    if not re.fullmatch(r'[1-9][0-9]{0,9}', value):
        raise Stop('Nie potwierdzono identyfikatora woluminu QNAP')
    return int(value)


def zfs_inventory():
    result = {}
    data = read('/sbin/zfs', 'list', '-H', '-p', '-t', 'snapshot', '-o', 'name,guid', '-r', DATASET)
    for line in data.splitlines():
        name, guid = line.split('\t')
        if name.startswith(DATASET + '/'):
            continue
        if not name.startswith(DATASET + '@') or not re.fullmatch(r'[0-9]{1,20}', guid) or name in result:
            raise Stop('Nieoczekiwana odpowiedź inwentarza ZFS')
        result[name] = guid
    return result


def native_inventory(api, volume):
    rows = api.snapshots(volume)
    if len(rows) >= 99 or len(rows) != api.snapshot_count(volume):
        raise Stop('Lista i licznik QNAP różnią się albo lista może być niepełna')
    return {row['id']: row['name'] for row in rows}


def inspect(api, volume, expected_id, expected_guid):
    native, zfs = native_inventory(api, volume), zfs_inventory()
    matches = [key for key, name in native.items() if name == NATIVE_NAME]
    if len(matches) != 1 or TARGET not in zfs or MANUAL not in zfs:
        raise Stop('Brak jednoznacznej nazwy QNAP lub którejś z dwóch wskazanych migawek ZFS')
    if matches[0] != expected_id or zfs[TARGET] != expected_guid:
        raise Stop('Identyfikator QNAP lub GUID ZFS nie odpowiada wcześniejszemu odczytowi')
    properties = dict(line.split('\t') for line in read(
        '/sbin/zfs', 'get', '-H', '-p', '-o', 'property,value',
        'guid,userrefs,clones,defer_destroy', TARGET).splitlines())
    # QuTS hero can return a blank value where OpenZFS returns '-'.
    if properties.get('clones') == '':
        properties['clones'] = '-'
    if properties != {'guid': expected_guid, 'userrefs': '0', 'clones': '-', 'defer_destroy': 'off'}:
        raise Stop('Zmieniły się właściwości migawki albo ma ona klony, blokady lub oczekujące usunięcie')
    return native, zfs


def remove_and_confirm(api, volume, native, zfs, identifier):
    expected_native = {key: name for key, name in native.items() if key != identifier}
    expected_zfs = {name: guid for name, guid in zfs.items() if name != TARGET}
    if not isinstance(api._session, str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,128}', api._session):
        raise Stop('Brak potwierdzonej sesji QNAP')
    try:
        reply = api._exchange_xml('GET', '/cgi-bin/disk/snapshot.cgi', {
            'func': 'del_snapshots', 'snapshotID': identifier, 'sid': api._session,
        })
        if reply.findtext('authPassed') != '1' or reply.findtext('result', '').strip() != '0':
            print('API nie potwierdziło zlecenia. Sprawdzam oba inwentarze, bez ponawiania.')
    except QnapApiError:
        print('Brak potwierdzenia API. Sprawdzam oba inwentarze, bez ponawiania.')
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        current_native, current_zfs = native_inventory(api, volume), zfs_inventory()
        if current_native not in (native, expected_native) or current_zfs not in (zfs, expected_zfs):
            raise Stop('Wykryto inną zmianę w inwentarzu. Zlecenie mogło zostać przyjęte. Nie ponawiaj.')
        if current_native == expected_native and current_zfs == expected_zfs:
            print('Potwierdzono usunięcie migawki PCC w QNAP i ZFS.')
            print('Migawka ręczna i pozostałe pozycje w obu sprawdzanych inwentarzach mają te same identyfikatory.')
            return
        time.sleep(2)
    raise Stop('Nie potwierdzono usunięcia w obu inwentarzach. Nie ponawiaj zlecenia.')


def main():
    parser = argparse.ArgumentParser(description='Kontrola i opcjonalne usunięcie wyłącznie migawki PCC snapshot47.')
    parser.add_argument('--qnap-id', help='ID z zapisu CREATED w logu tej kopii')
    parser.add_argument('--zfs-guid', help='GUID migawki snapshot47 z odczytu ZFS')
    parser.add_argument('--delete-pcc', action='store_true', help='Wyślij jedno zlecenie po potwierdzeniu na terminalu')
    parser.add_argument('--check-terminal', action='store_true', help='Sprawdź echo i przywrócenie ustawień bez odczytu hasła i bez połączenia z API')
    args = parser.parse_args()
    if args.check_terminal:
        if args.qnap_id is not None or args.zfs_guid is not None or args.delete_pcc:
            parser.error('--check-terminal działa samodzielnie')
        source = read_secret(None)
        print(f'{source}: echo wyłączone i zweryfikowane. Przywrócono ustawienia terminala.')
        return
    if args.qnap_id is None or args.zfs_guid is None:
        parser.error('Wymagane są --qnap-id i --zfs-guid')
    if not re.fullmatch(r'[1-9][0-9]{0,19}', args.qnap_id) or not re.fullmatch(r'[1-9][0-9]{0,19}', args.zfs_guid):
        parser.error('Identyfikatory muszą być dodatnimi liczbami dziesiętnymi')
    if os.geteuid() != 0 or not all(os.isatty(fd) for fd in (0, 1)):
        raise Stop('Wymagany jest interaktywny terminal SSH i odczyt w kontekście sudo')
    volume = volume_id()
    # The transport loads the root-owned certificate and pins its public leaf for each exchange.
    api = QnapLocalReadOnlyApi(443, local_certificate_path=CERTIFICATE)
    submitted = False
    try:
        api.login(input('Nazwa administratora QNAP: ').strip(),
                  read_secret('Hasło QNAP: '),
                  security_code_provider=lambda: read_secret('Kod TOTP: '))
        native, zfs = inspect(api, volume, args.qnap_id, args.zfs_guid)
        print(f'QNAP volumeID={volume}, snapshotID={args.qnap_id}, nazwa={NATIVE_NAME}')
        print(f'ZFS={TARGET}, GUID={args.zfs_guid}')
        if not args.delete_pcc:
            print('Kontrola zakończona. Brak zlecenia usunięcia.')
            return
        if input('Wpisz dokładnie USUN SNAPSHOT47: ') != 'USUN SNAPSHOT47':
            raise Stop('Brak potwierdzenia usunięcia')
        if volume_id() != volume or inspect(api, volume, args.qnap_id, args.zfs_guid) != (native, zfs):
            raise Stop('Stan po potwierdzeniu uległ zmianie')
        submitted = True
        remove_and_confirm(api, volume, native, zfs, args.qnap_id)
    except (QnapApiError, Stop, KeyboardInterrupt, EOFError, OSError, ValueError, subprocess.SubprocessError):
        if submitted:
            print('Zlecenie mogło już zostać wysłane. Dalsze kroki ogranicz do odczytu.')
        raise
    finally:
        api.forget_session()


if __name__ == '__main__':
    try:
        main()
    except Stop as error:
        raise SystemExit(str(error)) from None
    except QnapApiError as error:
        raise SystemExit(str(error)) from None
    except (KeyboardInterrupt, EOFError, OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit('Przerwano procedurę lub odczyt danych. Sprawdź inwentarze przed dalszymi krokami.') from None
