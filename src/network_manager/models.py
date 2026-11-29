from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class DhcpConfig:
    domain: str = "InternetGatewayDevice.LANDevice.1.LANHostConfigManagement"
    enable: bool = True
    l2_relay_enable: bool = True
    start_ip: str = ""
    end_ip: str = ""
    lease_time: int = 86400
    domain_name: str = ""
    primary_dns: str = ""
    secondary_dns: str = ""
    option_enable: bool = False
    option125_enable: bool = False

    raw: dict = field(default_factory=dict)


@dataclass
class DhcpLease:
    hostname: str
    ip: str
    mac: str
    lease_remaining: str = ""
    address_source: str = ""
    interface_type: str = ""
    devtype: str = ""
    ssid: str = ""
    radio: str = ""
    port: str = ""
    connected_time: str = ""
    speed: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class LanGateway:
    ipaddr: str
    subnetmask: str


@dataclass
class StaticReservation:
    domain: str
    ip: str
    mac: str
    enable: bool = True
    hostname: str = ""
    raw: dict = field(default_factory=dict)
