import re
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from threading import Event
from time import monotonic, sleep

import pytest

from network_manager.models import DhcpConfig, DhcpLease, LanGateway, StaticReservation
from network_manager.web import service
from network_manager.web.lease_verification import public_watch
from network_manager.web.server import create_app
from network_manager.web.vlan import EGRESS, PVID, UNTAGGED, Tables


class Router:
    def __init__(self):
        self.cfg = DhcpConfig(start_ip="192.168.1.10", end_ip="192.168.1.99")
        self.rules = []
        self.leases = [DhcpLease("lampada", "192.168.1.12", "AA:BB:CC:DD:EE:10")]

    def login(self, username, password):
        assert password == "session-only"

    def logout(self):
        pass

    def get_leases(self):
        return self.leases

    def get_dhcp_config(self):
        return self.cfg, LanGateway("192.168.1.1", "255.255.255.0"), "hidden"

    def get_static_reservations(self):
        return self.rules, "hidden"

    def set_dhcp_config(self, cfg):
        self.cfg = cfg

    def add_static_reservation(self, ip, mac):
        self.rules.append(StaticReservation(mac, ip, mac))

    def modify_static_reservation(self, domain, ip, mac):
        self.rules = [replace(r, ip=ip) if r.domain == domain else r for r in self.rules]

    def delete_static_reservations(self, domains):
        self.rules = [r for r in self.rules if r.domain not in domains]


class Switch:
    def __init__(self):
        self.tables = Tables(
            {1: "LAN", 20: "Ospiti"},
            {1: b"\xc0", 20: b"\x00"},
            {1: b"\x00", 20: b"\x00"},
            {1: b"\xc0", 20: b"\x00"},
            {1: 1, 2: 1},
            {1: "Porta 1", 2: "Porta 2"},
            {"aa:bb:cc:dd:ee:10": 4},
        )

    def read_inventory(self, report):
        for capability, value in dict(
            bridge_ports={1: 10},
            interface_names={10: "eth1"},
            vlans=self.tables,
            fdb=self.tables.learned,
            port_status={10: 1},
            port_speed={10: 1000000000},
            interface_macs={10: "02:00:00:00:00:01"},
        ).items():
            report(capability, value, None)

    def run(self, operation):
        for oid, value in operation(self.tables):
            base, index = oid.rsplit(".", 1)
            field = {
                EGRESS: self.tables.egress,
                UNTAGGED: self.tables.untagged,
                PVID: self.tables.pvid,
            }[base]
            field[int(index)] = int(value) if base == PVID else bytes(value)
        return self.tables


@pytest.fixture
def web(tmp_path, monkeypatch):
    router = Router()
    monkeypatch.setattr(service, "make_client", lambda vendor, address: router)
    app = create_app(tmp_path)
    http = app.test_client()
    csrf = re.search(r'name="nm-token" content="([^"]+)"', http.get("/").text)[1]

    def post(action, **data):
        return http.post("/api/" + action, json=data, headers={"X-NM-Token": csrf})

    p = dict(
        host="192.168.1.1",
        label="Router",
        username="admin",
        vendor="huawei_dn8245x6",
        scheme="http",
        password="session-only",
    )
    assert post("profile", **p).status_code == 200
    return app, http, post, router, p["host"]


def test_reservation_workflow_and_cache(web, tmp_path):
    _, http, post, router, host = web
    data = dict(host=host, mac=router.leases[0].mac, ip="192.168.1.18")
    assert post("refresh", host=host).status_code == 200
    for action, ip in [("reserve", ".18"), ("reserve", ".19"), ("delete", ".19")]:
        data["ip"] = "192.168.1" + ip
        before = deepcopy(router.rules)
        preview = post(action, **data).json
        assert router.rules == before
        result = post(action, confirm=preview["confirm"], **data)
        assert result.status_code == 200, result.text
        assert post(action, **data).json.get("changes") == ([] if action == "reserve" else None)
    assert not router.rules
    state = http.get("/api/state").json
    assert len(state["backups"]) == 3
    assert "session-only" not in str(state)
    restarted = create_app(tmp_path).extensions["network_service"]
    assert host in restarted.rows("snapshot") and not restarted.credentials


def test_conflict_and_drift(web):
    _, _, post, router, host = web
    data = dict(host=host, mac="AA:BB:CC:DD:EE:22", ip="192.168.1.12")
    assert post("reserve", **data).status_code == 409
    data["ip"] = "192.168.1.20"
    preview = post("reserve", **data).json
    router.cfg.lease_time = 180
    assert post("reserve", **data, confirm=preview["confirm"]).status_code == 409
    assert not router.rules


def test_bulk_reservations_preview_validate_and_apply(web, monkeypatch):
    _, http, post, router, host = web
    first, second, reserved = (
        DhcpLease("A", "192.168.1.12", "aa:bb:cc:dd:ee:10"),
        DhcpLease("B", "192.168.1.24", "aa:bb:cc:dd:ee:24"),
        DhcpLease("C", "192.168.1.28", "aa:bb:cc:dd:ee:28"),
    )
    router.leases = [first, second, reserved]
    router.rules = [StaticReservation("previous", reserved.ip, reserved.mac)]
    assert post("refresh", host=host).status_code == 200
    snapshot = http.get("/api/state").json["snapshots"][host]
    assert {r["mac"]: r["ips"] for r in snapshot["candidates"]} == {
        first.mac: [first.ip], second.mac: [second.ip],
    }

    items = [dict(mac=first.mac, ip=first.ip), dict(mac=second.mac, ip="192.168.1.25")]
    data = dict(host=host, items=items)
    for ip in (first.ip, reserved.ip, "192.168.1.1", "192.168.2.25"):
        assert post("reserve-many", host=host, items=[items[0], {**items[1], "ip": ip}]).status_code == 409
    assert post("reserve-many", host=host, items=[dict(mac=reserved.mac, ip=reserved.ip)]).status_code == 409

    preview = post("reserve-many", **data)
    assert preview.status_code == 200, preview.text
    assert len(preview.json["changes"]) == 2
    assert len(router.rules) == 1
    router.leases.append(DhcpLease("D", items[1]["ip"], "aa:bb:cc:dd:ee:29"))
    assert post("reserve-many", confirm=preview.json["confirm"], **data).status_code == 409
    assert len(router.rules) == 1
    router.leases.pop()

    login, logout = router.login, router.logout
    sessions = []
    monkeypatch.setattr(router, "login", lambda *args: (login(*args), sessions.append("login")))
    monkeypatch.setattr(router, "logout", lambda: (logout(), sessions.append("logout")))
    result = post("reserve-many", confirm=preview.json["confirm"], **data)
    assert result.status_code == 200, result.text
    assert sessions == ["login", "logout"]
    assert {r.ip for r in router.rules} == {reserved.ip, first.ip, items[1]["ip"]}
    state = http.get("/api/state").json
    assert not state["snapshots"][host]["candidates"]
    assert len(state["backups"]) == 1


def test_operation_queue_shows_live_write_step_and_waiting_read(web, monkeypatch):
    app, http, post, router, host = web
    router.leases.append(DhcpLease("B", "192.168.1.25", "aa:bb:cc:dd:ee:25"))
    assert post("refresh", host=host).status_code == 200
    data = dict(host=host, items=[dict(mac=x.mac, ip=x.ip) for x in router.leases])
    preview = post("reserve-many", **data).json
    entered, release = Event(), Event()
    original = router.add_static_reservation

    def slow_write(ip, mac):
        entered.set()
        assert release.wait(8)
        original(ip, mac)

    monkeypatch.setattr(router, "add_static_reservation", slow_write)
    with ThreadPoolExecutor(max_workers=1) as worker:
        commit = worker.submit(post, "reserve-many", confirm=preview["confirm"], **data)
        try:
            assert entered.wait(5)
            assert post("device-refresh", host=host).status_code == 200
            active, queued = app.test_client().get("/api/operations").json
            assert (active["kind"], active["phase"], active["done"], active["total"]) == (
                "write", "running", 0, 2,
            )
            assert active["step"] == "Applicazione e verifica prenotazione"
            assert (queued["kind"], queued["phase"], queued["target"]) == ("read", "queued", "Router")
        finally:
            release.set()
        assert commit.result(timeout=5).status_code == 200
    deadline = monotonic() + 5
    while http.get("/api/operations").json and monotonic() < deadline:
        sleep(0.02)
    assert http.get("/api/operations").json == []


def test_wait_for_lease_then_verify_address_for_same_mac(web, tmp_path):
    _, http, post, router, host = web
    previous = router.leases[0]
    previous.lease_remaining = "1 ora 10 minuti"
    mac, destination = previous.mac, "192.168.1.22"
    assert post("refresh", host=host).status_code == 200
    request = dict(host=host, items=[dict(mac=mac, ip=destination)])
    preview = post("reserve-many", **request).json
    result = post("reserve-many", confirm=preview["confirm"], **request)
    assert result.status_code == 200, result.text

    def watch():
        return http.get("/api/state").json["snapshots"][host]["rules"][0]["verification"]

    waiting = watch()
    assert waiting["status"] == "waiting" and waiting["observed_ip"] == previous.ip
    deadline = datetime.fromisoformat(waiting["expires_at"])
    assert public_watch(waiting, deadline + timedelta(seconds=1))["status"] == "expired"
    assert public_watch(waiting, deadline - timedelta(seconds=1))["status"] == "waiting"
    restarted = create_app(tmp_path).test_client().get("/api/state").json
    assert restarted["snapshots"][host]["rules"][0]["verification"] == waiting

    router.leases = [replace(previous, ip=destination, mac="AA:BB:CC:DD:EE:11")]
    assert post("refresh", host=host).status_code == 200
    assert watch()["status"] == "waiting"
    router.leases = [replace(previous, ip=f"{previous.ip} {destination}")]
    assert post("refresh", host=host).status_code == 200
    assert watch()["status"] == "waiting"
    router.leases = [replace(previous, ip=destination)]
    assert post("refresh", host=host).status_code == 200
    assert watch()["status"] == "verified" and watch()["observed_ip"] == destination


def test_dhcp_recovers_a_write_when_the_first_confirmation_fails(web, monkeypatch):
    _, _, post, router, host = web
    payload = dict(host=host, ip="192.168.1.24", mac=router.leases[0].mac)
    original = router.add_static_reservation
    writes = []

    def add(ip, mac):
        writes.append(ip)
        original(ip, mac)
        raise TimeoutError("Risposta al salvataggio non disponibile")

    monkeypatch.setattr(router, "add_static_reservation", add)
    preview = post("reserve", **payload).json
    result = post("reserve", confirm=preview["confirm"], **payload)
    assert result.status_code == 200, result.text
    assert writes == [payload["ip"]]
    assert [rule.ip for rule in router.rules] == [payload["ip"]]


def test_portable_migration_preserves_target_gateway_and_server_state(web):
    _, _, post, router, host = web
    profile = post("export", host=host).json
    profile["gateway"]["ipaddr"] = "192.168.1.254"
    profile["dhcp_config"].update(lease_time=300, enable=True)
    router.cfg.enable = False
    data = dict(host=host, profile=profile)
    preview = post("import", **data).json
    assert post("import", **data, confirm=preview["confirm"]).status_code == 200
    assert router.cfg.lease_time == 300 and not router.cfg.enable
    assert not router.cfg.raw


def test_map_links_and_snmp_fdb(web, monkeypatch):
    _, http, post, router, host = web
    post("refresh", host=host)
    mac = router.leases[0].mac.lower()
    ha = [{"id": "lamp", "name": "Lampada", "area": "studio", "macs": [mac]}]
    monkeypatch.setattr(service.ha, "read_devices", lambda: ha)
    post("sync-ha")
    switch = Switch()
    monkeypatch.setattr(service.vlan, "Agent", lambda *args: switch)
    parent = http.get("/api/state").json["profiles"][0]["id"]
    assert (
        post(
            "profile",
            host="192.168.1.2",
            label="Switch",
            vendor="snmp",
            scheme="http",
            role="switch",
            parent=parent,
            medium="wired",
            snmp_user="noc",
            auth_key="private-auth",
            priv_key="private-key",
        ).status_code
        == 200
    )
    assert post("refresh", host="192.168.1.2").status_code == 200
    device = next(d for d in http.get("/api/state").json["devices"] if d["mac"] == mac)
    assert device["ha_id"] == "lamp" and len(device["observations"]) == 2
    post("link", key=mac, target="")
    assert not next(d for d in http.get("/api/state").json["devices"] if d["mac"] == mac)["ha_id"]


def test_server_boundaries(web, tmp_path):
    _, http, _, _, _ = web
    assert http.post("/api/profile", json={}).status_code == 403
    assert http.get("/", headers={"Host": "example.org"}).status_code == 403
    ingress = create_app(tmp_path, ingress=True).test_client()
    headers = {"X-Remote-User-Id": "admin"}
    assert ingress.get("/", headers=headers).status_code == 403
    assert (
        ingress.get("/", headers=headers, environ_base={"REMOTE_ADDR": "172.30.32.2"}).status_code
        == 200
    )


def test_vlan_bitmap_changes_preserve_neighbours_and_forbidden_ports():
    tables = Tables(
        {},
        {1: b"\xc0", 20: b"\x00"},
        {1: b"\x00", 20: b"\x00"},
        {1: b"\xc0", 20: b"\x00"},
        {1: 1, 2: 1},
        {},
    )
    changes = dict(tables.changes(1, 20, []))
    assert bytes(changes[EGRESS + ".1"]) == bytes(changes[UNTAGGED + ".1"]) == b"\x40"
    assert bytes(changes[EGRESS + ".20"]) == bytes(changes[UNTAGGED + ".20"]) == b"\x80"
    assert int(changes[PVID + ".1"]) == 20
    tables.forbidden[20] = b"\x80"
    with pytest.raises(ValueError, match="vieta"):
        tables.changes(1, 20, [])
