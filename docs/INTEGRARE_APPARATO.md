# Integrare un nuovo apparato

## 1. Capire quale profilo serve

- Per un host gestito altrove, usare **Server** e impostare l’URL di amministrazione. Home Assistant può essere registrato dalla sincronizzazione; l’app riconosce l’host locale su cui gira.
- Per uno switch che espone porte e tabella MAC via SNMPv3 provare prima il profilo **Switch** con il driver esistente. Un driver web serve quando occorrono letture o modifiche aggiuntive del firmware.
- Per un router, access point o extender confrontare modello e firmware con la [matrice delle funzionalità](FUNZIONALITA.md). Riutilizzare il driver esistente quando protocollo, autenticazione e payload sono compatibili.

## 2. Raccogliere un campione in sola lettura

Registrare modello, revisione firmware, IPv4 di gestione e protocollo. Verificare il login e osservare quali pagine o API del pannello restituiscono LAN, DHCP, lease e client, Wi-Fi, WAN e porte. Conservare campioni minimali con IP, token, cookie, chiavi Wi-Fi e identificativi reali sostituiti con valori di test. Annotare come il firmware distingue campo assente, dato vuoto e funzione disattiva. Per il Wi-Fi verificare separatamente entrambe le bande.

## 3. Implementare e registrare il driver

- Usare [RouterClientBase](../src/network_manager/clients/__init__.py) e i modelli [DhcpConfig, DhcpLease, LanGateway e StaticReservation](../src/network_manager/models.py). Il client gestisce autenticazione, sessione e normalizzazione del protocollo. Per login rifiutato o sessione scaduta usare le eccezioni esistenti.
- Registrare chiave, nome e classe in [clients/registry.py](../src/network_manager/clients/registry.py). Per access point o extender controllare anche i ruoli e i valori predefiniti in [web/inventory.py](../src/network_manager/web/inventory.py).
- Impostare esplicitamente i flag per scritture DHCP, prenotazioni, relay e configurazione LAN. Eseguire l’override dei metodi astratti con un errore chiaro quando il firmware non supporta l’operazione. Esporre i metodi opzionali Wi-Fi, WAN e riavvio solo per le capacità implementate.
- [web/collection.py](../src/network_manager/web/collection.py) seleziona le letture, ne registra gli esiti e converte lease e porte in osservazioni. [web/settings.py](../src/network_manager/web/settings.py) seleziona le sezioni modificabili. La matrice in **Impostazioni** usa le stesse capacità, quindi un nuovo driver compare senza duplicare gli elenchi nel frontend.
- Per campi critici, tornare con un esito di lettura parziale quando il firmware restituisce dati incompleti. La raccolta conserva l’ultimo valore valido. Seguire il percorso esistente di anteprima, backup, scrittura e rilettura. Per cambiare l’IP occorre anche verificare l’identità del dispositivo al nuovo indirizzo.

## 4. Collaudare

1. Creare fixture del firmware per login, parsing e fallimenti di sessione. Per una scrittura verificare payload, esito della rilettura e comportamento in caso di mancata applicazione.
2. Aggiungere il driver ai test web lungo il percorso **Prova in sola lettura → Salva e raccogli → Dettaglio**. Verificare le azioni disponibili, l’assenza delle azioni non implementate e che credenziali e password non compaiano in inventario, operazioni o snapshot.
3. Eseguire la suite e il test browser in locale. Il flusso di browser copre Windows e Ingress simulato.
4. Su un esemplare reale usare **Prova in sola lettura** e **Leggi configurazione**. Confrontare i valori con la pagina originale e registrare modello, firmware, data ed esito. Separare le verifiche di sola lettura dal collaudo di scritture o riavvio, che cambia lo stato operativo della rete.
5. Aggiornare la matrice e le note di configurazione in [DOCS.md](../DOCS.md). Per l’add-on generare il pacchetto da repository e aggiornare la versione in src/network_manager/__init__.py prima di pubblicarlo.

## Comandi di sviluppo

Con Python 3.10 o successivo e un ambiente virtuale attivo, dalla radice del repository:

```powershell
python -m pip install -e ".[dev,web]"
python -m pytest
python -m ruff check src tests
python run_web.py --no-browser
python tools/package-addon.py
```

Per il browser installare Playwright e impostare NM_TEST_BROWSER al percorso di Chrome o Chromium. Il dettaglio delle fixture e dei pacchetti è in [DOCS.md](../DOCS.md).
