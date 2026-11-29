"""Generate the Supervisor catalog or a local add-on ZIP from the release source."""
import argparse
import re
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from network_manager import __version__  # noqa: E402


def manifest(local=False):
    template = (ROOT / "tools/addon-config.yaml.in").read_text(encoding="utf-8")
    if template.count("@VERSION@") != 1 or not re.fullmatch(r"\d+\.\d+\.\d+", __version__):
        raise ValueError("Versione o template del manifesto non valido.")
    image = "" if local else 'image: "ghcr.io/phos69/networkmanager"\n'
    return template.replace("@VERSION@", __version__).replace("@IMAGE@\n", image)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--local-zip", type=Path)
    args = parser.parse_args()
    if args.tag and args.tag != "v" + __version__:
        parser.error("Il tag deve corrispondere alla versione della webapp.")
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        for name, content in {
            "config.yaml": manifest(),
            "DOCS.md": (ROOT / "docs/wiki/Installazione-Home-Assistant.md").read_text(encoding="utf-8"),
            "CHANGELOG.md": (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"),
        }.items():
            (args.output / name).write_text(content, encoding="utf-8", newline="\n")
    if args.local_zip:
        args.local_zip.parent.mkdir(parents=True, exist_ok=True)
        files = [ROOT / name for name in ("Dockerfile", ".dockerignore", "requirements-web.txt", "LICENSE", "DOCS.md")]
        files.extend((ROOT / "docs").rglob("*.md"))
        files.extend(p for p in (ROOT / "src/network_manager").rglob("*")
                     if p.is_file() and "__pycache__" not in p.parts
                     and (p.suffix in {".py", ".html", ".svg", ".css", ".js", ".md"} or p.name == "LICENSE"))
        with ZipFile(args.local_zip, "w", ZIP_DEFLATED) as archive:
            archive.writestr("network_manager/config.yaml", manifest(local=True))
            for path in sorted(files):
                archive.write(path, "network_manager/" + path.relative_to(ROOT).as_posix())
    print(__version__)


if __name__ == "__main__":
    main()
