# Router protocol notes (DN8245X6-8X, TIM firmware)

This document captures what was reverse-engineered from the router's web UI
to drive it programmatically. All findings come from inspecting the HTML/JS
served by the device itself plus HAR captures of real login + edit sessions.

> **Scope**: TIM-branded DN8245X6-8X, web UI on `http://192.168.1.2`,
> `CfgMode = 'TIM'`. Other vendor flavours of the same hardware (and other
> Huawei ONTs) probably differ in details.

## 1. Authentication

The login UI has two code paths in the bundled JS:

1. `Submit()` — base64-of-plaintext password + a one-shot token.
2. `loginWithSha256()` — PBKDF2 + SHA-256 challenge/response, gated by
   `useChallengeCode == '1'`.

On the captured firmware `useChallengeCode == '0'`, so the **base64 path** is
the one that actually runs, and that's what the client implements.

### 1.1 Wire flow

```
GET  /                                  -> 200, login page HTML
POST /asp/GetRandCount.asp              -> 200, body = "<BOM>HEX64"
POST /login.cgi                          -> 200
     UserName  = admin
     PassWord  = base64(plaintext_password)
     Language  = italian
     x.X_HW_Token = <hex64 from GetRandCount>
     Cookie: body:Language:italian:id=-1
GET  /html/bbsp/dhcpservercfg/dhcp2.asp -> 200 if authenticated (uses
                                            SessionID_R3 cookie)
```

Key details:

- The response body of `GetRandCount.asp` starts with a UTF-8 BOM
  (`﻿`) followed by a 64-character lowercase hex string. **The BOM
  must be stripped** before treating the body as a token.
- The token is **single-use** for the login. Every subsequent page that
  mutates state has its own token embedded as
  `<input name="onttoken" id="onttoken" value="…">` and must be read
  fresh every time.
- The login also sets a non-HTTP cookie via JS:
  `document.cookie = "Cookie=body:Language:italian:id=-1;path=/"`.
  The client reproduces this with `session.cookies.set(...)`.
- Required headers for the ajax calls (otherwise the router answers 403):
  `Referer: http://<host>/`, `X-Requested-With: XMLHttpRequest`,
  `Origin: http://<host>`.
- Session cookie is `SessionID_R3` and is set automatically by the router.
  `requests.Session()` propagates it.

### 1.2 SHA-256 path (unused on this firmware, kept for reference)

```javascript
// from loginWithSha256()
POST /asp/GetRandInfo.asp?&1=1  (body: Username=<u>)
// returns a JS function literal that, evaluated, yields
//   [token_hex, salt_hex, iterations_str]

pwdPbkf2  = CryptoJS.PBKDF2(pw, salt,
                            {keySize: 8, hasher: SHA256, iterations});
pwdSha256 = CryptoJS.SHA256(pwdPbkf2.toString() /* = hex */);
pwdBase64 = CryptoJS.enc.Base64.stringify(
              CryptoJS.enc.Utf8.parse(pwdSha256));
```

In Python:

```python
pb = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), iters, 32)
sha = hashlib.sha256(pb.hex().encode("ascii")).hexdigest()
pwd_b64 = base64.b64encode(sha.encode("utf-8")).decode("ascii")
```

On firmwares where this path is the active one, `/asp/GetRandInfo.asp`
also returns the `X_HW_Token` in `infos[0]`.

## 2. Token rotation

After login, every POST that mutates state requires `x.X_HW_Token`. The
token is **per-page, single-use**:

1. `GET` the page that hosts the form (e.g. `dhcp2.asp`,
   `dhcpstatic.asp`).
2. Scrape the value of the hidden `<input id="onttoken">`.
3. Submit the POST with that value in `x.X_HW_Token`.

The client centralises this in `get_dhcp_config()` and
`get_static_reservations()`, which always return the freshly-read token
alongside the parsed data.

## 3. DHCP server configuration

### 3.1 Read

```
GET /html/bbsp/dhcpservercfg/dhcp2.asp
```

The relevant data is embedded as a JS constructor call:

```javascript
function dhcpmainst(domain, enable, startip, endip, leasetime,
                    l2relayenable,
                    HGWstartip, HGWendip, STBstartip, STBendip,
                    Camerastartip, Cameraendip,
                    Computerstartip, Computerendip,
                    Phonestartip, Phoneendip,
                    MainDNS, X_HW_Option125Enable, DNSServers,
                    OptionEnable, DomainName) { ... }

MainDhcpRange = new Array(new dhcpmainst(
    "InternetGatewayDevice.LANDevice.1.LANHostConfigManagement",
    "1", "192\x2e168\x2e1\x2e5", "192\x2e168\x2e1\x2e200",
    "86400", "1",
    "","","","","","","","","","",
    "", "1", "", "0", "homenet\x2etelecomitalia\x2eit"
), null);
```

Notes:

- String values are encoded with `\xNN` JS hex escapes for any
  non-alphanumeric byte (most notably `\x2e` for `.` and `\x3a` for `:`).
  The parser undoes that.
- The LAN gateway IP/mask is in a separate constructor on the same page:

  ```javascript
  function stipaddr(domain, enable, ipaddr, subnetmask) { ... }
  LanIpInfos = new Array(new stipaddr(
      "InternetGatewayDevice.LANDevice.1.LANHostConfigManagement.IPInterface.1",
      "1", "192\x2e168\x2e1\x2e2", "255\x2e255\x2e255\x2e0"
  ), ...);
  ```

### 3.2 Write

```
POST /html/bbsp/dhcpservercfg/set.cgi
     ?&z=InternetGatewayDevice.LANDevice.1.LANHostConfigManagement
     &RequestFile=html/bbsp/dhcpservercfg/dhcp2.asp

z.DHCPServerEnable        = 0 | 1
z.X_HW_DHCPL2RelayEnable  = 0 | 1
z.MinAddress              = 192.168.1.5
z.MaxAddress              = 192.168.1.200
z.DHCPLeaseTime           = 172800
z.DomainName              = homenet.telecomitalia.it
x.X_HW_Token              = <token from latest dhcp2.asp>
```

`Referer` must be `http://<host>/html/bbsp/dhcpservercfg/dhcp2.asp`.

## 4. Active DHCP leases

```
POST /html/bbsp/common/GetLanUserDhcpInfo.asp
```

Body is empty. Required headers: `Referer`, `X-Requested-With`.

Response is a JS IIFE returning an array of `DHCPInfo` objects:

```javascript
function DHCPInfo(domain, name, ip, mac, remaintime, devtype,
                  interfacetype, AddressSource, ConnectedTime) { ... }

var UserDhcpinfo = new Array(
    new DHCPInfo(
        "InternetGatewayDevice.LANDevice.1.Hosts.Host.1",
        "homeassistant",
        "192\x2e168\x2e1\x2e9", "00\x3a23\x3a24\x3a5d\x3ab1\x3aa6",
        "83754", "", "Ethernet", "DHCP", "2646"
    ),
    ...
);
```

`AddressSource` values seen: `DHCP`, `Static`. The page-level JS also
masks `ip`/`devtype` to `"--"` for bridge-mode hosts; the client does not
replicate that and surfaces the real values.

## 5. Static DHCP reservations

### 5.1 Read

```
GET /html/bbsp/dhcpstatic/dhcpstatic.asp
```

Reservations as:

```javascript
function stDhcp(domain, Enable, ipAddress, macAddress) { ... }
Dhcp = new Array(
    new stDhcp(
        "InternetGatewayDevice.LANDevice.1.LANHostConfigManagement.DHCPStaticAddress.1",
        "1", "192\x2e168\x2e1\x2e21", "4C\x3aEB\x3aD6\x3aE1\x3a9D\x3aFD"
    ),
    ...
);
```

The full `domain` of each row is also the value of its delete checkbox,
which is how the form addresses individual rows on delete.

### 5.2 Add

```
POST /html/bbsp/dhcpstatic/add.cgi
     ?x=InternetGatewayDevice.LANDevice.1.LANHostConfigManagement.DHCPStaticAddress
     &RequestFile=html/bbsp/dhcpstatic/dhcpstatic.asp

x.Yiaddr       = 192.168.1.123
x.Chaddr       = AA:BB:CC:DD:EE:FF
x.Enable       = 1
x.X_HW_Token   = <token>
```

### 5.3 Modify

```
POST /html/bbsp/dhcpstatic/set.cgi
     ?x=<full domain of the existing row, including the .N suffix>
     &RequestFile=html/bbsp/dhcpstatic/dhcpstatic.asp

x.Yiaddr       = ...
x.Chaddr       = ...
x.X_HW_Token   = <token>
```

### 5.4 Delete

```
POST /html/bbsp/dhcpstatic/del.cgi
     ?x=InternetGatewayDevice.LANDevice.1.LANHostConfigManagement.DHCPStaticAddress
     &RequestFile=html/bbsp/dhcpstatic/dhcpstatic.asp

<row1_full_domain> =
<row2_full_domain> =
x.X_HW_Token       = <token>
```

The parameter **names** are the full domains of the rows to delete; the
**values** are empty strings. Order doesn't matter.

## 6. Things we deliberately don't touch

- **DNS servers**: on this firmware they are inherited from the WAN.
  The fields in `dhcpmainst` (`MainDNS`, `DNSServers`) appear empty and
  the UI shows them read-only. The client follows suit.
- **HDR / Advanced color** and other non-DHCP knobs: out of scope.
- **HDR-style toggles, TR-069, certificate management**: not exposed.
  These are typically locked or controlled by TIM via ACS.

## 7. Capturing your own firmware variant

If your DN8245X6 behaves differently:

1. Open the web UI in a browser, hit `F12`, switch to the Network tab,
   tick "Preserve log".
2. Log in, do exactly the action you want to support (e.g. add a static
   reservation, change the DHCP range).
3. Right-click the request list → **Save all as HAR with content**.
4. Inspect the relevant entries (request URL, body, response). Then
   either patch the constants in `client.py` or extend the parser in
   `parser.py`.

The HAR file may contain auth tokens, MACs, hostnames and local IPs —
keep it out of git. `.gitignore` already excludes `*.har`.
