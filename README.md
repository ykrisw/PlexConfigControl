# PlexConfigControl 1.6.8

PlexConfigControl backs up and restores Plex Media Server configuration on QNAP QuTS hero and TrueNAS SCALE.

[Official release](https://github.com/ykrisw/PlexConfigControl/releases/tag/v1.6.8) · [MIT License](LICENSE) · [Support and bug reports](https://github.com/ykrisw/PlexConfigControl/issues)

## Downloads

| Platform | Installer | SHA-256 |
| --- | --- | --- |
| QNAP QuTS hero (x86-64) | [ZIP](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_QuTShero_v1.6.8_x86-64.zip) | [Checksum](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_QuTShero_v1.6.8_x86-64.zip.sha256) |
| TrueNAS setup for Linux (x86-64) | [ZIP](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_TrueNAS_v1.6.8_Linux_x86-64.zip) | [Checksum](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_TrueNAS_v1.6.8_Linux_x86-64.zip.sha256) |
| TrueNAS setup for macOS (Apple Silicon) | [ZIP](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_TrueNAS_v1.6.8_macOS_ARM64.zip) | [Checksum](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_TrueNAS_v1.6.8_macOS_ARM64.zip.sha256) |
| TrueNAS setup for Windows (x86-64) | [ZIP](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_TrueNAS_v1.6.8_Windows_x86-64.zip) | [Checksum](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_TrueNAS_v1.6.8_Windows_x86-64.zip.sha256) |

Each ZIP package contains a Polish/English installer. Verify the corresponding SHA-256 checksum before installation.

## Features

- Back up Plex configuration using ZFS snapshots while Plex remains running, then verify archive data.
- Verify the selected archive before restore. Stop Plex when prompted and retain the previous configuration for review or rollback.
- On TrueNAS, a fresh installation creates a new archive folder; the panel detects compatible archives placed there. Uninstallation preserves user archives and logs.
- On QNAP, version 1.6.8 retains the qualified 1.6.7 behavior, including archive folder reuse and timer synchronization after wake.

## Installation

### QNAP QuTS hero

Use the QNAP package for x86-64 systems with ZFS. ARM and plain QTS are not supported. Extract the ZIP and use its installer or install the included QPKG manually in App Center. The QPKG is unsigned. Open PlexConfigControl and configure the panel and archive folder.

[QNAP source, build instructions and limitations](QNAP/README.md)

### TrueNAS SCALE

The application runs on the TrueNAS SCALE x86-64 server. Choose the setup package for your desktop operating system, extract it, run the setup tool, connect to the NAS and configure the archive location and panel settings.

[TrueNAS source and installation documentation](TrueNAS/README.md)

## Support

For questions, installation problems, feature requests and bug reports, use [GitHub Issues](https://github.com/ykrisw/PlexConfigControl/issues). Do not include passwords, tokens or other private information in reports.

## License

MIT License © 2026 Krzysztof Wojciechowski. Bundled third-party components retain their own licenses. The QNAP package includes GNU tar under GPLv3, with its source and license files.
