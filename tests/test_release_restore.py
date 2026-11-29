import sqlite3

import pytest
from cryptography.fernet import InvalidToken

from network_manager.web.credentials import CredentialStore
from network_manager.web.restore import import_first_start


def test_catalog_first_start_recovers_data_and_credentials(tmp_path):
    config = tmp_path / "config"
    source = config / "network-manager-import"
    source.mkdir(parents=True)
    with sqlite3.connect(source / "network.sqlite3") as db:
        db.execute("CREATE TABLE inventory(tag TEXT)")
        db.execute("INSERT INTO inventory VALUES ('test client')")
    profile = dict(id="one", host="192.168.1.2", vendor="example", username="test", scheme="https")
    CredentialStore(source).save(profile, {"password": "fixture-only"})
    target = tmp_path / "persist" / "network-manager"
    import_first_start(target, config)
    assert CredentialStore(target).for_profile(profile) == {"password": "fixture-only"}
    with sqlite3.connect(target / "network.sqlite3") as db:
        assert db.execute("SELECT tag FROM inventory").fetchone() == ("test client",)
        db.execute("UPDATE inventory SET tag='after upgrade'")
    import_first_start(target, config)
    with sqlite3.connect(target / "network.sqlite3") as db:
        assert db.execute("SELECT tag FROM inventory").fetchone() == ("after upgrade",)
    other = tmp_path / "new-install"
    (source / ".credentials.enc").write_bytes(b"invalid")
    with pytest.raises(InvalidToken):
        import_first_start(other, config)
    assert not other.exists()
