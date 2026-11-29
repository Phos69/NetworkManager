"""DHCP profile upload/download helpers."""
from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .clients import RouterAddress, RouterClientBase, SessionError
from .clients.registry import make_client
from .models import DhcpConfig, LanGateway, StaticReservation


@dataclass(frozen=True)
class RouterCredentials:
    vendor: str
    host: str
    username: str
    password: str
    scheme: str = "http"

    @property
    def address(self) -> RouterAddress:
        return RouterAddress(host=self.host, scheme=self.scheme)


@dataclass(frozen=True)
class DhcpMigrationResult:
    backup_path: Path | None
    source_host: str
    target_host: str
    added_reservations: int
    modified_reservations: int
    unchanged_reservations: int
    skipped_disabled_reservations: int
    source_disabled: bool


ClientFactory = Callable[[str, RouterAddress], RouterClientBase]
ProgressCallback = Callable[[int, str], None]

_MAC_SEP_RE = re.compile(r"[^0-9A-Fa-f]")


def _settings_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    p = Path(base) / "Network_Manager" / "dhcp_backups"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _profile_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    p = Path(base) / "Network_Manager" / "dhcp_profiles"
    p.mkdir(parents=True, exist_ok=True)
    return p


@dataclass
class DhcpProfile:
    name: str
    created_at: str
    source: dict[str, str]
    dhcp_config: DhcpConfig
    gateway: LanGateway | None
    static_reservations: list[StaticReservation]


def _safe_host(host: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", host).strip("_") or "router"


def _emit(progress: ProgressCallback | None, value: int, message: str) -> None:
    if progress is not None:
        progress(max(0, min(100, value)), message)


def _normalize_mac(mac: str) -> str:
    cleaned = _MAC_SEP_RE.sub("", mac).upper()
    if len(cleaned) != 12:
        return mac.strip().upper()
    return ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))


def _profile_name(source: RouterCredentials) -> str:
    return f"{source.vendor}_{_safe_host(source.host)}"


def _cfg_for_target(profile: DhcpProfile, target_client: RouterClientBase) -> DhcpConfig:
    raw = dict(profile.dhcp_config.raw or {})
    if profile.gateway and getattr(target_client, "supports_lan_gateway_config", False):
        raw["gateway"] = asdict(profile.gateway)
    return replace(profile.dhcp_config, enable=True, raw=raw)


def _target_after_lan_change(
    target: RouterCredentials,
    profile: DhcpProfile,
    target_client: RouterClientBase,
) -> RouterCredentials:
    if (
        profile.gateway
        and getattr(target_client, "supports_lan_gateway_config", False)
        and profile.gateway.ipaddr
        and profile.gateway.ipaddr != target.host
    ):
        return replace(target, host=profile.gateway.ipaddr)
    return target


def _login_client(
    *,
    credentials: RouterCredentials,
    client_factory: ClientFactory,
    progress: ProgressCallback | None = None,
    progress_value: int = 5,
    attempts: int = 1,
    retry_delay: float = 2.0,
) -> RouterClientBase:
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        client = client_factory(credentials.vendor, credentials.address)
        try:
            client.login(credentials.username, credentials.password)
            return client
        except Exception as exc:
            last_error = exc
            try:
                client.logout()
            except Exception:
                pass
            if attempt >= attempts:
                break
            _emit(
                progress,
                progress_value,
                f"{credentials.host} non ancora raggiungibile, ritento ({attempt}/{attempts})...",
            )
            time.sleep(retry_delay)
    assert last_error is not None
    raise last_error


def make_dhcp_profile(
    *,
    source: RouterCredentials,
    cfg: DhcpConfig,
    gateway: LanGateway | None,
    reservations: list[StaticReservation],
    name: str | None = None,
) -> DhcpProfile:
    return DhcpProfile(
        name=name or _profile_name(source),
        created_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        source={
            "vendor": source.vendor,
            "host": source.host,
            "username": source.username,
            "scheme": source.scheme,
        },
        dhcp_config=cfg,
        gateway=gateway,
        static_reservations=reservations,
    )


def profile_to_dict(profile: DhcpProfile) -> dict:
    return {
        "version": 1,
        "kind": "dhcp_profile",
        "name": profile.name,
        "created_at": profile.created_at,
        "source": dict(profile.source),
        "dhcp_config": asdict(profile.dhcp_config),
        "gateway": asdict(profile.gateway) if profile.gateway else None,
        "static_reservations": [asdict(item) for item in profile.static_reservations],
    }


def profile_from_dict(data: dict) -> DhcpProfile:
    cfg_data = dict(data.get("dhcp_config") or {})
    gw_data = data.get("gateway")
    reservations = data.get("static_reservations") or []
    source = dict(data.get("source") or {})
    return DhcpProfile(
        name=str(data.get("name") or f"{source.get('vendor', 'router')}_{source.get('host', '')}"),
        created_at=str(data.get("created_at") or ""),
        source={k: str(v) for k, v in source.items()},
        dhcp_config=DhcpConfig(**cfg_data),
        gateway=LanGateway(**gw_data) if isinstance(gw_data, dict) else None,
        static_reservations=[StaticReservation(**dict(item)) for item in reservations],
    )


def profile_to_json(profile: DhcpProfile) -> str:
    return json.dumps(profile_to_dict(profile), indent=2, ensure_ascii=False)


def profile_from_json(text: str) -> DhcpProfile:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON profilo non valido: {e}") from e
    if not isinstance(data, dict):
        raise ValueError("Il profilo DHCP deve essere un oggetto JSON.")
    try:
        return profile_from_dict(data)
    except (TypeError, ValueError) as e:
        raise ValueError(f"Profilo DHCP non valido: {e}") from e


def save_dhcp_profile(profile: DhcpProfile, path: Path | None = None) -> Path:
    target = path or (_profile_dir() / f"{_safe_host(profile.name)}.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(profile_to_json(profile), encoding="utf-8")
    return target


def load_dhcp_profile(path: Path) -> DhcpProfile:
    return profile_from_json(path.read_text(encoding="utf-8"))


def save_dhcp_backup(
    *,
    source: RouterCredentials,
    cfg: DhcpConfig,
    gateway: LanGateway | None,
    reservations: list[StaticReservation],
    backup_dir: Path | None = None,
) -> Path:
    target_dir = backup_dir or _settings_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    path = target_dir / f"dhcp_backup_{_safe_host(source.host)}_{ts}.json"
    profile = make_dhcp_profile(
        source=source,
        cfg=cfg,
        gateway=gateway,
        reservations=reservations,
        name=f"backup_{_safe_host(source.host)}_{ts}",
    )
    path.write_text(profile_to_json(profile), encoding="utf-8")
    return path


def upload_dhcp_profile(
    source: RouterCredentials,
    *,
    client_factory: ClientFactory = make_client,
    progress: ProgressCallback | None = None,
) -> DhcpProfile:
    _emit(progress, 5, f"Connessione alla sorgente {source.host}...")
    source_client = client_factory(source.vendor, source.address)
    try:
        source_client.login(source.username, source.password)
        _emit(progress, 30, "Lettura configurazione DHCP dalla sorgente...")
        source_cfg, source_gateway, _ = source_client.get_dhcp_config()
        _emit(progress, 55, "Lettura prenotazioni statiche dalla sorgente...")
        source_reservations, _ = source_client.get_static_reservations()
        _emit(progress, 90, "Profilo DHCP creato in memoria.")
        return make_dhcp_profile(
            source=source,
            cfg=source_cfg,
            gateway=source_gateway,
            reservations=source_reservations,
        )
    finally:
        try:
            source_client.logout()
        except Exception:
            pass


def _copy_static_reservations(
    source_items: list[StaticReservation],
    target_client: RouterClientBase,
    *,
    progress: ProgressCallback | None = None,
    progress_start: int = 25,
    progress_end: int = 55,
) -> tuple[int, int, int, int]:
    target_items, _ = target_client.get_static_reservations()
    target_by_mac = {_normalize_mac(item.mac): item for item in target_items if item.mac}
    target_by_ip = {item.ip: item for item in target_items if item.ip}

    added = modified = unchanged = skipped_disabled = 0
    total = len(source_items)
    if total == 0:
        _emit(progress, progress_end, "Nessuna prenotazione statica da copiare.")
        return added, modified, unchanged, skipped_disabled

    def emit_item(index: int, status: str, item: StaticReservation) -> None:
        span = max(0, progress_end - progress_start)
        value = progress_start + int(span * index / total)
        _emit(
            progress,
            value,
            f"Prenotazione {index}/{total} {status}: {item.ip} ({_normalize_mac(item.mac)}).",
        )

    for index, item in enumerate(source_items, start=1):
        if not item.enable:
            skipped_disabled += 1
            emit_item(index, "saltata perche' disabilitata", item)
            continue
        mac = _normalize_mac(item.mac)
        existing = target_by_mac.get(mac)
        if existing is not None:
            if existing.ip == item.ip:
                unchanged += 1
                emit_item(index, "gia' presente", item)
            else:
                target_client.modify_static_reservation(existing.domain, item.ip, mac)
                modified += 1
                existing.ip = item.ip
                emit_item(index, "modificata", item)
            target_by_ip[item.ip] = existing
            continue

        ip_conflict = target_by_ip.get(item.ip)
        if ip_conflict is not None and _normalize_mac(ip_conflict.mac) != mac:
            raise SessionError(
                "Download profilo interrotto: sul router destinazione esiste gia' "
                f"una prenotazione per {item.ip} con MAC {ip_conflict.mac}."
            )

        target_client.add_static_reservation(item.ip, mac)
        added += 1
        target_by_mac[mac] = StaticReservation(domain="", ip=item.ip, mac=mac, enable=True)
        target_by_ip[item.ip] = target_by_mac[mac]
        emit_item(index, "aggiunta", item)

    return added, modified, unchanged, skipped_disabled


def _check_static_reservation_conflicts(
    source_items: list[StaticReservation],
    target_items: list[StaticReservation],
) -> None:
    target_by_mac = {_normalize_mac(item.mac): item for item in target_items if item.mac}
    target_by_ip = {item.ip: item for item in target_items if item.ip}
    for item in source_items:
        if not item.enable:
            continue
        mac = _normalize_mac(item.mac)
        if mac in target_by_mac:
            continue
        ip_conflict = target_by_ip.get(item.ip)
        if ip_conflict is not None and _normalize_mac(ip_conflict.mac) != mac:
            raise SessionError(
                "Download profilo interrotto: sul router destinazione esiste gia' "
                f"una prenotazione per {item.ip} con MAC {ip_conflict.mac}."
            )


def download_dhcp_profile(
    profile: DhcpProfile,
    target: RouterCredentials,
    *,
    backup_path: Path | None = None,
    client_factory: ClientFactory = make_client,
    progress: ProgressCallback | None = None,
) -> DhcpMigrationResult:
    _emit(progress, 5, f"Connessione alla destinazione {target.host}...")
    target_client = _login_client(
        credentials=target,
        client_factory=client_factory,
        progress=progress,
        progress_value=5,
    )
    source_disabled = False
    added = modified = unchanged = skipped_disabled = 0

    try:
        target_items, _ = target_client.get_static_reservations()
        _check_static_reservation_conflicts(profile.static_reservations, target_items)

        _emit(progress, 25, "Applicazione configurazione DHCP sulla destinazione...")
        target_cfg = _cfg_for_target(profile, target_client)
        if not getattr(target_client, "supports_l2_relay", True):
            target_cfg = replace(target_cfg, l2_relay_enable=False)
        target_client.set_dhcp_config(target_cfg)

        reconnect_target = _target_after_lan_change(target, profile, target_client)
        if reconnect_target.host != target.host:
            _emit(
                progress,
                45,
                f"IP LAN aggiornato; riconnessione alla destinazione {reconnect_target.host}...",
            )
            try:
                target_client.logout()
            except Exception:
                pass
            target_client = _login_client(
                credentials=reconnect_target,
                client_factory=client_factory,
                progress=progress,
                progress_value=45,
                attempts=5,
            )
            target = reconnect_target

        _emit(progress, 55, "Copia prenotazioni statiche sulla destinazione...")
        added, modified, unchanged, skipped_disabled = _copy_static_reservations(
            profile.static_reservations,
            target_client,
            progress=progress,
            progress_start=55,
            progress_end=92,
        )

        _emit(progress, 100, "Download profilo completato.")
        return DhcpMigrationResult(
            backup_path=backup_path,
            source_host=str(profile.source.get("host", "")),
            target_host=target.host,
            added_reservations=added,
            modified_reservations=modified,
            unchanged_reservations=unchanged,
            skipped_disabled_reservations=skipped_disabled,
            source_disabled=source_disabled,
        )
    finally:
        try:
            target_client.logout()
        except Exception:
            pass


def migrate_dhcp_settings(
    source: RouterCredentials,
    target: RouterCredentials,
    *,
    backup_dir: Path | None = None,
    client_factory: ClientFactory = make_client,
    progress: ProgressCallback | None = None,
) -> DhcpMigrationResult:
    """Disabled legacy helper: use upload_dhcp_profile + save + download_dhcp_profile."""
    raise SessionError(
        "Migrazione automatica disabilitata. Carica la configurazione in un profilo, "
        "salva/modifica il file e poi scaricala sul router destinazione."
    )
