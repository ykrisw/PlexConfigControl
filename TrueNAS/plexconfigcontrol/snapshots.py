"""Dataset-scoped snapshot coordinator over an injected TrueNAS API client.

The API key itself may have broader privileges. This restricts application calls;
transport authentication, TLS and durable coordinator integration are separate.
"""
import re
import uuid
from .plex import PlexStatus

class SnapshotError(RuntimeError):
    pass

class Snapshots:
    def __init__(self, api, store, dataset):
        if not isinstance(dataset,str) or not dataset or '@' in dataset or any(c.isspace() for c in dataset) or any(p in ('', '.', '..') for p in dataset.split('/')):
            raise ValueError('Invalid dataset')
        self.api, self.store, self.dataset = api, store, dataset

    def _check(self, identifier):
        prefix = self.dataset + '@'
        if not isinstance(identifier,str) or not identifier.startswith(prefix) or not re.fullmatch(r'pcc-(backup|restore)-[0-9a-f]{32}', identifier[len(prefix):]):
            raise SnapshotError('Snapshot is outside the configured scope')

    def create(self):
        # Persist intent before network I/O. A timeout leaves this exact identity
        # outstanding, including if TrueNAS created it but the reply was lost.
        with self.store.transaction() as operation:
            if operation.kind not in ('BACKUP', 'RESTORE'):
                raise SnapshotError('No active operation')
            name = 'pcc-' + operation.kind.lower() + '-' + uuid.uuid4().hex
            operation.record_snapshot_intent(self.dataset, name)
            identifier = operation.snapshot_id
        created = self.api.call('pool.snapshot.create', {
            'dataset': self.dataset, 'name': name, 'recursive': False,
        })
        snapshot = self._query(identifier)
        if snapshot is None:
            raise SnapshotError('Snapshot creation was not confirmed')
        transaction = snapshot.get('createtxg')
        if (isinstance(created, dict) and created.get('id') == identifier
                and isinstance(transaction, str) and created.get('createtxg') == transaction
                and re.fullmatch(r'[1-9][0-9]{0,19}', transaction)):
            with self.store.transaction() as operation:
                if operation.snapshot_id != identifier:
                    raise SnapshotError('Snapshot intent changed')
                operation.snapshot_createtxg = transaction
        return identifier

    def _query(self, identifier):
        self._check(identifier)
        rows = self.api.call('pool.snapshot.query', [['id', '=', identifier]])
        # A malformed response is neither proof of existence nor of absence.
        # In particular None/{} must never clear a retained snapshot intent.
        if not isinstance(rows,list) or len(rows)>1:
            raise SnapshotError('Snapshot query response could not be verified')
        if rows and (not isinstance(rows[0],dict) or rows[0].get('id')!=identifier):
            raise SnapshotError('Snapshot query identity could not be verified')
        return rows[0] if rows else None

    def exists(self, identifier):
        return self._query(identifier) is not None

    def remove(self, *, verify_creation=False):
        # Caller must hold the operation-wide lock, and require web confirmation
        # for manual removal. No deletion during an active archive/rollback task.
        with self.store.transaction() as operation:
            identifier, transaction = operation.snapshot_id, operation.snapshot_createtxg
        if not identifier:
            raise SnapshotError('No outstanding snapshot')
        snapshot = self._query(identifier)
        if snapshot is not None:
            if verify_creation and (not transaction or snapshot.get('createtxg') != transaction):
                raise SnapshotError('Snapshot creation identity could not be confirmed')
            self.api.call('pool.snapshot.delete', identifier,
                          {'defer': False, 'recursive': False})
        if self.exists(identifier):
            raise SnapshotError('Snapshot remains; new operations must stay blocked')
        with self.store.transaction() as operation:
            operation.confirm_snapshot_absent(identifier)

    def rollback(self):
        with self.store.transaction() as operation:
            if operation.kind != 'RESTORE':
                raise SnapshotError('Rollback is only available for Restore')
            identifier = operation.snapshot_id
        if not identifier:
            raise SnapshotError('No recovery snapshot')
        self._check(identifier)
        if PlexStatus(self.api).read()['state'] != 'STOPPED':
            raise SnapshotError('Plex must be confirmed STOPPED before rollback')
        if not self.exists(identifier):
            raise SnapshotError('Recovery snapshot is missing')
        self.api.call('pool.snapshot.rollback', identifier, {
            'recursive': False, 'recursive_clones': False,
            'force': False, 'recursive_rollback': False,
        })
        # Never clear snapshot intent here: rollback data must be independently
        # verified and a failed Restore retains its emergency snapshot.
