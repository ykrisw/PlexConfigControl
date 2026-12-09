"""Durable single-operation state, stored under the application's ixVolume."""
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from .operations import Operation, Phase


class StateStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.directory / 'operations.sqlite3'
        with self._connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS operation '
                       '(id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS snapshot_creation '
                       '(id INTEGER PRIMARY KEY CHECK(id=1), snapshot TEXT NOT NULL, txg TEXT NOT NULL)')
            db.execute('INSERT OR IGNORE INTO operation VALUES (1, ?)',
                       (json.dumps(asdict(Operation())),))
        self.path.chmod(0o600)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.execute('PRAGMA synchronous=FULL')
        return db

    def record_snapshot_creation(self, identifier, transaction):
        # Separate from the operation JSON so older versions can still start
        # after an interrupted update or a rollback.
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            operation = json.loads(db.execute(
                'SELECT payload FROM operation WHERE id=1').fetchone()[0])
            if operation.get('snapshot_id') != identifier:
                raise ValueError('Snapshot intent changed')
            db.execute('INSERT OR REPLACE INTO snapshot_creation VALUES (1, ?, ?)',
                       (identifier, transaction))

    def snapshot_creation(self, identifier):
        with self._connect() as db:
            row = db.execute('SELECT txg FROM snapshot_creation WHERE id=1 AND snapshot=?',
                             (identifier,)).fetchone()
        return row[0] if row else None

    @contextmanager
    def transaction(self):
        """Serialize state transitions. Never perform network I/O inside this lock.

        Record snapshot intent in a committed transaction BEFORE calling TrueNAS.
        On timeout retain intent and reconcile the exact snapshot; never retry
        creation using another name while the earlier result remains uncertain.
        """
        db = self._connect()
        try:
            db.execute('BEGIN IMMEDIATE')
            payload = json.loads(db.execute(
                'SELECT payload FROM operation WHERE id=1').fetchone()[0])
            payload['phase'] = Phase(payload['phase'])
            operation = Operation(**payload)
            yield operation
            db.execute('UPDATE operation SET payload=? WHERE id=1',
                       (json.dumps(asdict(operation)),))
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()
