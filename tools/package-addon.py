"""Build the local add-on archive with the release manifest generator."""
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
subprocess.run([sys.executable, str(root / "tools/catalog.py"), "--local-zip",
                str(root / "dist/NetworkManager-HA.zip")], check=True)
