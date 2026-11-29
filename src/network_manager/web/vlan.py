"""SNMPv3 Q-BRIDGE-MIB reader and static VLAN membership planner."""

import asyncio
from dataclasses import dataclass, field

from pysnmp.hlapi.v3arch import asyncio as snmp
from pysnmp.proto.rfc1902 import OctetString, Unsigned32

BASE = "1.3.6.1.2.1.17.7.1.4"
NAMES = BASE + ".3.1.1"
EGRESS = BASE + ".3.1.2"
FORBIDDEN = BASE + ".3.1.3"
UNTAGGED = BASE + ".3.1.4"
PVID = BASE + ".5.1.1"
IFINDEX = "1.3.6.1.2.1.17.1.4.1.2"
IFNAME = "1.3.6.1.2.1.31.1.1.1.1"
IF_OPER = "1.3.6.1.2.1.2.2.1.8"
IF_SPEED = "1.3.6.1.2.1.2.2.1.5"
IF_MAC = "1.3.6.1.2.1.2.2.1.6"
FDB_PORT = "1.3.6.1.2.1.17.4.3.1.2"


def member(bitmap, port):
    offset, bit = divmod(port - 1, 8)
    return offset < len(bitmap) and bool(bitmap[offset] & (128 >> bit))


def toggle(bitmap, port, enable):
    value = bytearray(bitmap)
    offset, bit = divmod(port - 1, 8)
    if offset >= len(value):
        raise ValueError("La bitmap VLAN non include questa porta.")
    if enable:
        value[offset] |= 128 >> bit
    else:
        value[offset] &= ~(128 >> bit)
    return bytes(value)


@dataclass
class Tables:
    names: dict
    egress: dict
    forbidden: dict
    untagged: dict
    pvid: dict
    labels: dict
    learned: dict = field(default_factory=dict)

    def ports(self):
        result = []
        for port, pvid in sorted(self.pvid.items()):
            tagged, untagged = [], []
            for vid, bitmap in sorted(self.egress.items()):
                if member(bitmap, port):
                    target = untagged if member(self.untagged.get(vid, b""), port) else tagged
                    target.append(vid)
            result.append(
                dict(
                    port=port,
                    name=self.labels.get(port) or str(port),
                    pvid=pvid,
                    tagged=tagged,
                    untagged=untagged,
                )
            )
        return result

    def changes(self, port, pvid, tagged):
        if port not in self.pvid:
            raise ValueError("Porta bridge sconosciuta.")
        wanted = {pvid, *tagged}
        if pvid in tagged or not wanted.issubset(self.egress):
            raise ValueError("Selezionare VLAN esistenti e un PVID distinto dalle VLAN tagged.")
        entries = []
        for vid, old in sorted(self.egress.items()):
            if vid not in self.untagged or vid not in self.forbidden:
                raise ValueError("Tabelle VLAN incomplete. Scrittura indisponibile.")
            if vid in wanted and member(self.forbidden[vid], port):
                raise ValueError(f"Lo switch vieta la VLAN {vid} sulla porta.")
            for oid, bitmap, enable in (
                (EGRESS, old, vid in wanted),
                (UNTAGGED, self.untagged[vid], vid == pvid),
            ):
                if member(bitmap, port) != enable:
                    entries.append((f"{oid}.{vid}", OctetString(toggle(bitmap, port, enable))))
        if self.pvid[port] != pvid:
            entries.append((f"{PVID}.{port}", Unsigned32(pvid)))
        return entries


class Agent:
    def __init__(self, host, username, auth_key, priv_key, port=161):
        self.host = host
        self.port = port
        self.auth = snmp.UsmUserData(
            username,
            auth_key,
            priv_key,
            authProtocol=snmp.USM_AUTH_HMAC192_SHA256,
            privProtocol=snmp.USM_PRIV_CFB128_AES,
        )

    async def _run(self, operation, report=None, *, forwarding_only=False):
        engine = snmp.SnmpEngine()
        try:
            target = await snmp.UdpTransportTarget.create(
                (self.host, self.port), timeout=2, retries=1
            )
            args = (engine, self.auth, target, snmp.ContextData())

            async def column(oid, convert, key=lambda name: int(name[-1])):
                values = {}
                root = snmp.ObjectType(snmp.ObjectIdentity(oid))
                async for error, status, _, bindings in snmp.walk_cmd(
                    *args, root, lexicographicMode=False, lookupMib=False, maxRows=4096
                ):
                    check(error, status)
                    for name, value in bindings:
                        values[key(name)] = convert(value)
                if len(values) >= 4096:
                    raise ValueError("Tabella troppo estesa per una lettura completa.")
                return values

            def octets(value):
                return value.asOctets()

            async def read_vlans(labels):
                names = await column(NAMES, lambda v: v.asOctets().decode("utf-8", "replace"))
                egress = await column(EGRESS, octets)
                pvid = await column(PVID, int)
                if not egress or not pvid:
                    raise ValueError("Tabelle VLAN statiche o PVID non esposte da questo agente.")
                return Tables(
                    names,
                    egress,
                    await column(FORBIDDEN, octets),
                    await column(UNTAGGED, octets),
                    pvid,
                    labels,
                )

            async def forwarding():
                return await column(
                    FDB_PORT, int, lambda oid: ":".join(f"{int(v):02x}" for v in oid[-6:])
                )

            if forwarding_only:
                return await forwarding()

            async def attempt(capability, job):
                try:
                    result = await job
                except Exception as exc:
                    report(capability, None, exc)
                    return {}
                report(capability, result, None)
                return result

            if report:
                indexes = await attempt("bridge_ports", column(IFINDEX, int))
                names = await attempt("interface_names", column(IFNAME, lambda v: v.prettyPrint()))
                labels = {port: names.get(idx, "") for port, idx in indexes.items()}
                await attempt("vlans", read_vlans(labels))
                await attempt("fdb", forwarding())
                await attempt("port_status", column(IF_OPER, int))
                await attempt("port_speed", column(IF_SPEED, int))
                await attempt("interface_macs", column(IF_MAC, lambda v: v.asOctets().hex(":")))
                return None

            indexes = await column(IFINDEX, int)
            ifnames = await column(IFNAME, lambda v: v.prettyPrint())
            tables = await read_vlans({port: ifnames.get(idx, "") for port, idx in indexes.items()})
            if not operation:
                tables.learned = await forwarding()
            if operation:
                entries = operation(tables)
                if entries:
                    response = await snmp.set_cmd(
                        *args,
                        *(
                            snmp.ObjectType(snmp.ObjectIdentity(oid), value)
                            for oid, value in entries
                        ),
                        lookupMib=False,
                    )
                    check(response[0], response[1])
            return tables
        finally:
            engine.close_dispatcher()

    def run(self, operation=None):
        return asyncio.run(asyncio.wait_for(self._run(operation), timeout=90))

    def read_inventory(self, report):
        asyncio.run(asyncio.wait_for(self._run(None, report), timeout=90))

    def read_fdb(self):
        return asyncio.run(asyncio.wait_for(self._run(None, forwarding_only=True), timeout=90))


def check(error, status):
    if error or status:
        reason = str(error) if error else status.prettyPrint()
        raise ValueError(f"L’agente SNMP ha risposto con un errore: {reason}")
