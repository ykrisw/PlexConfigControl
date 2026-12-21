# PlexConfigControl 1.6.8 — QNAP QuTS hero

[Download the QNAP installer ZIP](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_QuTShero_v1.6.8_x86-64.zip) · [SHA-256](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_QuTShero_v1.6.8_x86-64.zip.sha256) · [Official release](https://github.com/ykrisw/PlexConfigControl/releases/tag/v1.6.8)

The ZIP contains the PL/EN installer and QPKG for manual installation in App Center. This unsigned package targets x86-64 QuTS hero systems with ZFS, not ARM or plain QTS. Publisher: Krzysztof Wojciechowski.

Version 1.6.8 retains the qualified 1.6.7 behavior, including archive folder reuse and timer synchronization after wake.

| Contents | Location |
| --- | --- |
| Preserved source, tools and licenses | [source](source/) |
| Source preparation and QPKG build | [build](build/) |
| Current UI overlay | [shared-ui](shared-ui/) |
| QNAP tests | [tests](tests/) |
| Instructions and limitations | [build/README.md](build/README.md) |
| Application license | [LICENSE](LICENSE) |

The source ZIP is the historical 1.0.5 baseline with a preserved checksum and is a required build input, not a distributed old release. The current script builds version 1.6.8. The `build/prepare_release.py` script verifies and extracts the ZIP, then overlays the current UI and QNAP fixes. Example: `python build/prepare_release.py .qnap-build/source` (Node.js and CairoSVG 2.8.2 on the build computer).

This folder has independent build inputs and does not depend on the TrueNAS files. Apply shared UI changes to both sets of sources. GNU tar and dependency sources and licenses remain in the source export.

[TrueNAS](../TrueNAS/README.md)

## Maintenance source

Native runtime fixes are readable under [runtime](runtime/). The preparation script overlays them onto the verified baseline. The NAS session token is stored only in root-owned private application storage; no password or TOTP code is saved. A read-only keepalive retains the session until QNAP itself invalidates it. Profile/account events create permanent files in the selected `Logs` folder; events before folder selection are queued privately and exported when the folder is configured.

Restore supports QNAP Library parents with mode 0777 without changing permissions or ACLs. On legacy ZFS the move is limited to the recorded Plex/private-workspace directory pairs, with source and destination identity checks and retained-original recovery. Keep Plex stopped and do not modify these directories during Restore.

## Certificate maintenance
The local NAS certificate is reloaded before each verified API connection without clearing the session. QNAP itself can invalidate its token. Fresh installation and actual QDK uninstall are tested in disposable CI; Plex data, archives and permanent operation logs are preserved.
