# Network Manager per Home Assistant

La versione web 0.3 introduce l’inventario SQLite versionato, la raccolta e lo storico delle configurazioni, la topologia, i client permanenti e le associazioni Home Assistant. La guida descrive il flusso consegnato e la compatibilità verificata. Il confronto guidato fra snapshot, il ripristino automatico e le automazioni rimangono nella fase successiva. [Guida della webapp](../DOCS.md)

## Obiettivo e perimetro della prima versione

Da una sola schermata, l’amministratore deve poter trovare un dispositivo, capire attraverso quale apparato è collegato, aprire la relativa scheda Home Assistant e riservargli un indirizzo IPv4. Dalla scheda dello switch deve poter leggere e modificare le impostazioni supportate e trasferire una configurazione compatibile a un apparato sostitutivo.

La prima versione completa richiede un server DHCP con prenotazioni scrivibili, almeno uno switch gestito con un driver collaudato e un access point o extender che esponga la lista dei client. La compatibilità si dichiara per modello, firmware e operazione. Il primo rilascio intermedio può già offrire l’inventario e le prenotazioni usando i driver del desktop.

## Cosa riutilizzare dall’app desktop

| Componente | Base disponibile | Lavoro per l’add-on |
| --- | --- | --- |
| Huawei DN8245X6-8X TIM e Technicolor AGMY2020 TIM | Driver Python per configurazione DHCP, lettura lease e gestione prenotazioni MAC–IPv4 | Verificare i permessi e la persistenza delle singole operazioni sui firmware del sito. |
| TP-Link TL-WA850RE | Lettura client e lettura/scrittura dei parametri DHCP esposti. Sul firmware documentato mancano le prenotazioni statiche. | Usarlo come fonte per la mappa. Inviare le richieste di prenotazione al server DHCP del segmento. |
| Profili di migrazione | Esportazione e importazione JSON dei parametri DHCP e delle prenotazioni. Il flusso desktop applica il profilo alla destinazione e lascia attiva la sorgente se lo era. | Importare i profili esistenti, aggiungere anteprima per campo e introdurre uno schema distinto per porte e VLAN. |
| Mappa | Aggregazione di dispositivi salvati, lease e prenotazioni, con conflitti IP e campi per porta, SSID e radio quando disponibili | Aggiungere relazioni topologiche documentate, copertura per segmento e associazioni al registro HA. |
| Applicazione Windows | Interfaccia PySide6, raccolta dati locale con strumenti Windows e credenziali nel portachiavi di Windows | Riutilizzare modelli, parser, driver e test in un servizio Python Linux. Sostituire GUI, raccolta locale e archiviazione delle credenziali. |

Il registro del desktop contiene tre driver. La denominazione «Switch Manager» nell’interfaccia raggruppa anche router ed extender. Per offrire la configurazione delle porte serve identificare un modello di switch gestito presente nell’impianto e sviluppare o integrare il relativo driver. Riferimenti nel repository: [driver disponibili](../src/network_manager/clients/registry.py), [profili DHCP](../src/network_manager/migration.py), [mappa esistente](../src/network_manager/network_map.py) e [test di migrazione](../tests/test_migration.py).

## Requisiti funzionali e criteri di accettazione

### 1. Gestire switch e access point dalla GUI

- La vista **Apparati** mostra nome, modello, firmware se disponibile, indirizzo di gestione, segmento, ruolo e data dell’ultima lettura. Uno stesso apparato può svolgere più ruoli. L’amministratore può aggiungerlo e provare le credenziali in sola lettura.
- La scheda **Porte** presenta stato del collegamento, velocità, nome porta, VLAN e client osservati secondo i dati esposti. Per il primo switch il collaudo deve includere la modifica di almeno un’impostazione di porta e, sul modello scelto per le VLAN, la configurazione di appartenenza tagged/untagged e PVID. PoE e altri controlli richiedono supporto specifico. La scheda **Wi-Fi** mostra SSID, radio e client quando disponibili.
- Prima del salvataggio la GUI mostra apparato, porta e differenze. Evidenzia gli effetti sulla porta di uplink o sulla VLAN di gestione. Dopo il salvataggio rilegge lo stato e segnala eventuali valori ignorati dal firmware.
- **Accettazione.** Su uno switch di prova l’operatore configura una porta di accesso, la rilegge e ritrova i valori dopo l’aggiornamento della pagina. Per un apparato con sola lettura vede i dati disponibili e il motivo per cui una modifica è indisponibile.

### 2. Migrare la configurazione

- Il percorso guidato è **Esporta → scegli destinazione → confronta → applica → verifica**. Accetta un profilo DHCP JSON del desktop oppure una lettura corrente. Il profilo di switch include modello, versione dello schema, porte, VLAN e impostazioni effettivamente esportabili.
- L’anteprima distingue valori applicabili, identici, incompatibili e in conflitto. Su switch con porte diverse l’operatore assegna le porte sorgente a quelle di destinazione, compresi gli uplink. Eventuali esclusioni restano visibili nel rapporto finale. Gli indirizzi di gestione richiedono validazione per evitare duplicati.
- Prima della scrittura salva lo stato ripristinabile della destinazione. Se una fase fallisce, interrompe le successive, rilegge quanto applicato e offre ripristino per i campi supportati o istruzioni di recupero. La copia DHCP prevede una destinazione isolata o con servizio inattivo durante la preparazione. Il passaggio del servizio sulla LAN è un’operazione esplicita, con verifica di un nuovo lease e procedura di ritorno alla sorgente.
- **Accettazione.** Importare un profilo desktop su un router compatibile e migrare due porte e una VLAN tra switch compatibili. Ripetendo l’anteprima dopo il successo, le differenze applicate risultano risolte. Un conflitto bloccante impedisce la scrittura. Un’interruzione a metà produce un elenco attendibile delle operazioni già eseguite.

### 3. Mappare la rete

- Offrire tabella ricercabile e mappa navigabile per sito e segmento, con router, switch, access point e client. Combinare lease e prenotazioni, client Wi-Fi, dispositivi salvati e osservazioni disponibili per gli host con IP manuale. Per gli switch gestiti acquisire, dove disponibili, vicini LLDP e tabelle di inoltro MAC per porta e VLAN.
- Ogni relazione conserva fonte, istante e grado di certezza. Un’associazione Wi-Fi può identificare l’AP. Un MAC appreso su un uplink indica raggiungibilità attraverso quella porta. Un lease identifica il server che ha assegnato l’indirizzo. La GUI usa «collegamento sconosciuto» quando queste informazioni non bastano a collocare fisicamente il client.
- Rendere visibili copertura e aggiornamento per segmento. Distinguere osservazioni recenti, dispositivi conosciuti ma non osservati e sorgenti irraggiungibili. Conservare lo storico essenziale al cambio IP e permettere l’inserimento manuale degli apparati invisibili alle fonti.
- **Accettazione.** Su un inventario di riferimento con client cablato, Wi-Fi, IP manuale e dispositivo spento, ogni elemento osservabile compare con la propria fonte. Gli elementi già censiti rimangono consultabili quando un AP è offline. Un MAC osservato da più apparati nello stesso segmento conserva le diverse osservazioni senza moltiplicare il client.

### 4. Associare i dispositivi a Home Assistant

- Leggere i registri dispositivi ed entità di HA e mostrare nome, area, integrazione, entità associate e collegamento alla scheda dispositivo. Conservare l’associazione nell’add-on con l’identificativo dell’istanza HA e il suo `device_id`. Il campo `device_id` della mappa desktop identifica un record locale e richiede uno spazio di identificazione separato. [Registro dispositivi di Home Assistant](https://developers.home-assistant.io/docs/device_registry_index/)
- Collegare automaticamente solo una corrispondenza univoca con identificatore stabile, come il MAC di rete esposto da entrambe le fonti. IP e hostname servono a suggerire candidati. Mostrare le prove e permettere di confermare, correggere o rimuovere un collegamento. Gestire più interfacce dello stesso dispositivo e dispositivi HA dietro un bridge.
- **Accettazione.** Con IP cambiato e MAC stabile, la scheda HA rimane associata. Due candidati con lo stesso nome richiedono una scelta. Un dispositivo Zigbee collegato tramite un coordinatore resta distinto dall’host IP del coordinatore. Un collegamento confermato manualmente sopravvive a riavvio e aggiornamento.

### 5. Riservare un indirizzo IPv4 tramite DHCP

- Dalla mappa, dalla scheda dispositivo o da un lease, **Riserva IP** propone MAC dell’interfaccia, IPv4, segmento e server DHCP responsabile. Se ci sono più server plausibili, richiede di risolvere l’ambiguità prima della scrittura. Consentire creazione, modifica e rimozione delle prenotazioni.
- Validare subnet, gateway, indirizzi di rete e broadcast, regole del pool specifiche del server e conflitti con lease, prenotazioni e IP manuali conosciuti. Mostrare la destinazione e rileggere la tabella dopo ogni scrittura. Richieste ripetute per la stessa coppia devono produrre una sola prenotazione.
- Mostrare separatamente **prenotazione salvata** e **indirizzo osservato sul client**. Conservare lo stato «in attesa di rinnovo» finché una lettura del lease o del client conferma il nuovo indirizzo.
- **Accettazione.** Un client visto dal TP-Link riceve la prenotazione sul router DHCP selezionato. La GUI verifica la regola e rileva il nuovo IP dopo il rinnovo. Un indirizzo già assegnato a un altro MAC genera un conflitto prima del salvataggio.

## Architettura e requisiti operativi

**Distribuzione.** Add-on personalizzato per Home Assistant OS con Supervisor, installabile da repository. Interfaccia web in italiano accessibile tramite Ingress, utilizzabile anche da telefono. Accesso alle operazioni di amministrazione verificato lato server. Il backend accede alle API di Core tramite il proxy del Supervisor e verifica nella fase iniziale i permessi necessari alla lettura dei registri. [Ingress](https://contributors.home-assistant.io/apps/guides/ingress/) · [Comunicazione con Home Assistant](https://developers.home-assistant.io/docs/apps/communication/)

**Raccolta e persistenza.** Servizio Python con driver indipendenti dalla GUI. Ogni driver dichiara le operazioni leggibili, scrivibili ed esportabili. Proposta di archiviazione: SQLite nella directory persistente dell’add-on per apparati, interfacce, osservazioni, associazioni HA e operazioni. Aggiornamenti manuali e periodici con timeout per apparato. Un errore su uno switch deve lasciare consultabili gli altri e indicare l’età dei dati in cache.

**Scritture.** Serializzare le modifiche per apparato e ricontrollare lo stato prima dell’applicazione. Dopo un timeout verificare l’effetto prima di ripetere la richiesta. Conservare un registro con utente, destinazione, differenze ed esito. Le credenziali rimangono sul backend e sono escluse da log, profili esportati e diagnostica. Verificare i certificati per HTTPS e rendere esplicite le eccezioni per singolo apparato legacy.

**Collaudo.** Riutilizzare i test dei parser, dei profili e della mappa con risposte anonimizzate. Aggiungere prove su container Linux e su apparati di laboratorio per ciascuna capacità dichiarata. Verificare riavvio, aggiornamento, recupero dei dati persistenti, scadenza della sessione e indisponibilità temporanea di Home Assistant.

## Roadmap

| Fase | Consegna utilizzabile | Condizione per proseguire |
| --- | --- | --- |
| 0 · Compatibilità dell’impianto | Elenco di modelli, firmware, segmenti, server DHCP responsabili e switch candidato per porte/VLAN. Verifica sulla versione HA di destinazione di Ingress e lettura registri. | Identificati un router scrivibile, una fonte Wi-Fi e uno switch gestito con accesso documentato o già verificato. Inventario di riferimento pronto per il collaudo. |
| 1 · Add-on in sola lettura | Container installabile, profili apparati, driver Python separati da Qt, schede router/AP, lease e inventario aggregato. | Dalla UI HA si leggono due apparati diversi. Dopo un riavvio ricompaiono profili e ultimo stato. |
| 2 · Prenotazioni DHCP | Primo flusso completo dalla scheda client alla prenotazione, con modifica, cancellazione e verifica del lease. | Superati i casi di rinnovo, conflitto, server ambiguo e ripetizione della stessa richiesta. Primo rilascio operativo per il DHCP. |
| 3 · Mappa e associazione HA | Vista topologica, fonti per segmento, associazioni automatiche e manuali, collegamento alla scheda HA. | Superati i casi di IP cambiato, client su uplink, apparato irraggiungibile e corrispondenza ambigua. |
| 4 · Gestione switch | Driver del primo switch gestito, vista porte e VLAN, modifica con anteprima e verifica. Il driver arricchisce anche la mappa con i dati disponibili. | Modifica e ripristino di una porta di laboratorio. La matrice pubblicata indica le operazioni provate per firmware. |
| 5 · Migrazione e rilascio | Import dei profili DHCP desktop, migrazione switch con mappatura porte, differenze, copia di sicurezza e rapporto. Pacchetto riproducibile e istruzioni di recupero. | Collaudo su una seconda destinazione compatibile, prova di errore intermedio e verifica dei servizi dopo il trasferimento. Prima versione completa. |

La scelta da chiudere in fase 0 è **quale switch gestito supportare per primo**. Modello, firmware e disponibilità di un secondo apparato compatibile determinano l’impegno per porte, VLAN e migrazione. Il lavoro su inventario, interfaccia e prenotazioni può cominciare con i tre driver già presenti.
