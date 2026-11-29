"""User-level app settings: router IP, username, optional saved password."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

try:
    import keyring
except ImportError:
    keyring = None  # type: ignore

KEYRING_SERVICE = "Network_Manager"


@dataclass
class SwitchProfileSettings:
    id: str
    label: str
    host: str
    vendor: str
    username: str = "admin"


_DEFAULT_SWITCH_PROFILES = (
    SwitchProfileSettings(
        id="switch-1",
        label="Switch .1",
        host="192.168.1.1",
        vendor="technicolor_agmy2020",
    ),
    SwitchProfileSettings(
        id="old-2",
        label="Vecchio .2",
        host="192.168.1.2",
        vendor="huawei_dn8245x6",
    ),
    SwitchProfileSettings(
        id="new-4",
        label="Nuovo .4",
        host="192.168.1.4",
        vendor="technicolor_agmy2020",
    ),
    SwitchProfileSettings(
        id="extender-5",
        label="Extender .5",
        host="192.168.1.5",
        vendor="tplink_tl_wa850re",
    ),
)


def default_switch_profiles(username: str = "admin") -> list[SwitchProfileSettings]:
    return [
        SwitchProfileSettings(
            id=profile.id,
            label=profile.label,
            host=profile.host,
            vendor=profile.vendor,
            username=username,
        )
        for profile in _DEFAULT_SWITCH_PROFILES
    ]


def _switch_profile_from_dict(
    raw: dict[str, Any],
    fallback: SwitchProfileSettings,
    username: str,
) -> SwitchProfileSettings:
    return SwitchProfileSettings(
        id=str(raw.get("id") or fallback.id),
        label=str(raw.get("label") or fallback.label),
        host=str(raw.get("host") or fallback.host),
        vendor=str(raw.get("vendor") or fallback.vendor),
        username=str(raw.get("username") or username or fallback.username),
    )


def _normalize_switch_profiles(
    raw_switches: Any,
    legacy_username: str,
) -> list[SwitchProfileSettings]:
    defaults = default_switch_profiles(legacy_username)
    if not isinstance(raw_switches, list):
        return defaults

    by_id = {
        str(item.get("id")): item
        for item in raw_switches
        if isinstance(item, dict) and item.get("id")
    }
    return [
        _switch_profile_from_dict(by_id.get(default.id, {}), default, legacy_username)
        for default in defaults
    ]


def _settings_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    p = Path(base) / "Network_Manager"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _settings_file() -> Path:
    return _settings_dir() / "settings.json"


@dataclass
class AppSettings:
    host: str = "192.168.1.1"
    scheme: str = "http"
    username: str = "admin"
    vendor: str = "technicolor_agmy2020"
    remember_password: bool = False
    switches: list[SwitchProfileSettings] = field(default_factory=default_switch_profiles)

    @classmethod
    def load(cls) -> AppSettings:
        path = _settings_file()
        if not path.is_file():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()
        legacy_username = str(data.get("username") or cls.username)
        allowed = {
            k: data[k]
            for k in ("host", "scheme", "username", "vendor", "remember_password")
            if k in data
        }
        allowed["switches"] = _normalize_switch_profiles(
            data.get("switches"),
            legacy_username,
        )
        return cls(**allowed)

    def save(self) -> None:
        _settings_file().write_text(
            json.dumps(asdict(self), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )


def _keyring_account(host: str, username: str) -> str:
    return f"{username}@{host}"


def load_password(host: str, username: str) -> str | None:
    if keyring is None:
        return None
    try:
        return keyring.get_password(KEYRING_SERVICE, _keyring_account(host, username))
    except Exception:
        return None


def save_password(host: str, username: str, password: str) -> bool:
    if keyring is None:
        return False
    try:
        keyring.set_password(KEYRING_SERVICE, _keyring_account(host, username), password)
        return True
    except Exception:
        return False


def delete_password(host: str, username: str) -> None:
    if keyring is None:
        return
    try:
        keyring.delete_password(KEYRING_SERVICE, _keyring_account(host, username))
    except Exception:
        pass
