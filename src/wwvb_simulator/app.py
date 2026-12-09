"""Application entry point for the WWVB 60 kHz Time-Code Simulator."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from wwvb_simulator.gui.main_window import WWVBSimulatorWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("wwvb_simulator")
    app.setOrganizationName("WWVB-Sim")
    window = WWVBSimulatorWindow(start_ntp=True)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
