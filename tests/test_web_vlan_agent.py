"""Check the SNMPv3 wire types and bit order against a loopback-only switch fixture."""

import asyncio
import socket

from pysnmp.carrier.asyncio.dgram import udp
from pysnmp.entity import config, engine
from pysnmp.entity.rfc3413 import cmdrsp, context
from pysnmp.proto.rfc1902 import Integer32, ObjectName, OctetString, Unsigned32
from pysnmp.proto.rfc1905 import endOfMibView

from network_manager.web import vlan


class SwitchMib:
    def __init__(self):
        self.rows = {}
        for vid, bitmap in [(1, b"\xc0"), (20, b"\x00")]:
            for column, value in [
                (vlan.NAMES, str(vid).encode()),
                (vlan.EGRESS, bitmap),
                (vlan.UNTAGGED, bitmap),
                (vlan.FORBIDDEN, b"\x00"),
            ]:
                self.rows[ObjectName(f"{column}.{vid}")] = OctetString(value)
        self.rows[ObjectName(f"{vlan.PVID}.1")] = Unsigned32(1)
        self.rows[ObjectName(f"{vlan.IFINDEX}.1")] = Integer32(10)
        self.rows[ObjectName(f"{vlan.IFNAME}.10")] = OctetString("eth1")
        self.rows[ObjectName(f"{vlan.IF_OPER}.10")] = Integer32(1)
        self.rows[ObjectName(f"{vlan.IF_SPEED}.10")] = Unsigned32(1000000000)
        self.rows[ObjectName(f"{vlan.IF_MAC}.10")] = OctetString(b"\x02\x00\x00\x00\x00\x02")
        self.rows[ObjectName(f"{vlan.FDB_PORT}.2.0.0.0.0.1")] = Integer32(1)

    def read_next_variables(self, *bindings, **kwargs):
        result = []
        for name, _ in bindings:
            following = next((key for key in sorted(self.rows) if key > name), None)
            result.append((following, self.rows[following]) if following else (name, endOfMibView))
        return result

    def write_variables(self, *bindings, **kwargs):
        for name, value in bindings:
            assert value.tagSet == self.rows[name].tagSet
        self.rows.update(bindings)
        return bindings


def test_qbridge_read_set_read_over_snmpv3():
    async def exercise():
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = engine.SnmpEngine()
        try:
            config.add_transport(
                server, udp.DOMAIN_NAME, udp.UdpTransport().open_server_mode(sock=sock)
            )
            config.add_v3_user(
                server,
                "tester",
                vlan.snmp.USM_AUTH_HMAC192_SHA256,
                "fixture-auth",
                vlan.snmp.USM_PRIV_CFB128_AES,
                "fixture-priv",
            )
            ctx = context.SnmpContext(server)
            ctx.unregister_context_name(b"")
            ctx.register_context_name(b"", SwitchMib())
            cmdrsp.NextCommandResponder(server, ctx)
            cmdrsp.SetCommandResponder(server, ctx)
            client = vlan.Agent("127.0.0.1", "tester", "fixture-auth", "fixture-priv", port)
            before = await client._run(None)
            assert before.learned == {"02:00:00:00:00:01": 1}
            assert before.ports()[0]["name"] == "eth1"
            await client._run(lambda table: table.changes(1, 20, [1]))
            after = await client._run(None)
            assert after.ports() == [dict(port=1, name="eth1", pvid=20, tagged=[1], untagged=[20])]
            capabilities = {}

            def report(capability, value, error):
                assert error is None
                capabilities[capability] = value

            await client._run(None, report)
            assert capabilities["port_status"] == {10: 1}
            assert capabilities["port_speed"] == {10: 1000000000}
            assert capabilities["interface_macs"] == {10: "02:00:00:00:00:02"}
        finally:
            server.close_dispatcher()
            sock.close()

    asyncio.run(exercise())
