"""Restore a stopped local add-on's data on the first catalog launch."""
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from .credentials import CredentialStore


def import_first_start(directory, config=Path("/config")):
    directory = Path(directory)
    source = config / "network-manager-import"
    legacy = config / "network-manager-import.sqlite3"
    if (directory / "network.sqlite3").exists() or not (source.exists() or legacy.is_file()):
        return
    if directory.exists() and any(directory.iterdir()):
        raise ValueError("La directory dati contiene già file. Verificare il backup.")
    database = source / "network.sqlite3" if source.exists() else legacy
    if not database.is_file():
        raise ValueError("Database mancante nella cartella di importazione.")
    directory.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory.parent) as tmp:
        stage = Path(tmp) / "data"
        stage.mkdir(mode=0o700)
        # Read a private copy so SQLite can recover a cold backup with a WAL.
        for suffix in ("", "-wal", "-journal"):
            part = database.with_name(database.name + suffix)
            if part.is_file():
                shutil.copyfile(part, stage / ("network.sqlite3" + suffix))
        with closing(sqlite3.connect(stage / "network.sqlite3")) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Il database importato non supera il controllo di integrità.")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                raise ValueError("Il backup non contiene tabelle.")
        for name in (".credentials.key", ".credentials.enc"):
            if (source / name).is_file():
                shutil.copyfile(source / name, stage / name)
                (stage / name).chmod(0o600)
        CredentialStore(stage)  # Validate the encrypted entries before committing.
        if directory.exists():
            directory.rmdir()  # Only an empty destination is eligible.
        os.replace(stage, directory)
