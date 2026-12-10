"""Reconcile only obsolete snapshots with the same proof used by Recovery."""
from contextlib import closing
import re
import sqlite3

from .host_install import InstallError
from .plex_storage import discover_plex_storage


TEMPORARY = re.compile(r'pcc-(backup|restore)-[a-f0-9]{32}')
TXG = re.compile(r'[1-9][0-9]{0,19}')


def creation_proof(state):
    # The caller holds the operation lock and has verified there is no active
    # operation, outstanding snapshot intent or pending publication.
    path = state / 'operations.sqlite3'
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='snapshot_creation'").fetchone()
        rows = db.execute('SELECT id, snapshot, txg FROM snapshot_creation LIMIT 2').fetchall() if table else []
    if not rows:
        return None
    if len(rows) == 1:
        key, identifier, txg = rows[0]
        if (key == 1 and isinstance(identifier, str) and isinstance(txg, str)
                and re.fullmatch(r'[\w./:-]+@' + TEMPORARY.pattern, identifier, re.ASCII) and TXG.fullmatch(txg)):
            return identifier, txg
    raise InstallError('Nie można potwierdzić zapisu własności migawki PCC.')


def snapshot_inventory(client, filters):
    rows = client.call('pool.snapshot.query', filters, {'select': ['id', 'createtxg']})
    if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get('id'), str)
            or not isinstance(row.get('createtxg'), str) for row in rows):
        raise InstallError('Nie można potwierdzić listy migawek.')
    result = {row['id']: row['createtxg'] for row in rows}
    if len(result) != len(rows):
        raise InstallError('Nie można potwierdzić listy migawek.')
    return result


def obsolete_snapshots(api, client, state, scope):
    proof = creation_proof(state)
    if not scope:
        # A legacy journal may no longer have Compose. Establish the Plex
        # dataset independently only if its remembered snapshot still exists.
        if not proof:
            return {}
        rows = snapshot_inventory(client, [['id', '=', proof[0]]])
        if not rows:
            return {}
        scope = discover_plex_storage(api).dataset
        if proof[0].partition('@')[0] != scope:
            raise InstallError('Migawka PCC wymaga weryfikacji administratora.')
    rows = snapshot_inventory(client, [['dataset', '=', scope], ['snapshot_name', '^', 'pcc-']])
    prefix = scope + '@'
    if any(not name.startswith(prefix) for name in rows):
        raise InstallError('Nie można potwierdzić listy migawek.')
    candidates = {name: txg for name, txg in rows.items() if TEMPORARY.fullmatch(name[len(prefix):])}
    if candidates and (not proof or candidates != dict([proof])):
        raise InstallError('Migawka PCC wymaga weryfikacji administratora.')
    return candidates


def remove_obsolete_snapshot(client, name, txg):
    filters = [['id', '=', name]]
    rows = snapshot_inventory(client, filters)
    if not rows:
        return
    if rows != {name: txg}:
        raise InstallError('Migawka PCC wymaga weryfikacji administratora.')
    client.call('pool.snapshot.delete', name, {'defer': False, 'recursive': False})
    if snapshot_inventory(client, filters):
        raise InstallError('TrueNAS nadal widzi migawkę PCC.')
