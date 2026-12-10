"""Complete Uninstall over the desktop installer's existing admin connection."""
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from .host_install import APP, APPS_MOUNT, InstallError
from .host_ownership import (LABEL, ORDER, PRIVATE_FILES, STATE, Ownership, app_datasets,
                             command, fingerprint, maintenance_lock, query_one, sync)
from .host_update import _details, _ensure_idle, _ensure_no_app_job
from .image_bundle import REPOSITORIES, docker, inspect, remove_probe
from .locking import OperationBusy, operation_lock
from .plex_storage import _zfs
from .setup_protocol import confirm_uninstall, emit

PROJECT = 'ix-' + APP
APP_CONFIG = Path(APPS_MOUNT) / 'app_configs' / APP


def compose_identity(compose, instance):
    services = compose['services']
    _details(compose)
    if any(service.get('labels', {}).get(LABEL) != instance for service in services.values()):
        raise InstallError('Apps configuration does not match the recorded PCC instance')
    return hashlib.sha256(json.dumps(compose, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def app_status(api):
    rows = api.call('app.query', [['name', '=', APP]], {'select': ['name', 'custom_app', 'state']})
    if not isinstance(rows, list) or len(rows) > 1 or any(row['name'] != APP for row in rows):
        raise InstallError('PCC Apps inventory is uncertain')
    return rows[0] if rows else None


def confirm_app_absent(api):
    _ensure_no_app_job(api)
    if app_status(api):
        raise InstallError('TrueNAS nadal widzi aplikację PCC. Sprawdź Apps i ponów deinstalację.')
    # Middleware drops app metadata before removing the installed configuration.
    if os.path.lexists(APP_CONFIG):
        raise InstallError('Pozostała konfiguracja aplikacji PCC. Wymagana jest kontrola administratora.')


def docker_project(compose, instance):
    label = 'com.docker.compose.project=' + PROJECT
    container_ids = docker('ps', '-aq', '--no-trunc', '--filter', 'label=' + label).split()
    if container_ids:
        containers = json.loads(docker('inspect', '--type', 'container', *container_ids))
        for container in containers:
            labels = container['Config']['Labels']
            if (labels.get(LABEL) != instance or labels.get('com.docker.compose.service')
                    not in compose['services']):
                raise InstallError('A container in the PCC project has unconfirmed ownership')
    networks = docker('network', 'ls', '--filter', 'label=' + label, '--format', '{{.Name}}').split()
    volumes = docker('volume', 'ls', '--filter', 'label=' + label, '--format', '{{.Name}}').split()
    if set(networks) - {PROJECT + '_default'} or set(volumes) - {
            PROJECT + '_' + name for name in compose.get('volumes', {})}:
        raise InstallError('Unexpected Docker project volume or network')
    # A container outside this project may be attached to a shared network/volume.
    for name in networks:
        network, = json.loads(docker('network', 'inspect', name))
        if (network.get('Labels', {}).get(LABEL) != instance
                or set(network.get('Containers') or {}) - set(container_ids)):
            raise InstallError('The PCC project network is also used by another application')
    for name in volumes:
        users = docker('ps', '-aq', '--no-trunc', '--filter', 'volume=' + name).split()
        volume, = json.loads(docker('volume', 'inspect', name))
        if volume.get('Labels', {}).get(LABEL) != instance or set(users) - set(container_ids):
            raise InstallError('The PCC project volume is also used by another application')
    return container_ids, networks, volumes


def verify_dataset_users(owned_containers):
    foreign = set(docker('ps', '-aq', '--no-trunc').split()) - set(owned_containers)
    if foreign:
        containers = json.loads(docker('inspect', '--type', 'container', *sorted(foreign)))
        if {container['Id'] for container in containers} != foreign:
            raise InstallError('Cannot verify Docker container storage')
        for container in containers:
            for mount in container['Mounts']:
                source = mount.get('Source')
                if source and Path(source).resolve().is_relative_to(STATE):
                    raise InstallError('Inny kontener używa datasetu PCC. Wymagana jest kontrola administratora.')


def identity_snapshot(client, record):
    current = {}
    identities = record['identities']
    for kind in ORDER:
        saved = identities.get(kind)
        if saved is None:
            continue
        row = query_one(client, kind, 'id', saved['id'])
        field = 'username' if kind == 'user' else 'name'
        same_name = query_one(client, kind, field, saved[field])
        if row is None and same_name is None:
            continue
        if row is None or same_name is None or row['id'] != same_name['id'] or fingerprint(kind, row) != saved:
            raise InstallError(f'Identity changed for {kind}; it was not removed')
        current[kind] = row
    user, group, key = (current.get(kind) for kind in ('user', 'group', 'api_key'))
    if user:
        keys = client.call('api_key.query', [['username', '=', user['username']]], {'select': ['id']})
        if keys != ([{'id': key['id']}] if key else []):
            raise InstallError('The recorded PCC user has another API key')
    if key and (not user or key['user_identifier'] != user['id']):
        raise InstallError('The PCC key belongs to a different account')
    if group:
        if set(group['users']) - ({user['id']} if user else set()):
            raise InstallError('The PCC group has other members')
        for privilege in client.call('privilege.query'):
            if (any(entry['gid'] == group['gid'] for entry in privilege['local_groups'])
                    and privilege['id'] != current.get('privilege', {}).get('id')):
                raise InstallError('Another privilege uses the PCC group')
    return current


def remove_identity(client, journal, kind):
    row = identity_snapshot(client, journal.record).get(kind)
    if row is not None:
        options = {'user': {'delete_group': False}, 'group': {'delete_users': False}}
        arguments = [options[kind]] if kind in options else []
        client.call(f'{kind}.delete', row['id'], *arguments)
        if identity_snapshot(client, journal.record).get(kind) is not None:
            raise InstallError(f'TrueNAS did not confirm removal of {kind}')
    if kind not in journal.record['removed']:
        journal.record['removed'].append(kind)
        journal.save()
    print(f'{kind}: absence verified', flush=True)


def remove_images(record):
    from .image_bundle import ID
    for reference, identity in record['images'].items():
        repository, _, tag = reference.partition(':')
        if repository not in REPOSITORIES or not re.fullmatch(r'(pcc|update)-[a-f0-9]{32}|bundle-[a-f0-9]{40}', tag) or not ID.fullmatch(identity):
            raise InstallError('Unrecognized image in ownership record')
        image = inspect(reference)
        if image is None:
            continue
        tags = set(image.get('RepoTags') or [])
        if (image['Id'] != identity or docker('ps', '-aq', '--filter', 'ancestor=' + identity)
                or image.get('RepoDigests')
                or any(record['images'].get(tag) != identity for tag in tags)):
            raise InstallError(f'PCC image is shared or has changed: {reference}')
        docker('image', 'rm', '--no-prune', reference)
        if inspect(reference) is not None:
            raise InstallError(f'Docker did not confirm removal of {reference}')


def private_plan(record):
    paths = []
    for name, identity in record['private'].items():
        path = Path(name)
        if (path.parts[:2] != ('/', 'mnt') or len(path.parts) < 5
                or path.name not in PRIVATE_FILES or path.resolve() != path):
            raise InstallError('Unexpected private PCC path')
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        owner, mode = PRIVATE_FILES[path.name]
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != owner
                or stat.S_IMODE(info.st_mode) != mode or [info.st_dev, info.st_ino] != identity):
            raise InstallError('A private PCC file changed; no file was removed')
        paths.append(path)
    return paths


def remove_private(record):
    for path in private_plan(record):
        path.unlink()
        sync(path.parent)
    directory = record.get('private_created')
    if directory:
        path = Path(directory)
        if path.exists():
            info = path.lstat()
            if (path.resolve() != path or not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
                    or [info.st_dev, info.st_ino] != record['private_directory_id'] or any(path.iterdir())):
                raise InstallError('The private PCC directory is no longer empty or verified')
            path.rmdir()
            sync(path.parent)


def remove_owned_app(api, client, journal):
    record = journal.record
    _ensure_no_app_job(api)
    app = app_status(api)
    datasets = app_datasets(api, journal.dataset)
    if any(record['datasets'].get(name) != guid for name, guid in datasets.items()):
        raise InstallError('A PCC dataset has no matching ownership record')
    compose = api.call('app.config', APP) if app else None
    if app and (not record['app'] or app['custom_app'] is not True
                or compose_identity(compose, journal.instance) != record['app']):
        raise InstallError('Cannot confirm ownership of the installed custom app')
    if compose:
        update, _ = _details(compose)
        if os.path.lexists(update) or os.path.lexists(update.with_name('connection-repair.json')):
            raise InstallError('Finish or recover the interrupted PCC maintenance before uninstalling')
    # Persist the verified Compose service names before asking middleware to
    # delete the app. A retry can still recognize its containers after app.config is gone.
    services = compose['services'] if compose else record.get('uninstall_services', [])
    residual_project = {'services': dict.fromkeys(services), 'volumes': dict.fromkeys(record.get('volumes', []))}
    if not app:
        confirm_app_absent(api)
    if app and datasets != record['datasets']:
        raise InstallError('PCC dataset inventory changed')
    if datasets:
        snapshots = command('zfs', 'list', '-H', '-t', 'snapshot', '-o', 'name', '-r', next(iter(sorted(datasets))))
        if snapshots:
            raise InstallError('PCC datasets contain snapshots; they were not removed')
    containers, _, _ = docker_project(compose if app else residual_project, journal.instance)
    if datasets:
        verify_dataset_users(containers)
    identity_snapshot(client, record)
    private_plan(record)
    print('Scope: recorded PCC app, images, identities and private files. Plex, archives, logs and snapshots are preserved.')
    summary = ', '.join([*(row.get('username') or row['name'] for row in record['identities'].values()),
                         *(record['images']), *(record['datasets']), *(record['private'])])
    emit('stage', code='UNINSTALL_CONFIRM')
    if not confirm_uninstall(summary[:650]):
        raise InstallError('Complete Uninstall cancelled')
    # Keep the worker's own lock from the idle check through the confirmed
    # stop. An already deleted app cannot run workers through the PCC project.
    emit('stage', code='UNINSTALL_REMOVE')
    state = STATE / 'state'
    has_state = state.is_dir()
    if has_state and (state.resolve(strict=True) != state or _zfs(api, str(state)) != (
            f'{journal.dataset}/app_mounts/{APP}/state', str(state))):
        raise InstallError('PCC operation state is not on its recorded dataset')
    with operation_lock(state) if has_state else nullcontext():
        _ensure_no_app_job(api)
        if has_state:
            _ensure_idle()
        if app:
            if app_status(api) != app or api.call('app.config', APP) != compose:
                raise InstallError('Apps state changed after review')
            if not has_state:
                raise InstallError('The PCC operation state is unavailable')
            if app['state'] not in ('RUNNING', 'STOPPED', 'CRASHED'):
                raise InstallError('Wait until PCC app maintenance has finished')
            if app['state'] != 'STOPPED':
                api.stop()
            stopped = app_status(api)
            if not stopped or stopped['state'] != 'STOPPED':
                raise InstallError('TrueNAS did not confirm PCC STOP')
            record['stage'] = 'stopped'
            record['uninstall_services'] = sorted(services)
            journal.save()
        remove_identity(client, journal, 'api_key')
        if app:
            docker_project(compose, journal.instance)
            if app_datasets(api, journal.dataset) != datasets:
                raise InstallError('PCC dataset inventory changed before removal')
            # TrueNAS 27 removed force_remove_ix_volumes. TrueNAS 25.10
            # defaults it to false, so both releases accept this payload.
            try:
                api._call('app.delete', (APP, {'remove_ix_volumes': False, 'remove_images': False}), job=True)
            except InstallError:
                # A lost response may follow a completed delete. Never submit it twice here.
                pass
        confirm_app_absent(api)
        containers, networks, volumes = docker_project(residual_project, journal.instance)
        if containers:
            for identifier in containers:
                # The complete ID and ownership were verified above. Docker
                # refuses a running container without force.
                docker('container', 'rm', identifier)
            containers, networks, volumes = docker_project(residual_project, journal.instance)
            if containers:
                raise InstallError('Docker did not confirm removal of the PCC containers')
        for name in volumes:
            docker('volume', 'rm', name)
        for name in networks:
            docker('network', 'rm', name)
    if any(docker_project(residual_project, journal.instance)):
        raise InstallError('Docker still reports resources in the PCC project')
    # Release the lock and its open directory descriptor before ZFS unmounts state.
    # The host maintenance lock remains held and the app and workers are absent.
    for name in sorted(datasets, key=lambda name: (-name.count('/'), name)):
        confirm_app_absent(api)
        verify_dataset_users([])
        remaining = app_datasets(api, journal.dataset)
        if any(datasets.get(candidate) != guid for candidate, guid in remaining.items()):
            raise InstallError('Dataset changed during cleanup')
        if name not in remaining:
            continue
        # pool.dataset.delete can reject internal ix-apps paths and remove
        # attachments. A plain ZFS destroy refuses snapshots, children and busy mounts.
        try:
            command('zfs', 'destroy', name)
        except (OSError, subprocess.SubprocessError):
            raise InstallError('Nie usunięto datasetu PCC. Sprawdź migawki i użycie datasetu.') from None
    confirm_app_absent(api)
    if app_datasets(api, journal.dataset):
        raise InstallError('TrueNAS did not confirm removal of the PCC datasets')
    if os.path.lexists(STATE) and (
            STATE.resolve() != STATE or not STATE.is_dir() or any(STATE.iterdir())):
        raise InstallError('W katalogu montowania PCC pozostały dane. Wymagana jest kontrola administratora.')
    record['stage'] = 'app_removed'
    journal.save()
    emit('stage', code='UNINSTALL_CLEANUP')
    for kind in ORDER[1:]:
        remove_identity(client, journal, kind)
    remove_images(record)
    for name in record.get('probes', []):
        remove_probe(name, journal.instance)
    remove_private(record)
    journal.finish()
    emit('uninstalled')


def uninstall(api, client):
    with maintenance_lock():
        _ensure_no_app_job(api)
        journal = Ownership.open(api)
        if journal.record is None:
            candidates = []
            for kind in ORDER:
                field = 'username' if kind == 'user' else 'name'
                row = query_one(client, kind, field, APP)
                if row:
                    candidates.append(f'{kind} ID {row["id"]}')
            detail = ', '.join(candidates) or 'no matching identity records'
            raise InstallError(f'No ownership journal. Review legacy records with the administrator: {detail}. Nothing was removed.')
        if journal.record['pending_create'] == 'app' and journal.record['datasets']:
            # The labeled Compose and ZFS dataset IDs can reconcile a lost
            # acknowledgement after configure, while an unlabeled bootstrap cannot.
            app = app_status(api)
            if (app and app['custom_app'] and app_datasets(api, journal.dataset) == journal.record['datasets']):
                journal.record['app'] = compose_identity(api.call('app.config', APP), journal.instance)
                journal.record['pending_create'] = None
                journal.save()
        if journal.record['pending_create']:
            raise InstallError('A creation request was interrupted without confirmed identity. Administrator review is required.')
        try:
            remove_owned_app(api, client, journal)
        except OperationBusy as error:
            raise InstallError('Backup, Restore or Recovery is currently active') from error
