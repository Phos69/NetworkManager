"""Router client abstractions shared by supported firmware backends."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from ..models import DhcpConfig, DhcpLease, LanGateway, StaticReservation


class LoginError(RuntimeError):
    """Authentication failed or the router cannot be reached."""


class CredentialsRejected(LoginError):
    """The apparatus refused the supplied authentication proof."""


class SessionError(RuntimeError):
    """The authenticated session expired or a router operation failed."""


@dataclass
class RouterAddress:
    host: str = "192.168.1.1"
    scheme: str = "http"

    @property
    def base(self) -> str:
        return f"{self.scheme}://{self.host}"


class RouterClientBase(ABC):
    """Abstract interface implemented by each router firmware adapter."""

    DEFAULT_TIMEOUT = 8.0
    display_name = "Router"
    supports_l2_relay = True
    supports_lan_gateway_config = False
    supports_dhcp_config_write = True
    supports_static_reservations = True

    def __init__(self, address: RouterAddress | None = None, timeout: float | None = None):
        self.addr = address or RouterAddress()
        self.timeout = timeout if timeout is not None else self.DEFAULT_TIMEOUT

    @abstractmethod
    def login(self, username: str, password: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def logout(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def get_dhcp_config(self) -> tuple[DhcpConfig, LanGateway | None, str]:
        raise NotImplementedError

    @abstractmethod
    def set_dhcp_config(self, cfg: DhcpConfig) -> None:
        raise NotImplementedError

    @abstractmethod
    def get_leases(self) -> list[DhcpLease]:
        raise NotImplementedError

    @abstractmethod
    def get_static_reservations(self) -> tuple[list[StaticReservation], str]:
        raise NotImplementedError

    @abstractmethod
    def add_static_reservation(self, ip: str, mac: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def modify_static_reservation(self, domain: str, ip: str, mac: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def delete_static_reservations(self, domains: list[str]) -> None:
        raise NotImplementedError
