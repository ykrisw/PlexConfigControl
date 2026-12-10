# PlexConfigControl

PlexConfigControl backs up and restores Plex Media Server configuration on QNAP QuTS hero and TrueNAS SCALE.

[MIT License](LICENSE)

## PlexConfigControl 1.6.6 QuTShero

[**Download PlexConfigControl 1.6.6 QuTShero.qpkg**](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.6/PlexConfigControl.1.6.6.QuTShero.qpkg) · [Official QNAP release](https://github.com/ykrisw/PlexConfigControl/releases/tag/v1.6.6)

**Purpose and operation:** Back up and restore your Plex Media Server configuration. Backups use a ZFS snapshot while Plex keeps running, then verify the archive data. Restore verifies the selected archive, waits for you to stop Plex manually, and retains the previous configuration for review or rollback.

**Installation:** Download the `.qpkg` and install it manually in QNAP App Center. Open PlexConfigControl, set the panel password, sign in to QNAP and choose the backup folder. Requires compatible QuTS hero with ZFS on x86-64; ARM and plain QTS are unsupported. The package is currently unsigned.

**License:** PlexConfigControl uses the MIT License (© 2026 Krzysztof Wojciechowski): free to use, modify and redistribute, including commercially, with the copyright and license notices retained. Provided without warranty. Bundled third-party components retain their own licenses. This package also includes GNU tar under GPLv3, with its source and license files.

[Source code, build files and instructions](QNAP/README.md) · [MIT License](QNAP/LICENSE) · [SHA-256 checksums](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.6/SHA256SUMS_QNAP)

## TrueNAS SCALE 1.6.4 — x86-64 (64-bit)

[**Download PlexConfigControl_TrueNAS_x86-64v1.6.4.zip**](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.4/PlexConfigControl_TrueNAS_x86-64v1.6.4.zip)

**Purpose and operation:** Back up and restore your Plex Media Server configuration. Backups use a ZFS snapshot while Plex keeps running, then verify the archive data. Restore verifies the selected archive, waits for you to stop Plex manually, and retains the previous configuration for review.

**Installation:** Download and extract the ZIP on your computer. Run the setup tool for Windows x64, Linux x64 or macOS Apple Silicon, connect to your TrueNAS server and choose the backup location and panel settings. The application runs on TrueNAS SCALE x86-64, not on your computer.

**License:** PlexConfigControl uses the MIT License (© 2026 Krzysztof Wojciechowski): free to use, modify and redistribute, including commercially, with the copyright and license notices retained. Provided without warranty. Bundled third-party components retain their own licenses.

[Source code, build files and instructions](TrueNAS/README.md) · [MIT License](TrueNAS/LICENSE) · [SHA-256 checksums](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.4/SHA256SUMS)

## Future GitHub releases

Each final release ships four independent installers with the same release version and a separate SHA-256 for each installer. The targets are TrueNAS Setup for macOS Apple Silicon, Windows x64 and Linux x64, plus the QNAP QuTS hero package.
