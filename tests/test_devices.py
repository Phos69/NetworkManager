from __future__ import annotations

import json
import os

import pytest

from network_manager import devices
from network_manager.devices import scanner, storage


def test_network_device_roundtrip_and_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "NETWORK_DEVICES_FILE", tmp_path / "network_devices.json")
    router = devices.NetworkDevice.create(
        id="router",
        name="Router",
        ip="192.168.1.1",
        mac="00-11-22-33-44-55",
        icon="router-network",
    )

    storage.save_devices([router])

    [saved] = storage.list_devices()
    assert saved.mac == "00:11:22:33:44:55"
    assert saved.icon == "mdi:router-network"
    assert saved.web_url() == "http://192.168.1.1"


def test_legacy_displaymanager_devices_are_imported_once(tmp_path, monkeypatch):
    target = tmp_path / "Network_Manager" / "network_devices.json"
    legacy = tmp_path / "DisplayManager" / "network_devices.json"
    legacy.parent.mkdir()
    legacy.write_text(
        json.dumps(
            {
                "version": 1,
                "devices": [{"id": "nas", "name": "NAS", "ip": "192.168.1.20"}],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(storage, "NETWORK_DEVICES_FILE", target)
    monkeypatch.setattr(storage, "LEGACY_NETWORK_DEVICES_FILE", legacy)

    assert storage.list_devices()[0].name == "NAS"

    replacement = devices.NetworkDevice.create(id="router", name="Router", ip="192.168.1.1")
    storage.save_devices([replacement])
    legacy.write_text(
        json.dumps(
            {
                "version": 1,
                "devices": [{"id": "ignored", "name": "Ignored", "ip": "192.168.1.30"}],
            }
        ),
        encoding="utf-8",
    )

    assert storage.list_devices() == [replacement]


def test_reorder_devices_for_kind_preserves_other_kinds_and_validates(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "NETWORK_DEVICES_FILE", tmp_path / "network_devices.json")
    router = devices.NetworkDevice.create(
        id="router",
        name="Router",
        ip="192.168.1.1",
        kind=devices.DEVICE_KIND_NETWORK,
    )
    camera = devices.NetworkDevice.create(
        id="camera",
        name="Camera",
        ip="192.168.1.40",
        kind=devices.DEVICE_KIND_IOT,
    )
    nas = devices.NetworkDevice.create(
        id="nas",
        name="NAS",
        ip="192.168.1.20",
        kind=devices.DEVICE_KIND_NETWORK,
    )
    tv = devices.NetworkDevice.create(
        id="tv",
        name="TV",
        ip="192.168.1.30",
        kind=devices.DEVICE_KIND_MEDIA,
    )
    storage.save_devices([router, camera, nas, tv])

    updated = storage.reorder_devices_for_kind(
        devices.DEVICE_KIND_NETWORK,
        ["nas", "router"],
    )

    assert [device.id for device in updated] == ["nas", "camera", "router", "tv"]
    assert [device.id for device in storage.list_devices()] == [
        "nas",
        "camera",
        "router",
        "tv",
    ]
    with pytest.raises(devices.NetworkConfigError, match="duplicate ids"):
        storage.reorder_devices_for_kind(
            devices.DEVICE_KIND_NETWORK,
            ["nas", "nas"],
        )
    with pytest.raises(devices.NetworkConfigError, match="missing ids"):
        storage.reorder_devices_for_kind(devices.DEVICE_KIND_NETWORK, ["nas"])
    with pytest.raises(devices.NetworkConfigError, match="unknown ids"):
        storage.reorder_devices_for_kind(
            devices.DEVICE_KIND_NETWORK,
            ["nas", "router", "missing"],
        )


def test_sort_devices_for_kind_by_name_and_numeric_ip(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "NETWORK_DEVICES_FILE", tmp_path / "network_devices.json")
    beta = devices.NetworkDevice.create(
        id="beta",
        name="beta",
        ip="192.168.1.10",
        kind=devices.DEVICE_KIND_NETWORK,
    )
    camera = devices.NetworkDevice.create(
        id="camera",
        name="Camera",
        ip="192.168.1.40",
        kind=devices.DEVICE_KIND_IOT,
    )
    alpha = devices.NetworkDevice.create(
        id="alpha",
        name="Alpha",
        ip="192.168.1.2",
        kind=devices.DEVICE_KIND_NETWORK,
    )
    zeta = devices.NetworkDevice.create(
        id="zeta",
        name="zeta",
        ip="192.168.1.1",
        kind=devices.DEVICE_KIND_NETWORK,
    )
    storage.save_devices([beta, camera, alpha, zeta])

    storage.sort_devices_for_kind(devices.DEVICE_KIND_NETWORK, "name")
    assert [
        device.id
        for device in storage.list_devices()
        if device.kind == devices.DEVICE_KIND_NETWORK
    ] == ["alpha", "beta", "zeta"]

    storage.sort_devices_for_kind(devices.DEVICE_KIND_NETWORK, "ip")
    assert [
        device.id
        for device in storage.list_devices()
        if device.kind == devices.DEVICE_KIND_NETWORK
    ] == ["zeta", "alpha", "beta"]
    with pytest.raises(devices.NetworkConfigError, match="sort key"):
        storage.sort_devices_for_kind(devices.DEVICE_KIND_NETWORK, "mac")


def test_device_manager_widget_reorders_and_sorts_active_kind(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    monkeypatch.setattr(storage, "NETWORK_DEVICES_FILE", tmp_path / "network_devices.json")
    monkeypatch.setattr(scanner, "list_adapters", lambda: [])
    qtwidgets = pytest.importorskip("PySide6.QtWidgets")
    app = qtwidgets.QApplication.instance() or qtwidgets.QApplication([])
    from network_manager.devices.manager import DeviceManagerWidget

    router10 = devices.NetworkDevice.create(
        id="router10",
        name="Router 10",
        ip="192.168.1.10",
        kind=devices.DEVICE_KIND_NETWORK,
    )
    camera_b = devices.NetworkDevice.create(
        id="camera-b",
        name="Camera B",
        ip="192.168.1.42",
        kind=devices.DEVICE_KIND_IOT,
    )
    router2 = devices.NetworkDevice.create(
        id="router2",
        name="Router 2",
        ip="192.168.1.2",
        kind=devices.DEVICE_KIND_NETWORK,
    )
    camera_a = devices.NetworkDevice.create(
        id="camera-a",
        name="Camera A",
        ip="192.168.1.41",
        kind=devices.DEVICE_KIND_IOT,
    )
    storage.save_devices([router10, camera_b, router2, camera_a])

    widget = DeviceManagerWidget()
    try:
        widget._adapter_refresh_timer.stop()
        network_list = widget._device_lists[devices.DEVICE_KIND_NETWORK]
        moved_item = network_list.takeItem(1)
        network_list.insertItem(0, moved_item)
        widget._persist_kind_order_from_list(devices.DEVICE_KIND_NETWORK)

        assert [
            device.id
            for device in storage.list_devices()
            if device.kind == devices.DEVICE_KIND_NETWORK
        ] == ["router2", "router10"]
        assert widget._device_ids_from_list(devices.DEVICE_KIND_IOT) == [
            "camera-b",
            "camera-a",
        ]

        widget.device_tabs.setCurrentIndex(devices.DEVICE_KINDS.index(devices.DEVICE_KIND_IOT))
        widget.sort_name_button.click()

        assert [device.id for device in storage.list_devices()] == [
            "router2",
            "camera-a",
            "router10",
            "camera-b",
        ]
        assert widget._device_ids_from_list(devices.DEVICE_KIND_NETWORK) == [
            "router2",
            "router10",
        ]

        widget.device_tabs.setCurrentIndex(
            devices.DEVICE_KINDS.index(devices.DEVICE_KIND_NETWORK)
        )
        widget.sort_name_button.click()
        assert widget._device_ids_from_list(devices.DEVICE_KIND_NETWORK) == [
            "router10",
            "router2",
        ]
        widget.sort_ip_button.click()
        assert widget._device_ids_from_list(devices.DEVICE_KIND_NETWORK) == [
            "router2",
            "router10",
        ]
    finally:
        widget.close()
        widget.deleteLater()
        app.processEvents()


def test_scanner_parses_adapter_and_neighbor_json():
    adapter_payload = (
        '{"Name":"Ethernet","InterfaceIndex":12,"IPAddress":"192.168.1.5",'
        '"PrefixLength":24,"MacAddress":"00-11-22-33-44-55"}'
    )
    [adapter] = devices.scanner._parse_adapter_json(adapter_payload)
    assert adapter.label() == "Ethernet (192.168.1.5/24)"
    assert adapter.mac == "00:11:22:33:44:55"

    neighbor_payload = '{"IPAddress":"192.168.1.20","LinkLayerAddress":"AA-BB-CC-DD-EE-FF"}'
    assert devices.scanner._parse_neighbor_json(neighbor_payload) == {
        "192.168.1.20": "AA:BB:CC:DD:EE:FF"
    }
