"""Real-time 2-channel WWVB mini-oscilloscope widget (AM Envelope + BPSK Phase)."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from wwvb_simulator.gui.theme import COLORS, mono_font_family
from wwvb_simulator.wwvb.encoder import DEFAULT_AM_DEPTH_DB, PM_TRANSITION_OFFSET_S, WWVBFrame


class WWVBScopeWidget(QWidget):
    """Dual-trace oscilloscope showing the 1.000 s WWVB AM envelope and +0.100 s BPSK phase step."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._frame: WWVBFrame | None = None
        self._second: int = 0
        self._subsecond: float = 0.0
        self._am_depth_db: float = DEFAULT_AM_DEPTH_DB
        self._live_cursor: bool = True
        self.setMinimumSize(260, 148)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_state(
        self,
        frame: WWVBFrame,
        second: int,
        subsecond_s: float,
        am_depth_db: float = DEFAULT_AM_DEPTH_DB,
        live_cursor: bool = True,
    ) -> None:
        self._frame = frame
        self._second = max(0, min(59, second))
        self._subsecond = max(0.0, min(1.0, subsecond_s))
        self._am_depth_db = am_depth_db
        self._live_cursor = live_cursor
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802, ANN001
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()

        # Recessed CRT-style scope bezel
        p.fillRect(self.rect(), QColor(COLORS["recessed_bg"]))
        p.setPen(QPen(QColor(COLORS["bezel_hi"]), 1))
        p.drawRect(QRectF(0.5, 0.5, w - 1, h - 1))

        plot = QRectF(36, 20, max(40.0, w - 46), max(40.0, h - 38))
        if self._frame is None:
            return

        bit = self._frame.bit_at(self._second)
        prev_pm = self._frame.bit_at(self._second - 1).pm_bit if self._second > 0 else 0

        # Background graticule
        p.setPen(QPen(QColor("#1F262E"), 1))
        for i in range(1, 10):
            gx = plot.left() + plot.width() * (i / 10.0)
            p.drawLine(gx, plot.top(), gx, plot.bottom())

        # Channel vertical regions
        am_top = plot.top() + 4
        am_bot = plot.top() + plot.height() * 0.56
        am_mid = (am_top + am_bot) * 0.5
        am_half = (am_bot - am_top) * 0.44

        pm_top = plot.top() + plot.height() * 0.68
        pm_bot = plot.bottom() - 4

        p.setPen(QPen(QColor("#28313C"), 1, Qt.PenStyle.DashLine))
        p.drawLine(plot.left(), am_mid, plot.right(), am_mid)
        p.drawLine(plot.left(), pm_top, plot.right(), pm_top)
        p.drawLine(plot.left(), pm_bot, plot.right(), pm_bot)

        # Engineering timing marks (0.1s PM, 0.2/0.5/0.8s AM)
        f_small = QFont(mono_font_family(), 7)
        p.setFont(f_small)
        for t_mark, lbl, col in (
            (0.0, "0.0", COLORS["text_muted"]),
            (PM_TRANSITION_OFFSET_S, ".1", COLORS["cyan"]),
            (0.2, ".2", COLORS["text_muted"]),
            (0.5, ".5", COLORS["text_muted"]),
            (0.8, ".8", COLORS["text_muted"]),
            (1.0, "1.0s", COLORS["text_muted"]),
        ):
            mx = plot.left() + plot.width() * t_mark
            if t_mark in (PM_TRANSITION_OFFSET_S, bit.am_drop_s):
                p.setPen(QPen(QColor(col), 1, Qt.PenStyle.DotLine))
                p.drawLine(mx, plot.top(), mx, plot.bottom())
            p.setPen(QColor(col))
            p.drawText(
                QRectF(mx - 14, plot.bottom() + 2, 28, 13),
                Qt.AlignmentFlag.AlignCenter,
                lbl,
            )

        # Left axis labels
        p.setPen(QColor(COLORS["amber"]))
        p.drawText(QRectF(2, am_top, 32, 14), Qt.AlignmentFlag.AlignRight, "AM")
        p.setPen(QColor(COLORS["text_muted"]))
        p.drawText(QRectF(2, am_bot - 12, 32, 12), Qt.AlignmentFlag.AlignRight, f"-{int(self._am_depth_db)}dB")
        p.setPen(QColor(COLORS["cyan"]))
        p.drawText(QRectF(2, pm_top - 4, 32, 12), Qt.AlignmentFlag.AlignRight, "180°")
        p.drawText(QRectF(2, pm_bot - 10, 32, 12), Qt.AlignmentFlag.AlignRight, "0°")

        # --- Trace 1: AM Carrier Envelope + stylized RF cycles ---
        low_ratio = 10.0 ** (-abs(self._am_depth_db) / 20.0)
        rf_path = QPainterPath()
        env_top_path = QPainterPath()
        env_bot_path = QPainterPath()
        steps = 240
        carrier_cycles = 38.0

        for i in range(steps + 1):
            u = i / float(steps)
            x = plot.left() + plot.width() * u
            amp = low_ratio if u < bit.am_drop_s else 1.0
            pm_cur = prev_pm if u < PM_TRANSITION_OFFSET_S else bit.pm_bit
            phase_off = math.pi if pm_cur else 0.0
            y_rf = am_mid - amp * am_half * math.sin(2.0 * math.pi * carrier_cycles * u + phase_off)
            y_hi = am_mid - amp * am_half
            y_lo = am_mid + amp * am_half
            if i == 0:
                rf_path.moveTo(x, y_rf)
                env_top_path.moveTo(x, y_hi)
                env_bot_path.moveTo(x, y_lo)
            else:
                rf_path.lineTo(x, y_rf)
                env_top_path.lineTo(x, y_hi)
                env_bot_path.lineTo(x, y_lo)

        rf_col = QColor(COLORS["amber"])
        rf_col.setAlpha(125)
        p.setPen(QPen(rf_col, 1.0))
        p.drawPath(rf_path)

        p.setPen(QPen(QColor(COLORS["amber"]), 1.7))
        p.drawPath(env_top_path)
        p.drawPath(env_bot_path)

        # --- Trace 2: BPSK Phase Step (0 deg vs 180 deg, flips at +0.100 s) ---
        y_prev = pm_top if prev_pm else pm_bot
        y_curr = pm_top if bit.pm_bit else pm_bot
        x_flip = plot.left() + plot.width() * PM_TRANSITION_OFFSET_S

        pm_path = QPainterPath()
        pm_path.moveTo(plot.left(), y_prev)
        pm_path.lineTo(x_flip, y_prev)
        pm_path.lineTo(x_flip, y_curr)
        pm_path.lineTo(plot.right(), y_curr)

        p.setPen(QPen(QColor(COLORS["cyan"]), 2.0))
        p.drawPath(pm_path)

        # Live sweeping trigger cursor
        if self._live_cursor:
            cx = plot.left() + plot.width() * self._subsecond
            p.setPen(QPen(QColor("#FFFFFF"), 1.2, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(cx, plot.top()), QPointF(cx, plot.bottom()))

        # Top scope status readout
        p.setFont(QFont(mono_font_family(), 7.5, QFont.Weight.Bold))
        p.setPen(QColor(COLORS["amber"]))
        p.drawText(
            QRectF(6, 2, w - 12, 16),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"SEC :{self._second:02d}  AM={bit.am_symbol.code} ({int(bit.am_drop_s * 1000)}ms) [{bit.am_label}]",
        )
        p.setPen(QColor(COLORS["cyan"]))
        flip_note = "FLIP" if prev_pm != bit.pm_bit else "HOLD"
        p.drawText(
            QRectF(6, 2, w - 12, 16),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            f"PM={bit.pm_bit} ({int(bit.pm_phase_deg)}° {flip_note}) [{bit.pm_label}]",
        )
