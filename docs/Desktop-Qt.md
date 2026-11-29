# Network Manager

La **webapp 0.3 per Home Assistant e Windows** riutilizza i driver del desktop e salva in
SQLite topologia, client, osservazioni, associazioni Home Assistant e snapshot delle configurazioni.
Per installazione, compatibilità, migrazione e pacchetti consultare la
[guida della webapp](../DOCS.md). I [requisiti e la roadmap](home-assistant-requisiti-roadmap.md)
descrivono anche le funzionalità in sviluppo.

A small Windows desktop application to inspect and manage the network
configuration of TIM routers without going through the captive web UI, plus
the saved PC-side network device list used by XTray.

It talks to the router via its plain HTTP web UI, replicating the same calls
the browser makes (login, DHCP read/write, leases listing, static
reservations CRUD). No telnet, no SSH, no SDK - just `requests` and a
PySide6 GUI.

> **Supported backends**:
> - Huawei DN8245X6-8X with TIM firmware, factory web UI at `http://192.168.1.2`
> - Technicolor AGMY2020 / AGTHF-style TIM firmware, default web UI at `http://192.168.1.1`
> - TP-Link TL-WA850RE range extender, web UI at `http://192.168.1.5`

## Features

- **Login** with the router's native challenge flow: Huawei token/base64 or
  Technicolor SRP-6.
- **DHCP server**: read and modify the IP pool (start/end), lease time,
  domain name, and the Huawei L2-relay flag when the firmware exposes it.
  Diff dialog before every apply.
- **Active leases**: live list of devices that have a DHCP lease, with
  hostname / IP / MAC / lease remaining / source. Sortable columns.
- **Static reservations**: full CRUD on MAC -> IP mappings. Add, modify,
  delete (with multi-selection), or promote an active lease to a
  reservation in one click.
- **DHCP migration**: back up DHCP config/static reservations from one router,
  copy them to a second router, then disable DHCP on the original router only
  after the target is ready.
- **Sortable tables**: every column is sortable, IPs are sorted numerically
  (192.168.1.10 after 192.168.1.2, not before).
- **Device PC tab**: save named IPv4 devices with optional MAC, URL, and icon;
  ping/open them from the app or XTray, and create devices from a local scan.
- **Saved credentials**: optionally store the password in Windows
  Credential Manager via `keyring`. Disabled by default.
- **Debug-friendly**: `--debug` flag for verbose logging; on parsing
  failures the raw HTML is dumped to disk for inspection.

## Requirements

- Windows 10 / 11
- Python 3.10+
- Network access to the router (default `http://192.168.1.1`)
- The router's admin credentials

## Installation

```powershell
git clone https://github.com/Phos69/NetworkManager.git
cd NetworkManager
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

After install you have a `network-manager` command:

```powershell
network-manager           # normal mode
network-manager --debug   # verbose logging on stderr
network-manager-cli --help # scripted Technicolor requests from PowerShell
```

If you don't want a console entry point, run the launcher directly:

```powershell
python run.py [--debug]
python run_cli.py --help
```

## Usage

1. Start the app.
2. In the **Connessione** group choose the switch/router model, then enter IP,
   username (usually `admin`), and password. Tick **Ricorda password** if you
   want it stored in Windows Credential Manager for next time.
3. Use the top-level **Switch Manager** tab for DHCP operations, or **Device PC**
   for local device shortcuts. Switch Manager contains presets for `192.168.1.1`,
   the old switch/router at `192.168.1.2`, the new Technicolor at `192.168.1.4`,
   and the TP-Link extender at `192.168.1.5`.
4. In a switch tab, click **Connetti**. On success the DHCP sub-tabs become active:

### Configurazione DHCP

Shows the LAN gateway/mask (read-only) and the editable DHCP server
parameters: pool range, lease time (with preset shortcuts), and domain when
the firmware exposes it. The Huawei backend also shows the L2-relay toggle.
DNS servers are shown read-only because on the TIM firmwares they are usually
inherited from the WAN.

**Applica modifiche** runs a diff against the values just read and asks
for explicit confirmation before any write. A bad pool can leave the LAN
unable to get addresses, so this confirmation is intentional.

### Lease attivi

Live list of DHCP leases. Columns: hostname, IP, MAC, lease remaining
(seconds), source. Click a column header to sort; IPs sort numerically.
Select a row and click **Riserva IP per host selezionato** to jump
straight to the "add static reservation" dialog pre-filled with that
host's MAC and IP.

### Prenotazioni statiche

CRUD on the MAC -> IP static reservations. On Technicolor firmware this uses
the same dynamic modal table protocol as the browser; if a specific admin role
or firmware hides write controls, the app reports that instead of guessing.

- **Aggiungi**: opens a small dialog asking for MAC (`AA:BB:CC:DD:EE:FF`)
  and IPv4. Both are validated before submit.
- **Modifica**: edit the MAC / IP of the selected row (also via
  double-click).
- **Elimina**: multi-selection supported. A summary dialog lists all
  rows that will be deleted before confirmation.
- **Aggiorna**: re-fetch the list from the router.

### Profilo DHCP

Use this tab to move DHCP settings through an editable file:

1. Enter only the router credentials needed for the current step.
2. Click **Carica config dal router** to read DHCP range, gateway/subnet, lease
   time, domain and static reservations from the source router.
3. Edit gateway, subnet mask, DHCP range and lease duration in the profile
   fields. Static reservations remain available in the JSON editor.
4. Click **Salva profilo** to write the JSON file, or **Carica profilo** to
   reopen a saved one.
5. Enter the destination credentials and click **Scarica config sul router**.

There is no automatic source-to-destination migration button anymore. Download
never disables DHCP on the source router; it only writes to the destination
specified for that operation.

### Device PC

Stores named IPv4 devices in `%APPDATA%\Network_Manager\network_devices.json`.
If the old DisplayManager file exists at
`%APPDATA%\DisplayManager\network_devices.json`, it is copied once when the new
file does not exist. The tab can list, save, delete, ping, open, and scan
devices. A selected DHCP lease can also be saved into this tab.

### CLI Technicolor

The `network-manager-cli` command reuses the same SRP login and request
helpers as the GUI, but exposes repeatable terminal operations for the
Technicolor firmware:

```powershell
$env:NETWORK_MANAGER_PASSWORD = "<router password>"
network-manager-cli --host 192.168.1.4 login
network-manager-cli --host 192.168.1.4 dhcp-config
network-manager-cli --host 192.168.1.4 leases
network-manager-cli --host 192.168.1.4 reservations

# Direct broadband switch discovered during the DGA4331 analysis.
network-manager-cli --host 192.168.1.4 broadband ethernet --dry-run
network-manager-cli --host 192.168.1.4 broadband ethernet --yes

# Direct DHCP write: no ethernet-modal scraping, all values are supplied here.
network-manager-cli --host 192.168.1.4 dhcp-direct disable `
  --gateway-ip 192.168.1.4 --start-ip 192.168.1.20 --end-ip 192.168.1.200 --yes
network-manager-cli --host 192.168.1.4 dhcp-direct enable `
  --gateway-ip 192.168.1.4 --start-ip 192.168.1.20 --end-ip 192.168.1.200 --yes

# Reboot schedule endpoint observed in the HAR.
network-manager-cli --host 192.168.1.4 reboot schedule --dry-run
network-manager-cli --host 192.168.1.4 reboot schedule --yes

# Advanced: authenticated raw GET/POST against known .lp endpoints.
network-manager-cli --host 192.168.1.4 get /gateway.lp --output headers
network-manager-cli --host 192.168.1.4 post /modals/broadband-modal.lp `
  -d action=SAVE -d iface_enabled=1 -d wan_ifname=eth4 -d wan_proto=dhcp -d sensetype=ETH
```

`dhcp-direct`, `broadband`, and `reboot schedule` are direct protocol calls:
they only use SRP login plus the CSRF token from `gateway.lp`. Commands that
need to preserve or display unknown current values, such as `dhcp-config`,
still parse the router pages because this locked firmware does not expose a
known shell, SSH, or JSON config API before rooting.

The CLI defaults to `https://192.168.1.4` and disables TLS verification because
TIM Technicolor gateways usually use a local/self-signed certificate. Pass
`--scheme http` for older LAN-only firmware or `--verify-tls` if you installed
a trusted certificate.

## Data locations

| What                | Path                                        |
| ------------------- | ------------------------------------------- |
| Settings (host/user)| `%APPDATA%\Network_Manager\settings.json`   |
| Saved devices       | `%APPDATA%\Network_Manager\network_devices.json` |
| Saved password      | Windows Credential Manager (service: `Network_Manager`) |
| DHCP backups        | `%APPDATA%\Network_Manager\dhcp_backups\` |
| DHCP profiles       | `%APPDATA%\Network_Manager\dhcp_profiles\` |
| Debug HTML dumps    | `%LOCALAPPDATA%\Network_Manager\debug\`     |

## Architecture

```
run.py                       # launcher (sets sys.path + logging)
src/network_manager/
  __init__.py                # package metadata
  cli.py                     # terminal entry point for scripted requests
  gui.py                     # PySide6 MainWindow + worker thread
  client.py                  # backward-compatible Huawei shim
  clients/
    __init__.py              # RouterClientBase + common errors
    registry.py              # backend selection
    huawei_dn8245x6.py       # Huawei HTTP/auth/DHCP implementation
    technicolor_agmy2020.py  # Technicolor SRP/modal implementation
    tplink_tl_wa850re.py     # TP-Link TL-WA850RE text/TDDP-like implementation
  parser.py                  # Huawei HTML/JS scrapers
  parser_agmy2020.py         # Technicolor .lp modal/table parsers
  migration.py               # DHCP backup + source-to-target migration workflow
  models.py                  # DhcpConfig, DhcpLease, StaticReservation, LanGateway
  app_config.py              # AppSettings + keyring wrapper
docs/
  protocol.md                # reverse-engineered router protocol notes
```

Strict layering:

- `gui.py` only talks to `RouterClientBase` and uses `models.py` types.
- each client only talks to `requests` and its parser module.
- parsers are pure: input HTML/JS, output dataclasses.
- HTTP I/O runs on a `QThread` worker so the GUI never blocks.

## How the router talks

Documented in detail in [docs/protocol.md](protocol.md) for Huawei and
[docs/protocol_agmy2020.md](protocol_agmy2020.md) for Technicolor.
High-level summary:

- Login: `POST /asp/GetRandCount.asp` returns a hex token. The token plus
  `base64(password)` are submitted to `POST /login.cgi` together with a
  `Cookie=body:Language:italian:id=-1` cookie. The session cookie
  `SessionID_R3` is then used for everything else.
- Each subsequent **POST** that mutates state (DHCP config, static
  reservations, …) needs a one-shot token (`x.X_HW_Token`) read from the
  hidden `<input name="onttoken">` of the corresponding page.
- Values are typically embedded in the page as JavaScript constructor
  calls like
  `new dhcpmainst("...","1","192\x2e168\x2e1\x2e5", ...)` and need
  `\xNN` hex-escape decoding.
- Technicolor login is SRP-6 through `POST /authenticate`. After login, DHCP
  and reservation operations are driven through `.lp` modals with `CSRFtoken`
  and generic table actions such as `TABLE-ADD`, `TABLE-MODIFY`, and
  `TABLE-DELETE`.
- TP-Link TL-WA850RE login is the local-password challenge from its bundled
  `$.su.encrypt` JavaScript. Authenticated reads/writes use text POSTs to
  `/?code=...&asyn=0&id=...` with blocks such as LAN `4|1,0,0`, DHCP
  `8|1,0,0`, and connected clients `13|1,0,0`. The captured firmware exposes
  DHCP mode/range/lease and live clients, but not static DHCP reservations.

## Troubleshooting

- **Login fallito: GetRandCount restituisce non-token** — check the debug
  dump under `%LOCALAPPDATA%\Network_Manager\debug\`. Most often the
  firmware variant differs and the token is delivered differently.
- **403 on a POST** — the router checks `Referer` and
  `X-Requested-With`. Both are sent by the client; if your firmware
  needs other headers, see the JS source of the corresponding page.
- **Empty lease list** — open the dump of `GetLanUserDhcpInfo.asp` and
  check whether the constructor is still `DHCPInfo(...)`. Some firmwares
  rename it.

## Safety / disclaimer

This is a third-party tool that drives the router's web UI. It does
**not** use any official Huawei API. A wrong DHCP configuration can leave
the LAN unable to get addresses; the GUI shows an explicit diff before
applying, but you should know what you're changing.

The HAR captures used to reverse-engineer the protocol can contain
sensitive data (local IPs, MACs, hostnames, auth tokens). They are
excluded by `.gitignore` (`*.har`) — keep it that way.

## License

[MIT](../LICENSE).
