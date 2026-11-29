"""Collect redistribution notices from distributions used by the Windows runtime."""
import sys
from importlib.metadata import distribution
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

root = Path(__file__).resolve().parents[1]
output = root / "build" / "THIRD-PARTY.txt"
output.parent.mkdir(exist_ok=True)
pending = (root / "requirements-web.txt").read_text().splitlines() + ["pyinstaller"]
visited = set()
with output.open("w", encoding="utf-8") as notices:
    notices.write((Path(sys.base_prefix) / "LICENSE.txt").read_text(encoding="utf-8"))
    while pending:
        requirement = Requirement(pending.pop())
        name = canonicalize_name(requirement.name)
        if name in visited or (requirement.marker and not requirement.marker.evaluate()):
            continue
        visited.add(name)
        package = distribution(name)
        pending.extend(package.requires or [])
        notices.write(f"\n\n--- {package.metadata['Name']} {package.version} ---\n")
        for path in package.files or []:
            if path.name.upper().startswith(("LICENSE", "COPYING", "NOTICE", "COPYRIGHT")):
                notices.write(path.locate().read_text(encoding="utf-8", errors="replace") + "\n")
