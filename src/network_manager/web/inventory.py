"""Versioned SQLite inventory shared by both web runtimes."""

import hashlib
import ipaddress
import json
import os
import re
import socket
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from .dhcp import mac_address
from .extender import correlate_extender_clients
from .topology import (
    Topology,
    WifiAccessPoints,
    current,
    integration_ip_matches,
    mobile_wifi_matches,
    wifi_by_interface,
)

ROLES = {
    "gateway": "Gateway",
    "switch": "Switch",
    "server": "Server",
}
WIFI_ROLES = {"ap", "extender"}
TPLINK = "tplink_tl_wa850re"
NETGEAR = "netgear_ex6120"
HA_SERVER = "homeassistant"
SERVER_DRIVERS = {HA_SERVER, "server"}
ACCESS_POINT_DRIVERS = {TPLINK, NETGEAR}
CATEGORIES = {
    "": "Da classificare",
    "switch": "Switch",
    "tv": "TV",
    "speaker": "Speaker",
    "printer": "Stampante",
    "mobile": "Dispositivo mobile",
    "pc": "Personal computer",
    "smart": "Dispositivo smart",
}
CATEGORY_ICONS = {
    "": "mdi:help-network",
    "switch": "mdi:lan",
    "tv": "mdi:television",
    "speaker": "mdi:speaker",
    "printer": "mdi:printer",
    "mobile": "mdi:cellphone",
    "pc": "mdi:desktop-classic",
    "smart": "mdi:home-automation",
}
CONFIG_SECTIONS = ("dhcp", "reservations", "vlans", "wifi_config")
EXTENDER_MATCH_WINDOW = timedelta(minutes=15)
SMARTPHONE_NAME = re.compile(
    r"^(?:iphone|pixel|redmi|poco|one[ -]?plus|"
    r"(?:samsung[ _-]+)?galaxy(?![ _-]+(?:tab|book|watch|buds|fit)(?![a-z]))|"
    r"(?:motorola[ _-]+)?moto[ _-]+(?:g|e|edge|razr)|"
    r"xiaomi[ _-]+[0-9]+|(?:oppo|vivo|realme)[ _-]+(?:reno|find|neo|gt)[ _-]*[0-9]*)"
    r"(?=$|[0-9\W_])",
    re.IGNORECASE,
)
HA_WIFI_MAX_AGE = timedelta(minutes=15)
CLIENT_MAX_AGE = timedelta(minutes=75)
CONFIG_MAX_AGE = timedelta(hours=25)
CLIENT_READINGS = {"leases", "fdb", "internet"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def network_mac(value):
    value = str(value).strip()
    if re.fullmatch(r"(?:[0-9a-fA-F]{4}\.){2}[0-9a-fA-F]{4}", value):
        value = value.replace(".", "")
    try:
        return mac_address(value).lower()
    except ValueError:
        return ""


def default_role(vendor, have_gateway):
    if vendor in SERVER_DRIVERS:
        return "server"
    return "switch" if have_gateway or vendor == "snmp" or vendor in ACCESS_POINT_DRIVERS else "gateway"


SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    kind TEXT, id TEXT, data TEXT, PRIMARY KEY(kind,id)
);
CREATE TABLE IF NOT EXISTS apparatus (
    id TEXT PRIMARY KEY, profile TEXT NOT NULL, role TEXT NOT NULL,
    source TEXT NOT NULL, changed_at TEXT NOT NULL, retired_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS single_gateway ON apparatus(role)
    WHERE role='gateway' AND retired_at IS NULL;
CREATE TABLE IF NOT EXISTS topology (
    child TEXT PRIMARY KEY, parent TEXT NOT NULL REFERENCES apparatus(id),
    medium TEXT, source TEXT NOT NULL, changed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS local_host (
    id TEXT PRIMARY KEY, mode TEXT NOT NULL, label TEXT NOT NULL,
    address TEXT, observed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY, device TEXT NOT NULL, source TEXT NOT NULL,
    capability TEXT NOT NULL, observed_at TEXT NOT NULL, outcome TEXT NOT NULL,
    detail TEXT NOT NULL, payload TEXT
);
CREATE INDEX IF NOT EXISTS reading_source ON readings(device,capability,id DESC);
CREATE TABLE IF NOT EXISTS reading_heads (
    device TEXT NOT NULL, capability TEXT NOT NULL, latest INTEGER NOT NULL REFERENCES readings(id),
    valid INTEGER REFERENCES readings(id), PRIMARY KEY(device,capability)
);
CREATE TABLE IF NOT EXISTS configuration_history (
    device TEXT NOT NULL REFERENCES apparatus(id), version INTEGER NOT NULL,
    format INTEGER NOT NULL, created_at TEXT NOT NULL, checksum TEXT NOT NULL,
    payload TEXT NOT NULL, PRIMARY KEY(device,version)
);
CREATE TABLE IF NOT EXISTS clients (
    id TEXT PRIMARY KEY, category TEXT NOT NULL DEFAULT '', permanent INTEGER NOT NULL,
    source TEXT NOT NULL, created_at TEXT NOT NULL, changed_at TEXT
);
CREATE TABLE IF NOT EXISTS interfaces (
    mac TEXT PRIMARY KEY, client TEXT NOT NULL REFERENCES clients(id)
);
CREATE TABLE IF NOT EXISTS observations (
    reading INTEGER NOT NULL REFERENCES readings(id), mac TEXT NOT NULL REFERENCES interfaces(mac),
    payload TEXT NOT NULL, PRIMARY KEY(reading,mac,payload)
);
CREATE INDEX IF NOT EXISTS observation_mac ON observations(mac,reading DESC);
CREATE TABLE IF NOT EXISTS observation_heads (
    mac TEXT NOT NULL, device TEXT NOT NULL, capability TEXT NOT NULL,
    reading INTEGER NOT NULL REFERENCES readings(id), PRIMARY KEY(mac,device,capability)
);
CREATE TABLE IF NOT EXISTS ha_associations (
    instance TEXT NOT NULL, client TEXT NOT NULL REFERENCES clients(id),
    target TEXT NOT NULL, source TEXT NOT NULL, changed_at TEXT NOT NULL,
    PRIMARY KEY(instance,client)
);
"""


class Inventory:
    @contextmanager
    def connect(self, write=False):
        with closing(sqlite3.connect(self.db, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with db:
                yield db

    def initialize_inventory(self, ingress):
        with closing(sqlite3.connect(self.db, timeout=15)) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] > 3:
                raise ValueError("Database creato da una versione più recente di Network Manager.")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
        with self.connect(write=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 3:
                raise ValueError("Database creato da una versione più recente di Network Manager.")
            if version == 0:
                self.migrate_inventory(db)
            if version == 1:
                db.execute(
                    "INSERT OR REPLACE INTO reading_heads "
                    "SELECT device,capability,max(id),max(CASE WHEN outcome='ok' THEN id END) "
                    "FROM readings GROUP BY device,capability"
                )
                db.execute(
                    "INSERT OR REPLACE INTO observation_heads SELECT o.mac,r.device,r.capability,max(r.id) "
                    "FROM observations o JOIN readings r ON o.reading=r.id GROUP BY o.mac,r.device,r.capability"
                )
            if version < 3:
                db.execute("ALTER TABLE topology ADD COLUMN parent_port TEXT")
                db.execute("ALTER TABLE topology ADD COLUMN child_port TEXT")
                db.execute("PRAGMA user_version=3")
            hostname = socket.gethostname()
            mode = "ha" if ingress else "windows" if os.name == "nt" else "local"
            db.execute(
                "INSERT OR REPLACE INTO local_host VALUES ('local',?,?,NULL,?)",
                (mode, hostname, now()),
            )

    @staticmethod
    def record_rows(db, kind):
        return {
            r[0]: json.loads(r[1])
            for r in db.execute("SELECT id,data FROM records WHERE kind=? ORDER BY id", (kind,))
        }

    @staticmethod
    def put_record(db, kind, key, payload):
        db.execute("INSERT OR REPLACE INTO records VALUES (?,?,?)", (kind, key, encode(payload)))

    @staticmethod
    def put_apparatus(db, key, profile, role, source):
        db.execute(
            "INSERT INTO apparatus VALUES (?,?,?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET "
            "profile=excluded.profile, role=excluded.role, changed_at=excluded.changed_at",
            (key, encode(profile), role, source, now()),
        )

    @staticmethod
    def apparatus(db, retired=False):
        rows = db.execute(
            "SELECT a.*, t.parent, t.medium, t.parent_port, t.child_port "
            "FROM apparatus a LEFT JOIN topology t ON t.child=a.id "
            "WHERE a.retired_at IS NULL OR ? ORDER BY a.changed_at,a.id",
            (retired,),
        )
        result = {}
        for r in rows:
            profile = json.loads(r["profile"])
            legacy_wifi = r["role"] in WIFI_ROLES
            profile.setdefault("wifi", legacy_wifi or profile["vendor"] in ACCESS_POINT_DRIVERS)
            result[r["id"]] = dict(
                profile,
                id=r["id"],
                role="server" if profile["vendor"] in SERVER_DRIVERS else "switch" if legacy_wifi else r["role"],
                parent=r["parent"],
                medium=r["medium"],
                parent_port=r["parent_port"],
                child_port=r["child_port"],
                source=r["source"],
                retired_at=r["retired_at"],
            )
        return result

    @staticmethod
    def set_edge(db, child, parent, medium, parent_port=None, child_port=None):
        if parent:
            db.execute(
                "INSERT OR REPLACE INTO topology "
                "(child,parent,medium,source,changed_at,parent_port,child_port) VALUES (?,?,?,'user',?,?,?)",
                (child, parent, medium, now(), parent_port, child_port),
            )
        else:
            db.execute("DELETE FROM topology WHERE child=?", (child,))

    @staticmethod
    def validate_topology(profiles):
        if sum(p["role"] == "gateway" for p in profiles.values()) > 1:
            raise ValueError("È previsto un solo gateway.")
        for key, profile in profiles.items():
            parent = profile.get("parent")
            if profile["role"] == "gateway" and parent:
                raise ValueError("Il gateway è il nodo a monte della rete.")
            if parent and (parent not in profiles or profile["medium"] not in {"wired", "wifi"}):
                raise ValueError("Selezionare un apparato a monte e il tipo di collegamento.")
            seen = {key}
            while parent:
                if parent in seen:
                    raise ValueError("Il collegamento crea un ciclo nella topologia.")
                seen.add(parent)
                parent = profiles.get(parent, {}).get("parent")

    @staticmethod
    def ensure_client(db, mac, source):
        # The legacy SQLite column is retained for compatibility. Permanence comes from associations.
        db.execute(
            "INSERT OR IGNORE INTO clients (id,permanent,source,created_at) VALUES (?,0,?,?)",
            (mac, source, now()),
        )
        db.execute("INSERT OR IGNORE INTO interfaces VALUES (?,?)", (mac, mac))

    def record_reading(
        self,
        db,
        device,
        source,
        capability,
        outcome,
        payload=None,
        observations=(),
        detail="",
        stamp=None,
    ):
        reading = db.execute(
            "INSERT INTO readings (device,source,capability,observed_at,outcome,detail,payload) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                device,
                source,
                capability,
                stamp or now(),
                outcome,
                detail,
                encode(payload) if payload is not None else None,
            ),
        ).lastrowid
        db.execute(
            "INSERT INTO reading_heads VALUES (?,?,?,?) ON CONFLICT(device,capability) DO UPDATE SET "
            "latest=excluded.latest, valid=coalesce(excluded.valid,reading_heads.valid)",
            (device, capability, reading, reading if outcome == "ok" else None),
        )
        for observation in observations:
            mac = network_mac(observation.get("mac"))
            if mac:
                self.ensure_client(db, mac, "driver" if source != "legacy" else source)
                db.execute(
                    "INSERT OR IGNORE INTO observations VALUES (?,?,?)",
                    (reading, mac, encode(observation)),
                )
                db.execute(
                    "INSERT OR REPLACE INTO observation_heads VALUES (?,?,?,?)",
                    (mac, device, capability, reading),
                )
        return reading

    @staticmethod
    def last_readings(db, valid_only=False):
        column = "valid" if valid_only else "latest"
        return {
            (r["device"], r["capability"]): dict(r)
            for r in db.execute(
                f"SELECT r.* FROM reading_heads h JOIN readings r ON r.id=h.{column}"
            )
        }

    @staticmethod
    def read_payload(readings, device, capability):
        payload = readings.get((device, capability), {}).get("payload")
        return json.loads(payload) if payload is not None else None

    def version_configuration(self, db, key, config, stamp=None):
        if not config:
            return
        value = dict(kind="network_configuration", format=1, sections=config)
        checksum = digest(value)
        previous = db.execute(
            "SELECT version,checksum FROM configuration_history WHERE device=? "
            "ORDER BY version DESC LIMIT 1",
            (key,),
        ).fetchone()
        if previous and previous["checksum"] == checksum:
            return
        db.execute(
            "INSERT INTO configuration_history VALUES (?,?,1,?,?,?)",
            (
                key,
                1 if previous is None else previous["version"] + 1,
                stamp or now(),
                checksum,
                encode(value),
            ),
        )

    def migrate_inventory(self, db):
        snapshots, vlans = self.record_rows(db, "snapshot"), self.record_rows(db, "vlans")
        have_gateway = False
        status = self.record_rows(db, "status")
        for host, p in self.record_rows(db, "profiles").items():
            key = uuid4().hex
            role = default_role(p["vendor"], have_gateway)
            have_gateway |= role == "gateway"
            self.put_apparatus(db, key, p, role, "legacy")
            self.migrate_readings(
                db, key, snapshots.get(host, {}), vlans.get(host, {}), status.get(host, {})
            )
        for row in db.execute(
            "SELECT kind,id,data FROM records WHERE kind LIKE 'links-%'"
        ).fetchall():
            _, raw_mac, target = row
            mac = network_mac(raw_mac)
            key = mac or raw_mac
            if mac:
                self.ensure_client(db, mac, "legacy")
            else:
                db.execute(
                    "INSERT OR IGNORE INTO clients (id,permanent,source,created_at) VALUES (?,0,'legacy',?)",
                    (key, now()),
                )
            db.execute(
                "INSERT OR IGNORE INTO ha_associations VALUES (?,?,?,'user',?)",
                (row[0][6:], key, json.loads(target), now()),
            )
        for instance, registry in self.record_rows(db, "ha").items():
            self.reconcile_ha(db, instance, registry)

    def migrate_readings(self, db, key, snap, vlans, status):
        config = {}
        if snap.get("time"):
            config["dhcp"] = {
                "enable": snap.get("enabled"),
                "gateway": snap.get("gateway"),
                **snap.get("pool", {}),
            }
            config["reservations"] = sorted(
                (
                    {"ip": r["ip"], "mac": network_mac(r["mac"]), "enable": r.get("enable")}
                    for r in snap.get("rules", [])
                    if network_mac(r.get("mac"))
                ),
                key=encode,
            )
            for capability, payload in config.items():
                self.record_reading(
                    db, key, "legacy", capability, "ok", payload, stamp=snap["time"]
                )
            self.record_reading(
                db,
                key,
                "legacy",
                "leases",
                "ok",
                observations=[
                    dict(
                        mac=r.get("mac"),
                        name=r.get("name"),
                        ips=r.get("all_ips", []),
                        port=r.get("port"),
                        ssid=r.get("ssid"),
                        sources=r.get("sources", []),
                        evidence="known"
                        if set(r.get("sources", [])) <= {"reservation", "gateway"}
                        else "observed",
                    )
                    for r in snap.get("records", [])
                ],
                stamp=snap["time"],
            )
        if vlans.get("time"):
            config["vlans"] = {
                k: vlans.get(k, default) for k, default in (("ports", []), ("names", {}))
            }
            self.record_reading(
                db, key, "legacy", "vlans", "ok", config["vlans"], stamp=vlans["time"]
            )
            self.record_reading(
                db,
                key,
                "legacy",
                "fdb",
                "ok",
                observations=[
                    dict(mac=mac, port=str(port), evidence="observed", sources=["Tabella MAC"])
                    for mac, port in vlans.get("learned", {}).items()
                    if port
                ],
                stamp=vlans["time"],
            )
        if status.get("error"):
            for capability in {*config, "leases", "fdb"}:
                self.record_reading(
                    db,
                    key,
                    "legacy",
                    capability,
                    "error",
                    detail="Ultima lettura precedente fallita",
                    stamp=status.get("time"),
                )
        self.version_configuration(
            db, key, config, max(snap.get("time", ""), vlans.get("time", ""))
        )

    @staticmethod
    def age_stale(stamp, capability):
        if not stamp:
            return True
        try:
            parsed = datetime.fromisoformat(stamp)
        except ValueError:
            return True
        max_age = CLIENT_MAX_AGE if capability in CLIENT_READINGS else CONFIG_MAX_AGE
        return (
            datetime.now(timezone.utc) - parsed.replace(tzinfo=parsed.tzinfo or timezone.utc)
            > max_age
        )

    @staticmethod
    def update_host_address(db, profiles):
        host = db.execute("SELECT mode FROM local_host WHERE id='local'").fetchone()
        gateway = next((p["host"] for p in profiles.values() if p["role"] == "gateway"), None)
        server = Inventory.record_rows(db, "ha-server").get("supervisor", {})
        address = None
        if host and host["mode"] == "ha":
            profile = profiles.get(server.get("id"), {})
            if profile.get("vendor") == HA_SERVER:
                address = profile["host"]
        elif target := gateway or next(
            (p["host"] for p in profiles.values() if p["vendor"] == HA_SERVER), None
        ):
            try:
                # UDP connect chooses the local interface without sending a packet.
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
                    connection.connect((target, 9))
                    local = ipaddress.IPv4Address(connection.getsockname()[0])
                    if not (local.is_loopback or local.is_unspecified or local.is_link_local):
                        address = str(local)
            except OSError:
                pass
        db.execute(
            "UPDATE local_host SET address=?, observed_at=? WHERE id='local'", (address, now())
        )
        if key := Inventory.local_server(address, profiles):
            edge = db.execute("SELECT parent,medium,parent_port FROM topology WHERE child='local'").fetchone()
            if edge:
                if not profiles[key]["parent"]:
                    linked = dict(profiles[key], parent=edge["parent"], medium=edge["medium"])
                    try:
                        Inventory.validate_topology(profiles | {key: linked})
                    except ValueError:
                        pass
                    else:
                        Inventory.set_edge(db, key, edge["parent"], edge["medium"], parent_port=edge["parent_port"])
                Inventory.set_edge(db, "local", None, None)

    @staticmethod
    def local_server(profile_address, profiles):
        return next(
            (key for key, p in profiles.items() if p["vendor"] == HA_SERVER and p["host"] == profile_address),
            None,
        )

    @staticmethod
    def ha_candidates(registry, *, discovery=False):
        by_mac = {}
        music_assistant = {
            device["id"] for device in registry
            if set(device.get("integrations", ())) == {"music_assistant"}
        }
        for device in registry:
            if discovery and device["id"] in music_assistant:
                continue
            macs = device.get("macs", ())
            if discovery:
                macs = device.get("discovery_macs", macs)
            for raw in macs:
                if mac := network_mac(raw):
                    by_mac.setdefault(mac, set()).add(device["id"])
        for mac, candidates in by_mac.items():
            native = candidates - music_assistant
            if len(native) == 1:
                by_mac[mac] = native
        return by_mac

    def reconcile_ha(self, db, instance, registry):
        for mac in self.ha_candidates(registry, discovery=True):
            self.ensure_client(db, mac, "ha")
        db.execute("DELETE FROM ha_associations WHERE instance=? AND source='ha'", (instance,))
        for mac, targets in self.ha_candidates(registry).items():
            if len(targets) == 1:
                db.execute(
                    "INSERT OR IGNORE INTO ha_associations "
                    "SELECT ?,client,?,'ha',? FROM interfaces WHERE mac=?",
                    (instance, next(iter(targets)), now(), mac),
                )

    @staticmethod
    def observed_client_name(observation, mac):
        name = str(observation.get("name") or "").strip()
        normalized = name.casefold()
        if normalized in {"", "anonymous", "unknown", mac}:
            return ""
        if mac and normalized.startswith("unknown-") and network_mac(normalized.removeprefix("unknown-")) == mac:
            return ""
        return name

    @staticmethod
    def client_label(name, owner):
        if owner and not re.search(r"(?<!\w)" + re.escape(owner) + r"(?!\w)", name, re.IGNORECASE):
            return f"{name} di {owner}"
        return name

    @staticmethod
    def client_reservations(all_profiles, valid):
        reservation_macs, reserved_macs = set(), set()
        for (device, capability), reading in valid.items():
            if capability != "reservations" or all_profiles.get(device, {}).get("retired_at"):
                continue
            for rule in json.loads(reading["payload"]) or []:
                if mac := network_mac(rule.get("mac")):
                    reservation_macs.add(mac)
                    if rule.get("enable", True):
                        reserved_macs.add(mac)
        return reservation_macs, reserved_macs

    def clients_view(self, db, all_profiles, latest, valid, registry, instance):
        profiles = {key: p for key, p in all_profiles.items() if not p["retired_at"]}
        discovery = self.ha_candidates(registry, discovery=True) if registry is not None else None
        registry = registry or []
        by_mac = self.ha_candidates(registry)
        ha_devices = {d["id"]: d for d in registry}
        links = {
            r["client"]: dict(r)
            for r in db.execute("SELECT * FROM ha_associations WHERE instance=?", (instance,))
        }
        devices = {}
        custom_icons = self.record_rows(db, "client-icon")
        custom_labels = self.record_rows(db, "client-label")
        manual_parents = self.record_rows(db, "client-parent")
        reservation_macs, reserved_macs = self.client_reservations(all_profiles, valid)
        for r in db.execute(
            "SELECT c.*, i.mac FROM clients c LEFT JOIN interfaces i ON i.client=c.id"
        ):
            mac = r["mac"] or ""
            candidates = sorted(by_mac.get(mac, ()))
            link = links.get(r["id"])
            if link is None:
                link = {"target": candidates[0], "source": "ha"} if len(candidates) == 1 else {}
            manual_link = manual_parents.get(r["id"], {})
            parent = manual_link.get("apparatus")
            parent = parent if parent in profiles else None
            devices[mac or r["id"]] = dict(
                key=r["id"],
                mac=mac,
                name=mac or r["id"],
                ips=[],
                observations=[],
                category=r["category"],
                icon=custom_icons.get(r["id"], {}).get("icon"),
                custom_label=custom_labels.get(mac, {}).get("label"),
                dhcp_reserved=network_mac(mac) in reserved_macs if mac else False,
                source=r["source"],
                manual_parent=parent,
                manual_medium=manual_link.get("medium") if parent else None,
                ha_id=link.get("target", ""),
                ha_source=link.get("source"),
                ha_candidates=candidates,
            )
        rows = db.execute(
            "SELECT r.*,o.mac,o.payload observation FROM observation_heads h JOIN readings r ON r.id=h.reading "
            "JOIN observations o ON o.reading=h.reading AND o.mac=h.mac ORDER BY r.id DESC"
        )
        for r in rows:
            profile = all_profiles.get(r["device"], {})
            observation = json.loads(r["observation"])
            observation.pop("mac", None)
            is_current = valid.get((r["device"], r["capability"]), {}).get("id") == r[
                "id"
            ] and not profile.get("retired_at")
            stale = (
                latest[r["device"], r["capability"]]["id"] != r["id"]
                or profile.get("retired_at") is not None
                or self.age_stale(r["observed_at"], r["capability"])
            )
            devices[r["mac"]]["observations"].append(
                dict(
                    observation,
                    host=profile.get("host", ""),
                    apparatus=r["device"],
                    apparatus_label=profile.get("label", ""),
                    retired=bool(profile.get("retired_at")),
                    capability=r["capability"],
                    source=r["source"],
                    time=r["observed_at"],
                    stale=stale,
                    current=is_current,
                )
            )
        interfaces = {}
        for key in profiles:
            infos = {
                cap: self.read_payload(valid, key, cap) or {}
                for cap in ("bridge_ports", "interface_names", "interface_macs")
            }
            infos["macs"] = {
                mac
                for value in infos["interface_macs"].values()
                if (mac := network_mac(value)) and mac != "00:00:00:00:00:00"
            }
            interfaces[key] = infos
        topology = Topology(profiles, devices, interfaces)
        correlate_extender_clients(
            devices, all_profiles, TPLINK, EXTENDER_MATCH_WINDOW, topology.management
        )
        devices = {mac: client for mac, client in devices.items() if mac not in topology.management}
        access_points = WifiAccessPoints()
        for key in profiles:
            reading = valid.get((key, "wifi_config"), {})
            if not reading or reading["id"] != latest[key, "wifi_config"]["id"] or self.age_stale(
                reading["observed_at"], "wifi_config"
            ):
                continue
            for network in json.loads(reading["payload"]) or []:
                if network.get("enabled") is not False:
                    access_points.add(key, network.get("ssid"), network_mac(network.get("bssid")))
        observed_connections = {}
        addresses = {}
        integration_addresses = {}
        tuya_ips = {ip for device in registry for ip in device.get("tuya_discovery_ips", ())}
        recent = (datetime.now(timezone.utc) - HA_WIFI_MAX_AGE).replace(microsecond=0).isoformat()
        wifi_devices = {
            key: device["wifi"]
            for key, device in ha_devices.items()
            if device.get("wifi") and (device.get("wifi_seen") or "") >= recent
        }
        for mac, client in devices.items():
            active = [o for o in client["observations"] if current(o) and o["apparatus"] in profiles]
            for observation in active:
                if observation.get("ssid"):
                    access_points.add(observation["apparatus"], observation["ssid"])
            addresses[mac] = {
                ip
                for observation in active
                if observation["evidence"] != "known" and observation["time"] >= recent
                for ip in observation.get("ips", ())
            }
            integration_addresses[mac] = addresses[mac] | {
                ip
                for observation in active
                if observation["capability"] == "leases" and observation["evidence"] != "known"
                for ip in observation.get("ips", ())
                if ip in tuya_ips
            }
            observed_connections[mac] = topology.client_connection(active)
        mobile_wifi = {
            key: wifi for key, wifi in wifi_devices.items()
            if "mobile_app" in ha_devices[key].get("integrations", ())
        }
        integration_ip_matches(devices, registry, integration_addresses)
        mobile_wifi_matches(devices, mobile_wifi, addresses, observed_connections, access_points)
        current_wifi = wifi_by_interface(devices, wifi_devices, addresses, observed_connections)
        known_bssids = set(access_points.by_bssid)
        for mac, wifi in current_wifi.items():
            direct = observed_connections[mac]
            if (
                direct and direct["medium"] == "wifi" and direct.get("ssid")
                and direct["ssid"] == wifi.get("ssid") and wifi.get("bssid")
                and wifi["bssid"] not in known_bssids
            ):
                access_points.add(direct["apparatus"], direct["ssid"], wifi["bssid"])
        result = []
        retained_macs = set()
        for mac, client in devices.items():
            observations = client["observations"]
            manual = client["manual_parent"]
            ha_id = client["ha_id"]
            client["permanent"] = client["dhcp_reserved"] or bool(
                ha_id and (discovery is None or ha_id in ha_devices)
            )
            if not (client["permanent"] or manual) and observations and all(o["retired"] for o in observations):
                continue
            names = [name for o in observations if (name := self.observed_client_name(o, client["mac"]))]
            ha_device = ha_devices.get(ha_id, {})
            client["name"] = ha_device.get("name") or (names[0] if names else client["name"])
            client["label"] = client["custom_label"] or self.client_label(client["name"], ha_device.get("owner"))
            client["ips"] = list(dict.fromkeys(ip for o in observations for ip in o.get("ips", [])))
            client["last_seen"] = max(
                [o["time"] for o in observations if o["evidence"] != "known"]
                + [ha_device.get("wifi_seen") or ""],
            ) or None
            confirmed = any(o["evidence"] == "confirmed" and current(o) for o in observations)
            wifi = current_wifi.get(mac, {})
            direct = observed_connections[mac]
            mobile = "mobile_app" in ha_device.get("integrations", ())
            from_ha = access_points.connection(wifi) if mobile or not direct or direct["medium"] != "wired" else None
            if (
                not from_ha and direct and wifi.get("ssid")
                and (mobile or direct["medium"] == "wifi")
                and direct.get("ssid") != wifi["ssid"]
            ):
                direct = None
            connection = from_ha or direct
            connection_source = "ha" if from_ha else "network" if direct else None
            if manual:
                medium = client["manual_medium"]
                if (
                    not connection or connection["apparatus"] != manual
                    or (medium and connection["medium"] != medium)
                ):
                    on_parent = [o for o in observations if o["apparatus"] == manual]
                    manual_wifi = wifi if not from_ha and medium != "wired" else {}
                    connection = topology.client_connection(on_parent, required_medium=medium) or dict(
                        apparatus=manual,
                        medium=medium or ("wifi" if manual_wifi else None),
                        port=None,
                        ssid=manual_wifi.get("ssid"),
                    )
                connection_source = "manual"
            client["connection"] = connection
            client["connection_source"] = connection_source
            client["attachment"] = connection["apparatus"] if connection else None
            client["ha_wifi"] = {key: wifi[key] for key in ("ssid", "bssid") if key in wifi} or None
            client["presence_confirmed"] = bool(confirmed or wifi)
            if (
                mac in reservation_macs or client["manual_parent"] or client["presence_confirmed"]
                or any(
                    o["current"] and not o.get("reported_mac")
                    and not self.age_stale(o["time"], o["capability"])
                    for o in observations
                )
            ):
                retained_macs.add(mac)
            client["can_forget"] = not (
                mac in retained_macs or client["ha_candidates"] or ha_device
                or (discovery is None and client["ha_id"])
            )
            client["presence"] = (
                "confirmed"
                if confirmed
                else "observed"
                if client["last_seen"]
                else "offline"
                if client["source"] == "ha"
                else "unknown"
            )
            result.append(client)
        observed_ha_devices = {
            client["ha_id"]
            for client in result
            if client["ha_id"] and (
                client["presence_confirmed"] or any(
                    o["evidence"] != "known" and not o.get("reported_mac")
                    for o in client["observations"]
                )
            )
        }
        visible = []
        for client in result:
            imported_only = client["source"] == "ha" and not (
                client["key"] in manual_parents or client["custom_label"] or client["icon"]
                or client["ha_source"] == "user"
            )
            if imported_only:
                if (
                    client["ha_id"] in observed_ha_devices
                    and not (client["observations"] or client["presence_confirmed"] or client["dhcp_reserved"])
                ):
                    continue
                if (
                    discovery is not None and client["mac"] not in discovery
                    and client["mac"] not in retained_macs and not (client["category"] or client["ips"])
                ):
                    continue
            if not client["category"] and any(
                SMARTPHONE_NAME.match(name)
                for name in [client["name"], client["label"], *(
                    self.observed_client_name(o, client["mac"]) for o in client["observations"]
                )]
            ):
                client["category"] = "mobile"
            client["effective_icon"] = client["icon"] or CATEGORY_ICONS.get(client["category"], CATEGORY_ICONS[""])
            visible.append(client)
        return sorted(visible, key=lambda d: (d["label"].casefold(), d["mac"])), topology

    @staticmethod
    def history_rows(db):
        return [
            dict(r)
            for r in db.execute(
                "SELECT device,version,format,created_at,checksum FROM configuration_history "
                "ORDER BY created_at DESC, version DESC, device"
            )
        ]
