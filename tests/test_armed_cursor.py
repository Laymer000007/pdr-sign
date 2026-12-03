"""Armed signature, initials or stamp: the pointer shows the tool's icon over the page,
and the saved tile you picked stays highlighted until the item is placed."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from pdr_sign.ui import tool_cursor
from pdr_sign.ui.document_tab import DocumentTab
from pdr_sign.ui.main_window import MainWindow
from tests import ui_helpers as ui
from tests.conftest import make_text_pdf
from tests.test_ui_sign import png_of

KINDS = ("signature", "initials", "stamp")


@pytest.fixture(autouse=True)
def no_slide(monkeypatch: pytest.MonkeyPatch) -> None:
    ui.no_slide_animation(monkeypatch)


@pytest.fixture
def window(qtbot: QtBot, qapp: QApplication, tmp_path: Path) -> Iterator[MainWindow]:
    yield from ui.make_window(qtbot, qapp, tmp_path)


@pytest.fixture
def tab(window: MainWindow, tmp_path: Path) -> DocumentTab:
    tab = ui.open_tab(window, make_text_pdf(tmp_path / "doc.pdf", 2))
    window.set_fill_mode(True)
    for kind in KINDS:
        window.signatures.add(kind, png_of(300, 100), remember=True)
        window.signatures.add(kind, png_of(200, 100), remember=True)
    QApplication.processEvents()
    return tab


def hover(tab: DocumentTab, x: float, y: float) -> None:
    """A mouse move to page point (x, y) (see test_item_clipboard.pointer_to)."""
    vp = tab.view.viewport()
    pos = QPointF(ui.at(tab, x, y))
    event = QMouseEvent(
        QEvent.Type.MouseMove,
        pos,
        QPointF(vp.mapToGlobal(pos.toPoint())),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(vp, event)
    QApplication.processEvents()


def pick(tab: DocumentTab, kind: str, n: int) -> None:
    button = tab.panel.saved[kind].buttons[n]
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()


def lit(tab: DocumentTab) -> list[tuple[str, int]]:
    return [
        (kind, n)
        for kind, strip in tab.panel.saved.items()
        for n, button in enumerate(strip.buttons)
        if button.isChecked()
    ]


@pytest.mark.parametrize("kind", KINDS)
def test_picked_tile_stays_lit_and_pointer_shows_the_tool(tab: DocumentTab, kind: str) -> None:
    pick(tab, kind, 1)
    assert lit(tab) == [(kind, 1)]
    hover(tab, 300, 300)
    shown = tab.view.viewport().cursor()
    assert shown.shape() == Qt.CursorShape.BitmapCursor
    expected = tool_cursor.for_tool(kind)
    assert shown.pixmap().toImage() == expected.pixmap().toImage()
    hover(tab, 310, 320)  # still lit while moving about
    assert lit(tab) == [(kind, 1)]

    ui.click(tab, ui.at(tab, 300, 300))
    (item,) = tab.model.items.values()
    assert item.kind == kind
    assert lit(tab) == []  # placed: the tile goes back to normal
    hover(tab, 100, 700)  # away from the new item, over plain page
    assert tab.view.viewport().cursor().shape() != Qt.CursorShape.BitmapCursor


def test_each_tool_has_its_own_cursor() -> None:
    images = [tool_cursor.for_tool(k).pixmap().toImage() for k in KINDS]
    assert all(not i.isNull() for i in images)
    assert images[0] != images[1] != images[2] != images[0]
    assert tool_cursor.for_tool("check").shape() == Qt.CursorShape.CrossCursor


def test_picking_another_tile_moves_the_highlight(tab: DocumentTab) -> None:
    pick(tab, "signature", 0)
    pick(tab, "stamp", 1)
    assert lit(tab) == [("stamp", 1)]
    hover(tab, 300, 300)
    assert tab.view.viewport().cursor().pixmap().toImage() == (
        tool_cursor.for_tool("stamp").pixmap().toImage()
    )


def test_escape_drops_the_highlight(tab: DocumentTab) -> None:
    pick(tab, "initials", 0)
    hover(tab, 300, 300)
    esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(tab.view, esc)
    QApplication.processEvents()
    assert tab.view.fill_layer is not None and tab.view.fill_layer.tool == ""
    assert lit(tab) == []
    assert tab.view.viewport().cursor().shape() != Qt.CursorShape.BitmapCursor


def test_tool_tile_lights_the_saved_one_it_uses(tab: DocumentTab) -> None:
    """The Signature tool places the latest saved signature: that tile lights up."""
    QTest.mouseClick(tab.panel._buttons["signature"], Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    latest = tab.library.latest("signature")
    assert latest is not None
    ids = [i.id for i in tab.library.items("signature")]
    assert lit(tab) == [("signature", ids.index(latest.id))]


def test_only_the_picked_tile_lights_when_two_look_the_same(
    window: MainWindow, tab: DocumentTab
) -> None:
    same = png_of(250, 100)
    window.signatures.add("signature", same, remember=True)
    window.signatures.add("signature", same, remember=True)
    QApplication.processEvents()
    pick(tab, "signature", 1)
    assert lit(tab) == [("signature", 1)]
