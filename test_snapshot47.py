"""Exercise the QNAP preflight without contacting a NAS."""
from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock, patch


class SnapshotInspectionTests(unittest.TestCase):
    def setUp(self):
        self.inspect = runpy.run_path(
            str(Path(__file__).with_name('pcc-qnap-snapshot47.py'))
        )['inspect']
        self.script = self.inspect.__globals__
        self.api = Mock()
        self.api.snapshots.return_value = [
            {'id': '91', 'name': self.script['NATIVE_NAME']},
        ]
        self.api.snapshot_count.return_value = 1
        self.zfs = {self.script['TARGET']: '200', self.script['MANUAL']: '201'}

    def inspect_properties(self, properties):
        with patch.dict(self.script, {'zfs_inventory': Mock(return_value=self.zfs),
                                      'read': Mock(return_value=properties)}):
            try:
                return self.inspect(self.api, 4, '91', '200')
            finally:
                self.api._exchange_xml.assert_not_called()

    def test_accepts_both_empty_clone_representations(self):
        for clones in ('-', ''):
            with self.subTest(clones=clones):
                native, zfs = self.inspect_properties(
                    f'guid\t200\nuserrefs\t0\nclones\t{clones}\ndefer_destroy\toff\n'
                )
                self.assertEqual(native, {'91': self.script['NATIVE_NAME']})
                self.assertEqual(zfs, self.zfs)

    def test_rejects_clones_and_missing_clone_property(self):
        for row in ('clones\tzpool1/clone\n', 'clones\tzpool1/a,zpool1/b\n',
                    'clones\t \n', ''):
            with self.subTest(row=row), self.assertRaises(self.script['Stop']):
                self.inspect_properties(f'guid\t200\nuserrefs\t0\n{row}defer_destroy\toff\n')

    def test_still_rejects_guid_drift_holds_and_deferred_destruction(self):
        for guid, refs, deferred in (('999', '0', 'off'), ('200', '1', 'off'), ('200', '0', 'on')):
            with self.subTest(guid=guid, refs=refs, deferred=deferred), self.assertRaises(self.script['Stop']):
                self.inspect_properties(
                    f'guid\t{guid}\nuserrefs\t{refs}\nclones\t\ndefer_destroy\t{deferred}\n'
                )


if __name__ == '__main__':
    unittest.main()
