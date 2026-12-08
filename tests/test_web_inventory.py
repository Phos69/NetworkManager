import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest
from test_web import Router, Switch

from network_manager.clients import CredentialsRejected, LoginError
from network_manager.models import DhcpLease, LanGateway, StaticReservation
from network_manager.web import ha, inventory, presence, service
from network_manager.web.inventory import now
from network_manager.web.server import create_app

GATEWAY = dict(
    host="192.168.1.1",
    label="Gateway casa",
    role="gateway",
    vendor="huawei_dn8245x6",
    scheme="http",
    username="admin",
    password="session-only",
)
SWITCH = dict(
    host="192.168.1.2",
    label="Switch studio",
    role="switch",
    vendor="snmp",
    scheme="http",
    medium="wired",
    snmp_user="noc",
    auth_key="private-auth",
    priv_key="private-key",
)
EXTENDER = dict(
    host="192.168.1.3",
    label="Extender terrazza",
    role="switch",
    vendor="tplink_tl_wa850re",
    scheme="http",
    username="admin",
    password="session-only",
    medium="wifi",
    wifi=True,
)


@pytest.fixture
def hardware(monkeypatch):
    router, extender, switch = Router(), Router(), Switch()
    extender.cfg.enable = False
    extender.leases = [
        DhcpLease(
            "Tablet", "192.168.1.27", "aa:bb:cc:dd:ee:11", ssid="Terrazza", raw={"online": "1"}
        )
    ]
    monkeypatch.setattr(
        service,
        "make_client",
        lambda vendor, address: extender if vendor.startswith("tplink") else router,
    )
    monkeypatch.setattr(service.vlan, "Agent", lambda *args: switch)
    return router, extender, switch


def api(app, ingress=False):
    http = app.test_client()
    if ingress:
        http.environ_base["REMOTE_ADDR"] = "172.30.32.2"
    ingress_headers = {"X-Remote-User-Id": "fixture"} if ingress else {}
    csrf = re.search(
        r'name="nm-token" content="([^"]+)"', http.get("/", headers=ingress_headers).text
    )[1]

    def post(action, status=200, **data):
        result = http.post(
            "/api/" + action, json=data, headers={"X-NM-Token": csrf, **ingress_headers}
        )
        assert result.status_code == status, result.text
        return result.json

    return lambda: http.get("/api/state", headers=ingress_headers).json, post


def collected(state, key):
    for _ in range(100):
        result = state()
        found = next(p for p in result["profiles"] if p["id"] == key)
        if found.get("job", {}).get("phase") in {"done", "partial", "error"}:
            return result
        time.sleep(0.02)
    pytest.fail("Raccolta in background ancora in corso")


def test_client_icons_and_dhcp_reservations_survive_reload(tmp_path, hardware):
    router, _, _ = hardware
    router.rules = [StaticReservation("fixture", "192.168.1.12", "AA:BB:CC:DD:EE:10")]
    app = create_app(tmp_path)
    state, post = api(app)
    device = post("profile", **GATEWAY)["id"]
    data = collected(state, device)
    client = data["devices"][0]
    assert client["dhcp_reserved"] is True and client["permanent"] is True
    assert client["icon"] is None and client["effective_icon"] == data["category_icons"][""]
    post("clients", keys=[client["key"]], category="tv")
    assert state()["devices"][0]["effective_icon"] == "mdi:television"
    post("clients", keys=[client["key"]], icon="mdi:monitor")
    post("clients", keys=[client["key"]], category="pc")
    restarted, _ = api(create_app(tmp_path))
    saved = restarted()["devices"][0]
    assert saved["icon"] == saved["effective_icon"] == "mdi:monitor"
    assert saved["category"] == "pc"
    post("clients", 409, keys=[client["key"]], icon="mdi:../../private")
    assert state()["devices"][0]["effective_icon"] == "mdi:monitor"
    post("clients", keys=[client["key"]], icon=None)
    assert state()["devices"][0]["effective_icon"] == data["category_icons"]["pc"]
    router.rules[0].enable = False
    post("refresh", host=GATEWAY["host"])
    assert state()["devices"][0]["dhcp_reserved"] is False
    assert state()["devices"][0]["permanent"] is False
    router.rules = []
    post("refresh", host=GATEWAY["host"])
    assert state()["devices"][0]["dhcp_reserved"] is False
    http = app.test_client()
    icons = http.get("/api/icons?search=television").json
    assert "television" in icons["icons"]
    assert len(http.get("/api/icons").json["icons"]) <= 80
    assert http.get("/mdi/television.svg").mimetype == "image/svg+xml"
    missing = http.get("/mdi/unknown-fixture-icon.svg")
    assert missing.status_code == 404
    assert missing.headers["Cache-Control"] == "no-store"


def test_dhcp_apparatus_reservations_and_address_evidence(tmp_path, hardware, monkeypatch):
    router, _, _ = hardware
    switch_mac, extender_mac, home_mac, other_mac, inferred_mac = [
        f"aa:bb:cc:dd:ee:{suffix}" for suffix in ("71", "72", "73", "74", "75")
    ]
    router.leases.extend([
        DhcpLease("Alias switch", SWITCH["host"], switch_mac, address_source="DHCP"),
        DhcpLease("Alias access point", EXTENDER["host"], extender_mac, address_source="Static", lease_remaining="1800"),
        DhcpLease("Alias HA", "192.168.1.9", home_mac, address_source="Static"),
        DhcpLease("Altro client", "192.168.1.74", other_mac, address_source="DHCP"),
    ])
    router.rules = [
        StaticReservation("fixture", "192.168.1.20", switch_mac.upper()),
        StaticReservation("fixture", "192.168.1.9", other_mac),
        StaticReservation("fixture", "192.168.1.11", inferred_mac),
    ]
    state, post = api(create_app(tmp_path))
    gateway = post("profile", **GATEWAY)["id"]
    collected(state, gateway)
    switch = post("profile", **SWITCH, parent=gateway)["id"]
    extender = post("profile", **EXTENDER, parent=switch)["id"]
    collected(state, extender)
    home = post("profile", label="Home Assistant", host="192.168.1.9", vendor="homeassistant", scheme="http")["id"]
    media = post("profile", label="Media server", host="192.168.1.11", vendor="server", scheme="http")["id"]

    result = state()
    addresses = result["dhcp_apparatus"]
    assert addresses[switch] == dict(mac=switch_mac, dhcp_servers=[gateway], static=False)
    assert addresses[extender] == dict(mac=extender_mac, dhcp_servers=[gateway], static=False)
    assert addresses[home] == dict(mac=home_mac, dhcp_servers=[], static=True)
    assert addresses[gateway] == dict(mac=None, dhcp_servers=[], static=False)
    snapshot = result["snapshots"][GATEWAY["host"]]
    rules = {r["mac"]: r for r in snapshot["rules"]}
    assert rules[switch_mac]["apparatus"] == switch and rules[switch_mac]["ip"] == "192.168.1.20"
    assert "apparatus" not in rules[other_mac]
    assert rules[inferred_mac]["apparatus"] == media and rules[inferred_mac]["apparatus_by_ip"] is True
    assert snapshot["reservations_current"] is True

    monkeypatch.setattr(router, "get_static_reservations", lambda: (_ for _ in ()).throw(OSError()))
    assert post("refresh", host=GATEWAY["host"])["phase"] == "partial"
    assert state()["snapshots"][GATEWAY["host"]]["reservations_current"] is False


def test_topology_partial_read_snapshots_and_restart(tmp_path, hardware, monkeypatch):
    router, _, switch = hardware
    state, post = api(create_app(tmp_path))
    assert state()["local"]["id"] == "local" and not state()["profiles"]
    assert post("test-profile", **GATEWAY)["capabilities"] == ["dhcp", "leases", "reservations"]
    assert not state()["profiles"] and not state()["history"]
    gateway = post("profile", **GATEWAY)["id"]
    assert len(collected(state, gateway)["devices"]) == 1
    post("profile", status=409, **SWITCH)
    switch_id = post("profile", **SWITCH, parent=gateway)["id"]
    extender_id = post("profile", **EXTENDER, parent=switch_id)["id"]
    result = collected(state, extender_id)
    assert {(p["role"], p["parent"], p["medium"]) for p in result["profiles"]} == {
        ("gateway", None, None),
        ("switch", gateway, "wired"),
        ("switch", switch_id, "wifi"),
    }
    post("profile", status=409, **SWITCH, id=switch_id, parent=extender_id)
    post("profile", status=409, **SWITCH, id=switch_id, parent=switch_id)
    assert len(result["devices"]) == 2
    lamp = next(d for d in result["devices"] if d["name"] == "lampada")
    assert lamp["presence"] == "observed"
    assert lamp["connection"] == dict(apparatus=switch_id, medium="wired", port="Porta 4", ssid=None)
    assert {o["apparatus"] for o in lamp["observations"]} == {gateway, switch_id}
    assert next(d for d in result["devices"] if d["name"] == "Tablet")["attachment"] == extender_id
    post("clients", keys=[lamp["key"]], category="smart")
    post("host-link", parent=switch_id, medium="wired")
    post("refresh", host=GATEWAY["host"])
    assert len([h for h in state()["history"] if h["device"] == gateway]) == 1
    router.cfg.lease_time = 717
    monkeypatch.setattr(
        router, "get_leases", lambda: (_ for _ in ()).throw(OSError("private-secret"))
    )
    assert post("refresh", host=GATEWAY["host"])["phase"] == "partial"
    result = state()
    assert result["snapshots"][GATEWAY["host"]]["pool"]["lease_time"] == 717
    profile = next(p for p in result["profiles"] if p["id"] == gateway)
    assert next(c for c in profile["checks"] if c["capability"] == "leases")["stale"]
    assert not next(d for d in result["devices"] if d["key"] == lamp["key"])["permanent"]
    snapshot = post("snapshot-export", id=gateway, version=2)
    assert snapshot["payload"]["sections"]["dhcp"]["lease_time"] == 717
    assert "session-only" not in str(snapshot) and "private-secret" not in str(result)

    restarted, post = api(create_app(tmp_path))
    assert restarted()["local"]["parent"] == switch_id
    assert restarted()["history"] == result["history"]
    assert post("refresh", status=409, host=GATEWAY["host"])["error"]
    assert restarted()["snapshots"][GATEWAY["host"]]["pool"]["lease_time"] == 717
    post("remove-profile", status=409, host=SWITCH["host"])
    post(
        "remove-profile",
        host=SWITCH["host"],
        children={extender_id: {"parent": gateway, "medium": "wifi"}, "local": {"parent": ""}},
    )
    result = restarted()
    assert "parent" not in result["local"]
    assert next(p for p in result["profiles"] if p["id"] == extender_id)["parent"] == gateway
    assert any(h["device"] == switch_id for h in result["history"])
    lamp = next(d for d in result["devices"] if d["key"] == lamp["key"])
    assert not lamp["permanent"] and lamp["category"] == "smart"
    assert any(o["retired"] for o in lamp["observations"])
    assert switch.tables.pvid == {1: 1, 2: 1}


def test_home_assistant_server_reuses_local_host_connection(tmp_path, hardware, monkeypatch):
    monkeypatch.setattr(service.ha, "instance", lambda: "supervisor")
    address = "192.168.1.9"
    monkeypatch.setattr(
        service.ha, "read_devices",
        lambda: service.ha.Registry([], dict(devices="ok", entities="ok", areas="ok"), address),
    )
    state, post = api(create_app(tmp_path, ingress=True), ingress=True)
    gateway = post("profile", **GATEWAY)["id"]
    collected(state, gateway)
    post("host-link", parent=gateway, medium="wired", parent_port="2")
    post("sync-ha")
    result = state()
    server = next(p for p in result["profiles"] if p["vendor"] == "homeassistant")
    assert server["role"] == "server" and server["host"] == address
    assert server["admin_url"] == f"http://{address}:8123/"
    assert server["local_runtime"] and result["local"]["profile_id"] == server["id"]
    assert server["parent"] == gateway and server["parent_port"] == "Porta 2"
    assert "parent" not in result["local"]
    post("device-refresh", status=409, host=address)
    post("host-link", status=409, parent=server["id"], medium="wired")

    state, post = api(create_app(tmp_path, ingress=True), ingress=True)
    assert state()["local"]["profile_id"] == server["id"]
    address = "192.168.1.10"
    post("sync-ha")
    result = state()
    assert result["local"]["address"] == address
    assert result["local"]["profile_id"] == server["id"]
    assert len([p for p in result["profiles"] if p["vendor"] == "homeassistant"]) == 1
    post("host-link", parent=gateway, medium="wired", parent_port="3")
    migrated = next(p for p in state()["profiles"] if p["id"] == server["id"])
    assert migrated["parent_port"] == "Porta 3"


def test_home_assistant_profile_without_router_credentials(tmp_path):
    state, post = api(create_app(tmp_path))
    server = post(
        "profile", label="Home Assistant remoto", vendor="homeassistant",
        host="192.168.1.9", role="server", scheme="https",
    )["id"]
    profile = next(p for p in state()["profiles"] if p["id"] == server)
    assert profile["role"] == "server" and profile["job"] is None
    assert profile["admin_url"] == "https://192.168.1.9:8123/"
    assert not profile["edit_sections"] and not profile["can_reboot"]


def test_generic_server_administration_url(tmp_path):
    state, post = api(create_app(tmp_path))
    profile = dict(label="Server media", vendor="server", host="192.168.1.10", role="server", scheme="http")
    post("profile", status=409, **profile, admin_url="javascript:alert(1)")
    key = post("profile", **profile, admin_url="https://media.example:9443/admin")["id"]
    saved = next(p for p in state()["profiles"] if p["id"] == key)
    assert saved["role"] == "server" and saved["job"] is None
    assert saved["admin_url"] == "https://media.example:9443/admin"
    post("profile", **profile, id=key, admin_url="")
    assert next(p for p in state()["profiles"] if p["id"] == key)["admin_url"] == "http://192.168.1.10/"


def test_direct_connections_exclude_uplinks_and_follow_new_readings(tmp_path, hardware):
    router, _, switch = hardware
    gateway_mac, switch_mac, tv_mac, behind_mac = [
        f"aa:bb:cc:dd:ee:{suffix}" for suffix in ("01", "02", "03", "04")
    ]
    tv_ip = "192.168.1.55"
    router.leases = [
        DhcpLease("DemoAP", SWITCH["host"], switch_mac, port="Port 1"),
        DhcpLease("Bravia", tv_ip, tv_mac, port="Port 1"),
        DhcpLease("A valle", "192.168.1.56", behind_mac, port="Port 1"),
    ]
    switch.tables.learned = {gateway_mac: 2, tv_mac: 1, behind_mac: 2}
    app = create_app(tmp_path)
    state, post = api(app)
    gateway = post("profile", **GATEWAY)["id"]
    collected(state, gateway)
    child = post("profile", **SWITCH, parent=gateway)["id"]
    collected(state, child)
    inventory = app.extensions["network_service"]
    with inventory.connect(write=True) as db:
        inventory.record_reading(
            db, gateway, "snmp", "interface_macs", "ok", {"11": gateway_mac}
        )
        inventory.record_reading(
            db, child, "snmp", "interface_names", "ok", {"10": "Gi0/1"}
        )
    result = state()
    profiles = {p["id"]: p for p in result["profiles"]}
    clients = {d["mac"]: d for d in result["devices"]}
    assert profiles[child]["link_ports"] == {"parent_port": "Porta 1", "child_port": "Porta 2"}
    assert set(clients) == {tv_mac, behind_mac}
    assert clients[tv_mac]["connection"] == dict(
        apparatus=child, medium="wired", port="Gi0/1", ssid=None
    )
    assert clients[behind_mac]["connection"] is None
    assert profiles[child]["client_counts"] == dict(categorized=0, uncategorized=1)
    post("clients", keys=[clients[tv_mac]["key"]], category="tv")
    assert next(p for p in state()["profiles"] if p["id"] == child)["client_counts"] == dict(
        categorized=1, uncategorized=0
    )

    switch.tables.learned.pop(tv_mac)
    router.leases[1] = DhcpLease("Bravia", tv_ip, tv_mac, ssid="Casa", interface_type="Wi-Fi")
    post("refresh", host=SWITCH["host"])
    post("refresh", host=GATEWAY["host"])
    moved = next(d for d in state()["devices"] if d["mac"] == tv_mac)
    assert moved["connection"] == dict(apparatus=gateway, medium="wifi", port=None, ssid="Casa")

    post("profile", **SWITCH, id=child, parent=gateway, parent_port="3", child_port="Gi0/8")
    collected(state, child)
    restarted, _ = api(create_app(tmp_path))
    assert next(p for p in restarted()["profiles"] if p["id"] == child)["link_ports"] == {
        "parent_port": "Porta 3", "child_port": "Gi0/8"
    }


def test_ha_wifi_fallback_and_manual_parent_survive_restart(tmp_path, hardware, monkeypatch):
    from network_manager.web import ha

    router, extender, _ = hardware
    gateway_profile = dict(GATEWAY, vendor="technicolor_agmy2020")
    bssid = "14:bb:cc:dd:ee:90"
    assigned, shared, matched, missing = (
        f"aa:bb:cc:dd:ee:{suffix}" for suffix in ("90", "91", "92", "93")
    )
    router.leases = [
        DhcpLease(name, f"192.168.1.{index}", mac)
        for index, (name, mac) in enumerate(
            [("ESP univoco", assigned), ("ESP SSID condiviso", shared), ("ESP BSSID noto", matched)], 90
        )
    ]
    monkeypatch.setattr(
        router, "get_wifi_networks",
        lambda: [{"ssid": "Terrazza", "enabled": True}, {"ssid": "Officina", "enabled": True}],
        raising=False,
    )
    monkeypatch.setattr(
        extender, "get_wifi_networks", lambda: [{"ssid": "Terrazza", "enabled": True}], raising=False
    )
    wifi_devices = [
        ("tablet", extender.leases[0].mac, {"ssid": "Terrazza", "bssid": bssid}),
        ("univoco", assigned, {"ssid": "Officina"}),
        ("condiviso", shared, {"ssid": "Terrazza"}),
        ("noto", matched, {"ssid": "Terrazza", "bssid": bssid}),
        ("mai-visto", missing, {}),
    ]
    monkeypatch.setattr(
        ha, "read_devices",
        lambda: ha.Registry(
            [dict(id=key, name=key, macs=[mac], wifi=wifi.copy()) for key, mac, wifi in wifi_devices],
            dict(devices="ok", areas="ok", entities="ok", wifi="ok"),
        ),
    )
    app = create_app(tmp_path)
    state, post = api(app)
    gateway = post("profile", **gateway_profile)["id"]
    collected(state, gateway)
    extension = post("profile", **EXTENDER, parent=gateway)["id"]
    collected(state, extension)
    post("sync-ha")
    clients = {d["mac"]: d for d in state()["devices"]}
    assert clients[assigned]["attachment"] == gateway
    assert clients[matched]["attachment"] == extension
    assert clients[matched]["connection_source"] == "ha"
    assert clients[matched]["connectivity"] == "online"
    assert clients[shared]["attachment"] is None
    assert clients[shared]["ha_wifi"] == {"ssid": "Terrazza"}
    assert clients[missing]["connectivity"] == "unseen"
    tablet = extender.leases[0]
    key = clients[tablet.mac]["key"]
    inventory = app.extensions["network_service"]
    inventory.save("client-ping", key, dict(address=tablet.ip, outcome="offline", time=now()))
    checked = next(d for d in state()["devices"] if d["key"] == key)
    assert checked["presence_confirmed"] and checked["attachment"] == extension
    assert checked["connectivity"] == "offline"

    key = clients[shared]["key"]
    post("client-parent", status=409, key=key, parent="does-not-exist")
    post("client-parent", status=409, key=key, parent=extension, medium="invalid")
    post("client-parent", key=key, parent=extension)
    client = next(d for d in state()["devices"] if d["key"] == key)
    assert client["manual_medium"] is None and client["connection"]["ssid"] == "Terrazza"

    post("client-parent", key=key, parent=extension, medium="wired")
    restarted, restored_post = api(create_app(tmp_path))
    client = next(d for d in restarted()["devices"] if d["key"] == key)
    assert client["attachment"] == client["manual_parent"] == extension
    assert client["connection_source"] == "manual" and client["manual_medium"] == "wired"
    assert client["connection"] == dict(apparatus=extension, medium="wired", port=None, ssid=None)

    restored_post("client-parent", key=key, parent=extension, medium="wifi")
    client = next(d for d in restarted()["devices"] if d["key"] == key)
    assert client["manual_medium"] == "wifi"
    assert client["connection"] == dict(apparatus=extension, medium="wifi", port=None, ssid="Terrazza")

    restored_post("client-parent", key=key, parent="")
    client = next(d for d in restarted()["devices"] if d["key"] == key)
    assert client["attachment"] is None and client["manual_medium"] is None

    wifi_devices[1][2].clear()
    restored_post("sync-ha")
    previously_seen = next(d for d in restarted()["devices"] if d["mac"] == assigned)
    assert previously_seen["connectivity"] == "offline"
    assert previously_seen["ha_wifi"] is None and previously_seen["attachment"] is None


def test_media_labels_use_integration_addresses_and_keep_manual_choices(tmp_path, hardware, monkeypatch):
    router, _, _ = hardware
    speaker, sky, bravia, ambiguous = [f"aa:bb:cc:dd:ee:{suffix}" for suffix in ("71", "72", "73", "74")]
    router.leases = [
        DhcpLease("device", f"192.168.1.{index}", mac)
        for index, mac in enumerate((speaker, sky, bravia, ambiguous), 71)
    ]
    registry = [
        dict(id="speaker", name="Nest Audio", macs=[], network_ips=["192.168.1.71"], integrations=["music_assistant"]),
        dict(id="sky", name="Sky Q", macs=[sky], integrations=["skyq"]),
        dict(id="bravia", name="TV Bravia", macs=[bravia], integrations=["braviatv"]),
        dict(id="bravia-ma", name="Duplicato player", macs=[bravia], integrations=["music_assistant"]),
        dict(id="one", name="TV uno", macs=[], network_ips=["192.168.1.74"]),
        dict(id="two", name="TV due", macs=[], network_ips=["192.168.1.74"]),
    ]
    monkeypatch.setattr(service.ha, "read_devices", lambda: registry)
    state, post = api(create_app(tmp_path))
    gateway = post("profile", **GATEWAY)["id"]
    collected(state, gateway)
    post("sync-ha")
    clients = {d["mac"]: d for d in state()["devices"]}
    assert clients[speaker]["ha_source"] == "integration_ip" and clients[speaker]["label"] == "Nest Audio"
    assert clients[speaker]["permanent"]
    assert clients[sky]["label"] == "Sky Q"
    assert clients[bravia]["label"] == "TV Bravia"
    assert not clients[ambiguous]["ha_id"]
    post("link", key=speaker, target="")
    speaker_client = next(d for d in state()["devices"] if d["mac"] == speaker)
    assert not speaker_client["ha_id"] and not speaker_client["permanent"]


def test_music_assistant_only_matches_network_clients_and_old_imports_are_hidden(
    tmp_path, hardware, monkeypatch
):
    router, _, _ = hardware
    active, pending, aliased, ghost, irrigation, pinned = [
        f"aa:bb:cc:dd:ee:{suffix}" for suffix in ("10", "67", "68", "69", "6a", "6b")
    ]
    registry = [
        dict(id="speaker", name="Speaker", macs=[active], integrations=["music_assistant"]),
        dict(id="pending", name="Speaker nuovo", macs=[pending], integrations=["music_assistant"]),
        dict(id="native", name="Speaker nativo", macs=[aliased], discovery_macs=[], integrations=["webostv"]),
        dict(id="ghost", name="Speaker storico", macs=[ghost], integrations=["music_assistant"]),
        dict(id="irrigation", name="Irrigazione-v2", macs=[irrigation], integrations=["sonoff"]),
        dict(id="pinned", name="Conservato", macs=[pinned], integrations=["sonoff"]),
    ]
    monkeypatch.setattr(service.ha, "read_devices", lambda: registry.copy())
    app = create_app(tmp_path)
    state, post = api(app)
    inventory = app.extensions["network_service"]
    with inventory.connect(write=True) as db:
        inventory.ensure_client(db, ghost, "ha")
    gateway = post("profile", **GATEWAY)["id"]
    collected(state, gateway)
    post("sync-ha")

    clients = {d["mac"]: d for d in state()["devices"]}
    assert clients[active]["label"] == "Speaker"
    assert clients[irrigation]["label"] == "Irrigazione-v2"
    assert not {ghost, aliased, pending} & clients.keys()
    with inventory.connect() as db:
        saved = {row["mac"] for row in db.execute("SELECT mac FROM interfaces")}
    assert ghost in saved and not {aliased, pending} & saved

    post("client-label", key=pinned, label="Scelta manuale")
    registry.clear()
    post("sync-ha")
    restarted, _ = api(create_app(tmp_path))
    clients = {d["mac"]: d for d in restarted()["devices"]}
    assert not {irrigation, ghost} & clients.keys()
    assert clients[pinned]["label"] == "Scelta manuale" and active in clients

    registry.append(dict(id="pending", name="Speaker nuovo", macs=[pending], integrations=["music_assistant"]))
    post("sync-ha")
    router.leases.append(DhcpLease("Player", "192.168.1.67", pending))
    post("refresh", host=GATEWAY["host"])
    assert next(d for d in state()["devices"] if d["mac"] == pending)["label"] == "Speaker nuovo"


def test_remove_inventory_only_client_rechecks_references(tmp_path, hardware, monkeypatch):
    router, _, _ = hardware
    old_mac, removed_ha, linked_ha, reserved = [
        f"aa:bb:cc:dd:ee:{suffix}" for suffix in ("81", "82", "83", "84")
    ]
    router.rules = [StaticReservation("fixture", "192.168.1.84", reserved, enable=False)]
    monkeypatch.setattr(
        service.ha, "read_devices",
        lambda: [dict(id="linked", name="Dispositivo HA", macs=[linked_ha])],
    )
    app = create_app(tmp_path)
    state, post = api(app)
    gateway = post("profile", **GATEWAY)["id"]
    collected(state, gateway)
    inventory = app.extensions["network_service"]
    with inventory.connect(write=True) as db:
        inventory.ensure_client(db, removed_ha, "ha")
        inventory.record_reading(
            db, gateway, "snmp", "fdb", "ok", {},
            [dict(mac=mac, sources=["Tabella MAC"], ips=[], evidence="observed") for mac in (old_mac, removed_ha)],
            stamp=(datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(),
        )
    post("sync-ha")
    clients = {d["mac"]: d for d in state()["devices"]}
    assert removed_ha not in clients
    assert clients[old_mac]["can_forget"]
    for mac in (router.leases[0].mac.lower(), linked_ha, reserved):
        assert not clients[mac]["can_forget"]
        post("client-forget", status=409, key=mac, confirm=True)

    post("client-forget", status=409, key=old_mac)
    post("client-parent", key=old_mac, parent=gateway, medium="wired")
    post("client-forget", status=409, key=old_mac, confirm=True)
    post("client-parent", key=old_mac, parent="")
    post("client-label", key=old_mac, label="Vecchio dispositivo")
    post("link", key=old_mac, target="")
    post("client-forget", key=old_mac, confirm=True)
    assert old_mac not in {d["mac"] for d in state()["devices"]}
    with inventory.connect() as db:
        assert not db.execute("SELECT 1 FROM clients WHERE id=?", (old_mac,)).fetchone()
        assert not db.execute("SELECT 1 FROM observations WHERE mac=?", (old_mac,)).fetchone()
        assert not db.execute("SELECT 1 FROM observation_heads WHERE mac=?", (old_mac,)).fetchone()
        assert not db.execute("SELECT 1 FROM ha_associations WHERE client=?", (old_mac,)).fetchone()
        assert old_mac not in inventory.record_rows(db, "client-label")

    router.leases.append(DhcpLease("Dispositivo tornato", "192.168.1.81", old_mac))
    post("refresh", host=GATEWAY["host"])
    client = next(d for d in state()["devices"] if d["mac"] == old_mac)
    assert client["label"] == "Dispositivo tornato" and not client["can_forget"]


def test_unavailable_switch_client_expires_after_three_days(tmp_path, hardware, monkeypatch):
    router, _, switch = hardware
    mac = router.leases[0].mac.lower()
    reserved = "aa:bb:cc:dd:ee:22"
    saved = "aa:bb:cc:dd:ee:33"
    another_switch = dict(SWITCH, host="192.168.1.4", label="Switch piano")
    router.rules = [StaticReservation("fixture", "192.168.1.22", reserved, enable=False)]
    clock = datetime.now(timezone.utc).replace(microsecond=0)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz)

    monkeypatch.setattr(inventory, "datetime", Clock)
    app = create_app(tmp_path)
    state, post = api(app)

    def clients():
        return {client["mac"]: client for client in state()["devices"]}

    def refresh(profile, status=200):
        post("refresh", status=status, host=profile["host"])

    gateway = post("profile", **GATEWAY)["id"]
    collected(state, gateway)
    switch.tables.learned = {key: 4 for key in (mac, reserved, saved)}
    first = post("profile", **SWITCH, parent=gateway)["id"]
    collected(state, first)
    post("clients", keys=[saved], category="mobile", icon="mdi:cellphone")
    post("client-label", key=saved, label="Telefono ospite")
    with app.extensions["network_service"].connect(write=True) as db:
        db.execute("UPDATE clients SET permanent=1 WHERE id=?", (saved,))
    assert not clients()[saved]["permanent"]
    assert clients()[saved]["category"] == "mobile" and clients()[saved]["label"] == "Telefono ospite"
    switch.tables.learned = {}
    second = post("profile", **another_switch, parent=gateway)["id"]
    collected(state, second)

    clock += timedelta(minutes=5)
    refresh(SWITCH)
    assert clients()[mac]["unavailable_since"] == clock.isoformat()
    assert "unavailable_since" not in clients()[reserved]
    assert clients()[saved]["unavailable_since"] == clock.isoformat()

    switch.tables.learned = {mac: 3}
    refresh(another_switch)
    assert "unavailable_since" not in clients()[mac]

    clock += timedelta(minutes=5)
    switch.tables.learned = {}
    refresh(another_switch)
    refresh(SWITCH)
    assert clients()[mac]["unavailable_since"] == clock.isoformat()

    clock += timedelta(days=3) - timedelta(seconds=1)
    refresh(GATEWAY)
    refresh(SWITCH)
    refresh(another_switch)
    assert mac in clients()

    clock += timedelta(seconds=1)
    refresh(SWITCH)
    assert mac in clients()
    read_inventory = switch.read_inventory
    monkeypatch.setattr(switch, "read_inventory", lambda report: report("fdb", None, ValueError()))
    refresh(another_switch, status=409)
    assert mac in clients()

    # The pending absence survives a restart and an unsuccessful switch read.
    restarted, _ = api(create_app(tmp_path))
    assert next(client for client in restarted()["devices"] if client["mac"] == mac)["unavailable_since"]
    monkeypatch.setattr(switch, "read_inventory", read_inventory)
    refresh(another_switch)
    assert mac not in clients()
    assert reserved in clients() and saved not in clients()
    refresh(GATEWAY)
    assert mac not in clients()

    switch.tables.learned = {mac: 4}
    refresh(SWITCH)
    assert "unavailable_since" not in clients()[mac]


def test_smartphone_category_and_name_ignore_switch_placeholder(tmp_path, hardware):
    router, _, _ = hardware
    names = ["Pixel-Demo-2", "iPhone15", "REDMI_Note_13", "Samsung-Galaxy-S24", "Galaxy-Tab-S9", "Pixelbook"]
    router.leases = [
        DhcpLease(name, f"192.168.1.{index}", f"aa:bb:cc:dd:ee:{index:02x}")
        for index, name in enumerate(names, 40)
    ]
    pixel = router.leases[0]
    app = create_app(tmp_path)
    state, post = api(app)
    gateway = post("profile", **GATEWAY)["id"]
    switch = post("profile", **SWITCH, parent=gateway)["id"]
    collected(state, switch)
    with app.extensions["network_service"].connect(write=True) as db:
        app.extensions["network_service"].record_reading(
            db, switch, "fixture", "leases", "ok", None,
            [dict(mac=pixel.mac, name=f"Unknown-{pixel.mac}", ips=[pixel.ip],
                  evidence="observed", sources=["Fixture switch"])],
        )
    result = state()
    clients = {d["mac"]: d for d in result["devices"]}
    assert clients[pixel.mac]["label"] == "Pixel-Demo-2"
    assert [clients[lease.mac]["category"] for lease in router.leases] == ["mobile"] * 4 + ["", ""]
    assert clients[pixel.mac]["effective_icon"] == result["category_icons"]["mobile"]
    post("clients", keys=[pixel.mac], category="pc")
    assert next(d for d in state()["devices"] if d["mac"] == pixel.mac)["category"] == "pc"


def test_mobile_tags_per_mac_wifi_roaming_and_manual_match(tmp_path, hardware, monkeypatch):
    from network_manager.web import ha

    router, extender, _ = hardware
    first_mac, second_mac = "aa:bb:cc:dd:ee:91", "aa:bb:cc:dd:ee:92"
    ip = "192.168.1.91"
    router.leases = [
        DhcpLease("android", ip, first_mac, ssid="Officina"),
        DhcpLease("mobile", "192.168.1.92", second_mac),
    ]
    monkeypatch.setattr(
        router, "get_wifi_networks", lambda: [{"ssid": "Officina", "enabled": True}], raising=False
    )
    monkeypatch.setattr(
        extender, "get_wifi_networks", lambda: [{"ssid": "Terrazza", "enabled": True}], raising=False
    )
    network = {"ssid": "Officina", "ip": ip}
    monkeypatch.setattr(
        ha, "read_devices",
        lambda: ha.Registry(
            [
                dict(id="phone", name="Pixel", owner="Ada", macs=[], integrations=["mobile_app"], wifi=network.copy()),
                dict(id="iphone", name="iPhone di Lea", owner="Lea", macs=[], integrations=["mobile_app"], wifi={"ssid": "Officina"}),
            ],
            dict(devices="ok", areas="ok", entities="ok", wifi="ok"),
        ),
    )
    state, post = api(create_app(tmp_path))
    gateway = post("profile", **dict(GATEWAY, vendor="technicolor_agmy2020"))["id"]
    collected(state, gateway)
    extension = post("profile", **EXTENDER, parent=gateway)["id"]
    collected(state, extension)
    post("sync-ha")
    clients = {d["mac"]: d for d in state()["devices"]}
    assert clients[first_mac]["ha_id"] == "phone"
    assert clients[first_mac]["ha_source"] == "wifi_ip"
    assert clients[first_mac]["permanent"]
    assert clients[first_mac]["label"] == "Pixel di Ada"
    assert not clients[second_mac]["ha_id"]
    post("link", key=second_mac, target="iphone")
    assert next(d for d in state()["devices"] if d["mac"] == second_mac)["label"] == "iPhone di Lea"

    # A manual link confirms the phone when the companion app no longer agrees with old leases.
    post("link", key=first_mac, target="phone")
    post("link", key=second_mac, target="phone")
    router.leases[0] = DhcpLease("android", ip, first_mac, port="Porta 4")
    post("refresh", host=GATEWAY["host"])
    network["ssid"] = "Terrazza"
    post("sync-ha")
    clients = {d["mac"]: d for d in state()["devices"]}
    assert clients[first_mac]["attachment"] == extension
    assert clients[first_mac]["connection"]["ssid"] == "Terrazza"
    assert clients[second_mac]["attachment"] is None
    assert clients[first_mac]["label"] == clients[second_mac]["label"] == "Pixel di Ada"

    post("client-label", key=first_mac, label="  Telefono di casa  ")
    post("client-label", key=second_mac, label="Telefono di casa")
    post("client-label", status=409, key=first_mac, label="prima\nseconda")
    restarted, recovered = api(create_app(tmp_path))
    clients = {d["mac"]: d for d in restarted()["devices"]}
    assert clients[first_mac]["label"] == clients[second_mac]["label"] == "Telefono di casa"
    recovered("client-label", key=second_mac, label="")
    assert next(d for d in restarted()["devices"] if d["mac"] == second_mac)["label"] == "Pixel di Ada"


def test_ha_matching_ambiguity_bridge_and_manual_choice(tmp_path, hardware, monkeypatch):
    state, post = api(create_app(tmp_path))
    key = post("profile", **GATEWAY)["id"]
    collected(state, key)
    macs = ha.network_connections(
        [
            dict(
                id="bridge", connections=[("mac", "AA-BB-CC-DD-EE-10"), ("mac", "aabb.ccdd.ee20")]
            ),
            dict(
                id="sensor",
                via_device_id="bridge",
                connections=[("mac", "aabbccddeE10"), ("zigbee", "aa:00")],
            ),
        ]
    )
    assert macs["sensor"] == []
    registry = [
        dict(id="bridge", name="Bridge", macs=macs["bridge"], entities=["light.a", "switch.b"]),
        dict(id="sensor", name="Sensor", macs=[]),
        dict(id="a", name="Telefono A", macs=["aa:bb:cc:dd:ee:30"]),
        dict(id="b", name="Telefono B", macs=["AA-BB-CC-DD-EE-30"]),
    ]
    monkeypatch.setattr(service.ha, "read_devices", lambda: registry)
    post("sync-ha")
    devices = {d["mac"]: d for d in state()["devices"]}
    assert devices["aa:bb:cc:dd:ee:10"]["ha_id"] == "bridge"
    offline_mac = "aa:bb:cc:dd:ee:20"
    assert offline_mac not in devices
    ambiguous = devices["aa:bb:cc:dd:ee:30"]
    assert ambiguous["ha_candidates"] == ["a", "b"] and not ambiguous["ha_id"] and not ambiguous["permanent"]
    post("link", key=ambiguous["key"], target="a")
    post("link", key=offline_mac, target="sensor")
    restarted, post = api(create_app(tmp_path))
    post("sync-ha")
    devices = {d["mac"]: d for d in restarted()["devices"]}
    assert devices[ambiguous["mac"]]["ha_id"] == "a"
    assert devices[offline_mac]["ha_id"] == "sensor"


def test_ha_duplicate_interface_appears_when_seen_or_reserved(tmp_path, hardware, monkeypatch):
    router, _, _ = hardware
    active, alternate, reserved, only_ha = [
        f"aa:bb:cc:dd:ee:{suffix}" for suffix in ("10", "14", "15", "16")
    ]
    router.rules = [StaticReservation("fixture", "192.168.1.15", reserved)]
    registry = [
        dict(id="tv", name="TV LG Studio", macs=[active, alternate, reserved], integrations=["webostv"]),
        dict(id="irrigation", name="Irrigazione", macs=[only_ha], integrations=["sonoff"]),
    ]
    monkeypatch.setattr(service.ha, "read_devices", lambda: registry)
    state, post = api(create_app(tmp_path))
    gateway = post("profile", **GATEWAY)["id"]
    collected(state, gateway)
    post("sync-ha")
    post("clients", keys=[alternate], category="tv")
    devices = {d["mac"]: d for d in state()["devices"]}
    assert alternate not in devices
    assert devices[active]["label"] == devices[reserved]["label"] == "TV LG Studio"
    assert devices[reserved]["dhcp_reserved"]
    assert devices[only_ha]["presence"] == "offline" and devices[only_ha]["permanent"]

    router.leases.append(DhcpLease("TV", "192.168.1.14", alternate))
    post("refresh", host=GATEWAY["host"])
    devices = {d["mac"]: d for d in state()["devices"]}
    assert devices[alternate]["ha_id"] == devices[active]["ha_id"] == "tv"
    assert devices[alternate]["category"] == "tv"
    assert devices[alternate]["ips"] == ["192.168.1.14"]


def test_previous_database_migrates_links_cache_and_backups(tmp_path):
    db_path = tmp_path / "network.sqlite3"
    mac = "aa:bb:cc:dd:ee:10"
    stamp = "2026-01-01T12:00:00+00:00"
    fields = dict((k, GATEWAY[k]) for k in ("host", "label", "vendor", "scheme", "username"))
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("CREATE TABLE records (kind TEXT,id TEXT,data TEXT,PRIMARY KEY(kind,id))")
        db.executemany(
            "INSERT INTO records VALUES (?,?,?)",
            [
                (kind, key, json.dumps(value))
                for kind, key, value in [
                    ("profiles", GATEWAY["host"], fields),
                    ("profiles", SWITCH["host"], {k: SWITCH.get(k, "") for k in fields}),
                    (
                        "snapshot",
                        GATEWAY["host"],
                        dict(
                            time=stamp,
                            enabled=True,
                            gateway=None,
                            rules=[],
                            pool=dict(start_ip="192.168.1.10"),
                            records=[dict(mac=mac, name="Lampada", all_ips=[], sources=["lease"])],
                        ),
                    ),
                    ("ha", ha.instance(), [dict(id="lamp", name="Lampada HA", macs=[mac])]),
                    ("links-" + ha.instance(), mac, "lamp"),
                    (
                        "backup",
                        "before",
                        dict(
                            kind="dhcp_profile", dhcp_config={"lease_time": 200, "token": "hidden"}
                        ),
                    ),
                ]
            ],
        )
    state, post = api(create_app(tmp_path))
    first = state()
    assert len(first["profiles"]) == 2 and len(first["history"]) == 1
    assert not next(p for p in first["profiles"] if p["role"] == "switch")["parent"]
    client = first["devices"][0]
    assert client["ha_id"] == "lamp" and client["ha_source"] == "user" and client["permanent"]
    assert first["backups"] == ["before"]
    assert post("backup", key="before")["dhcp_config"] == {"lease_time": 200}
    assert api(create_app(tmp_path))[0]()["history"] == first["history"]


def test_vlan_write_and_additional_dhcp_from_http(tmp_path, hardware):
    _, extender, switch = hardware
    extender.cfg.enable = True
    state, post = api(create_app(tmp_path))
    gateway = post("profile", **GATEWAY)["id"]
    switch_id = post("profile", **SWITCH, parent=gateway)["id"]
    extender_id = post("profile", **EXTENDER, parent=switch_id)["id"]
    assert set(collected(state, extender_id)["dhcp_servers"]) == {gateway, extender_id}
    payload = dict(host=SWITCH["host"], port=1, pvid=20, tagged=[1])
    preview = post("vlan", **payload)
    assert switch.tables.pvid[1] == 1
    post("vlan", **payload, confirm=preview["confirm"])
    assert switch.tables.pvid[1] == 20
    assert state()["vlans"][SWITCH["host"]]["ports"][0]["tagged"] == [1]


def test_first_collection_failure_has_retry(tmp_path, hardware, monkeypatch):
    router, _, _ = hardware
    login = router.login
    monkeypatch.setattr(router, "login", lambda *args: (_ for _ in ()).throw(ConnectionError()))
    state, post = api(create_app(tmp_path))
    gateway = post("profile", **GATEWAY)["id"]
    result = collected(state, gateway)
    assert result["profiles"][0]["job"]["phase"] == "error"
    assert not result["history"]
    monkeypatch.setattr(router, "login", login)
    post("device-refresh", host=GATEWAY["host"])
    assert collected(state, gateway)["profiles"][0]["job"]["phase"] == "done"


def test_home_assistant_websocket_partial_registry(tmp_path, hardware, monkeypatch):
    class Socket:
        def __init__(self, responses):
            self.responses = iter(responses)
            self.requests = []

        def send(self, payload):
            self.requests.append(json.loads(payload)["type"])

        def recv(self):
            return json.dumps(next(self.responses))

        def close(self):
            pass

    app = create_app(tmp_path)
    state, post = api(app)
    device = dict(
        id="ha-device",
        name="Home",
        area_id="studio",
        connections=[["mac", "AABB.CCDD.EE20"]],
        identifiers=[["mqtt", "unique"]],
    )
    phone = dict(id="phone", name="Pixel", identifiers=[["mobile_app", "fixture"]])
    tuya = dict(id="tuya-device", name="Lampada", identifiers=[["tuya", "fixture-tuya-id"]])
    initial = [
        dict(type="auth_required"),
        dict(type="auth_ok"),
        dict(id=1, success=True, result=[device, phone, tuya]),
        dict(
            id=2,
            success=True,
            result=[
                dict(device_id=device["id"], entity_id="switch.a", platform="mqtt"),
                dict(device_id=device["id"], entity_id="sensor.nome_nuovo", platform="esphome",
                     original_name="Connected SSID"),
                dict(device_id=device["id"], entity_id="sensor.node_bssid", platform="esphome"),
                dict(device_id=device["id"], entity_id="sensor.node_wifi_signal", platform="esphome"),
                dict(device_id="phone", entity_id="device_tracker.pixel", platform="mobile_app"),
                dict(device_id="phone", entity_id="sensor.pixel_wifi_connection", platform="mobile_app"),
                dict(device_id="phone", entity_id="sensor.pixel_wifi_ip_address", platform="mobile_app"),
            ],
        ),
        dict(id=3, success=True, result=[dict(area_id="studio", name="Studio")]),
        dict(id=4, success=True, result=[
            dict(entity_id="sensor.nome_nuovo", state="Officina"),
            dict(entity_id="sensor.node_bssid", state="00:00:00:00:00:00"),
            dict(entity_id="sensor.node_wifi_signal", state="-60"),
            dict(entity_id="sensor.pixel_wifi_connection", state="Officina", last_reported=now()),
            dict(entity_id="sensor.pixel_wifi_ip_address", state="192.168.1.31", last_reported=now()),
            dict(entity_id="person.fixture", attributes=dict(friendly_name="Ada", device_trackers=["device_tracker.pixel"])),
        ]),
        dict(id=5, success=True, result={"adapters": [{
            "enabled": True, "default": True, "ipv4": [{"address": "192.168.1.9"}],
        }]}),
        dict(id=6, success=True, result=[
            dict(handler="tuya_local", context=dict(source="integration_discovery",
                unique_id="fixture-tuya-id", title_placeholders={"name": "192.168.1.12"})),
            dict(handler="tuya_local", context=dict(source="integration_discovery",
                unique_id="another-id", title_placeholders={"name": "192.168.1.99"})),
        ]),
    ]
    monkeypatch.setattr(ha, "connection", lambda: ("ws://fixture", "mock-token"))
    fixture = Socket(initial)
    monkeypatch.setattr(ha, "create_connection", lambda *args, **opts: fixture)
    gateway = post("profile", **GATEWAY)["id"]
    collected(state, gateway)
    with app.extensions["network_service"].connect(write=True) as db:
        db.execute(
            "UPDATE readings SET observed_at=? WHERE device=? AND capability='leases'",
            ((datetime.now(timezone.utc) - timedelta(minutes=40)).isoformat(), gateway),
        )
    post("sync-ha")
    assert fixture.requests == [
        "auth",
        "config/device_registry/list",
        "config/entity_registry/list",
        "config/area_registry/list",
        "get_states",
        "network",
        "config_entries/flow/progress",
    ]
    assert state()["ha"][0]["wifi"] == {"ssid": "Officina"}
    assert state()["ha"][1]["wifi"] == {"ssid": "Officina", "ip": "192.168.1.31"}
    assert state()["ha"][1]["owner"] == "Ada"
    assert state()["ha"][2]["network_ips"] == ["192.168.1.12"]
    assert state()["ha"][2]["tuya_discovery_ips"] == ["192.168.1.12"]
    assert next(d for d in state()["devices"] if d["label"] == "Lampada")["ha_id"] == tuya["id"]
    fixture = Socket(initial[:3] + [dict(id=2, success=False), dict(id=3, success=False), *initial[-2:]])
    post("sync-ha")
    result = state()
    assert result["ha_sync"]["outcome"] == "partial"
    assert "switch.a" in result["ha"][0]["entities"] and result["ha"][0]["area"] == "Studio"
    assert result["ha"][0]["wifi"] == {"ssid": "Officina"}
    assert result["ha"][1]["owner"] == "Ada"


def test_extender_mac_corrects_only_unambiguous_upstream_ips(tmp_path, hardware):
    router, extender, _ = hardware
    proxy = "aa:bb:cc:dd:ee:40"
    tablet = extender.leases[0]
    router.leases = [
        DhcpLease("Extender", EXTENDER["host"], proxy),
        DhcpLease("Tablet via proxy", tablet.ip, proxy),
        DhcpLease("IP conteso", "192.168.1.28", proxy),
        DhcpLease("Altro", "192.168.1.29", "aa:bb:cc:dd:ee:41"),
    ]
    extender.leases.extend(
        [
            DhcpLease("Client A", "192.168.1.28", "aa:bb:cc:dd:ee:12", raw={"online": "1"}),
            DhcpLease("Client B", "192.168.1.28", "aa:bb:cc:dd:ee:13", raw={"online": "1"}),
        ]
    )
    state, post = api(create_app(tmp_path))
    gateway = post("profile", **GATEWAY)["id"]
    wired = post("profile", **SWITCH, parent=gateway)["id"]
    extension = post("profile", **EXTENDER, parent=wired)["id"]
    result = collected(state, extension)
    clients = {d["mac"]: d for d in result["devices"]}
    assert proxy not in clients
    assert clients[tablet.mac]["attachment"] == extension
    upstream = next(o for o in clients[tablet.mac]["observations"] if o["apparatus"] == gateway)
    assert upstream["reported_mac"] == proxy and upstream["ips"] == [tablet.ip]
    assert not any(
        o.get("reported_mac") for d in clients.values()
        for o in d["observations"] if "192.168.1.28" in o.get("ips", ())
    )
    assert clients["aa:bb:cc:dd:ee:41"]["ips"] == ["192.168.1.29"]
    restarted, _ = api(create_app(tmp_path))
    assert any(
        o.get("reported_mac") == proxy
        for d in restarted()["devices"]
        if d["mac"] == tablet.mac
        for o in d["observations"]
    )


def test_wifi_networks_keep_configured_and_observed_names_distinct(tmp_path, hardware, monkeypatch):
    router, extender, _ = hardware
    router.leases[0].ssid = "Casa 5 GHz"
    router.leases[0].radio = "radio_5G"
    extender.leases.clear()
    monkeypatch.setattr(
        extender, "get_wifi_networks", lambda: [{"ssid": "Terrazza"}], raising=False
    )
    state, post = api(create_app(tmp_path))
    gateway = post("profile", **dict(GATEWAY, vendor="technicolor_agmy2020"))["id"]
    extension = post("profile", **EXTENDER, parent=gateway)["id"]
    result = collected(state, extension)
    networks = {p["id"]: p["wifi_networks"][0] for p in result["profiles"]}
    assert (networks[gateway]["ssid"], networks[gateway]["origin"], networks[gateway]["radio"]) == (
        "Casa 5 GHz",
        "observed",
        "radio_5G",
    )
    assert (networks[extension]["ssid"], networks[extension]["origin"]) == (
        "Terrazza",
        "configured",
    )


def test_ip_edit_blocks_assigned_address_and_waits_for_verification(tmp_path, hardware, monkeypatch):
    router, _, _ = hardware
    gateway = LanGateway(GATEWAY["host"], "255.255.255.0")
    router.cfg.raw["lan_dns"] = GATEWAY["host"]
    monkeypatch.setattr(router, "get_dhcp_config", lambda: (router.cfg, gateway, "fixture"))
    applied = []
    target = "192.168.1.4"
    target_online = False
    target_identity = "serial:other"
    connection_host = GATEWAY["host"]
    occupied = {"192.168.1.3"}

    def write_config(cfg):
        applied.append(cfg)
        gateway.ipaddr = cfg.raw["gateway"]["ipaddr"]
        gateway.subnetmask = cfg.raw["gateway"]["subnetmask"]
        router.cfg = cfg
        router.cfg.raw["lan_dns"] = cfg.primary_dns

    def make_client(vendor, addr):
        nonlocal connection_host
        if addr.host == target and not target_online:
            raise LoginError("offline")
        connection_host = addr.host
        return router

    monkeypatch.setattr(service, "make_client", make_client)
    monkeypatch.setattr(router, "set_dhcp_config", write_config)
    monkeypatch.setattr(
        router, "get_device_identity",
        lambda: target_identity if connection_host == target else "serial:fixture",
        raising=False,
    )
    monkeypatch.setattr(presence, "occupied", occupied.__contains__)
    monkeypatch.setattr("network_manager.web.settings.sleep", lambda seconds: None)
    state, post = api(create_app(tmp_path))
    key = post("profile", **dict(GATEWAY, vendor="technicolor_agmy2020"))["id"]
    collected(state, key)
    request = dict(id=key, host=GATEWAY["host"], section="ip")

    def values(ip):
        return dict(ip=ip, subnet="255.255.255.0", dns=GATEWAY["host"])

    assert "già assegnato" in post("device-settings", 409, **request, values=values("192.168.1.3"))["error"]
    router.leases[0].ip = "192.168.1.5"
    assert "già assegnato" in post("device-settings", 409, **request, values=values("192.168.1.5"))["error"]
    proposed = post("device-settings", **request, values=values(target))
    occupied.add(target)
    assert "già assegnato" in post("device-settings", 409, **request, values=values(target), confirm=proposed["confirm"])["error"]
    assert not applied
    occupied.remove(target)
    assert post("device-settings", 409, **request, values=values(target), confirm=proposed["confirm"])["error"]
    pending = state()["profiles"][0]
    assert (pending["host"], pending["pending_ip"]) == (GATEWAY["host"], target)
    assert len(applied) == 1
    target_online = True
    post("device-refresh", host=GATEWAY["host"])
    pending = collected(state, key)["profiles"][0]
    assert (pending["host"], pending["pending_ip"]) == (GATEWAY["host"], target)
    target_identity = "serial:fixture"
    post("device-refresh", host=GATEWAY["host"])
    verified = collected(state, key)["profiles"][0]
    assert (verified["host"], verified["pending_ip"], verified["network_config"]["dns"][0]) == (target, None, target)
    assert len(applied) == 1


def test_section_edits_dhcp_and_keep_wifi_key_out_of_preview(tmp_path, hardware, monkeypatch):
    router, _, _ = hardware
    network = dict(radio="radio_5G", ssid="Casa", enabled=True, channel="36", password="old-fixture-key")
    monkeypatch.setattr(router, "get_wifi_network", lambda radio: network, raising=False)
    monkeypatch.setattr(router, "get_wifi_networks", lambda: [network], raising=False)
    monkeypatch.setattr(router, "set_wifi_network", lambda radio, changes: network.update(changes), raising=False)
    state, post = api(create_app(tmp_path))
    key = post("profile", **dict(GATEWAY, vendor="technicolor_agmy2020"))["id"]
    collected(state, key)
    request = dict(id=key, host=GATEWAY["host"])
    dhcp_request = dict(request, section="dhcp", values=dict(enabled=False, start_ip="192.168.1.20", end_ip="192.168.1.80"))
    preview = post("device-settings", **dhcp_request)
    assert router.cfg.enable is True
    post("device-settings", **dhcp_request, confirm=preview["confirm"])
    assert router.cfg.enable is False and router.cfg.end_ip == "192.168.1.80"
    wifi_request = dict(request, section="wifi", radio="radio_5G", values=dict(password="new-fixture-key"))
    preview = post("device-settings", **wifi_request)
    assert "fixture-key" not in json.dumps(preview)
    post("device-settings", **wifi_request, confirm=preview["confirm"])
    assert network["password"] == "new-fixture-key"
    assert "fixture-key" not in json.dumps(collected(state, key))


def test_ping_rotates_and_preserves_inventory_evidence(tmp_path, hardware, monkeypatch):
    router, extender, _ = hardware
    router.leases.extend(
        [
            DhcpLease("Internet", "8.8.8.8", "aa:bb:cc:dd:ee:24"),
            DhcpLease("Indirizzo apparato", GATEWAY["host"], "aa:bb:cc:dd:ee:25"),
        ]
    )
    addresses = []

    def fake_ping(address):
        addresses.append(address)
        return "offline" if address == extender.leases[0].ip else "online"

    monkeypatch.setattr(presence, "ping", fake_ping)
    app = create_app(tmp_path)
    inventory = app.extensions["network_service"]
    state, post = api(app)
    gateway = post("profile", **GATEWAY)["id"]
    extension = post("profile", **EXTENDER, parent=gateway)["id"]
    collected(state, extension)
    last = inventory.ping_next("")
    assert len(addresses) == 1
    for _ in range(3):
        last = inventory.ping_next(last)
    assert set(addresses) == {
        router.leases[0].ip,
        extender.leases[0].ip,
        GATEWAY["host"],
        EXTENDER["host"],
    }
    inventory.ping_next(last)
    assert addresses[4] == addresses[0]
    result = state()
    assert all(p["ping"]["outcome"] == "online" for p in result["profiles"])
    clients = {d["mac"]: d for d in result["devices"]}
    tablet = clients[extender.leases[0].mac]
    assert tablet["presence"] == "confirmed" and tablet["ping"]["outcome"] == "offline"
    assert clients[router.leases[0].mac.lower()]["ping"]["outcome"] == "online"


def test_schedule_settings_persist_and_follow_local_time(tmp_path, hardware):
    from network_manager.web import scheduling

    state, post = api(create_app(tmp_path))
    assert state()["schedule"] == scheduling.DEFAULTS
    post("schedule-settings", status=409, timezone="Wrong/Zone")
    post("schedule-settings", status=409, ping_interval_seconds=True)
    post("schedule-settings", status=409, ping_end="24:00")
    post("schedule-settings", ping_interval_seconds=30, ping_start="22:00", ping_end="07:00",
         clients_enabled=False, full_at="08:00", ha_interval_minutes=12)
    state, _ = api(create_app(tmp_path))
    settings = state()["schedule"]
    assert settings["ping_interval_seconds"] == 30 and not settings["clients_enabled"]
    assert settings["ha_interval_minutes"] == 12
    at = datetime(2026, 1, 2, 7, tzinfo=timezone.utc)
    assert not scheduling.full_due(at - timedelta(minutes=1), None, settings)
    assert scheduling.full_due(at, None, settings)
    assert scheduling.full_due(at, (at - timedelta(hours=1)).isoformat(), settings)
    assert not scheduling.full_due(at + timedelta(hours=2), at.isoformat(), settings)
    assert scheduling.in_window(at.replace(hour=23), settings["ping_start"], settings["ping_end"])
    assert scheduling.in_window(at.replace(hour=6, minute=59), "22:00", "07:00")
    assert not scheduling.in_window(at.replace(hour=7), "22:00", "07:00")
    assert scheduling.in_window(at, "00:00", "00:00")


def test_hourly_clients_and_daily_settings_use_different_schedules(tmp_path, hardware, monkeypatch):
    app = create_app(tmp_path)
    inventory = app.extensions["network_service"]
    state, post = api(app)
    online = post("profile", **GATEWAY)["id"]
    offline = post("profile", **EXTENDER, parent=online)["id"]
    collected(state, offline)
    scheduled = []
    monkeypatch.setattr(
        inventory, "queue_collection", lambda p, full=True: scheduled.append((p["id"], full))
    )
    hour_ago = (datetime.now(timezone.utc) - timedelta(minutes=62)).isoformat()
    for key, host, outcome in [
        (online, GATEWAY["host"], "online"),
        (offline, EXTENDER["host"], "offline"),
    ]:
        inventory.save("apparatus-ping", key, dict(address=host, outcome=outcome, time=now()))
        inventory.save("collection-times", key, dict(clients=hour_ago, full=hour_ago))
    inventory.schedule_collections()
    assert scheduled == [(online, False)]
    profile = inventory.rows("profiles")[GATEWAY["host"]]
    with inventory.connect() as db:
        before = inventory.last_readings(db)
    inventory.refresh(profile, full=False)
    with inventory.connect() as db:
        after = inventory.last_readings(db)
    assert after[online, "leases"]["id"] > before[online, "leases"]["id"]
    for capability in ("dhcp", "reservations"):
        assert after[online, capability] == before[online, capability]
    assert inventory.rows("collection-times")[online]["full"] == hour_ago

    scheduled.clear()
    day_ago = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    inventory.save("collection-times", offline, dict(clients=hour_ago, full=day_ago))
    inventory.schedule_collections()
    assert scheduled == [(offline, True)]

    scheduled.clear()
    post("schedule-settings", full_enabled=False, clients_enabled=False)
    inventory.schedule_collections()
    assert not scheduled
    post("schedule-settings", clients_enabled=True, ping_enabled=False, clients_interval_minutes=30)
    inventory.schedule_collections()
    assert scheduled == [(offline, False)]


def test_remember_credentials_requires_a_successful_read_and_survives_restart(
    tmp_path, hardware, monkeypatch
):
    router, _, _ = hardware
    login = router.login

    def check_password(username, password):
        if password == "wrong-password":
            raise CredentialsRejected("Credenziali rifiutate dal router.")
        login(username, password)

    monkeypatch.setattr(router, "login", check_password)
    state, post = api(create_app(tmp_path, ingress=True), ingress=True)
    profile = post("profile", **GATEWAY, remember_credentials=True)
    key = profile["id"]
    result = collected(state, key)
    assert result["can_remember_credentials"] and result["profiles"][0]["credentials_saved"]
    assert "session-only" not in json.dumps(result)
    assert b"session-only" not in (tmp_path / ".credentials.enc").read_bytes()
    assert b"session-only" not in (tmp_path / "network.sqlite3").read_bytes()

    edited = dict(GATEWAY, password="wrong-password", id=key, remember_credentials=True)
    assert "Credenziali rifiutate" in post("test-profile", status=409, **edited)["error"]
    post("profile", **edited)
    result = collected(state, key)
    assert result["profiles"][0]["job"]["phase"] == "error"
    assert all(
        "Credenziali rifiutate" in check["detail"] for check in result["profiles"][0]["checks"]
    )
    state, post = api(create_app(tmp_path, ingress=True), ingress=True)
    assert post("refresh", host=GATEWAY["host"])["phase"] == "done"

    post("profile", **dict(GATEWAY, password="", id=key, remember_credentials=False))
    assert not collected(state, key)["profiles"][0]["credentials_saved"]
    _, post = api(create_app(tmp_path, ingress=True), ingress=True)
    assert "Lettura fallita" in post("refresh", status=409, host=GATEWAY["host"])["error"]


def test_windows_credential_store_survives_restart_and_can_be_forgotten(
    tmp_path, hardware, monkeypatch
):
    import os

    if os.name != "nt":
        pytest.skip("Windows Credential Manager integration")
    from keyring.backends import Windows

    entries = {}

    class Vault:
        def get_password(self, service, account):
            return entries.get((service, account))

        def set_password(self, service, account, password):
            entries[service, account] = password

        def delete_password(self, service, account):
            del entries[service, account]

    monkeypatch.setattr(Windows, "WinVaultKeyring", Vault)
    state, post = api(create_app(tmp_path))
    key = post("profile", **GATEWAY, remember_credentials=True)["id"]
    result = collected(state, key)
    assert result["can_remember_credentials"] and result["profiles"][0]["credentials_saved"]
    assert len(entries) == 1
    assert "session-only" not in json.dumps(result)
    assert not (tmp_path / ".credentials.key").exists()
    assert b"session-only" not in (tmp_path / "network.sqlite3").read_bytes()
    state, post = api(create_app(tmp_path))
    assert post("refresh", host=GATEWAY["host"])["phase"] == "done"
    edited = dict(GATEWAY, id=key, password="", remember_credentials=False)
    post("profile", **edited)
    assert not collected(state, key)["profiles"][0]["credentials_saved"]
    assert entries == {}
    _, post = api(create_app(tmp_path))
    assert "Lettura fallita" in post("refresh", 409, host=GATEWAY["host"])["error"]
