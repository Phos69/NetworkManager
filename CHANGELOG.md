# 0.4.2

- L’inventario indica come permanenti solo i client con una prenotazione DHCP attiva o un’associazione a Home Assistant. La regola si applica anche ai client già registrati.

# 0.4.1

- I client senza prenotazione DHCP già rilevati nelle tabelle MAC possono comparire come **Non più disponibile**. Dopo tre giorni di assenza confermata vengono rimossi dall’inventario. I client permanenti e quelli con collegamenti manuali sono preservati.

# 0.4.0

Prima distribuzione della webapp per Windows x64 e Home Assistant OS (amd64 e aarch64).

- Installer Windows per utente, con icone Material Design e salvataggio delle credenziali nel profilo Windows.
- Installazione e aggiornamenti da catalogo Home Assistant con immagini precompilate.
- Versione visibile sotto il nome dell’app. Le porte degli switch sono consultabili nella mappa.
- Per passare dall’add-on locale al catalogo seguire la guida di aggiornamento prima del primo avvio.
