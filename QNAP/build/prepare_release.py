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

ROOT = Path(__file__).resolve().parents[1]
BUNDLE_SHA256 = "6d71dd5161101fcc8dba84c9ec6181ffa50ac2ff9e66678c18653d48a233b0e9"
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
    web = destination / "plexconfigcontrol/web.py"
    code = web.read_text()
    anchor = "assets={'/assets/panel-client.mjs':'panel-client.mjs',"
    assert code.count(anchor)==1
    web.write_text(code.replace(anchor, anchor+"\n                '/assets/archive-refresh.mjs':'archive-refresh.mjs',\n                '/assets/archive-labels.mjs':'archive-labels.mjs',"))
    # Retain QNAP's runtime integration and the approved QNAP-only button gaps.
    tools = static / "qnap-tools.mjs"
    text = tools.read_text()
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
                                           "const f=form(tx('Confirm Restore review'")):
            last = index if line.endswith("`);\n") else index + 1
            assert lines[last].endswith("`);\n")
            lines[last] = lines[last][:-3] + ",true);\n"
    text = ''.join(lines)
    totp = 'name="totp" type="password" inputmode="numeric"'
    if text.count(totp) != 1:
        raise ValueError("Unexpected QNAP TOTP input")
    tools.write_text(text.replace(totp, 'name="totp" type="text" inputmode="numeric"'))
    fix_login_notice(destination)
    backup = destination / 'plexconfigcontrol/backup_archive.py'
    code = backup.read_text()
    code = code.replace('all_xattrs=False, preserve_symlinks=False):',
                        'all_xattrs=False, preserve_symlinks=False, cancel=lambda: None):', 1)
    old = 'validation=validate_archive(output, expected_symlinks=archive_links) if preserve_symlinks else validate_archive(output)'
    assert code.count(old) == 1
    backup.write_text(code.replace(old, """options = {'expected_symlinks': archive_links} if preserve_symlinks else {}
        validation=validate_archive(output, progress_callback=lambda stage, done: cancel(), **options)"""))
    capture = destination / 'plexconfigcontrol/qnap_archive_capture.py'
    code = capture.read_text()
    assert code.count('preserve_symlinks=False):') == code.count('tar_runner=run_tar,') == 1
    capture.write_text(code.replace('preserve_symlinks=False):', 'preserve_symlinks=False, cancel=lambda: None):')
                       .replace('tar_runner=run_tar,', 'tar_runner=run_tar, cancel=cancel,'))
    css = (static / "qnap-tools.css").read_text()
    assert "row-gap:34px" in css and "row-gap:12px" in css
    (static / "qnap-tools.css").write_text(css + """
html, body { margin: 0; min-height: 100%; }
.pcc-shell :is(button, input[type=password], input[type=text]),
.pcc-qnap-dialog :is(button, input) {
  -webkit-appearance: none;
  appearance: none;
}
""")
    import re
    for name in ('panel-app.css', 'panel-layout.css', 'approved-appearance.css',
                 'qnap-tools.css', 'restore-view.css'):
        path = static / name
        # Leave intentional circles expressed in percentages alone.
        path.write_text(re.sub(r'border-radius:\s*(?:[1-9]\d*(?:\.\d+)?px|0)(?:\s+(?:[1-9]\d*(?:\.\d+)?px|0))*\s*(?=[;}])',
                               'border-radius:0', path.read_text()))
    login = (static / "panel-app.mjs").read_text()
    assert "const existing=root.querySelector('.pcc-login')" in login
    assert "input.readOnly=true" in login
    assert "const password = input.value; input.value = ''" not in login
    assert "any-pointer:coarse" in (static / "panel-layout.css").read_text()
    assert 'data-restore-progress-heading' in (static / "restore-view.mjs").read_text()
    for file in destination.rglob("*.py"):
        compile(file.read_text(), str(file), "exec")
    for file in static.glob("*.mjs"):
        subprocess.run(["node", "--check", str(file)], check=True)
    versions = {
        destination / "plexconfigcontrol/__init__.py": "1.6.5",
        static / "settings-view.mjs": "1.6.5",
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
    builder.write_text(code.replace(old_scope,
                                    "snapshot Backup, journaled subtree Restore and archive deletion enabled; overwrite disabled"))
    print("QNAP sources, frontend guards and JavaScript syntax: OK")
    return destination

if __name__ == "__main__":
    prepare(sys.argv[1])
