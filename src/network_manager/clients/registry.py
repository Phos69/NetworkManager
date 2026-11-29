"""Router client registry."""
from __future__ import annotations

from dataclasses import dataclass

from . import RouterAddress, RouterClientBase
from .huawei_dn8245x6 import HuaweiDn8245x6Client
from .netgear_ex6120 import NetgearEx6120Client
from .technicolor_agmy2020 import TechnicolorAgmy2020Client
from .tplink_tl_wa850re import TpLinkTlWa850ReClient


@dataclass(frozen=True)
class RouterClientSpec:
    key: str
    label: str
    client_cls: type[RouterClientBase]


ROUTER_CLIENTS: dict[str, RouterClientSpec] = {
    "huawei_dn8245x6": RouterClientSpec(
        key="huawei_dn8245x6",  # gitleaks:allow (driver identifier)
        label="Huawei DN8245X6",
        client_cls=HuaweiDn8245x6Client,
    ),
    "netgear_ex6120": RouterClientSpec(
        key="netgear_ex6120",
        label="Netgear EX6120",
        client_cls=NetgearEx6120Client,
    ),
    "technicolor_agmy2020": RouterClientSpec(
        key="technicolor_agmy2020",
        label="Technicolor AGMY2020",
        client_cls=TechnicolorAgmy2020Client,
    ),
    "tplink_tl_wa850re": RouterClientSpec(
        key="tplink_tl_wa850re",
        label="TP-Link TL-WA850RE",
        client_cls=TpLinkTlWa850ReClient,
    ),
}


def make_client(vendor: str, address: RouterAddress) -> RouterClientBase:
    try:
        spec = ROUTER_CLIENTS[vendor]
    except KeyError as e:
        known = ", ".join(sorted(ROUTER_CLIENTS))
        raise ValueError(f"Router vendor non supportato: {vendor!r}. Valori: {known}") from e
    return spec.client_cls(address)


def vendor_label(vendor: str) -> str:
    return ROUTER_CLIENTS.get(vendor, ROUTER_CLIENTS["technicolor_agmy2020"]).label
