# Funzionalità e compatibilità

## Inventario funzionale

| Area | Funzioni |
| --- | --- |
| Apparati | Profili Gateway, Switch e Server. Driver, credenziali, test di accesso, importazione desktop, link di amministrazione. Topologia con apparato a monte, cablaggio o Wi-Fi, porte manuali o dedotte, conteggio client e indicatori di raggiungibilità, WAN e SSID. |
| Client | Associazione automatica da lease, tabelle MAC, extender e Home Assistant. Tag e icone per MAC, categoria singola o in blocco, ordinamento e filtri. Collegamento manuale con tipo cablato o Wi-Fi, associazione manuale a Home Assistant e rimozione delle voci senza riferimenti attivi. |
| Home Assistant | Host locale nell’inventario, sincronizzazione dei registri, associazione per MAC o IP con controllo delle ambiguità, SSID e BSSID, proprietari dei telefoni, correlazione con Sky Q, Tuya Local e Music Assistant. Music Assistant arricchisce i client esistenti. |
| Configurazione apparati | Lettura di IP LAN, subnet, gateway, DNS, DHCP e Wi-Fi secondo i dati esposti. Le modifiche supportate passano da anteprima, applicazione e rilettura. Il cambio IP richiede controllo dei conflitti e verifica dell’identità al nuovo indirizzo. Riavvio con conferma sui driver che lo espongono. |
| DHCP | Stato e pool, prenotazioni singole o in blocco, incrocio con IP statici e apparati, backup ed esportazione/importazione dei profili, controllo del rinnovo del lease e verifica dell’IP assegnato. |
| Operazioni e storico | Coda e avanzamento delle letture e delle scritture, ultimo valore valido, esito e data di ogni capacità, storico delle configurazioni, copie prima delle modifiche ed esportazione. |
| Impostazioni | Rotazione ICMP, fasce orarie, frequenza di lettura client, lettura completa a intervallo o a ora giornaliera, frequenza Home Assistant e verifiche del rinnovo. Visualizzazione di ambiente, soglie e funzionalità degli apparati configurati. |

## Matrice dei driver

| Driver | Letture di gestione | Scritture disponibili | Riavvio |
| --- | --- | --- | --- |
| Technicolor AGMY2020 | Parametri LAN e DHCP, client, prenotazioni, Wi-Fi 2,4/5 GHz. Stato Internet quando il ruolo è Gateway. | IP LAN e, nei campi esposti, subnet e DNS. DHCP, prenotazioni, migrazione e Wi-Fi. | Supportato |
| TP-Link TL-WA850RE | Parametri LAN e DHCP, client e Wi-Fi 2,4 GHz. | Impostazioni DHCP. Le prenotazioni si configurano sul server DHCP del segmento. | Assente |
| Netgear EX6120 | Parametri LAN, client, Wi-Fi 2,4/5 GHz. Il driver restituisce DHCP disattivo per questo extender. | Assenti | Supportato quando il pannello espone il comando |
| Huawei DN8245X6 | Parametri LAN e DHCP, client e prenotazioni. | Impostazioni DHCP, prenotazioni e migrazione. | Assente |
| SNMPv3 | Porte, bridge, tabella MAC e interfacce. Può affiancare un driver web su un apparato gestito. | Assenti nella webapp | Assente |
| Home Assistant | Registro dispositivi, entità, aree, diagnosi Wi-Fi e associazioni tramite l’integrazione. | Gestione dalla propria pagina web | Gestito da Home Assistant |
| Server generico | Ping e collegamento di gestione nell’inventario. | Gestione dalla propria pagina web | Assente |

La lettura Wi-Fi indica i campi che il dispositivo restituisce per ogni radio. La schermata **Impostazioni → Funzionalità degli apparati** mostra la capacità prevista dal driver e l’esito registrato, compresi dati datati, errori e campi assenti.

## Copertura delle verifiche

Le letture di inventario, DHCP e Wi-Fi sono state verificate su apparati Technicolor, TP-Link e Netgear. I test automatici usano apparati simulati per controllare anche anteprima, scrittura e rilettura. Per Huawei e SNMPv3 la copertura documentata si basa su fixture.
