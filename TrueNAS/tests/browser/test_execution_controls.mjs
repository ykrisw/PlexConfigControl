import test from 'node:test';
import assert from 'node:assert/strict';
import {createBackupController} from '../../plexconfigcontrol/static/backup-controller.mjs';
import {RestoreController} from '../../plexconfigcontrol/static/restore-panel.mjs';
import {mountStageProgress,progressDescription} from '../../plexconfigcontrol/static/operation-workspace.mjs';
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const id='a'.repeat(32),name='TrueNASPlexConfig_2026.11.03_04.15.35.tar.gz';
const row=()=>({name,size:'42',device:'1',inode:'9223372036854775931',modified_ns:'1793664000000000123'});

test('only measured progress from the current operation gets a percentage',()=>{
  const bar={removeAttribute:()=>delete bar.value};
  const meter={querySelector:()=>bar};
  const show=mountStageProgress(meter,'RESTORE');
  show(true,{operation:'BACKUP',active:true,stage_percent:70});
  assert.equal(meter.hidden,false);assert.equal(bar.value,undefined);
  show(true,{operation:'RESTORE',active:true,stage_percent:37.5});
  assert.equal(bar.value,37.5);
  show(false,{operation:'RESTORE',active:false,stage_percent:100});
  assert.equal(meter.hidden,true);assert.equal(bar.value,undefined);
});
test('duration and measured values use the operation sample without displaying byte counts',()=>{
  for(const [seconds,text] of [[8,'0:08'],[265,'4:25'],[300,'5:00'],[1112,'18:32'],[1275,'21:15'],[4092,'1:08:12']])
    assert.equal(progressDescription('Weryfikacja archiwum',{elapsed_seconds:seconds,done:137},'pl'),'Weryfikacja archiwum · '+text);
  assert.equal(progressDescription('Weryfikacja archiwum',{elapsed_seconds:300,stage_percent:65},'pl'),'Weryfikacja archiwum · 65% · 5:00');
  assert.equal(progressDescription('Verify',{elapsed_seconds:300,stage_percent:100.1},'en'),'Verify · 5:00');
});
function backup(rows=[]){
  const source={rows,enabled:true,plex:'RUNNING'},states=[],posts=[];
  const client={archives:async()=>source.rows,capabilities:async()=>({backup_create:source.enabled,backup_overwrite:true}),
    operation:async()=>({operation:{phase:'IDLE',snapshot_id:null},publication:{status:'NONE'}}),
    status:async()=>({state:source.plex,available:true}),
    backupPlan:async()=>({archive_count:source.rows.length,action:source.rows.length===1?'ASK_OVERWRITE_OR_NEW':'CREATE_NEW',existing_archive:source.rows.length===1?source.rows[0]:null}),
    startBackup:async request=>{posts.push(request);return{accepted:true,request_id:request.request_id,kind:'BACKUP',status_url:'/api/operation'};},executionStatus:async()=>({found:false,execution:null})};
  const controller=createBackupController(client,value=>states.push(value),{schedule:()=>0,cancel:()=>{},makeId:()=>id});
  return {source,states,posts,controller,client};
}

test('zero or multiple archives create a new copy; exactly one requires its current confirmed identity',async()=>{
  for(const rows of [[],[row(),{...row(),name:name.replace('_04.','_05.')}]] ){
    const view=backup(rows);await flush();assert.equal(view.controller.prepareBackup().mode,'NEW');
    await view.controller.startBackup();assert.equal(view.posts.length,1);assert.equal(view.posts[0].mode,'NEW');view.controller.dispose();
  }
  const view=backup([row()]);await flush();const shown=view.controller.prepareBackup();assert.equal(shown.mode,'CHOICE');
  assert.equal(await view.controller.startBackup(),false);assert.equal(view.posts.length,0);
  await view.controller.startBackup('OVERWRITE',shown.archive);assert.equal(view.posts[0].archive.inode,row().inode);assert.equal(view.posts[0].archive.modified_ns,row().modified_ns);
  assert.equal(view.posts[0].request_id,id);view.controller.dispose();
});

test('changed choice, stopped Plex or missing backend capability blocks Backup before POST',async()=>{
  const view=backup([row()]);await flush();const shown=view.controller.prepareBackup();
  view.source.rows=[{...row(),modified_ns:'1793664000000000999'}];await view.controller.refresh();
  assert.equal(await view.controller.startBackup('ANOTHER',shown.archive),false);assert.equal(view.posts.length,0);
  view.source.plex='STOPPED';await view.controller.refresh();assert.equal(view.controller.prepareBackup(),null);
  view.source.plex='RUNNING';view.source.enabled=false;await view.controller.refresh();assert.equal(view.controller.prepareBackup(),null);assert.equal(view.posts.length,0);view.controller.dispose();
});

test('checking an active backup refreshes progress without resubmitting',async()=>{
  const view=backup();
  await flush();
  let percent=20, available=true;
  view.client.operation=async()=>{
    if(!available)throw Error('offline');
    return {operation:{phase:'RUNNING',kind:'BACKUP'},execution:{request_id:id,kind:'BACKUP',state:'RUNNING'},
      progress:{operation:'BACKUP',active:true,stage_percent:percent},publication:{status:'NONE'}};
  };
  await view.controller.startBackup();
  await flush();
  assert.equal(view.states.at(-1).operation.progress.stage_percent,20);
  percent=40;
  const pending=view.controller.checkSubmission();
  assert.equal(view.states.at(-1).manualCheck,'CHECKING');
  assert.equal(await pending,true);
  assert.equal(view.states.at(-1).manualCheck,'UPDATED');
  assert.equal(view.states.at(-1).operation.progress.stage_percent,40);
  available=false;
  assert.equal(await view.controller.checkSubmission(),false);
  assert.equal(view.states.at(-1).manualCheck,'UNAVAILABLE');
  assert.equal(view.states.at(-1).submission.phase,'RUNNING');
  assert.equal(view.posts.length,1);
  view.controller.dispose();
});

function restore(){
  const snapshot={operation:{operation:{kind:'RESTORE',phase:'WAITING_FOR_PLEX_STOP',snapshot_id:null,outcome:null,
      archive_identity:'b'.repeat(64),validation_details:{status:'VALID',archive:name,sha256:'b'.repeat(64)}},publication:{pending:false}},
    readiness:{ready:true,archive:name,plex:{state:'STOPPED',available:true}},capabilities:{restore_execute:true}};
  const posts=[],states=[];
  const client={restoreView:async()=>snapshot,executeRestore:async request=>{posts.push(request);return{accepted:true,request_id:request.request_id,kind:'RESTORE',status_url:'/api/operation'};},executionStatus:async()=>({found:false,execution:null})};
  const controller=new RestoreController(client,value=>states.push(value),{makeId:()=>id});controller.select(name);
  return{snapshot,posts,states,controller};
}

test('Restore requires literal confirmation and unchanged validated digest; duplicate execution is blocked',async()=>{
  const view=restore();await view.controller.refresh();const shown=view.controller.prepareExecution();assert.ok(shown);
  assert.equal(await view.controller.execute(shown,'yes'),false);assert.equal(view.posts.length,0);
  assert.equal(await view.controller.execute(shown,'RESTORE'),true);assert.equal(view.posts.length,1);
  assert.equal(await view.controller.execute(shown,'RESTORE'),false);assert.equal(view.posts.length,1);
  assert.equal(view.posts[0].sha256,'b'.repeat(64));view.controller.dispose();
});

test('Restore readiness, capability and changed digest invalidate the open confirmation',async()=>{
  const view=restore();await view.controller.refresh();const shown=view.controller.prepareExecution();
  view.snapshot.readiness.plex.state='RUNNING';assert.equal(view.controller.prepareExecution(),null);
  view.snapshot.readiness.plex.state='STOPPED';view.snapshot.capabilities.restore_execute=false;assert.equal(view.controller.prepareExecution(),null);
  view.snapshot.capabilities.restore_execute=true;view.snapshot.operation.operation.archive_identity='c'.repeat(64);view.snapshot.operation.operation.validation_details.sha256='c'.repeat(64);
  assert.equal(await view.controller.execute(shown,'RESTORE'),false);assert.equal(view.posts.length,0);view.controller.dispose();
});

test('operation clock keeps whole seconds monotonic through late polls and stage changes',async()=>{
  const {createProgressClock,trackOperationResponse}=await import('../../plexconfigcontrol/static/operation-workspace.mjs');
  let now=1000, wall=10000;
  const clock=createProgressClock(()=>now,()=>wall);
  const stage={started:500,operation:'BACKUP',active:true,elapsed_seconds:110.5};
  const sampled=trackOperationResponse({progress:stage},500,1000).progress;
  assert.equal(Math.floor(clock(sampled)),110);
  for(let second=111;second<=117;second++){
    now+=1000;wall+=1000;
    const noisy={...stage,elapsed_seconds:second-(second%2?2:0),stage:'FINALIZING_VALIDATION',sampled_at:now};
    assert.equal(Math.floor(clock(noisy)),second);
  }
  now+=250;wall+=60000;
  assert.equal(Math.floor(clock({...stage,elapsed_seconds:177,sampled_at:now})),177);
  assert.equal(Math.floor(clock({...stage,started:680,elapsed_seconds:1,sampled_at:now})),1);
  assert.equal(clock({...stage,active:false}),undefined);
});
