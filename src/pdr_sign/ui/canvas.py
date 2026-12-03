"""The document canvas: PageView plus pointer interaction.

Links, text selection (drag, double-click, context menu, copy) and search highlights.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, Signal
from PySide6.QtGui import (
    QClipboard,
    QColor,
    QContextMenuEvent,
    QCursor,
    QGuiApplication,
    QKeyEvent,
    QMouseEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QMenu,
    QWidget,
)

from pdr_sign.services.document import Document, LinkInfo
from pdr_sign.services.search import SearchHit
from pdr_sign.services.text import word_at
from pdr_sign.ui import canvas_fill, tool_cursor
from pdr_sign.ui.fill_layer import FillLayer
from pdr_sign.ui.fill_model import FillModel
from pdr_sign.ui.item_actions import ItemActions
from pdr_sign.ui.overlay.base import OverlayGraphic
from pdr_sign.ui.overlay.field_paint import FieldColors
from pdr_sign.ui.overlay.field_widgets import FieldLayer, FieldProxy, ToggleField
from pdr_sign.ui.page_item import PageItem
from pdr_sign.ui.page_view import PageView
from pdr_sign.ui.render_scheduler import RenderScheduler
from pdr_sign.ui.text_selection import TextSelection
from pdr_sign.ui.theme import Tokens

AUTOSCROLL_EDGE = 24  # px from the viewport edge where a drag starts scrolling


def clipboard() -> QClipboard:
    """The system clipboard. Tests replace this so they never touch the user's."""
    return QGuiApplication.clipboard()


def translucent(hex_color: str, alpha: int) -> QColor:
    color = QColor(hex_color)
    color.setAlpha(alpha)
    return color


class Canvas(PageView):
    external_link = Signal(str)
    # A click on a form field or "Sign here" box, or a click on empty page space that
    # starts typing, finished: the window opens Fill & Sign.
    fill_requested = Signal()

    def __init__(
        self, doc: Document, scheduler: RenderScheduler, parent: QWidget | None = None
    ) -> None:
        super().__init__(doc, scheduler, parent)
        self.selection = TextSelection(doc, self)
        self.selection.changed.connect(self._on_selection_changed)
        self._press_pos: QPoint | None = None
        self._press_link: LinkInfo | None = None
        self._press_field = False
        self._press_had_selection = False  # something was selected/being typed at press
        self._selecting = False
        self._search_pages: set[int] = set()
        self._current_hit: SearchHit | None = None
        self._press_to_items = False
        self.fill_layer: FillLayer | None = None
        self.item_actions = ItemActions(self)
        self.pointer: QPoint | None = None  # where the mouse is over the viewport
        self.fill_mode_active = False  # the Fill & Sign panel is open (rubber band)
        self.field_layer: FieldLayer | None = None
        self.scene().focusItemChanged.connect(self._on_focus_item)

    def attach_fill(self, model: FillModel) -> None:
        """Show the document's form fields and Fill & Sign items."""
        self.field_layer = FieldLayer(model, self.page_items)
        self.fill_layer = FillLayer(model, self.page_items)

    def release_interaction(self) -> None:
        """End everything in progress (see canvas_fill.release_interaction)."""
        canvas_fill.release_interaction(self)

    def reset_press(self) -> None:
        """Forget a press whose release won't come."""
        self._press_to_items = self._press_field = self._selecting = False
        self._press_pos, self._press_link = None, None

    # --- appearance -------------------------------------------------------------

    @staticmethod
    def set_tokens(t: Tokens) -> None:
        PageItem.selection_color = translucent(t.accent, 80)
        PageItem.hit_color = translucent(t.search_hit, 110)
        PageItem.current_hit_color = translucent(t.search_current, 150)
        OverlayGraphic.accent = QColor(t.accent)
        FieldColors.fill = QColor(t.field_fill)
        FieldColors.border = QColor(t.field_border)
        FieldColors.accent = QColor(t.accent)
        tool_cursor.set_tokens(t)

    # --- search highlights ---------------------------------------------------------

    def set_search_hits(self, hits: list[SearchHit]) -> None:
        canvas_fill.set_search_hits(self, hits)

    def set_current_hit(self, hit: SearchHit | None) -> None:
        canvas_fill.set_current_hit(self, hit)

    # --- selection -----------------------------------------------------------------

    def _on_selection_changed(self, pages: set[int]) -> None:
        for page in pages:
            item = self.page_items[page]
            item.selection_rects = self.selection.rects(page)
            item.update()

    def copy_selection(self) -> bool:
        text = self.selection.text()
        if text:
            clipboard().setText(text)
        return bool(text)

    def _publish_primary_selection(self) -> None:
        """X11/Wayland middle-click paste gets the selected text, as in other apps."""
        board = clipboard()
        text = self.selection.text()
        if text and board.supportsSelection():
            board.setText(text, QClipboard.Mode.Selection)

    # --- hit testing ---------------------------------------------------------------

    def _page_point(self, pos: QPoint) -> tuple[int, QPointF] | None:
        if self.page_layout is None:
            return None
        scene = self.mapToScene(pos)
        page = self.page_layout.page_at(scene.y())
        return page, self.page_items[page].mapFromScene(scene)

    def _link_at(self, pos: QPoint) -> LinkInfo | None:
        hit = self._page_point(pos)
        if hit is None:
            return None
        item = self.page_items[hit[0]]
        return item.link_at(hit[1]) if item.page_rect().contains(hit[1]) else None

    def _over_text(self, pos: QPoint) -> bool:
        hit = self._page_point(pos)
        if hit is None:
            return False
        page, local = hit
        return word_at(self.doc.words(page), local.x(), local.y()) is not None

    # --- mouse -------------------------------------------------------------------

    def _interactive_item_at(self, pos: QPoint) -> bool:
        """A form field or Fill & Sign item (anything above the page itself)."""
        item = self.itemAt(pos)
        return item is not None and not isinstance(item, PageItem)

    @property
    def placing(self) -> bool:
        """A placing tool is active: clicks put items down."""
        return self.fill_layer is not None and bool(self.fill_layer.tool)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        # An active tool wins over form-field editors, the "Sign here" box and text
        # selection (before, a field editor took the click, so an armed signature
        # showed a text cursor). A placed item under the pointer wins over the tool:
        # the click selects it to move, resize or delete, instead of stacking another.
        left = event.button() == Qt.MouseButton.LeftButton
        on_item = canvas_fill.overlay_at(self, pos) is not None
        if (
            left
            and self.placing
            and not on_item
            and (self._start_line(pos) or self._place_with_tool(pos))
        ):
            self._press_to_items = False
            event.accept()
            return
        self._press_to_items = self._interactive_item_at(pos)
        if self._press_to_items:
            field = canvas_fill.field_at(self, pos) if left else None
            super().mousePressEvent(event)
            # A dropdown's popup takes the release, so announce it now; everything else
            # after the release, so opening the panel can't move the field mid-click.
            if isinstance(field, FieldProxy) and isinstance(field.widget(), QComboBox):
                self.fill_requested.emit()
            else:
                self._press_field = field is not None
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if self._start_line(pos) or self._place_with_tool(pos):
                event.accept()
                return
            focused = self.scene().focusItem()
            self._press_had_selection = bool(
                self.scene().selectedItems() or not self.selection.is_empty or focused
            )
            adds = bool(event.modifiers() & canvas_fill.ADD_MODIFIERS)
            if self.fill_mode_active and not self._over_text(pos):
                self.item_actions.band_press(pos, adds)  # a drag from here selects items
            if not adds:
                self.scene().clearSelection()
            if focused is not None:
                focused.clearFocus()  # commits a field being edited
            self._press_pos = pos
            self._press_link = self._link_at(self._press_pos)
            self._selecting = False
            self.setFocus()
            event.accept()
            return
        super().mousePressEvent(event)

    def _start_line(self, pos: QPoint) -> bool:
        layer = self.fill_layer
        hit = self._page_point(pos)
        if layer is None or layer.tool != "line" or hit is None:
            return False
        page, local = hit
        if not self.page_items[page].page_rect().contains(local):
            return False
        self.scene().clearSelection()
        layer.begin_line(page, local)
        return True

    def _place_with_tool(self, pos: QPoint) -> bool:
        layer = self.fill_layer
        hit = self._page_point(pos)
        if layer is None or not layer.tool or hit is None:
            return False
        page, local = hit
        if not self.page_items[page].page_rect().contains(local):
            return False
        self.scene().clearSelection()
        layer.place(page, local)
        return True

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        self.pointer = pos
        if self._press_to_items:
            super().mouseMoveEvent(event)
            return
        draft = self.fill_layer.draft if self.fill_layer is not None else None
        if draft is not None:
            parent = draft.parentItem()
            if parent is not None:
                local = parent.mapFromScene(self.mapToScene(pos))
                shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                self.fill_layer.drag_line(local, any_angle=shift)  # type: ignore[union-attr]
            event.accept()
            return
        if self._press_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            moved = (pos - self._press_pos).manhattanLength()
            if moved >= QApplication.startDragDistance() and self.item_actions.band_move(pos):
                event.accept()  # a rubber band from empty space (Fill & Sign open)
                return
            if not self._selecting and moved >= QApplication.startDragDistance():
                start = self._page_point(self._press_pos)
                self._selecting = start is not None and self.selection.begin(
                    start[0], start[1].x(), start[1].y()
                )
            if self._selecting:
                self._autoscroll(pos)
                hit = self._page_point(pos)
                if hit is not None:
                    self.selection.extend(hit[0], hit[1].x(), hit[1].y())
            event.accept()
            return
        shape: QCursor | Qt.CursorShape
        if self.fill_layer is not None and self.fill_layer.tool:
            shape = tool_cursor.for_tool(self.fill_layer.tool)
        elif self._link_at(pos) is not None:
            shape = Qt.CursorShape.PointingHandCursor
        elif self._over_text(pos):
            shape = Qt.CursorShape.IBeamCursor
        else:
            shape = Qt.CursorShape.ArrowCursor
        self.viewport().setCursor(shape)
        super().mouseMoveEvent(event)
        layer = self.fill_layer
        if layer is not None and layer.tool and canvas_fill.overlay_at(self, pos) is None:
            # Field editors set a text cursor while hovered; placing wins over them.
            # Over a placed item its own (move) cursor shows: a click selects.
            self.viewport().setCursor(tool_cursor.for_tool(layer.tool))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._press_to_items:
            self._press_to_items = False
            super().mouseReleaseEvent(event)
            if self._press_field:
                self._press_field = False
                self.fill_requested.emit()
            return
        if self.fill_layer is not None and self.fill_layer.draft is not None:
            self.fill_layer.end_line()
            event.accept()
            return
        if event.button() != Qt.MouseButton.LeftButton or self._press_pos is None:
            super().mouseReleaseEvent(event)
            return
        pos = event.position().toPoint()
        if self.item_actions.band_release():
            self._press_pos, self._press_link, self._selecting = None, None, False
            event.accept()
            return
        self.item_actions.band_cancel()
        if self._selecting:
            self._publish_primary_selection()
        else:
            link = self._link_at(pos)
            if link is not None and link == self._press_link:
                self._follow(link)
            else:
                self.selection.clear()
                if link is None and not self._press_had_selection:
                    canvas_fill.type_at(self, pos)
        self._press_pos, self._press_link, self._selecting = None, None, False
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.placing:
            # A quick second click with a sticky tool (check, cross, …) places again.
            self.mousePressEvent(event)
            return
        if self._interactive_item_at(event.position().toPoint()):
            super().mouseDoubleClickEvent(event)
            return
        hit = self._page_point(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and hit is not None:
            if self.selection.select_word(hit[0], hit[1].x(), hit[1].y()):
                self._publish_primary_selection()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        canvas_fill.context_menu(self, event)

    def item_menu(self, pos: QPoint) -> QMenu:
        """The right-click menu for the placed item at viewport ``pos``."""
        return self.item_actions.menu(pos)

    def copy_any(self) -> bool:
        """Ctrl+C: the words being typed, else the selected items, else page text."""
        return canvas_fill.copy_any(self)

    def leaveEvent(self, event: QEvent) -> None:
        self.pointer = None
        super().leaveEvent(event)

    # --- keyboard -------------------------------------------------------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not canvas_fill.key_press(self, event):
            super().keyPressEvent(event)

    def _on_focus_item(self, new: object, _old: object, reason: Qt.FocusReason) -> None:
        """Tabbing into a field or item off-screen scrolls it into view."""
        if reason == Qt.FocusReason.MouseFocusReason:
            return
        if isinstance(new, FieldProxy | ToggleField):
            self.reveal(new.field.page, new.field.rect)
        elif isinstance(new, OverlayGraphic):
            self.reveal(new.item.page, new.scene_rect_in_page())

    def _follow(self, link: LinkInfo) -> None:
        if link.uri:
            self.external_link.emit(link.uri)
        elif link.page is not None:
            self.go_to_page(link.page, link.y)

    def _autoscroll(self, pos: QPoint) -> None:
        bar = self.verticalScrollBar()
        height = self.viewport().height()
        if pos.y() < AUTOSCROLL_EDGE:
            bar.setValue(bar.value() - (AUTOSCROLL_EDGE - pos.y()))
        elif pos.y() > height - AUTOSCROLL_EDGE:
            bar.setValue(bar.value() + (pos.y() - height + AUTOSCROLL_EDGE))
