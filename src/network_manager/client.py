"""Backward-compatible shim for the original Huawei router client."""
from __future__ import annotations

from .clients import LoginError, RouterAddress, RouterClientBase, SessionError
from .clients.huawei_dn8245x6 import HuaweiDn8245x6Client

RouterClient = HuaweiDn8245x6Client

__all__ = [
    "HuaweiDn8245x6Client",
    "LoginError",
    "RouterAddress",
    "RouterClient",
    "RouterClientBase",
    "SessionError",
]
