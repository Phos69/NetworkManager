from __future__ import annotations

import os

import pytest

from network_manager import icons

EXPECTED_MDI_ICON_COUNT = 7447


def test_normalize_icon_accepts_prefixed_and_bare_names():
    assert icons.normalize_icon_name("mdi:monitor") == "mdi:monitor"
    assert icons.normalize_icon_name("  monitor  ") == "mdi:monitor"
    assert icons.normalize_icon_name("MDI:Monitor") == "mdi:Monitor"


def test_normalize_icon_rejects_unsafe_and_empty_values():
    assert icons.normalize_icon_name(None) is None
    assert icons.normalize_icon_name("") is None
    assert icons.normalize_icon_name("   ") is None
    assert icons.normalize_icon_name("mdi:") is None
    assert icons.normalize_icon_name("../escape") is None
    assert icons.normalize_icon_name("mdi:..\\bad") is None
    assert icons.normalize_icon_name(42) is None


def test_short_name_strips_prefix():
    assert icons.icon_short_name("mdi:monitor") == "monitor"
    assert icons.icon_short_name(None) is None


def test_icon_path_returns_bundled_svg_for_known_names():
    path = icons.icon_path("mdi:monitor")
    assert path is not None
    assert path.suffix == ".svg"
    assert path.name == "monitor.svg"


def test_icon_path_returns_none_for_unknown_or_invalid():
    assert icons.icon_path("mdi:does-not-exist") is None
    assert icons.icon_path(None) is None


def test_list_available_icons_contains_complete_mdi_set():
    available = icons.list_available_icons()
    assert len(available) == EXPECTED_MDI_ICON_COUNT
    assert "monitor" in available
    assert "monitor-shimmer" in available
    assert "router-network" in available
    assert "television" in available
    assert "television-speaker" in available
    assert "volume-high" in available
    assert all(isinstance(name, str) for name in available)


def test_bundled_svgs_are_normalized_for_tinting():
    path = icons.icon_path("mdi:monitor-shimmer")
    assert path is not None
    assert 'fill="currentColor"' in path.read_text(encoding="utf-8")


def test_icon_picker_items_have_stable_icon_hit_area():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtCore import QSize, Qt
        from PySide6.QtWidgets import QApplication
    except ImportError:
        pytest.skip("PySide6 is not installed")

    app = QApplication.instance() or QApplication([])
    picker = icons.IconPickerDialog(
        names=("monitor", "monitor-shimmer", "account-supervisor-circle-outline")
    )
    picker.dialog.show()
    app.processEvents()

    assert picker.list.iconSize() == QSize(40, 40)
    assert picker.list.gridSize() == QSize(80, 80)
    assert picker.list.wordWrap() is False
    assert picker.list.textElideMode() == Qt.TextElideMode.ElideRight

    item = picker.list.item(0)
    assert item.sizeHint() == QSize(72, 72)
    rect = picker.list.visualItemRect(item)
    assert rect.width() == 72
    assert rect.height() == 72

    picker.dialog.close()
