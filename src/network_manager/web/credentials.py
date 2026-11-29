"""Credential stores for Home Assistant and the current Windows account."""

import hashlib
import json
import os
from tempfile import NamedTemporaryFile

from cryptography.fernet import Fernet


def private_write(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as staging:
        temporary = path.parent / os.path.basename(staging.name)
        try:
            staging.write(data)
            staging.flush()
            os.fsync(staging.fileno())
            staging.close()
            temporary.replace(path)
        finally:
            staging.close()
            temporary.unlink(missing_ok=True)


class CredentialStore:
    def __init__(self, directory):
        self.key_path = directory / ".credentials.key"
        self.path = directory / ".credentials.enc"
        self.entries = {}
        if self.path.exists():
            cipher = Fernet(self.key_path.read_bytes())
            self.entries = json.loads(cipher.decrypt(self.path.read_bytes()))

    @staticmethod
    def identity(profile):
        return [profile[field] for field in ("host", "vendor", "username", "scheme")]

    def for_profile(self, profile):
        entry = self.entries.get(profile["id"], {})
        if entry.get("identity") == self.identity(profile):
            return entry["secrets"].copy()
        return {}

    def save(self, profile, secrets):
        key = profile["id"]
        entry = dict(identity=self.identity(profile), secrets=secrets.copy()) if secrets else None
        if self.entries.get(key) == entry:
            return
        entries = self.entries.copy()
        if entry:
            entries[key] = entry
        else:
            entries.pop(key, None)
        if not self.key_path.exists():
            private_write(self.key_path, Fernet.generate_key())
        cipher = Fernet(self.key_path.read_bytes())
        private_write(self.path, cipher.encrypt(json.dumps(entries).encode()))
        self.entries = entries


class WindowsCredentialStore:
    identity = staticmethod(CredentialStore.identity)

    def __init__(self, directory):
        from keyring.backends.Windows import WinVaultKeyring

        self.vault = WinVaultKeyring()
        scope = hashlib.sha256(
            str(directory.resolve()).casefold().encode("utf-8")
        ).hexdigest()[:24]
        self.service = "Network Manager Web/" + scope
        self.entries = {}

    def for_profile(self, profile):
        key = profile["id"]
        if key not in self.entries:
            try:
                saved = self.vault.get_password(self.service, key)
                entry = json.loads(saved) if saved else {}
                if not isinstance(entry, dict) or not isinstance(entry.get("secrets", {}), dict):
                    raise ValueError("Invalid credential entry")
                self.entries[key] = entry
            except Exception as exc:
                raise OSError("Gestione credenziali di Windows non accessibile.") from exc
        entry = self.entries[key]
        if entry.get("identity") == self.identity(profile):
            return entry["secrets"].copy()
        return {}

    def save(self, profile, secrets):
        if self.for_profile(profile) == secrets and (
            secrets or not self.entries.get(profile["id"])
        ):
            return
        key = profile["id"]
        entry = dict(identity=self.identity(profile), secrets=secrets.copy()) if secrets else {}
        try:
            if entry:
                self.vault.set_password(self.service, key, json.dumps(entry))
            elif self.entries.get(key):
                self.vault.delete_password(self.service, key)
        except Exception as exc:
            raise OSError("Impossibile aggiornare Gestione credenziali di Windows.") from exc
        self.entries[key] = entry
