# PlexConfigControl 1.6.8 — TrueNAS SCALE

Use the setup package for your desktop operating system. The application itself runs on the TrueNAS SCALE x86-64 server.

| Platform | Installer | SHA-256 |
| --- | --- | --- |
| TrueNAS setup for Linux (x86-64) | [ZIP](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_TrueNAS_v1.6.8_Linux_x86-64.zip) | [Checksum](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_TrueNAS_v1.6.8_Linux_x86-64.zip.sha256) |
| TrueNAS setup for macOS (Apple Silicon) | [ZIP](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_TrueNAS_v1.6.8_macOS_ARM64.zip) | [Checksum](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_TrueNAS_v1.6.8_macOS_ARM64.zip.sha256) |
| TrueNAS setup for Windows (x86-64) | [ZIP](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_TrueNAS_v1.6.8_Windows_x86-64.zip) | [Checksum](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.8/PlexConfigControl_TrueNAS_v1.6.8_Windows_x86-64.zip.sha256) |

[Official release](https://github.com/ykrisw/PlexConfigControl/releases/tag/v1.6.8)

A fresh installation creates a new archive folder. The panel automatically finds compatible archives placed there. Uninstallation preserves user archives and logs.

See the [English installation manual](Install%20Manual.md) and [Polish installation manual](Instrukcja%20Instalacji.md) for installation and HTTPS connection guidance.

| Contents | Location |
| --- | --- |
| Application and panel source | [plexconfigcontrol](plexconfigcontrol/) |
| Installers and packaging | [deploy](deploy/) |
| Tests | [tests](tests/) |
| Containers | [Dockerfile](Dockerfile), [Dockerfile.worker](Dockerfile.worker) |
| Design and integration | [design](design/) |
| Manuals | [English](Install%20Manual.md), [Polish](Instrukcja%20Instalacji.md) |
| License | [LICENSE](LICENSE) |

Run builds and tests from the TrueNAS directory. GitHub automation is located in `.github/workflows`.

[QNAP](../QNAP/README.md)
