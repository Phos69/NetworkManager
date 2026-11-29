from __future__ import annotations

import os

import pytest


def test_main_window_builds_switch_manager_tabs(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    qtwidgets = pytest.importorskip("PySide6.QtWidgets")
    app = qtwidgets.QApplication.instance() or qtwidgets.QApplication([])

    from network_manager.gui import MainWindow, RouterDhcpPanel

    win = MainWindow()
    try:
        assert win.main_tabs.tabText(0) == "Switch Manager"
        assert win.main_tabs.tabText(1) == "Network Map"
        assert win.main_tabs.tabText(2) == "Device"
        assert [win.switch_tabs.tabText(i) for i in range(win.switch_tabs.count())] == [
            "Switch .1",
            "Vecchio .2",
            "Nuovo .4",
            "Extender .5",
        ]

        panels = [win.switch_tabs.widget(i) for i in range(win.switch_tabs.count())]
        assert all(isinstance(panel, RouterDhcpPanel) for panel in panels)
        assert [panel.ed_host.text() for panel in panels] == [
            "192.168.1.1",
            "192.168.1.2",
            "192.168.1.4",
            "192.168.1.5",
        ]
        assert [panel.cmb_vendor.currentData() for panel in panels] == [
            "technicolor_agmy2020",
            "huawei_dn8245x6",
            "technicolor_agmy2020",
            "tplink_tl_wa850re",
        ]
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


def test_network_map_tab_renders_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", os.environ.get("QT_QPA_PLATFORM", "offscreen"))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    qtwidgets = pytest.importorskip("PySide6.QtWidgets")
    app = qtwidgets.QApplication.instance() or qtwidgets.QApplication([])

    from network_manager.gui import MainWindow
    from network_manager.network_map import NetworkMapRecord, NetworkMapSnapshot

    win = MainWindow()
    try:
        record = NetworkMapRecord(
            key="mac:020000AA0005",
            name="Pixel",
            ip="192.168.1.77",
            mac="02:00:00:AA:00:05",
            switch_labels=["Switch .1"],
            interface_type="Wi-Fi",
            ssid="DemoLAN",
            radio="radio_2G",
            dhcp_status="reserved",
            roles=["reserved", "dhcp_client"],
            persistent=True,
            last_seen="2026-05-13T12:00:00+00:00",
        )
        win.network_map_page._apply_snapshot(NetworkMapSnapshot(records=[record]))

        assert win.network_map_page.tbl_map.rowCount() == 1
        assert win.network_map_page.tbl_map.item(0, 0).text() == "Pixel"
        assert win.network_map_page.tbl_map.item(0, 4).text() == "DemoLAN / radio_2G"
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()
