# Risoluzione dei problemi

| Sintomo | Verifica |
| --- | --- |
| Il browser su Windows non si apre | Controllare la console e aprire manualmente `http://127.0.0.1:8099/`. Se la porta è occupata, chiudere l’altra istanza oppure avviare `NetworkManagerWeb.exe --port 8100`. |
| Home Assistant non mostra l’app | Verificare l’URL del repository, aggiornare il catalogo e controllare che l’host usi amd64 o aarch64. |
| La sincronizzazione non trova Home Assistant | Verificare **Ambiente e integrazioni**. Su Windows controllare URL e token dell’account che ha avviato il servizio. Su Home Assistant aprire l’app da Ingress. |
| Il nuovo add-on mostra una mappa vuota | Verificare che i dati siano stati predisposti prima del primo avvio e aprire il registro dell’app. Conservare il backup originale e il profilo locale. |
| Un apparato non espone un’impostazione | Controllare modello, firmware e risultato della lettura nella matrice delle funzionalità in Impostazioni. |

Per segnalare un problema indicare la versione visibile sotto il nome dell’app, la piattaforma e i passaggi che riproducono il problema. Oscurare nomi della rete e credenziali prima di allegare log o immagini.
