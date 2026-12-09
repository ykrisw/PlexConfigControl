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

const operationKey = stage => stage && JSON.stringify([stage.operation, stage.started]);

export function createProgressClock(now = () => performance.now(), anchors = new Map()) {
  return (stage, synchronize = false) => {
    if (stage?.active !== true || !Number.isFinite(stage.elapsed_seconds) || stage.elapsed_seconds < 0) return;
    const key = operationKey(stage);
    const time = now();
    let anchor = anchors.get(key);
    if (!anchor || synchronize) {
      const sampled = Math.min(time, stage.sampled_at ?? time);
      const estimate = stage.elapsed_seconds + (time - sampled) / 1000;
      const previous = anchor ? anchor.elapsed + (time - anchor.time) / 1000 : 0;
      anchor = {time, elapsed: Math.max(previous, estimate)};
      anchors.set(key, anchor);
      if (anchors.size > 4) anchors.delete(anchors.keys().next().value);
    }
    return anchor.elapsed + (time - anchor.time) / 1000;
  };
}

const operationClock = createProgressClock(undefined, clocks);

export function mountProgressText(element, language, signal, readOperation) {
  const document = element.ownerDocument;
  const page = document?.defaultView;
  const visible = () => document?.visibilityState !== 'hidden';
  let current = null, label = '', prefix = '', finishedKey;
  let timer, retry, pending, lastTick, lastWake = -Infinity;

  function cancelRead() {
    clearTimeout(retry);
    pending?.abort();
    pending = undefined;
  }

  async function synchronize() {
    clearTimeout(retry);
    if (!readOperation || !current || !visible() || signal.aborted || pending) return;
    const watched = current;
    const request = new AbortController();
    pending = request;
    try {
      const snapshot = await readOperation(request.signal);
      if (request.signal.aborted || !visible() || operationKey(current) !== operationKey(watched)) return;
      if (!snapshot?.operation || snapshot.available === false) throw new Error('Operation status unavailable');
      const stage = operationProgress(snapshot, watched.operation);
      if (operationKey(stage) === operationKey(watched) && stage.active === true) {
        operationClock(stage, true);
      } else if (operationKey(stage) !== operationKey(watched) || stage.active === false) {
        finishedKey = operationKey(watched);
        current = null;
      }
      update();
    } catch {
      if (!request.signal.aborted && visible() && current) retry = setTimeout(synchronize, 2000);
    } finally {
      if (pending === request) pending = undefined;
    }
  }

  function update(checkGap = false) {
    clearTimeout(timer);
    const time = performance.now(), wall = Date.now();
    const delayed = checkGap && lastTick &&
      (time - lastTick.time > 2500 || wall - lastTick.wall > 2500);
    lastTick = {time, wall};
    const elapsed = operationClock(current);
    const text = current ? progressDescription(label, current, language, elapsed) : label;
    const output = text && prefix ? prefix + text : text;
    if (element.textContent !== output) element.textContent = output;
    element.hidden = !output;
    if (Number.isFinite(elapsed) && visible()) {
      timer = setTimeout(() => update(true), Math.ceil((1 - elapsed % 1) * 1000));
    }
    // Some browsers resume timers without dispatching visibility or focus events.
    if (delayed) wake();
  }

  function wake() {
    if (!visible() || !current) return;
    const wall = Date.now();
    if (wall >= lastWake && wall - lastWake < 500) return;
    lastWake = wall;
    cancelRead();
    update();
    void synchronize();
  }

  function suspend() {
    lastWake = -Infinity;
    clearTimeout(timer);
    cancelRead();
  }

  document?.addEventListener('visibilitychange', () => visible() ? wake() : suspend(), {signal});
  document?.addEventListener('resume', wake, {signal});
  page?.addEventListener('focus', wake, {signal});
  page?.addEventListener('pageshow', event => { if (event.persisted) wake(); }, {signal});
  page?.addEventListener('pagehide', suspend, {signal});
  signal.addEventListener('abort', suspend, {once:true});
  return (nextLabel, stage, nextPrefix = '') => {
    // undefined denotes a failed read, never a confirmed terminal response.
    if (stage !== undefined) {
      const next = stage?.active === true && operationKey(stage) !== finishedKey ? stage : null;
      if (operationKey(current) !== operationKey(next)) cancelRead();
      current = next;
    }
    label = nextLabel;
    prefix = nextPrefix;
    // A poll may arrive before the first timer callback after waking.
    update(true);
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
