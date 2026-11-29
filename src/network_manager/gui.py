"""PySide6 desktop GUI for the Network Manager."""
from __future__ import annotations

import ipaddress
import logging
import re
import sys
import traceback
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtGui import QAction, QBrush, QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .app_config import (
    AppSettings,
    SwitchProfileSettings,
    delete_password,
    load_password,
    save_password,
)
from .clients import RouterAddress, RouterClientBase
from .clients.registry import ROUTER_CLIENTS, make_client
from .devices.manager import DeviceManagerWidget
from .migration import (
    RouterCredentials,
    download_dhcp_profile,
    load_dhcp_profile,
    profile_from_json,
    profile_to_json,
    save_dhcp_profile,
    upload_dhcp_profile,
)
from .models import DhcpConfig, DhcpLease, LanGateway, StaticReservation
from .network_map import (
    NetworkMapRecord,
    NetworkMapSnapshot,
    SwitchSnapshot,
    build_network_map,
    collect_switch_snapshot,
    load_network_map_cache,
    save_network_map_cache,
)

log = logging.getLogger("network_manager.gui")


def _install_xtray_window_icon(*, app=None, window=None) -> None:
    try:
        from xtray import qt_assets
    except Exception:
        return
    try:
        if app is not None:
            qt_assets.set_application_window_icon(app)
        if window is not None:
            qt_assets.set_window_icon(window)
    except Exception:
        return


LEASE_PRESETS = [
    ("30 minuti", 1800),
    ("1 ora", 3600),
    ("6 ore", 21600),
    ("12 ore", 43200),
    ("1 giorno", 86400),
    ("2 giorni", 172800),
    ("7 giorni", 604800),
]


class Worker(QObject):
    """Runs a single callable in a thread, emits result or error."""

    done = Signal(object)
    failed = Signal(str)
    progress = Signal(int, str)

    def __init__(self, fn, *args, with_progress: bool = False, **kwargs):
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self._with_progress = with_progress

    def run(self):
        try:
            if self._with_progress:
                self._kwargs["progress"] = self.progress.emit
            result = self._fn(*self._args, **self._kwargs)
        except Exception as e:
            tb = traceback.format_exc()
            log.error("Worker fallito: %s: %s\n%s", type(e).__name__, e, tb)
            self.failed.emit(f"{type(e).__name__}: {e}\n\n{tb}")
            return
        self.done.emit(result)


_MAC_REGEX = re.compile(r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$")

# Soft green used to flag cross-referenced rows (lease / reservation matches a saved device).
# Foreground is forced dark so the row stays readable under both light and dark themes.
_DEVICE_MATCH_BG = QBrush(QColor(220, 240, 220))
_DEVICE_MATCH_FG = QBrush(QColor(20, 40, 20))


def _normalize_mac(mac: str) -> str | None:
    """Normalize a MAC string. Returns None if invalid."""
    cleaned = mac.strip().replace("-", ":").upper()
    if not _MAC_REGEX.match(cleaned):
        return None
    return cleaned


def _mac_key(mac: str | None) -> str:
    """Normalize a MAC for cross-table comparison (hex-only, lowercase)."""
    if not mac:
        return ""
    return re.sub(r"[^0-9a-fA-F]", "", mac).lower()


class _SortableItem(QTableWidgetItem):
    """QTableWidgetItem that sorts by an explicit key, not by display text."""

    def __init__(self, text: str, sort_key):
        super().__init__(text)
        self._sort_key = sort_key

    def __lt__(self, other):
        try:
            return self._sort_key < other._sort_key
        except (AttributeError, TypeError):
            return super().__lt__(other)


def _ip_item(ip: str) -> _SortableItem:
    try:
        key = int(ipaddress.IPv4Address(ip))
    except (ValueError, ipaddress.AddressValueError):
        key = -1
    item = _SortableItem(ip, key)
    item.setTextAlignment(Qt.AlignCenter)
    return item


def _mac_item(mac: str) -> _SortableItem:
    item = _SortableItem(mac, mac.upper())
    item.setTextAlignment(Qt.AlignCenter)
    return item


def _int_item(value: str) -> _SortableItem:
    try:
        key = int(value)
    except (TypeError, ValueError):
        key = -1
    item = _SortableItem(value, key)
    item.setTextAlignment(Qt.AlignCenter)
    return item


def _text_item(value: str, center: bool = False) -> _SortableItem:
    item = _SortableItem(value, value.lower() if value else "")
    if center:
        item.setTextAlignment(Qt.AlignCenter)
    return item


class ReservationDialog(QDialog):
    """Modal dialog to add or edit a static DHCP reservation."""

    def __init__(self, parent=None, ip: str = "", mac: str = "", title: str = "Riservazione"):
        super().__init__(parent)
        self.setWindowTitle(title)
        _install_xtray_window_icon(window=self)
        layout = QFormLayout(self)
        self.ed_mac = QLineEdit(mac)
        self.ed_mac.setPlaceholderText("AA:BB:CC:DD:EE:FF")
        self.ed_ip = QLineEdit(ip)
        self.ed_ip.setPlaceholderText("192.168.1.50")
        layout.addRow("Indirizzo MAC:", self.ed_mac)
        layout.addRow("Indirizzo IP:", self.ed_ip)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        self.result_ip = ""
        self.result_mac = ""

    def _on_accept(self):
        mac = _normalize_mac(self.ed_mac.text())
        if not mac:
            QMessageBox.warning(self, "MAC non valido",
                                "Inserisci un MAC nel formato AA:BB:CC:DD:EE:FF.")
            return
        try:
            ipaddress.IPv4Address(self.ed_ip.text().strip())
        except ValueError:
            QMessageBox.warning(self, "IP non valido", "Inserisci un IPv4 valido.")
            return
        self.result_ip = self.ed_ip.text().strip()
        self.result_mac = mac
        self.accept()


class _StatusSink:
    def showMessage(self, _message: str) -> None:
        pass


class RouterDhcpPanel(QWidget):
    data_changed = Signal()

    def __init__(
        self,
        app_settings: AppSettings,
        switch_settings: SwitchProfileSettings,
        device_page: DeviceManagerWidget,
        *,
        status_bar=None,
        show_device_page=None,
        parent=None,
    ):
        super().__init__(parent)
        self.app_settings = app_settings
        self.switch_settings = switch_settings
        self.device_page = device_page
        self._status_bar = status_bar or _StatusSink()
        self._show_device_page = show_device_page or (lambda: None)
        self.client: RouterClientBase | None = None
        self._thread: QThread | None = None
        self._worker: Worker | None = None
        self._current_cfg: DhcpConfig | None = None
        self._current_gw: LanGateway | None = None
        self._leases: list[DhcpLease] = []
        self._leases_loaded = False
        self._reservations: list[StaticReservation] = []
        self._reservations_loaded = False

        self._build_ui()
        self._update_connected_state(False)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(self._build_connection_box())

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_config_tab(), "Configurazione DHCP")
        self.tabs.addTab(self._build_leases_tab(), "Lease attivi")
        self.tabs.addTab(self._build_reservations_tab(), "Prenotazioni statiche")
        self.tabs.addTab(self._build_migration_tab(), "Profilo DHCP")
        layout.addWidget(self.tabs, 1)
        self._apply_vendor_capabilities(self.switch_settings.vendor)

    def statusBar(self):
        return self._status_bar

    def active_leases(self) -> list[DhcpLease]:
        return list(self._leases)

    def reservation_macs(self) -> list[str]:
        return [item.mac for item in self._reservations]

    def has_lease_data(self) -> bool:
        return self._leases_loaded

    def has_reservation_data(self) -> bool:
        return self._reservations_loaded

    def has_network_map_data(self) -> bool:
        return any(
            (
                self._current_cfg is not None,
                self._current_gw is not None,
                self._leases_loaded,
                self._reservations_loaded,
            )
        )

    def network_map_snapshot(self, *, source: str = "panel", error: str = "") -> SwitchSnapshot:
        return SwitchSnapshot(
            profile_id=self.switch_settings.id,
            profile_label=self.switch_settings.label,
            host=self.switch_settings.host,
            vendor=self.switch_settings.vendor,
            vendor_label=ROUTER_CLIENTS.get(
                self.switch_settings.vendor,
                ROUTER_CLIENTS["technicolor_agmy2020"],
            ).label,
            gateway=self._current_gw,
            dhcp_config=self._current_cfg,
            leases=list(self._leases) if self._leases_loaded else [],
            reservations=list(self._reservations) if self._reservations_loaded else [],
            source=source,
            error=error,
        )

    def _build_connection_box(self) -> QGroupBox:
        box = QGroupBox("Connessione")
        form = QFormLayout(box)

        self.ed_host = QLineEdit(self.switch_settings.host)
        self.cmb_vendor = QComboBox()
        for key, spec in ROUTER_CLIENTS.items():
            self.cmb_vendor.addItem(spec.label, key)
        idx = self.cmb_vendor.findData(self.switch_settings.vendor)
        self.cmb_vendor.setCurrentIndex(idx if idx >= 0 else 0)
        self.cmb_vendor.currentIndexChanged.connect(self._on_vendor_changed)

        self.ed_user = QLineEdit(self.switch_settings.username)
        self.ed_pass = QLineEdit()
        self.ed_pass.setEchoMode(QLineEdit.Password)
        saved_pw = load_password(self.switch_settings.host, self.switch_settings.username)
        if saved_pw:
            self.ed_pass.setText(saved_pw)

        self.cb_remember = QCheckBox("Ricorda password (Windows Credential Manager)")
        self.cb_remember.setChecked(self.app_settings.remember_password)

        self.btn_connect = QPushButton("Connetti")
        self.btn_disconnect = QPushButton("Disconnetti")
        self.btn_connect.clicked.connect(self._on_connect)
        self.btn_disconnect.clicked.connect(self._on_disconnect)

        row = QHBoxLayout()
        row.addWidget(self.btn_connect)
        row.addWidget(self.btn_disconnect)
        row.addStretch(1)

        form.addRow("Modello switch:", self.cmb_vendor)
        form.addRow("Indirizzo switch:", self.ed_host)
        form.addRow("Utente:", self.ed_user)
        form.addRow("Password:", self.ed_pass)
        form.addRow("", self.cb_remember)
        form.addRow("", self._wrap(row))
        return box

    def _router_model_combo(self, current_vendor: str) -> QComboBox:
        combo = QComboBox()
        for key, spec in ROUTER_CLIENTS.items():
            combo.addItem(spec.label, key)
        idx = combo.findData(current_vendor)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        return combo

    def _build_config_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        info_box = QGroupBox("Informazioni LAN")
        info_form = QFormLayout(info_box)
        self.lbl_gateway = QLabel("-")
        self.lbl_netmask = QLabel("-")
        info_form.addRow("Gateway / IP router:", self.lbl_gateway)
        info_form.addRow("Subnet mask:", self.lbl_netmask)
        layout.addWidget(info_box)

        cfg_box = QGroupBox("Server DHCP")
        cfg_form = QFormLayout(cfg_box)

        self.chk_enable = QCheckBox("Server DHCP attivo")
        self.chk_l2relay = QCheckBox("DHCP L2 Relay attivo")
        self.ed_start = QLineEdit()
        self.ed_end = QLineEdit()
        self.ed_domain = QLineEdit()
        self.ed_pri_dns = QLineEdit()
        self.ed_sec_dns = QLineEdit()
        self.ed_pri_dns.setReadOnly(True)
        self.ed_sec_dns.setReadOnly(True)
        self.ed_pri_dns.setToolTip("Sola lettura: i DNS sono gestiti dalla WAN.")
        self.ed_sec_dns.setToolTip("Sola lettura: i DNS sono gestiti dalla WAN.")

        self.spin_lease = QSpinBox()
        self.spin_lease.setRange(60, 6048000)
        self.spin_lease.setSuffix(" s")
        self.spin_lease.setSingleStep(60)

        self.cmb_preset = QComboBox()
        self.cmb_preset.addItem("(personalizzato)", -1)
        for label, value in LEASE_PRESETS:
            self.cmb_preset.addItem(label, value)
        self.cmb_preset.currentIndexChanged.connect(self._on_preset_change)

        lease_row = QHBoxLayout()
        lease_row.addWidget(self.spin_lease, 1)
        lease_row.addWidget(QLabel("Preset:"))
        lease_row.addWidget(self.cmb_preset)

        cfg_form.addRow("", self.chk_enable)
        cfg_form.addRow("", self.chk_l2relay)
        cfg_form.addRow("IP iniziale:", self.ed_start)
        cfg_form.addRow("IP finale:", self.ed_end)
        cfg_form.addRow("Lease time:", self._wrap(lease_row))
        cfg_form.addRow("Dominio DHCP:", self.ed_domain)
        cfg_form.addRow("DNS primario (WAN):", self.ed_pri_dns)
        cfg_form.addRow("DNS secondario (WAN):", self.ed_sec_dns)
        layout.addWidget(cfg_box)

        btn_row = QHBoxLayout()
        self.btn_refresh = QPushButton("Rileggi dal router")
        self.btn_apply = QPushButton("Applica modifiche")
        self.btn_apply.setStyleSheet("font-weight: bold;")
        self.btn_refresh.clicked.connect(self._on_refresh_config)
        self.btn_apply.clicked.connect(self._on_apply_config)
        btn_row.addWidget(self.btn_refresh)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_apply)
        layout.addLayout(btn_row)
        layout.addStretch(1)
        return w

    def _build_leases_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        self.tbl_leases = QTableWidget(0, 5)
        self.tbl_leases.setHorizontalHeaderLabels(
            ["Hostname", "Indirizzo IP", "MAC", "Lease rimanente", "Sorgente"]
        )
        self.tbl_leases.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tbl_leases.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_leases.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl_leases.setSortingEnabled(True)
        self.tbl_leases.horizontalHeader().setSortIndicator(1, Qt.AscendingOrder)
        layout.addWidget(self.tbl_leases, 1)

        row = QHBoxLayout()
        self.btn_refresh_leases = QPushButton("Aggiorna")
        self.btn_use_as_reservation = QPushButton("Riserva IP per host selezionato")
        self.btn_use_as_reservation.setToolTip(
            "Usa MAC e IP del lease selezionato per creare una prenotazione statica."
        )
        self.btn_use_as_device = QPushButton("Salva come device")
        self.btn_use_as_device.setToolTip(
            "Salva hostname, IP e MAC del lease nella tab Device."
        )
        self.btn_refresh_leases.clicked.connect(self._on_refresh_leases)
        self.btn_use_as_reservation.clicked.connect(self._on_lease_to_reservation)
        self.btn_use_as_device.clicked.connect(self._on_lease_to_device)
        row.addWidget(self.btn_refresh_leases)
        row.addWidget(self.btn_use_as_reservation)
        row.addWidget(self.btn_use_as_device)
        row.addStretch(1)
        layout.addLayout(row)
        return w

    def _build_reservations_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        self.tbl_reservations = QTableWidget(0, 4)
        self.tbl_reservations.setHorizontalHeaderLabels(
            ["MAC", "Indirizzo IP", "Nome device", "Attiva"]
        )
        self.tbl_reservations.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tbl_reservations.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_reservations.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl_reservations.setSelectionMode(QTableWidget.ExtendedSelection)
        self.tbl_reservations.setSortingEnabled(True)
        self.tbl_reservations.horizontalHeader().setSortIndicator(1, Qt.AscendingOrder)
        self.tbl_reservations.doubleClicked.connect(self._on_edit_reservation)
        layout.addWidget(self.tbl_reservations, 1)

        row = QHBoxLayout()
        self.btn_refresh_res = QPushButton("Aggiorna")
        self.btn_add_res = QPushButton("Aggiungi...")
        self.btn_edit_res = QPushButton("Modifica...")
        self.btn_del_res = QPushButton("Elimina")
        self.btn_refresh_res.clicked.connect(self._on_refresh_reservations)
        self.btn_add_res.clicked.connect(self._on_add_reservation)
        self.btn_edit_res.clicked.connect(self._on_edit_reservation)
        self.btn_del_res.clicked.connect(self._on_delete_reservations)
        row.addWidget(self.btn_refresh_res)
        row.addStretch(1)
        row.addWidget(self.btn_add_res)
        row.addWidget(self.btn_edit_res)
        row.addWidget(self.btn_del_res)
        layout.addLayout(row)
        return w

    def _build_migration_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)

        forms_row = QHBoxLayout()
        src_box = QGroupBox("Carica da router")
        src_form = QFormLayout(src_box)
        self.cmb_mig_src_vendor = self._router_model_combo(self.switch_settings.vendor)
        self.ed_mig_src_host = QLineEdit(self.switch_settings.host)
        self.ed_mig_src_user = QLineEdit(self.switch_settings.username)
        self.ed_mig_src_pass = QLineEdit()
        self.ed_mig_src_pass.setEchoMode(QLineEdit.Password)
        src_form.addRow("Modello:", self.cmb_mig_src_vendor)
        src_form.addRow("Host:", self.ed_mig_src_host)
        src_form.addRow("Utente:", self.ed_mig_src_user)
        src_form.addRow("Password:", self.ed_mig_src_pass)

        dst_box = QGroupBox("Scarica su router")
        dst_form = QFormLayout(dst_box)
        self.cmb_mig_dst_vendor = self._router_model_combo(self.switch_settings.vendor)
        self.ed_mig_dst_host = QLineEdit(
            "192.168.1.2" if self.switch_settings.host != "192.168.1.2" else ""
        )
        self.ed_mig_dst_user = QLineEdit(self.switch_settings.username)
        self.ed_mig_dst_pass = QLineEdit()
        self.ed_mig_dst_pass.setEchoMode(QLineEdit.Password)
        dst_form.addRow("Modello:", self.cmb_mig_dst_vendor)
        dst_form.addRow("Host:", self.ed_mig_dst_host)
        dst_form.addRow("Utente:", self.ed_mig_dst_user)
        dst_form.addRow("Password:", self.ed_mig_dst_pass)

        forms_row.addWidget(src_box, 1)
        forms_row.addWidget(dst_box, 1)
        layout.addLayout(forms_row)

        profile_box = QGroupBox("Profilo DHCP")
        profile_layout = QVBoxLayout(profile_box)
        profile_row = QHBoxLayout()
        self.ed_mig_profile_name = QLineEdit("dhcp_profile")
        profile_row.addWidget(QLabel("Nome profilo:"))
        profile_row.addWidget(self.ed_mig_profile_name, 1)
        profile_layout.addLayout(profile_row)

        profile_form = QFormLayout()
        self.chk_profile_enable = QCheckBox("Server DHCP attivo")
        self.chk_profile_enable.setChecked(True)
        self.ed_profile_gateway = QLineEdit()
        self.ed_profile_gateway.setPlaceholderText("192.168.1.1")
        self.ed_profile_netmask = QLineEdit()
        self.ed_profile_netmask.setPlaceholderText("255.255.255.0")
        self.ed_profile_start = QLineEdit()
        self.ed_profile_start.setPlaceholderText("192.168.1.2")
        self.ed_profile_end = QLineEdit()
        self.ed_profile_end.setPlaceholderText("192.168.1.254")
        self.ed_profile_domain = QLineEdit()

        self.spin_profile_lease = QSpinBox()
        self.spin_profile_lease.setRange(60, 6048000)
        self.spin_profile_lease.setSuffix(" s")
        self.spin_profile_lease.setSingleStep(60)

        self.cmb_profile_preset = QComboBox()
        self.cmb_profile_preset.addItem("(personalizzato)", -1)
        for label, value in LEASE_PRESETS:
            self.cmb_profile_preset.addItem(label, value)
        self.cmb_profile_preset.currentIndexChanged.connect(self._on_profile_preset_change)

        profile_lease_row = QHBoxLayout()
        profile_lease_row.addWidget(self.spin_profile_lease, 1)
        profile_lease_row.addWidget(QLabel("Preset:"))
        profile_lease_row.addWidget(self.cmb_profile_preset)

        profile_form.addRow("", self.chk_profile_enable)
        profile_form.addRow("Gateway / IP router:", self.ed_profile_gateway)
        profile_form.addRow("Subnet mask:", self.ed_profile_netmask)
        profile_form.addRow("IP iniziale:", self.ed_profile_start)
        profile_form.addRow("IP finale:", self.ed_profile_end)
        profile_form.addRow("Lease time:", self._wrap(profile_lease_row))
        profile_form.addRow("Dominio DHCP:", self.ed_profile_domain)
        profile_layout.addLayout(profile_form)

        self.txt_profile_editor = QPlainTextEdit()
        self.txt_profile_editor.setMinimumHeight(180)
        self.txt_profile_editor.setPlaceholderText(
            "Carica un profilo oppure usa il JSON per modificare le prenotazioni statiche."
        )
        profile_layout.addWidget(self.txt_profile_editor, 1)
        layout.addWidget(profile_box, 2)

        self.progress_migration = QProgressBar()
        self.progress_migration.setRange(0, 100)
        self.progress_migration.setValue(0)
        layout.addWidget(self.progress_migration)

        self.txt_migration = QPlainTextEdit()
        self.txt_migration.setReadOnly(True)
        self.txt_migration.setMaximumHeight(100)
        self.txt_migration.setPlainText(
            "Flusso: carica config da un router, modifica e salva il profilo, "
            "poi scarica config sul nuovo router. La sorgente non viene modificata."
        )
        layout.addWidget(self.txt_migration)

        row = QHBoxLayout()
        self.btn_upload_dhcp = QPushButton("Carica config dal router")
        self.btn_load_profile = QPushButton("Carica profilo")
        self.btn_save_profile = QPushButton("Salva profilo")
        self.btn_download_dhcp = QPushButton("Scarica config sul router")
        self.btn_download_dhcp.setStyleSheet("font-weight: bold;")
        self.btn_upload_dhcp.clicked.connect(self._on_upload_dhcp_profile)
        self.btn_load_profile.clicked.connect(self._on_load_dhcp_profile)
        self.btn_save_profile.clicked.connect(self._on_save_dhcp_profile)
        self.btn_download_dhcp.clicked.connect(self._on_download_dhcp_profile)
        row.addWidget(self.btn_upload_dhcp)
        row.addWidget(self.btn_load_profile)
        row.addWidget(self.btn_save_profile)
        row.addStretch(1)
        row.addWidget(self.btn_download_dhcp)
        layout.addLayout(row)
        return w

    def _wrap(self, layout) -> QWidget:
        w = QWidget()
        w.setLayout(layout)
        return w

    def _update_connected_state(self, connected: bool) -> None:
        for w in (
            self.cmb_vendor,
            self.ed_host,
            self.ed_user,
            self.ed_pass,
            self.cb_remember,
            self.btn_connect,
        ):
            w.setEnabled(not connected)
        self.btn_disconnect.setEnabled(connected)
        for w in (
            self.chk_enable,
            self.chk_l2relay,
            self.ed_start,
            self.ed_end,
            self.ed_domain,
            self.spin_lease,
            self.cmb_preset,
            self.btn_refresh,
            self.btn_apply,
            self.btn_refresh_leases,
            self.btn_use_as_reservation,
            self.btn_use_as_device,
            self.btn_refresh_res,
            self.btn_add_res,
            self.btn_edit_res,
            self.btn_del_res,
        ):
            w.setEnabled(connected)
        self._apply_vendor_capabilities(self._selected_vendor())

    def _selected_vendor(self) -> str:
        data = self.cmb_vendor.currentData()
        return str(data or self.switch_settings.vendor or "technicolor_agmy2020")

    def _on_vendor_changed(self) -> None:
        vendor = self._selected_vendor()
        self._apply_vendor_capabilities(vendor)

    def _apply_vendor_capabilities(self, vendor: str) -> None:
        if not hasattr(self, "chk_l2relay"):
            return
        spec = ROUTER_CLIENTS.get(vendor, ROUTER_CLIENTS["technicolor_agmy2020"])
        supports_l2 = bool(getattr(spec.client_cls, "supports_l2_relay", True))
        self.chk_l2relay.setVisible(supports_l2)
        self.chk_l2relay.setEnabled(self.client is not None and supports_l2)

    def _on_preset_change(self, idx: int) -> None:
        data = self.cmb_preset.itemData(idx)
        if isinstance(data, int) and data > 0:
            self.spin_lease.setValue(data)

    def _on_profile_preset_change(self, idx: int) -> None:
        data = self.cmb_profile_preset.itemData(idx)
        if isinstance(data, int) and data > 0:
            self.spin_profile_lease.setValue(data)

    def _source_credentials(self, *, require_password: bool = True) -> RouterCredentials | None:
        source = RouterCredentials(
            vendor=str(self.cmb_mig_src_vendor.currentData()),
            host=self.ed_mig_src_host.text().strip(),
            username=self.ed_mig_src_user.text().strip(),
            password=self.ed_mig_src_pass.text(),
        )
        if not source.host or not source.username or (require_password and not source.password):
            QMessageBox.warning(
                self,
                "Dati sorgente mancanti",
                "Compila host, utente e password della sorgente.",
            )
            return None
        return source

    def _target_credentials(self) -> RouterCredentials | None:
        target = RouterCredentials(
            vendor=str(self.cmb_mig_dst_vendor.currentData()),
            host=self.ed_mig_dst_host.text().strip(),
            username=self.ed_mig_dst_user.text().strip(),
            password=self.ed_mig_dst_pass.text(),
        )
        if not target.host or not target.username or not target.password:
            QMessageBox.warning(
                self,
                "Dati destinazione mancanti",
                "Compila host, utente e password della destinazione.",
            )
            return None
        return target

    def _set_migration_progress(self, value: int, message: str) -> None:
        self.progress_migration.setValue(value)
        if message:
            self.txt_migration.appendPlainText(message)
            self.statusBar().showMessage(message)

    def _set_migration_buttons_enabled(self, enabled: bool) -> None:
        for widget in (
            self.btn_upload_dhcp,
            self.btn_load_profile,
            self.btn_save_profile,
            self.btn_download_dhcp,
        ):
            widget.setEnabled(enabled)

    def _profile_from_editor(self):
        try:
            profile = profile_from_json(self.txt_profile_editor.toPlainText())
        except ValueError as exc:
            QMessageBox.warning(self, "Profilo non valido", str(exc))
            return None
        name = self.ed_mig_profile_name.text().strip()
        if name:
            profile.name = name
        return self._profile_with_form_values(profile)

    def _set_profile_editor(self, profile) -> None:
        self.ed_mig_profile_name.setText(profile.name)
        self._apply_profile_to_form(profile)
        self.txt_profile_editor.setPlainText(profile_to_json(profile))

    def _apply_profile_to_form(self, profile) -> None:
        cfg = profile.dhcp_config
        gateway = profile.gateway
        self.chk_profile_enable.setChecked(cfg.enable)
        self.ed_profile_gateway.setText(gateway.ipaddr if gateway else "")
        self.ed_profile_netmask.setText(gateway.subnetmask if gateway else "")
        self.ed_profile_start.setText(cfg.start_ip)
        self.ed_profile_end.setText(cfg.end_ip)
        self.ed_profile_domain.setText(cfg.domain_name)
        self.spin_profile_lease.setValue(cfg.lease_time or 86400)
        for i in range(self.cmb_profile_preset.count()):
            if self.cmb_profile_preset.itemData(i) == cfg.lease_time:
                self.cmb_profile_preset.setCurrentIndex(i)
                break
        else:
            self.cmb_profile_preset.setCurrentIndex(0)

    def _profile_with_form_values(self, profile):
        gateway_text = self.ed_profile_gateway.text().strip()
        mask_text = self.ed_profile_netmask.text().strip()
        start_text = self.ed_profile_start.text().strip()
        end_text = self.ed_profile_end.text().strip()
        try:
            start_ip = ipaddress.IPv4Address(start_text)
            end_ip = ipaddress.IPv4Address(end_text)
        except ValueError:
            QMessageBox.warning(
                self,
                "IP profilo non valido",
                "Inserisci indirizzi IPv4 validi per il range DHCP.",
            )
            return None
        if int(end_ip) < int(start_ip):
            QMessageBox.warning(
                self,
                "Range profilo non valido",
                "L'IP finale del profilo deve essere maggiore di quello iniziale.",
            )
            return None

        gateway = None
        if gateway_text or mask_text:
            try:
                gateway_ip = ipaddress.IPv4Address(gateway_text)
                mask_ip = ipaddress.IPv4Address(mask_text)
                network = ipaddress.IPv4Network(f"{gateway_ip}/{mask_ip}", strict=False)
            except ValueError:
                QMessageBox.warning(
                    self,
                    "Gateway profilo non valido",
                    "Inserisci gateway e subnet mask IPv4 validi.",
                )
                return None
            if start_ip not in network or end_ip not in network:
                QMessageBox.warning(
                    self,
                    "Range fuori subnet",
                    f"Il range DHCP non rientra nella subnet {network}.",
                )
                return None
            if start_ip <= gateway_ip <= end_ip:
                QMessageBox.warning(
                    self,
                    "Gateway nel pool DHCP",
                    "Il gateway non puo' essere compreso nel range DHCP.",
                )
                return None
            gateway = LanGateway(ipaddr=str(gateway_ip), subnetmask=str(mask_ip))

        profile.dhcp_config = replace(
            profile.dhcp_config,
            enable=self.chk_profile_enable.isChecked(),
            start_ip=str(start_ip),
            end_ip=str(end_ip),
            lease_time=int(self.spin_profile_lease.value()),
            domain_name=self.ed_profile_domain.text().strip(),
        )
        profile.gateway = gateway
        self.txt_profile_editor.setPlainText(profile_to_json(profile))
        return profile

    def _on_upload_dhcp_profile(self) -> None:
        source = self._source_credentials()
        if source is None:
            return
        self.progress_migration.setValue(0)
        self.txt_migration.setPlainText(f"Upload config da {source.host}...")
        self._set_migration_buttons_enabled(False)

        def done(result, err):
            self._set_migration_buttons_enabled(True)
            if err:
                QMessageBox.critical(self, "Upload config fallito", err)
                self.statusBar().showMessage("Upload config fallito.")
                return
            profile = result
            self._set_profile_editor(profile)
            self.progress_migration.setValue(100)
            self.statusBar().showMessage("Upload config completato.")

        self._run_async(
            upload_dhcp_profile,
            done,
            source,
            on_progress=self._set_migration_progress,
        )

    def _on_save_dhcp_profile(self) -> None:
        profile = self._profile_from_editor()
        if profile is None:
            return
        default_name = f"{profile.name or 'dhcp_profile'}.json"
        path_text, _selected_filter = QFileDialog.getSaveFileName(
            self,
            "Salva profilo DHCP",
            default_name,
            "Profili DHCP (*.json);;Tutti i file (*)",
        )
        if not path_text:
            return
        path = save_dhcp_profile(profile, Path(path_text))
        self.txt_migration.appendPlainText(f"Profilo salvato: {path}")
        self.statusBar().showMessage(f"Profilo salvato: {path}")

    def _on_load_dhcp_profile(self) -> None:
        path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            "Carica profilo DHCP",
            "",
            "Profili DHCP (*.json);;Tutti i file (*)",
        )
        if not path:
            return
        try:
            profile = load_dhcp_profile(Path(path))
        except Exception as exc:
            QMessageBox.warning(self, "Profilo non valido", str(exc))
            return
        self._set_profile_editor(profile)
        self.txt_migration.appendPlainText(f"Profilo caricato: {path}")
        self.statusBar().showMessage(f"Profilo caricato: {path}")

    def _on_download_dhcp_profile(self) -> None:
        target = self._target_credentials()
        if target is None:
            return
        profile = self._profile_from_editor()
        if profile is None:
            return

        msg = (
            f"Applicare il profilo '{profile.name}' a {target.host}?\n\n"
            "La sorgente non verra' modificata."
        )
        if (
            QMessageBox.question(
                self,
                "Conferma download DHCP",
                msg,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return

        self.progress_migration.setValue(0)
        self.txt_migration.setPlainText(f"Download profilo verso {target.host}...")
        self._set_migration_buttons_enabled(False)

        def do_download(progress):
            return download_dhcp_profile(
                profile,
                target,
                progress=progress,
            )

        def done(result, err):
            self._set_migration_buttons_enabled(True)
            if err:
                QMessageBox.critical(self, "Download config fallito", err)
                self.statusBar().showMessage("Download config fallito.")
                self.txt_migration.appendPlainText(
                    "Operazione interrotta. La sorgente non viene mai modificata "
                    "da questo workflow."
                )
                return
            self._show_migration_result(result, title="Download completato")

        self._run_async(do_download, done, on_progress=self._set_migration_progress)

    def _show_migration_result(self, result, *, title: str) -> None:
        backup_line = f"Backup salvato: {result.backup_path}\n" if result.backup_path else ""
        summary = (
            backup_line
            + f"Sorgente profilo: {result.source_host or '-'}\n"
            f"Destinazione: {result.target_host}\n"
            f"Prenotazioni aggiunte: {result.added_reservations}\n"
            f"Prenotazioni modificate: {result.modified_reservations}\n"
            f"Prenotazioni gia' presenti: {result.unchanged_reservations}\n"
            f"Prenotazioni disabilitate saltate: {result.skipped_disabled_reservations}"
        )
        self.txt_migration.appendPlainText(summary)
        self.progress_migration.setValue(100)
        self.statusBar().showMessage(title)
        QMessageBox.information(self, title, summary)

    def _run_async(self, fn, on_done, *args, on_progress=None, **kwargs) -> None:
        if self._thread is not None:
            QMessageBox.information(
                self, "Operazione in corso", "Attendi il completamento dell'operazione precedente."
            )
            return
        self._pending_callback = on_done
        self._thread = QThread()
        self._worker = Worker(fn, *args, with_progress=on_progress is not None, **kwargs)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.done.connect(self._on_worker_done)
        self._worker.failed.connect(self._on_worker_failed)
        if on_progress is not None:
            self._worker.progress.connect(on_progress)
        self._thread.start()

    def shutdown(self) -> None:
        self._pending_callback = None
        if self._thread is not None:
            try:
                if self._thread.isRunning():
                    self._thread.quit()
                    self._thread.wait(3000)
            except RuntimeError:
                pass
            self._thread = None
            self._worker = None

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt signature)
        self.shutdown()
        super().closeEvent(event)

    def _on_worker_done(self, result) -> None:
        self._async_finished(result, None)

    def _on_worker_failed(self, err: str) -> None:
        self._async_finished(None, err)

    def _async_finished(self, result, err: str | None) -> None:
        cb = getattr(self, "_pending_callback", None)
        self._pending_callback = None
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait()
            self._thread.deleteLater()
            self._thread = None
            self._worker = None
        if cb is not None:
            cb(result, err)

    def _on_connect(self) -> None:
        host = self.ed_host.text().strip()
        user = self.ed_user.text().strip()
        pw = self.ed_pass.text()
        if not host or not user or not pw:
            QMessageBox.warning(self, "Dati mancanti", "Compila host, utente e password.")
            return

        vendor = self._selected_vendor()
        self.switch_settings.host = host
        self.switch_settings.username = user
        self.switch_settings.vendor = vendor
        self.app_settings.host = host
        self.app_settings.username = user
        self.app_settings.vendor = vendor
        self.app_settings.remember_password = self.cb_remember.isChecked()
        self.app_settings.save()
        if self.cb_remember.isChecked():
            if not save_password(host, user, pw):
                log.warning("Impossibile salvare la password (keyring assente?).")
        else:
            delete_password(host, user)

        self.statusBar().showMessage(f"Connessione a {host}...")
        client = make_client(vendor, RouterAddress(host=host))

        def do_login():
            client.login(user, pw)
            cfg, gw, _token = client.get_dhcp_config()
            return client, cfg, gw

        def done(result, err):
            if err:
                QMessageBox.critical(self, "Login fallito", err)
                self.statusBar().showMessage("Login fallito.")
                return
            self.client, cfg, gw = result
            self._apply_config_to_form(cfg, gw)
            self._update_connected_state(True)
            self.statusBar().showMessage(f"Connesso a {host}.")

        self._run_async(do_login, done)

    def _on_disconnect(self) -> None:
        if self.client is not None:
            try:
                self.client.logout()
            except Exception:
                pass
        self.client = None
        self._current_cfg = None
        self._current_gw = None
        self._reservations = []
        self._leases = []
        self._reservations_loaded = False
        self._leases_loaded = False
        self.lbl_gateway.setText("-")
        self.lbl_netmask.setText("-")
        self.tbl_leases.setRowCount(0)
        self.tbl_reservations.setRowCount(0)
        self._update_connected_state(False)
        self.data_changed.emit()
        self.statusBar().showMessage("Disconnesso.")

    def _on_devices_changed(self) -> None:
        """Re-color cross-referenced rows when the device list changes."""
        if self._leases:
            self._populate_leases(self._leases)
        if self._reservations:
            self._populate_reservations(self._reservations)

    def _apply_config_to_form(self, cfg: DhcpConfig, gw: LanGateway | None) -> None:
        self._current_cfg = cfg
        self._current_gw = gw
        if gw:
            self.lbl_gateway.setText(gw.ipaddr)
            self.lbl_netmask.setText(gw.subnetmask)
        else:
            self.lbl_gateway.setText("-")
            self.lbl_netmask.setText("-")
        self.chk_enable.setChecked(cfg.enable)
        self.chk_l2relay.setChecked(cfg.l2_relay_enable)
        self.ed_start.setText(cfg.start_ip)
        self.ed_end.setText(cfg.end_ip)
        self.ed_domain.setText(cfg.domain_name)
        self.ed_pri_dns.setText(cfg.primary_dns)
        self.ed_sec_dns.setText(cfg.secondary_dns)
        self.spin_lease.setValue(cfg.lease_time or 86400)
        for i in range(self.cmb_preset.count()):
            if self.cmb_preset.itemData(i) == cfg.lease_time:
                self.cmb_preset.setCurrentIndex(i)
                break
        else:
            self.cmb_preset.setCurrentIndex(0)

    def _form_to_config(self) -> DhcpConfig | None:
        if self._current_cfg is None:
            QMessageBox.warning(self, "Errore", "Nessuna configurazione caricata.")
            return None
        start = self.ed_start.text().strip()
        end = self.ed_end.text().strip()
        try:
            start_ip = ipaddress.IPv4Address(start)
            end_ip = ipaddress.IPv4Address(end)
        except ValueError:
            QMessageBox.warning(self, "IP non valido", "Inserisci due indirizzi IPv4 validi.")
            return None
        if int(end_ip) < int(start_ip):
            QMessageBox.warning(self, "Range non valido", "L'IP finale deve essere maggiore di quello iniziale.")
            return None
        if self._current_gw:
            try:
                gw_ip = ipaddress.IPv4Address(self._current_gw.ipaddr)
                mask = ipaddress.IPv4Address(self._current_gw.subnetmask)
                net = ipaddress.IPv4Network(f"{gw_ip}/{mask}", strict=False)
                if start_ip not in net or end_ip not in net:
                    if (
                        QMessageBox.question(
                            self,
                            "Range fuori subnet",
                            f"Il range non rientra nella subnet {net}. Procedo lo stesso?",
                            QMessageBox.Yes | QMessageBox.No,
                        )
                        != QMessageBox.Yes
                    ):
                        return None
            except ValueError:
                pass

        new_cfg = replace(
            self._current_cfg,
            enable=self.chk_enable.isChecked(),
            l2_relay_enable=(
                self.chk_l2relay.isChecked()
                if self.chk_l2relay.isVisible()
                else self._current_cfg.l2_relay_enable
            ),
            start_ip=str(start_ip),
            end_ip=str(end_ip),
            lease_time=int(self.spin_lease.value()),
            domain_name=self.ed_domain.text().strip(),
        )
        return new_cfg

    def _on_refresh_config(self) -> None:
        if self.client is None:
            return
        self.statusBar().showMessage("Rilettura configurazione...")
        client = self.client

        def do_read():
            cfg, gw, _ = client.get_dhcp_config()
            return cfg, gw

        def done(result, err):
            if err:
                self._handle_async_error("Lettura DHCP fallita", err)
                return
            cfg, gw = result
            self._apply_config_to_form(cfg, gw)
            self.statusBar().showMessage("Configurazione aggiornata.")

        self._run_async(do_read, done)

    def _on_apply_config(self) -> None:
        if self.client is None:
            return
        new_cfg = self._form_to_config()
        if new_cfg is None:
            return
        old = self._current_cfg
        assert old is not None
        diffs = []
        field_names = ["enable", "start_ip", "end_ip", "lease_time", "domain_name"]
        if self.chk_l2relay.isVisible():
            field_names.insert(1, "l2_relay_enable")
        for field_name in field_names:
            old_val = getattr(old, field_name)
            new_val = getattr(new_cfg, field_name)
            if old_val != new_val:
                diffs.append(f"  {field_name}: {old_val!r} -> {new_val!r}")
        if not diffs:
            QMessageBox.information(self, "Nessuna modifica", "I valori sono identici a quelli letti.")
            return
        msg = (
            "Conferma applicazione delle seguenti modifiche al router:\n\n"
            + "\n".join(diffs)
            + "\n\nUna configurazione errata può rendere la LAN inutilizzabile."
        )
        if (
            QMessageBox.question(
                self, "Confermi?", msg, QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            != QMessageBox.Yes
        ):
            return

        self.statusBar().showMessage("Applicazione in corso...")
        client = self.client

        def do_apply():
            client.set_dhcp_config(new_cfg)
            cfg, gw, _ = client.get_dhcp_config()
            return cfg, gw

        def done(result, err):
            if err:
                self._handle_async_error("Applicazione fallita", err)
                return
            cfg, gw = result
            self._apply_config_to_form(cfg, gw)
            self.statusBar().showMessage("Modifiche applicate.")
            QMessageBox.information(self, "Fatto", "Configurazione applicata correttamente.")

        self._run_async(do_apply, done)

    def _on_refresh_leases(self) -> None:
        if self.client is None:
            return
        self.statusBar().showMessage("Lettura lease...")
        client = self.client

        def do_read():
            return client.get_leases()

        def done(result, err):
            if err:
                self._handle_async_error("Lettura lease fallita", err)
                return
            self._populate_leases(result)
            self.statusBar().showMessage(f"{len(result)} lease trovati.")

        self._run_async(do_read, done)

    def _populate_leases(self, leases: list[DhcpLease]) -> None:
        self._leases = list(leases)
        self._leases_loaded = True
        device_macs = {
            _mac_key(d.mac) for d in self.device_page.current_devices() if d.mac
        }
        device_macs.discard("")
        self.tbl_leases.setSortingEnabled(False)
        self.tbl_leases.setRowCount(len(leases))
        for r, ls in enumerate(leases):
            items = (
                _text_item(ls.hostname),
                _ip_item(ls.ip),
                _mac_item(ls.mac),
                _int_item(ls.lease_remaining),
                _text_item(ls.address_source, center=True),
            )
            highlight = _mac_key(ls.mac) in device_macs
            for col, item in enumerate(items):
                if highlight:
                    item.setBackground(_DEVICE_MATCH_BG)
                    item.setForeground(_DEVICE_MATCH_FG)
                self.tbl_leases.setItem(r, col, item)
        self.tbl_leases.setSortingEnabled(True)
        self.data_changed.emit()

    def _on_lease_to_reservation(self) -> None:
        rows = self.tbl_leases.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, "Seleziona", "Seleziona prima un lease.")
            return
        r = rows[0].row()
        ip = self.tbl_leases.item(r, 1).text()
        mac = self.tbl_leases.item(r, 2).text()
        self._open_add_reservation_dialog(ip=ip, mac=mac)

    def _on_lease_to_device(self) -> None:
        rows = self.tbl_leases.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, "Seleziona", "Seleziona prima un lease.")
            return
        row = rows[0].row()
        hostname = self.tbl_leases.item(row, 0).text().strip()
        ip = self.tbl_leases.item(row, 1).text().strip()
        mac = self.tbl_leases.item(row, 2).text().strip()
        name = hostname or f"Device {ip}"
        try:
            device = self.device_page.save_device(name=name, ip=ip, mac=mac or None)
        except Exception as exc:
            QMessageBox.critical(self, "Salvataggio device fallito", str(exc))
            return
        self._show_device_page()
        self.statusBar().showMessage(f"Device PC salvato: {device.name}.")

    def _on_refresh_reservations(self) -> None:
        if self.client is None:
            return
        self.statusBar().showMessage("Lettura prenotazioni...")
        client = self.client

        def do_read():
            return client.get_static_reservations()

        def done(result, err):
            if err:
                self._handle_async_error("Lettura prenotazioni fallita", err)
                return
            res, _token = result
            self._reservations = res
            self._populate_reservations(res)
            self.statusBar().showMessage(f"{len(res)} prenotazioni statiche.")

        self._run_async(do_read, done)

    def _populate_reservations(self, items: list[StaticReservation]) -> None:
        device_name_by_mac: dict[str, str] = {}
        for d in self.device_page.current_devices():
            key = _mac_key(d.mac)
            if key:
                device_name_by_mac[key] = d.name
        self.tbl_reservations.setSortingEnabled(False)
        self.tbl_reservations.setRowCount(len(items))
        for r, item in enumerate(items):
            mac_cell = _mac_item(item.mac)
            mac_cell.setData(Qt.UserRole, item)
            ip_cell = _ip_item(item.ip)
            device_name = device_name_by_mac.get(_mac_key(item.mac), "")
            name_cell = _text_item(device_name)
            enabled_text = "Sì" if item.enable else "No"
            enabled_cell = _text_item(enabled_text, center=True)
            highlight = bool(device_name)
            cells = (mac_cell, ip_cell, name_cell, enabled_cell)
            for col, cell in enumerate(cells):
                if highlight:
                    cell.setBackground(_DEVICE_MATCH_BG)
                    cell.setForeground(_DEVICE_MATCH_FG)
                self.tbl_reservations.setItem(r, col, cell)
        self.tbl_reservations.setSortingEnabled(True)
        self._reservations_loaded = True
        self.data_changed.emit()

    def _selected_reservations(self) -> list[StaticReservation]:
        """Return the reservation objects for the currently-selected rows."""
        rows = self.tbl_reservations.selectionModel().selectedRows()
        out: list[StaticReservation] = []
        for r in rows:
            cell = self.tbl_reservations.item(r.row(), 0)
            if cell is None:
                continue
            obj = cell.data(Qt.UserRole)
            if isinstance(obj, StaticReservation):
                out.append(obj)
        return out

    def _on_add_reservation(self) -> None:
        self._open_add_reservation_dialog()

    def _open_add_reservation_dialog(self, ip: str = "", mac: str = "") -> None:
        if self.client is None:
            return
        dlg = ReservationDialog(self, ip=ip, mac=mac, title="Aggiungi prenotazione")
        if dlg.exec() != QDialog.Accepted:
            return
        client = self.client
        new_ip, new_mac = dlg.result_ip, dlg.result_mac

        def do_add():
            client.add_static_reservation(new_ip, new_mac)
            res, _ = client.get_static_reservations()
            return res

        def done(result, err):
            if err:
                self._handle_async_error("Aggiunta prenotazione fallita", err)
                return
            self._reservations = result
            self._populate_reservations(result)
            self.statusBar().showMessage("Prenotazione aggiunta.")

        self.statusBar().showMessage("Aggiunta prenotazione...")
        self._run_async(do_add, done)

    def _on_edit_reservation(self) -> None:
        if self.client is None:
            return
        selected = self._selected_reservations()
        if not selected:
            QMessageBox.information(self, "Seleziona", "Seleziona una riga da modificare.")
            return
        if len(selected) > 1:
            QMessageBox.information(
                self, "Selezione multipla",
                "Per modificare seleziona una sola riga."
            )
            return
        target = selected[0]
        dlg = ReservationDialog(self, ip=target.ip, mac=target.mac,
                                title=f"Modifica {target.mac}")
        if dlg.exec() != QDialog.Accepted:
            return
        client = self.client
        domain = target.domain
        new_ip, new_mac = dlg.result_ip, dlg.result_mac

        def do_modify():
            client.modify_static_reservation(domain, new_ip, new_mac)
            res, _ = client.get_static_reservations()
            return res

        def done(result, err):
            if err:
                self._handle_async_error("Modifica prenotazione fallita", err)
                return
            self._reservations = result
            self._populate_reservations(result)
            self.statusBar().showMessage("Prenotazione modificata.")

        self.statusBar().showMessage("Modifica in corso...")
        self._run_async(do_modify, done)

    def _on_delete_reservations(self) -> None:
        if self.client is None:
            return
        targets = self._selected_reservations()
        if not targets:
            QMessageBox.information(self, "Seleziona", "Seleziona una o più righe.")
            return
        msg = "Eliminare le seguenti prenotazioni?\n\n" + "\n".join(
            f"  - {t.mac}  ->  {t.ip}" for t in targets
        )
        if QMessageBox.question(self, "Conferma", msg) != QMessageBox.Yes:
            return
        client = self.client
        domains = [t.domain for t in targets]

        def do_delete():
            client.delete_static_reservations(domains)
            res, _ = client.get_static_reservations()
            return res

        def done(result, err):
            if err:
                self._handle_async_error("Eliminazione fallita", err)
                return
            self._reservations = result
            self._populate_reservations(result)
            self.statusBar().showMessage(f"Eliminate {len(domains)} prenotazioni.")

        self.statusBar().showMessage("Eliminazione...")
        self._run_async(do_delete, done)

    def _handle_async_error(self, title: str, err: str) -> None:
        is_session = "SessionError" in err or "Sessione scaduta" in err
        is_login = "LoginError" in err
        QMessageBox.critical(self, title, err)
        if is_session or is_login:
            self.statusBar().showMessage("Sessione scaduta. Riconnettiti.")
            self._on_disconnect()
        else:
            self.statusBar().showMessage("Errore.")

    def forget_password(self) -> None:
        delete_password(self.switch_settings.host, self.switch_settings.username)
        self.cb_remember.setChecked(False)
        self.app_settings.remember_password = False
        self.app_settings.save()
        QMessageBox.information(self, "Fatto", "Password rimossa dalla Credential Manager.")

    def _forget_password(self) -> None:
        self.forget_password()


class NetworkMapWidget(QWidget):
    def __init__(
        self,
        app_settings: AppSettings,
        switch_panels: list[RouterDhcpPanel],
        device_page: DeviceManagerWidget,
        *,
        status_bar=None,
        parent=None,
    ):
        super().__init__(parent)
        self.app_settings = app_settings
        self.switch_panels = switch_panels
        self.device_page = device_page
        self._status_bar = status_bar or _StatusSink()
        self._thread: QThread | None = None
        self._worker: Worker | None = None
        self._pending_callback = None
        self._snapshot = NetworkMapSnapshot()
        self._records: list[NetworkMapRecord] = []

        self._build_ui()
        self._apply_snapshot(NetworkMapSnapshot())

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        top = QHBoxLayout()
        self.btn_refresh_map = QPushButton("Aggiorna mappa")
        self.btn_save_device = QPushButton("Salva/aggiorna come device")
        self.btn_refresh_map.clicked.connect(self.refresh_async)
        self.btn_save_device.clicked.connect(self._on_save_selected_device)
        top.addWidget(self.btn_refresh_map)
        top.addWidget(self.btn_save_device)
        top.addStretch(1)
        layout.addLayout(top)

        filters = QHBoxLayout()
        self.cmb_switch_filter = QComboBox()
        self.cmb_status_filter = QComboBox()
        self.cmb_interface_filter = QComboBox()
        self.cmb_persistence_filter = QComboBox()
        self.cmb_status_filter.addItem("Tutti gli stati", "all")
        self.cmb_status_filter.addItem("Gateway", "gateway")
        self.cmb_status_filter.addItem("DHCP client", "dhcp_client")
        self.cmb_status_filter.addItem("Reserved", "reserved")
        self.cmb_status_filter.addItem("Static", "static")
        self.cmb_interface_filter.addItem("Tutte le interfacce", "all")
        self.cmb_interface_filter.addItem("Wi-Fi", "wifi")
        self.cmb_interface_filter.addItem("Ethernet", "ethernet")
        self.cmb_interface_filter.addItem("Sconosciuta", "unknown")
        self.cmb_persistence_filter.addItem("Tutti", "all")
        self.cmb_persistence_filter.addItem("Persistenti", "persistent")
        self.cmb_persistence_filter.addItem("Transient", "transient")
        for combo in (
            self.cmb_switch_filter,
            self.cmb_status_filter,
            self.cmb_interface_filter,
            self.cmb_persistence_filter,
        ):
            combo.currentIndexChanged.connect(self._populate_table)
        filters.addWidget(QLabel("Switch/AP:"))
        filters.addWidget(self.cmb_switch_filter, 1)
        filters.addWidget(QLabel("Stato:"))
        filters.addWidget(self.cmb_status_filter)
        filters.addWidget(QLabel("Interfaccia:"))
        filters.addWidget(self.cmb_interface_filter)
        filters.addWidget(QLabel("Persistenza:"))
        filters.addWidget(self.cmb_persistence_filter)
        layout.addLayout(filters)

        self.tbl_map = QTableWidget(0, 9)
        self.tbl_map.setHorizontalHeaderLabels(
            [
                "Nome",
                "IP",
                "MAC",
                "Switch/AP",
                "Wi-Fi / Porta",
                "DHCP",
                "Ruoli",
                "Persistente",
                "Last seen",
            ]
        )
        self.tbl_map.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tbl_map.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_map.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl_map.setSelectionMode(QTableWidget.SingleSelection)
        self.tbl_map.setSortingEnabled(True)
        self.tbl_map.horizontalHeader().setSortIndicator(1, Qt.AscendingOrder)
        layout.addWidget(self.tbl_map, 1)

        self.lbl_map_status = QLabel("")
        self.lbl_map_status.setWordWrap(True)
        layout.addWidget(self.lbl_map_status)

    def statusBar(self):
        return self._status_bar

    def refresh_async(self) -> None:
        if self._thread is not None:
            self.statusBar().showMessage("Aggiornamento mappa gia' in corso.")
            return
        self.btn_refresh_map.setEnabled(False)
        self.statusBar().showMessage("Aggiornamento Network Map...")
        self._pending_callback = self._on_refresh_done
        self._thread = QThread()
        self._worker = Worker(self._collect_snapshot)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.done.connect(self._on_worker_done)
        self._worker.failed.connect(self._on_worker_failed)
        self._thread.start()

    def refresh_from_loaded_data(self) -> None:
        cache = load_network_map_cache()
        snapshots = [
            panel.network_map_snapshot(source="panel")
            for panel in self.switch_panels
            if panel.has_network_map_data()
        ]
        snapshot = build_network_map(
            self.device_page.current_devices(),
            snapshots,
            cached_records=cache.records,
            warnings=cache.warnings,
        )
        self._apply_snapshot(snapshot)

    def _collect_snapshot(self) -> NetworkMapSnapshot:
        cache = load_network_map_cache()
        warnings = list(cache.warnings)
        panels_by_id = {panel.switch_settings.id: panel for panel in self.switch_panels}
        snapshots: list[SwitchSnapshot] = []
        for profile in self.app_settings.switches:
            panel = panels_by_id.get(profile.id)
            password = load_password(profile.host, profile.username)
            if password:
                live = collect_switch_snapshot(profile, password=password)
                has_live_data = any(
                    (live.gateway, live.dhcp_config, live.leases, live.reservations)
                )
                if live.error and not has_live_data and panel is not None and panel.has_network_map_data():
                    snapshots.append(
                        panel.network_map_snapshot(
                            source="panel",
                            error=f"Refresh live fallito: {live.error}",
                        )
                    )
                else:
                    snapshots.append(live)
                continue

            if panel is not None and panel.has_network_map_data():
                snapshots.append(
                    panel.network_map_snapshot(
                        source="panel",
                        error="Credenziali salvate mancanti; uso dati gia' caricati.",
                    )
                )
            else:
                snapshots.append(
                    SwitchSnapshot(
                        profile_id=profile.id,
                        profile_label=profile.label,
                        host=profile.host,
                        vendor=profile.vendor,
                        vendor_label=ROUTER_CLIENTS.get(
                            profile.vendor,
                            ROUTER_CLIENTS["technicolor_agmy2020"],
                        ).label,
                        source="cache",
                        error="Credenziali salvate mancanti.",
                    )
                )

        snapshot = build_network_map(
            self.device_page.current_devices(),
            snapshots,
            cached_records=cache.records,
            warnings=warnings,
        )
        try:
            save_network_map_cache(snapshot)
        except Exception as exc:
            snapshot.warnings.append(f"Cache Network Map non salvata: {exc}")
        return snapshot

    def _on_worker_done(self, result) -> None:
        self._async_finished(result, None)

    def _on_worker_failed(self, err: str) -> None:
        self._async_finished(None, err)

    def _async_finished(self, result, err: str | None) -> None:
        cb = self._pending_callback
        self._pending_callback = None
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait()
            self._thread.deleteLater()
            self._thread = None
            self._worker = None
        self.btn_refresh_map.setEnabled(True)
        if cb is not None:
            cb(result, err)

    def _on_refresh_done(self, result, err: str | None) -> None:
        if err:
            QMessageBox.critical(self, "Network Map", err)
            self.statusBar().showMessage("Aggiornamento Network Map fallito.")
            return
        self._apply_snapshot(result)
        self.statusBar().showMessage("Network Map aggiornata.")

    def _apply_snapshot(self, snapshot: NetworkMapSnapshot) -> None:
        self._snapshot = snapshot
        self._records = list(snapshot.records)
        self._refresh_switch_filter()
        self._populate_table()
        summary = f"{len(snapshot.records)} device aggregati"
        if snapshot.collected_at:
            summary += f" - {snapshot.collected_at}"
        if snapshot.warnings:
            summary += " - " + " | ".join(snapshot.warnings[:3])
            if len(snapshot.warnings) > 3:
                summary += f" (+{len(snapshot.warnings) - 3})"
        self.lbl_map_status.setText(summary)

    def _refresh_switch_filter(self) -> None:
        current = self.cmb_switch_filter.currentData()
        labels: list[str] = []
        for record in self._records:
            for label in record.switch_labels:
                if label not in labels:
                    labels.append(label)
        self.cmb_switch_filter.blockSignals(True)
        try:
            self.cmb_switch_filter.clear()
            self.cmb_switch_filter.addItem("Tutti gli switch/AP", "all")
            for label in labels:
                self.cmb_switch_filter.addItem(label, label)
            index = self.cmb_switch_filter.findData(current)
            if index >= 0:
                self.cmb_switch_filter.setCurrentIndex(index)
        finally:
            self.cmb_switch_filter.blockSignals(False)

    def _populate_table(self) -> None:
        rows = [record for record in self._records if self._matches_filters(record)]
        self.tbl_map.setSortingEnabled(False)
        self.tbl_map.setRowCount(len(rows))
        for row, record in enumerate(rows):
            cells = (
                _text_item(record.name or record.hostname or record.ip),
                _ip_item(record.ip),
                _mac_item(record.mac),
                _text_item(", ".join(record.switch_labels)),
                _text_item(self._connection_label(record)),
                _text_item(record.dhcp_status or "-"),
                _text_item(", ".join(record.roles)),
                _text_item("Si" if record.persistent else "No", center=True),
                _text_item(record.last_seen or "-"),
            )
            cells[0].setData(Qt.UserRole, record)
            if record.warnings:
                for item in cells:
                    item.setToolTip(" | ".join(record.warnings))
            for col, item in enumerate(cells):
                self.tbl_map.setItem(row, col, item)
        self.tbl_map.setSortingEnabled(True)

    def _matches_filters(self, record: NetworkMapRecord) -> bool:
        switch_filter = self.cmb_switch_filter.currentData()
        if switch_filter not in (None, "all") and switch_filter not in record.switch_labels:
            return False
        status_filter = self.cmb_status_filter.currentData()
        if status_filter not in (None, "all") and status_filter not in record.roles:
            if status_filter == "reserved" and record.dhcp_status.lower() == "reserved":
                pass
            elif status_filter == "static" and record.dhcp_status.lower() == "static":
                pass
            else:
                return False
        interface_filter = self.cmb_interface_filter.currentData()
        iface = record.interface_type.lower()
        if interface_filter == "wifi" and "wi-fi" not in iface and "wifi" not in iface:
            return False
        if interface_filter == "ethernet" and "ethernet" not in iface:
            return False
        if interface_filter == "unknown" and iface:
            return False
        persistence_filter = self.cmb_persistence_filter.currentData()
        if persistence_filter == "persistent" and not record.persistent:
            return False
        if persistence_filter == "transient" and record.persistent:
            return False
        return True

    def _connection_label(self, record: NetworkMapRecord) -> str:
        if record.ssid:
            suffix = f" / {record.radio}" if record.radio else ""
            return f"{record.ssid}{suffix}"
        if record.port:
            return record.port
        return record.interface_type or "-"

    def _selected_record(self) -> NetworkMapRecord | None:
        rows = self.tbl_map.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.tbl_map.item(rows[0].row(), 0)
        if item is None:
            return None
        record = item.data(Qt.UserRole)
        return record if isinstance(record, NetworkMapRecord) else None

    def _on_save_selected_device(self) -> None:
        record = self._selected_record()
        if record is None:
            QMessageBox.information(self, "Network Map", "Seleziona prima un device.")
            return
        if not record.ip:
            QMessageBox.warning(self, "Network Map", "Il record selezionato non ha un IPv4.")
            return
        name = record.name or record.hostname or f"Device {record.ip}"
        try:
            device = self.device_page.save_device(name=name, ip=record.ip, mac=record.mac or None)
        except Exception as exc:
            QMessageBox.critical(self, "Salvataggio device fallito", str(exc))
            return
        self.statusBar().showMessage(f"Device salvato: {device.name}.")
        self.refresh_from_loaded_data()

    def shutdown(self) -> None:
        self._pending_callback = None
        if self._thread is not None:
            try:
                if self._thread.isRunning():
                    self._thread.quit()
                    self._thread.wait(3000)
            except RuntimeError:
                pass
            self._thread = None
            self._worker = None


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        _install_xtray_window_icon(window=self)
        self.settings = AppSettings.load()
        self.setWindowTitle("Network Manager - Switch Manager")
        self.resize(900, 680)
        self._switch_panels: list[RouterDhcpPanel] = []

        self._build_ui()
        self.statusBar().showMessage("Pronto.")

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        self.setStatusBar(QStatusBar())

        self.main_tabs = QTabWidget()
        layout.addWidget(self.main_tabs, 1)

        self.device_page = DeviceManagerWidget()
        self.device_page.on_devices_changed = self._on_devices_changed

        switch_manager_tab = QWidget()
        switch_manager_layout = QVBoxLayout(switch_manager_tab)
        self.switch_tabs = QTabWidget()
        switch_manager_layout.addWidget(self.switch_tabs, 1)

        for profile in self.settings.switches:
            panel = RouterDhcpPanel(
                self.settings,
                profile,
                self.device_page,
                status_bar=self.statusBar(),
                show_device_page=self._show_device_page,
            )
            panel.data_changed.connect(self._refresh_device_router_data)
            self._switch_panels.append(panel)
            self.switch_tabs.addTab(panel, profile.label)

        self.network_map_page = NetworkMapWidget(
            self.settings,
            self._switch_panels,
            self.device_page,
            status_bar=self.statusBar(),
        )

        self.main_tabs.addTab(switch_manager_tab, "Switch Manager")
        self.main_tabs.addTab(self.network_map_page, "Network Map")
        self.main_tabs.addTab(self.device_page.widget, "Device")

        menu = self.menuBar().addMenu("&File")
        act_clear_pw = QAction("Dimentica password salvata", self)
        act_clear_pw.triggered.connect(self._forget_password)
        menu.addAction(act_clear_pw)
        act_quit = QAction("Esci", self)
        act_quit.triggered.connect(self.close)
        menu.addAction(act_quit)

    def _current_switch_panel(self) -> RouterDhcpPanel | None:
        widget = self.switch_tabs.currentWidget()
        return widget if isinstance(widget, RouterDhcpPanel) else None

    def _show_device_page(self) -> None:
        self.main_tabs.setCurrentWidget(self.device_page.widget)

    def _refresh_device_router_data(self) -> None:
        leases: list[DhcpLease] = []
        reservation_macs: list[str] = []
        lease_data_loaded = False
        reservation_data_loaded = False

        for panel in self._switch_panels:
            if panel.has_lease_data():
                lease_data_loaded = True
                leases.extend(panel.active_leases())
            if panel.has_reservation_data():
                reservation_data_loaded = True
                reservation_macs.extend(panel.reservation_macs())

        self.device_page.set_active_leases(leases, loaded=lease_data_loaded)
        self.device_page.set_reserved_macs(reservation_macs, loaded=reservation_data_loaded)
        if hasattr(self, "network_map_page"):
            self.network_map_page.refresh_from_loaded_data()

    def _on_devices_changed(self) -> None:
        for panel in self._switch_panels:
            panel._on_devices_changed()
        if hasattr(self, "network_map_page"):
            self.network_map_page.refresh_from_loaded_data()

    def _forget_password(self) -> None:
        panel = self._current_switch_panel()
        if panel is None:
            return
        panel.forget_password()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt signature)
        for panel in self._switch_panels:
            panel.shutdown()
        try:
            self.device_page._cancel_async()
        except Exception:
            pass
        try:
            self.network_map_page.shutdown()
        except Exception:
            pass
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    _install_xtray_window_icon(app=app)
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
