"""Cross-platform, in-memory desktop installer for the full TrueNAS app."""
import base64
import codecs
import hashlib
import ipaddress
import json
from pathlib import Path
import queue
import re
import shlex
import socket
import ssl
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import webbrowser

import paramiko

PREFIX = 'PCC_SETUP_EVENT:'
IMAGE_ARCHIVE = 'PlexConfigControl-images.tar.gz'
PAYLOAD_FILES = {'en': 'PlexConfigControl_Installer.py', 'pl': 'PlexConfigControl_Instalator.py'}
STAGES = {
    'VERIFY_PACKAGE': ('Checking installer files', 'Sprawdzanie plików instalatora'),
    'CONNECT': ('Connecting to TrueNAS', 'Łączenie z TrueNAS'),
    'UPLOAD': ('Sending the installer', 'Przesyłanie instalatora'),
    'CHECK_REQUIREMENTS': ('Checking requirements', 'Sprawdzanie wymagań'),
    'BUILD_PANEL': ('Building the panel image', 'Budowanie obrazu panelu'),
    'BUILD_WORKER': ('Building the backup worker', 'Budowanie obrazu wykonującego kopie'),
    'IMPORT_IMAGES': ('Importing verified application images', 'Importowanie zweryfikowanych obrazów aplikacji'),
    'UPLOAD_IMAGES': ('Sending application images', 'Przesyłanie obrazów aplikacji'),
    'CHECK_RUNTIME': ('Checking Plex compatibility', 'Sprawdzanie zgodności z Plexem'),
    'REGISTER_APP': ('Installing in TrueNAS Apps', 'Instalowanie w TrueNAS Apps'),
    'UNINSTALL_CHECK': ('Checking PCC resource ownership', 'Sprawdzanie własności zasobów PCC'),
    'UNINSTALL_CONFIRM': ('Confirm complete uninstall', 'Potwierdź całkowitą deinstalację'),
    'UNINSTALL_REMOVE': ('Stopping PCC and removing its app resources', 'Zatrzymywanie PCC i usuwanie zasobów aplikacji'),
    'UNINSTALL_CLEANUP': ('Removing remaining PCC resources', 'Usuwanie pozostałych zasobów PCC'),
    'VERIFY_APP': ('Waiting for the application to be ready', 'Sprawdzanie gotowości aplikacji'),
}


class SetupError(Exception):
    pass


class Cancelled(Exception):
    pass


def image_path(executable, platform):
    if platform == 'darwin':
        return executable.parent.parent / 'Resources' / IMAGE_ARCHIVE
    return Path(__file__).resolve().parent / 'payload' / IMAGE_ARCHIVE


def verify_resources(language, payload_dir, image, *, cancelled, images_only=False):
    try:
        proof = json.loads((payload_dir / 'local-resources.json').read_text(encoding='utf-8'))
        resources = [(payload_dir / name, proof['installers'][name]) for name in PAYLOAD_FILES.values()]
        if images_only:
            resources = [(image, proof['images']['sha256'])]
        elif image is not None:
            resources.append((image, proof['images']['sha256']))
        for path, expected in resources:
            checksum = hashlib.sha256()
            with path.open('rb') as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    if cancelled.is_set():
                        raise Cancelled()
                    checksum.update(chunk)
            if checksum.hexdigest() != expected:
                raise SetupError('DAMAGED_PAYLOAD')
    except FileNotFoundError as error:
        raise SetupError('MISSING_PAYLOAD') from error
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SetupError('DAMAGED_PAYLOAD') from error
    return payload_dir / PAYLOAD_FILES[language]


def classify_prompt(event):
    text = event.get('message', '')
    if event.get('confirmation'):
        return 'confirmation'
    if event.get('choices'):
        return event.get('input_kind','dataset')
    if event.get('secret'):
        return 'password-confirm' if re.search('Powtórz|Repeat|Confirm', text) else 'panel-password'
    if re.search('folder|Folder', text):
        return 'folder'
    if re.search('IPv4', text):
        return 'ip'
    return text


def split_events(buffer):
    lines = buffer.split('\n')
    return lines[:-1], lines[-1]


def prompt_feedback(event):
    """Keep a rejected entry's explanation beside its input field."""
    lines = event.get('context', '').splitlines()
    if not lines:
        return ''
    last = lines[-1].strip()
    prefixes = ('Hasło nie może', 'Hasło musi mieć', 'Hasła się różnią.', 'Hasło jest za długie.',
                'Wpisz poprawną nazwę folderu,', 'Nie można użyć folderu kopii:', 'Podaj poprawny adres IPv4',
                'The password must', 'The passwords do not match.',
                'The password is too long.', 'Enter a valid folder name', 'Cannot reuse the backup folder:',
                'Enter a valid IPv4')
    if last.startswith(prefixes) or ('Folder ' in last and
            ('już istnieje. Wpisz inną nazwę.' in last or 'already exists. Enter another name.' in last)):
        return last
    return ''


class TrustHost(paramiko.MissingHostKeyPolicy):
    def __init__(self, ask, approved):
        self.ask = ask
        self.approved = approved

    def missing_host_key(self, client, hostname, key):
        fingerprint = 'SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')
        identity = (hostname, key.get_name(), fingerprint)
        if identity not in self.approved:
            answer = self.ask({'type': 'host-key', 'host': hostname, 'fingerprint': fingerprint})
            if answer != 'yes':
                raise Cancelled()
            self.approved.add(identity)
        client.get_host_keys().add(hostname, key.get_name(), key)


def desktop_public_roots():
    """Public certificates only. The NAS selects/verifies the issuer of its SSH-authenticated certificate."""
    bundles=[]
    if sys.platform=='darwin':
        import subprocess
        for keychain in (None,'/Library/Keychains/System.keychain','/System/Library/Keychains/SystemRootCertificates.keychain'):
            try:
                result=subprocess.run(['security','find-certificate','-a','-p']+([keychain] if keychain else []),capture_output=True,text=True,timeout=10)
                if result.returncode==0 and len(result.stdout.encode())<=2097152:bundles.append(result.stdout)
            except (OSError,subprocess.TimeoutExpired):pass
    elif sys.platform=='win32':
        for store in ('ROOT','CA'):
            try:
                bundles.extend(ssl.DER_cert_to_PEM_cert(cert) for cert,encoding,trust in ssl.enum_certificates(store) if encoding=='x509_asn')
            except OSError:pass
    else:
        for name in ('/etc/ssl/certs/ca-certificates.crt','/etc/pki/tls/certs/ca-bundle.crt'):
            try:
                path=Path(name)
                if path.is_file() and path.stat().st_size<=2097152:bundles.append(path.read_text())
            except OSError:pass
    result='\n'.join(dict.fromkeys(cert for bundle in bundles for cert in re.findall(r'-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+?-----END CERTIFICATE-----',bundle)))
    return result if len(result.encode())<=2097152 else ''

class Installer:
    def __init__(self, event_queue, cancelled, approved, credentials):
        self.events = event_queue
        self.cancelled = cancelled
        self.approved = approved
        self.credentials = credentials

    def event(self, kind, **values):
        self.events.put({'type': kind, **values})

    def ask(self, event):
        response = queue.Queue(maxsize=1)
        self.events.put({**event, 'response': response})
        while not self.cancelled.is_set():
            try:
                answer = response.get(timeout=.2)
                if answer is None:
                    raise Cancelled()
                return answer
            except queue.Empty:
                pass
        raise Cancelled()

    def connect(self, host, user):
        client = paramiko.SSHClient()
        known = Path.home() / '.ssh' / 'known_hosts'
        if known.is_file():
            client.load_system_host_keys(str(known))
        client.set_missing_host_key_policy(TrustHost(self.ask, self.approved))
        options = dict(hostname=host, username=user, timeout=15, auth_timeout=30, banner_timeout=15)
        try:
            client.connect(**options)
        except paramiko.SSHException as error:
            if not isinstance(error, paramiko.AuthenticationException) and str(error) != 'No authentication methods available':
                raise
            client.close()
            password = self.credentials.get('password') or self.ask({'type': 'ssh-password'})
            try:
                client.connect(**options, password=password, allow_agent=False, look_for_keys=False)
                self.credentials['password'] = password
            except paramiko.AuthenticationException:
                self.credentials.clear()
                raise
            finally:
                password = None
        return client

    def run(self, host, user, language, *, qualify_images=False):
        client = None
        channel = None
        remote = None
        try:
            self.event('stage', code='VERIFY_PACKAGE')
            image = getattr(self, 'test_image', None) or image_path(Path(sys.executable).absolute(), sys.platform)
            payload = verify_resources(
                language, Path(__file__).resolve().parent / 'payload', image if qualify_images else None,
                cancelled=self.cancelled)
            self.event('stage', code='CONNECT')
            client = self.connect(host, user)
            _, stdout, _ = client.exec_command('umask 077; mktemp -d /var/tmp/pcc-gui.XXXXXXXX', timeout=15)
            remote = stdout.read(256).decode().strip()
            if stdout.channel.recv_exit_status() or not re.fullmatch(r'/var/tmp/pcc-gui\.[A-Za-z0-9]{8}', remote):
                raise SetupError('TEMP_DIRECTORY')
            self.event('stage', code='UPLOAD')
            self.upload(client, payload, remote + '/setup.py')
            channel = client.get_transport().open_session(timeout=15)
            channel.get_pty(term='dumb', width=120, height=40)
            path = shlex.quote(remote + '/setup.py')
            try:ipaddress.ip_address(host);api_host=''
            except ValueError:
                if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}',host):raise SetupError('CONNECTION')
                api_host=' --api-host '+shlex.quote(host)
            channel.exec_command(
                'stty -echo -icanon min 1 time 0 && sudo -S -p PCC_SUDO_PASSWORD: -- python3 ' + path
                + api_host + ' --desktop --gui --ssh-connection $SSH_CONNECTION')
            channel.settimeout(.2)
            buffer = ''
            decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
            last_output = time.monotonic()
            last_error = ''
            panel_url = None
            uninstalled = False
            selected_uninstall = False
            sudo_attempts = 0
            while True:
                if self.cancelled.is_set():
                    raise Cancelled()
                try:
                    chunk = channel.recv(16384)
                except socket.timeout:
                    if channel.exit_status_ready():
                        break
                    if time.monotonic() - last_output > (360 if selected_uninstall else 1200):
                        raise SetupError('TIMEOUT')
                    continue
                if not chunk:
                    break
                last_output = time.monotonic()
                buffer += decoder.decode(chunk)
                if 'PCC_SUDO_PASSWORD:' in buffer:
                    before, buffer = buffer.split('PCC_SUDO_PASSWORD:', 1)
                    sudo_attempts += 1
                    if sudo_attempts > 3:
                        raise SetupError('SUDO_AUTH')
                    password = self.credentials.get('password') if sudo_attempts == 1 else None
                    if password is None:
                        password = self.ask({'type': 'sudo-password', 'again': sudo_attempts > 1})
                    channel.sendall((password + '\n').encode())
                    password = None
                lines, buffer = split_events(buffer)
                for line in lines:
                    line = line.strip('\r')
                    if line.startswith(PREFIX):
                        event = json.loads(line[len(PREFIX):])
                        if event.get('type') == 'trust_candidates':
                            from_sources=desktop_public_roots()
                            channel.settimeout(15)
                            try:channel.sendall((json.dumps({'answer':base64.b64encode(from_sources.encode()).decode('ascii')})+'\n').encode())
                            finally:channel.settimeout(.2)
                        elif event.get('type') == 'images':
                            if selected_uninstall:
                                raise SetupError('INSTALL_FAILED')
                            channel.settimeout(15)
                            verify_resources(language, payload.parent, image, cancelled=self.cancelled, images_only=True)
                            self.send_images(client, remote, image)
                            channel.sendall(b'{"images":true}\n')
                            channel.settimeout(.2)
                            last_output = time.monotonic()
                        elif event.get('type') == 'uninstalled':
                            uninstalled = True
                        elif event.get('type') == 'prompt':
                            answer = self.ask(event)
                            if event.get('input_kind') == 'action':
                                selected_uninstall = answer == 'odinstaluj'
                            channel.settimeout(15)
                            try:
                                channel.sendall((json.dumps({'answer': answer}, ensure_ascii=False) + '\n').encode())
                            finally:
                                channel.settimeout(.2)
                            last_output = time.monotonic()
                            answer = None
                        elif event.get('type') == 'stage':
                            self.events.put(event)
                    else:
                        url = re.search(r'https://([0-9]{1,3}\.){3}[0-9]{1,3}:\d{4,5}', line)
                        if url:
                            panel_url = url[0]
                        if line.startswith(('Przerwano:', 'Stopped:', 'ERROR:')):
                            last_error = line[:600]
                if len(buffer) > 65536:
                    buffer = buffer[-8192:]
            exit_deadline = time.monotonic() + 15
            while not channel.exit_status_ready():
                if self.cancelled.wait(.1):
                    raise Cancelled()
                if time.monotonic() >= exit_deadline:
                    raise SetupError('TIMEOUT')
            status = channel.recv_exit_status()
            if status != 0:
                raise SetupError(last_error or 'INSTALL_FAILED')
            if uninstalled:
                self.event('uninstalled')
            elif panel_url:
                self.event('complete', url=panel_url)
            else:
                raise SetupError('NO_PANEL_URL')
        except Cancelled:
            self.event('cancelled')
        except paramiko.BadHostKeyException:
            self.event('failure', error='HOST_KEY_CHANGED')
        except paramiko.AuthenticationException:
            self.event('failure', error='SSH_AUTH')
        except (OSError, paramiko.SSHException):
            self.event('failure', error='CONNECTION')
        except Exception as error:
            self.event('failure', error=str(error) if isinstance(error, SetupError) else 'INSTALL_FAILED')
        finally:
            if channel is not None:
                channel.close()
            if client is not None:
                if remote and re.fullmatch(r'/var/tmp/pcc-gui\.[A-Za-z0-9]{8}', remote):
                    try:
                        _, result, _ = client.exec_command('rm -f -- ' + remote + '/setup.py ' + remote
                                                           + '/PlexConfigControl-images.tar.gz; rmdir -- ' + remote, timeout=10)
                        deadline = time.monotonic() + 10
                        while not result.channel.exit_status_ready() and time.monotonic() < deadline:
                            time.sleep(.1)
                        result.channel.close()
                    except Exception:
                        pass
                client.close()


    def upload(self, client, local, destination):
        def progress(sent, total):
            if self.cancelled.is_set():
                raise Cancelled()

        progress(0, 0)
        with client.open_sftp() as sftp:
            sftp.get_channel().settimeout(30)
            sftp.open(destination, 'wx').close()
            sftp.chmod(destination, 0o600)
            sftp.put(str(local), destination, callback=progress)

    def send_images(self, client, remote, image):
        self.event('stage', code='UPLOAD_IMAGES')
        self.upload(client, image, remote + '/' + image.name)


class SetupWindow:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.cancelled = threading.Event()
        self.approved_hosts = set()
        self.credentials = {}
        self.identity = None
        self.values = {}
        self.pending = None
        self.closing = False
        self.worker_thread = None
        self.busy = False
        self.panel_url = None
        self.language = tk.StringVar(value='English')
        self.host = tk.StringVar()
        self.user = tk.StringVar()
        self.prompt_value = tk.StringVar()
        self.repeated_password = tk.StringVar()
        self.uninstall_confirmed = False
        root.title('PlexConfigControl 1.6.7 TrueNAS Scale Preview 10')
        root.geometry('660x530')
        root.minsize(620, 500)
        style = ttk.Style(root)
        style.configure('Title.TLabel', font=('TkDefaultFont', 20, 'bold'))
        style.configure('Subtitle.TLabel', font=('TkDefaultFont', 11))
        style.configure('Error.TLabel', foreground='#b00020')
        outer = ttk.Frame(root, padding=26)
        outer.pack(fill='both', expand=True)
        ttk.Label(outer, text='PlexConfigControl', style='Title.TLabel').pack(anchor='w')
        self.subtitle = ttk.Label(outer, style='Subtitle.TLabel')
        self.subtitle.pack(anchor='w', pady=(5, 18))
        self.language_box = ttk.Combobox(outer, textvariable=self.language, state='readonly', values=('English', 'Polski'), width=18)
        self.language_box.pack(anchor='e')
        self.language_box.bind('<<ComboboxSelected>>', lambda _: self.translate())
        self.connection = ttk.Frame(outer)
        self.connection.pack(fill='x', pady=10)
        self.host_label = ttk.Label(self.connection)
        self.host_label.grid(row=0, column=0, sticky='w', pady=6)
        ttk.Entry(self.connection, textvariable=self.host, width=34).grid(row=0, column=1, sticky='ew', padx=(16, 0))
        self.user_label = ttk.Label(self.connection)
        self.user_label.grid(row=1, column=0, sticky='w', pady=6)
        ttk.Entry(self.connection, textvariable=self.user, width=34).grid(row=1, column=1, sticky='ew', padx=(16, 0))
        self.connection.columnconfigure(1, weight=1)
        self.stage = ttk.Label(outer, wraplength=590)
        self.stage.pack(anchor='w', pady=(10, 8))
        self.progress = ttk.Progressbar(outer, mode='indeterminate')
        self.progress.pack(fill='x')
        self.prompt = ttk.Frame(outer)
        self.prompt.pack(fill='both', expand=True, pady=18)
        self.prompt_label = ttk.Label(self.prompt, wraplength=590)
        self.prompt_label.pack(anchor='w', pady=(0, 8))
        self.field = ttk.Entry(self.prompt, textvariable=self.prompt_value)
        self.repeat_label = ttk.Label(self.prompt)
        self.repeat_field = ttk.Entry(self.prompt, textvariable=self.repeated_password, show='•')
        self.password_error = ttk.Label(self.prompt, style='Error.TLabel')
        for variable in (self.prompt_value, self.repeated_password):
            variable.trace_add('write', lambda *_: self.check_password_pair())
        self.choice = ttk.Combobox(self.prompt, textvariable=self.prompt_value, state='readonly')
        self.note = ttk.Label(outer, wraplength=590)
        self.note.pack(anchor='w', pady=(0, 12))
        self.buttons = ttk.Frame(outer)
        self.buttons.pack(fill='x')
        self.close_button = ttk.Button(self.buttons, command=self.close)
        self.close_button.pack(side='left')
        self.primary = ttk.Button(self.buttons, command=self.start)
        self.primary.pack(side='right')
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.bind('<Return>', lambda _: self.primary.invoke() if str(self.primary['state']) != 'disabled' else None)
        self.translate()
        root.after(80, self.poll)

    def tx(self, en, pl):
        return pl if self.language.get() == 'Polski' else en

    def translate(self):
        self.subtitle.config(text=self.tx('Install or update your TrueNAS application', 'Zainstaluj lub zaktualizuj aplikację na TrueNAS'))
        self.host_label.config(text=self.tx('TrueNAS address', 'Adres TrueNAS'))
        self.user_label.config(text=self.tx('TrueNAS username', 'Użytkownik TrueNAS'))
        self.close_button.config(text=self.tx('Close', 'Zamknij'))
        if not self.busy:
            self.primary.config(text=self.tx('Open panel', 'Otwórz panel') if self.panel_url else self.tx('Connect', 'Połącz'))
        if not self.busy and not self.panel_url:
            self.stage.config(text=self.tx('Enter the NAS address and your administrator username.', 'Wpisz adres NAS i nazwę użytkownika z uprawnieniami administratora.'))

    def start(self):
        if self.busy:
            return
        host, user = self.host.get().strip(), self.user.get().strip()
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', host) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*', user):
            self.note.config(text=self.tx('Enter a valid NAS address and username.', 'Wpisz poprawny adres NAS i nazwę użytkownika.'))
            return
        if self.identity != (host, user):
            self.credentials.clear()
            self.identity = (host, user)
        self.busy = True
        self.language_box.config(state='disabled')
        self.primary.config(command=self.start)
        self.panel_url = None
        self.uninstall_confirmed = False
        self.cancelled.clear()
        self.note.config(text='')
        self.prompt_label.config(text='')
        self.field.pack_forget()
        self.choice.pack_forget()
        self.primary.config(state='disabled')
        self.progress.start(12)
        language = 'pl' if self.language.get() == 'Polski' else 'en'
        worker = Installer(self.events, self.cancelled, self.approved_hosts, self.credentials)
        self.worker_thread = threading.Thread(target=worker.run, args=(host, user, language), daemon=True)
        self.worker_thread.start()

    def poll(self):
        if self.closing:
            if self.worker_thread is None or not self.worker_thread.is_alive():
                self.destroy()
            else:
                self.root.after(80, self.poll)
            return
        try:
            while True:
                self.handle(self.events.get_nowait())
        except queue.Empty:
            pass
        self.root.after(80, self.poll)

    def handle(self, event):
        kind = event['type']
        if kind == 'stage':
            pair = STAGES.get(event.get('code'), ('Working…', 'Pracuję…'))
            self.stage.config(text=self.tx(*pair))
            if event.get('code', '').startswith('UNINSTALL_'):
                self.note.config(text=self.tx('Plex data, archives and logs will be preserved.', 'Dane Plex, archiwa i logi zostaną zachowane.'))
            else:
                self.note.config(text=self.tx('Please keep this window open. The first installation can take several minutes.', 'Pozostaw to okno otwarte. Pierwsza instalacja może potrwać kilka minut.'))
        elif kind in ('prompt', 'ssh-password', 'sudo-password', 'host-key'):
            self.show_prompt(event)
        elif kind == 'uninstalled':
            self.finish()
            self.stage.config(text=self.tx('PlexConfigControl was removed.', 'PlexConfigControl został usunięty.'))
            self.note.config(text=self.tx('Plex data, archives and user logs were preserved.',
                                         'Dane Plexa, archiwa i logi użytkownika zostały zachowane.'))
            self.primary.config(text=self.tx('Connect', 'Połącz'), state='normal', command=self.start)
        elif kind == 'complete':
            self.finish()
            self.panel_url = event['url']
            self.stage.config(text=self.tx('PlexConfigControl is ready.', 'PlexConfigControl jest gotowy.'))
            self.note.config(text=self.panel_url)
            self.primary.config(text=self.tx('Open panel', 'Otwórz panel'), state='normal', command=lambda: webbrowser.open(self.panel_url))
        elif kind in ('failure', 'cancelled'):
            self.finish()
            code = event.get('error', 'CANCELLED')
            messages = {
                'HOST_KEY_CHANGED': ('The server key changed. Verify the TrueNAS SSH key before trying again.', 'Klucz serwera zmienił się. Sprawdź klucz SSH TrueNAS przed ponownym połączeniem.'),
                'SSH_AUTH': ('SSH login failed. Check your TrueNAS username and password.', 'Logowanie SSH nie powiodło się. Sprawdź użytkownika i hasło TrueNAS.'),
                'CONNECTION': ('Could not connect. Check the NAS address and whether SSH is enabled.', 'Nie udało się połączyć. Sprawdź adres NAS i czy usługa SSH jest włączona.'),
                'DAMAGED_PAYLOAD': ('Installer files could not be verified. Download and extract the ZIP again.', 'Nie udało się zweryfikować plików instalatora. Pobierz i rozpakuj ZIP ponownie.'),
                'MISSING_PAYLOAD': ('Installer files are missing. Extract the entire package.', 'Brakuje plików instalatora. Rozpakuj całą paczkę.'),
                'TIMEOUT': ('TrueNAS did not respond in time. Review the app state before retrying.', 'TrueNAS nie odpowiedział w wyznaczonym czasie. Przed ponowieniem sprawdź stan aplikacji.'),
                'CANCELLED': ('Setup stopped. Check the application in TrueNAS Apps.', 'Instalator zatrzymany. Sprawdź aplikację w TrueNAS Apps.'),
            }
            self.stage.config(text=self.tx('Setup could not finish.', 'Instalacja nie została zakończona.'))
            detail = self.tx(*messages[code]) if code in messages else code if code.startswith(('Przerwano:', 'Stopped:', 'ERROR:')) else self.tx('Check the NAS connection and application state, then try again.', 'Sprawdź połączenie z NAS i stan aplikacji, a następnie spróbuj ponownie.')
            self.stage.config(text=self.tx('Setup could not finish.', 'Instalacja nie została zakończona.') + '\n' + detail)
            self.note.config(text=detail)
            self.primary.config(text=self.tx('Try again', 'Spróbuj ponownie'), state='normal', command=self.start)

    def finish(self):
        self.busy = False
        self.language_box.config(state='readonly')
        self.pending = None
        self.uninstall_confirmed = False
        self.close_button.config(state='normal')
        self.clear_password_pair()
        self.progress.stop()
        self.field.pack_forget()
        self.choice.pack_forget()
        self.prompt_value.set('')
        self.prompt_label.config(text='')

    def clear_password_pair(self):
        self.repeat_label.pack_forget()
        self.repeat_field.pack_forget()
        self.password_error.pack_forget()
        self.repeated_password.set('')

    def check_password_pair(self):
        if not self.pending or self.pending.get('input_kind') != 'password-pair':
            return
        first, second = self.prompt_value.get(), self.repeated_password.get()
        matches = bool(first) and first == second and not any(c in first for c in '\r\n\x00')
        self.primary.config(state='normal' if matches else 'disabled')
        self.password_error.config(text=self.tx('Passwords do not match.', 'Hasła nie są identyczne.')
                                   if second and first != second else '')

    def show_prompt(self, event):
        self.pending = None
        self.clear_password_pair()
        self.pending = event
        self.field.pack_forget()
        self.choice.pack_forget()
        self.prompt_value.set('')
        self.primary.config(text=self.tx('Next', 'Dalej'), state='normal', command=self.answer)
        kind = event['type']
        if kind in ('ssh-password', 'sudo-password'):
            text = self.tx('Enter your TrueNAS account password.', 'Wpisz hasło konta TrueNAS.')
            if event.get('again'):
                text = self.tx('Authentication failed. Enter the password again.', 'Hasło nie zostało przyjęte. Wpisz je ponownie.')
            self.field.config(show='•')
            self.field.pack(fill='x')
            self.field.focus_set()
        elif event.get('input_kind') == 'certificate':
            text=self.tx(event.get('message_en',''),event.get('message',''))
            self.primary.config(text=self.tx('Choose public certificate…','Wybierz publiczny certyfikat…'),command=self.choose_certificate)
        elif event.get('input_kind') == 'password-pair':
            text = self.tx('New PlexConfigControl panel password', 'Nowe hasło do panelu PlexConfigControl')
            self.field.config(show='•')
            self.field.pack(fill='x')
            self.repeat_label.config(text=self.tx('Repeat password', 'Powtórz hasło'))
            self.repeat_label.pack(anchor='w', pady=(8, 2))
            self.repeat_field.pack(fill='x')
            self.password_error.pack(anchor='w')
            self.primary.config(state='disabled')
            self.field.focus_set()
        elif kind == 'host-key':
            text = self.tx('Compare this SSH fingerprint with your TrueNAS server, then confirm.', 'Porównaj ten odcisk klucza SSH z serwerem TrueNAS i potwierdź.') + '\n\n' + event['host'] + '\n' + event['fingerprint']
            self.primary.config(text=self.tx('Trust and connect', 'Zaufaj i połącz'))
        else:
            key = classify_prompt(event)
            text = self.tx(event.get('message_en',event.get('message','')),event.get('message',''))
            if key == 'confirmation' and event.get('input_kind') == 'uninstall':
                self.primary.config(text=self.tx('Complete Uninstall', 'Kompletna deinstalacja'))
            elif key == 'confirmation':
                text = self.tx('Continue with the reviewed settings?', 'Kontynuować z wybranymi ustawieniami?')
                review = '\n'.join(line for line in event.get('context', '').splitlines()
                                   if line.startswith(('Folder kopii:', 'Backup folder:', 'Panel:')))
                if review:
                    text += '\n\n' + review
                self.primary.config(text=self.tx('Install / update', 'Instaluj / aktualizuj'))
            elif key in ('dataset','action'):
                text = self.tx('Choose an action.','Wybierz działanie.') if key=='action' else self.tx('Choose where to keep backup archives and logs.', 'Wybierz miejsce na archiwa kopii i logi.')
                options = [label for _, label in event['choices']]
                self.choice.config(values=options)
                previous = self.values.get(key)
                self.prompt_value.set(previous if previous in options else options[0])
                self.choice.pack(fill='x')
            else:
                default = re.search(r'\[([^\]]*)\]', text)
                self.prompt_value.set(self.values.get(key, default[1] if default else ''))
                self.field.config(show='•' if event.get('secret') else '')
                self.field.pack(fill='x')
                self.field.focus_set()
        self.prompt_label.config(text=text)
        self.note.config(text=prompt_feedback(event) or self.tx('Your entries are kept only while this installer window is open.', 'Wpisane dane są zachowane tylko na czas otwarcia tego okna.'))

    def choose_certificate(self):
        event=self.pending
        if not event or event.get('input_kind')!='certificate':return
        path=filedialog.askopenfilename(parent=self.root,title=self.tx('Public TrueNAS CA certificate','Publiczny certyfikat CA TrueNAS'),
            filetypes=[('PEM / CRT / CER','*.pem *.crt *.cer'),('All files','*')])
        if not path:return
        try:
            data=Path(path).read_bytes()
            if not 0<len(data)<=262144:raise ValueError('Certificate file is too large')
            pem=data.decode('utf-8')
            certificates=re.findall(r'-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+?-----END CERTIFICATE-----',pem)
            if 'PRIVATE KEY' in pem or not certificates:raise ValueError('Choose public PEM certificates, without private keys')
            fingerprints=[hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert)).hexdigest().upper() for cert in certificates]
            summary='\n'.join('SHA-256: '+':'.join(digest[i:i+2] for i in range(0,len(digest),2)) for digest in fingerprints)
            if not messagebox.askyesno('PlexConfigControl',self.tx('Trust these public certificates for your TrueNAS connection?','Zaufać tym publicznym certyfikatom dla połączenia z TrueNAS?')+'\n\n'+summary,parent=self.root):return
            self.pending=None;self.prompt_label.config(text='');self.primary.config(state='disabled')
            event['response'].put(base64.b64encode(data).decode('ascii'))
        except (OSError,ValueError,UnicodeError) as error:
            self.note.config(text=str(error))

    def answer(self):
        event = self.pending
        if not event:
            return
        kind = event['type']
        value = self.prompt_value.get()
        if kind == 'host-key':
            value = 'yes'
        elif event.get('input_kind') == 'password-pair':
            if not value or value != self.repeated_password.get():
                return
        elif kind == 'prompt':
            key = classify_prompt(event)
            if key == 'confirmation':
                value = event['confirmation']
                if event.get('input_kind') == 'uninstall':
                    self.uninstall_confirmed = True
                    self.close_button.config(state='disabled')
            elif key in ('dataset','action'):
                self.values[key] = value
                value = next(index for index, label in event['choices'] if label == value)
            else:
                self.values[key] = value
        if any(char in value for char in '\r\n\x00'):
            return
        self.pending = None
        self.clear_password_pair()
        self.prompt_value.set('')
        self.field.pack_forget()
        self.choice.pack_forget()
        self.prompt_label.config(text='')
        self.primary.config(state='disabled')
        event['response'].put(value)

    def close(self):
        if self.closing or self.uninstall_confirmed:
            return
        if self.worker_thread is not None and self.worker_thread.is_alive() and not messagebox.askyesno('PlexConfigControl', self.tx('Close setup? Check TrueNAS Apps before starting another installation.', 'Zamknąć instalator? Przed kolejną próbą sprawdź stan w TrueNAS Apps.')):
            return
        self.cancelled.set()
        if self.pending:
            self.pending['response'].put(None)
        if self.worker_thread is not None and self.worker_thread.is_alive():
            self.closing = True
            self.primary.config(state='disabled')
            self.close_button.config(state='disabled')
            self.stage.config(text=self.tx('Stopping installer and cleaning up…', 'Zatrzymywanie instalatora i sprzątanie…'))
            return
        self.destroy()

    def destroy(self):
        self.values.clear()
        self.credentials.clear()
        self.root.destroy()


def distribution_test(app, expected, image_override=None):
    for label, language in (('English', 'en'), ('Polski', 'pl')):
        app.language.set(label)
        app.translate()
        events = queue.Queue()
        installer = Installer(events, threading.Event(), set(), {})
        connections = []

        def stop_before_network(host, user):
            connections.append((host, user))
            raise SetupError('CONNECTION')

        installer.connect = stop_before_network
        installer.test_image = image_override
        installer.run('192.0.2.10', 'admin', language, qualify_images=True)
        received = list(events.queue)
        assert received[0] == {'type': 'stage', 'code': 'VERIFY_PACKAGE'}
        if expected != 'verified':
            assert not connections
            assert received == [received[0], {'type': 'failure', 'error': expected}]
            app.handle(received[-1])
            assert app.primary.cget('text') == app.tx('Try again', 'Spróbuj ponownie')
            detail = (app.tx('files are missing', 'Brakuje plików') if expected == 'MISSING_PAYLOAD'
                      else app.tx('could not be verified', 'Nie udało się zweryfikować'))
            assert detail in app.note.cget('text')
            continue
        assert connections == [('192.0.2.10', 'admin')]
        assert received[1] == {'type': 'stage', 'code': 'CONNECT'}
        assert received[-1] == {'type': 'failure', 'error': 'CONNECTION'}
        response = queue.Queue()
        app.show_prompt({'type':'prompt', 'input_kind':'password-pair', 'secret':True, 'response':response})
        assert app.field.cget('show') == app.repeat_field.cget('show') == '•'
        assert app.primary.instate(['disabled'])
        app.prompt_value.set('fixture-password')
        app.repeated_password.set('incorrect')
        assert app.primary.instate(['disabled'])
        assert app.password_error.cget('text') == app.tx('Passwords do not match.', 'Hasła nie są identyczne.')
        app.repeated_password.set('fixture-password')
        app.primary.invoke()
        assert response.get_nowait() == 'fixture-password'
        assert not app.prompt_value.get() and not app.repeated_password.get()
        app.handle({'type': 'stage', 'code': 'UPLOAD_IMAGES'})
        assert app.stage.cget('text') == app.tx(*STAGES['UPLOAD_IMAGES'])
        app.handle({'type': 'complete', 'url': 'https://192.0.2.10:8787'})
        assert app.primary.cget('text') == app.tx('Open panel', 'Otwórz panel')
        response = queue.Queue()
        app.show_prompt({'type': 'prompt', 'input_kind': 'uninstall', 'message': 'Review',
                         'choices': [], 'confirmation': 'REMOVE', 'response': response, 'inventory': 'owned resource, ' * 100})
        app.root.update_idletasks()
        assert app.primary.winfo_viewable() and app.primary.winfo_height() > 1
        assert response.empty()
        assert app.primary.cget('text') == app.tx('Complete Uninstall', 'Kompletna deinstalacja')
        app.primary.invoke()
        assert response.get_nowait() == 'REMOVE'
        app.handle({'type': 'uninstalled'})
        assert app.primary.cget('text') == app.tx('Connect', 'Połącz')


if __name__ == '__main__':
    window = tk.Tk()
    app = SetupWindow(window)
    if '--distribution-test' in sys.argv:
        try:
            _, _, result, expected, *image_override = sys.argv
            window.update()
            distribution_test(app, expected, Path(image_override[0]) if image_override else None)
            Path(result).write_text(expected + '\n', encoding='utf-8')
        finally:
            window.destroy()
    elif '--self-test' in sys.argv:
        window.update()
        app.language.set('Polski')
        app.translate()
        app.busy = True
        app.handle({'type': 'stage', 'code': 'BUILD_WORKER'})
        assert 'obrazu' in app.stage.cget('text')
        response = queue.Queue()
        prompt = {'type': 'prompt', 'message': 'Nazwa nowego folderu kopii [Plex Config]: ',
                  'choices': [], 'confirmation': None, 'response': response}
        app.show_prompt(prompt)
        app.prompt_value.set('Moje kopie')
        app.answer()
        assert response.get_nowait() == 'Moje kopie'
        app.handle({'type': 'failure', 'error': 'CONNECTION'})
        assert app.primary.cget('text') == 'Spróbuj ponownie'
        app.show_prompt(prompt)
        assert app.prompt_value.get() == 'Moje kopie'
        app.handle({'type': 'complete', 'url': 'https://192.0.2.10:8787'})
        assert app.primary.cget('text') == 'Otwórz panel'
        assert app.panel_url == 'https://192.0.2.10:8787'
        payload = Path(__file__).resolve().parent / 'payload'
        for filename in ('PlexConfigControl_Instalator.py', 'PlexConfigControl_Installer.py'):
            compile((payload / filename).read_text(), filename, 'exec')
        window.destroy()
        print('Desktop wizard progress, retry values, completion and bundled payloads passed')
    else:
        window.mainloop()
