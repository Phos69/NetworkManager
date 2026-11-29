"""User-controlled timing for background reads and ICMP probes."""

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

RECORD = "runtime-schedule"
DEFAULTS = {
    "timezone": "Europe/Rome",
    "ping_enabled": True,
    "ping_interval_seconds": 10,
    "ping_start": "00:00",
    "ping_end": "00:00",
    "clients_enabled": True,
    "clients_interval_minutes": 60,
    "clients_start": "00:00",
    "clients_end": "00:00",
    "full_enabled": True,
    "full_interval_hours": 24,
    "full_at": "",
    "ha_enabled": True,
    "ha_interval_minutes": 5,
    "lease_retry_minutes": 5,
}
LIMITS = {
    "ping_interval_seconds": (2, 3600, "Intervallo ping"),
    "clients_interval_minutes": (1, 1440, "Intervallo lettura client"),
    "full_interval_hours": (1, 720, "Intervallo lettura completa"),
    "ha_interval_minutes": (1, 1440, "Intervallo sincronizzazione Home Assistant"),
    "lease_retry_minutes": (1, 60, "Intervallo verifica lease"),
}
CLOCK_FIELDS = ("ping_start", "ping_end", "clients_start", "clients_end", "full_at")
POLLER_SECONDS = 60
LEASE_INITIAL_MINUTES = 2


def validated(previous, changes):
    if set(changes) - DEFAULTS.keys():
        raise ValueError("Impostazione di pianificazione sconosciuta.")
    result = previous | changes
    name = result["timezone"]
    if not isinstance(name, str) or not name or len(name) > 80:
        raise ValueError("Indicare un fuso orario IANA, per esempio Europe/Rome.")
    try:
        ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("Fuso orario non valido. Esempio: Europe/Rome.") from None
    for key, (minimum, maximum, label) in LIMITS.items():
        value = result[key]
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{label}: inserire un intero da {minimum} a {maximum}.")
    for key in CLOCK_FIELDS:
        value = result[key]
        if key == "full_at" and value == "":
            continue
        if not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
            raise ValueError("Gli orari devono essere nel formato HH:MM.")
    for key in ("ping_enabled", "clients_enabled", "full_enabled", "ha_enabled"):
        if not isinstance(result[key], bool):
            raise ValueError("Le opzioni di attivazione richiedono un valore booleano.")
    return result


def in_window(local_time, start, end):
    if start == end:
        return True
    now = local_time.strftime("%H:%M")
    return start <= now < end if start < end else now >= start or now < end


def parsed_stamp(stamp):
    try:
        value = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None
    return value.replace(tzinfo=value.tzinfo or timezone.utc)


def elapsed(current, stamp, interval):
    previous = parsed_stamp(stamp)
    return previous is None or current - previous >= interval


def full_due(current, last, settings):
    if not settings["full_enabled"]:
        return False
    if not settings["full_at"]:
        return elapsed(current, last, timedelta(hours=settings["full_interval_hours"]))
    local = current.astimezone(ZoneInfo(settings["timezone"]))
    if local.strftime("%H:%M") < settings["full_at"]:
        return False
    previous = parsed_stamp(last)
    if previous is None:
        return True
    previous_local = previous.astimezone(local.tzinfo)
    return previous_local.date() < local.date() or (
        previous_local.date() == local.date()
        and previous_local.strftime("%H:%M") < settings["full_at"]
    )
