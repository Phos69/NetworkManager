"""Build an aggregated view of devices seen across configured network switches."""
from __future__ import annotations

import ipaddress
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .app_config import SwitchProfileSettings
from .clients import RouterAddress
from .clients.registry import make_client, vendor_label
from .devices.models import (
    DHCP_STATUS_DYNAMIC,
    DHCP_STATUS_RESERVED,
    DHCP_STATUS_STATIC,
    NetworkDevice,
    normalize_kind,
)
from .models import DhcpConfig, DhcpLease, LanGateway, StaticReservation

NETWORK_MAP_CACHE_VERSION = 1
NETWORK_MAP_CACHE_FILE: Path | None = None


@dataclass
class SwitchSnapshot:
    profile_id: str
    profile_label: str
    host: str
    vendor: str
    vendor_label: str = ""
    gateway: LanGateway | None = None
    dhcp_config: DhcpConfig | None = None
    leases: list[DhcpLease] = field(default_factory=list)
    reservations: list[StaticReservation] = field(default_factory=list)
    source: str = "live"
    error: str = ""
    collected_at: str = ""


@dataclass
class NetworkMapRecord:
    key: str
    name: str = ""
    ip: str = ""
    mac: str = ""
    all_ips: list[str] = field(default_factory=list)
    switch_labels: list[str] = field(default_factory=list)
    switch_hosts: list[str] = field(default_factory=list)
    interface_type: str = ""
    ssid: str = ""
    radio: str = ""
    port: str = ""
    dhcp_status: str = ""
    roles: list[str] = field(default_factory=list)
    persistent: bool = False
    sources: list[str] = field(default_factory=list)
    last_seen: str = ""
    lease_remaining: str = ""
    connected_time: str = ""
    speed: str = ""
    device_id: str = ""
    icon: str = ""
    kind: str = ""
    url: str = ""
    hostname: str = ""
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "NetworkMapRecord":
        return cls(
            key=str(data.get("key") or ""),
            name=str(data.get("name") or ""),
            ip=str(data.get("ip") or ""),
            mac=str(data.get("mac") or ""),
            all_ips=_string_list(data.get("all_ips")),
            switch_labels=_string_list(data.get("switch_labels")),
            switch_hosts=_string_list(data.get("switch_hosts")),
            interface_type=str(data.get("interface_type") or ""),
            ssid=str(data.get("ssid") or ""),
            radio=str(data.get("radio") or ""),
            port=str(data.get("port") or ""),
            dhcp_status=str(data.get("dhcp_status") or ""),
            roles=_string_list(data.get("roles")),
            persistent=bool(data.get("persistent")),
            sources=_string_list(data.get("sources")),
            last_seen=str(data.get("last_seen") or ""),
            lease_remaining=str(data.get("lease_remaining") or ""),
            connected_time=str(data.get("connected_time") or ""),
            speed=str(data.get("speed") or ""),
            device_id=str(data.get("device_id") or ""),
            icon=str(data.get("icon") or ""),
            kind=str(data.get("kind") or ""),
            url=str(data.get("url") or ""),
            hostname=str(data.get("hostname") or ""),
            warnings=_string_list(data.get("warnings")),
        )


@dataclass
class NetworkMapSnapshot:
    records: list[NetworkMapRecord] = field(default_factory=list)
    collected_at: str = ""
    warnings: list[str] = field(default_factory=list)
    sources: list[dict[str, str]] = field(default_factory=list)


def collect_switch_snapshot(
    profile: SwitchProfileSettings,
    *,
    password: str | None = None,
) -> SwitchSnapshot:
    """Read one configured switch without mutating router state."""
    collected_at = _now_iso()
    snapshot = SwitchSnapshot(
        profile_id=profile.id,
        profile_label=profile.label,
        host=profile.host,
        vendor=profile.vendor,
        vendor_label=vendor_label(profile.vendor),
        collected_at=collected_at,
    )
    if not password:
        snapshot.source = "missing_credentials"
        snapshot.error = "Credenziali salvate mancanti."
        return snapshot

    client = make_client(profile.vendor, RouterAddress(host=profile.host))
    try:
        client.login(profile.username, password)
    except Exception as exc:
        snapshot.error = str(exc)
        return snapshot

    errors: list[str] = []
    try:
        cfg, gateway, _token = client.get_dhcp_config()
    except Exception as exc:
        errors.append(f"config DHCP: {exc}")
    else:
        snapshot.gateway = gateway
        snapshot.dhcp_config = cfg

    try:
        reservations, _csrf = client.get_static_reservations()
    except Exception as exc:
        errors.append(f"prenotazioni: {exc}")
    else:
        snapshot.reservations = list(reservations)

    try:
        leases = client.get_leases()
    except Exception as exc:
        errors.append(f"lease: {exc}")
    else:
        snapshot.leases = list(leases)

    try:
        client.logout()
    except Exception:
        pass

    snapshot.error = "; ".join(errors)
    return snapshot


def build_network_map(
    devices: list[NetworkDevice],
    switch_snapshots: list[SwitchSnapshot],
    *,
    cached_records: list[NetworkMapRecord] | None = None,
    warnings: list[str] | None = None,
    now: str | None = None,
) -> NetworkMapSnapshot:
    collected_at = now or _now_iso()
    records: dict[str, NetworkMapRecord] = {}
    out_warnings = list(warnings or [])
    source_rows: list[dict[str, str]] = []

    for cached in cached_records or []:
        if not cached.persistent:
            continue
        records[cached.key] = NetworkMapRecord.from_dict(cached.to_dict())
        _add_unique(records[cached.key].sources, "cache")

    for device in devices:
        record = _record(records, device.mac or "", device.ip)
        record.persistent = True
        record.device_id = device.id
        record.name = device.name or record.name
        record.ip = device.ip or record.ip
        record.mac = device.mac or record.mac
        record.icon = device.icon or record.icon
        record.kind = normalize_kind(device.kind)
        record.url = device.url or record.url
        record.dhcp_status = device.dhcp_status or record.dhcp_status
        _add_ip(record, device.ip)
        _add_unique(record.sources, "device")

    for snapshot in switch_snapshots:
        source_rows.append(
            {
                "id": snapshot.profile_id,
                "label": snapshot.profile_label,
                "host": snapshot.host,
                "source": snapshot.source,
                "status": "error" if snapshot.error else "ok",
                "detail": snapshot.error,
            }
        )
        if snapshot.error:
            out_warnings.append(f"{snapshot.profile_label}: {snapshot.error}")

        if snapshot.gateway is not None:
            record = _record(records, "", snapshot.gateway.ipaddr)
            _touch_switch(record, snapshot)
            _add_role(record, "gateway")
            if snapshot.dhcp_config is not None and snapshot.dhcp_config.enable:
                _add_role(record, "dhcp_server")
            if not record.name:
                record.name = snapshot.profile_label
            if not record.ip:
                record.ip = snapshot.gateway.ipaddr
            _add_ip(record, snapshot.gateway.ipaddr)
            _add_unique(record.sources, "gateway")

        for reservation in snapshot.reservations:
            record = _record(records, reservation.mac, reservation.ip)
            record.persistent = True
            record.mac = reservation.mac or record.mac
            record.ip = reservation.ip or record.ip
            record.hostname = reservation.hostname or record.hostname
            if not record.name:
                record.name = reservation.hostname or f"Reserved {reservation.ip}"
            _add_ip(record, reservation.ip)
            _touch_switch(record, snapshot)
            _add_unique(record.sources, "reservation")
            if reservation.enable:
                _add_role(record, "reserved")
                record.dhcp_status = DHCP_STATUS_RESERVED
            else:
                _add_role(record, "reservation_disabled")

        for lease in snapshot.leases:
            record = _record(records, lease.mac, _primary_ip(lease.ip))
            record.mac = lease.mac or record.mac
            if not record.name:
                record.name = lease.hostname or f"Device {_primary_ip(lease.ip)}"
            record.hostname = lease.hostname or record.hostname
            for ip in _ips_from_text(lease.ip):
                _add_ip(record, ip)
            if _primary_ip(lease.ip) and not record.ip:
                record.ip = _primary_ip(lease.ip)
            _touch_switch(record, snapshot)
            _add_unique(record.sources, "lease")
            _merge_live_fields(record, lease)
            record.last_seen = collected_at
            low_source = f"{lease.address_source} {lease.raw.get('LeaseType', '')}".lower()
            if "dhcp" in low_source:
                _add_role(record, "dhcp_client")
                if record.dhcp_status != DHCP_STATUS_RESERVED:
                    record.dhcp_status = DHCP_STATUS_DYNAMIC
            elif "static" in low_source:
                _add_role(record, "static")
                if not record.dhcp_status:
                    record.dhcp_status = DHCP_STATUS_STATIC

    for record in records.values():
        if record.persistent and not record.dhcp_status:
            record.dhcp_status = DHCP_STATUS_STATIC
        if record.persistent and not record.roles:
            _add_role(record, "static")
        if not record.ip and record.all_ips:
            record.ip = record.all_ips[0]

    _add_ip_conflict_warnings(records, out_warnings)
    ordered = sorted(
        records.values(),
        key=lambda item: (
            not item.persistent,
            _ip_sort_key(item.ip),
            item.name.casefold(),
            item.key,
        ),
    )
    return NetworkMapSnapshot(
        records=ordered,
        collected_at=collected_at,
        warnings=_dedupe(out_warnings),
        sources=source_rows,
    )


def network_map_cache_path() -> Path:
    if NETWORK_MAP_CACHE_FILE is not None:
        return NETWORK_MAP_CACHE_FILE
    return _network_manager_data_dir() / "network_map_cache.json"


def load_network_map_cache(path: Path | None = None) -> NetworkMapSnapshot:
    target = path or network_map_cache_path()
    if not target.exists():
        return NetworkMapSnapshot()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if data.get("version") != NETWORK_MAP_CACHE_VERSION:
            return NetworkMapSnapshot(
                warnings=[f"network map cache version unsupported: {data.get('version')}"]
            )
        raw_records = data.get("records", [])
        if not isinstance(raw_records, list):
            raise ValueError("records must be a list")
        records = [
            NetworkMapRecord.from_dict(item)
            for item in raw_records
            if isinstance(item, dict)
        ]
        return NetworkMapSnapshot(
            records=records,
            collected_at=str(data.get("collected_at") or ""),
        )
    except Exception as exc:
        return NetworkMapSnapshot(warnings=[f"network map cache ignored: {exc}"])


def save_network_map_cache(
    snapshot: NetworkMapSnapshot,
    path: Path | None = None,
) -> Path:
    target = path or network_map_cache_path()
    records = [record.to_dict() for record in snapshot.records if record.persistent]
    _atomic_write_json(
        target,
        {
            "version": NETWORK_MAP_CACHE_VERSION,
            "collected_at": snapshot.collected_at,
            "records": records,
        },
    )
    return target


def _record(records: dict[str, NetworkMapRecord], mac: str, ip: str) -> NetworkMapRecord:
    key = _record_key(mac, ip)
    existing = records.get(key)
    if existing is not None:
        return existing
    primary_ip = _primary_ip(ip)
    fallback_key = f"ip:{primary_ip}"
    if key.startswith("mac:") and primary_ip and fallback_key in records:
        item = records.pop(fallback_key)
        item.key = key
        item.mac = _normalize_mac(mac)
        records[key] = item
        return item
    item = NetworkMapRecord(key=key, mac=_normalize_mac(mac), ip=_primary_ip(ip))
    records[key] = item
    return item


def _record_key(mac: str, ip: str) -> str:
    mac_key = _mac_key(mac)
    if mac_key:
        return f"mac:{mac_key}"
    primary_ip = _primary_ip(ip)
    return f"ip:{primary_ip or 'unknown'}"


def _touch_switch(record: NetworkMapRecord, snapshot: SwitchSnapshot) -> None:
    _add_unique(record.switch_labels, snapshot.profile_label)
    _add_unique(record.switch_hosts, snapshot.host)


def _merge_live_fields(record: NetworkMapRecord, lease: DhcpLease) -> None:
    record.interface_type = lease.interface_type or record.interface_type
    record.ssid = lease.ssid or record.ssid
    record.radio = lease.radio or record.radio
    record.port = lease.port or record.port
    record.lease_remaining = lease.lease_remaining or record.lease_remaining
    record.connected_time = lease.connected_time or record.connected_time
    record.speed = lease.speed or record.speed


def _add_role(record: NetworkMapRecord, role: str) -> None:
    _add_unique(record.roles, role)


def _add_ip(record: NetworkMapRecord, ip: str) -> None:
    for item in _ips_from_text(ip):
        _add_unique(record.all_ips, item)
        if not record.ip:
            record.ip = item


def _add_unique(items: list[str], value: str) -> None:
    text = str(value or "").strip()
    if text and text not in items:
        items.append(text)


def _add_ip_conflict_warnings(
    records: dict[str, NetworkMapRecord],
    warnings: list[str],
) -> None:
    by_ip: dict[str, list[NetworkMapRecord]] = {}
    for record in records.values():
        for ip in record.all_ips or ([record.ip] if record.ip else []):
            by_ip.setdefault(ip, []).append(record)
    for ip, matches in by_ip.items():
        keys = {item.key for item in matches}
        if len(keys) > 1:
            warnings.append(f"IP {ip} presente su piu' record: {', '.join(sorted(keys))}")
            for item in matches:
                _add_unique(item.warnings, f"IP condiviso: {ip}")


def _mac_key(mac: str | None) -> str:
    if not mac:
        return ""
    return "".join(ch for ch in str(mac) if ch in "0123456789abcdefABCDEF").upper()


def _normalize_mac(mac: str | None) -> str:
    key = _mac_key(mac)
    if len(key) != 12:
        return str(mac or "").strip()
    return ":".join(key[index : index + 2] for index in range(0, 12, 2))


def _ips_from_text(value: str) -> list[str]:
    out: list[str] = []
    for token in str(value or "").replace(",", " ").split():
        try:
            ip = str(ipaddress.IPv4Address(token))
        except ValueError:
            continue
        _add_unique(out, ip)
    return out


def _primary_ip(value: str) -> str:
    ips = _ips_from_text(value)
    return ips[0] if ips else ""


def _ip_sort_key(value: str) -> int:
    try:
        return int(ipaddress.IPv4Address(value))
    except ValueError:
        return 2**32


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item or "").strip()]


def _dedupe(items: list[str]) -> list[str]:
    out: list[str] = []
    for item in items:
        _add_unique(out, item)
    return out


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _network_manager_data_dir() -> Path:
    root = os.environ.get("APPDATA")
    base = Path(root) if root else Path.home() / ".config"
    path = base / "Network_Manager"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.stem}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
