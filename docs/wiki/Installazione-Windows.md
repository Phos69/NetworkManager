# Installazione su Windows

1. Aprire le [release di Network Manager](https://github.com/Phos69/NetworkManager/releases/latest) e scaricare il file che termina in **Windows-x64-Setup.exe**. Il pacchetto comprende Python e richiede Windows x64.
2. Per verificare il download, eseguire in PowerShell `Get-FileHash .\NetworkManager-0.4.0-Windows-x64-Setup.exe -Algorithm SHA256` e confrontare il valore con quello in **SHA256SUMS** della stessa release.
3. Avviare l’installer con il proprio account. Aprire **Network Manager Web** dal menu Start. La console avvia il servizio e il browser apre `http://127.0.0.1:8099/`. Per arrestarlo chiudere la console.
4. Facoltativo: per sincronizzare Home Assistant, impostare le variabili utente `NM_HA_URL` e `NM_HA_TOKEN` con URL e token di un utente abilitato a leggere i registri. Per Music Assistant usare analogamente `NM_MA_URL` e `NM_MA_TOKEN`. Riavviare l’app dopo la modifica.

Il database si trova in `%LOCALAPPDATA%\Network_Manager\web`. Le credenziali ricordate sono associate all’account Windows. [Primo avvio](https://github.com/Phos69/NetworkManager/wiki/Primo-avvio).
