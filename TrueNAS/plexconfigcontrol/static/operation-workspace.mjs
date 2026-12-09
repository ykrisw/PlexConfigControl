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

export function mountProgressText(element, language, signal) {
  let current = null, label = '', prefix = '';
  let sampled = 0;
  function update() {
    const elapsed = current && Number.isFinite(current.elapsed_seconds)
      ? current.elapsed_seconds + (performance.now() - sampled) / 1000 : undefined;
    const text = current ? progressDescription(label, current, language, elapsed) : label;
    const output = text && prefix ? prefix + text : text;
    if (element.textContent !== output) element.textContent = output;
    element.hidden = !output;
  }
  const timer = setInterval(() => { if (current) update(); }, 1000);
  signal.addEventListener('abort', () => clearInterval(timer), {once:true});
  return (nextLabel, stage, nextPrefix = '') => {
    const active = stage?.active === true ? stage : null;
    if (active !== current) { current = active; sampled = performance.now(); }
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
