# Router protocol notes — Technicolor AGMY2020 (TIM firmware)

Fase 0: ricognizione non autenticata effettuata il 2026-05-12 contro
`http://192.168.1.1`. Questo documento raccoglie quanto determinato senza
credenziali; la parte autenticata (DHCP, lease, riservazioni) richiede una
seconda passata con login valido.

## 0. Identità del dispositivo

| Campo | Valore |
|---|---|
| Modello | Technicolor AGMY2020 |
| Brand UI | "Technicolor 2026" |
| Firmware string | `19.4.1051-4661210-20260206113514-cf49b74e8c88c918fead0a0f9ad052f3283f4ee7` |
| Web server | `nginx` |
| Indirizzo LAN | `192.168.1.1` |
| Username default | `admin` (precompilato nel form) |
| Password default | "access code" stampata sotto il gateway |

Header di risposta significativi alla GET `/`:

```
Set-Cookie: sessionID=<64-hex>; Path=/; HttpOnly; SameSite=Strict
Content-Security-Policy: default-src 'self'; script-src 'self' 'unsafe-eval' 'unsafe-inline'; ...
X-Frame-Options: sameorigin
X-Content-Type-Options: nosniff
X-Xss-Protection: 1; mode=block
```

Nel `<head>` della pagina di login:

```html
<meta name="CSRFtoken" content="<64-hex>">
```

Il CSRF token va **letto a ogni GET** e rispedito in ogni POST.

## 1. Autenticazione — SRP-6a

Il bundle JS include `srp-min.js` e la pagina di login chiama:

```js
srp.identify("/authenticate", username, password);
```

### 1.1 Parametri SRP

Estratti da `srp-min.js`:

| Param | Valore |
|---|---|
| Hash | SHA-256 |
| `N` | Gruppo standard 2048-bit RFC 5054 (`ac6bdb41…e4aff73`) |
| `g` | `2` |
| `k` | `05b9e8ef059c6b32ea59fc1d322d37f04aa30bae5aa9003b8321e21ddb04e300` (precalcolato, = SHA-256(N \|\| pad(g))) |
| Padding | A sinistra con zeri a 256 byte prima del concat per i digest |
| Storage verifier | `sha512crypt(password, salt16)` (lato server-side setup; **non** serve al client per login) |
| Random | `SecureRandom` JS, 256 bit |

### 1.2 Flow di rete

```
GET  /                              -> 200, login page HTML, Set-Cookie sessionID
                                        Meta CSRFtoken nel <head>

POST /authenticate                  -> 200, JSON { s: <salt-hex>, B: <B-hex>, ... }
     CSRFtoken = <da meta>
     I         = <username>
     A         = <client public hex>

POST /authenticate                  -> 200, JSON { M: <M2-hex> } (o errore)
     CSRFtoken = <ri-letto>         (probabilmente ruotato; va riletto via GET login.lp)
     M         = <M1 hex calcolato dal client>

GET  /login.lp?action=lastaccess    -> 200 (log last-access, opzionale)
```

Il client JS, su 403 nella seconda POST, fa `$.get("login.lp")`, ri-estrae
`meta[name=CSRFtoken]`, aggiorna l'attributo del DOM e ritenta. **Quindi il
CSRF token cambia per ogni richiesta** e va sempre riletto.

### 1.3 Errori di login

Risposta con campi `waitTime` e `wrongCount` (lockout temporaneo dopo N
tentativi falliti). Il client mostra `#loginfailure` modal con countdown.

### 1.4 Username legacy / migrazione salt

Il codice supporta `legacySalts` / `userNames` (variabili JS globali svuotate
sulla nostra istanza): se l'utente è in lista legacy, la password viene
pre-hashata con `SHA-1(legacySalt || hex(password))` prima di entrare in SRP.
Sul firmware corrente questi array sono **vuoti**, quindi il path normale è
SRP nudo.

## 2. CSRF

- Letto come `<meta name="CSRFtoken" content="...">` ad ogni GET HTML.
- Inviato come campo `CSRFtoken` in ogni `application/x-www-form-urlencoded`
  o JSON POST.
- Ruota a ogni richiesta. Le ajax che vanno in 403 vanno ritentate dopo aver
  riletto il token.

## 3. Sessione

- Cookie `sessionID` (HttpOnly, SameSite=Strict) impostato dalla prima GET.
- `requests.Session()` lo propagherà automaticamente.
- Post-login il server fa session-upgrade sullo stesso cookie (non viene
  emesso un nuovo cookie nel flow osservato lato JS).

## 4. Endpoint pre-auth osservati

| Path | Status | Note |
|---|---|---|
| `/` | 200 | Login page |
| `/login.lp` | 200 | Alias della login page |
| `/gateway.lp` | 200 | Alias della login page quando non autenticato (5518 byte identici a `/`) |
| `/authenticate` | (richiede POST con SRP) | Endpoint autenticazione |
| `/dhcp.lp`, `/lan.lp`, `/wifi.lp`, `/system.lp`, `/internet.lp`, `/connecteddevices.lp`, `/devices.lp`, `/network.lp`, `/admin.lp`, `/api/`, `/api/v1/`, `/cgi-bin/`, `/cgi/json-req`, `/cgi/getreq`, `/cgi/setreq` | **404** | Endpoint Technicolor "standard" NON presenti su questo firmware TIM |

## 5. Da determinare — richiede sessione autenticata

> **TODO Fase 0.b**: dopo login, raccogliere via DevTools HAR (con
> "Preserve log") i seguenti scenari e annotare per ognuno: URL, metodo,
> payload, response content-type, struttura del corpo (JSON path o regex
> JS).

- [ ] Lettura pagina DHCP server (range, lease time, enable, gateway/subnet)
- [ ] Modifica DHCP server (start/end IP, lease time, enable)
- [ ] Lettura lease attivi (hostname, IP, MAC, scadenza, sorgente)
- [ ] Lettura riservazioni statiche (MAC → IP)
- [ ] Aggiunta riservazione statica
- [ ] Modifica riservazione statica
- [ ] Eliminazione riservazione statica
- [ ] Verifica se DHCP L2 Relay è esposto (presente nell'UI Huawei,
      probabilmente assente qui)
- [ ] Verifica se "Domain name DHCP" è configurabile
- [ ] Verifica se DNS server sono read-only o modificabili

## 6. Broadband switch AGTHF / DGA4331

Da `analisi switch.md` sul TIM HUB+ DGA4331 AGTHF_1.1.1: dopo login SRP
il firmware accetta un POST diretto alla modale broadband. Questa chiamata
evita di pilotare la pagina via browser e basta per passare la porta LAN 4 a
WAN Ethernet:

```
GET  /gateway.lp                    -> meta CSRFtoken aggiornato
POST /modals/broadband-modal.lp
     CSRFtoken     = <token da gateway.lp>
     action        = SAVE
     iface_enabled = 1
     wan_ifname    = eth4
     wan_proto     = dhcp
     sensetype     = ETH
```

Preset implementati nella CLI:

| Mode | sensetype | wan_ifname | wan_proto |
|---|---|---|---|
| `ethernet` | `ETH` | `eth4` | `dhcp` |
| `vdsl` | `VDSL2` | `ptm0` | `pppoe` |

`ptm0` e `pppoe` sono i default conservativi per VDSL, ma la CLI permette
override espliciti con `--wan-ifname` e `--wan-proto`.

## 7. Direct DHCP write

Se non serve preservare valori sconosciuti letti dalla UI, il DHCP puo' essere
pilotato in modo dichiarativo con un POST diretto alla modale LAN. La CLI
`dhcp-direct` costruisce questo payload da argomenti espliciti e non scarica
`/modals/ethernet-modal.lp`:

```
GET  /gateway.lp                    -> meta CSRFtoken aggiornato
POST /modals/ethernet-modal.lp
     CSRFtoken           = <token da gateway.lp>
     action              = SAVE
     dhcpv4State         = server | disabled
     ipChanged           =
     dhcpv6State         = server
     localdevIP          = 192.168.1.4
     localdevmask        = 255.255.255.0
     dhcpStartAddresslan = 192.168.1.20
     dhcpEndAddresslan   = 192.168.1.200
     leaseTimelan        = 86400s
     dnsServer           = 192.168.1.4
```

Per preservare automaticamente valori correnti non specificati serve ancora
leggere la modale HTML, perche' su questo firmware bloccato non e' emersa una
API JSON/config strutturata equivalente.

## 8. Reboot schedule

HAR `192.168.1.4.har`, entry `#19`:

```
GET /gateway.lp?action=scheduleReboot
```

Risposta JSON osservata:

```json
{
  "systemTime": "2025-06-01T03:36:18Z",
  "rebootTime": "0001-01-01T23:58:00Z",
  "alertMsg": "Gateway is going to reboot within 2 minutes, Save your changes",
  "popupHeader": "Reboot Schedule"
}
```

La CLI espone questa chiamata come `reboot schedule`.

## 9. Note operative

- Tutto il traffico è HTTP non cifrato sulla LAN.
- Gli HAR conterranno il salt del verifier SRP del proprio account: tenerli
  fuori dal repo (`.gitignore` già esclude `*.har`).
- Il firmware è datato `2026-02-06`; assumere che le pagine post-login siano
  caricate tramite hash-routing (`#dhcp`, `#wifi` ecc.) con AJAX su endpoint
  dinamici letti dal payload della pagina principale post-auth.

## 10. Implicazioni implementative (anteprima Fase 2)

- Libreria SRP: usare `srp` (PyPI, `pip install srp`) con
  `SRPHashes.SHA256` e gruppo `RFC5054 2048-bit` (preset
  `srp.SHA256` + `srp.NG_2048`). Verificare in test che gli `A`/`M1`
  generati combacino con quanto fa `srp-min.js` su una sessione registrata.
- Headers da impostare sempre: `Referer: http://192.168.1.1/`,
  `X-Requested-With: XMLHttpRequest` (per coerenza con l'UI).
- Content-type POST: `application/x-www-form-urlencoded` (lo conferma
  `$.post()` di jQuery senza override).
- Refresh CSRF: helper `_refresh_csrf()` che fa GET `/login.lp`, estrae il
  meta tag, lo memorizza, prima di ogni operazione mutante.
