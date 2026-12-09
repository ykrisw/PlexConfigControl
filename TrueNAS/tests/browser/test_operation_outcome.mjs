import test from 'node:test';
import assert from 'node:assert/strict';
import {normalizeOutcome,backupResult,recoveryOutcome} from '../../plexconfigcontrol/static/operation-outcome.mjs';
const archive='TrueNASPlexConfig_2026.11.03_12.00.00.tar.gz';
const outcome=code=>({code,archive});
const snapshot=()=>({operation:{kind:'BACKUP',phase:'SUCCESS',snapshot_id:null,outcome:outcome('BACKUP_COMPLETED')},
  publication:{pending:false,status:'NONE',archive:null,temporary_file:null},
  progress:{operation:'BACKUP',stage:'COMPLETED',active:false,finished:100}});

test('success needs consistent operation progress and completed cleanup, never an archive list alone',()=>{
  assert.match(backupResult(snapshot()),/Backup created successfully/);
  for(const mutate of [s=>s.operation.phase='RUNNING',s=>s.operation.phase='RECOVERY_REQUIRED',
    s=>s.operation.snapshot_id='retained',s=>delete s.operation.snapshot_id,
    s=>s.progress.stage='CLEANUP_REQUIRED',s=>s.progress.active=true,s=>s.progress.finished=null,
    s=>s.progress.operation='RESTORE',s=>s.publication.pending=true,s=>s.publication.status='VERIFICATION_REQUIRED',
    s=>s.publication.archive=archive,s=>s.operation.outcome=null]){
    const value=snapshot();mutate(value);assert.equal(backupResult(value),'');
  }
  assert.equal(backupResult({archives:[{name:archive}]}),'');
});

test('published and ambiguous failures never become success and are translated',()=>{
  const published={kind:'BACKUP',phase:'RECOVERY_REQUIRED',outcome:outcome('BACKUP_PUBLISHED_REVIEW')};
  assert.match(recoveryOutcome(published),/not a successful Backup/);
  assert.match(recoveryOutcome(published,'pl'),/Tworzenie kopii nie powiodło się/);
  assert.match(recoveryOutcome({...published,outcome:outcome('BACKUP_PUBLICATION_UNCERTAIN')}),/could not be confirmed/);
  assert.equal(backupResult({...snapshot(),operation:{...snapshot().operation,...published}}),'');
});

test('failed and reconciled operations remain failed in English and Polish',()=>{
  for(const code of ['BACKUP_FAILED','BACKUP_RECONCILED']){
    const value=snapshot();value.operation.phase='FAILED';value.operation.outcome=outcome(code);value.progress.stage='FAILED';
    assert.ok(backupResult(value));assert.ok(backupResult(value,'pl'));
    assert.doesNotMatch(backupResult(value),/created successfully/);
  }
  const value=snapshot();value.operation.phase='FAILED';value.operation.outcome=outcome('BACKUP_RECONCILED');
  assert.match(backupResult(value),/original Backup remains FAILED/);
});

test('malformed unknown or unrelated outcomes cannot publish arbitrary strings',()=>{
  for(const value of [{code:'secret',archive},outcome('UNKNOWN'),{...outcome('BACKUP_COMPLETED'),extra:'secret'},
    {code:'BACKUP_FAILED',archive:'<script>secret</script>'},[],{code:'BACKUP_COMPLETED',archive:null},{code:'BACKUP_FAILED',archive:archive+'\n'}]){
    assert.equal(normalizeOutcome(value),undefined);
    assert.equal(backupResult({...snapshot(),operation:{...snapshot().operation,outcome:value}}),'');
  }
  assert.equal(recoveryOutcome({kind:'RESTORE',phase:'RECOVERY_REQUIRED',outcome:outcome('BACKUP_FAILED')}),'');
  assert.equal(normalizeOutcome(undefined),null);
});

test('interrupted historical results cannot be reused as active or successful completion',()=>{
  const data={kind:'BACKUP',phase:'RECOVERY_REQUIRED',outcome:{code:'BACKUP_INTERRUPTED',archive:null}};
  assert.match(recoveryOutcome(data,'pl'),/Tworzenie kopii zostało przerwane/);
  assert.equal(backupResult({...snapshot(),operation:{...snapshot().operation,outcome:data.outcome}}),'');
  assert.equal(recoveryOutcome({...data,phase:'RUNNING'}),'');
});

test('Restore success requires consistent completion and never reports current Plex state',async()=>{
  const {restoreResult}=await import('../../plexconfigcontrol/static/operation-outcome.mjs');
  const base=snapshot();base.operation.kind='RESTORE';base.operation.outcome=outcome('RESTORE_COMPLETED');base.progress.operation='RESTORE';
  assert.match(restoreResult(base),/Configuration restored successfully/);
  assert.match(restoreResult(base,'pl'),/Przywrócenie konfiguracji powiodło się/);
  assert.equal(restoreResult(base),'Configuration restored successfully. Archive: '+base.operation.outcome.archive);
  for(const mutate of [s=>s.operation.phase='RECOVERY_REQUIRED',s=>s.operation.snapshot_id='retained',
    s=>s.progress.active=true,s=>s.progress.stage='CLEANUP_REQUIRED',s=>s.progress.operation='BACKUP',
    s=>s.publication.pending=true,s=>s.operation.outcome=outcome('BACKUP_COMPLETED')]){
    const value=structuredClone(base);mutate(value);assert.equal(restoreResult(value),'');
  }
});

test('verified rollback remains failed and is distinct from uncertain recovery and reporting failure',()=>{
  const data=code=>({kind:'RESTORE',phase:'RECOVERY_REQUIRED',outcome:outcome(code)});
  assert.match(recoveryOutcome(data('RESTORE_ROLLBACK_VERIFIED')),/Restore remains FAILED/);
  assert.match(recoveryOutcome(data('RESTORE_RECOVERY_UNCONFIRMED')),/Recovery could not be verified/);
  assert.match(recoveryOutcome(data('RESTORE_VERIFIED_REPORTING_FAILED')),/final reporting failed/);
  assert.match(recoveryOutcome(data('RESTORE_INTERRUPTED'),'pl'),/Przywracanie zostało przerwane/);
  assert.equal(recoveryOutcome({...data('RESTORE_ROLLBACK_VERIFIED'),kind:'BACKUP'}),'');
});

test('Restore failure before writes never becomes successful or verified rollback',async()=>{
  const {restoreResult}=await import('../../plexconfigcontrol/static/operation-outcome.mjs');
  const value=snapshot();value.operation.kind='RESTORE';value.operation.phase='FAILED';value.operation.outcome=outcome('RESTORE_FAILED_UNCHANGED');
  assert.match(restoreResult(value),/before configuration writes/);
  assert.match(restoreResult(value,'pl'),/przed zapisem konfiguracji/);
  assert.doesNotMatch(restoreResult(value),/restored successfully|Rollback was verified/);
});

test('an admitted request cannot display an older operation success or unconfirmed journal completion',async()=>{
  const {restoreResult}=await import('../../plexconfigcontrol/static/operation-outcome.mjs');
  for(const kind of ['BACKUP','RESTORE']){
    const value=snapshot();value.operation.kind=kind;value.operation.outcome=outcome(kind+'_COMPLETED');value.progress.operation=kind;
    value.operation.execution_request_id='a'.repeat(32);
    value.execution={request_id:'b'.repeat(32),kind,state:'RUNNING'};value.execution_bound=false;
    const render=kind==='BACKUP'?backupResult:restoreResult;
    assert.equal(render(value),'');
    value.execution.request_id='a'.repeat(32);value.execution_bound=true;
    for(const state of ['QUEUED','RUNNING','RECOVERY_REQUIRED','FAILED']){
      value.execution.state=state;assert.equal(render(value),'');
    }
    value.execution.state='SUCCEEDED';assert.match(render(value),kind==='BACKUP'?/created successfully/:/restored successfully/);
    value.execution.request_id='bad-id';assert.equal(render(value),'');
  }
});

test('custom prefix is retained in verified operation outcomes without accepting paths',()=>{
  const value=snapshot();value.operation.outcome.archive='Dupa_2026.11.03_12.00.00.tar.gz';
  assert.match(backupResult(value),/Dupa_2026/);
  value.operation.outcome.archive='../Dupa_2026.11.03_12.00.00.tar.gz';
  assert.equal(backupResult(value),'');
});
