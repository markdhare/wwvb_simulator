"""Interactive 60-second dual-layer (AM + Enhanced PM) WWVB bit matrix widget."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from wwvb_simulator.gui.theme import (
    AM_FIELD_COLORS,
    COLORS,
    PM_FIELD_COLORS,
    mono_font_family,
)
from wwvb_simulator.wwvb.encoder import AMSymbol, WWVBFrame


class WWVBBitMatrix(QWidget):
    """Compact 6x10 matrix rendering all 60 seconds of both AM and PM streams simultaneously.

    - Upper half of each cell: Legacy AM/PWM symbol ('0', '1', 'M') + field code
    - Lower half of each cell: Enhanced PM BPSK bit ('0', '1') + field code
    - Glowing live cursor with sub-second sweep bar on active transmitting second
    - Hover / Click inspects any second in detail
    """

    bitHovered = Signal(int)
    bitSelected = Signal(int)

    COLS = 10
    ROWS = 6

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._frame: WWVBFrame | None = None
        self._active_second: int = 0
        self._active_subsecond: float = 0.0
        self._selected_second: int | None = None
        self._hover_second: int | None = None
        self.setMouseTracking(True)
        self.setMinimumSize(640, 186)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_frame(self, frame: WWVBFrame) -> None:
        self._frame = frame
        self.update()

    def set_playhead(self, second: int, subsecond_s: float) -> None:
        self._active_second = max(0, min(59, second))
        self._active_subsecond = max(0.0, min(1.0, subsecond_s))
        self.update()

    def set_selected_second(self, second: int | None) -> None:
        self._selected_second = second
        self.update()

    def _cell_rect(self, index: int) -> QRectF:
        pad = 3.0
        gap = 3.0
        row = index // self.COLS
        col = index % self.COLS
        avail_w = self.width() - 2 * pad - (self.COLS - 1) * gap
        avail_h = self.height() - 2 * pad - (self.ROWS - 1) * gap
        cw = avail_w / self.COLS
        ch = avail_h / self.ROWS
        return QRectF(pad + col * (cw + gap), pad + row * (ch + gap), cw, ch)

    def _index_at(self, pos: QPointF) -> int | None:
        for i in range(60):
            if self._cell_rect(i).contains(pos):
                return i
        return None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        idx = self._index_at(event.position())
        if idx != self._hover_second:
            self._hover_second = idx
            if idx is not None:
                self.bitHovered.emit(idx)
            self.update()

    def leaveEvent(self, _event) -> None:  # noqa: N802, ANN001
        if self._hover_second is not None:
            self._hover_second = None
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._index_at(event.position())
            if idx is not None:
                self._selected_second = None if self._selected_second == idx else idx
                self.bitSelected.emit(idx)
                self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802, ANN001
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), QColor(COLORS["recessed_bg"]))

        if self._frame is None:
            return

        mono = mono_font_family()
        f_sec = QFont(mono, 6, QFont.Weight.Bold)
        f_tag = QFont(mono, 6)
        f_bit = QFont(mono, 8, QFont.Weight.Bold)

        for idx in range(60):
            bit = self._frame.bits[idx]
            rect = self._cell_rect(idx)
            is_active = idx == self._active_second
            is_selected = idx == self._selected_second
            is_hover = idx == self._hover_second

            # Base cell fill
            bg = QColor("#181D23")
            if is_active:
                bg = QColor("#252319")
            elif is_selected:
                bg = QColor("#1D2936")
            elif is_hover:
                bg = QColor("#202730")

            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(rect, 2.0, 2.0)

            am_col = QColor(AM_FIELD_COLORS.get(bit.am_field, COLORS["text_muted"]))
            pm_col = QColor(PM_FIELD_COLORS.get(bit.pm_field, COLORS["cyan"]))

            # Vertical left color strips: top half = AM field color, bottom half = PM field color
            mid_y = rect.top() + rect.height() * 0.52
            p.setBrush(am_col)
            p.drawRect(QRectF(rect.left() + 1, rect.top() + 1, 2.5, (mid_y - rect.top()) - 1.5))
            p.setBrush(pm_col)
            p.drawRect(QRectF(rect.left() + 1, mid_y + 0.5, 2.5, (rect.bottom() - mid_y) - 1.5))

            # Subtle divider between AM and PM halves
            p.setPen(QPen(QColor("#252D36"), 0.8))
            p.drawLine(rect.left() + 4, mid_y, rect.right() - 2, mid_y)

            # Active cell sub-second sweep bar along bottom edge
            if is_active:
                sweep_w = (rect.width() - 2) * self._active_subsecond
                sweep_col = (
                    QColor(COLORS["red"])
                    if self._active_subsecond < bit.am_drop_s
                    else QColor(COLORS["amber"])
                )
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(sweep_col)
                p.drawRect(QRectF(rect.left() + 1, rect.bottom() - 2.5, sweep_w, 2.0))

            # Top-left second number
            p.setFont(f_sec)
            p.setPen(QColor(COLORS["amber"] if is_active else COLORS["text_muted"]))
            p.drawText(
                QRectF(rect.left() + 5, rect.top() + 1, 18, 11),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                f"{idx:02d}",
            )

            # AM field tag (top-right)
            p.setFont(f_tag)
            p.setPen(am_col if bit.am_field != "UNUSED" else QColor(COLORS["text_muted"]))
            p.drawText(
                QRectF(rect.left() + 21, rect.top() + 1, rect.width() - 24, 11),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                bit.am_label,
            )

            # AM symbol (upper center-right, bold)
            p.setFont(f_bit)
            if bit.am_symbol == AMSymbol.MARK:
                sym_col = QColor(COLORS["red"])
            elif bit.am_symbol == AMSymbol.ONE:
                sym_col = QColor(COLORS["amber"])
            else:
                sym_col = QColor("#8D99A8")
            p.setPen(sym_col)
            p.drawText(
                QRectF(rect.left() + 5, rect.top() + 8, rect.width() - 8, (mid_y - rect.top()) - 7),
                Qt.AlignmentFlag.AlignCenter,
                bit.am_symbol.code,
            )

            # PM field tag (lower-left) & PM bit (lower-right)
            pm_h = rect.bottom() - mid_y - 2
            p.setFont(f_tag)
            p.setPen(pm_col)
            p.drawText(
                QRectF(rect.left() + 5, mid_y + 1, rect.width() * 0.55, pm_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                bit.pm_label,
            )

            p.setFont(f_bit)
            p.setPen(QColor(COLORS["cyan"]) if bit.pm_bit else QColor("#7E8B9B"))
            p.drawText(
                QRectF(rect.left() + rect.width() * 0.5, mid_y + 1, rect.width() * 0.45, pm_h),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                str(bit.pm_bit),
            )

            # Cell border
            if is_active:
                border_pen = QPen(QColor(COLORS["amber"]), 1.8)
            elif is_selected:
                border_pen = QPen(QColor(COLORS["cyan"]), 1.6)
            elif is_hover:
                border_pen = QPen(QColor(COLORS["text_secondary"]), 1.1)
            else:
                border_pen = QPen(QColor(COLORS["bezel_border"]), 0.9)
            p.setPen(border_pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rect, 2.0, 2.0)
