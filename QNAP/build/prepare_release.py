#!/usr/bin/env python3
"""Prepare the verified QNAP source export with the shared preview frontend."""
from pathlib import Path, PurePosixPath
import hashlib
import json
import shutil
import stat
import subprocess
import sys
import zipfile

PRODUCT = "PlexConfigControl 1.6.7 QuTShero"
ROOT = Path(__file__).resolve().parents[1]
BUNDLE_SHA256 = "6d71dd5161101fcc8dba84c9ec6181ffa50ac2ff9e66678c18653d48a233b0e9"
PANEL_WORDING = {
    "usunięcie snapshotu": "usunięcie migawki",
    "zapisanego snapshotu": "zapisanej migawki",
    "tworzenia snapshotów": "tworzenia migawek",
    "wskazanego snapshotu": "wskazanej migawki",
    'Restore nie powiodło się przed zapisem konfiguracji. Zapisany snapshot': 'Przywracanie nie powiodło się przed zapisem konfiguracji. Zapisana migawka',
    'Rollback został zweryfikowany. Restore nadal ma wynik FAILED; sprawdź pozostały snapshot i sprzątanie.': 'Zweryfikowano powrót do poprzedniej konfiguracji. Przywracanie pozostaje nieudane. Sprawdź pozostałą migawkę i stan sprzątania.',
    'usunięcie snapshotu': 'usunięcie migawki',
    'Restore zostało przerwane': 'Przywracanie zostało przerwane',
    'Backup nie zakończył się sukcesem': 'Tworzenie kopii nie powiodło się',
    'Backup nie powiódł się': 'Tworzenie kopii nie powiodło się',
    'Backup został przerwany': 'Tworzenie kopii zostało przerwane',
    'Pierwotny Backup nadal ma wynik FAILED': 'Pierwotna próba utworzenia kopii nadal jest oznaczona jako nieudana',
    'Usunięcie zachowanego snapshotu Restore': 'Usunięcie migawki zachowanej po przywracaniu',
    'Last Backup completed successfully: ': 'Backup created successfully: ',
    'Last Restore completed successfully. Archive: ': 'Configuration restored successfully. Archive: ',
    'Ostatni Backup zakończył się sukcesem': 'Utworzenie kopii zapasowej powiodło się',
    'Restore jest w toku': 'Trwa przywracanie konfiguracji',
    'Restore zweryfikowane': 'Przywrócona konfiguracja została zweryfikowana',
    'Ostatnie przywracanie zakończyło się sukcesem': 'Przywrócenie konfiguracji powiodło się',
    'QNAP zalogowany': 'Zalogowano do QNAP',
    'Zaloguj do QNAP': 'Zaloguj się do QNAP',
    'Zaloguj się na Qnap przed utworzeniem kopii zapasowej': 'Zaloguj się do QNAP przed utworzeniem kopii zapasowej.',
    'Wróć do poprzedniej konfiguracji': 'Wróć do poprzedniej konfiguracji Plex',
    'Restore previous configuration': 'Return to the previous Plex configuration',
    'Return to previous configuration': 'Return to the previous Plex configuration',
    'Potwierdź sprawdzenie i usuń poprzednią kopię': 'Potwierdź poprawne działanie i usuń poprzednią konfigurację Plex',
    'Confirm review and remove retained copy': 'Confirm Plex works and remove its previous configuration',
    'Po przerwanym Restore': 'Po przerwanym przywracaniu konfiguracji',
    'Dla Backup sprawdzi': 'W przypadku tworzenia kopii sprawdzi',
}
FRONTEND = ("panel-app.mjs", "panel-app.css", "panel-layout.css",
            "backup-view.mjs", "restore-view.mjs", "backup-controller.mjs",
            "archive-refresh.mjs", "archive-labels.mjs", "pcc-logo.svg", "restore-panel.mjs", "recovery-view.mjs")


def fix_login_notice(destination):
    """QNAP-only notice reflects NAS authentication, not backup capability."""
    def replace(path, old, new):
        path = destination / path
        text = path.read_text(encoding='utf-8')
        if text.count(old) != 1:
            raise ValueError('Unexpected QNAP login notice source: ' + str(path))
        path.write_text(text.replace(old, new), encoding='utf-8')
    replace('plexconfigcontrol/qnap_web.py',
            "{'backup_create':bool(info['authenticated']",
            "{'qnap_authenticated':bool(info['authenticated']),'backup_create':bool(info['authenticated']")
    replace('plexconfigcontrol/static/backup-controller.mjs',
            'creationEnabled:capabilities.backup_create===true',
            'qnapAuthenticated:capabilities.qnap_authenticated,creationEnabled:capabilities.backup_create===true')
    replace('plexconfigcontrol/static/backup-view.mjs',
            """    find('[data-backup-unavailable]').hidden=value.creationEnabled;
    find('[data-backup-unavailable]').textContent=value.creationEnabled?'':
      tx('Backup creation is disabled in this installation.','Tworzenie kopii jest wyłączone w tej instalacji.');""",
            """    find('[data-backup-unavailable]').hidden=value.qnapAuthenticated!==false;
    find('[data-backup-unavailable]').textContent=value.qnapAuthenticated===false?
      tx('Sign in to QNAP before creating a backup.','Zaloguj się na Qnap przed utworzeniem kopii zapasowej'):'';""")
    replace('plexconfigcontrol/static/backup-view.mjs',
            "  find('[data-refresh]').addEventListener('click',()=>void refreshArchiveViews(client),options);",
            """  find('[data-refresh]').addEventListener('click',()=>void refreshArchiveViews(client),options);
  root.ownerDocument.addEventListener('pcc-qnap-auth-changed',()=>void controller.refresh(true),options);""")
    replace('plexconfigcontrol/static/qnap-tools.mjs',
            "try{await request('/api/qnap/auth',data);}finally{data.password='';data.totp='';}",
            "try{await request('/api/qnap/auth',data);document.dispatchEvent(new Event('pcc-qnap-auth-changed'));}finally{data.password='';data.totp='';}")

def patch_operation_ui(static):
    def replace(name, old, new):
        path = static / name
        text = path.read_text()
        if old not in text:
            raise ValueError('Missing baseline expression in ' + name)
        path.write_text(text.replace(old, new))

    for operation in ('backup', 'restore'):
        declaration = f"export function {operation}Result(snapshot,language='en'){{"
        replace('operation-outcome.mjs', declaration, declaration + '''
  if(snapshot?.progress?.active===true || ['RUNNING','VALIDATING'].includes(snapshot?.operation?.phase) ||
     ['QUEUED','RUNNING'].includes(snapshot?.execution?.state))return '';''')
    replace('operation-outcome.mjs', "'BACKUP_FAILED',", "'BACKUP_FAILED','BACKUP_CANCELLED','ROLLBACK_COMPLETED','ROLLBACK_FAILED',")
    replace('operation-outcome.mjs', "'SUCCEEDED','FAILED','RECOVERY_REQUIRED'", "'SUCCEEDED','FAILED','CANCELLED','RECOVERY_REQUIRED'")
    replace('operation-outcome.mjs', "['FAILED','SUCCESS']", "['FAILED','SUCCESS','CANCELLED']")
    replace('operation-outcome.mjs', "  if(operation.phase==='FAILED'&&outcome.code==='BACKUP_RECONCILED')",
            """  if(operation.phase==='CANCELLED'&&outcome.code==='BACKUP_CANCELLED')
    return tx('Backup cancelled. No new archive was saved.', 'Tworzenie kopii zapasowej anulowano. Nie zapisano nowego archiwum.');
  if(operation.phase==='FAILED'&&outcome.code==='BACKUP_RECONCILED')""")
    replace('operation-outcome.mjs', "  if(!executionMatches(snapshot,'RESTORE'))return '';",
            """  if(outcome?.code==='ROLLBACK_COMPLETED'&&operation.phase==='SUCCESS'&&operation.kind==='RESTORE'&&
     operation.snapshot_id===null&&snapshot.publication?.status==='NONE')
    return language==='pl'?'Poprzednia konfiguracja Plex została pomyślnie przywrócona.':'The previous Plex configuration was restored successfully.';
  if(outcome?.code==='ROLLBACK_FAILED'&&operation.phase==='FAILED'&&operation.kind==='RESTORE')
    return language==='pl'?'Nie udało się przywrócić poprzedniej konfiguracji Plex.':'The previous Plex configuration could not be restored.';
  if(!executionMatches(snapshot,'RESTORE'))return '';""")
    replace('submission-controller.mjs', "'SUCCEEDED','FAILED'", "'SUCCEEDED','FAILED','CANCELLED'")
    replace('submission-controller.mjs', "    FAILED:tx(", "    CANCELLED:tx('Operation cancelled.','Anulowano operację.'),\n    FAILED:tx(")
    replace('history-controller.mjs', "if (filter === 'BACKUP')", "if (filter === 'RESTORE') return ['RESTORE','ROLLBACK'].includes(row.kind);\n  if (filter === 'BACKUP')")
    replace('history-controller.mjs', "entries.filter(x => x.kind === 'RESTORE').length", "entries.filter(row => matchesFilter(row, 'RESTORE')).length")
    replace('history-controller.mjs', "        failed: entries.filter", "        cancelled: entries.filter(x => x.status === 'CANCELLED').length,\n        failed: entries.filter")
    replace('history-view.mjs', '<span data-total-label></span><b data-total>0</b>',
            '<span data-total-label></span><b data-total>0</b></section>'
            '<section class="pcc-card"><span data-cancelled-label></span><b data-cancelled>0</b>')
    replace('history-view.mjs', "'[data-total-label]':tx('Total','Wszystkie')", "'[data-total-label]':tx('Total','Wszystkie'),'[data-cancelled-label]':tx('Cancelled','Anulowane')")
    replace('history-view.mjs', "find('[data-total]').textContent = value.counts.all", "find('[data-total]').textContent = value.counts.all; find('[data-cancelled]').textContent = value.counts.cancelled")
    replace('history-view.mjs', "    RESTORE:tx(", "    ROLLBACK:tx('Restore previous configuration','Powrót do poprzedniej konfiguracji'),\n    RESTORE:tx(")
    replace('history-view.mjs', "FAILED:tx('FAILED','BŁĄD')", "CANCELLED:tx('CANCELLED','ANULOWANO'),FAILED:tx('ERROR','BŁĄD')")
    replace('panel-client.mjs', "      const response = await this.fetcher(path, {", """      let response;
      try { response = await this.fetcher(path, {""")
    replace('panel-client.mjs', """      });
      this.assertCurrent(epoch);""", """      }); } catch (error) {
        if (error.name==='AbortError' && signal?.aborted) throw error;
        throw new ApiError(0,{error:globalThis.document?.documentElement.lang==='pl'
          ? 'Utracono połączenie z serwerem PCC.' : 'Connection to the PCC server was lost.'});
      }
      this.assertCurrent(epoch);""")
    client = static / 'panel-client.mjs'
    client.write_text("import {trackOperationResponse} from './operation-workspace.mjs';\n" + client.read_text())
    replace('panel-client.mjs', "  operation(signal) { return this.request('/api/operation', {signal}); }", "  async operation(signal) {\n    const sent = performance.now();\n    const snapshot = await this.request('/api/operation', {signal});\n    return trackOperationResponse(snapshot, sent, performance.now());\n  }")
    replace('panel-client.mjs', '        const result = await response.json();',
            '''        const result = await response.json();
        if(path==='/api/session'&&response.status===401)
          result.session_check=response.headers.get('X-PCC-Session-Check');''')


def patch_plex_confirmation(text):
    text = text.replace("  placeControls();\n  auth.disabled", """  const pending=dialog.querySelector('[data-rollback-status]');
  if(pending){
    const state=info?.plex_state;
    pending.textContent=state==='STOPPED'
      ? tx('Plex is stopped. This restores the previous Plex configuration. Start Plex manually when it finishes.',
           'Plex jest zatrzymany. Ta operacja przywróci poprzednią konfigurację Plex. Po zakończeniu uruchom Plex ręcznie.')
      : state==='RUNNING'
      ? tx('Stop Plex in QNAP App Center to return to the previous configuration.',
           'Zatrzymaj Plex w QNAP App Center, aby wrócić do poprzedniej konfiguracji.')
      : tx('Plex status could not be confirmed.', 'Nie można potwierdzić stanu Plexa.');
    dialog.querySelector('[type=submit]').disabled=working||info?.busy||state!=='STOPPED';
  }
  placeControls();
  auth.disabled""")
    start=text.index('rollback.onclick=()=>{')
    end=text.index('accept.onclick=()=>{',start)
    text=text[:start]+"""rollback.onclick=()=>{
  const f=form(tx('Return to previous configuration','Wróć do poprzedniej konfiguracji'),'<p data-rollback-status role="status"></p>',true);
  if(info)info.plex_state='UNKNOWN';
  render();void poll();
  f.onsubmit=event=>{
    event.preventDefault();
    if(working||info?.busy||info?.plex_state!=='STOPPED')return;
    void submit(f,()=>request('/api/qnap/restore-review',{action:'rollback',confirmed:true}));
  };
};
"""+text[end:]
    start=text.index('recover.onclick=()=>{')
    end=text.index('rollback.onclick=()=>{',start)
    recover=text[start:end].replace('<p>${tx(', '<p data-recovery-status>${tx(')
    recover=recover.replace("  f.onsubmit=event=>{event.preventDefault();void submit", """  render();void poll();
  f.onsubmit=event=>{event.preventDefault();
    if(working||info?.busy||(info?.recovery_requires_stop&&info?.plex_state!=='STOPPED'))return;
    void submit""")
    text=text[:start]+recover+text[end:]
    text=text.replace("  placeControls();\n  auth.disabled", """  if(dialog.querySelector('[data-recovery-status]'))
    dialog.querySelector('[type=submit]').disabled=working||info?.busy||
      Boolean(info?.recovery_requires_stop&&info?.plex_state!=='STOPPED');
  placeControls();
  auth.disabled""")
    text=text.replace("}catch(failure){if(authenticated)error.textContent=failure.message;}",
                      "}catch(failure){if(info)info.plex_state='UNKNOWN';render();if(authenticated)error.textContent=failure.message;}")
    text=text.replace("},5000);","},2000);")
    return text


def prepare(destination):
    destination = Path(destination).absolute()
    if destination.exists():
        raise ValueError("Build source output already exists")
    bundle = ROOT / "source/PlexConfigControl-source-baseline.zip"
    assert hashlib.sha256(bundle.read_bytes()).hexdigest() == BUNDLE_SHA256
    with zipfile.ZipFile(bundle) as archive:
        assert len(archive.infolist()) == 122
        names = set()
        for member in archive.infolist():
            relative = PurePosixPath(member.filename)
            assert not relative.is_absolute() and ".." not in relative.parts
            assert not stat.S_ISLNK(member.external_attr >> 16)
            assert member.filename not in names
            names.add(member.filename)
            assert relative.parts[0] in {"plexconfigcontrol", "deploy", "qnap-private-tar",
                                         "LICENSE", "source-provenance.json"}
            assert member.file_size < 8 * 1024 * 1024
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(member))
    for relative in ('plexconfigcontrol/qnap_api.py','plexconfigcontrol/qnap_restore.py','plexconfigcontrol/qnap_service.py','plexconfigcontrol/qnap_web.py','plexconfigcontrol/qnap_eventlog.py','plexconfigcontrol/qnap_session.py','plexconfigcontrol/qnap_worker.py','qpkg/launcher.py'):
        target=destination / ('deploy/qnap/'+relative if relative.startswith('qpkg/') else relative)
        shutil.copy2(ROOT/'runtime'/relative,target)
    control=destination/'deploy/qnap/qpkg'
    shutil.copy2(ROOT/'build/qpkg/qpkg.cfg',control/'qpkg.cfg')
    routines=(ROOT/'build/qpkg/package_routines').read_text()
    orphan=(ROOT/'build/orphan_cleanup.py').read_text()
    block="    if ! /usr/local/bin/python3 - <<'PCC_ORPHAN_PY'\n"+orphan+"\nPCC_ORPHAN_PY\n    then\n        err_log \"PCC process cleanup failed; no unverified kill was sent.\"\n        return 1\n    fi"
    assert routines.count('    # PCC_ORPHAN_CLEANUP')==1
    (control/'package_routines').write_text(routines.replace('    # PCC_ORPHAN_CLEANUP',block))
    service = control / 'PCC.sh'
    code = service.read_text()
    old = ' stop|remove) "$PYTHON" -I -S "$LAUNCHER" --stop ;;'
    assert code.count(old) == 1
    service.write_text(code.replace(old, ' stop|remove) exec "$PYTHON" -I -S "$LAUNCHER" "--$1" ;;'))
    static = destination / "plexconfigcontrol/static"
    for name in FRONTEND:
        shutil.copy2(ROOT / "shared-ui" / name, static / name)
    common_ui = ROOT.parent / "TrueNAS/plexconfigcontrol/static"
    for name in ("operation-workspace.mjs", "restore-messages.mjs"):
        shutil.copy2(common_ui / name, static / name)
    web = destination / "plexconfigcontrol/web.py"
    code = web.read_text()
    anchor = "assets={'/assets/panel-client.mjs':'panel-client.mjs',"
    assert code.count(anchor)==1
    web.write_text(code.replace(anchor, anchor+"\n                '/assets/archive-refresh.mjs':'archive-refresh.mjs',\n                '/assets/archive-labels.mjs':'archive-labels.mjs',"))
    # Retain QNAP's runtime integration and the approved QNAP-only button gaps.
    tools = static / "qnap-tools.mjs"
    text = tools.read_text().replace('Confirm Restore review','Confirm Plex is working correctly').replace('Potwierdź sprawdzenie Restore', 'Potwierdź poprawne działanie Plexa')
    text = text.replace(
        'Confirm that you started Plex and checked libraries, playback and transcoding. This permanently removes the retained previous configuration and private staging files. The restored live configuration and source archive remain.',
        'Check libraries, playback and transcoding. Confirmation permanently removes the previous configuration and working files. The restored configuration and archive remain.')
    text = text.replace(
        'Potwierdź, że uruchomiłeś Plex i sprawdziłeś biblioteki, odtwarzanie oraz transkodowanie. Ta operacja trwale usunie zachowaną poprzednią konfigurację i prywatne pliki robocze. Działająca przywrócona konfiguracja i źródłowe archiwum pozostaną.',
        'Sprawdź biblioteki, odtwarzanie i transkodowanie. Potwierdzenie trwale usunie poprzednią konfigurację i pliki robocze. Przywrócona konfiguracja i archiwum pozostaną.')
    text = text.replace("    const response=await fetch(path,", "    let response; try { response=await fetch(path,")
    text = text.replace("    const result=await response.json();", """    } catch (failure) {
      if (failure.name==='AbortError') throw failure;
      throw Error(tx('Connection to the PCC server was lost.','Utracono połączenie z serwerem PCC.'));
    }
    const result=await response.json();""")
    text = text.replace("error.textContent=info.error||'';", """const results={
      BACKUP_CANCELLED:tx('Backup cancelled. No new archive was saved.','Tworzenie kopii zapasowej anulowano. Nie zapisano nowego archiwum.'),
      ROLLBACK_COMPLETED:tx('The previous Plex configuration was restored successfully.','Poprzednia konfiguracja Plex została pomyślnie przywrócona.'),
      ROLLBACK_FAILED:tx('The previous Plex configuration could not be restored.','Nie udało się przywrócić poprzedniej konfiguracji Plex.'),
    };
    error.textContent=info.busy?'':info.recovery_required
      ? tx('Recovery is required. Review the operation and its log.','Wymagane jest odzyskiwanie. Sprawdź operację i jej dziennik.')
      : (results[info.last_result]||(info.error?tx('The operation failed. Review its log.','Operacja nie powiodła się. Sprawdź jej dziennik.'):''));
    """)
    text = text.replace("info?.username||'ykrisw'", "info?.username||''")
    text = text.replace("let language='en',csrf=null", "let csrf=null")
    text = text.replace("language==='pl'?", "document.documentElement.lang==='pl'?")
    text = text.replace("    const prefs=await request('/api/settings');language=prefs.language;\n", "")
    text = text.replace("attributeFilter:['data-theme']});",
                        "attributeFilter:['data-theme']});\n"
                        "new MutationObserver(render).observe(document.documentElement,{attributes:true,attributeFilter:['lang']});")
    text = text.replace("function form(title,fields){", "function form(title,fields,confirmation=false){")
    text = text.replace("tx('Save','Zapisz');",
                        "confirmation?tx('Confirm','Potwierdź'):tx('Save','Zapisz');")
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if any(value in line for value in ("const f=form(tx('Recover the recorded operation'",
                                           "const f=form(tx('Return to previous configuration'",
                                           "const f=form(tx('Confirm Plex is working correctly'")):
            last = index if line.endswith("`);\n") else index + 1
            assert lines[last].endswith("`);\n")
            lines[last] = lines[last][:-3] + ",true);\n"
    text = patch_plex_confirmation(''.join(lines))
    totp = 'name="totp" type="password" inputmode="numeric"'
    if text.count(totp) != 1:
        raise ValueError("Unexpected QNAP TOTP input")
    tools.write_text(text.replace(totp, 'name="totp" type="text" inputmode="numeric"'))
    fix_login_notice(destination)
    patch_operation_ui(static)
    backup = destination / 'plexconfigcontrol/backup_archive.py'
    code = backup.read_text()
    code = code.replace('all_xattrs=False, preserve_symlinks=False):',
                        'all_xattrs=False, preserve_symlinks=False, cancel=lambda: None):', 1)
    old = 'validation=validate_archive(output, expected_symlinks=archive_links) if preserve_symlinks else validate_archive(output)'
    assert code.count(old) == 1
    backup.write_text(code.replace(old, """if verification_progress:
            verification_progress(0, None)
        options = {'expected_symlinks': archive_links} if preserve_symlinks else {}
        validation=validate_archive(output, progress_callback=lambda stage, done: cancel(), **options)"""))
    capture = destination / 'plexconfigcontrol/qnap_archive_capture.py'
    code = capture.read_text()
    assert code.count('preserve_symlinks=False):') == code.count('tar_runner=run_tar,') == 1
    capture.write_text(code.replace('preserve_symlinks=False):', 'preserve_symlinks=False, cancel=lambda: None):')
                       .replace('tar_runner=run_tar,', 'tar_runner=run_tar, cancel=cancel,'))
    css = (static / "qnap-tools.css").read_text()
    assert "row-gap:34px" in css and "row-gap:12px" in css
    (static / "qnap-tools.css").write_text(css.replace('--q-line:light-dark(#a5adb6', '--q-line:light-dark(#69727c') + """
html, body { margin: 0; min-height: 100%; }
.pcc-shell :is(button, input[type=password], input[type=text]),
.pcc-qnap-dialog :is(button, input) {
  -webkit-appearance: none;
  appearance: none;
}
""")
    login = (static / "panel-app.mjs").read_text()
    assert "const existing=root.querySelector('.pcc-login')" in login
    assert "input.readOnly=true" in login
    assert "const password = input.value; input.value = ''" not in login
    assert "any-pointer:coarse" in (static / "panel-layout.css").read_text()
    assert 'data-restore-progress-heading' in (static / "restore-view.mjs").read_text()
    for name in ('index.html','panel-shell.mjs','panel-app.mjs','settings-view.mjs'):
        path=static/name
        text=path.read_text()
        if name=='settings-view.mjs':
            text=text.replace('>PlexConfigControl</span>', '>'+PRODUCT+'</span>')
            text=text.replace('PlexConfigControl is designed for installation as a TrueNAS SCALE App, with application settings stored in an iXVolume.',
                              PRODUCT+' runs in QNAP App Center and stores its settings in the package directory.')
            text=text.replace('PlexConfigControl jest przeznaczony do instalacji jako aplikacja TrueNAS SCALE. Ustawienia programu są przechowywane w iXVolume.',
                              PRODUCT+' działa w QNAP App Center i przechowuje ustawienia w katalogu pakietu.')
        elif name=='panel-shell.mjs':
            text=text.replace('</svg>PlexConfigControl</div>',
                '</svg><span>PlexConfigControl QuTS hero <small class="pcc-brand-version">v1.6.7</small></span></div>')
        else:
            text=text.replace('PlexConfigControl',PRODUCT)
        path.write_text(text)
    setup=control/'setup.html'
    setup.write_text((ROOT/'build/qpkg/setup.html').read_text().replace('<b>Plex</b>ConfigControl','<b>Plex</b>ConfigControl 1.6.7 QuTShero'))
    for file in static.glob("*.mjs"):
        text = file.read_text()
        for old, new in PANEL_WORDING.items():
            text = text.replace(old, new)
        file.write_text(text)
    for file in destination.rglob("*.py"):
        compile(file.read_text(), str(file), "exec")
    for file in static.glob("*.mjs"):
        subprocess.run(["node", "--check", str(file)], check=True)
    versions = {
        destination / "plexconfigcontrol/__init__.py": "1.6.7",
        static / "settings-view.mjs": "1.6.7",
    }
    for file, version in versions.items():
        text = file.read_text()
        for old in ("0.3.0", "0.1.0.dev0", "1.0.10", "1.0.5"):
            text = text.replace(old, version)
        file.write_text(text)
    (destination / "qnap-private-tar/bin/pcc-tar").chmod(0o755)
    (destination / "deploy/qnap/qpkg/PCC.sh").chmod(0o755)
    # Let QDK install the official App Center icon slots, including disabled state.
    import cairosvg
    icons = destination / "deploy/qnap/qpkg/icons"
    icons.mkdir()
    for name, size in (("PCC.png",64),("PCC_gray.png",64),("PCC_80.png",80)):
        cairosvg.svg2png(url=str(static / "pcc-logo.svg"),write_to=str(icons/name),
                        output_width=size,output_height=size)
    builder = destination / "deploy/qnap/build_qpkg_preview.py"
    code = builder.read_text()
    anchor = "    (project/'shared').mkdir()"
    assert code.count(anchor)==1
    code = code.replace(anchor, anchor+"\n    copytree(ROOT/'deploy/qnap/qpkg/icons',project/'icons')")
    old_scope = "snapshot Backup and journaled subtree Restore enabled; overwrite and archive deletion disabled"
    assert code.count(old_scope) == 1
    code=code.replace("    info={'file':str(package),", "    package=package.rename(release/"+repr(PRODUCT+".qpkg")+")\n    info={'file':package.name,")
    builder.write_text(code.replace(old_scope,
                                    "snapshot Backup, journaled subtree Restore and archive deletion enabled; overwrite disabled"))
    print("QNAP sources, frontend guards and JavaScript syntax: OK")
    return destination

if __name__ == "__main__":
    prepare(sys.argv[1])
