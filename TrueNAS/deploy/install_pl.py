"""Kreator instalacji PlexConfigControl na TrueNAS."""
import argparse
import errno
import getpass
import hashlib
import ipaddress
import json
import os
import platform
import re
import shlex
import socket
import ssl
import stat
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import urlsplit

from plexconfigcontrol.host_install import (APPS_MOUNT, APP, InstallError, LocalMiddleware,
    check_archive_reuse, destination_identity, form_settings, require_truenas_version, _verify_private_file)
from plexconfigcontrol.installation import password_verifier
from plexconfigcontrol.installation_storage import plan_storage
from plexconfigcontrol.naming import folder_component
from plexconfigcontrol.plex_runtime import PlexRuntimeError, detect_plex_runtime
from plexconfigcontrol.plex_storage import StorageDiscoveryError, _zfs
from plexconfigcontrol.storage import DestinationChanged, RenameRequired

ROLES = ["APPS_READ", "FILESYSTEM_ATTRS_READ", "SNAPSHOT_READ", "SNAPSHOT_WRITE", "SNAPSHOT_DELETE"]
CERT_NAME = "pcc_lan_https"
PROMPT_LANGUAGE = "pl"
PREPARATION_FILES = ("truenas-key", "panel-verifier", "settings.json")
PREPARATION_RECORDS = (
    ("user.query", "username", "konto techniczne"),
    ("group.query", "name", "grupa techniczna"),
    ("privilege.query", "name", "uprawnienia techniczne"),
    ("api_key.query", "name", "klucz API"),
)


def private_directory(path):
    if (not path.is_absolute() or len(path.parts) < 4 or path.parts[:2] != ("/", "mnt")
            or path.resolve() != path or path.parts[2].startswith(".")):
        raise ValueError("Wskaż prywatny katalog na puli danych, poza obszarem Apps.")
    if not path.exists():
        if not path.parent.is_dir():
            raise ValueError("Katalog nadrzędny dla plików prywatnych musi już istnieć.")
        return path
    info = path.stat()
    if not path.is_dir() or info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError("Prywatny katalog musi należeć do roota i mieć uprawnienia 0700.")
    return path


def save(path, value, *, owner=0, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        os.fchown(file.fileno(), owner, owner)
        os.fchmod(file.fileno(), mode)
        file.write(value)
        file.flush()
        os.fsync(file.fileno())


def check_host(client, ip):
    require_truenas_version(client.call("system.version"))
    if platform.machine() != "x86_64":
        raise ValueError("Wymagany jest procesor x86-64 (amd64).")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((str(ip), 0))
        except OSError:
            raise ValueError(f"Adres {ip} nie jest przypisany do tego serwera. Podaj lokalny adres IPv4 TrueNAS.") from None


def local_ipv4_addresses(client):
    try:
        rows = client.call("interface.ip_in_use", {"ipv4": True, "ipv6": False, "loopback": False, "any": False})
    except Exception:
        return []
    if not isinstance(rows, list):
        return []
    addresses = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("type") != "INET" or not isinstance(row.get("address"), str):
            continue
        try:
            address = ipaddress.IPv4Address(row["address"])
        except ValueError:
            continue
        if not (address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast):
            addresses.add(address)
    return sorted(addresses)


def ssh_server_address(connection, addresses):
    if len(connection) != 4:
        return None
    try:
        address = ipaddress.IPv4Address(connection[2])
    except ipaddress.AddressValueError:
        return None
    return address if address in addresses else None


def ask_ipv4_address(addresses):
    if len(addresses) > 1:
        print("Adresy IPv4 TrueNAS:")
        for index, address in enumerate(addresses, 1):
            print(f"  {index}. {address}")
        prompt = "Wybierz numer lub wpisz adres IPv4 TrueNAS: "
    elif addresses:
        prompt = f"Adres IPv4 TrueNAS [{addresses[0]}]: "
    else:
        prompt = "Adres IPv4 TrueNAS: "
    while True:
        entry = input(prompt).strip()
        if not entry and len(addresses) == 1:
            return addresses[0]
        try:
            if len(addresses) > 1 and entry.isascii() and entry.isdecimal():
                index = int(entry)
                if 1 <= index <= len(addresses):
                    return addresses[index - 1]
                raise ValueError
            return ipaddress.IPv4Address(entry)
        except ValueError:
            print("Podaj poprawny adres IPv4 lub wybierz numer z listy.", flush=True)


def panel_port_available(ip, port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((str(ip), port))
        except OSError as error:
            if error.errno == errno.EADDRINUSE:
                return False
            raise ValueError(f"Nie można sprawdzić portu {port} pod adresem {ip}. Sprawdź adres IPv4 TrueNAS.") from None
    return True


def ask_panel_port(ip):
    default = 8787
    while True:
        prompt = f"Port panelu [{default}]: " if default is not None else "Port panelu: "
        entry = input(prompt).strip()
        try:
            port = int(entry or str(default))
        except ValueError:
            port = 0
        if not 1024 <= port <= 65535:
            print("Podaj port od 1024 do 65535.", flush=True)
            continue
        if panel_port_available(ip, port):
            return port
        print(f"Port {port} jest zajęty. Wybierz inny.", flush=True)
        default = next((candidate for candidate in range(port + 1, min(port + 11, 65536))
                        if panel_port_available(ip, candidate)), None)


def verified_ca(client, ui, ip, host, path, supplied):
    from plexconfigcontrol.installer_trust import trusted_issuer_chain,desktop_candidates,select_certificate,public_certificates,certificate_pem,make_leaf_pin,read_leaf_pin
    def verify(pem):
        pin = read_leaf_pin(pem)
        public_certificates(pin[0] if pin else pem)
        context = ssl.create_default_context(cadata=pin[0] if pin else pem)
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        if pin:
            # The configured public leaf came from independently authenticated SSH.
            context.check_hostname = False
        with socket.create_connection((str(ip), ui["ui_httpsport"]), timeout=8) as conn:
            with context.wrap_socket(conn, server_hostname=host) as session:
                if pin and hashlib.sha256(session.getpeercert(binary_form=True)).hexdigest() != pin[1]:
                    raise ssl.SSLCertVerificationError('TrueNAS HTTPS leaf pin mismatch')

    if path.is_symlink():raise ValueError("Plik CA nie może być dowiązaniem symbolicznym.")
    for candidate in (supplied,path if path.exists() else None):
        if candidate is None:continue
        pem=candidate.read_text()
        try:verify(pem);return pem
        except ssl.SSLError:pass

    # This configuration and file are obtained locally on the authenticated SSH host.
    configured = ui.get("ui_certificate")
    cert_id = configured.get("id") if isinstance(configured,dict) else configured
    leaf=None
    if type(cert_id) is int:
        cert=client.call("certificate.query",[["id","=",cert_id]],{"get":True,"select":["certificate_path"]})
        if cert.get("certificate_path"):leaf=certificate_pem(Path(cert["certificate_path"]).read_text())
    bundle=Path("/etc/ssl/certs/ca-certificates.crt")
    candidates=bundle.read_text() if bundle.is_file() else ''
    if leaf:
        chain=trusted_issuer_chain(leaf,leaf+'\n'+candidates)
        if chain:
            try:verify(chain);return chain
            except ssl.SSLError:pass
    if candidates:
        try:verify(candidates);return candidates
        except ssl.SSLError:pass
    if leaf:
        chain=trusted_issuer_chain(leaf,desktop_candidates())
        if chain:
            try:verify(chain);return chain
            except ssl.SSLError:pass
        # Exact SSH-authenticated leaf pin: supports the stock TrueNAS HTTPS
        # certificate without a matching SAN, without accepting other peers.
        try:
            verify(leaf)
            return leaf
        except ssl.SSLCertVerificationError as error:
            if error.verify_code in (62, 64):
                pinned = make_leaf_pin(leaf)
                verify(pinned)
                return pinned
            if error.verify_code in (9, 10):
                message = ('Certyfikat HTTPS TrueNAS nie jest jeszcze ważny lub wygasł.'
                           if PROMPT_LANGUAGE == 'pl' else
                           'The TrueNAS HTTPS certificate is not yet valid or expired.')
                raise ValueError(message) from None
        except ssl.SSLError:
            pass
    return select_certificate(host,verify,PROMPT_LANGUAGE)


def certificate(client, ip, private):
    ca_file = private / "truenas-ca.pem"
    if ca_file.exists() or client.call("certificate.query", [["name", "=", CERT_NAME]]):
        raise ValueError("Certyfikat lub plik CA już istnieje. Sprawdź stan przed ponowieniem.")
    with TemporaryDirectory(prefix="pcc-tls-") as temporary:
        root = Path(temporary)

        def openssl(*args):
            subprocess.run(["openssl", *args], cwd=root, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

        openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", "366",
                "-subj", "/CN=PlexConfigControl LAN CA", "-addext", "basicConstraints=critical,CA:TRUE",
                "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-keyout", "ca.key", "-out", "ca.pem")
        openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={ip}",
                "-keyout", "server.key", "-out", "server.csr")
        (root / "server.ext").write_text(
            f"subjectAltName=IP:{ip}\n"
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n"
            "authorityKeyIdentifier=keyid,issuer\n"
            "subjectKeyIdentifier=hash\n"
        )
        openssl("x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
                "-CAcreateserial", "-days", "365", "-sha256", "-extfile", "server.ext", "-out", "server.pem")
        openssl("verify", "-CAfile", "ca.pem", "-verify_ip", str(ip), "server.pem")
        client.call("certificate.create", {
            "name": CERT_NAME, "create_type": "CERTIFICATE_CREATE_IMPORTED",
            "certificate": (root / "server.pem").read_text(),
            "privatekey": (root / "server.key").read_text(),
        }, job=True)
        save(ca_file, (root / "ca.pem").read_text(), mode=0o644)
    print(f"Zaimportowano {CERT_NAME}. Wybierz go w ustawieniach HTTPS TrueNAS.")


def archive_parent(value):
    path = Path(value)
    if not path.is_absolute():
        path = Path("/mnt") / path
    if len(path.parts) < 3 or path.parts[:2] != ("/", "mnt") or ".." in path.parts:
        raise ValueError("Podaj ścieżkę datasetu, np. /mnt/Pula/Dataset albo Pula/Dataset.")
    return path


def available_archive_datasets(client):
    # Discovery is a convenience. The install preflight always verifies the
    # selected storage independently, including when the list is unavailable.
    try:
        apps = client.call("docker.config")["dataset"]
        rows = client.call("pool.dataset.query", [["type", "=", "FILESYSTEM"]], {
            "select": ["id", "mountpoint", "readonly"],
            "extra": {"flat": True, "retrieve_user_props": False},
        })
    except Exception:
        return []
    if not isinstance(rows, list):
        return []
    choices = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        dataset, mount = row.get("id"), row.get("mountpoint")
        if not isinstance(dataset, str) or not isinstance(mount, str) or not mount.startswith("/mnt/"):
            continue
        if apps and (dataset == apps or dataset.startswith(apps + "/")):
            continue
        path = Path(mount)
        if (len(path.parts) < 3 or not dataset.isprintable()
                or any(part.startswith(".") or not part.isprintable() for part in path.parts[2:])):
            continue
        readonly = row.get("readonly")
        if (isinstance(readonly, dict) and readonly.get("value") == "on") or not path.is_mount():
            continue
        choices[dataset] = path
    return sorted(choices.items())


def ask_archive_parent(choices=()):
    if choices:
        print("Wybierz dataset na kopie:")
        for index, (dataset, path) in enumerate(choices, 1):
            print(f"  {index}. {dataset} ({path})")
    while True:
        try:
            prompt = "Numer z listy lub własna ścieżka: " if choices else "Dataset na kopie [/mnt/Pula/Dataset]: "
            entry = input(prompt).strip()
            if choices and entry.isascii() and entry.isdecimal():
                index = int(entry)
                if not 1 <= index <= len(choices):
                    raise ValueError("Wybierz numer z listy lub wpisz pełną ścieżkę.")
                return choices[index - 1][1]
            return archive_parent(entry)
        except ValueError as error:
            print(error, flush=True)


def suggest_archive_folder(parent, base):
    if not os.path.lexists(parent / base):
        return base
    for number in range(2, 100):
        try:
            candidate = folder_component(f"{base} {number}")
        except ValueError:
            return None
        if not os.path.lexists(parent / candidate):
            return candidate
    return None


def ask_archive_folder(parent, *, reuse=None):
    default = "Plex Config" if reuse else suggest_archive_folder(parent, "Plex Config")
    label = "Nazwa folderu kopii" if reuse else "Nazwa nowego folderu kopii"
    while True:
        try:
            prompt = f"{label} [{default}]: " if default else f"{label}: "
            folder = folder_component(input(prompt).strip() or default)
        except ValueError:
            print("Wpisz poprawną nazwę folderu, bez ukośników i znaków specjalnych.", flush=True)
            continue
        if not os.path.lexists(parent / folder):
            return folder
        if reuse:
            try:
                reuse(folder)
            except (InstallError, ValueError, OSError, DestinationChanged) as error:
                print(f"Nie można użyć folderu kopii: {error}", flush=True)
            else:
                return folder
        else:
            print(f"Folder {parent / folder} już istnieje. Wpisz inną nazwę.", flush=True)
        default = suggest_archive_folder(parent, folder)


def archive_plan(api, parent, folder, prefix, archive_filesystem, *, reuse_existing=False):
    plan = plan_storage(api, str(parent), folder_name=folder, archive_prefix=prefix, reuse_existing=reuse_existing)
    if plan.existing:
        check_archive_reuse(api, plan.existing, archive_filesystem)
    return plan


def resume_command(config):
    installer = os.environ.get("PCC_INSTALLER_FILE")
    if installer and Path(installer).is_absolute():
        command = ["sudo", "python3", installer]
    else:
        command = ["sudo", "sh", str(Path.cwd() / "INSTALUJ.sh")]
    return shlex.join([*command, "--wznow", str(config)])


def previous_preparation(client, private):
    # The old pre-iXVolume installer also left an SSH trust certificate outside Apps.
    # Treat it as owned setup state so a fresh install cannot inherit its trust.
    files = [private / name for name in (*PREPARATION_FILES, "truenas-ca.pem")
             if os.path.lexists(private / name)]
    records = {}
    for method, field, label in PREPARATION_RECORDS:
        rows = client.call(method, [[field, "=", APP]])
        if not isinstance(rows, list) or len(rows) > 1:
            raise ValueError(f"Nie udało się sprawdzić poprzedniego przygotowania ({label}).")
        if rows:
            records[method] = rows[0]
    return files, records


def previous_preparation_summary(private, files, records):
    existing = [path.name for path in files]
    existing.extend(label for method, _, label in PREPARATION_RECORDS if method in records)
    return f"Znaleziono pozostałości poprzedniego przygotowania: {', '.join(existing)}. Katalog ustawień: {private}."


def check_previous_preparation(client, private, *, allow_reset=False):
    files, records = previous_preparation(client, private)
    if not (files or records):
        return
    message = previous_preparation_summary(private, files, records)
    if allow_reset:
        verified_preparation(client, files, records)
        # Clean installation will discard these verified PCC-only artifacts
        # after the ordinary install confirmation; no old settings are reused.
        return
    if len(records) == len(PREPARATION_RECORDS) and len(files) == len(PREPARATION_FILES) and all(
        path.is_file() and not path.is_symlink() for path in files
    ):
        retry = resume_command(private / "settings.json")
        message += f"\nJeśli chcesz użyć zapisanych ustawień, uruchom:\n{retry}"
    message += "\nAby zacząć od nowa, uruchom kreator w trybie instalacji."
    raise ValueError(message)


def require_fresh_app(client):
    if client.call("app.query", [["name", "=", APP]]) != []:
        raise ValueError("PlexConfigControl już istnieje w Apps. Ta paczka służy do nowej instalacji.")
    if client.call("app.ix_volume.query", [["app_name", "=", APP]]) != []:
        raise ValueError("Wolumen stanu PlexConfigControl już istnieje. Sprawdź poprzednią instalację.")



def verify_owned_legacy_ca(files):
    """Authorize deleting the legacy public CA only from PCC's own settings.

    A matching filename, UID or permissions is not proof of ownership. Without
    the original PCC configuration tying this exact file to the API connection,
    leave it untouched and stop rather than guessing.
    """
    ca_files = [p for p in files if p.name == "truenas-ca.pem"]
    if not ca_files:
        return
    ca = ca_files[0]
    settings_file = ca.with_name("settings.json")
    if (settings_file not in files or ca.with_name("truenas-key") not in files
            or ca.with_name("panel-verifier") not in files):
        raise ValueError(
            "Nie potwierdzono, że stary certyfikat truenas-ca.pem należy do PCC. "
            "Plik pozostaje nietknięty; wymagane ręczne sprawdzenie.")
    try:
        info = settings_file.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or info.st_size > 65536):
            raise ValueError
        values = json.loads(settings_file.read_text(encoding="utf-8"))
        connection, panel = values["connection"], values["panel"]
        owned = (
            connection.get("api_user") == APP
            and connection.get("api_ca_file") == str(ca)
            and connection.get("api_key_file") == str(ca.with_name("truenas-key"))
            and panel.get("verifier_file") == str(ca.with_name("panel-verifier"))
            and isinstance(connection.get("api_url"), str)
            and urlsplit(connection["api_url"]).scheme == "wss"
            and urlsplit(connection["api_url"]).path == "/api/current"
        )
        if not owned:
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError):
        raise ValueError(
            "Nie potwierdzono pochodzenia truenas-ca.pem z konfiguracji PCC. "
            "Żadnego certyfikatu nie usunięto; wymagane ręczne sprawdzenie.") from None


def verified_preparation(client, files, records):
    verify_owned_legacy_ca(files)
    for path in files:
        info = path.lstat()
        expected_owner = 0 if path.name in ("settings.json", "truenas-ca.pem") else 568
        allowed_mode = 0o644 if path.name == "truenas-ca.pem" else 0o600
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != expected_owner
                or stat.S_IMODE(info.st_mode) != allowed_mode or info.st_nlink != 1):
            raise ValueError(f"Nie można bezpiecznie usunąć pliku {path.name}.")

    user = records.get("user.query")
    group = records.get("group.query")
    privilege = records.get("privilege.query")
    key = records.get("api_key.query")
    if user and (user.get("full_name") != "PlexConfigControl" or user.get("builtin") is not False
                 or user.get("smb") is not False or user.get("password_disabled") is not True
                 or user.get("shell") != "/usr/sbin/nologin" or user.get("home") != "/var/empty"):
        raise ValueError("Konto o tej nazwie nie pasuje do konta technicznego instalatora.")
    if group and (group.get("builtin") is not False or group.get("smb") is not False
                  or set(group["users"]) - ({user["id"]} if user else set())):
        raise ValueError("Grupa nie pasuje do grupy technicznej instalatora lub ma innych użytkowników.")
    if privilege and (privilege.get("builtin_name") is not None or privilege["ds_groups"]
                      or set(privilege["roles"]) != set(ROLES) or privilege.get("web_shell") is not False
                      or any(not group or item.get("gid") != group["gid"] for item in privilege["local_groups"])):
        raise ValueError("Uprawnienia o tej nazwie nie pasują do ustawień instalatora.")
    if key and key.get("username") != APP:
        raise ValueError("Klucz API o tej nazwie należy do innego konta.")
    keys = client.call("api_key.query", [["username", "=", APP]], {"select": ["id"]})
    if keys != ([{"id": key["id"]}] if key else []):
        raise ValueError("Konto ma dodatkowe klucze API.")

    return user, group, privilege, key


def reset_previous_preparation(client, private, expected_files, expected_records):
    require_fresh_app(client)
    private_directory(private)
    files, records = previous_preparation(client, private)
    if files != expected_files or records != expected_records:
        raise ValueError("Poprzednie przygotowanie zmieniło się. Uruchom kreator ponownie.")
    # Never recursively remove an unknown directory, even if its name matches.
    # Only precisely identified legacy PCC setup files may be deleted.
    if private.exists():
        allowed = {p.name for p in files}
        remaining = {p.name for p in private.iterdir()}
        if remaining != allowed:
            raise ValueError("Katalog poprzedniej instalacji zawiera obce pliki. "
                             "Wymaga ręcznej kontroli przed usunięciem.")
    user, group, privilege, key = verified_preparation(client, files, records)

    if key:
        client.call("api_key.delete", key["id"])
    if privilege:
        client.call("privilege.delete", privilege["id"])
    if user:
        client.call("user.delete", user["id"], {"delete_group": False})
    if group:
        client.call("group.delete", group["id"], {"delete_users": False})
    for path in files:
        path.unlink()
    if private.exists():
        private.rmdir()
    print("Usunięto pozostałości poprzedniego przygotowania PlexConfigControl.", flush=True)


def preflight(client, args, private, *, check_preparation=True):
    require_fresh_app(client)
    if check_preparation:
        check_previous_preparation(client, private, allow_reset=getattr(args, "desktop", False))
    reference, sqlite_version, _, _ = detect_plex_runtime()
    api = LocalMiddleware()
    parent = args.archiwa
    if parent.resolve() != parent or not parent.is_dir():
        raise ValueError("Wskaż rzeczywisty, istniejący katalog archiwów pod /mnt.")
    apps_dataset = client.call("docker.config").get("dataset")
    if not apps_dataset or _zfs(api, APPS_MOUNT) != (apps_dataset, APPS_MOUNT):
        raise ValueError("Wybierz i uruchom pulę aplikacji w TrueNAS → Apps.")
    archive_filesystem = _zfs(api, str(parent))
    archive_dataset, _ = archive_filesystem
    if archive_dataset == apps_dataset or archive_dataset.startswith(apps_dataset + "/"):
        raise ValueError("Wybierz katalog archiwów poza pamięcią TrueNAS Apps.")
    managed = getattr(args, "desktop", False)
    plan = archive_plan(api, parent, args.folder, args.prefiks, archive_filesystem, reuse_existing=managed)
    identity = destination_identity(plan.existing)
    if getattr(args, "archive_selection", identity) != identity:
        raise InstallError("Folder kopii lub Logs zmienił się po sprawdzeniu. Wybierz folder ponownie.")
    if archive_dataset == plan.plex.dataset or archive_dataset.startswith(plan.plex.dataset + "/"):
        raise ValueError("Archiwa muszą być poza datasetem konfiguracji Plexa.")
    target = parent / plan.naming.folder_name
    if private == target or private in target.parents or target in private.parents:
        raise ValueError("Katalog prywatny i folder kopii muszą być osobne.")

    ca = private / "truenas-ca.pem"
    key, verifier, _ = (private / name for name in PREPARATION_FILES)
    ui = client.call("system.general.config")
    https_port = ui["ui_httpsport"]
    api_host = args.api_host or str(args.ip)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", api_host):
        raise ValueError("Podaj nazwę DNS bez schematu, portu i ścieżki.")
    addresses = {info[4][0] for info in socket.getaddrinfo(api_host, https_port, type=socket.SOCK_STREAM)}
    if addresses != {str(args.ip)}:
        raise ValueError("Nazwa API musi wskazywać wyłącznie podany adres TrueNAS.")
    pem = verified_ca(client, ui, args.ip, api_host, ca, args.ca)
    print("Certyfikat API TrueNAS zweryfikowany.")

    if not panel_port_available(args.ip, args.port):
        raise ValueError(f"Port {args.port} jest zajęty pod adresem {args.ip}. Wybierz inny port.")
    values = {
        "panel": {"host_ip": str(args.ip), "host_port": args.port, "verifier_file": str(verifier)},
        "backup": {"archive_parent": str(parent), "folder_name": plan.naming.folder_name,
                   "archive_prefix": plan.naming.archive_prefix},
        "connection": {"api_url": f"wss://{api_host}:{https_port}/api/current", "api_user": APP,
                       "api_key_file": str(key), "api_ca_file": str(ca)},
        "plex": {"storage_mode": "automatic"},
    }
    if managed:
        values["backup"]["destination_identity"] = identity
        if plan.existing:
            print("Istniejący folder kopii zostanie użyty ponownie. Archiwa i logi zostaną zachowane.", flush=True)
    form_settings(values, panel_image="plexconfigcontrol:0.1.0",
                  worker_image="plexconfigcontrol-worker:0.1.0-base", sqlite_version=sqlite_version)
    private_location = Path(APPS_MOUNT) / "app_mounts" / APP / "pcc" if getattr(args, "desktop", False) else private
    print(f"Dataset Plexa: {plan.plex.dataset}\nObraz Plexa: {reference}\nPlex SQLite: {sqlite_version}"
          f"\nFolder kopii: {target}\nPanel: https://{args.ip}:{args.port}"
          f"\nPrywatne pliki instalacji: {private_location}", flush=True)
    return values, pem


def ask_password_verifier():
    from plexconfigcontrol import setup_protocol
    if setup_protocol._enabled:
        while True:
            try:
                password = setup_protocol.panel_password()
                if not password:
                    raise ValueError('Empty password')
                return password_verifier(password)
            except ValueError:
                print("Hasło musi mieć od 1 do 4096 znaków.", flush=True)
    while True:
        password = getpass.getpass("Nowe hasło do panelu PlexConfigControl: ")
        if not password:
            print("Hasło nie może być puste.", flush=True)
        elif password != getpass.getpass("Powtórz hasło: "):
            print("Hasła się różnią. Wpisz je ponownie.", flush=True)
        else:
            try:
                return password_verifier(password)
            except ValueError:
                print("Hasło jest za długie. Wpisz krótsze.", flush=True)


def settings(client, args, private, *, staging=None):
    values, pem = preflight(client, args, private, check_preparation=False)
    files, records = previous_preparation(client, private)
    replacing = bool(files or records)
    if replacing:
        # In a fresh installation old preparation is disposable, not a source
        # of settings, identity, keys, or HTTPS trust.
        if getattr(args, 'ownership', None):
            raise InstallError('Existing PCC-like accounts or private files require administrator review')
        verified_preparation(client, files, records)
    desktop_section(getattr(args, "desktop", False), "USTAW HASŁO DO PANELU", color=33)
    encoded = ask_password_verifier()

    if replacing or not getattr(args, 'gui', False):
        action = "utworzyć konto techniczne i zainstalować aplikację" if args.krok == "instaluj" else "utworzyć konto techniczne i pliki"
        confirmation = "tak"
        if input(f"Wpisz {confirmation}, aby {action}: ").strip().lower() != confirmation:
            raise ValueError("Przygotowanie anulowane.")

    if replacing:
        reset_previous_preparation(client, private, files, records)
    elif private.exists() and not any(private.iterdir()):
        # Empty legacy setup directory is not application state.
        private.rmdir()
    require_fresh_app(client)
    check_previous_preparation(client, private)
    ownership = getattr(args, 'ownership', None)
    if ownership:
        if args.krok == 'instaluj':
            from plexconfigcontrol.image_bundle import verify_delivery
            verify_delivery()
        ownership.begin()
        os.environ['PCC_INSTANCE'] = ownership.instance
    destination = staging or private
    if staging is None:
        private.mkdir(mode=0o700, exist_ok=True)
        private_directory(private)
        if ownership:
            info = private.lstat()
            ownership.record.update(private_created=str(private), private_directory_id=[info.st_dev, info.st_ino])
            ownership.save()
    ca = destination / "truenas-ca.pem"
    key, verifier, config = (destination / name for name in PREPARATION_FILES)
    values["panel"]["verifier_file"] = str(verifier)
    values["connection"].update(api_key_file=str(key), api_ca_file=str(ca))
    if not ca.exists():
        save(ca, pem, mode=0o644)
    elif ca.read_text()!=pem:
        from plexconfigcontrol.connection_repair import _replace
        _replace(ca,pem)
    def create(kind, fields):
        if ownership:
            return ownership.create(client, kind, fields)
        return client.call(f'{kind}.create', fields)

    if ownership and staging is None:
        ownership.own_file(ca)
    name = f'{APP}-{ownership.instance[:10]}' if ownership else APP
    group_id = create('group', {"name": name, "smb": False})
    group = client.call("group.query", [["name", "=", name]], {"get": True})
    create('privilege', {"name": name, "local_groups": [group["gid"]],
                         "roles": ROLES, "web_shell": False})
    full_name = f'PlexConfigControl {ownership.instance}' if ownership else 'PlexConfigControl'
    create('user', {"username": APP, "full_name": full_name, "group_create": False, "group": group_id,
                     "password_disabled": True, "smb": False, "home": "/var/empty", "shell": "/usr/sbin/nologin"})
    result = create('api_key', {"name": name, "username": APP})
    for path, content, owner in (
        (key, result["key"] + "\n", 568), (verifier, encoded + "\n", 568),
        (config, json.dumps(values, indent=2, ensure_ascii=False) + "\n", 0),
    ):
        if path == config:
            save(path, content)
        else:
            save(path, content, owner=owner)
        if ownership and staging is None:
            ownership.own_file(path)
    print(f"Ustawienia instalatora gotowe. Plik {config}")
    return config


def deploy(config, *, confirmed=False, desktop=False, managed_private=False):
    command = ["sh", "deploy/install.sh", str(config)]
    if confirmed:
        command.append("--confirmed")
    if managed_private:
        command.append("--managed-private")
    result = subprocess.call(command)
    if result and managed_private:
        print("Jeśli aplikacja nie pojawiła się w TrueNAS Apps, uruchom instalator ponownie.", flush=True)
    elif result and desktop:
        print("Jeśli aplikacja nie została utworzona, otwórz skrót ponownie i wybierz Wznów instalację.", flush=True)
    elif result:
        retry = resume_command(config)
        print(f"Jeśli PlexConfigControl nie pojawił się w Apps, możesz ponowić instalację:\n{retry}", flush=True)
    return result


def installed_app_exists(client):
    return client.call("app.query", [["name", "=", APP]], {"select": ["name"]}) == [{"name": APP}]


def terminal_colors():
    return sys.stdout.isatty() and os.environ.get("TERM") not in (None, "dumb") and "NO_COLOR" not in os.environ


def desktop_section(enabled, title, *, color=36):
    if not enabled:
        return
    line = "─" * 52
    if terminal_colors():
        print(f"\n\033[1;{color}m{line}\n  {title}\n{line}\033[0m", flush=True)
    else:
        print(f"\n{line}\n  {title}\n{line}", flush=True)


def choose_action(installed):
    first = "Aktualizuj PlexConfigControl" if installed else "Zainstaluj PlexConfigControl"
    print(f"1. {first}\n2. Sprawdź wymagania")
    if not installed:
        print("3. Wznów instalację")
    else:print("3. Napraw połączenie z TrueNAS")
    actions = {"1": "aktualizuj" if installed else "instaluj", "2": "sprawdz"}
    actions["3"] = "wznowienie" if not installed else "napraw-polaczenie"
    while True:
        choice = input("Wybierz działanie [1]: ").strip() or "1"
        if choice in actions:
            return actions[choice]
        print("Wybierz numer z menu.")


def choose_resume_directory(client):
    defaults = sorted({
        Path(*mount.parts[:3]) / "PCC-Private"
        for _, mount in available_archive_datasets(client)
        if os.path.lexists(Path(*mount.parts[:3]) / "PCC-Private" / "settings.json")
    })
    for number, path in enumerate(defaults, 1):
        print(f"  {number}. {path}")
    prompt = "Prywatny katalog ustawień [1]: " if len(defaults) == 1 else "Numer lub ścieżka prywatnego katalogu: "
    choice = input(prompt).strip()
    if not choice and len(defaults) == 1:
        return defaults[0]
    if choice.isascii() and choice.isdecimal() and 1 <= int(choice) <= len(defaults):
        return defaults[int(choice) - 1]
    if not choice:
        raise ValueError("Nie znaleziono zapisanej instalacji. Podaj jej prywatny katalog.")
    return Path(choice)


def review_resume(client, private):
    require_fresh_app(client)
    private = private_directory(private)
    config = private / "settings.json"
    _verify_private_file(config, owner=0)
    for name in ("truenas-key", "panel-verifier"):
        _verify_private_file(private / name, owner=568)
    _verify_private_file(private / "truenas-ca.pem")
    files, records = previous_preparation(client, private)
    if len(files) != len(PREPARATION_FILES) or len(records) != len(PREPARATION_RECORDS):
        raise ValueError("Brakuje zapisanych ustawień lub pełnego konta technicznego.")
    verified_preparation(client, files, records)
    try:
        with config.open(encoding="utf-8") as stream:
            values = json.load(stream)
        panel, backup = values["panel"], values["backup"]
        args = SimpleNamespace(
            ip=ipaddress.IPv4Address(panel["host_ip"]), port=panel["host_port"],
            archiwa=archive_parent(backup["archive_parent"]), folder=backup["folder_name"],
            prefiks=backup["archive_prefix"], ca=None,
            api_host=urlsplit(values["connection"]["api_url"]).hostname,
        )
        if type(args.port) is not int or not 1024 <= args.port <= 65535:
            raise ValueError
    except (TypeError, KeyError, ValueError):
        raise ValueError("Zapisane ustawienia instalacji są nieprawidłowe.") from None
    check_host(client, args.ip)
    verified, _ = preflight(client, args, private, check_preparation=False)
    if verified != values:
        raise ValueError("Zapisane ustawienia różnią się od obecnej konfiguracji TrueNAS.")
    return config



def cleanup_stale_gui_payloads(base=Path("/var/tmp"), proc=Path("/proc"), *, minimum_age=900):
    """Remove only abandoned PCC GUI uploads; never touch archives or state.

    The active process is identified through procfs. Ambiguous/inaccessible
    process information means skip deletion, not assume the payload is idle.
    """
    removed = 0
    cutoff = time.time() - minimum_age
    for work in base.glob("pcc-gui.*"):
        if not re.fullmatch(r"pcc-gui\.[A-Za-z0-9]{8}", work.name):
            continue
        try:
            info = work.lstat()
            if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700:
                continue
            names = {p.name for p in work.iterdir()}
            image = work / "PlexConfigControl-images.tar.gz"
            if names not in ({"setup.py"}, {"setup.py", image.name}):
                continue
            script = work / "setup.py"
            si = script.lstat()
            if (not stat.S_ISREG(si.st_mode) or si.st_uid != info.st_uid
                    or stat.S_IMODE(si.st_mode) != 0o600 or si.st_nlink != 1):
                continue
            # Filename and mode alone do not establish that a temporary
            # script belongs to PCC. Read the exact native-installer marker
            # before deleting an orphaned upload.
            with script.open("rb") as payload:
                if not payload.read(256).startswith(
                        b"#!/usr/bin/env python3\n# PlexConfigControl installer for TrueNAS x86-64.\n"):
                    continue
            if image.name in names:
                image_info = image.lstat()
                if (not stat.S_ISREG(image_info.st_mode) or image_info.st_uid != info.st_uid
                        or stat.S_IMODE(image_info.st_mode) != 0o600 or image_info.st_nlink != 1):
                    continue
            # A different SSH session can be uploading before its wrapper starts.
            if max(info.st_mtime, si.st_mtime, image_info.st_mtime if image.name in names else 0) > cutoff:
                continue
            needle = str(work).encode()
            busy = False
            for process in proc.iterdir():
                if not process.name.isdigit():
                    continue
                try:
                    if needle in (process / "cmdline").read_bytes():
                        busy = True
                        break
                    cwd = os.readlink(process / "cwd")
                    if cwd == str(work) or cwd.startswith(str(work) + "/"):
                        busy = True
                        break
                except FileNotFoundError:
                    continue
                except OSError:
                    busy = True
                    break
            if busy:
                continue
            image.unlink(missing_ok=True)
            script.unlink()
            work.rmdir()
            removed += 1
        except OSError:
            continue
    return removed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("krok", nargs="?", default="instaluj", choices=("sprawdz", "certyfikat", "ustawienia", "instaluj", "aktualizuj", "napraw-polaczenie", "odinstaluj"))
    parser.add_argument("--ip", type=ipaddress.IPv4Address)
    parser.add_argument("--api-host", help="Nazwa DNS w istniejącym certyfikacie HTTPS TrueNAS.")
    parser.add_argument("--ca", type=Path, help="Publiczny plik PEM zaufanej CA TrueNAS.")
    parser.add_argument("--prywatny", type=Path)
    parser.add_argument("--archiwa", type=Path)
    parser.add_argument("--folder")
    parser.add_argument("--prefiks", default="PlexConfig")
    parser.add_argument("--port", type=int)
    parser.add_argument("--wznow", type=Path, help="Plik settings.json z przerwanej instalacji.")
    parser.add_argument("--desktop", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--ssh-connection", nargs="*", default=(), help=argparse.SUPPRESS)
    parser.add_argument("--gui", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.gui:
        from plexconfigcontrol.setup_protocol import enable
        enable()
    if os.geteuid() != 0:
        parser.error("Uruchom polecenie przez sudo w Shell TrueNAS.")
    if args.wznow and args.krok != "instaluj":
        parser.error("--wznow służy wyłącznie do ponowienia instalacji.")
    # Remove orphaned remote GUI payloads from interrupted older setups.
    # The current uploader stays protected by procfs and is removed by its owner.
    removed = cleanup_stale_gui_payloads()
    if removed:
        print(f"PCC: removed {removed} abandoned GUI installer payload(s).", flush=True)
    # Private files and directories set their own modes. Keep the caller's
    # umask for the child installer that creates the archive and Logs folders.
    try:
        from truenas_api_client import Client
    except ImportError:
        parser.exit(1, "Uruchom kreator w Shell TrueNAS. Brakuje klienta API TrueNAS.\n")
    try:
        if args.wznow:
            from plexconfigcontrol.host_ownership import Ownership, maintenance_lock
            with maintenance_lock():
                journal = Ownership.open(LocalMiddleware())
                if journal.record is None or journal.record['pending_create'] or journal.record['stage'] != 'installing':
                    raise InstallError('Complete the ownership review before resuming this installation')
                if str(args.wznow) not in journal.record['private']:
                    raise InstallError('The settings file is not recorded for this installation')
                from plexconfigcontrol.host_uninstall import private_plan
                if args.wznow not in private_plan(journal.record):
                    raise InstallError('The recorded settings file is missing')
                os.environ['PCC_INSTANCE'] = journal.instance
                return deploy(args.wznow)
        automatic = args.krok == "instaluj" and not any((
            args.ip, args.api_host if not args.desktop else None, args.ca, args.prywatny, args.archiwa, args.folder, args.port,
            args.prefiks != "PlexConfig",
        ))
        installed = False
        if automatic:
            with Client() as client:
                installed = installed_app_exists(client)
            desktop_section(args.desktop, "PlexConfigControl  /  Wybór działania")
            if args.desktop:
                if args.gui:
                    from plexconfigcontrol.setup_protocol import choose_action as choose_gui_action
                    args.krok = choose_gui_action(PROMPT_LANGUAGE, installed=installed)
                else:args.krok = "aktualizuj" if installed else "instaluj"
            else:
                args.krok = choose_action(installed)
        if args.krok == 'odinstaluj':
            from plexconfigcontrol.setup_protocol import emit
            emit('stage', code='UNINSTALL_CHECK')
            from plexconfigcontrol.host_uninstall import uninstall
            with Client() as client:
                uninstall(LocalMiddleware(), client)
            return 0
        if args.krok == "napraw-polaczenie":
            from plexconfigcontrol.connection_repair import repair_connection
            with Client() as client:
                repair_connection(LocalMiddleware(), client, verified_ca, args.ca)
            return
        if args.krok == "aktualizuj" or (installed and args.krok == "sprawdz"):
            from plexconfigcontrol.host_update import run_update
            checking = args.krok == "sprawdz"
            desktop_section(args.desktop, "Sprawdzenie aktualizacji" if checking else "Aktualizacja PlexConfigControl")
            run_update(check_only=checking)
            if checking and input("Naciśnij Enter, aby zakończyć, lub wpisz 1, aby przejść do aktualizacji: ").strip() == "1":
                desktop_section(args.desktop, "Aktualizacja PlexConfigControl")
                run_update()
            return 0
        if args.krok == "wznowienie":
            desktop_section(args.desktop, "Wznów instalację")
            with Client() as client:
                config = review_resume(client, choose_resume_directory(client))
            if input("Wpisz tak, aby wznowić instalację z tych ustawień: ").strip().lower() != "tak":
                raise ValueError("Przygotowanie anulowane.")
            return deploy(config, confirmed=True, desktop=args.desktop)
        from plexconfigcontrol.host_ownership import Ownership, maintenance_lock
        with maintenance_lock():
            if args.krok in ('instaluj', 'ustawienia') or (automatic and args.krok == 'sprawdz'):
                args.ownership = Ownership.open(LocalMiddleware())
                if args.ownership.record is not None:
                    raise InstallError('Complete Uninstall or review the previous installation before reinstalling')
            needs_dataset = args.krok != "certyfikat" and args.archiwa is None
            if args.ip is None or needs_dataset:
                with Client() as client:
                    addresses = local_ipv4_addresses(client) if args.ip is None else []
                    choices = available_archive_datasets(client) if needs_dataset else []
            desktop_section(args.desktop, "1 / 3  Serwer i miejsce na kopie")
            if args.ip is None:
                args.ip = ssh_server_address(args.ssh_connection, addresses) if args.desktop else None
                if args.ip is None:
                    args.ip = ask_ipv4_address(addresses)
                else:
                    print(f"Adres TrueNAS z połączenia SSH: {args.ip}")
            if needs_dataset:
                args.archiwa = ask_archive_parent(choices)
            if args.krok != "certyfikat":
                args.archiwa = archive_parent(args.archiwa)
                if args.folder is None:
                    if args.desktop:
                        args.archive_selection = None
                        api = LocalMiddleware()

                        def review_existing(folder):
                            plan = archive_plan(api, args.archiwa, folder, args.prefiks,
                                                _zfs(api, str(args.archiwa)), reuse_existing=True)
                            if plan.existing is None:
                                raise InstallError("Folder kopii zmienił się podczas wyboru.")
                            args.archive_selection = destination_identity(plan.existing)

                        args.folder = ask_archive_folder(args.archiwa, reuse=review_existing)
                    else:
                        args.folder = ask_archive_folder(args.archiwa)
                if args.port is None:
                    args.port = 8787 if args.desktop and panel_port_available(args.ip, 8787) else ask_panel_port(args.ip)
                if not 1024 <= args.port <= 65535:
                    raise ValueError("Podaj port od 1024 do 65535.")
                args.prywatny = args.prywatny or Path(*args.archiwa.parts[:3]) / "PCC-Private"
                print(f"Wybrany folder kopii: {args.archiwa / args.folder}", flush=True)
            elif args.prywatny is None:
                args.prywatny = Path(input("Prywatny katalog poza SMB (np. /mnt/Pula/PCC-Private): ").strip())
            desktop_section(args.desktop, "2 / 3  Sprawdzenie ustawień")
            with Client() as client:
                check_host(client, args.ip)
                private = private_directory(args.prywatny)
                if args.krok == "certyfikat":
                    private.mkdir(mode=0o700, exist_ok=True)
                    private_directory(private)
                    certificate(client, args.ip, private)
                elif args.krok == "sprawdz":
                    preflight(client, args, private)
                    print("Sprawdzono wymagania lokalne. Budowa obrazów i połączenie workera zostaną sprawdzone przy instalacji.")
                    if not automatic or input("Naciśnij Enter, aby zakończyć, lub wpisz 1, aby przejść do instalacji: ").strip() != "1":
                        return
                    args.krok = "instaluj"
                    config = settings(client, args, private)
                elif args.desktop and args.krok == "instaluj":
                    with TemporaryDirectory(prefix="pcc-install-", dir="/run") as temporary:
                        config = settings(client, args, private, staging=Path(temporary))
                        desktop_section(True, "3 / 3  Instalacja PlexConfigControl")
                        result = deploy(config, confirmed=True, desktop=True, managed_private=True)
                    if result == 0:
                        desktop_section(True, "Instalacja zakończona")
                    return result
                else:
                    config = settings(client, args, private)
            if args.krok == "instaluj":
                desktop_section(args.desktop, "3 / 3  Instalacja PlexConfigControl")
                result = deploy(config, confirmed=True, desktop=args.desktop)
                if result == 0:
                    desktop_section(args.desktop, "Instalacja zakończona")
                return result
    except RenameRequired:
        parser.exit(1, "Wybrany folder kopii już istnieje. Podaj inną nazwę folderu.\n")
    except DestinationChanged as error:
        parser.exit(1, f"Przerwano: {error}\n")
    except StorageDiscoveryError as error:
        parser.exit(1, f"Nie potwierdzono konfiguracji Plexa. Sprawdź, czy aplikacja plex działa i używa osobnego iXVolume dla /config ({error.code}).\n")
    except (ValueError, FileExistsError, FileNotFoundError, ssl.SSLError, InstallError, PlexRuntimeError) as error:
        parser.exit(1, f"Przerwano: {error}\n")
    except (EOFError, KeyboardInterrupt):
        parser.exit(1, "Przerwano przez użytkownika. Jeśli kreator rozpoczął instalację, sprawdź jej stan w Apps.\n")
    except Exception as error:
        parser.exit(1, f"Przerwano ({type(error).__name__}). Sprawdź stan konta i plików przed ponowieniem.\n")


if __name__ == "__main__":
    raise SystemExit(main())
