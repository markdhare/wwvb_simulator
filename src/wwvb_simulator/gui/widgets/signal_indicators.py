"""Industrial bezel LED annunciators and precision sub-second pulse indicator."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QSizePolicy, QWidget

from wwvb_simulator.gui.theme import COLORS, mono_font_family
from wwvb_simulator.wwvb.encoder import PM_TRANSITION_OFFSET_S


class PanelLED(QWidget):
    """Recessed circular hardware LED with metallic bezel, glow halo, and silkscreen caption."""

    def __init__(
        self,
        caption: str,
        on_color: str = COLORS["amber"],
        off_color: str = "#2A2F37",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._caption = caption
        self._state_text = "---"
        self._on_color = QColor(on_color)
        self._off_color = QColor(off_color)
        self._lit = False
        self._intensity = 1.0  # 0.0..1.0 allows dim -17dB state vs full 0dB state
        self.setMinimumSize(68, 54)
        self.setMaximumSize(92, 62)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_state(
        self,
        lit: bool,
        state_text: str = "",
        color: str | None = None,
        intensity: float = 1.0,
    ) -> None:
        changed = (
            self._lit != lit
            or self._state_text != state_text
            or self._intensity != intensity
            or (color is not None and QColor(color) != self._on_color)
        )
        self._lit = lit
        if state_text:
            self._state_text = state_text
        if color is not None:
            self._on_color = QColor(color)
        self._intensity = max(0.0, min(1.0, intensity))
        if changed:
            self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802, ANN001
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()

        cx = w * 0.5
        cy = 16.0
        r = 10.5

        # Outer halo when illuminated
        if self._lit and self._intensity > 0.05:
            halo = QRadialGradient(cx, cy, r * 2.0)
            c_hi = QColor(self._on_color)
            c_hi.setAlpha(int(120 * self._intensity))
            c_lo = QColor(self._on_color)
            c_lo.setAlpha(0)
            halo.setColorAt(0.0, c_hi)
            halo.setColorAt(1.0, c_lo)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QRectF(cx - r * 2.0, cy - r * 2.0, r * 4.0, r * 4.0))

        # Metallic bezel ring
        p.setPen(QPen(QColor("#4A5564"), 1.6))
        p.setBrush(QColor("#0E1115"))
        p.drawEllipse(QRectF(cx - r - 1.5, cy - r - 1.5, (r + 1.5) * 2, (r + 1.5) * 2))

        # LED dome gradient
        if self._lit:
            base = QColor(
                int(self._off_color.red() + (self._on_color.red() - self._off_color.red()) * self._intensity),
                int(self._off_color.green() + (self._on_color.green() - self._off_color.green()) * self._intensity),
                int(self._off_color.blue() + (self._on_color.blue() - self._off_color.blue()) * self._intensity),
            )
            center_c = base.lighter(145)
        else:
            base = self._off_color
            center_c = base.lighter(120)

        dome = QRadialGradient(cx - r * 0.28, cy - r * 0.28, r * 1.25)
        dome.setColorAt(0.0, center_c)
        dome.setColorAt(0.65, base)
        dome.setColorAt(1.0, base.darker(175))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dome)
        p.drawEllipse(QRectF(cx - r, cy - r, r * 2, r * 2))

        # Crisp specular glint
        glint = QColor(255, 255, 255, 130 if self._lit else 45)
        p.setBrush(glint)
        p.drawEllipse(QRectF(cx - r * 0.48, cy - r * 0.52, r * 0.42, r * 0.28))

        # Silkscreen caption and live state value
        font_cap = QFont(mono_font_family(), 7, QFont.Weight.Bold)
        p.setFont(font_cap)
        p.setPen(QColor(COLORS["text_secondary"]))
        p.drawText(QRectF(0, 30, w, 12), Qt.AlignmentFlag.AlignCenter, self._caption)

        font_val = QFont(mono_font_family(), 7)
        p.setFont(font_val)
        p.setPen(self._on_color if self._lit else QColor(COLORS["text_muted"]))
        p.drawText(QRectF(0, 42, w, 12), Qt.AlignmentFlag.AlignCenter, self._state_text)


class SubSecondPulseBar(QWidget):
    """Real-time 0.0 -> 1.0 s horizontal pulse-width & BPSK transition timing bar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._sub_s = 0.0
        self._am_drop_s = 0.2
        self._pm_bit = 0
        self._prev_pm_bit = 0
        self._symbol = "0"
        self.setMinimumSize(180, 32)
        self.setMaximumHeight(36)

    def set_progress(
        self,
        subsecond_s: float,
        am_drop_s: float,
        symbol: str,
        pm_bit: int,
        prev_pm_bit: int,
    ) -> None:
        self._sub_s = max(0.0, min(1.0, subsecond_s))
        self._am_drop_s = am_drop_s
        self._symbol = symbol
        self._pm_bit = pm_bit
        self._prev_pm_bit = prev_pm_bit
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802, ANN001
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()

        bar = QRectF(4, 12, w - 8, 12)
        p.setPen(QPen(QColor(COLORS["bezel_hi"]), 1))
        p.setBrush(QColor(COLORS["recessed_bg"]))
        p.drawRect(bar)

        # Low-power (-17 dB) interval [0, am_drop_s]
        drop_w = bar.width() * self._am_drop_s
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(COLORS["red_dim"]))
        p.drawRect(QRectF(bar.left() + 1, bar.top() + 1, max(0.0, drop_w - 1), bar.height() - 2))

        # High-power (0 dB) interval [am_drop_s, 1.0]
        p.setBrush(QColor("#3E2D12"))
        p.drawRect(
            QRectF(
                bar.left() + drop_w,
                bar.top() + 1,
                max(0.0, bar.width() - drop_w - 1),
                bar.height() - 2,
            )
        )

        # Active swept fill up to current subsecond
        cur_x = bar.left() + bar.width() * self._sub_s
        fill_color = QColor(COLORS["red"]) if self._sub_s < self._am_drop_s else QColor(COLORS["amber"])
        fill_color.setAlpha(190)
        p.setBrush(fill_color)
        p.drawRect(QRectF(bar.left() + 1, bar.top() + 2, max(0.0, cur_x - bar.left() - 1), bar.height() - 4))

        # PM +0.100 s transition marker
        pm_x = bar.left() + bar.width() * PM_TRANSITION_OFFSET_S
        p.setPen(QPen(QColor(COLORS["cyan"]), 1.5))
        p.drawLine(pm_x, bar.top() - 2, pm_x, bar.bottom() + 2)

        # Standard WWVB AM duration ticks (0.2, 0.5, 0.8 s)
        p.setPen(QPen(QColor(COLORS["text_muted"]), 1, Qt.PenStyle.DotLine))
        for mark in (0.2, 0.5, 0.8):
            mx = bar.left() + bar.width() * mark
            p.drawLine(mx, bar.top(), mx, bar.bottom())

        # Bright cursor needle
        p.setPen(QPen(QColor("#FFFFFF"), 1.6))
        p.drawLine(cur_x, bar.top() - 1, cur_x, bar.bottom() + 1)

        # Top caption row
        f = QFont(mono_font_family(), 7)
        p.setFont(f)
        p.setPen(QColor(COLORS["text_secondary"]))
        p.drawText(
            QRectF(4, 0, w - 8, 11),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"1s PULSE  AM={self._symbol} ({int(self._am_drop_s * 1000)}ms DROP)  PM={'180°' if self._pm_bit else '0°'} @+100ms",
        )
        # Bottom tick labels aligned to exact fractional positions along the bar
        p.setPen(QColor(COLORS["text_muted"]))
        for mark, text, align in (
            (0.0, "0.0s", Qt.AlignmentFlag.AlignLeft),
            (0.1, ".1", Qt.AlignmentFlag.AlignCenter),
            (0.2, ".2", Qt.AlignmentFlag.AlignCenter),
            (0.5, ".5", Qt.AlignmentFlag.AlignCenter),
            (0.8, ".8", Qt.AlignmentFlag.AlignCenter),
            (1.0, "1.0s", Qt.AlignmentFlag.AlignRight),
        ):
            mx = bar.left() + bar.width() * mark
            if align == Qt.AlignmentFlag.AlignLeft:
                rect = QRectF(mx, 24, 30, 11)
            elif align == Qt.AlignmentFlag.AlignRight:
                rect = QRectF(mx - 30, 24, 30, 11)
            else:
                rect = QRectF(mx - 14, 24, 28, 11)
            p.setPen(QColor(COLORS["cyan"] if mark == 0.1 else COLORS["text_muted"]))
            p.drawText(rect, align | Qt.AlignmentFlag.AlignVCenter, text)
