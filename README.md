# PlexConfigControl

## Stable reference baseline — Master Main (v1.6.3)

Designated by the project owner on 1 December 2026 as the stable reference for all future development. The reference source snapshot is commit [`cb15c91c0775e03edc7521bffa1b4da69e9410d5`](https://github.com/ykrisw/PlexConfigControl/commit/cb15c91c0775e03edc7521bffa1b4da69e9410d5), previously identical on `main` and `master`. Preserve accepted functionality and UI; future changes must start from this baseline. Application tests, native desktop installer, Windows and Mint browser UI tests, and build test installation completed successfully for this snapshot.

**TrueNAS 1.6.3 — final owner acceptance (2 December 2026).** The project owner downloaded the latest published installer, performed a fresh installation on the actual TrueNAS host and confirmed full operation. This exact published ZIP (updated 1 December 2026, 14:41:26 UTC; GitHub-reported SHA-256 `20b78a2b2b0a59603249d3c030d48d6921c302018c8960ced5e7e204fe7ebf95`) is the completed stable reference installer. Preserve it without rebuilding or replacing it. The latest CI run passed native installer build/publication and application tests; the separate installation/browser workflows reported failures and are not represented as passing. QNAP final owner acceptance remains pending.

**Current releases — 2 December 2026.** **TrueNAS SCALE 1.6.3** has been installed and successfully tested by the project owner on an actual TrueNAS host: installation, Plex configuration backup and restore all completed without problems. **QNAP QuTS hero 1.6.3** is provisionally owner-tested and working. Final owner acceptance is conditional on one week of satisfactory operation of this exact QNAP version, including successful Plex configuration backup and restore; that condition has not yet been confirmed. Earlier validation records: [QNAP](QNAP/VALIDATION-1.6.md) · [TrueNAS](TrueNAS/VALIDATION-1.6.md). Each platform has its own download and checksum.

## QNAP QuTS hero — x86-64 (64-bit)

[**Download PlexConfigControl_QuTShero_x86-64v1.6.3.qpkg**](https://github.com/ykrisw/PlexConfigControl/releases/download/qnap-v1.6.3/PlexConfigControl_QuTShero_x86-64v1.6.3.qpkg)

**Purpose and operation:** Back up and restore your Plex Media Server configuration. Backups use a ZFS snapshot while Plex keeps running, then verify the archive data. Restore verifies the selected archive, waits for you to stop Plex manually, and retains the previous configuration for review or rollback.

**Installation:** Download the `.qpkg` and install it manually in QNAP App Center. Open PlexConfigControl, set the panel password, sign in to QNAP and choose the backup folder. Requires compatible QuTS hero with ZFS on x86-64; ARM and plain QTS are unsupported. The package is currently unsigned.

**License:** PlexConfigControl uses the MIT License (© 2026 Krzysztof Wojciechowski): free to use, modify and redistribute, including commercially, with the copyright and license notices retained. Provided without warranty. Bundled third-party components retain their own licenses. This package also includes GNU tar under GPLv3, with its source and license files.

[Source code, build files and instructions](QNAP/README.md) · [MIT License](QNAP/LICENSE) · [SHA-256 checksums](https://github.com/ykrisw/PlexConfigControl/releases/download/qnap-v1.6.3/SHA256SUMS_QNAP)

**Owner test status (23 November 2026): Provisionally tested / working.** The owner will consider QNAP 1.6.3 final only after the current installed version has operated satisfactorily for one week and completed backup and restore successfully. This does **not** yet record final acceptance.

## TrueNAS SCALE 1.6.3 — x86-64 (64-bit)

[**Download PlexConfigControl_TrueNAS_x86-64v1.6.3.zip**](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.3/PlexConfigControl_TrueNAS_x86-64v1.6.3.zip)

**Purpose and operation:** Back up and restore your Plex Media Server configuration. Backups use a ZFS snapshot while Plex keeps running, then verify the archive data. Restore verifies the selected archive, waits for you to stop Plex manually, and retains the previous configuration for review.

**Installation:** Download and extract the ZIP on your computer. Run the setup tool for Windows x64, Linux x64 or macOS Apple Silicon, connect to your TrueNAS server and choose the backup location and panel settings. The application runs on TrueNAS SCALE x86-64, not on your computer.

**License:** PlexConfigControl uses the MIT License (© 2026 Krzysztof Wojciechowski): free to use, modify and redistribute, including commercially, with the copyright and license notices retained. Provided without warranty. Bundled third-party components retain their own licenses.

[Source code, build files and instructions](TrueNAS/README.md) · [MIT License](TrueNAS/LICENSE) · [SHA-256 checksums](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.3/SHA256SUMS)

**Earlier owner-tested release (23 November 2026):** Installation, backup creation, and restore succeeded on TrueNAS SCALE. Previously owner-tested installer ZIP SHA-256: `3967090989d239bc3d7c7f35aa61ec850fed91af267df7c0d2dc912c2b0ce2ab`. The same TrueNAS 1.6.3 release is tracked on both `main` and `master`; QNAP 1.6.3 remains separately distributed and provisionally tested, pending the owner's one-week acceptance criterion.

TrueNAS 1.6.3 adds certificate recovery through authenticated SSH and keeps the local panel available when the API cannot be verified. [HTTPS and repair instructions](TrueNAS/INSTALL-EN.md#https-and-connection-repair-161). Superseded TrueNAS 1.6 and 1.6.1 installers have been removed; QNAP 1.6.3 reloads the trusted local certificate before each API connection.
