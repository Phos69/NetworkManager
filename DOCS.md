# Network Manager Web

Per installazione, aggiornamento e recupero dati consultare la [wiki del progetto](https://github.com/Phos69/NetworkManager/wiki).

## Prima raccolta

1. Nel wizard scegliere il ruolo **Gateway**, **Switch** o **Server** e il driver dell’apparato. Inserire un nome, l’IPv4 privato, il protocollo e le credenziali. **Prova in sola lettura** verifica l’accesso. **Salva e raccogli** mostra l’avanzamento e permette di riprovare. Usare **Switch** anche per access point ed extender. Impostare separatamente il collegamento a monte e **Offre Wi-Fi ai client**. Con un driver router, abilitare SNMPv3 se l’apparato espone porte e tabella MAC via SNMP.
2. In **Mappa di rete** la linea continua indica un collegamento cablato e quella tratteggiata indica il Wi-Fi. Gli apparati senza collegamento compaiono con **Da definire**. Selezionare un apparato per vedere i suoi client diretti. La mappa indica le porte dei collegamenti cablati quando disponibili e conta i client con categoria e quelli da classificare.
3. In **Apparati** si possono correggere ruolo, driver e topologia, modificare il collegamento dell’host locale o rimuovere un apparato. Prima della rimozione, riassegnare i collegamenti a valle o lasciarli **Da definire**. La sezione **DHCP** consente di attivare o disattivare il servizio sui dispositivi che supportano la modifica. Il ruolo dell’apparato rimane indipendente. **Apri amministrazione** apre la pagina Web del dispositivo. L’URL può essere personalizzato nel profilo. Su Windows **Importa profili dal desktop** recupera i profili configurati o i preset originali.
4. Il pannello **Operazioni** sotto il logo mostra l’apparato, il passaggio corrente e la posizione delle richieste in attesa. Per verificare ogni sorgente aprire **Letture e capacità**. In **Impostazioni** si cambiano ping, letture e sincronizzazione automatica. I valori predefiniti sono una lettura client ogni ora e una lettura completa ogni 24 ore. **Riprova lettura** e **Aggiorna rete** eseguono una lettura completa su richiesta. I dati sono segnalati come datati dopo 75 minuti per i client e 25 ore per le impostazioni. Un errore conserva l’ultimo valore valido e ne mostra la data.
5. In **Apparati → Modifica**, selezionare **Ricorda le credenziali dopo il riavvio**. Su Windows le credenziali verificate vengono salvate in Gestione credenziali dell’account corrente. Su Home Assistant vengono cifrate nell’area dati privata dell’app. La chiave è salvata in un file separato nella stessa area. Un backup completo dell’app può quindi contenere sia l’archivio che la chiave. Togliere la spunta per eliminare le credenziali salvate.

## Client e Home Assistant

- La sincronizzazione include il server **Home Assistant** tra gli apparati con ruolo **Server**. Se Network Manager gira sullo stesso server viene mostrato un solo nodo con l’indicazione **Host locale**. **Collegamento host** modifica il collegamento di quel nodo. Per aggiungere un server a mano, scegliere il tipo **Home Assistant** nel profilo dell’apparato.

- Per impostazione predefinita ogni dieci secondi l’app invia un ping a un indirizzo LAN diverso, alternando client e apparati. In **Impostazioni** si può cambiare l’intervallo e applicare una fascia oraria. I dettagli del client e i nodi della mappa mostrano l’ultimo esito disponibile, con il relativo orario. **Offline al ping** indica che il client non ha risposto a ICMP. Il filtro **Presenza** usa l’ultimo stato disponibile.

- In **Mappa di rete** la tabella client contiene **Tag**, **Categoria**, **IPv4 / IPv6**, **MAC**, **Switch port / SSID** e **HomeAssistant**. Aprire il client per salvare una tag per il suo MAC. MAC distinti possono usare la stessa tag. Svuotare il campo ripristina il nome automatico, ricavato da Home Assistant quando associato. Le intestazioni ordinano le righe e uno sfondo verde identifica le prenotazioni DHCP.

- L’icona accanto al nome è verde per i client online, gialla per quelli offline e grigia per quelli mai visti. Fare clic sull’icona per scegliere fra le icone MDI incluse nell’app. **Usa icona della categoria** ripristina quella predefinita. La categoria si modifica nei dettagli del client o con la selezione multipla. Per i client senza categoria, un nome con prefisso riconoscibile come iPhone, Pixel o Redmi assegna automaticamente la categoria **Dispositivo mobile**. In **Apparati** i client sono raggruppati per categoria.

- Selezionare un apparato nella mappa per aprire le sezioni espandibili **IP Settings**, **DHCP** e **Wi-Fi**. Su PC la mappa e la scheda occupano ciascuna metà della larghezza disponibile. **Leggi configurazione** e **Riavvia** si trovano sopra le sezioni. La disponibilità delle modifiche e del riavvio dipende dal driver.

- Il TP-Link TL-WA850RE legge SSID, abilitazione dell’access point, password WPA e canale. Il Technicolor legge le impostazioni delle due bande anche dal pannello EasyMesh e riconosce le credenziali condivise. **Mostra** recupera la password dal dispositivo e segnala l’attesa. La password resta visibile fino a **Nascondi**, alla chiusura della sezione o alla sostituzione dei dati Wi-Fi.
- Il Netgear EX6120 legge i parametri IP, le impostazioni Wi-Fi delle due bande e i client collegati. Il profilo usa l’e-mail e la password del pannello Netgear. Il pulsante **Riavvia** richiede una conferma.

- **Modifica** apre l’editor della sezione. **Anteprima modifiche** mostra i valori proposti prima di **Applica e verifica**. Un cambio IP viene bloccato se l’indirizzo risulta già assegnato. La mappa viene aggiornata dopo l’accesso al nuovo indirizzo, il controllo dell’identificativo dell’apparato e la rilettura delle impostazioni. Un cambio non verificato resta in attesa e può essere controllato di nuovo con **Leggi configurazione**.

- Cercare per nome, MAC o IP e filtrare per apparato, presenza e categoria. Per cambiare la categoria di più client insieme, selezionarli, scegliere una categoria e usare **Salva selezione**. Un client è permanente se ha una prenotazione DHCP attiva o un’associazione a Home Assistant.
- **Presenza confermata** indica una sorgente che dichiara esplicitamente il client collegato. **Osservato** indica un lease, un elenco client o una tabella d’inoltro con ultima osservazione disponibile. Una prenotazione identifica un MAC noto. Nella tabella MAC, la porta indica raggiungibilità e può essere un uplink. L’assenza da una lettura lascia consultabile l’ultima osservazione e rende storico il collegamento.
- Un client rilevato in precedenza nelle tabelle MAC passa a **Non più disponibile** quando le letture valide degli switch confermano che è assente. Se l’assenza dura almeno tre giorni, una nuova conferma lo rimuove dall’inventario. Se ricompare, il conteggio si azzera. Le letture incomplete o fallite rinviano la rimozione. La pulizia tutela i client permanenti, quelli con prenotazioni DHCP disattivate o possibili associazioni a Home Assistant da verificare, le assegnazioni manuali e i client con presenza confermata da un’altra sorgente.
- Se un apparato a monte mostra più IP sullo stesso MAC, la mappa incrocia quei lease con la lista dei client online del TP-Link TL-WA850RE a valle. Usa il MAC letto dall’extender quando l’IP identifica un solo client e le due letture distano al massimo 15 minuti. Nei dettagli del client resta visibile il MAC riportato a monte.
- **Sincronizza Home Assistant** legge i registri e i sensori Wi-Fi. L’associazione usa un MAC univoco oppure, per i telefoni, un IP Wi-Fi recente riconosciuto nella rete locale. Il BSSID identifica l’access point. Per confermare il rapporto tra un MAC e un telefono, aprire il client e scegliere il dispositivo Home Assistant. Il nome della persona associata può completare la tag automatica. La rete Wi-Fi rilevata aggiorna la mappa quando individua l’access point, dando precedenza alla scelta manuale dell’apparato padre. Se il registro dichiara più MAC per lo stesso dispositivo, la lista nasconde le interfacce importate che non hanno letture, prenotazioni o associazioni manuali quando un altro MAC del dispositivo è già stato rilevato in rete. Quando si assegna un apparato al client, si può scegliere **Cablato**, **Wi-Fi** oppure lasciare il tipo su **Automatico**. [Sensori della Companion App](https://companion.home-assistant.io/docs/core/sensors/)
- Per TV e speaker l’app incrocia anche gli indirizzi esposti dalle integrazioni. Per Sky Q legge il MAC dalla pagina locale delle informazioni. Music Assistant arricchisce solo i client già presenti. I MAC importati automaticamente senza IP spariscono dalla lista quando non sono più dichiarati da Home Assistant e non hanno riferimenti attivi o dati assegnati a mano. Nel dettaglio di un client senza letture recenti, prenotazioni o associazioni attive, **Elimina dall’inventario** rimuove la voce, lo storico e le impostazioni locali del client dopo conferma. Per accedere ai dati dei player nativi di Music Assistant, compilare `music_assistant_url` e `music_assistant_token` nella configurazione dell’app su Home Assistant. Su Windows usare `NM_MA_URL` e `NM_MA_TOKEN`. L’URL è quello del server API di Music Assistant, normalmente sulla porta 8095. [API di Music Assistant](https://www.music-assistant.io/api/)
- Per riservare un IPv4 aprire il client e scegliere **Riserva IP**. Controllare il server e aprire l’anteprima. La webapp verifica la regola e mostra quando l’IP compare anche tra i client osservati. Su TP-Link TL-WA850RE usare il server DHCP del segmento per le prenotazioni.
- In **DHCP**, la tabella evidenzia gli apparati di rete e incrocia IP di gestione, MAC, lease e prenotazioni. Lo stato **DHCP senza prenotazione** richiede un lease identificato e una lettura valida delle prenotazioni del suo server DHCP. Gli apparati con modalità di assegnazione sconosciuta sono segnati **Da verificare**.
- In **DHCP**, si possono creare più prenotazioni con una sola anteprima. Per ciascun MAC la tabella indica l’IP osservato, la scadenza stimata quando il server espone il lease residuo e l’ora in cui l’app rileva il nuovo IP. Le verifiche continuano dopo un riavvio dell’app e usano le normali letture anche quando la scadenza non è disponibile.

## Database e aggiornamento

Windows e Home Assistant usano la stessa webapp e lo stesso schema SQLite. All’avvio la 0.3 aggiorna `network.sqlite3` in sede, conservando profili, mappa precedente, associazioni manuali e copie create prima delle scritture. I profili importati hanno un ruolo iniziale da verificare e gli apparati a valle senza topologia compaiono come **Da definire**. Per copiare il database, arrestare prima il servizio e copiare la directory dati.

In **Migrazione → Snapshot delle configurazioni** si può scaricare ogni versione JSON. La prima lettura valida salva le sezioni esposte dall’apparato, come DHCP e prenotazioni. Una configurazione già acquisita con gli stessi valori conserva la versione corrente. Letture parziali mantengono le altre sezioni all’ultimo valore valido. L’inventario conserva gli snapshot dei profili rimossi. Le credenziali e i dati grezzi dei protocolli sono esclusi dagli snapshot e dai profili esportati. Il confronto fra versioni e il ripristino automatico sono previsti per una fase successiva.

## Migrazione DHCP

In **Migrazione** scegliere l’apparato sorgente ed esportare il file. Selezionare poi la destinazione e importare il JSON. Un profilo DHCP trasferisce inizio/fine pool, durata del lease e prenotazioni attive. La destinazione mantiene IP di gestione e stato di attivazione DHCP.

Prima di ogni modifica DHCP viene conservata una copia scaricabile dalla pagina **Migrazione**. Per recuperare pool e prenotazioni, importare la copia e verificare l’anteprima. L’import DHCP aggiunge o aggiorna le associazioni per MAC. Per annullare una prenotazione appena aggiunta usare **DHCP → Rimuovi**. In caso di scrittura interrotta rileggere lo stato della destinazione prima di proseguire.

## Generazione dei pacchetti

Dalla radice del repository, con Python attivo e dipendenze web installate:

```powershell
python tools/package-addon.py
python -m pip install pyinstaller
./tools/build-web-windows.ps1 -Python python
```

I pacchetti si trovano in `dist`. Per sviluppare e verificare anche il desktop usare `python -m pip install -e ".[dev,web]"` e `python -m pytest`.

## Pianificazione

Le impostazioni salvate in SQLite valgono per l’istanza in uso. Le fasce **Ping** e **Lettura client** si interpretano nel fuso IANA selezionato. Due orari uguali valgono per l’intera giornata. La lettura completa include gli apparati supportati con accesso configurato, anche quando non rispondono al ping. Con un orario giornaliero impostato, la lettura completa parte alla prima occasione dopo quell’ora e si esegue al massimo una volta nella giornata dell’orario configurato. Se il servizio riparte più tardi, recupera la lettura della giornata.

La lettura dei client e le verifiche dei lease scaduti si svolgono all’interno della fascia client. Fuori dalla fascia ping, o con ping disattivato, le letture client pianificate procedono sugli apparati configurati. **Aggiorna rete**, **Leggi configurazione** e **Sincronizza Home Assistant** possono essere avviati dal pannello anche fuori dalle fasce automatiche. In **Ambiente e integrazioni** sono visibili disponibilità dei collegamenti, archivio e soglie di freschezza.

## Compatibilità e collaudo

Vedi [Funzionalità e compatibilità](docs/FUNZIONALITA.md) per la matrice dei driver e i risultati del collaudo live. [Integrare un nuovo apparato](docs/INTEGRARE_APPARATO.md) descrive il percorso per aggiungere un driver.

| Driver o ambiente | Copertura del collaudo 0.3 |
| --- | --- |
| Huawei DN8245X6 e Technicolor AGMY2020 TIM | Test dei parser e dei flussi DHCP/migrazione già presenti. Il flusso web usa fixture per accesso, letture, anteprime e scritture. |
| TP-Link TL-WA850RE | Test del driver e fixture per client, topologia Wi-Fi e assenza di prenotazioni. |
| Switch gestito SNMPv3 | Fixture tramite API web e agente SNMPv3 loopback per lettura e verifica delle porte. Modello e firmware fisici da collaudare. |
| Home Assistant | Fixture di registro per MAC multipli, bridge e scelte manuali. Percorso Ingress e intestazioni del Supervisor simulati per il collaudo browser. |

Per eseguire il collaudo Chrome/Chromium, installare `playwright` nell’ambiente Python, impostare `NM_TEST_BROWSER` al percorso dell’eseguibile e lanciare `python -m pytest tests/test_web_browser.py`. Le prove non richiedono apparati reali o credenziali di rete.
