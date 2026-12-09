"""Application entry point for the companion WWVB Acoustic Receiver."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from wwvb_simulator.receiver.window import WWVBReceiverWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("wwvb_receiver")
    app.setOrganizationName("WWVB-Sim")
    window = WWVBReceiverWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
