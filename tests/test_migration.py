from __future__ import annotations

import pytest

from network_manager.clients import RouterAddress, RouterClientBase, SessionError
from network_manager.migration import (
    RouterCredentials,
    download_dhcp_profile,
    make_dhcp_profile,
    migrate_dhcp_settings,
    profile_from_json,
    profile_to_json,
    upload_dhcp_profile,
)
from network_manager.models import DhcpConfig, DhcpLease, LanGateway, StaticReservation


class FakeClient(RouterClientBase):
    def __init__(
        self,
        cfg: DhcpConfig,
        reservations: list[StaticReservation],
        address: RouterAddress | None = None,
    ):
        super().__init__(address=address)
        self.cfg = cfg
        self.reservations = reservations
        self.logged_in = False
        self.set_configs: list[DhcpConfig] = []
        self.added: list[tuple[str, str]] = []
        self.modified: list[tuple[str, str, str]] = []

    def login(self, username: str, password: str) -> None:
        self.logged_in = True

    def logout(self) -> None:
        self.logged_in = False

    def get_dhcp_config(self) -> tuple[DhcpConfig, LanGateway | None, str]:
        return self.cfg, LanGateway("192.168.1.1", "255.255.255.0"), "token"

    def set_dhcp_config(self, cfg: DhcpConfig) -> None:
        self.cfg = cfg
        self.set_configs.append(cfg)

    def get_leases(self) -> list[DhcpLease]:
        return []

    def get_static_reservations(self) -> tuple[list[StaticReservation], str]:
        return self.reservations, "token"

    def add_static_reservation(self, ip: str, mac: str) -> None:
        self.added.append((ip, mac))
        self.reservations.append(StaticReservation(domain=f"new-{len(self.added)}", ip=ip, mac=mac))

    def modify_static_reservation(self, domain: str, ip: str, mac: str) -> None:
        self.modified.append((domain, ip, mac))
        for item in self.reservations:
            if item.domain == domain:
                item.ip = ip
                item.mac = mac

    def delete_static_reservations(self, domains: list[str]) -> None:
        self.reservations = [item for item in self.reservations if item.domain not in domains]


def test_profile_upload_then_download_applies_target_without_disabling_source(tmp_path):
    source = FakeClient(
        DhcpConfig(enable=True, start_ip="192.168.1.10", end_ip="192.168.1.200"),
        [
            StaticReservation("src.1", "192.168.1.20", "AA:BB:CC:DD:EE:01"),
            StaticReservation("src.2", "192.168.1.21", "AA:BB:CC:DD:EE:02"),
        ],
    )
    target = FakeClient(
        DhcpConfig(enable=False, start_ip="192.168.1.2", end_ip="192.168.1.99"),
        [StaticReservation("dst.1", "192.168.1.99", "AA:BB:CC:DD:EE:02")],
    )

    def source_factory(vendor: str, address: RouterAddress) -> FakeClient:
        assert address.host == "192.168.1.1"
        return source

    def target_factory(vendor: str, address: RouterAddress) -> FakeClient:
        assert address.host == "192.168.1.2"
        return target

    progress_events: list[tuple[int, str]] = []
    profile = upload_dhcp_profile(
        RouterCredentials("technicolor_agmy2020", "192.168.1.1", "admin", "pw"),
        client_factory=source_factory,
    )
    result = download_dhcp_profile(
        profile,
        RouterCredentials("technicolor_agmy2020", "192.168.1.2", "admin", "pw"),
        backup_path=tmp_path / "profile.json",
        client_factory=target_factory,
        progress=lambda value, message: progress_events.append((value, message)),
    )

    assert result.backup_path == tmp_path / "profile.json"
    assert result.added_reservations == 1
    assert result.modified_reservations == 1
    assert target.set_configs[-1].enable is True
    assert source.set_configs == []
    assert result.source_disabled is False
    assert progress_events[-1][0] == 100
    assert [value for value, _ in progress_events] == sorted(value for value, _ in progress_events)
    messages = [message for _value, message in progress_events]
    assert any("Prenotazione 1/2 aggiunta" in message for message in messages)
    assert any("Prenotazione 2/2 modificata" in message for message in messages)


def test_profile_download_checks_target_conflicts_before_applying_config(tmp_path):
    source = FakeClient(
        DhcpConfig(enable=True, start_ip="192.168.1.10", end_ip="192.168.1.200"),
        [StaticReservation("src.1", "192.168.1.20", "AA:BB:CC:DD:EE:01")],
    )
    target = FakeClient(
        DhcpConfig(enable=False, start_ip="192.168.1.2", end_ip="192.168.1.99"),
        [StaticReservation("dst.1", "192.168.1.20", "AA:BB:CC:DD:EE:99")],
    )

    profile = make_dhcp_profile(
        source=RouterCredentials("technicolor_agmy2020", "192.168.1.1", "admin", "pw"),
        cfg=source.cfg,
        gateway=LanGateway("192.168.1.1", "255.255.255.0"),
        reservations=source.reservations,
    )

    def factory(vendor: str, address: RouterAddress) -> FakeClient:
        assert address.host == "192.168.1.2"
        return target

    with pytest.raises(SessionError):
        download_dhcp_profile(
            profile,
            RouterCredentials("technicolor_agmy2020", "192.168.1.2", "admin", "pw"),
            client_factory=factory,
        )

    assert target.set_configs == []
    assert source.set_configs == []


def test_legacy_automatic_migration_is_disabled(tmp_path):
    with pytest.raises(SessionError, match="Migrazione automatica disabilitata"):
        migrate_dhcp_settings(
            RouterCredentials("technicolor_agmy2020", "192.168.1.1", "admin", "pw"),
            RouterCredentials("technicolor_agmy2020", "192.168.1.2", "admin", "pw"),
            backup_dir=tmp_path,
        )


def test_profile_json_roundtrip():
    profile = make_dhcp_profile(
        source=RouterCredentials("technicolor_agmy2020", "192.168.1.1", "admin", "pw"),
        cfg=DhcpConfig(enable=True, start_ip="192.168.1.10", end_ip="192.168.1.200"),
        gateway=LanGateway("192.168.1.1", "255.255.255.0"),
        reservations=[StaticReservation("src.1", "192.168.1.20", "AA:BB:CC:DD:EE:01")],
        name="home",
    )

    restored = profile_from_json(profile_to_json(profile))

    assert restored.name == "home"
    assert restored.dhcp_config.start_ip == "192.168.1.10"
    assert restored.gateway is not None
    assert restored.gateway.ipaddr == "192.168.1.1"
    assert restored.static_reservations[0].mac == "AA:BB:CC:DD:EE:01"


def test_profile_json_reports_invalid_shape():
    with pytest.raises(ValueError, match="Profilo DHCP non valido"):
        profile_from_json('{"static_reservations": [{}]}')
