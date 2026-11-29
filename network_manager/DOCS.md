# Installazione su Home Assistant OS

1. Aprire [Aggiungi il repository a Home Assistant](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FPhos69%2FNetworkManager). In alternativa, in **Impostazioni → App → Installa app → Repository** aggiungere `https://github.com/Phos69/NetworkManager`.
2. Aprire **Network Manager** nel catalogo appena aggiunto e scegliere **Installa**. Sono supportate le architetture amd64 e aarch64.
3. Chi proviene dalla precedente app locale deve preparare i dati **prima del primo avvio**. [Guida al trasferimento](https://github.com/Phos69/NetworkManager/wiki/Aggiornamento-e-recupero).
4. Selezionare **Avvia → Apri interfaccia web**. Ingress autentica l’utente e il Supervisor fornisce la connessione a Home Assistant. Per i player di Music Assistant, impostare URL e token nelle opzioni dell’app.

L’inventario risiede nella directory persistente interna `/data/network-manager`. Per il primo apparato seguire la [guida iniziale](https://github.com/Phos69/NetworkManager/wiki/Primo-avvio).
