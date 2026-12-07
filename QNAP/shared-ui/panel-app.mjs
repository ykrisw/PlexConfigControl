import {refreshArchiveViews} from './archive-refresh.mjs';
import {PanelClient} from './panel-client.mjs';
import {mountPanelShell} from './panel-shell.mjs';
import {mountDashboardView} from './dashboard-view.mjs';
import {mountRestoreView} from './restore-view.mjs';
import {mountHistoryView} from './history-view.mjs';
import {mountSettingsView} from './settings-view.mjs';
import {mountBackupView} from './backup-view.mjs';

function mountScrollbar(list) {
  const document = list.ownerDocument;
  const lifecycle = new AbortController();
  const options = {signal: lifecycle.signal};
  const frame = document.createElement('div');
  const track = document.createElement('div');
  const thumb = document.createElement('div');
  frame.className = 'pcc-scroll-frame';
  track.className = 'pcc-scroll-track';
  thumb.className = 'pcc-scroll-thumb';
  track.setAttribute('aria-hidden', 'true');
  track.append(thumb);
  list.before(frame);
  frame.append(list, track);

  const inset = 4;
  let thumbHeight = 0;
  let travel = 0;
  let range = 0;
  let dragOffset = 0;
  function updateScrollbar() {
    const usableHeight = Math.max(0, track.clientHeight - 2 * inset);
    range = Math.max(0, list.scrollHeight - list.clientHeight);
    track.toggleAttribute('data-empty', !range || !usableHeight);
    thumbHeight = Math.min(usableHeight, Math.max(30, usableHeight * list.clientHeight / (list.scrollHeight || 1)));
    travel = usableHeight - thumbHeight;
    thumb.style.height = thumbHeight + 'px';
    thumb.style.top = inset + (range ? travel * list.scrollTop / range : 0) + 'px';
  }
  function moveThumb(clientY) {
    if (!travel) return;
    list.scrollTop = (clientY - track.getBoundingClientRect().top - inset - dragOffset) / travel * range;
  }
  track.addEventListener('pointerdown', event => {
    if (event.button !== 0 || !travel) return;
    event.preventDefault();
    dragOffset = event.target === thumb ? event.clientY - thumb.getBoundingClientRect().top : thumbHeight / 2;
    track.setPointerCapture(event.pointerId);
    moveThumb(event.clientY);
  }, options);
  track.addEventListener('pointermove', event => {
    if (track.hasPointerCapture(event.pointerId)) moveThumb(event.clientY);
  }, options);
  list.addEventListener('scroll', updateScrollbar, {...options, passive: true});
  const resize = new ResizeObserver(updateScrollbar);
  resize.observe(list);
  const content = new MutationObserver(updateScrollbar);
  content.observe(list, {childList: true, subtree: true, attributes: true, attributeFilter: ['hidden']});
  updateScrollbar();
  return () => {
    lifecycle.abort();
    resize.disconnect();
    content.disconnect();
  };
}

export function mountPanelApp(root) {
  let epoch = 0, cleanup = () => {}, stopped = false;
  const client = new PanelClient({onSessionExpired: () => showLogin('Sign in required')});
  function reset() { epoch++; cleanup(); cleanup = () => {}; root.replaceChildren(); }
  function showLogin(message = '') {
    if (stopped) return;
    // Repeated session notifications must not replace an in-progress sign-in.
    const existing=root.querySelector('.pcc-login');
    if(existing){
      const field=existing.elements.password;
      if(message&&!field.value)existing.querySelector('[role=alert]').textContent=message;
      return;
    }
    reset(); const generation = epoch;
    root.className = 'pcc-shell'; root.dataset.theme = 'system';
    root.innerHTML = '<header class="pcc-header"><div class="pcc-brand">PlexConfigControl</div></header><form class="pcc-login"><h2>Sign In</h2><label>Password<input name="password" type="password" autocomplete="current-password" required maxlength="4096"></label><p role="alert" class="pcc-notice"></p><button type="submit">Sign In</button></form>';
    const form = root.querySelector('form'), notice = form.querySelector('[role=alert]');
    notice.textContent = message;
    let busy = false;
    const submit = async event => {
      event.preventDefault(); if (busy) return;
      busy = true; const button = form.querySelector('button'); button.disabled = true;
      const input = form.elements.password; const password = input.value;
      input.readOnly=true;
      try {
        await client.login(password);
        input.value='';
        try {
          await client.restoreSession();
        } catch (failure) {
          if (failure.status !== 401) throw failure;
          const code = failure.body?.session_check;
          const reason = {
            COOKIE_MISSING: 'Przeglądarka nie przesłała ciasteczka sesji. Sprawdź, czy w ustawieniach przeglądarki nie masz włączonej opcji blokowania wszystkich ciasteczek.',
            COOKIE_REJECTED: 'Panel odrzucił otrzymane cookie sesji.',
          };
          throw Error(root.ownerDocument.documentElement.lang === 'pl'
            ? (reason[code] || 'Nie udało się ustanowić bezpiecznej sesji PCC.')
            : ({COOKIE_MISSING:'The browser did not send the session cookie. Check whether your browser is set to block all cookies.',
                COOKIE_REJECTED:'The panel rejected the received session cookie.'}[code] ||
               'The secure PCC session could not be established.'));
        }
        if (epoch === generation && !stopped) await showPanels();
      } catch (error) {
        if (epoch === generation && !stopped) notice.textContent = error.message;
      } finally { busy = false; button.disabled = false; input.readOnly=false; }
    };
    form.addEventListener('submit', submit);
    cleanup = () => { form.removeEventListener('submit', submit); form.reset(); };
  }
  async function showPanels() {
    if (stopped) return;
    const generation = epoch;
    // Preferences must load before revealing protected views. No sample data.
    let prefs;
    try { prefs = await client.settings(); }
    catch (error) { if (epoch === generation) showLogin(error.message); return; }
    if (epoch !== generation || stopped) return;
    reset();
    const viewDisposers = new Map();
    const signedOut = reason => showLogin(reason === 'password_changed_history_pending' ? 'Password changed. Sign in with your new password. The History entry could not be confirmed.' : reason === 'password_changed' ? 'Password changed. Sign in with your new password.' : '');
    const shell = mountPanelShell(root, {theme: prefs.theme, onNavigate(key, section) {
      if (viewDisposers.has(key)) {
        if(key==='backup'||key==='restore')void refreshArchiveViews(client);
        return;
      }
      if (key === 'dashboard') viewDisposers.set(key, mountDashboardView(section, client, {language: prefs.language, onSignedOut: signedOut}));
      else if (key === 'backup') viewDisposers.set(key,mountBackupView(section,client,{language:prefs.language,timezone:prefs.timezone}));
      else if (key === 'restore') viewDisposers.set(key, mountRestoreView(section, client,{language:prefs.language}));
      else if (key === 'history') viewDisposers.set(key, mountHistoryView(section, client, {language:prefs.language,timezone:prefs.timezone}));
      else if (key === 'settings') viewDisposers.set(key,mountSettingsView(section,client,{preferences:prefs,onChanged(next){
        const languageChanged=prefs.language!==next.language;
        prefs=next;shell.setTheme(prefs.theme);shell.setLanguage(prefs.language);
        root.ownerDocument.documentElement.lang=prefs.language;
        if(languageChanged){
          // Dispose only browser views; this never cancels server validation.
          for(const [name,dispose]of viewDisposers){
            if(name!=='settings'){dispose();viewDisposers.delete(name);}
          }
        }
      }}));
      else {
        const card = root.ownerDocument.createElement('section'); card.className = 'pcc-card pcc-fill';
        const text = root.ownerDocument.createElement('p');
        text.textContent = prefs.language === 'pl' ? 'Ten panel wymaga jeszcze podłączenia do funkcji aplikacji.' : 'This panel still needs integration with the application.';
        card.append(text); section.append(card); viewDisposers.set(key, () => section.replaceChildren());
      }
      const list = section.querySelector('.pcc-scroll-list, [data-archive-list]');
      if (list) {
        const dispose = viewDisposers.get(key);
        const disposeScrollbar = mountScrollbar(list);
        viewDisposers.set(key, () => {
          disposeScrollbar();
          dispose();
        });
      }
    }});
    shell.setLanguage(prefs.language);
    root.ownerDocument.documentElement.lang = prefs.language;
    cleanup = () => { for (const dispose of viewDisposers.values()) dispose(); shell.dispose(); };
  }
  const initial = epoch;
  void client.restoreSession().then(() => {
    if (!stopped && epoch === initial) return showPanels();
  }).catch(error => { if (!stopped && epoch === initial) showLogin(error.status === 401 ? '' : error.message); });
  return () => { stopped = true; reset(); client.invalidateSession(); };
}

const root = globalThis.document?.getElementById('pcc-app');
if (root) mountPanelApp(root);
