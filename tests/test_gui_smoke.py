"""Offscreen PySide6 GUI smoke tests."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from wwvb_simulator.gui.main_window import WWVBSimulatorWindow
from wwvb_simulator.instruments.base import TransportKind


def test_main_window_smoke_and_dryrun() -> None:
    app = QApplication.instance() or QApplication([])
    win = WWVBSimulatorWindow(start_ntp=False)
    win.show()
    app.processEvents()

    # Switch to Manual arbitrary-minute mode and step minute
    win._set_live_mode(False)
    win._step_manual_minute(1)
    win._tick_ui()
    app.processEvents()

    # Inspect a specific bit cell
    win._on_bit_selected(18)
    assert "T25" in win.inspector_lbl.text()

    # Test Dry-Run instrument connect via UI panel
    idx = win.inst_panel.transport_combo.findData(TransportKind.DRY_RUN)
    assert idx >= 0
    win.inst_panel.transport_combo.setCurrentIndex(idx)
    win.inst_panel.connect_btn.click()
    app.processEvents()
    assert win._inst_manager.state.connected is True

    win.close()
    app.processEvents()
