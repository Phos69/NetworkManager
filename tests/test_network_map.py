from __future__ import annotations

from network_manager.devices.models import NetworkDevice
from network_manager.models import DhcpConfig, DhcpLease, LanGateway, StaticReservation
from network_manager.network_map import (
    SwitchSnapshot,
    build_network_map,
    load_network_map_cache,
    save_network_map_cache,
)


def test_network_map_merges_saved_reservation_and_lease_and_marks_roles(tmp_path):
    saved = NetworkDevice.create(
        id="pixel",
        name="Pixel salvato",
        ip="192.168.1.77",
        mac="02:00:00:AA:00:05",
    )
    reservation = StaticReservation(
        domain="res.1",
        ip="192.168.1.77",
        mac="02:00:00:AA:00:05",
        hostname="Pixel reservation",
    )
    lease = DhcpLease(
        hostname="Pixel router",
        ip="192.168.1.77",
        mac="02:00:00:AA:00:05",
        address_source="DHCP",
        interface_type="Wi-Fi",
        ssid="DemoLAN",
        radio="radio_2G",
    )
    transient = DhcpLease(
        hostname="Guest phone",
        ip="192.168.1.88",
        mac="AA:BB:CC:DD:EE:88",
        address_source="DHCP",
        interface_type="Wi-Fi",
        ssid="DemoLAN5G",
    )
    switch = SwitchSnapshot(
        profile_id="switch-1",
        profile_label="Switch .1",
        host="192.168.1.1",
        vendor="technicolor_agmy2020",
        gateway=LanGateway("192.168.1.1", "255.255.255.0"),
        dhcp_config=DhcpConfig(enable=True),
        leases=[lease, transient],
        reservations=[reservation],
    )

    snapshot = build_network_map([saved], [switch], now="2026-05-13T12:00:00+00:00")

    by_mac = {record.mac: record for record in snapshot.records if record.mac}
    pixel = by_mac["02:00:00:AA:00:05"]
    assert pixel.name == "Pixel salvato"
    assert pixel.persistent is True
    assert pixel.dhcp_status == "reserved"
    assert "reserved" in pixel.roles
    assert "dhcp_client" in pixel.roles
    assert pixel.ssid == "DemoLAN"
    gateway = next(record for record in snapshot.records if record.ip == "192.168.1.1")
    assert gateway.roles == ["gateway", "dhcp_server"]

    cache_path = tmp_path / "network_map_cache.json"
    save_network_map_cache(snapshot, cache_path)
    cached = load_network_map_cache(cache_path)

    cached_macs = {record.mac for record in cached.records}
    assert "02:00:00:AA:00:05" in cached_macs
    assert "AA:BB:CC:DD:EE:88" not in cached_macs


def test_network_map_cache_ignores_corrupt_json(tmp_path):
    cache_path = tmp_path / "network_map_cache.json"
    cache_path.write_text("{not json", encoding="utf-8")

    cached = load_network_map_cache(cache_path)

    assert cached.records == []
    assert cached.warnings
