# PlexConfigControl 1.6.6 QuTShero

Oficjalne wydanie QNAP, zatwierdzone przez właściciela po kwalifikacji na rzeczywistym NAS-ie.

[**Pobierz PlexConfigControl 1.6.6 QuTShero.qpkg**](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.6/PlexConfigControl.1.6.6.QuTShero.qpkg) · [SHA-256](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.6/SHA256SUMS_QNAP) · [Wydanie](https://github.com/ykrisw/PlexConfigControl/releases/tag/v1.6.6)

Kanały App Center: [polski](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.6/qnap-repository-pl.xml) · [angielski](https://github.com/ykrisw/PlexConfigControl/releases/download/v1.6.6/qnap-repository.xml)

Zakwalifikowany instalator zbudowano z commita [914d4cc](https://github.com/ykrisw/PlexConfigControl/commit/914d4cc1f38833e0d993a2d2871c9af01053ae1f) i udostępniono w [przebiegu GitHub Actions](https://github.com/ykrisw/PlexConfigControl/actions/runs/47841920245). GitHub zastępuje spacje kropkami w nazwie pobieranego zasobu.

Pakiet dla QuTS hero z ZFS na x86-64, nie dla ARM ani zwykłego QTS. Wydawca: Krzysztof Wojciechowski. Pakiet pozostaje niepodpisany cyfrowo.

| Zawartość | Lokalizacja |
| --- | --- |
| Pełny zachowany eksport źródeł, narzędzi i licencji | [source](source/) |
| Przygotowanie źródeł i budowanie QPKG | [build](build/) |
| Aktualny interfejs nakładany na bazę | [shared-ui](shared-ui/) |
| Testy QNAP | [tests](tests/) |
| Instrukcje i ograniczenia | [build/README.md](build/README.md) |
| Licencja aplikacji | [LICENSE](LICENSE) |

ZIP źródeł jest historyczną bazą 1.0.5 o zachowanej sumie kontrolnej. Bieżący skrypt buduje pakiet w wersji **1.6.8**. Skrypt `build/prepare_release.py` weryfikuje ZIP, rozpakowuje źródła i nakłada aktualny interfejs oraz poprawki QNAP. Przykład: `python build/prepare_release.py .qnap-build/source` (Node.js i CairoSVG 2.8.2 na komputerze budującym).

Ten katalog zawiera własne dane wejściowe budowania i nie wymaga plików z TrueNAS. Zmiany wspólnego wyglądu należy stosować w obu zbiorach. Licencje i źródła GNU tar oraz jego zależności pozostają w eksporcie źródłowym.

[TrueNAS](../TrueNAS/README.md)

## Maintenance source

Native runtime fixes are readable under [runtime](runtime/). The preparation script overlays them onto the verified baseline. The NAS session token is stored only in root-owned private application storage; no password or TOTP code is saved. A read-only keepalive retains the session until QNAP itself invalidates it. Profile/account events create permanent files in the selected `Logs` folder; events before folder selection are queued privately and exported when the folder is configured.

Restore supports QNAP Library parents with mode 0777 without changing permissions or ACLs. On legacy ZFS the move is limited to the recorded Plex/private-workspace directory pairs, with source and destination identity checks and retained-original recovery. Keep Plex stopped and do not modify these directories during Restore.

## Certificate maintenance
The local NAS certificate is reloaded before each verified API connection without clearing the session. QNAP itself can invalidate its token. Fresh installation and actual QDK uninstall are tested in disposable CI; Plex data, archives and permanent operation logs are preserved.
