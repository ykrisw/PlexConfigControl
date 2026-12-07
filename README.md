# PlexConfigControl

## 1.6.4 FINAL STABLE

PlexConfigControl backs up and restores Plex Media Server configuration on TrueNAS SCALE and QNAP QuTS hero. The project owner confirmed this version on both physical NAS platforms. The installers come from [the qualified source commit](https://github.com/ykrisw/PlexConfigControl/commit/bee38f610e324acd214e8b4653c780beda6f4c4a) and [the verified CI run](https://github.com/ykrisw/PlexConfigControl/actions/runs/47580828888).

[Official release](https://github.com/ykrisw/PlexConfigControl/releases/tag/v1.6.4) · [MIT License](LICENSE)

## QNAP QuTS hero — x86-64 (64-bit)

The QNAP 1.6.6 qualification package is named [PlexConfigControl 1.6.6 QuTShero](QNAP/README.md). The installer file is `PlexConfigControl 1.6.6 QuTShero.qpkg`.

[**Download PlexConfigControl_QuTShero_x86-64v1.6.4.qpkg**](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.4/PlexConfigControl_QuTShero_x86-64v1.6.4.qpkg)

**Purpose and operation:** Back up and restore your Plex Media Server configuration. Backups use a ZFS snapshot while Plex keeps running, then verify the archive data. Restore verifies the selected archive, waits for you to stop Plex manually, and retains the previous configuration for review or rollback.

**Installation:** Download the `.qpkg` and install it manually in QNAP App Center. Open PlexConfigControl, set the panel password, sign in to QNAP and choose the backup folder. Requires compatible QuTS hero with ZFS on x86-64; ARM and plain QTS are unsupported. The package is currently unsigned.

**License:** PlexConfigControl uses the MIT License (© 2026 Krzysztof Wojciechowski): free to use, modify and redistribute, including commercially, with the copyright and license notices retained. Provided without warranty. Bundled third-party components retain their own licenses. This package also includes GNU tar under GPLv3, with its source and license files.

[Source code, build files and instructions](QNAP/README.md) · [MIT License](QNAP/LICENSE) · [SHA-256 checksums](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.4/SHA256SUMS_QNAP)

## TrueNAS SCALE 1.6.4 — x86-64 (64-bit)

[**Download PlexConfigControl_TrueNAS_x86-64v1.6.4.zip**](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.4/PlexConfigControl_TrueNAS_x86-64v1.6.4.zip)

**Purpose and operation:** Back up and restore your Plex Media Server configuration. Backups use a ZFS snapshot while Plex keeps running, then verify the archive data. Restore verifies the selected archive, waits for you to stop Plex manually, and retains the previous configuration for review.

**Installation:** Download and extract the ZIP on your computer. Run the setup tool for Windows x64, Linux x64 or macOS Apple Silicon, connect to your TrueNAS server and choose the backup location and panel settings. The application runs on TrueNAS SCALE x86-64, not on your computer.

**License:** PlexConfigControl uses the MIT License (© 2026 Krzysztof Wojciechowski): free to use, modify and redistribute, including commercially, with the copyright and license notices retained. Provided without warranty. Bundled third-party components retain their own licenses.

[Source code, build files and instructions](TrueNAS/README.md) · [MIT License](TrueNAS/LICENSE) · [SHA-256 checksums](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.4/SHA256SUMS)
