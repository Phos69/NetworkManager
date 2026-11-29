from __future__ import annotations

import json

from network_manager.app_config import AppSettings, SwitchProfileSettings


def test_legacy_settings_get_default_switch_profiles(tmp_path, monkeypatch):
    appdata = tmp_path / "AppData"
    settings_dir = appdata / "Network_Manager"
    settings_dir.mkdir(parents=True)
    (settings_dir / "settings.json").write_text(
        json.dumps(
            {
                "host": "10.0.0.1",
                "username": "root",
                "vendor": "huawei_dn8245x6",
                "remember_password": True,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("APPDATA", str(appdata))

    settings = AppSettings.load()

    assert settings.host == "10.0.0.1"
    assert settings.username == "root"
    assert settings.vendor == "huawei_dn8245x6"
    assert settings.remember_password is True
    assert [(s.id, s.label, s.host, s.vendor, s.username) for s in settings.switches] == [
        ("switch-1", "Switch .1", "192.168.1.1", "technicolor_agmy2020", "root"),
        ("old-2", "Vecchio .2", "192.168.1.2", "huawei_dn8245x6", "root"),
        ("new-4", "Nuovo .4", "192.168.1.4", "technicolor_agmy2020", "root"),
        ("extender-5", "Extender .5", "192.168.1.5", "tplink_tl_wa850re", "root"),
    ]


def test_switch_profiles_roundtrip_and_complete_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    settings = AppSettings(
        switches=[
            SwitchProfileSettings(
                id="switch-1",
                label="Main",
                host="192.168.10.1",
                vendor="technicolor_agmy2020",
                username="admin1",
            ),
            SwitchProfileSettings(
                id="old-2",
                label="Old",
                host="192.168.10.2",
                vendor="huawei_dn8245x6",
                username="admin2",
            ),
            SwitchProfileSettings(
                id="new-4",
                label="New",
                host="192.168.10.4",
                vendor="technicolor_agmy2020",
                username="admin4",
            ),
            SwitchProfileSettings(
                id="extender-5",
                label="Repeater",
                host="192.168.10.5",
                vendor="tplink_tl_wa850re",
                username="admin5",
            ),
        ]
    )

    settings.save()
    restored = AppSettings.load()

    assert [(s.id, s.label, s.host, s.vendor, s.username) for s in restored.switches] == [
        ("switch-1", "Main", "192.168.10.1", "technicolor_agmy2020", "admin1"),
        ("old-2", "Old", "192.168.10.2", "huawei_dn8245x6", "admin2"),
        ("new-4", "New", "192.168.10.4", "technicolor_agmy2020", "admin4"),
        ("extender-5", "Repeater", "192.168.10.5", "tplink_tl_wa850re", "admin5"),
    ]


def test_incomplete_switch_profiles_are_completed(tmp_path, monkeypatch):
    appdata = tmp_path / "AppData"
    settings_dir = appdata / "Network_Manager"
    settings_dir.mkdir(parents=True)
    (settings_dir / "settings.json").write_text(
        json.dumps(
            {
                "username": "admin",
                "switches": [
                    {
                        "id": "new-4",
                        "host": "192.168.1.44",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("APPDATA", str(appdata))

    settings = AppSettings.load()

    assert settings.switches[0].host == "192.168.1.1"
    assert settings.switches[1].vendor == "huawei_dn8245x6"
    assert settings.switches[2] == SwitchProfileSettings(
        id="new-4",
        label="Nuovo .4",
        host="192.168.1.44",
        vendor="technicolor_agmy2020",
        username="admin",
    )
    assert settings.switches[3] == SwitchProfileSettings(
        id="extender-5",
        label="Extender .5",
        host="192.168.1.5",
        vendor="tplink_tl_wa850re",
        username="admin",
    )
