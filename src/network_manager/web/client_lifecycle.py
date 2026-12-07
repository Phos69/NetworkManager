"""Expire transient clients using successful switch forwarding-table reads."""

from collections import Counter
from datetime import timedelta

from . import ha
from .inventory import network_mac
from .scheduling import parsed_stamp

RETENTION = timedelta(days=3)
ABSENCE = "client-fdb-absence"
EXPIRED_LEASES = "expired-client-leases"


class ClientLifecycle:
    def filter_expired_leases(self, db, device, capability, observations):
        # A router may keep advertising a lease after its MAC disappeared from the switches.
        expired = self.record_rows(db, EXPIRED_LEASES)
        if not expired:
            return observations
        kept, blocked = [], set()
        for observation in observations:
            mac = network_mac(observation.get("mac"))
            sources = expired.get(mac, [])
            if capability == "leases" and device in sources and observation["evidence"] == "observed":
                blocked.add(mac)
            else:
                kept.append(observation)
                if sources:
                    db.execute("DELETE FROM records WHERE kind=? AND id=?", (EXPIRED_LEASES, mac))
                    expired.pop(mac)
        if capability == "leases":
            for mac, sources in expired.items():
                if device not in sources or mac in blocked:
                    continue
                remaining = [source for source in sources if source != device]
                if remaining:
                    self.put_record(db, EXPIRED_LEASES, mac, remaining)
                else:
                    db.execute("DELETE FROM records WHERE kind=? AND id=?", (EXPIRED_LEASES, mac))
        return kept

    def client_absences(self, db, clients, profiles, latest, valid, *, stamp=None):
        absences = self.record_rows(db, ABSENCE)
        if stamp is None and not absences:
            return
        reserved, _ = self.client_reservations(profiles, valid)
        fdb_reads, reservation_reads = [], []
        switch_sources = set()
        for key, profile in profiles.items():
            if profile["retired_at"]:
                continue
            router, snmp = self.capabilities(profile, {})
            if "fdb" in snmp:
                switch_sources.add(key)
                fdb_reads.append(latest.get((key, "fdb"), {}))
            if "reservations" in router:
                reservation_reads.append(latest.get((key, "reservations"), {}))

        fdb_ready = bool(fdb_reads) and all(self.fresh_read(r, "fdb") for r in fdb_reads)
        reservations_ready = all(self.fresh_read(r, "reservations") for r in reservation_reads)
        first_table_time = min(parsed_stamp(r["observed_at"]) for r in fdb_reads) if fdb_ready else None
        manual_parents = self.record_rows(db, "client-parent")
        interface_counts = Counter(row["client"] for row in db.execute("SELECT client FROM interfaces"))
        retained = set()
        for client in clients:
            key, mac = client["key"], client["mac"]
            observations = client["observations"]
            switch_observations = [
                o for o in observations
                if o["capability"] == "fdb" and o["apparatus"] in switch_sources
            ]
            if (
                not switch_observations or interface_counts[key] != 1
                or mac in reserved or client["permanent"]
                or key in manual_parents or client["ha_candidates"] or client["presence_confirmed"]
                or any(o["current"] and not o.get("reported_mac") for o in switch_observations)
            ):
                continue

            since = absences.get(key)
            if stamp is not None and first_table_time is not None:
                # Each switch must have been read since the last positive FDB observation.
                last_seen = max(parsed_stamp(o["time"]) for o in switch_observations)
                if not since and first_table_time >= last_seen:
                    since = stamp
                    self.put_record(db, ABSENCE, key, since)
                elif since and reservations_ready and (
                    first_table_time >= parsed_stamp(since) + RETENTION
                ):
                    sources = sorted({
                        o["apparatus"] for o in observations if o["capability"] == "leases"
                        and o["current"] and o["evidence"] == "observed" and not o.get("reported_mac")
                    })
                    if sources:
                        self.put_record(db, EXPIRED_LEASES, mac, sources)
                    self.delete_client(db, key, [mac])
                    continue
            if since:
                retained.add(key)
                client["unavailable_since"] = since
        if stamp is not None:
            db.executemany("DELETE FROM records WHERE kind=? AND id=?", (
                (ABSENCE, key) for key in absences.keys() - retained
            ))

    def fresh_read(self, reading, capability):
        return reading.get("outcome") == "ok" and not self.age_stale(reading["observed_at"], capability)

    def update_client_absences(self, db, stamp):
        latest = self.last_readings(db)
        if not any(capability == "fdb" for _, capability in latest):
            return
        profiles = self.apparatus(db, retired=True)
        valid = self.last_readings(db, valid_only=True)
        instance = ha.instance()
        registry = self.record_rows(db, "ha").get(instance)
        clients, _ = self.clients_view(db, profiles, latest, valid, registry, instance)
        self.client_absences(db, clients, profiles, latest, valid, stamp=stamp)
