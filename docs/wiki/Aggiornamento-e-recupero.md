# Aggiornamento e recupero

**Windows.** Chiudere la console e lanciare il nuovo installer con lo stesso account. Il setup utilizza la directory del precedente installatore ZIP nel profilo utente. Database, icone assegnate e impostazioni risiedono nella directory dati. La disinstallazione da **App installate** conserva quei dati. Per una copia di sicurezza arrestare il servizio e copiare l’intera directory dati. Su un PC o account diverso reinserire le credenziali di Windows.

**Aggiornamenti dal catalogo.** Creare un backup che includa Network Manager, quindi scegliere **Aggiorna** nella scheda dell’app. Al riavvio verificare la versione nel menu e aprire un profilo esistente.

**Passaggio dall’app locale al catalogo.** Il Supervisor assegna alle due installazioni directory dati distinte.

1. Annotare le opzioni dell’app locale, arrestarla e creare un backup Home Assistant che la includa. Conservare la vecchia installazione fino al collaudo.
2. Scaricare la copia decifrata dal pannello Backup con la chiave del kit di emergenza quando richiesta. Aprire il TAR e poi l’archivio dell’app locale. Estrarre la cartella contenente `network.sqlite3`, con gli eventuali file SQLite ausiliari, `.credentials.enc` e `.credentials.key`. I due file nascosti servono insieme per recuperare le credenziali ricordate.
3. Installare l’app dal catalogo. Prima di avviarla, copiare i file estratti nella sottocartella `network-manager-import` della directory di configurazione **della nuova app**, accessibile tramite la condivisione `addon_configs/<id-repository>_network_manager/`. All’interno del container la sottocartella corrisponde a `/config/network-manager-import/`.
4. Riportare nelle opzioni gli eventuali parametri Music Assistant e avviare. Il primo avvio verifica il backup e importa i dati in una directory vuota. Controllare quantità di apparati, tag, impostazioni e accesso in sola lettura a un profilo con credenziali ricordate.
5. Dopo la verifica rimuovere la copia temporanea dalla condivisione, che contiene anche la chiave. Se l’importazione fallisce, consultare il registro, arrestare la nuova app e riavviare la vecchia. Tenere attiva una sola istanza per la stessa rete.
