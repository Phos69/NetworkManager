"""Validation of the settings edited in the device inspector."""

import hmac
import json
from dataclasses import replace
from ipaddress import IPv4Address, IPv4Network
from time import sleep

from ..clients import LoginError, SessionError
from ..clients.registry import ROUTER_CLIENTS
from . import dhcp, presence
from .collection import config_payload
from .inventory import digest, encode, now


def read_ip_settings(cfg, lan):
    if lan is None:
        raise ValueError("Leggere le impostazioni LAN prima di modificarle.")
    return dict(ip=lan.ipaddr, subnet=lan.subnetmask, dns=cfg.raw.get("lan_dns") or cfg.primary_dns)


def ip_settings(cfg, lan, data):
    before = read_ip_settings(cfg, lan)
    ip = IPv4Address(data["ip"])
    network = IPv4Network((str(ip), data["subnet"]), strict=False)
    if ip in {network.network_address, network.broadcast_address} or (
        ip.is_multicast or ip.is_unspecified or ip.is_loopback or ip.is_link_local
    ):
        raise ValueError("Indirizzo IPv4 non valido per un apparato LAN.")
    dns = str(IPv4Address(data["dns"])) if data["dns"] else ""
    if not dns:
        dns = str(ip)
    if before["dns"] == lan.ipaddr and dns == lan.ipaddr:
        dns = str(ip)
    after = dict(ip=str(ip), subnet=str(network.netmask), dns=dns)
    if cfg.enable:
        try:
            start, end = IPv4Address(cfg.start_ip), IPv4Address(cfg.end_ip)
            if start not in network or end not in network or start <= ip <= end:
                raise ValueError
        except ValueError as exc:
            raise ValueError(
                "Il pool DHCP deve appartenere alla nuova subnet e non includere l’IP LAN."
            ) from exc
    return before, after


def dhcp_settings(cfg, lan, data):
    enabled = data["enabled"]
    if not isinstance(enabled, bool):
        raise ValueError("Stato DHCP non valido.")
    before = dict(enable=cfg.enable, start_ip=cfg.start_ip, end_ip=cfg.end_ip)
    if not enabled and not data["start_ip"] and not data["end_ip"]:
        return before, dict(before, enable=enabled)
    start, end = dhcp.usable(data["start_ip"], lan), dhcp.usable(data["end_ip"], lan)
    if start > end or start <= IPv4Address(lan.ipaddr) <= end:
        raise ValueError("Il pool DHCP deve essere ordinato ed escludere l’IP LAN dell’apparato.")
    return before, dict(enable=enabled, start_ip=str(start), end_ip=str(end))


def wifi_settings(current, data):
    values = {}
    if "enabled" in data:
        if not isinstance(data["enabled"], bool):
            raise ValueError("Stato Wi-Fi non valido.")
        values["enabled"] = data["enabled"]
    if "ssid" in data:
        ssid = data["ssid"]
        if not isinstance(ssid, str) or not ssid.strip() or len(ssid.encode("utf-8")) > 32:
            raise ValueError("L’SSID deve contenere da 1 a 32 byte.")
        values["ssid"] = ssid
    if "channel" in data:
        channel = str(data["channel"]).strip().lower()
        if channel != "auto" and (
            not channel.isascii() or not channel.isdecimal() or not 1 <= int(channel) <= 233
        ):
            raise ValueError("Selezionare un canale Wi-Fi valido o Automatico.")
        values["channel"] = channel
    if data.get("password"):
        password = data["password"]
        if not isinstance(password, str) or not 8 <= len(password.encode("utf-8")) <= 63:
            raise ValueError("La password Wi-Fi deve contenere da 8 a 63 byte.")
        values["password"] = password
    before = {key: current.get(key) for key in values}
    return before, values


def editable_sections(profile):
    spec = ROUTER_CLIENTS.get(profile["vendor"])
    if not spec:
        return []
    driver = spec.client_cls
    sections = ["dhcp"] if driver.supports_dhcp_config_write else []
    if driver.supports_lan_gateway_config:
        sections.append("ip")
    if hasattr(driver, "set_wifi_network"):
        sections.append("wifi")
    return sections


class MoveUnverified(ValueError):
    """The candidate address cannot yet be associated with the original apparatus."""


class Settings:
    def check_address_available(self, p, address, client):
        with self.connect() as db:
            profiles = self.apparatus(db)
            host = db.execute("SELECT address FROM local_host WHERE id='local'").fetchone()
            assigned = any(
                device["host"] == address for device in profiles.values() if device["id"] != p["id"]
            )
            assigned |= bool(host and host[0] == address)
            assigned |= any(
                other != p["id"] and pending["after"]["ip"] == address
                for other, pending in self.record_rows(db, "lan-move").items()
            )
            readings = self.last_readings(db, valid_only=True)
            assigned |= any(
                address in fields.get("ips", ())
                for (device, cap), reading in readings.items()
                if device in profiles and cap == "leases"
                for (payload,) in db.execute(
                    "SELECT payload FROM observations WHERE reading=?", (reading["id"],)
                )
                for fields in [json.loads(payload)]
            )
            assigned |= any(
                r.get("ip") == address
                for device in profiles
                for r in self.read_payload(readings, device, "reservations") or []
            )
        if not assigned:
            entries = [*client.get_leases(), *client.get_static_reservations()[0]]
            assigned = any(address in entry.ip.replace(",", " ").split() for entry in entries)
        if assigned or presence.occupied(address):
            raise ValueError(f"{address} risulta già assegnato a un apparato o client.")

    def write_device_settings(self, p, data, progress=lambda *_: None):
        section = data["section"]
        if data.get("id") != p["id"] or section not in editable_sections(p):
            raise ValueError("La modifica non è disponibile per questo apparato.")
        if self.rows("lan-move").get(p["id"]):
            raise ValueError("Un cambio di IP è in attesa di verifica. Leggere la configurazione.")
        values = data["values"]
        commit = data.get("confirm")
        move = None
        radio = data.get("radio")
        with self.router(p) as client:
            progress("Lettura configurazione attuale")
            if section == "wifi":
                current = client.get_wifi_network(radio)
                if not current:
                    raise ValueError(
                        "Leggere la configurazione Wi-Fi della radio prima di modificarla."
                    )
                before, after = wifi_settings(current, values)
            else:
                cfg, lan, _ = client.get_dhcp_config()
                before, after = (ip_settings if section == "ip" else dhcp_settings)(
                    cfg, lan, values
                )
                if section == "ip" and after["ip"] != before["ip"]:
                    if lan.ipaddr != p["host"]:
                        raise ValueError(
                            "L’IP di gestione non coincide con l’IP LAN letto dall’apparato."
                        )
                    self.check_address_available(p, after["ip"], client)
                    identity = client.get_device_identity()
                    if not identity:
                        raise ValueError(
                            "Il firmware non espone un identificativo verificabile per il cambio IP."
                        )
                    move = dict(before=before, after=after, identity=digest(identity))
            updates = {key: value for key, value in after.items() if value != before[key]}
            signature = hmac.digest(
                self.settings_key,
                encode([p, section, radio, before, after, move]).encode(),
                "sha256",
            ).hex()
            changes = [
                dict(
                    kind=section,
                    field=key,
                    before=("••••••••" if before[key] else None)
                    if key == "password"
                    else before[key],
                    after="•••••••• (nuova)" if key == "password" else value,
                )
                for key, value in updates.items()
            ]
            if not commit:
                return dict(changes=changes, confirm=signature)
            self.check_confirmation(commit, signature)
            if not changes:
                return dict(message="L’apparato ha già la configurazione richiesta.")
            progress("Applicazione e verifica delle impostazioni")
            if section == "wifi":
                client.set_wifi_network(radio, updates)
            elif section == "dhcp":
                updated = replace(cfg, **updates)
                client.set_dhcp_config(updated)
                read, _, _ = client.get_dhcp_config()
                if any(getattr(read, key) != value for key, value in updates.items()):
                    raise ValueError("Il firmware non ha confermato le modifiche DHCP.")
            else:
                gateway = dict(ipaddr=after["ip"], subnetmask=after["subnet"])
                updated = replace(cfg, primary_dns=after["dns"], raw=dict(cfg.raw, gateway=gateway))
                if move:
                    self.save("lan-move", p["id"], move)
                try:
                    client.set_dhcp_config(updated)
                except SessionError:
                    if not move:
                        raise
                    # Moving the address can close the connection during the write.
                if not move:
                    read, current_lan, _ = client.get_dhcp_config()
                    if read_ip_settings(read, current_lan) != after:
                        raise ValueError("Il firmware non ha confermato le impostazioni IP.")
        if move:
            progress("Verifica del nuovo indirizzo")
            p = self.verify_lan_move(p, move, attempts=3)
        self.queue_collection(p)
        return {"message": "Configurazione riletta e verificata sull’apparato."}

    def verify_lan_move(self, p, move, *, attempts=1):
        target = dict(p, host=move["after"]["ip"])
        for attempt in range(attempts):
            if attempt:
                sleep(1)
            try:
                with self.router(target, timeout=3) as client:
                    identity = client.get_device_identity()
                    if not identity:
                        continue
                    if digest(identity) != move["identity"]:
                        raise MoveUnverified(
                            "Al nuovo IP risponde un apparato con un identificativo diverso."
                        )
                    cfg, lan, _ = client.get_dhcp_config()
                    if lan and read_ip_settings(cfg, lan) == move["after"]:
                        self.record_lan_move(p, target, cfg, lan)
                        return target
            except (LoginError, SessionError):
                continue
        raise MoveUnverified(
            f"Impossibile verificare l’apparato a {target['host']}. "
            "La mappa conserva il vecchio IP. Usa Leggi configurazione per riprovare."
        )

    def resume_lan_move(self, p, move):
        try:
            return self.verify_lan_move(p, move)
        except MoveUnverified as error:
            try:
                with self.router(p, timeout=3) as client:
                    cfg, lan, _ = client.get_dhcp_config()
                    if not (
                        lan
                        and lan.ipaddr == p["host"]
                        and digest(client.get_device_identity()) == move["identity"]
                    ):
                        raise error
            except (LoginError, SessionError):
                raise error from None
            # An authenticated reading at the original address confirms the device stayed there.
            with self.connect(write=True) as db:
                db.execute("DELETE FROM records WHERE kind='lan-move' AND id=?", (p["id"],))
            return p

    def record_lan_move(self, p, target, cfg, lan):
        with self.connect(write=True) as db:
            profiles = self.apparatus(db)
            key = p["id"]
            if profiles.get(key) != p or any(
                item["host"] == target["host"] for other, item in profiles.items() if other != key
            ):
                raise ValueError(
                    "Il profilo o l’assegnazione dell’IP è cambiata durante la verifica."
                )
            stored = json.loads(
                db.execute("SELECT profile FROM apparatus WHERE id=?", (key,)).fetchone()[0]
            )
            stored["host"] = target["host"]
            db.execute(
                "UPDATE apparatus SET profile=?,changed_at=? WHERE id=?",
                (encode(stored), now(), key),
            )
            self.record_reading(db, key, p["vendor"], "dhcp", "ok", config_payload(cfg, lan))
            snapshot = self.record_rows(db, "snapshot").get(p["host"])
            if snapshot:
                self.put_record(
                    db,
                    "snapshot",
                    target["host"],
                    dict(snapshot, gateway=config_payload(cfg, lan)["gateway"], time=now()),
                )
            db.execute(
                "DELETE FROM records WHERE id=? AND kind IN ('snapshot','status','vlans')",
                (p["host"],),
            )
            db.execute("DELETE FROM records WHERE kind='lan-move' AND id=?", (key,))
            self.update_host_address(db, dict(profiles, **{key: target}))
            if self.credential_store and p.get("remember_credentials"):
                secret = self.credential_store.for_profile(p)
                if secret:
                    self.credential_store.save(target, secret)
