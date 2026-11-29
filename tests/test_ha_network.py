"""Verify integration network identities without contacting external devices."""

import pytest

from network_manager.web import ha_network
from network_manager.web.inventory import now


@pytest.mark.parametrize("wrapped_response", [False, True])
def test_sky_music_assistant_and_integration_diagnostics(monkeypatch, wrapped_response):
    sky_url = "http://192.168.1.12:9006/as/system/information"
    calls = []

    def read(url, **options):
        calls.append(url)
        if url == sky_url:
            return {"IPAddress": "192.168.1.12", "MACAddress": "AA-BB-CC-DD-EE-12"}
        assert url == "http://music-assistant:8095/api"
        assert options["command"]["command"] == "players/all"
        assert options["token"] == "fixture"
        players = [
            dict(
                player_id="speaker",
                type="player",
                device_info={
                    "identifiers": {
                        "ip_address": "192.168.1.44",
                        "mac_address": "AA:BB:CC:DD:EE:44",
                    },
                },
            ),
            dict(
                player_id="group",
                type="group",
                device_info={"identifiers": {"ip_address": "192.168.1.1"}},
            ),
            dict(
                player_id="media_player.native",
                type="player",
                device_info={"identifiers": {"mac_address": "AA:BB:CC:DD:EE:48"}},
            ),
        ]
        return {"result": players} if wrapped_response else players

    monkeypatch.setattr(ha_network, "fetch_json", read)
    monkeypatch.setattr(
        ha_network, "music_assistant_settings", lambda: ("http://music-assistant:8095", "fixture")
    )
    devices = [
        dict(id="sky", configuration_url=sky_url),
        dict(id="invalid-sky", configuration_url="http://192.168.1.12:9006/other"),
        dict(id="speaker", identifiers=[("music_assistant", "speaker")]),
        dict(id="group", identifiers=[("music_assistant", "group")]),
        dict(id="alias", identifiers=[("music_assistant", "media_player.native")]),
        dict(id="native"),
        dict(id="tv", configuration_url="https://192.168.1.21/settings"),
    ]
    integrations = dict(
        sky={"skyq"},
        **{"invalid-sky": {"skyq"}},
        speaker={"music_assistant"},
        group={"music_assistant"},
        alias={"music_assistant"},
        native={"kodi"},
        tv={"test"},
    )
    entities = {
        "native": [dict(entity_id="media_player.native", platform="kodi")],
        "tv": [
            dict(
                entity_id="sensor.wifi_mac_address",
                platform="test",
                original_name="WiFi MAC address",
            ),
            dict(
                entity_id="sensor.gateway_ip_address",
                platform="test",
                original_name="Gateway IP address",
            ),
        ],
    }
    states = [
        dict(entity_id="sensor.wifi_mac_address", state="aa:bb:cc:dd:ee:21"),
        dict(entity_id="sensor.gateway_ip_address", state="192.168.1.1", last_reported=now()),
    ]
    checks = {}
    identities = ha_network.network_identities(devices, entities, states, integrations, {}, checks)
    assert checks == {"music_assistant": "ok"}
    assert calls == ["http://music-assistant:8095/api", sky_url]
    assert identities["sky"] == {"ip": {"192.168.1.12"}, "mac": {"aa:bb:cc:dd:ee:12"}}
    assert identities["speaker"]["ip"] == {"192.168.1.44"}
    assert identities["speaker"]["mac"] == {"aa:bb:cc:dd:ee:44"}
    assert not identities["group"]["ip"]
    assert identities["native"]["mac"] == {"aa:bb:cc:dd:ee:48"}
    assert identities["native"]["discovery_macs"] == set()
    assert not identities["alias"]["mac"]
    assert identities["tv"] == {"ip": {"192.168.1.21"}, "mac": {"aa:bb:cc:dd:ee:21"}}
