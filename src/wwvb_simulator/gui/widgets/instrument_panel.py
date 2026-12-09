"""Compact industrial Remote Instrument Control Panel (HP 33120A, SDG2042X, SAG1021I)."""

from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from wwvb_simulator.gui.theme import COLORS
from wwvb_simulator.instruments.base import InstrumentConfig, ModulationMode, TransportKind
from wwvb_simulator.instruments.manager import InstrumentManager, InstrumentState, discover_resources
from wwvb_simulator.instruments.sag1021i import SAG1021IDialect


class InstrumentControlPanel(QGroupBox):
    """Remote SCPI control deck supporting HP 33120A, Siglent SDG2042X, and SAG1021I."""

    statusMessage = Signal(str)
    _logSignal = Signal(str)
    _stateSignal = Signal(object)

    def __init__(self, manager: InstrumentManager, parent: QWidget | None = None) -> None:
        super().__init__("RF INSTRUMENT REMOTE // SCPI", parent)
        self._manager = manager
        self._am_depth_db = 17.0
        self._build_ui()

        self._logSignal.connect(self._append_log_ui)
        self._stateSignal.connect(self._on_state_ui)
        self._on_model_changed()
        self._on_transport_changed()
        self._update_low_vpp_label()

    def handle_log_from_thread(self, line: str) -> None:
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3]
        self._logSignal.emit(f"[{ts}] {line}")

    def handle_state_from_thread(self, state: InstrumentState) -> None:
        self._stateSignal.emit(state)

    def set_am_depth_db(self, depth_db: float) -> None:
        self._am_depth_db = depth_db
        self._update_low_vpp_label()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(4)
        root.setContentsMargins(6, 8, 6, 6)

        grid = QGridLayout()
        grid.setHorizontalSpacing(5)
        grid.setVerticalSpacing(4)

        # Row 0: Instrument Model + Transport
        grid.addWidget(QLabel("Model:"), 0, 0)
        self.model_combo = QComboBox()
        self.model_combo.addItem("Siglent SDG2042X", "sdg2042x")
        self.model_combo.addItem("HP / Agilent 33120A", "hp33120a")
        self.model_combo.addItem("Siglent SAG1021I", "sag1021i")
        self.model_combo.currentIndexChanged.connect(self._on_model_changed)
        grid.addWidget(self.model_combo, 0, 1)

        grid.addWidget(QLabel("Link:"), 0, 2)
        self.transport_combo = QComboBox()
        for tk in TransportKind:
            self.transport_combo.addItem(tk.label, tk)
        self.transport_combo.currentIndexChanged.connect(self._on_transport_changed)
        grid.addWidget(self.transport_combo, 0, 3)

        # Row 1: Address / Resource + Scan button + Port/Baud
        grid.addWidget(QLabel("Addr:"), 1, 0)
        self.addr_combo = QComboBox()
        self.addr_combo.setEditable(True)
        self.addr_combo.setEditText("192.168.1.50")
        grid.addWidget(self.addr_combo, 1, 1, 1, 2)

        addr_aux = QHBoxLayout()
        addr_aux.setSpacing(4)
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(5025)
        self.port_spin.setPrefix(":")
        self.port_spin.setFixedWidth(68)
        addr_aux.addWidget(self.port_spin)

        self.baud_combo = QComboBox()
        for b in (9600, 19200, 38400, 4800, 1200):
            self.baud_combo.addItem(str(b), b)
        self.baud_combo.setFixedWidth(68)
        addr_aux.addWidget(self.baud_combo)

        self.scan_btn = QPushButton("SCAN")
        self.scan_btn.setFixedWidth(48)
        self.scan_btn.setToolTip("Scan VISA resources, RS-232 COM/tty ports, and Siglent USB devices")
        self.scan_btn.clicked.connect(self._scan_resources)
        addr_aux.addWidget(self.scan_btn)
        grid.addLayout(addr_aux, 1, 3)

        # Row 2: Modulation mode + High Vpp (+ computed low Vpp)
        grid.addWidget(QLabel("Mod:"), 2, 0)
        self.mod_combo = QComboBox()
        for mm in ModulationMode:
            self.mod_combo.addItem(mm.label, mm)
        self.mod_combo.setCurrentIndex(1)  # AM + BPSK default
        grid.addWidget(self.mod_combo, 2, 1)

        grid.addWidget(QLabel("High:"), 2, 2)
        amp_row = QHBoxLayout()
        amp_row.setSpacing(4)
        self.vpp_spin = QDoubleSpinBox()
        self.vpp_spin.setRange(0.05, 10.0)
        self.vpp_spin.setSingleStep(0.1)
        self.vpp_spin.setDecimals(2)
        self.vpp_spin.setSuffix(" Vpp")
        self.vpp_spin.setMinimumWidth(86)
        self.vpp_spin.setValue(1.0)
        self.vpp_spin.valueChanged.connect(self._update_low_vpp_label)
        amp_row.addWidget(self.vpp_spin)
        self.low_vpp_lbl = QLabel("Lo:0.14V")
        self.low_vpp_lbl.setObjectName("MonoReadout")
        self.low_vpp_lbl.setStyleSheet(f"color: {COLORS['text_secondary']};")
        amp_row.addWidget(self.low_vpp_lbl)
        grid.addLayout(amp_row, 2, 3)

        # Row 3: Load + Latency Comp + Model-specific option (Ch / Opt 001 / SAG Dialect)
        grid.addWidget(QLabel("Load:"), 3, 0)
        load_comp = QHBoxLayout()
        load_comp.setSpacing(4)
        self.load_combo = QComboBox()
        self.load_combo.addItem("50 Ω", "50")
        self.load_combo.addItem("Hi-Z", "HZ")
        load_comp.addWidget(self.load_combo)
        self.comp_spin = QSpinBox()
        self.comp_spin.setRange(0, 150)
        self.comp_spin.setValue(15)
        self.comp_spin.setPrefix("Δ")
        self.comp_spin.setSuffix("ms")
        self.comp_spin.setToolTip("SCPI command latency lead compensation (ms)")
        load_comp.addWidget(self.comp_spin)
        grid.addLayout(load_comp, 3, 1)

        self.opt_lbl = QLabel("Chan:")
        grid.addWidget(self.opt_lbl, 3, 2)

        self.opt_container = QHBoxLayout()
        self.opt_container.setSpacing(4)
        self.ch_combo = QComboBox()
        self.ch_combo.addItem("CH1", 1)
        self.ch_combo.addItem("CH2", 2)
        self.opt_container.addWidget(self.ch_combo)

        self.hp_opt001_check = QCheckBox("Force Opt 001 PM")
        self.hp_opt001_check.setToolTip("Enable PHAS:ADJ BPSK commands on HP 33120A Option 001")
        self.opt_container.addWidget(self.hp_opt001_check)

        self.sag_dialect_combo = QComboBox()
        for d in SAG1021IDialect:
            self.sag_dialect_combo.addItem(d.label, d.key)
        self.opt_container.addWidget(self.sag_dialect_combo)
        grid.addLayout(self.opt_container, 3, 3)

        root.addLayout(grid)

        # Action buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(5)
        self.connect_btn = QPushButton("CONNECT")
        self.connect_btn.setCheckable(True)
        self.connect_btn.clicked.connect(self._toggle_connect)
        btn_row.addWidget(self.connect_btn, 1)

        self.tx_btn = QPushButton("KEY RF OUT: OFF")
        self.tx_btn.setObjectName("TxBtn")
        self.tx_btn.setCheckable(True)
        self.tx_btn.setEnabled(False)
        self.tx_btn.clicked.connect(self._toggle_tx)
        btn_row.addWidget(self.tx_btn, 2)

        self.clear_btn = QPushButton("CLR")
        self.clear_btn.setFixedWidth(40)
        self.clear_btn.clicked.connect(lambda: self.log_view.clear())
        btn_row.addWidget(self.clear_btn)
        root.addLayout(btn_row)

        # Live SCPI console
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("ScpiLog")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(180)
        self.log_view.setMinimumHeight(58)
        self.log_view.setPlaceholderText("SCPI command monitor (tip: choose 'Dry-Run SCPI Simulator' to test without hardware)")
        root.addWidget(self.log_view, 1)

    def _on_model_changed(self) -> None:
        model = self.model_combo.currentData()
        self.ch_combo.setVisible(model == "sdg2042x")
        self.hp_opt001_check.setVisible(model == "hp33120a")
        self.sag_dialect_combo.setVisible(model == "sag1021i")

        if model == "sdg2042x":
            self.opt_lbl.setText("Chan:")
            self.comp_spin.setValue(15)
            self._select_transport(TransportKind.TCP_SOCKET)
        elif model == "hp33120a":
            self.opt_lbl.setText("Opt:")
            self.comp_spin.setValue(35)
            self._select_transport(TransportKind.SERIAL_RS232)
        else:  # sag1021i
            self.opt_lbl.setText("Host:")
            self.comp_spin.setValue(20)
            self._select_transport(TransportKind.TCP_SOCKET)

    def _select_transport(self, kind: TransportKind) -> None:
        idx = self.transport_combo.findData(kind)
        if idx >= 0:
            self.transport_combo.setCurrentIndex(idx)

    def _on_transport_changed(self) -> None:
        tk: TransportKind = self.transport_combo.currentData()
        self.port_spin.setVisible(tk == TransportKind.TCP_SOCKET)
        self.baud_combo.setVisible(tk == TransportKind.SERIAL_RS232)

        if tk == TransportKind.TCP_SOCKET and not self.addr_combo.currentText().strip():
            self.addr_combo.setEditText("192.168.1.50")
        elif tk == TransportKind.SERIAL_RS232:
            if "." in self.addr_combo.currentText() or not self.addr_combo.currentText().strip():
                self.addr_combo.setEditText("COM3")
        elif tk == TransportKind.DIRECT_USBTMC:
            self.addr_combo.setEditText("AUTO (VID 0xF4EC)")
        elif tk == TransportKind.DRY_RUN:
            self.addr_combo.setEditText("SIMULATED")

    def _update_low_vpp_label(self) -> None:
        hi = float(self.vpp_spin.value())
        lo = hi * (10.0 ** (-abs(self._am_depth_db) / 20.0))
        self.low_vpp_lbl.setText(f"Lo:{lo:.2f}V")

    def _scan_resources(self) -> None:
        found = discover_resources()
        self.addr_combo.clear()
        total = 0
        for item in found["visa"]:
            self.addr_combo.addItem(item)
            total += 1
        for item in found["serial"]:
            self.addr_combo.addItem(item)
            total += 1
        for item in found["usb_siglent"]:
            self.addr_combo.addItem(item)
            total += 1

        if total == 0:
            self.addr_combo.addItem("192.168.1.50")
            self.handle_log_from_thread("SCAN: No local VISA/COM/Siglent USB devices found (TCP IP or Dry-Run available).")
        else:
            self.handle_log_from_thread(
                f"SCAN: Found {len(found['visa'])} VISA, {len(found['serial'])} Serial, "
                f"{len(found['usb_siglent'])} Siglent USB."
            )

    def current_config(self) -> InstrumentConfig:
        return InstrumentConfig(
            model=str(self.model_combo.currentData()),
            transport=self.transport_combo.currentData(),
            address=self.addr_combo.currentText().strip(),
            port=int(self.port_spin.value()),
            baudrate=int(self.baud_combo.currentData()),
            channel=int(self.ch_combo.currentData()),
            load_ohms=str(self.load_combo.currentData()),
            carrier_hz=60000.0,
            high_vpp=float(self.vpp_spin.value()),
            am_depth_db=self._am_depth_db,
            modulation_mode=self.mod_combo.currentData(),
            latency_comp_ms=float(self.comp_spin.value()),
            hp_force_opt001_phase=self.hp_opt001_check.isChecked(),
            sag_dialect=str(self.sag_dialect_combo.currentData()),
        )

    def _toggle_connect(self, checked: bool) -> None:
        if checked:
            cfg = self.current_config()
            st = self._manager.connect(cfg)
            if not st.connected:
                self.connect_btn.setChecked(False)
                self.handle_log_from_thread(f"ERROR: {st.error}")
                self.statusMessage.emit(f"Instrument connect failed: {st.error}")
            else:
                for w in st.warnings:
                    self.handle_log_from_thread(f"WARN: {w}")
                self.statusMessage.emit(f"Connected: {st.idn}")
        else:
            self._manager.disconnect()
            self.statusMessage.emit("Instrument disconnected.")

    def _toggle_tx(self, checked: bool) -> None:
        if checked:
            ok, msg = self._manager.start_keying()
            if not ok:
                self.tx_btn.setChecked(False)
                self.handle_log_from_thread(f"ERROR: {msg}")
            else:
                self.statusMessage.emit(msg)
        else:
            self._manager.stop_keying()
            self.statusMessage.emit("Instrument RF keying stopped.")

    def _append_log_ui(self, line: str) -> None:
        self.log_view.appendPlainText(line)

    def _on_state_ui(self, state: InstrumentState) -> None:
        self.connect_btn.blockSignals(True)
        self.connect_btn.setChecked(state.connected)
        self.connect_btn.setText("DISCONNECT" if state.connected else "CONNECT")
        self.connect_btn.blockSignals(False)

        self.tx_btn.blockSignals(True)
        self.tx_btn.setEnabled(state.connected)
        self.tx_btn.setChecked(state.transmitting)
        self.tx_btn.setText("KEY RF OUT: LIVE" if state.transmitting else "KEY RF OUT: OFF")
        self.tx_btn.blockSignals(False)

        if state.error:
            self.handle_log_from_thread(f"ERR: {state.error}")
