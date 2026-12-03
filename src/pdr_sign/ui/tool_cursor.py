"""Pointer for the placing tools: an armed signature, initials or stamp shows its own
panel icon, centred where the item will land. Other tools keep the crosshair."""

from __future__ import annotations

from functools import cache

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QCursor, QGuiApplication, QPainter, QPixmap

from pdr_sign.ui import icons
from pdr_sign.ui.fill_sign_panel import IMAGE_TOOLS, TOOL_BUTTONS
from pdr_sign.ui.theme import LIGHT, Tokens

ICONS = {tool: icon for tool, _label, icon, _hint in TOOL_BUTTONS if tool in IMAGE_TOOLS}
SIZE = 32  # logical px
GLYPH = 24
HALO = 1.5  # outline around the glyph, so it shows on light and dark pages

_colors = (LIGHT.accent, LIGHT.paper)


def set_tokens(t: Tokens) -> None:
    global _colors
    _colors = (t.accent, t.paper)


def for_tool(tool: str) -> QCursor:
    if tool not in ICONS:
        return QCursor(Qt.CursorShape.CrossCursor)
    screen = QGuiApplication.primaryScreen()
    dpr = screen.devicePixelRatio() if screen is not None else 1.0
    return _cursor(ICONS[tool], *_colors, dpr)


@cache
def _cursor(name: str, color: str, halo: str, dpr: float) -> QCursor:
    px = QPixmap(round(SIZE * dpr), round(SIZE * dpr))
    px.fill(Qt.GlobalColor.transparent)
    px.setDevicePixelRatio(dpr)
    offset = (SIZE - GLYPH) / 2
    painter = QPainter(px)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    outline = icons.pixmap(name, halo, GLYPH, dpr)
    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)):
        painter.drawPixmap(QPointF(offset + dx * HALO, offset + dy * HALO), outline)
    painter.drawPixmap(QPointF(offset, offset), icons.pixmap(name, color, GLYPH, dpr))
    painter.end()
    return QCursor(px)  # hotspot in the centre: the item is centred on the click
