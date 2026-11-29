"""Launcher for the Network Manager GUI (no install required).

For an installed entry point use the `network-manager` console script after
`pip install -e .` instead.
"""
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _setup_logging() -> None:
    level_name = "DEBUG" if "--debug" in sys.argv or "-d" in sys.argv else "INFO"
    level = getattr(logging, level_name, logging.INFO)
    fmt = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
    logging.basicConfig(level=level, format=fmt, datefmt="%H:%M:%S",
                        stream=sys.stderr, force=True)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


_setup_logging()

from network_manager.gui import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
