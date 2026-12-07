"""Persistent inventory, live device sessions and preview/apply workflows."""

import ipaddress
import json
import logging
import os
import secrets
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Lock, RLock, Thread
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from cryptography.fernet import InvalidToken

from ..app_config import AppSettings
from ..clients import RouterAddress
from ..clients.registry import ROUTER_CLIENTS, make_client
from ..icons import icon_path, normalize_icon_name
from . import dhcp, dhcp_inventory, ha, lease_verification, scheduling, vlan
from .client_lifecycle import ABSENCE
from .collection import (
    SNMP_SECTIONS,
    Collection,
    MissingCredentials,
    config_payload,
    lease_observations,
    read_failure,
    reservation_payload,
    router_clients,
)
from .credentials import CredentialStore, WindowsCredentialStore
from .ha_network import music_assistant_settings
from .inventory import (
    ACCESS_POINT_DRIVERS,
    CATEGORIES,
    CATEGORY_ICONS,
    CLIENT_MAX_AGE,
    CLIENT_READINGS,
    CONFIG_MAX_AGE,
    HA_SERVER,
    HA_WIFI_MAX_AGE,
    ROLES,
    SERVER_DRIVERS,
    TPLINK,
    WIFI_ROLES,
    Inventory,
    default_role,
    digest,
    network_mac,
    now,
)
from .operations import Operations
from .presence import Presence
from .settings import Settings, editable_sections
from .topology import configured_port

OPERATION_LABELS = {
    "refresh": "Configurazione apparato",
    "test-profile": "Prova accesso",
    "sync-ha": "Sincronizzazione",
    "wifi-key": "Impostazioni Wi-Fi",
    "export": "Esportazione DHCP",
    "reserve": "Prenotazione DHCP",
    "reserve-many": "Prenotazioni DHCP",
    "delete": "Rimozione prenotazione",
    "settings": "Configurazione DHCP",
    "import": "Importazione DHCP",
    "device-settings": "Configurazione apparato",
    "device-reboot": "Riavvio",
}
PREVIEW_ACTIONS = {"reserve", "reserve-many", "delete", "settings", "import", "device-settings"}


def administration_url(value):
    value = str(value or "").strip()
    if not value:
        return ""
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"} or not parsed.hostname
        or parsed.username is not None or parsed.password is not None
        or "\\" in value or any(c.isspace() or ord(c) < 32 for c in value)
        or parsed.port == 0
    ):
        raise ValueError("Inserire un indirizzo di amministrazione HTTP o HTTPS valido.")
    return value


class Service(Inventory, Collection, Presence, Settings):
    def __init__(self, directory, ingress=False):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self.db = directory / "network.sqlite3"
        self.lock = RLock()
        self.ha_lock = Lock()
        self.job_lock = Lock()
        self.credentials = {}
        self.jobs = {}
        self.operations = Operations()
        self.pending_full = set()
        self.settings_key = secrets.token_bytes(32)
        self.credential_store = None
        if ingress or os.name == "nt":
            try:
                self.credential_store = (
                    CredentialStore(directory) if ingress else WindowsCredentialStore(directory)
                )
            except (ImportError, OSError, ValueError, InvalidToken):
                logging.getLogger(__name__).error("Archivio credenziali non accessibile")
        self.initialize_inventory(ingress)
        with self.connect(write=True) as db:
            profiles = self.apparatus(db)
            self.update_host_address(db, profiles)
        if self.credential_store:
            try:
                for key, profile in profiles.items():
                    if profile.get("remember_credentials"):
                        self.credentials[key] = self.credential_store.for_profile(profile)
            except OSError:
                self.credential_store = None
                logging.getLogger(__name__).error("Archivio credenziali non accessibile")

    def rows(self, kind):
        with self.connect() as db:
            if kind == "profiles":
                return {p["host"]: p for p in self.apparatus(db).values()}
            return self.record_rows(db, kind)

    def save(self, kind, key, value):
        with self.connect(write=True) as db:
            self.put_record(db, kind, key, value)

    def schedule_settings(self, db=None):
        if db is None:
            with self.connect() as connection:
                return self.schedule_settings(connection)
        return scheduling.DEFAULTS | self.record_rows(db, scheduling.RECORD).get("main", {})

    def set_schedule(self, data):
        with self.connect(write=True) as db:
            settings = scheduling.validated(self.schedule_settings(db), data)
            self.put_record(db, scheduling.RECORD, "main", settings)
        return {"message": "Pianificazione salvata.", "schedule": settings}

    def start_polling(self):
        stop = Event()

        def poll():
            while not stop.is_set():
                try:
                    self.schedule_collections()
                    self.schedule_ha_sync()
                except Exception:
                    logging.getLogger(__name__).exception(
                        "Pianificazione delle letture non riuscita"
                    )
                stop.wait(scheduling.POLLER_SECONDS)

        Thread(target=poll, name="inventory-poll", daemon=True).start()
        Thread(
            target=self.ping_clients,
            args=(stop, logging.getLogger(__name__)),
            name="client-ping",
            daemon=True,
        ).start()
        return stop

    def schedule_collections(self):
        times = self.rows("collection-times")
        current = datetime.now(timezone.utc)

        state = self.state()
        settings = state["schedule"]
        local = current.astimezone(ZoneInfo(settings["timezone"]))
        client_window = settings["clients_enabled"] and scheduling.in_window(
            local, settings["clients_start"], settings["clients_end"]
        )
        ping_window = settings["ping_enabled"] and scheduling.in_window(
            local, settings["ping_start"], settings["ping_end"]
        )
        for p in state["profiles"]:
            if p["vendor"] in SERVER_DRIVERS or not self.credentials.get(p["id"]):
                continue
            attempts = times.get(p["id"], {})
            full = attempts.get("full") or max(
                (r["observed_at"] for r in p["checks"] if r["capability"] not in CLIENT_READINGS),
                default=None,
            )
            clients = attempts.get("clients") or max(
                (r["observed_at"] for r in p["checks"] if r["capability"] in CLIENT_READINGS),
                default=None,
            )
            probe = p["ping"] or {}
            snapshot = state["snapshots"].get(p["host"], {})
            needs_initial_read = (
                settings["full_enabled"] and not settings["full_at"]
                and p["can_reserve"] and snapshot.get("enabled") and not snapshot.get("verification_ready")
                and scheduling.elapsed(current, full, timedelta(minutes=scheduling.LEASE_INITIAL_MINUTES))
            )
            rules = snapshot.get("rules", [])
            if needs_initial_read or scheduling.full_due(current, full, settings):
                self.queue_collection(p)
            elif client_window and self.schedule_client_read(current, clients, probe, rules, settings, ping_window):
                self.queue_collection(p, full=False)

    @staticmethod
    def schedule_client_read(current, last, probe, rules, settings, ping_window):
        if lease_verification.due_after_expiry(rules, current) and scheduling.elapsed(
            current, last, timedelta(minutes=settings["lease_retry_minutes"])
        ):
            return True
        reachable = not ping_window or (probe.get("outcome") == "online" and not probe["stale"])
        return reachable and scheduling.elapsed(
            current, last, timedelta(minutes=settings["clients_interval_minutes"])
        )

    def queue_collection(self, p, *, full=True):
        key = p["id"]
        with self.job_lock:
            previous = self.jobs.get(key, {})
            if previous.get("phase") in {"queued", "running"}:
                if full and not previous["full"]:
                    self.pending_full.add(key)
                return
            self.jobs[key] = dict(phase="queued", done=0, total=0, capability="", full=full)
            operation = self.operations.enqueue("read", "Raccolta dati", p["label"])

        def progress(update, done, total, capability):
            with self.job_lock:
                self.jobs[key] = dict(
                    phase="running", done=done, total=total, capability=capability, full=full
                )
            step = "Lettura interfacce" if capability == "vlans" else capability
            update(step or "Connessione all’apparato", done, total)

        def run():
            phase = "error"
            try:
                with self.operations.run(operation) as update, self.lock:
                    with self.connect() as db:
                        current = self.apparatus(db).get(key)
                    if current:
                        progress(
                            update,
                            0,
                            sum(
                                map(
                                    len,
                                    self.capabilities(
                                        current, self.credentials.get(key, {}), full=full
                                    ),
                                )
                            ),
                            "",
                        )
                        result = self.refresh(
                            current, lambda *args: progress(update, *args), full=full
                        )
                        phase = result["phase"]
            except Exception:
                phase = "error"
            finally:
                with self.job_lock:
                    self.jobs[key] = dict(self.jobs[key], phase=phase)
                    rerun = key in self.pending_full
                    self.pending_full.discard(key)
                if rerun:
                    self.queue_collection(p)

        Thread(target=run, name="inventory-read", daemon=True).start()

    @staticmethod
    def profile_values(data):
        host = ipaddress.IPv4Address(data["host"])
        if not any(
            host in ipaddress.IPv4Network(net)
            for net in (
                "10.0.0.0/8",
                "172.16.0.0/12",
                "192.168.0.0/16",
            )
        ):
            raise ValueError("Inserire un IPv4 privato di gestione.")
        vendor, scheme = data["vendor"], data["scheme"]
        if vendor not in {*ROUTER_CLIENTS, "snmp", *SERVER_DRIVERS} or scheme not in {"http", "https"}:
            raise ValueError("Driver o protocollo sconosciuto.")
        p = {f: str(data.get(f, "")).strip() for f in ("label", "username", "scheme", "vendor")}
        p["host"] = str(host)
        p["snmp"] = vendor not in SERVER_DRIVERS and (
            vendor == "snmp" or bool(data.get("snmp") or data.get("snmp_user"))
        )
        if vendor in SERVER_DRIVERS:
            p["username"] = ""
        if not p["label"] or (vendor in ROUTER_CLIENTS and not p["username"]):
            raise ValueError("Inserire il nome e, per il router, l’utente.")
        return p

    @staticmethod
    def provided_secrets(data):
        return {
            field: str(data[field])
            for field in ("password", "snmp_user", "auth_key", "priv_key")
            if data.get(field)
        }

    def test_profile(self, data):
        p = self.profile_values(data)
        previous = self.rows("profiles").get(p["host"])
        stored = {}
        if (
            previous
            and previous["id"] == data.get("id")
            and all(previous[k] == p[k] for k in ("vendor", "username", "scheme"))
        ):
            stored = self.credentials.get(previous["id"], {})
        secret = dict(stored, **self.provided_secrets(data))
        result = self.collect(p, secret)
        available = [k for k, v in result.items() if v[0] == "ok"]
        if not available:
            reasons = list(dict.fromkeys(v[3] for v in result.values() if v[0] == "error"))
            raise ValueError(" ".join(reasons) or "Nessuna lettura riuscita.")
        return {"message": "Connessione verificata in sola lettura.", "capabilities": available}

    def profile(self, data, imported=False):
        p = self.profile_values(data)
        server = p["vendor"] in SERVER_DRIVERS
        with self.connect(write=True) as db:
            profiles = self.apparatus(db)
            same_address = next((k for k, v in profiles.items() if v["host"] == p["host"]), None)
            key = data.get("id") or same_address or uuid4().hex
            if "id" in data and not data["id"] and same_address:
                raise ValueError("L’IPv4 di gestione appartiene a un apparato già configurato.")
            if data.get("id") and (key not in profiles or (same_address and same_address != key)):
                raise ValueError("Apparato inesistente o IPv4 di gestione già in uso.")
            previous = profiles.get(key)
            p["admin_url_override"] = administration_url(
                data.get("admin_url", (previous or {}).get("admin_url_override"))
            )
            moves = self.record_rows(db, "lan-move")
            if any(other != key and move["after"]["ip"] == p["host"] for other, move in moves.items()):
                raise ValueError("L’IPv4 è in attesa di verifica per un altro apparato.")
            if key in moves and previous["host"] != p["host"]:
                raise ValueError("Leggere la configurazione per completare il cambio di IP in sospeso.")
            remember = not server and data.get(
                "remember_credentials", (previous or {}).get("remember_credentials", False)
            )
            if remember and self.credential_store is None:
                raise ValueError("Archivio permanente delle credenziali non disponibile.")
            p["remember_credentials"] = bool(remember)
            have_gateway = any(v["role"] == "gateway" for v in profiles.values())
            role = "server" if server else (
                data.get("role")
                or (previous or {}).get("role")
                or default_role(p["vendor"], have_gateway)
            )
            p["wifi"] = not server and bool(
                data.get(
                    "wifi",
                    (previous or {}).get("wifi") or role in WIFI_ROLES or p["vendor"] in ACCESS_POINT_DRIVERS,
                )
            )
            if role in WIFI_ROLES:
                role = "switch"
            if role not in ROLES or (role == "server" and not server):
                raise ValueError("Selezionare un driver compatibile con il ruolo.")
            parent = (
                (data.get("parent") or None) if "parent" in data else (previous or {}).get("parent")
            )
            medium = (
                (data.get("medium") or None) if "medium" in data else (previous or {}).get("medium")
            )
            if role == "gateway":
                parent = medium = None
            elif not server and not imported and not parent and (not previous or previous.get("parent")):
                raise ValueError("Indicare l’apparato a monte e il tipo di collegamento.")
            same_link = previous and previous["parent"] == parent and previous["medium"] == medium
            ports = {
                field: configured_port(data.get(field, previous[field] if same_link else None))
                for field in ("parent_port", "child_port")
            } if parent and medium == "wired" else {}
            profiles[key] = dict(p, id=key, role=role, parent=parent, medium=medium, **ports)
            self.validate_topology(profiles)
            self.put_apparatus(db, key, p, role, "legacy" if imported else "user")
            self.set_edge(db, key, parent, medium, **ports)
            identity_changed = previous and any(
                previous[f] != p[f] for f in ("host", "vendor", "username", "scheme")
            )
            if identity_changed:
                old_host = previous["host"]
                for (device, capability), reading in self.last_readings(db).items():
                    if device == key:
                        self.record_reading(
                            db,
                            key,
                            reading["source"],
                            capability,
                            "error",
                            detail="Profilo modificato. Nuova lettura necessaria.",
                        )
                if old_host != p["host"]:
                    for kind in ("snapshot", "vlans", "status"):
                        old = self.record_rows(db, kind).get(old_host)
                        if old is not None:
                            self.put_record(db, kind, p["host"], old)
                    db.execute(
                        "DELETE FROM records WHERE id=? AND kind IN ('snapshot','vlans','status')",
                        (old_host,),
                    )
            self.update_host_address(db, profiles)
        if identity_changed:
            self.credentials.pop(key, None)
        if self.credential_store and (identity_changed or not remember):
            self.credential_store.save(profiles[key], {})
        if not server:
            self.credentials.setdefault(key, {}).update(self.provided_secrets(data))
            if not imported:
                self.queue_collection(profiles[key])
        return {"message": "Apparato salvato.", "id": key}

    @contextmanager
    def router(self, p, secret=None, *, timeout=None):
        if secret is None:
            secret = self.credentials.get(p["id"], {})
        if not secret.get("password"):
            raise MissingCredentials("Password mancante. Inserirla in Apparati → Modifica.")
        client = make_client(p["vendor"], RouterAddress(p["host"], p["scheme"]))
        if timeout is not None:
            client.timeout = timeout
        if hasattr(client, "diagnostic_dumps"):
            client.diagnostic_dumps = False
        client.login(p["username"], secret["password"])
        try:
            yield client
        finally:
            with suppress(Exception):
                client.logout()

    def agent(self, p, secret=None):
        if secret is None:
            secret = self.credentials.get(p["id"], {})
        if not all(secret.get(field) for field in ("snmp_user", "auth_key", "priv_key")):
            raise MissingCredentials(
                "Credenziali SNMPv3 mancanti. Inserirle in Apparati → Modifica."
            )
        return vlan.Agent(p["host"], secret["snmp_user"], secret["auth_key"], secret["priv_key"])

    def refresh(self, p, progress=lambda *_: None, *, full=True):
        move = self.rows("lan-move").get(p["id"])
        if move:
            p = self.resume_lan_move(p, move)
        results = self.collect(p, self.credentials.get(p["id"], {}), progress, full=full)
        progress(len(results), len(results), "Aggiornamento inventario")
        outcomes = self.store_collection(p, results, full=full)
        if self.credential_store and p.get("remember_credentials"):
            saved = self.credential_store.for_profile(p)
            secrets = self.credentials.get(p["id"], {})
            if any(
                value[0] == "ok" for name, value in results.items() if name not in SNMP_SECTIONS
            ):
                saved["password"] = secrets["password"]
            if any(value[0] == "ok" for name, value in results.items() if name in SNMP_SECTIONS):
                saved.update(
                    {field: secrets[field] for field in ("snmp_user", "auth_key", "priv_key")}
                )
            self.credential_store.save(p, saved)
        phase = "error" if "ok" not in outcomes else "partial" if "error" in outcomes else "done"
        return dict(
            phase=phase,
            message={
                "error": "Lettura fallita. Controllare accesso e credenziali.",
                "partial": "Raccolta parziale. Disponibili gli ultimi dati validi.",
                "done": "Inventario aggiornato.",
            }[phase],
        )

    def state(self):
        with self.connect() as db:
            return self.read_state(db)

    def read_state(self, db):
        # Collection jobs publish completion after committing their readings.
        with self.job_lock:
            jobs = dict(self.jobs)
        all_profiles = self.apparatus(db, retired=True)
        profiles = [p for p in all_profiles.values() if not p["retired_at"]]
        active_hosts = {p["host"] for p in profiles}
        instance = ha.instance()
        registry = self.record_rows(db, "ha").get(instance)
        latest, valid = self.last_readings(db), self.last_readings(db, valid_only=True)
        devices, topology = self.clients_view(db, all_profiles, latest, valid, registry, instance)
        self.client_absences(db, devices, all_profiles, latest, valid)
        schedule = self.schedule_settings(db)
        self.include_pings(db, devices, all_profiles.values(), schedule["ping_interval_seconds"])
        wifi_observations = {}
        for device in devices:
            for observation in device["observations"]:
                if (
                    observation.get("ssid")
                    and observation["current"]
                    and not observation.get("reported_mac")
                ):
                    wifi_observations.setdefault(observation["apparatus"], {})[
                        observation["ssid"], observation.get("radio") or ""
                    ] = dict(stale=observation["stale"], time=observation["time"])
        local = dict(db.execute("SELECT * FROM local_host WHERE id='local'").fetchone())
        local["profile_id"] = self.local_server(local["address"], {p["id"]: p for p in profiles})
        edge = db.execute("SELECT parent,medium,parent_port FROM topology WHERE child='local'").fetchone()
        if edge:
            local.update(dict(edge))
        moves = self.record_rows(db, "lan-move")
        client_counts = {p["id"]: dict(categorized=0, uncategorized=0) for p in profiles}
        for device in devices:
            if device["attachment"]:
                counts = client_counts[device["attachment"]]
                counts["categorized" if device["category"] else "uncategorized"] += 1
        for p in profiles:
            key = p["id"]
            p["local_runtime"] = local["profile_id"] == key
            p["admin_url"] = p.get("admin_url_override") or (
                f"{p['scheme']}://{p['host']}{':8123' if p['vendor'] == HA_SERVER else ''}/"
            )
            p["link_ports"] = topology.links.get(key, {})
            p["port_options"] = sorted(topology.ports.get(key, ()))
            p["client_counts"] = client_counts[key]
            p["job"] = jobs.get(key)
            spec = ROUTER_CLIENTS.get(p["vendor"])
            p["can_reboot"] = bool(spec and hasattr(spec.client_cls, "schedule_reboot"))
            router_reads, snmp_reads = self.capabilities(p, {})
            p["read_capabilities"] = [key for key in (*router_reads, *snmp_reads) if key != "vlans"]
            p["can_reserve"] = bool(spec and spec.client_cls.supports_static_reservations)
            p["edit_sections"] = editable_sections(p)
            p["pending_ip"] = moves[key]["after"]["ip"] if key in moves else None
            config = self.read_payload(valid, key, "dhcp") or {}
            lan = config.get("gateway") or {}
            p["network_config"] = dict(
                ip=lan.get("ipaddr") or p["host"],
                subnet=lan.get("subnetmask"),
                gateway=config.get("default_gateway") or (
                    lan.get("ipaddr") if p["role"] == "gateway" else None
                ),
                dns=[config.get("primary_dns"), config.get("secondary_dns")],
                dhcp_enabled=config.get("enable"),
                pool_start=config.get("start_ip"),
                pool_end=config.get("end_ip"),
            )
            p["credentials_saved"] = bool(
                self.credential_store and self.credential_store.for_profile(p)
            )
            p["checks"] = [
                {
                    field: r[field]
                    for field in ("capability", "source", "observed_at", "outcome", "detail")
                }
                | dict(
                    last_valid=last.get("observed_at"),
                    stale=r["outcome"] != "ok" or self.age_stale(last.get("observed_at"), cap),
                )
                for (device, cap), r in latest.items()
                if device == key
                and (cap not in SNMP_SECTIONS or p.get("snmp") or p["vendor"] == "snmp")
                for last in [valid.get((key, cap), {})]
            ]
            internet = latest.get((key, "internet"), {})
            p["internet_connected"] = None
            if p["role"] == "gateway" and internet.get("outcome") == "ok" and not self.age_stale(
                internet["observed_at"], "internet"
            ):
                p["internet_connected"] = self.read_payload(latest, key, "internet")
            wifi_check = next((c for c in p["checks"] if c["capability"] == "wifi_config"), {})
            configured = self.read_payload(valid, key, "wifi_config") or []
            p["wifi_networks"] = [
                dict(
                    network,
                    radio=network.get("radio") or ("radio_2G" if p["vendor"] == TPLINK else ""),
                    origin="configured",
                    stale=wifi_check.get("stale", False),
                    time=wifi_check.get("last_valid"),
                )
                for network in configured
            ]
            configured_pairs = {(network["ssid"], network["radio"]) for network in p["wifi_networks"]}
            configured_names = {network["ssid"] for network in p["wifi_networks"]}
            p["wifi_networks"].extend(
                dict(ssid=ssid, radio=radio, origin="observed", **reading)
                for (ssid, radio), reading in sorted(wifi_observations.get(key, {}).items())
                if (ssid, radio) not in configured_pairs and (radio or ssid not in configured_names)
            )
            p["interfaces"] = {
                cap: json.loads(r["payload"])
                for (device, cap), r in valid.items()
                if device == key
                and cap
                in {
                    "bridge_ports",
                    "interface_names",
                    "port_status",
                    "port_speed",
                    "interface_macs",
                }
            }
        snapshots = {
            host: snap
            for host, snap in self.record_rows(db, "snapshot").items()
            if host in active_hosts
        }
        dhcp_servers = [
            p["id"] for p in profiles if snapshots.get(p["host"], {}).get("enabled") is True
        ]
        dhcp_apparatus = dhcp_inventory.reconcile(profiles, devices, topology, snapshots, set(dhcp_servers))
        verification = self.record_rows(db, lease_verification.RECORD)
        current = datetime.now(timezone.utc)
        for p in profiles:
            if p["can_reserve"] and (snapshot := snapshots.get(p["host"])):
                watches = verification.get(p["id"], {})
                snapshot["verification_ready"] = p["id"] in verification
                snapshot["reservations_current"] = any(
                    check["capability"] == "reservations" and not check["stale"] for check in p["checks"]
                )
                for rule in snapshot["rules"]:
                    watch = watches.get(network_mac(rule["mac"]), {})
                    if watch.get("ip") == rule["ip"] and rule.get("enable") is not False:
                        rule["verification"] = lease_verification.public_watch(watch, current)
                snapshot["candidates"] = dhcp.reservation_candidates(
                    devices, p["id"], snapshot, set(dhcp_servers)
                )
        return dict(
            profiles=profiles,
            schedule=schedule,
            runtime_settings=dict(
                data_directory=str(self.db.parent),
                home_assistant=ha.configured(),
                music_assistant=bool(music_assistant_settings()),
                poll_seconds=scheduling.POLLER_SECONDS,
                initial_lease_read_minutes=scheduling.LEASE_INITIAL_MINUTES,
                client_stale_minutes=int(CLIENT_MAX_AGE.total_seconds() / 60),
                config_stale_hours=int(CONFIG_MAX_AGE.total_seconds() / 3600),
                wifi_stale_minutes=int(HA_WIFI_MAX_AGE.total_seconds() / 60),
            ),
            can_remember_credentials=self.credential_store is not None,
            local=local,
            roles=ROLES,
            categories=CATEGORIES,
            category_icons=CATEGORY_ICONS,
            snapshots=snapshots,
            vlans={h: v for h, v in self.record_rows(db, "vlans").items() if h in active_hosts},
            devices=devices,
            ha=registry or [],
            ha_sync=self.record_rows(db, "ha-status").get(instance),
            status=self.record_rows(db, "status"),
            dhcp_servers=dhcp_servers,
            dhcp_apparatus=dhcp_apparatus,
            vendors={
                **{k: v.label for k, v in ROUTER_CLIENTS.items()},
                "snmp": "Switch gestito · SNMPv3",
                HA_SERVER: "Home Assistant",
                "server": "Server generico",
            },
            wifi_drivers=sorted(ACCESS_POINT_DRIVERS),
            desktop=os.name == "nt" and local["mode"] != "ha",
            ha_url=os.environ.get("NM_HA_URL", "").rstrip("/"),
            history=self.history_rows(db),
            history_devices={p["id"]: p["label"] for p in all_profiles.values()},
            backups=[
                r[0]
                for r in db.execute("SELECT id FROM records WHERE kind='backup' ORDER BY id DESC")
            ],
        )

    def read_vlans(self, p):
        results = self.collect(p, self.credentials.get(p["id"], {}))
        self.store_collection(p, results)
        if results.get("vlans", ("error",))[0] != "ok":
            raise ValueError(
                "Lettura VLAN fallita. Controllare credenziali e supporto Q-BRIDGE-MIB."
            )
        return {"message": "Porte e VLAN lette dallo switch."}

    def backup(self, profile):
        key = now() + "_" + uuid4().hex[:8]
        self.save("backup", key, profile)
        return key

    def validate_bulk_reservations(self, host, changes):
        inventory = self.state()
        snapshot = inventory["snapshots"].get(host, {})
        candidates = {candidate["mac"] for candidate in snapshot.get("candidates", ())}
        unavailable = {inventory["local"]["address"]}
        for profile in inventory["profiles"]:
            unavailable.update((profile["host"], profile["pending_ip"]))
        for address, other in inventory["snapshots"].items():
            if address != host:
                unavailable.update(rule["ip"] for rule in other["rules"])
        occupied = {}
        for device in inventory["devices"]:
            for ip, _ in dhcp.observed_ipv4(device):
                occupied.setdefault(ip, set()).add(device["mac"])
        for change in changes:
            mac, ip = change["mac"].lower(), change["after"]
            if mac not in candidates:
                raise ValueError(f"{mac} non è più tra i client prenotabili. Aggiornare i dati.")
            if ip in unavailable or occupied.get(ip, set()) - {mac}:
                raise ValueError(f"{ip} risulta già assegnato a un apparato o a un altro client.")

    def apply_bulk_reservations(self, p, client, state, changes, leases_at, observations, key, progress):
        confirmed = 0
        refreshed = False
        error = None
        latest_rules = state[2]
        progress("Applicazione e verifica prenotazione", 0, len(changes))
        try:
            for change, rules in zip(changes, dhcp.apply_reservations(client, state, changes), strict=True):
                confirmed += 1
                latest_rules = rules
                with self.connect(write=True) as db:
                    lease_verification.watch_change(db, p["id"], change, leases_at, observations)
                if confirmed < len(changes):
                    progress("Applicazione e verifica prenotazione", confirmed, len(changes))
        except Exception as exc:
            error = exc

        if confirmed:
            progress("Aggiornamento inventario", confirmed, len(changes))
            stamp = now()
            records, reserved = reservation_payload(latest_rules)
            results = {
                "dhcp": ("ok", config_payload(*state[:2]), [], "", leases_at),
                "reservations": ("ok", records, reserved, "", stamp),
            }
            try:
                results["leases"] = ("ok", *router_clients(client, p["vendor"]), "", now())
            except Exception as exc:
                results["leases"] = ("error", None, [], read_failure(exc), now())
            try:
                self.store_collection(p, results, full=False)
                refreshed = results["leases"][0] == "ok"
            except Exception:
                refreshed = False
        if error:
            raise ValueError(
                f"Scrittura interrotta. Confermate {confirmed}/{len(changes)} "
                f"modifiche. Rileggere l’apparato prima di riprovare. Copia: {key}."
            ) from error
        return refreshed

    def write(self, p, action, data, progress):
        commit = data.get("confirm")
        if action == "vlan":
            return self.write_vlan(p, data, commit)
        if action not in {"reserve", "reserve-many", "delete", "settings", "import"}:
            raise ValueError("Operazione sconosciuta.")
        if (spec := ROUTER_CLIENTS.get(p["vendor"])) and not spec.client_cls.supports_dhcp_config_write:
            raise ValueError("Le impostazioni DHCP di questo apparato sono in sola lettura.")
        with self.router(p) as client:
            progress("Lettura configurazione attuale")
            state = dhcp.read_state(client)
            leases = client.get_leases()
            leases_at = now()
            changes = dhcp.plan(p, action, data, state, leases)
            if action == "reserve-many":
                self.validate_bulk_reservations(p["host"], changes)
            backup = dhcp.export_profile(p, *state)
            fingerprint = digest(
                [
                    p,
                    action,
                    changes,
                    backup["dhcp_config"],
                    backup["gateway"],
                    backup["static_reservations"],
                ]
            )
            if commit:
                progress("Verifica anteprima")
                self.check_confirmation(commit, fingerprint)
                if changes:
                    progress("Salvataggio copia")
                    key = self.backup(backup)
                    observations = lease_observations(leases, p["vendor"])
                    if action == "reserve-many":
                        refreshed = self.apply_bulk_reservations(
                            p, client, state, changes, leases_at, observations, key, progress
                        )
                        message = f"Prenotazioni verificate: {len(changes)}."
                        if not refreshed:
                            message += " Aggiornamento inventario incompleto."
                        return dict(changes=changes, confirm=fingerprint, message=message)
                    for completed, change in enumerate(changes):
                        progress("Applicazione e verifica", completed, len(changes))
                        try:
                            dhcp.apply(client, state, [change])
                        except Exception as exc:
                            raise ValueError(
                                f"Scrittura interrotta. Confermate {completed}/{len(changes)} "
                                f"modifiche. Rileggere l’apparato prima di riprovare. Copia: {key}."
                            ) from exc
                        if change["kind"] != "pool":
                            with self.connect(write=True) as db:
                                lease_verification.watch_change(
                                    db, p["id"], change, leases_at, observations
                                )
        if commit:
            progress("Aggiornamento inventario")
            try:
                result = self.refresh(p)
            except Exception:
                result = {"phase": "error"}
            if result["phase"] != "done":
                return dict(
                    changes=changes,
                    confirm=fingerprint,
                    message="Modifica verificata. Aggiornamento inventario incompleto.",
                )
        return dict(changes=changes, confirm=fingerprint, message="Stato verificato.")

    @staticmethod
    def check_confirmation(given, expected):
        if given != expected:
            raise ValueError("Lo stato è cambiato. Generare una nuova anteprima.")

    def write_vlan(self, p, data, commit):
        port, pvid = int(data["port"]), int(data["pvid"])
        tagged = sorted(set(int(v) for v in data["tagged"]))
        agent = self.agent(p)
        result = {}

        def plan(tables):
            entries = tables.changes(port, pvid, tagged)
            ports = tables.ports()
            before = next(item for item in ports if item["port"] == port)
            after = dict(before, pvid=pvid, tagged=tagged, untagged=[pvid])
            changes = [dict(kind="VLAN", before=before, after=after)] if entries else []
            fingerprint = digest([p, port, after, changes])
            result.update(changes=changes, confirm=fingerprint)
            if commit:
                self.check_confirmation(commit, fingerprint)
                if entries:
                    self.backup(dict(kind="vlan_ports", host=p["host"], ports=ports))
                return entries
            return []

        agent.run(plan)
        if commit:
            self.read_vlans(p)
            actual = next(x for x in self.rows("vlans")[p["host"]]["ports"] if x["port"] == port)
            if actual["pvid"] != pvid or actual["tagged"] != tagged or actual["untagged"] != [pvid]:
                raise ValueError("Modifica inviata, verifica delle VLAN fallita.")
        return result

    def remove_profile(self, p, changes):
        key = p["id"]
        with self.connect(write=True) as db:
            profiles = self.apparatus(db)
            children = {c for c, profile in profiles.items() if profile["parent"] == key}
            local = db.execute("SELECT parent FROM topology WHERE child='local'").fetchone()
            affected = children | ({"local"} if local and local["parent"] == key else set())
            if set(changes) != affected:
                raise ValueError(
                    "I collegamenti coinvolti sono cambiati. Verificare le riassegnazioni."
                )
            del profiles[key]
            for child, edge in changes.items():
                parent, medium = edge.get("parent") or None, edge.get("medium") or None
                if parent and (parent not in profiles or medium not in {"wired", "wifi"}):
                    raise ValueError("Selezionare un apparato a monte e il tipo di collegamento.")
                if child in children:
                    profiles[child].update(parent=parent, medium=medium)
                ports = {
                    field: configured_port(edge.get(field))
                    for field in ("parent_port", "child_port")
                } if parent and medium == "wired" else {}
                self.set_edge(db, child, parent, medium, **ports)
            self.validate_topology(profiles)
            self.set_edge(db, key, None, None)
            db.execute("UPDATE apparatus SET retired_at=? WHERE id=?", (now(), key))
            db.execute(
                "DELETE FROM records WHERE id=? AND kind IN ('snapshot','vlans','status')",
                (p["host"],),
            )
            self.update_host_address(db, profiles)
        self.credentials.pop(key, None)
        if self.credential_store:
            self.credential_store.save(p, {})
        return {"message": "Apparato rimosso dall’inventario."}

    def schedule_ha_sync(self):
        if not ha.configured():
            return
        settings = self.schedule_settings()
        if not settings["ha_enabled"]:
            return
        status = self.rows("ha-status").get(ha.instance(), {})
        if not scheduling.elapsed(
            datetime.now(timezone.utc), status.get("time"), timedelta(minutes=settings["ha_interval_minutes"])
        ):
            return
        with suppress(Exception):
            self.dispatch("sync-ha", {})

    def sync_ha_server(self, db, instance, address):
        profiles = self.apparatus(db)
        previous = self.record_rows(db, "ha-server").get(instance, {})
        key = next((key for key, p in profiles.items() if p["host"] == address), None)
        if key:
            if profiles[key]["vendor"] != HA_SERVER:
                return
        else:
            key = previous.get("id")
            profile = profiles.get(key, {})
            if profile.get("vendor") == HA_SERVER:
                stored = json.loads(db.execute("SELECT profile FROM apparatus WHERE id=?", (key,)).fetchone()[0])
                stored["host"] = address
                self.put_apparatus(db, key, stored, "server", profile["source"])
            else:
                key = uuid4().hex
                self.put_apparatus(
                    db, key,
                    dict(label="Home Assistant", host=address, vendor=HA_SERVER, username="", scheme="http", wifi=False, snmp=False),
                    "server", "ha",
                )
        self.put_record(db, "ha-server", instance, {"id": key})
        self.update_host_address(db, self.apparatus(db))

    def sync_ha(self):
        instance = ha.instance()
        try:
            registry = ha.read_devices()
        except Exception:
            with self.connect(write=True) as db:
                previous = self.record_rows(db, "ha-status").get(instance, {})
                self.record_reading(db, "ha:" + instance, "ha", "devices", "error")
                self.put_record(
                    db,
                    "ha-status",
                    instance,
                    dict(
                        time=now(),
                        source="ha",
                        outcome="error",
                        last_valid=previous.get("last_valid"),
                        capabilities=["devices", "entities", "areas", "wifi"],
                    ),
                )
            raise
        with self.connect(write=True) as db:
            stamp = now()
            checks = getattr(registry, "checks", dict(devices="ok", entities="ok", areas="ok"))
            previous_registry = {d["id"]: d for d in self.record_rows(db, "ha").get(instance, [])}
            for capability, outcome in checks.items():
                self.record_reading(db, "ha:" + instance, "ha", capability, outcome)
            for device in registry:
                previous = previous_registry.get(device["id"], {})
                if checks["areas"] == "error":
                    device["area"] = previous.get("area")
                if checks["entities"] == "error":
                    device["entities"] = previous.get("entities", [])
                    device["integrations"] = sorted(
                        set(device["integrations"]) | set(previous.get("integrations", []))
                    )
                if checks.get("wifi") == "error":
                    device["wifi"] = previous.get("wifi", {})
                    device["owner"] = previous.get("owner")
                if checks["entities"] == "error" or checks.get("wifi") == "error":
                    if previous_macs := previous.get("discovery_macs"):
                        device["discovery_macs"] = sorted(set(device.get("discovery_macs", ())) | set(previous_macs))
                        device["macs"] = sorted(set(device["macs"]) | set(previous_macs))
                device["wifi_seen"] = (
                    stamp if checks.get("wifi") == "ok" and device.get("wifi") else previous.get("wifi_seen")
                )
            self.put_record(db, "ha", instance, registry)
            self.reconcile_ha(db, instance, registry)
            self.update_client_absences(db, stamp)
            if address := getattr(registry, "server_ip", ""):
                self.sync_ha_server(db, instance, address)
            self.put_record(
                db,
                "ha-status",
                instance,
                dict(
                    time=stamp,
                    last_valid=stamp,
                    source="ha",
                    outcome="partial" if "error" in checks.values() else "ok",
                    capabilities=checks,
                ),
            )
        return {"message": f"{len(registry)} dispositivi Home Assistant letti."}

    def link_client(self, data):
        instance, key, target = ha.instance(), data["key"], data["target"]
        with self.connect(write=True) as db:
            registry = self.record_rows(db, "ha").get(instance, [])
            if target and not any(d["id"] == target for d in registry):
                raise ValueError("Dispositivo Home Assistant sconosciuto.")
            if not db.execute("SELECT 1 FROM clients WHERE id=?", (key,)).fetchone():
                raise ValueError("Client sconosciuto.")
            db.execute("UPDATE clients SET permanent=1, changed_at=? WHERE id=?", (now(), key))
            db.execute(
                "INSERT OR REPLACE INTO ha_associations VALUES (?,?,?,'user',?)",
                (instance, key, target, now()),
            )
        return {"message": "Associazione salvata."}

    def set_client_parent(self, data):
        key, parent = data["key"], data["parent"]
        medium = data.get("medium")
        if medium not in (None, "", "wired", "wifi"):
            raise ValueError("Tipo di collegamento del client non valido.")
        with self.connect(write=True) as db:
            if not db.execute("SELECT 1 FROM clients WHERE id=?", (key,)).fetchone():
                raise ValueError("Client sconosciuto.")
            if parent:
                if parent not in self.apparatus(db):
                    raise ValueError("Apparato di rete sconosciuto.")
                self.put_record(db, "client-parent", key, {"apparatus": parent, "medium": medium or None})
                db.execute("DELETE FROM records WHERE kind=? AND id=?", (ABSENCE, key))
            else:
                db.execute("DELETE FROM records WHERE kind='client-parent' AND id=?", (key,))
        return {"message": "Collegamento del client salvato."}

    def set_client_label(self, data):
        value = data["label"]
        if not isinstance(value, str):
            raise ValueError("Inserire una tag di testo.")
        label = value.strip()
        if len(label) > 80 or (label and not label.isprintable()):
            raise ValueError("La tag può contenere fino a 80 caratteri su una riga.")
        with self.connect(write=True) as db:
            row = db.execute("SELECT mac FROM interfaces WHERE client=?", (data["key"],)).fetchone()
            if not row:
                raise ValueError("Il client deve avere un indirizzo MAC.")
            if label:
                self.put_record(db, "client-label", row["mac"], {"label": label})
                db.execute(
                    "UPDATE clients SET permanent=1, changed_at=? WHERE id=?",
                    (now(), data["key"]),
                )
            else:
                db.execute("DELETE FROM records WHERE kind='client-label' AND id=?", (row["mac"],))
        return {"message": "Tag del client salvata."}

    def forget_client(self, data):
        if data.get("confirm") is not True:
            raise ValueError("Confermare l’eliminazione del client dall’inventario.")
        key = data["key"]
        with self.connect(write=True) as db:
            clients = [client for client in self.read_state(db)["devices"] if client["key"] == key]
            if not clients:
                raise ValueError("Client non presente nell’inventario.")
            macs = {row[0] for row in db.execute("SELECT mac FROM interfaces WHERE client=?", (key,))}
            if any(not client["can_forget"] for client in clients) or macs - {c["mac"] for c in clients}:
                raise ValueError("Il client ha ancora riferimenti di rete, prenotazioni o associazioni attive.")
            self.delete_client(db, key, macs)
        return {"message": "Client eliminato dall’inventario."}

    @staticmethod
    def delete_client(db, key, macs):
        for mac in macs:
            db.execute("DELETE FROM observation_heads WHERE mac=?", (mac,))
            db.execute("DELETE FROM observations WHERE mac=?", (mac,))
            db.execute("DELETE FROM records WHERE kind='client-label' AND id=?", (mac,))
        db.execute("DELETE FROM interfaces WHERE client=?", (key,))
        db.execute("DELETE FROM ha_associations WHERE client=?", (key,))
        db.execute(
            "DELETE FROM records WHERE id=? AND kind IN ('client-icon','client-parent','client-ping',?)",
            (key, ABSENCE),
        )
        db.execute("DELETE FROM clients WHERE id=?", (key,))

    def update_clients(self, data):
        keys = data["keys"]
        category = data.get("category")
        icon = normalize_icon_name(data.get("icon"))
        if "icon" in data and data["icon"] not in (None, "") and (
            icon is None or icon_path(icon) is None
        ):
            raise ValueError("Selezionare un’icona MDI disponibile.")
        if (
            not isinstance(keys, list)
            or not keys
            or (category is not None and category not in CATEGORIES)
        ):
            raise ValueError("Selezionare almeno un client e una categoria valida.")
        with self.connect(write=True) as db:
            for key in set(keys):
                changed = db.execute(
                    "UPDATE clients SET permanent=1, category=coalesce(?,category), changed_at=? WHERE id=?",
                    (category, now(), key),
                )
                if not changed.rowcount:
                    raise ValueError("Client sconosciuto.")
                if "icon" in data:
                    if icon:
                        self.put_record(db, "client-icon", key, {"icon": icon})
                    else:
                        db.execute("DELETE FROM records WHERE kind='client-icon' AND id=?", (key,))
        return {"message": "Client salvati nell’inventario permanente."}

    def dispatch(self, action, data):
        if action not in OPERATION_LABELS:
            return self.execute(action, data, lambda *_: None)
        label = OPERATION_LABELS[action]
        if action in PREVIEW_ACTIONS and not data.get("confirm"):
            label = f"Anteprima · {label}"
        kind = "write" if action == "device-reboot" or (
            action in PREVIEW_ACTIONS and data.get("confirm")
        ) else "read"
        address = data.get("host")
        profile = self.rows("profiles").get(address, {}) if isinstance(address, str) else {}
        target = "Home Assistant" if action == "sync-ha" else profile.get("label") or (
            str(data.get("label", "Apparato"))[:80] if action == "test-profile" else "Apparato"
        )
        key = self.operations.enqueue(kind, label, target)
        with self.operations.run(key) as progress:
            return self.execute(action, data, progress)

    def execute(self, action, data, progress):
        if action == "sync-ha":
            with self.ha_lock:
                progress("Lettura registri e associazioni")
                return self.sync_ha()
        if action in {"device-refresh", "collect"}:
            p = self.rows("profiles").get(data["host"])
            if not p:
                raise ValueError("Apparato sconosciuto.")
            if p["vendor"] in SERVER_DRIVERS:
                raise ValueError("La raccolta apparati non è disponibile per questo server.")
            self.queue_collection(p)
            return {"message": "Raccolta avviata."}
        with self.lock:
            if action == "schedule-settings":
                return self.set_schedule(data)
            if action == "profile":
                return self.profile(data)
            if action == "test-profile":
                progress("Controllo credenziali e capacità")
                return self.test_profile(data)
            if action == "desktop-profiles":
                if os.name != "nt":
                    raise ValueError("Import disponibile su Windows.")
                existing = self.rows("profiles")
                count = 0
                for device in AppSettings.load().switches:
                    if device.host not in existing:
                        self.profile(
                            dict(
                                host=device.host,
                                label=device.label,
                                username=device.username,
                                vendor=device.vendor,
                                scheme="http",
                            ),
                            imported=True,
                        )
                        existing[device.host] = True
                        count += 1
                return {
                    "message": f"Importati {count} profili. Verificare collegamenti e credenziali."
                }
            if action == "host-link":
                with self.connect(write=True) as db:
                    parent, medium = data.get("parent"), data.get("medium")
                    profiles = self.apparatus(db)
                    address = db.execute("SELECT address FROM local_host WHERE id='local'").fetchone()[0]
                    child = self.local_server(address, profiles) or "local"
                    if parent and (
                        parent not in profiles or medium not in {"wired", "wifi"}
                    ):
                        raise ValueError(
                            "Selezionare un apparato a monte e il tipo di collegamento."
                        )
                    port = configured_port(data.get("parent_port")) if parent and medium == "wired" else None
                    if child in profiles:
                        profiles[child].update(parent=parent, medium=medium)
                        self.validate_topology(profiles)
                    self.set_edge(db, child, parent, medium, parent_port=port)
                return {"message": "Collegamento host salvato."}
            if action == "link":
                return self.link_client(data)
            if action == "client-parent":
                return self.set_client_parent(data)
            if action == "client-label":
                return self.set_client_label(data)
            if action == "client-forget":
                return self.forget_client(data)
            if action == "clients":
                return self.update_clients(data)
            if action == "backup":
                with self.connect() as db:
                    row = db.execute(
                        "SELECT data FROM records WHERE kind='backup' AND id=?", (data["key"],)
                    ).fetchone()
                if row is None:
                    raise ValueError("Copia non trovata.")
                return dhcp.public_copy(json.loads(row[0]))
            if action == "snapshot-export":
                with self.connect() as db:
                    row = db.execute(
                        "SELECT * FROM configuration_history WHERE device=? AND version=?",
                        (data["id"], data["version"]),
                    ).fetchone()
                    if not row:
                        raise ValueError("Snapshot non trovato.")
                    return {**dict(row), "payload": dhcp.public_copy(json.loads(row["payload"]))}
            p = self.rows("profiles").get(data["host"])
            if not p:
                raise ValueError("Apparato sconosciuto.")
            if p["vendor"] in SERVER_DRIVERS and action != "remove-profile":
                raise ValueError("Operazione non disponibile per questo server.")
            if action == "device-settings":
                return self.write_device_settings(p, data, progress)
            if action in {"device-reboot", "wifi-key"}:
                if data.get("id") != p["id"]:
                    raise ValueError("Il profilo dell’apparato è cambiato. Selezionalo di nuovo.")
                spec = ROUTER_CLIENTS.get(p["vendor"])
                method = "schedule_reboot" if action == "device-reboot" else "get_wifi_network"
                if not spec or not hasattr(spec.client_cls, method):
                    raise ValueError("Operazione non disponibile per questo apparato.")
                if action == "device-reboot":
                    if data.get("confirm") is not True:
                        raise ValueError("Confermare il riavvio dell’apparato.")
                    with self.router(p) as client:
                        progress("Invio richiesta di riavvio")
                        result = client.schedule_reboot()
                    if result.get("requested") is True:
                        return {"message": "Richiesta di riavvio inviata all’apparato."}
                    if not result.get("rebootTime"):
                        raise ValueError("L’apparato non ha confermato il riavvio.")
                    return {"message": "Riavvio programmato sull’apparato."}
                with self.router(p) as client:
                    progress("Lettura configurazione Wi-Fi")
                    network = client.get_wifi_network(data["radio"])
                if not network or network["ssid"] != data["ssid"] or not network.get("password"):
                    raise ValueError("Password Wi-Fi non disponibile. Rileggere la configurazione.")
                return {"password": network["password"]}
            if action == "remove-profile":
                return self.remove_profile(p, data.get("children", {}))
            if action == "refresh":
                result = self.refresh(
                    p, lambda done, total, step: progress(
                        "Lettura interfacce" if step == "vlans" else step, done, total
                    )
                )
                if result["phase"] == "error":
                    raise ValueError(result["message"])
                return result
            if action == "vlans":
                return self.read_vlans(p)
            if action == "export":
                with self.router(p) as client:
                    progress("Lettura profilo DHCP")
                    return dhcp.export_profile(p, *dhcp.read_state(client))
            return self.write(p, action, data, progress)
