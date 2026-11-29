"""Offline installation diagnostics; use an isolated credential namespace."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from .. import __version__
from .server import create_app


def check_package():
    with TemporaryDirectory() as temp:
        ingress = os.name != "nt"
        app = create_app(Path(temp), ingress)
        client = app.test_client()
        options = (dict(headers={"X-Remote-User-Id": "package-test"},
                        environ_overrides={"REMOTE_ADDR": "172.30.32.2"}) if ingress else {})
        html = client.get("/", **options)
        if html.status_code != 200 or f"v{__version__}<".encode() not in html.data:
            raise RuntimeError("La versione del template non coincide con quella installata.")
        if client.get("/mdi/lan.svg", **options).status_code != 200:
            raise RuntimeError("Icone mancanti.")
        ZoneInfo("Europe/Rome")
        store = app.extensions["network_service"].credential_store
        if store is None:
            raise RuntimeError("Archivio credenziali non disponibile.")
        profile = dict(id="package-test", host="localhost", vendor="test", username="test", scheme="http")
        fixture = {"password": "package-test"}
        try:
            store.save(profile, fixture)
            if type(store)(Path(temp)).for_profile(profile) != fixture:
                raise RuntimeError("Lettura delle credenziali di prova fallita.")
        finally:
            store.save(profile, {})
        print(f"Network Manager {__version__}: template, icone, fuso orario e credenziali verificati.")
