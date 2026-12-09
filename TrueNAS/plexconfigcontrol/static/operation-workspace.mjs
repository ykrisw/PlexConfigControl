// A failed status read must not reopen archives during an operation.
export function mountOperationWorkspace(root, archiveCard, signal) {
  const panel = root.querySelector('.pcc-operation-workspace');
  const back = panel.querySelector('[data-return-to-archives]');
  let locked = false;
  let resultKey = '';
  let dismissed = '';

  function update() {
    const visible = locked || Boolean(resultKey && resultKey !== dismissed);
    panel.hidden = !visible;
    archiveCard.hidden = visible;
    back.hidden = locked || !visible;
  }

  back.addEventListener('click', () => {
    dismissed = resultKey;
    update();
    root.querySelector('[data-refresh],[data-restore-action=refresh]').focus();
  }, {signal});

  return ({active, snapshot, result}) => {
    if (active || snapshot) locked = active;
    if (active) dismissed = '';
    resultKey = result ? JSON.stringify([snapshot?.execution?.request_id, snapshot?.progress?.started, result]) : '';
    update();
    return locked;
  };
}

export function activeExecution(snapshot, kind) {
  return snapshot?.execution?.kind === kind && ['QUEUED', 'RUNNING'].includes(snapshot.execution.state);
}

export function operationProgress(snapshot, kind) {
  const stage = snapshot?.progress;
  if (stage?.operation===kind && stage.active===false && snapshot.operation?.kind===kind &&
      snapshot.operation.phase==='RUNNING') {
    return {...stage, active:true, stage:'FINALIZING', stage_percent:null};
  }
  return stage;
}

export function measuredPercent(stage) {
  const percent = stage?.stage_percent;
  return Number.isFinite(percent) && percent >= 0 && percent <= 100 ? percent : null;
}

export function progressDescription(label, stage, language, elapsed = stage?.elapsed_seconds) {
  const percent = measuredPercent(stage);
  const seconds = Number.isFinite(elapsed) && elapsed >= 0 ? Math.floor(elapsed) : null;
  const time = seconds === null ? '' : [
    ...(seconds >= 3600 ? [Math.floor(seconds / 3600), String(Math.floor(seconds / 60) % 60).padStart(2, '0')] : [Math.floor(seconds / 60)]),
    String(seconds % 60).padStart(2, '0'),
  ].join(':');
  const measured = percent === null ? '' : new Intl.NumberFormat(language === 'pl' ? 'pl-PL' : 'en-GB',
    {style:'percent', maximumFractionDigits:1}).format(percent / 100);
  return [label, measured, time].filter(Boolean).join(' · ');
}

// Keep the clock independent of progress polls and of view remounts.
const clocks = new Map();

export function trackOperationResponse(snapshot, sent, received) {
  if (snapshot?.progress) snapshot.progress.sampled_at = (sent + received) / 2;
  return snapshot;
}

export function createProgressClock(now = () => performance.now(), wallNow = () => Date.now(), anchors = new Map()) {
  return stage => {
    if (stage?.active !== true || !Number.isFinite(stage.elapsed_seconds) || stage.elapsed_seconds < 0) return;
    const key = JSON.stringify([stage.operation, stage.started]);
    const time = now(), wall = wallNow();
    let anchor = anchors.get(key);
    if (!anchor || (wall - anchor.wall) - (time - anchor.time) > 2000 &&
        Number.isFinite(stage.sampled_at) && stage.sampled_at > anchor.sampled) {
      const sampled = Math.min(time, stage.sampled_at ?? time);
      const estimate = stage.elapsed_seconds + (time - sampled) / 1000;
      const previous = anchor ? anchor.elapsed + (time - anchor.time) / 1000 : 0;
      anchor = {time, wall, sampled, elapsed: Math.max(previous, estimate)};
      anchors.set(key, anchor);
      if (anchors.size > 4) anchors.delete(anchors.keys().next().value);
    }
    return anchor.elapsed + (time - anchor.time) / 1000;
  };
}

const operationClock = createProgressClock(undefined, undefined, clocks);

export function mountProgressText(element, language, signal) {
  let current = null, label = '', prefix = '', timer;
  function update() {
    clearTimeout(timer);
    const elapsed = operationClock(current);
    const text = current ? progressDescription(label, current, language, elapsed) : label;
    const output = text && prefix ? prefix + text : text;
    if (element.textContent !== output) element.textContent = output;
    element.hidden = !output;
    if (Number.isFinite(elapsed)) timer = setTimeout(update, Math.ceil((1 - elapsed % 1) * 1000));
  }
  element.ownerDocument?.addEventListener('visibilitychange', update, {signal});
  signal.addEventListener('abort', () => clearTimeout(timer), {once:true});
  return (nextLabel, stage, nextPrefix = '') => {
    // undefined denotes a failed read, never a confirmed terminal response.
    if (stage !== undefined) current = stage?.active === true ? stage : null;
    label = nextLabel;
    prefix = nextPrefix;
    update();
  };
}

export function mountStageProgress(meter, kind) {
  const bar = meter.querySelector('progress');
  return (visible, stage) => {
    meter.hidden = !visible;
    const value = stage?.operation === kind && stage.active === true ? measuredPercent(stage) : null;
    if (value !== null) bar.value = value;
    else bar.removeAttribute('value');
  };
}
