"""Run with PCC_QNAP_SOURCE pointing at the prepared native source tree."""
import contextlib
import ctypes
import io
import json
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from xml.etree import ElementTree
from unittest.mock import Mock, patch

sys.path.insert(0, os.environ['PCC_QNAP_SOURCE'])
from plexconfigcontrol.qnap_eventlog import LoggedPanelHistory, panel_event, flush_events
from plexconfigcontrol import qnap_restore as restore
from plexconfigcontrol.qnap_discovery import QnapPlexInstallation
from plexconfigcontrol.qnap_worker import check_cancelled
from plexconfigcontrol.qnap_service import EVENT_BASE, QnapBackupService

class Service:
    def __init__(self,root):
        self.owner=root/'owner';self.owner.mkdir()
        self.location=self.owner/'location.json';self.mutex=threading.RLock();self.busy=False;self.api=object()
        self.stopping=threading.Event();self.clock=lambda:100
        self.folder=root/'archives';self.folder.mkdir();(self.folder/'Logs').mkdir()
        i=(self.folder/'Logs').stat();self.binding={'logs_identity':[i.st_dev,i.st_ino],'uid':os.getuid(),'gid':os.getgid()}
    def _binding(self):return self.binding,self.folder
    def check_cancelled(self):check_cancelled(self.stopping)

class Events(unittest.TestCase):
    def test_photo_event_queues_before_folder_and_survives_history_clear(self):
        with tempfile.TemporaryDirectory() as folder:
            service=Service(Path(folder))
            data={'id':'a'*32,'kind':'PROFILE_PHOTO','status':'SUCCESS','action':'updated'}
            self.assertTrue(panel_event(service,data)['pending'])
            self.assertFalse(list((service.folder/'Logs').iterdir()))
            service.location.write_text('{}');flush_events(service)
            files=list((service.folder/'Logs').iterdir());self.assertEqual(len(files),1)
            self.assertEqual(json.loads(files[0].read_text())['kind'],'PROFILE_PHOTO')
            flush_events(service);self.assertEqual(list((service.folder/'Logs').iterdir()),files)
    def test_arbitrary_event_payload_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):panel_event(Service(Path(folder)),{'password':'secret'})

class HistoryDetails(unittest.TestCase):
    def test_inline_cancel_and_deletion_are_distinguished_from_missing_log(self):
        with tempfile.TemporaryDirectory() as folder:
            service=Service(Path(folder))
            service.history=Mock()
            cases = [
                ('RESTORE','CANCELLED','Restore preparation was cancelled.'),
                ('ARCHIVE_DELETE','SUCCESS','Deleted archives: PlexConfig_test.tar.gz'),
            ]
            for kind,status,log in cases:
                service.history.detail.return_value={'id':1,'kind':kind,'status':status,'log':log}
                self.assertEqual(QnapBackupService.history_detail(service,EVENT_BASE+1)['log'],log)
            service.history.detail.return_value={'id':1,'kind':'RESTORE','status':'SUCCESS',
                'log':'plex-restore-2026-12-09_12-00-00-12345678.log'}
            self.assertIn('Permanent operation log is unavailable',QnapBackupService.history_detail(service,EVENT_BASE+1)['log'])
            service.history.detail.return_value={'id':1,'kind':'RESTORE','status':'SUCCESS','log':'../untrusted.log'}
            self.assertEqual(QnapBackupService.history_detail(service,EVENT_BASE+1)['log'],'Operation log is unavailable.')


class Restore(unittest.TestCase):
    def test_cancel_preparation_records_single_cancelled_restore(self):
        with tempfile.TemporaryDirectory() as folder:
            service=Service(Path(folder))
            service.auth_busy=False
            service.clock=lambda:42
            service.history=Mock()
            service._save=Mock()
            service.current={'state':'WAITING_FOR_PLEX_STOP','archive':'PlexConfig_test.tar.gz'}
            restore_job=restore.QnapRestore(service)
            restore_job.cleanup=Mock()
            self.assertEqual(restore_job.cancel(),{'cancelled':True})
            restore_job.cleanup.assert_called_once()
            service.history.add.assert_called_once_with(
                'RESTORE','CANCELLED','Restore preparation was cancelled.','PlexConfig_test.tar.gz')
            with self.assertRaises(restore.QnapRestoreError):
                restore_job.cancel()

    def run_restore(self,fail_mount=False,fail_verify=False,shared_parent=False):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);s=Service(root)
            live=root/'Plex';live.mkdir();(live/'data').write_text('original')
            work=root/'.pcc-restore-test';work.mkdir(mode=0o700)
            prepared=work/'prepared';prepared.mkdir();(prepared/'data').write_text('restored')
            s.current={'archive':'PlexConfig_new.tar.gz','kind':'RESTORE','restore':{'original':restore.identity(live),'prepared':restore.identity(prepared),'parent':restore.identity(root),'workspace_identity':restore.identity(work),'phase':'READY','prepared_digest':restore.tree_digest(prepared)}}
            s._save=lambda:None;s._snapshot_record=lambda *a,**k:None
            def progress(stage,*args):
                if fail_verify and stage=='VERIFYING_RESTORE':raise restore.QnapRestoreError('Injected verification failure')
            s._progress=progress
            log=root/'operation.log';s._open_log=lambda:log.open('w');s.clock=lambda:0
            if shared_parent:
                os.chmod(root,0o777)
                os.setxattr(root,'user.pcc-restore-test',b'unchanged')
            instance=restore.QnapRestore(s)
            installation=QnapPlexInstallation('1',False,str(root/'pkg'),str(live),'pool/data',str(root),'Plex',4)
            instance.paths=lambda:(installation,live,work)
            result=[];instance.finish=lambda success,error:result.append((success,error))
            @contextlib.contextmanager
            def mounted(*args,**kwargs):
                if fail_mount:raise restore.SnapshotProbeError('PROBE_SNAPSHOT_MOUNT_FAILED')
                yield type('Source',(),{'storage_identity':'pool/data@owned'})()
            def probe_run(probe):
                outcome={'created':True,'readable':False,'cleanup_confirmed':False,'error':None,'cleanup_error':None,'id':'123'}
                try:
                    probe.inspect_data('123',set());outcome.update(readable=True,cleanup_confirmed=True)
                except Exception as error:outcome['error']=str(error)
                return outcome
            with patch.object(restore,'stopped'),patch.object(restore,'open_snapshot_data',mounted),patch.object(restore.OwnedSnapshotProbe,'run',probe_run):instance._apply()
            if fail_mount:
                self.assertFalse(result[0][0]);self.assertIn('PROBE_SNAPSHOT_MOUNT_FAILED',result[0][1])
                self.assertEqual((live/'data').read_text(),'original')
                self.assertIn('APPLY_FAILURE',log.read_text());self.assertIn('SNAPSHOT_RESULT',log.read_text())
            elif fail_verify:
                self.assertFalse(result[0][0]);self.assertEqual((live/'data').read_text(),'original')
                self.assertEqual((work/'rejected/data').read_text(),'restored')
                self.assertEqual(s.current['restore']['phase'],'ROLLED_BACK')
            else:
                self.assertTrue(result[0][0],result)
                self.assertEqual((live/'data').read_text(),'restored')
                self.assertEqual((work/'previous/data').read_text(),'original')
            if shared_parent:
                self.assertEqual(root.stat().st_mode&0o777,0o777)
                self.assertEqual(os.getxattr(root,'user.pcc-restore-test'),b'unchanged')
            self.assertEqual(work.stat().st_mode&0o777,0o700)
    def test_older_glibc_uses_kernel_no_replace_without_overwriting(self):
        real=ctypes.CDLL(None,use_errno=True)
        class OldLibc:
            syscall=real.syscall
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'source').mkdir();(root/'existing').mkdir()
            fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            try:
                with patch.object(restore.ctypes,'CDLL',return_value=OldLibc()):
                    with self.assertRaises(FileExistsError):restore.rename_held(fd,'source',fd,'existing')
                    self.assertTrue((root/'source').exists())
                    restore.rename_held(fd,'source',fd,'target')
                    self.assertTrue((root/'target').is_dir());self.assertFalse((root/'source').exists())
            finally:os.close(fd)
    def test_zfs_rejecting_noreplace_keeps_occupied_targets(self):
        from unittest.mock import Mock
        def rejected(*args):ctypes.set_errno(22);return -1
        libc=type('LegacyZfs',(),{})();libc.renameat2=Mock(side_effect=rejected)
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'source').mkdir();(root/'source/data').write_text('preserve')
            (root/'existing').mkdir()
            fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            scope={'expected_source':restore.identity(root/'source'),'workspace_fd':fd,'workspace_identity':restore.identity(root)}
            try:
                with patch.object(restore.ctypes,'CDLL',return_value=libc):
                    with self.assertRaises(FileExistsError):restore.rename_held(fd,'source',fd,'existing',**scope)
                    os.symlink('missing',root/'link')
                    with self.assertRaises(FileExistsError):restore.rename_held(fd,'source',fd,'link',**scope)
                    restore.rename_held(fd,'source',fd,'target',**scope)
                    self.assertEqual((root/'target/data').read_text(),'preserve')
            finally:os.close(fd)
    def test_legacy_fallback_requires_recorded_private_workspace(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'source').mkdir();os.chmod(root,0o777)
            fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            try:
                with self.assertRaises(restore.QnapRestoreError):restore.guarded_rename_held(fd,'source',fd,'target')
                self.assertTrue((root/'source').is_dir());self.assertFalse((root/'target').exists())
            finally:os.close(fd);os.chmod(root,0o700)
    def test_legacy_zfs_verification_failure_restores_original(self):
        from unittest.mock import Mock
        def rejected(*args):ctypes.set_errno(22);return -1
        libc=type('LegacyZfs',(),{})();libc.renameat2=Mock(side_effect=rejected)
        with patch.object(restore.ctypes,'CDLL',return_value=libc):self.run_restore(fail_verify=True)
    def test_full_restore_on_zfs_rejecting_noreplace(self):
        from unittest.mock import Mock
        def rejected(*args):ctypes.set_errno(22);return -1
        libc=type('LegacyZfs',(),{})();libc.renameat2=Mock(side_effect=rejected)
        with patch.object(restore.ctypes,'CDLL',return_value=libc):self.run_restore()
    def test_qnap_777_library_restore_and_rollback_preserve_parent_permissions(self):
        from unittest.mock import Mock
        def rejected(*args):ctypes.set_errno(22);return -1
        libc=type('LegacyZfs',(),{})();libc.renameat2=Mock(side_effect=rejected)
        with patch.object(restore.ctypes,'CDLL',return_value=libc):
            self.run_restore(shared_parent=True)
            self.run_restore(fail_verify=True,shared_parent=True)
    def test_legacy_move_rejects_wrong_inode_and_exposed_workspace(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'source').mkdir()
            fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            scope={'expected_source':[0,0],'workspace_fd':fd,'workspace_identity':restore.identity(root)}
            try:
                with self.assertRaises(restore.QnapRestoreError):restore.guarded_rename_held(fd,'source',fd,'target',**scope)
                self.assertTrue((root/'source').is_dir())
                scope['expected_source']=restore.identity(root/'source');os.chmod(root,0o777)
                with self.assertRaises(restore.QnapRestoreError):restore.guarded_rename_held(fd,'source',fd,'target',**scope)
                self.assertTrue((root/'source').is_dir());self.assertFalse((root/'target').exists())
            finally:os.close(fd);os.chmod(root,0o700)
    def test_coordinator_rejects_unrecorded_directory_pair(self):
        service=type('Service',(),{})();instance=restore.QnapRestore(service)
        with self.assertRaises(restore.QnapRestoreError):instance.move('LIVE','unrecorded')
    def test_move_closes_parent_when_workspace_open_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            service = Service(root)
            service.current = {'restore': {'original': None}}
            instance = restore.QnapRestore(service)
            with patch.object(instance, 'paths', return_value=(None, root/'Plex', root/'missing')):
                with patch.object(restore.os, 'close', wraps=os.close) as close:
                    with self.assertRaises(FileNotFoundError):
                        instance.move('LIVE', 'previous')
                    close.assert_called_once()

    def test_review_can_retry_when_action_could_not_be_saved(self):
        with tempfile.TemporaryDirectory() as folder:
            service = Service(Path(folder))
            service.current = {'state': 'SUCCEEDED', 'restore': {'retained': True}}
            service.auth_busy = False
            service._save = Mock(side_effect=[OSError('state write failed'), None])
            instance = restore.QnapRestore(service)
            action = {'action': 'accept', 'confirmed': True}
            with patch.object(restore.threading, 'Thread') as thread:
                with self.assertRaises(OSError):
                    instance.retained_action(action)
                thread.assert_not_called()
                self.assertFalse(service.busy)
                self.assertEqual(instance.retained_action(action), {'accepted': True})
                thread.return_value.start.assert_called_once()

    def test_explicit_rollback_is_a_separate_success_after_restart(self):
        from plexconfigcontrol.history import History
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            service=Service(root)
            live=root/'Plex';live.mkdir();(live/'data').write_text('restored')
            work=root/'.pcc-restore-test';work.mkdir(mode=0o700)
            previous=work/'previous';previous.mkdir();(previous/'data').write_text('previous')
            log=root/'rollback.log';service._open_log=lambda:log.open('w')
            service.clock=lambda:1
            history_root=service.owner/'history'
            service.history=History(history_root)
            service.history.add('RESTORE','SUCCESS','restore.log','source.tar.gz')
            service.current={'kind':'RESTORE','state':'SUCCEEDED','archive':'source.tar.gz','log':'rollback.log',
                             'restore':{'review_action':'rollback','retained':True}}
            journal=service.owner/'job.json'
            service._save=lambda:journal.write_text(json.dumps(service.current))
            instance=restore.QnapRestore(service)
            installation=Mock()
            instance.paths=lambda:(installation,live,work)
            def rollback():
                original=previous/'data'
                (live/'data').write_text(original.read_text())
                instance.record['phase']='ROLLED_BACK'
            instance.rollback=rollback
            instance.cleanup=lambda:instance.record.update(retained=False,workspace_identity=None)
            with patch.object(restore,'stopped'):
                instance._review()
            self.assertEqual((live/'data').read_text(),'previous')
            self.assertEqual(json.loads(journal.read_text())['restore']['rollback_result'],'SUCCESS')
            self.assertEqual([(row['kind'],row['status']) for row in History(history_root).list()],
                             [('ROLLBACK','SUCCESS'),('RESTORE','SUCCESS')])
            self.assertIn('Explicit rollback verified',log.read_text())

    def test_native_directory_swap_and_verification(self):self.run_restore()
    def test_mount_failure_is_explicit_and_preserves_live(self):self.run_restore(True)


class Session(unittest.TestCase):
    def test_panel_session_diagnostics_distinguish_missing_rejected_and_accepted(self):
        from plexconfigcontrol.qnap_web import QnapWeb
        def web(environ,start):
            accepted=environ.get('HTTP_COOKIE')=='pcc_session=accepted-fixture'
            start('200 OK' if accepted else '401 Unauthorized',[('Cache-Control','no-store')])
            return [b'{}']
        web.history=Mock()
        app=QnapWeb(web,Mock())
        for cookie,expected in (('', 'COOKIE_MISSING'),('pcc_session=rejected-fixture','COOKIE_REJECTED'),
                                ('pcc_session=accepted-fixture',None)):
            start=Mock()
            self.assertEqual(app({'PATH_INFO':'/api/session','HTTP_COOKIE':cookie},start),[b'{}'])
            headers=dict(start.call_args.args[1])
            self.assertEqual(headers.get('X-PCC-Session-Check'),expected)
            self.assertNotIn('fixture',str(headers))

    def test_logout_targets_only_saved_sid_and_requires_native_expiry(self):
        from plexconfigcontrol.qnap_api import QnapApiError, QnapLocalReadOnlyApi
        from plexconfigcontrol import qnap_session
        from types import SimpleNamespace

        for accepts_logout in (True, False):
            with self.subTest(accepts_logout=accepts_logout), tempfile.TemporaryDirectory() as folder:
                owner = Path(folder)
                record = owner/'qnap-session.json'
                private_sid = 'fixture-pcc-sid'
                other_sid = 'fixture-other-sid'
                sessions = {private_sid, other_sid}
                record.write_text(json.dumps({'username':'fixture-user','sid':private_sid}))
                record.chmod(0o600)
                client = QnapLocalReadOnlyApi(443)
                client._session = private_sid

                def exchange(method, path, data):
                    if path == '/cgi-bin/authLogout.cgi':
                        self.assertEqual((method,data),('GET',{'sid':private_sid,'logout':'1'}))
                        if accepts_logout:
                            sessions.remove(data['sid'])
                        return None
                    self.assertEqual((method,path),('GET','/cgi-bin/disk/snapshot.cgi'))
                    if data['sid'] in sessions:
                        return ElementTree.fromstring('<r><authPassed>1</authPassed><result>0</result><volumeID>4</volumeID><snapshot_count>0</snapshot_count></r>')
                    return ElementTree.fromstring('<r><authPassed>0</authPassed></r>')

                with patch.object(client,'_exchange_xml',side_effect=exchange) as native, \
                     patch.object(qnap_session,'local_api',return_value=client):
                    if accepts_logout:
                        qnap_session.revoke_saved(owner, lambda: SimpleNamespace(volume_id=4))
                        self.assertFalse(record.exists())
                        self.assertEqual(sessions,{other_sid})
                    else:
                        with self.assertRaisesRegex(QnapApiError,'QNAP_SESSION_REVOCATION_UNCONFIRMED'):
                            qnap_session.revoke_saved(owner, lambda: SimpleNamespace(volume_id=4))
                        self.assertTrue(record.exists())
                        self.assertEqual(sessions,{private_sid,other_sid})
                    self.assertEqual(native.call_count,3)

    def test_temporary_network_failure_keeps_existing_authentication(self):
        from plexconfigcontrol import qnap_session
        from plexconfigcontrol.qnap_api import QnapApiError
        from types import SimpleNamespace
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            service=Service(Path(folder));service.auth_busy=False
            service.user=SimpleNamespace(pw_name='test-user')
            service.api=Mock(_session='test-session-123')
            service.api.snapshot_count.side_effect=QnapApiError('QNAP_LOCAL_API_UNAVAILABLE')
            api=service.api;service.discover=lambda:SimpleNamespace(volume_id=4)
            qnap_session.remember(service)
            self.assertEqual((service.owner/'qnap-session.json').stat().st_mode&0o777,0o600)
            qnap_session.tick(service)
            self.assertIs(service.api,api);self.assertIsNotNone(service.user)
            service.api.forget_session.assert_not_called()
    def test_long_local_operation_does_not_disable_session_keepalive(self):
        from plexconfigcontrol import qnap_session
        from types import SimpleNamespace
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            service=Service(Path(folder));service.auth_busy=False;service.busy=True
            service.user=SimpleNamespace(pw_name='test-user');service.api=Mock(_session='test-session-123')
            service.discover=lambda:SimpleNamespace(volume_id=4)
            qnap_session.tick(service)
            service.api.snapshot_count.assert_called_once_with(4)
            self.assertIsNotNone(service.user)
    def test_only_nas_confirmed_expiry_discards_authentication(self):
        from plexconfigcontrol import qnap_session
        from plexconfigcontrol.qnap_api import QnapApiError
        from types import SimpleNamespace
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            service=Service(Path(folder));service.auth_busy=False
            service.user=SimpleNamespace(pw_name='test-user');service.api=Mock(_session='test-session-123')
            service.discover=lambda:SimpleNamespace(volume_id=4)
            qnap_session.remember(service)
            service.api.snapshot_count.side_effect=QnapApiError('QNAP_SESSION_EXPIRED')
            qnap_session.tick(service)
            self.assertIsNone(service.api);self.assertIsNone(service.user)
            self.assertFalse((service.owner/'qnap-session.json').exists())

class SidWitness(unittest.TestCase):
    def test_requires_zero_soft_and_hard_core_limits(self):
        from unittest.mock import mock_open
        from verify_sid_after_remove import require_core_disabled

        for limits in ('0 0', '0 unlimited', '4096 4096', ''):
            with self.subTest(limits=limits):
                line=f'Max core file size        {limits}                 bytes\n' if limits else ''
                with patch('builtins.open',mock_open(read_data=line)):
                    if limits=='0 0':
                        require_core_disabled()
                    else:
                        with self.assertRaises(PermissionError):require_core_disabled()

    def test_accepts_non_root_package_but_requires_private_root_state(self):
        from types import SimpleNamespace
        from verify_sid_after_remove import read_sid

        with tempfile.TemporaryDirectory() as folder:
            package=Path(folder)/'.qpkg/PCC'
            owner=package/'var/owner'
            owner.mkdir(parents=True)
            owner.chmod(0o700)
            record=owner/'qnap-session.json'
            record.write_text(json.dumps({'username':'fixture-user','sid':'fixture-sid'}))
            record.chmod(0o600)
            actual_fstat=os.fstat
            owners={path.stat().st_ino:0 for path in (package/'var',owner,record)}
            owners[package.stat().st_ino]=1001

            def fstat(fd):
                info=actual_fstat(fd)
                return SimpleNamespace(st_uid=owners.get(info.st_ino,info.st_uid),
                                       st_mode=info.st_mode, st_nlink=info.st_nlink, st_size=info.st_size)

            with patch('verify_sid_after_remove.os.fstat',side_effect=fstat):
                self.assertEqual(read_sid(package),'fixture-sid')
                for path in (package/'var',owner,record):
                    inode=path.stat().st_ino
                    owners[inode]=1001
                    try:
                        with self.assertRaises(PermissionError):read_sid(package)
                    finally:
                        owners[inode]=0
                record.chmod(0o640)
                with self.assertRaises(PermissionError):read_sid(package)
                target=owner/'real-record'
                record.rename(target)
                record.symlink_to(target)
                with self.assertRaises(OSError):read_sid(package)

    def test_sends_read_only_request_only_after_certificate_pin_matches(self):
        from hashlib import sha256
        from verify_sid_after_remove import SidRejected, SnapshotCounter

        counter=SnapshotCounter.__new__(SnapshotCounter)
        counter.sid='fixture-sid'
        counter.context=Mock()
        counter.pin=sha256(b'expected certificate').digest()
        connection=Mock()
        connection.getresponse.return_value.status=200
        with patch('verify_sid_after_remove.http.client.HTTPSConnection',return_value=connection) as tcp:
            connection.sock.getpeercert.return_value=b'different certificate'
            with self.assertRaises(ValueError):counter.snapshot_count(4)
            connection.request.assert_not_called()
            connection.sock.getpeercert.return_value=b'expected certificate'
            connection.getresponse.return_value.read.return_value=(
                b'<r><authPassed>1</authPassed><result>0</result><volumeID>4</volumeID><snapshot_count>0</snapshot_count></r>')
            counter.snapshot_count(4)
            tcp.assert_called_with('127.0.0.1',443,timeout=15,context=counter.context)
            method,path=connection.request.call_args.args
            self.assertEqual(method,'GET')
            self.assertTrue(path.startswith('/cgi-bin/disk/snapshot.cgi?'))
            self.assertIn('snapshot_count=1',path)
            connection.getresponse.return_value.read.return_value=b'<r><authPassed>0</authPassed></r>'
            with self.assertRaises(SidRejected):counter.snapshot_count(4)

    def test_requires_valid_before_and_explicit_rejection_after(self):
        from plexconfigcontrol.qnap_api import QnapApiError
        from verify_sid_after_remove import verify
        for case in ('expired','still-valid','network-error','package-still-present'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as folder:
                package=Path(folder)/'PCC';package.mkdir()
                api=Mock()
                events=[]
                def report(message, **options):
                    events.append(message)
                def remove(prompt):
                    if case!='package-still-present':package.rmdir()
                error={'expired':'QNAP_SESSION_EXPIRED','network-error':'QNAP_LOCAL_API_UNAVAILABLE'}.get(case)
                api.snapshot_count.side_effect=[0,QnapApiError(error) if error else 0]
                if case=='network-error':
                    with self.assertRaises(QnapApiError):verify(api,QnapApiError,4,package,wait=remove,show=report)
                else:
                    self.assertEqual(verify(api,QnapApiError,4,package,wait=remove,show=report),0 if case=='expired' else 1)
                self.assertEqual(api.snapshot_count.call_count,1 if case=='package-still-present' else 2)
                self.assertEqual(sum(message.startswith('AFTER') for message in events),case=='expired')

class AuditScript(unittest.TestCase):
    def test_absent_registered_removed_and_unreadable_registry(self):
        script=Path(__file__).with_name('audit_qnap_state.sh').read_text()
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for name in ('share/Install/.qpkg/PlexMediaServer/Library','share/Archives','bin','etc/config','proc/110','proc/111'):
                (root/name).mkdir(parents=True)
            for name,body in {
                'id':'echo 0',
                'zfs':f'if [ "$1" = get ]; then echo "{root}/share/Install"; fi',
                'netstat':'printf "test 0 0 0.0.0.0:8443\\n"',
            }.items():
                executable=root/'bin'/name
                executable.write_text('#!/bin/sh\n'+body+'\n')
                executable.chmod(0o755)
            script=script.replace('/sbin/zfs','@fixture@/bin/zfs')
            for path in ('/share/','/proc/','/etc/','/tmp','/var/run','/home/'):
                # Replace absolute fixture paths without touching the root's own /tmp prefix.
                script=script.replace(path,'@fixture@'+path)
            script=script.replace('@fixture@',str(root))
            audit=root/'audit.sh';audit.write_text(script)
            registry=root/'etc/config/qpkg.conf'
            (root/'share/Archives/.unfinished-without-extension').touch()
            (root/'proc/110/status').write_text('PPid: 1\n')
            (root/'proc/111/status').write_text('PPid: 110\n')
            (root/'proc/110/cmdline').write_bytes(
                os.fsencode(root/'share/Install/.qpkg/PCC/launcher.py')+b'\0secret-must-not-appear\0')
            (root/'proc/111/cmdline').write_bytes(b'/bin/sh\0secret-must-not-appear\0')
            env={**os.environ,'PATH':str(root/'bin')+':'+os.environ['PATH']}
            for installed in (False,True,False):
                registry.write_text('[Other]\n' + ('[PCC]\nVersion = 1.6.5\nWebUI = secret-must-not-appear\n' if installed else ''))
                result=subprocess.run(['sh',str(audit),'zpool1/zfs530',str(root/'share/Install/.qpkg/PlexMediaServer'),
                                       str(root/'share/Archives')],cwd=root,env=env,capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stderr+result.stdout)
                self.assertIn('PCC section '+('present' if installed else 'absent'),result.stdout)
                self.assertIn('.unfinished-without-extension',result.stdout)
                self.assertIn('110 PCC',result.stdout)
                self.assertIn('111 PCC descendant',result.stdout)
                self.assertIn(':8443',result.stdout)
                self.assertNotIn('secret-must-not-appear',result.stdout)
            registry.unlink()
            result=subprocess.run(['sh',str(audit),'zpool1/zfs530',str(root/'share/Install/.qpkg/PlexMediaServer'),
                                   str(root/'share/Archives')],cwd=root,env=env,capture_output=True,text=True)
            self.assertEqual(result.returncode,1)
            self.assertIn('INCOMPLETE QPKG registry read failed',result.stdout)
            self.assertIn('ZFS snapshots',result.stdout)

class Registration(unittest.TestCase):
    def test_restart_does_not_rewrite_identical_package_fields(self):
        import ast
        from unittest.mock import Mock
        source=Path(os.environ['PCC_QNAP_SOURCE'])/'deploy/qnap/qpkg/launcher.py'
        tree=ast.parse(source.read_text())
        function=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='qpkg_setting')
        runner=Mock(return_value=type('Result',(),{'stdout':'8443\n'})())
        scope={'subprocess':type('Subprocess',(),{'run':runner,'DEVNULL':-3,'PIPE':-1}),'NAME':'PCC'}
        exec(compile(ast.Module(body=[function],type_ignores=[]),str(source),'exec'),scope)
        scope['qpkg_setting']('Web_Port',8443)
        self.assertEqual(runner.call_count,1)
        self.assertEqual(runner.call_args.args[0][0],'/sbin/getcfg')



class BackupRecovery(unittest.TestCase):
    def test_stop_during_archive_drains_worker_and_removes_only_owned_snapshot(self):
        from plexconfigcontrol import qnap_service as module
        from plexconfigcontrol.qnap_worker import OperationCancelled
        for deletion_fails in (False, True):
            with self.subTest(deletion_fails=deletion_fails), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                owner = root/'owner'
                owner.mkdir(mode=0o700)
                live = root/'Plex'
                live.mkdir()
                keep = live/'database'
                keep.write_text('existing Plex data')
                archives = root/'archives'
                archives.mkdir()
                completed = archives/'completed.tar.gz'
                completed.write_bytes(b'completed backup')
                installation = QnapPlexInstallation('1',False,str(root/'pkg'),str(live),'pool/data',str(root),'Plex',4)
                foreign = {'id':'1','name':'manual'}
                rows = [foreign]
                storage = {'pool/data@manual'}
                started = root/'archive-process'
                deletion_attempts = []

                def exchange(method,path,fields):
                    if fields['func']=='create_snapshot':
                        rows.append({'id':'2','name':fields['snapshot_name']})
                        storage.add('pool/data@owned')
                        return ElementTree.fromstring('<response><result>0</result><authPassed>1</authPassed></response>')
                    deletion_attempts.append(fields['snapshotID'])
                    if deletion_fails:
                        return ElementTree.fromstring('<response><result>4</result><authPassed>1</authPassed></response>')
                    rows.pop()
                    storage.remove('pool/data@owned')
                    return ElementTree.fromstring('<response><result>0</result><authPassed>1</authPassed></response>')

                @contextlib.contextmanager
                def mounted(*args):
                    yield Mock(storage_identity='pool/data@owned')

                def archive(source,output,private_tar,*,runner,**options):
                    Path(output).write_bytes(b'partial archive')
                    runner([sys.executable,'-c','import os, pathlib, sys, time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)',str(started)],
                           stderr=subprocess.PIPE)

                service = module.QnapBackupService(owner,root/'tar',discover=lambda:installation)
                service.api = Mock(_session='fixture-only', snapshots=lambda volume: list(rows),
                                   snapshot_count=lambda volume:len(rows), _exchange_xml=exchange)
                service._open_log = lambda: (root/'backup.log').open('w')
                service.current = {'request_id':'a'*32,'archive':'new.tar.gz','state':'QUEUED','kind':'BACKUP',
                                   'installation':module.asdict(installation),'created_ns':'1','started':0}
                service.busy = True
                import plexconfigcontrol.qnap_snapshot_probe as probe
                with patch.object(probe,'storage_snapshots',side_effect=lambda target: set(storage)), \
                     patch.object(module,'capture_snapshot_archive',side_effect=archive), \
                     patch.object(module,'open_snapshot_data',side_effect=mounted):
                    worker=threading.Thread(target=service._backup)
                    worker.start()
                    try:
                        for attempt in range(200):
                            if started.exists() and started.stat().st_size:
                                break
                            threading.Event().wait(0.01)
                        self.assertTrue(started.exists())
                        pid=int(started.read_text())
                        self.assertFalse(service.drain())
                        with self.assertRaises(OperationCancelled):
                            service.dispatch('backup',{})
                    finally:
                        service.stopping.set()
                        worker.join(timeout=8)
                self.assertFalse(worker.is_alive())
                self.assertTrue(service.drain())
                self.assertFalse(Path('/proc',str(pid)).exists())
                self.assertFalse((owner/('backup-'+'a'*32)).exists())
                self.assertEqual(deletion_attempts,['2'])
                self.assertEqual(rows[0],foreign)
                self.assertEqual([row['id'] for row in rows],['1','2'] if deletion_fails else ['1'])
                self.assertIn('pool/data@manual',storage)
                self.assertEqual(completed.read_bytes(),b'completed backup')
                self.assertEqual(keep.read_text(),'existing Plex data')
                self.assertEqual(service.current['state'],'RECOVERY_REQUIRED' if deletion_fails else 'CANCELLED')
                self.assertEqual(service.current['snapshot']['cleanup_confirmed'],not deletion_fails)
                self.assertEqual(service.current['snapshot']['storage'],'pool/data@owned')
                self.assertEqual(service.history.list()[0]['status'],'WARNING' if deletion_fails else 'CANCELLED')
                restarted=module.QnapBackupService(owner,root/'tar',discover=lambda:installation)
                try:
                    self.assertEqual(restarted.operation()['operation']['outcome']['code'],
                                     'BACKUP_INTERRUPTED' if deletion_fails else 'BACKUP_CANCELLED')
                finally:
                    restarted.stopping.set()


    def test_missing_published_archive_does_not_keep_backup_blocked(self):
        from plexconfigcontrol.qnap_service import QnapBackupService
        from plexconfigcontrol.archive_store import file_identity

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            service = QnapBackupService.__new__(QnapBackupService)
            service.mutex = threading.RLock()
            service.stopping = threading.Event()
            service.busy = True
            service.auth_busy = False
            service.history = Mock()
            service.clock = lambda: 0
            service._save = Mock()
            service._recover_snapshot = Mock()
            service._binding = lambda: ({}, root)
            temporary = root/'.pcc-fixture.tmp'
            temporary.write_bytes(b'published archive bytes')
            target = root/'PlexConfig_fixture.tar.gz'
            os.link(temporary, target)
            published_identity = file_identity(target.stat())
            target.unlink()
            service.current = {
                'kind': 'BACKUP', 'state': 'RECOVERY_REQUIRED',
                'archive': target.name, 'publishing': False, 'temporary': temporary.name,
                'temporary_identity': [published_identity['device'], published_identity['inode']],
                'published_identity': published_identity,
            }

            service._recover()

            self.assertFalse(temporary.exists())
            self.assertFalse(target.exists())
            self.assertEqual(service.current['state'], 'FAILED')
            self.assertIsNone(service.current.get('published_identity'))
            service.history.add.assert_called_once()
            self.assertEqual(service.history.add.call_args.args[:2], ('BACKUP', 'FAILED'))
            service._idle()


class ArchiveDeletion(unittest.TestCase):
    def test_confirmed_selection_and_safety(self):
        from plexconfigcontrol.qnap_service import QnapBackupService,QnapServiceError
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); archives=root/'archives';archives.mkdir()
            log=archives/'Logs';log.mkdir();(log/'keep.log').write_text('keep')
            first=archives/'PlexConfig_2026.12.02_00.00.00.tar.gz'
            second=archives/'PlexConfig_2026.12.02_00.01.00.tar.gz'
            first.write_bytes(b'first');second.write_bytes(b'second')
            s=QnapBackupService.__new__(QnapBackupService)
            s.mutex=threading.RLock();s.busy=False;s.auth_busy=False
            s.stopping=threading.Event()
            s.api=object();s.user=object();s.current=None
            from unittest.mock import Mock
            s.history=Mock()
            st=archives.stat();s._binding=lambda:({'identity':[st.st_dev,st.st_ino]},archives)
            def row(path):
                st=path.lstat()
                return SimpleNamespace(name=path.name,size=st.st_size,device=st.st_dev,inode=st.st_ino,modified_ns=st.st_mtime_ns)
            s._archives=lambda:[row(p) for p in (first,second) if p.is_file() and not p.is_symlink()]
            selected=s._wire(row(first));request={'archives':[selected],'confirmed':True}
            for bad in ({'archives':[selected],'confirmed':False},{'archives':[selected,selected],'confirmed':True},
                        {'archives':[dict(selected,name='../outside.tar.gz')],'confirmed':True},
                        {'archives':[dict(selected,inode='0')],'confirmed':True}):
                with self.assertRaises(QnapServiceError):s.delete_archives(bad)
            s.busy=True
            with self.assertRaises(QnapServiceError):s.delete_archives(request)
            s.busy=False;s.current={'state':'RECOVERY_REQUIRED'}
            with self.assertRaises(QnapServiceError):s.delete_archives(request)
            s.current=None;s.api=None
            with self.assertRaises(QnapServiceError):s.delete_archives(request)
            s.api=object()
            self.assertTrue(first.exists())
            self.assertEqual(s.dispatch('archives_delete',request),{'deleted':[first.name]})
            self.assertFalse(first.exists());self.assertTrue(second.exists());self.assertTrue((log/'keep.log').exists())
            with self.assertRaises(QnapServiceError):s.delete_archives(request)
            first.symlink_to(second)
            with self.assertRaises(QnapServiceError):s.delete_archives({'archives':[s._wire(row(first))],'confirmed':True})
            self.assertTrue(second.exists())

if __name__=='__main__':unittest.main()
