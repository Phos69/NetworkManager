# Network Manager

Inventario della rete locale, mappa dei collegamenti e gestione DHCP dalla stessa interfaccia su Windows e Home Assistant OS.

**[Scarica per Windows](https://github.com/Phos69/NetworkManager/releases/latest)** · **[Aggiungi a Home Assistant](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FPhos69%2FNetworkManager)** · **[Apri la wiki](https://github.com/Phos69/NetworkManager/wiki)**

- **Windows x64** — scaricare il file `Windows-x64-Setup.exe` della release, eseguirlo e aprire **Network Manager Web** dal menu Start.
- **Home Assistant OS (amd64 e aarch64)** — aggiungere il repository, installare **Network Manager** e selezionare **Apri interfaccia web**. Chi usa già l’app locale deve seguire la [guida al trasferimento](docs/wiki/Aggiornamento-e-recupero.md) prima del primo avvio.

In **Apparati** si configura la connessione al primo dispositivo. La mappa mostra client, collegamenti cablati e Wi-Fi, porte degli switch e associazioni Home Assistant. Le scritture DHCP passano da un’anteprima. La versione installata è visibile sotto il nome dell’app.

## Documentazione

- [Guida operativa](DOCS.md) e [apparati supportati](docs/FUNZIONALITA.md)
- [Integrare un driver](docs/INTEGRARE_APPARATO.md)
- [GUI desktop Qt e CLI](docs/Desktop-Qt.md)
- [Note di rilascio](CHANGELOG.md)

## Sviluppo

Con Python 3.10 o successivo, installare `python -m pip install -e ".[dev,web]"`, avviare `python run_web.py --open` e verificare con `python -m pytest`. I test browser usano Playwright e il percorso di Chrome o Chromium indicato da `NM_TEST_BROWSER`.

Il codice è distribuito con [licenza MIT](LICENSE). Le icone includono la [licenza di Pictogrammers](src/network_manager/assets/mdi/LICENSE).
