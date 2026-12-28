"""课表网格控件：周视图网格、事件卡、悬停预览与占位拖放目标。"""
from __future__ import annotations

from qtpy.QtCore import QMimeData, Qt, Signal
from qtpy.QtGui import QDrag
from qtpy.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from qfluentwidgets import (
    BodyLabel,
    FluentIcon as FIF,
    StrongBodyLabel,
    TransparentToolButton,
    isDarkTheme,
)

from ..api import models
from ..core import timetable

#: 占位拖拽 MIME 类型（负载为占位 id 的十进制字符串）
PLACEHOLDER_MIME = "application/x-njuxk-placeholder"

_PALETTES = {
    timetable.LAYER_COURSE: {
        "light": ("#eaf2ff", "#4a78c2", "#16385f"),
        "dark": ("#1c3148", "#6cb6ff", "#d6e8ff"),
    },
    timetable.LAYER_ENROLL: {
        "light": ("#e6f7f1", "#2f9e7a", "#124a39"),
        "dark": ("#16352d", "#57c9a3", "#d2f5e8"),
    },
    timetable.LAYER_PLAN: {
        "light": ("#f2ecfd", "#7b5cd6", "#3b266a"),
        "dark": ("#2c2444", "#b39bf2", "#e9deff"),
    },
    timetable.LAYER_PLACEHOLDER: {
        "light": ("#fff6dd", "#c69026", "#6b4a00"),
        "dark": ("#3a3220", "#e0b34b", "#ffe7b0"),
    },
    timetable.LAYER_GHOST: {
        "light": ("#eef3fa", "#7c94b5", "#2a3d57"),
        "dark": ("#26303d", "#8da5c2", "#dbe7f5"),
    },
}

_CONFLICT_PALETTE = {
    "light": ("#fde7e9", "#d13438", "#7a1418"),
    "dark": ("#45201f", "#ff8a8a", "#ffd3d3"),
}


def _palette_for(layer: str, conflict: bool) -> tuple:
    dark = "dark" if is_dark() else "light"
    if conflict:
        return _CONFLICT_PALETTE[dark]
    palette = _PALETTES.get(layer, _PALETTES[timetable.LAYER_PLAN])
    return palette[dark]


def is_dark() -> bool:
    try:
        return bool(isDarkTheme())
    except Exception:
        return False


class EventCard(QFrame):
    """课表事件卡（只读课程 / 计划课程 / 占位 / 预览）。"""

    removeRequested = Signal(str, str)

    def __init__(
            self,
            event: timetable.TimetableEvent,
            conflict: bool = False,
            compact: bool = False,
            ghost: bool = False,
            parent=None,
    ):
        super().__init__(parent)
        self.event_data = event
        self._conflict = bool(conflict) or bool(event.conflict)
        self._compact = bool(compact)
        self._ghost = bool(ghost)
        self._drag_start = None
        self.setObjectName("eventCard")
        self._build_ui()
        self._apply_style()
        self._apply_tooltip()

    def _build_ui(self):
        event = self.event_data
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 3, 4)
        layout.setSpacing(1)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(2)
        self.titleLabel = BodyLabel(event.title, self)
        self.titleLabel.setWordWrap(True)
        self.titleLabel.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        top.addWidget(self.titleLabel, 1, Qt.AlignmentFlag.AlignTop)
        self.removeButton = None
        editable = event.layer in timetable.EDITABLE_LAYERS and not self._ghost
        if editable:
            self.removeButton = TransparentToolButton(FIF.CLOSE, self)
            self.removeButton.setFixedSize(18, 18)
            tip = "移回未排占位" if event.layer == timetable.LAYER_PLACEHOLDER else "移出课表计划"
            self.removeButton.setToolTip(tip)
            self.removeButton.clicked.connect(self._on_remove_clicked)
            top.addWidget(self.removeButton, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)

        meta_parts = []
        if event.teacher:
            meta_parts.append(event.teacher)
        week_text = event.weeks_text or (
            "全周" if event.layer == timetable.LAYER_PLACEHOLDER else "周次未知"
        )
        self.metaLabel = BodyLabel(" · ".join(meta_parts), self)
        self.metaLabel.setWordWrap(True)
        self.metaLabel.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        if meta_parts:
            layout.addWidget(self.metaLabel)
        else:
            self.metaLabel.hide()
        self.weekLabel = None
        self.roomLabel = None
        detail_parts = []
        if week_text:
            detail_parts.append(week_text)
        if not self._compact and event.room:
            detail_parts.append(event.room)
        self.detailLabel = BodyLabel(" · ".join(detail_parts), self)
        self.detailLabel.setWordWrap(True)
        self.detailLabel.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.detailLabel.setVisible(bool(detail_parts))
        layout.addWidget(self.detailLabel)
        if self._ghost:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setMinimumWidth(1)

    def _apply_style(self):
        bg, border, text = _palette_for(self.event_data.layer, self._conflict)
        border_style = "dashed" if self._ghost else "solid"
        border_width = "2px" if self._conflict else "1px"
        self.setStyleSheet(
            f"QFrame#eventCard {{"
            f"background-color: {bg};"
            f"border: {border_width} {border_style} {border};"
            f"border-radius: 6px;"
            f"}}"
        )
        dark = is_dark()
        self.titleLabel.setStyleSheet(
            f"color: {text}; background: transparent; font-size: 12px; font-weight: 600;"
        )
        self.metaLabel.setStyleSheet(
            f"color: {text}; background: transparent; font-size: 11px;"
        )
        self.detailLabel.setStyleSheet(
            f"color: {text}; background: transparent; font-size: 11px;"
        )

    def _apply_tooltip(self):
        event = self.event_data
        lines = [event.title]
        if event.teacher:
            lines.append(f"教师：{event.teacher}")
        if event.raw or event.weeks_text or event.room:
            lines.append(f"时间地点：{event.raw or event.weeks_text or event.room}")
        if event.layer == timetable.LAYER_PLACEHOLDER:
            lines.append(f"占位学分：{timetable.format_credits(event.credit)}")
        self.setToolTip("\n".join(lines))

    def _on_remove_clicked(self):
        self.removeRequested.emit(self.event_data.layer, str(self.event_data.source_id))

    # 占位卡可拖拽到任意格子
    def mousePressEvent(self, e):  # noqa: N802
        if (
                self.event_data.layer == timetable.LAYER_PLACEHOLDER
                and not self._ghost
                and e.button() == Qt.MouseButton.LeftButton
        ):
            self._drag_start = e.pos()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        if (
                self._drag_start is not None
                and e.buttons() & Qt.MouseButton.LeftButton
                and self.event_data.layer == timetable.LAYER_PLACEHOLDER
        ):
            if (e.pos() - self._drag_start).manhattanLength() >= QApplication.startDragDistance():
                self._drag_start = None
                self._start_drag()
                return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._drag_start = None
        super().mouseReleaseEvent(e)

    def _start_drag(self):
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(PLACEHOLDER_MIME, str(self.event_data.source_id).encode("utf-8"))
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.MoveAction)


class SlotCell(QFrame):
    """课表单元格：接受点击（反查）与占位拖放。"""

    clicked = Signal(int, int)
    placeholderDropped = Signal(int, int, int)

    def __init__(self, day: int, block_index: int, parent=None):
        super().__init__(parent)
        self.day = day
        self.block_index = block_index
        self.setObjectName("slotCell")
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(4, 4, 4, 4)
        self.layout.setSpacing(4)
        self._selected = False
        self._dark = is_dark()
        self._drag_over = False
        self._min_height = 84
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def add_card(self, card: QWidget):
        self.layout.addWidget(card)

    def finish_cards(self):
        self.layout.addStretch(1)

    def apply_style(self, selected: bool, min_height: int, drag_over: bool = False):
        self._selected = bool(selected)
        self._dark = is_dark()
        self._drag_over = bool(drag_over)
        self._min_height = min_height
        self.setMinimumHeight(min_height)
        if self._dark:
            bg = "rgba(255,255,255,0.035)"
            border = "rgba(255,255,255,0.09)"
            selected_bg = "rgba(108,182,255,0.14)"
            selected_border = "#6cb6ff"
        else:
            bg = "rgba(0,0,0,0.025)"
            border = "rgba(0,0,0,0.07)"
            selected_bg = "rgba(43,108,176,0.08)"
            selected_border = "#2b6cb0"
        if drag_over:
            bg = "rgba(255,214,102,0.22)"
            border = "#c69026"
        if self._selected:
            bg = selected_bg
            border = selected_border
            width = "2px"
        else:
            width = "1px"
        self.setStyleSheet(
            f"QFrame#slotCell {{"
            f"background-color: {bg};"
            f"border: {width} solid {border};"
            f"border-radius: 8px;"
            f"}}"
        )

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.day, self.block_index)
        super().mousePressEvent(e)

    def _accept_drag(self, event) -> bool:
        return event.mimeData().hasFormat(PLACEHOLDER_MIME)

    def dragEnterEvent(self, e):  # noqa: N802
        if self._accept_drag(e):
            e.acceptProposedAction()
            self.apply_style(self._selected, self._min_height, drag_over=True)
        else:
            e.ignore()

    def dragLeaveEvent(self, e):  # noqa: N802
        self.apply_style(self._selected, self._min_height, drag_over=False)
        super().dragLeaveEvent(e)

    def dropEvent(self, e):  # noqa: N802
        self.apply_style(self._selected, self._min_height, drag_over=False)
        if not self._accept_drag(e):
            e.ignore()
            return
        raw = bytes(e.mimeData().data(PLACEHOLDER_MIME)).decode("utf-8", errors="ignore")
        try:
            pid = int(raw.strip())
        except (TypeError, ValueError):
            e.ignore()
            return
        e.acceptProposedAction()
        self.placeholderDropped.emit(pid, self.day, self.block_index)


class TimetableBoard(QWidget):
    """每周课表网格：周一~周日七列 × 7 个大节块（周末列始终显示）。"""

    cellClicked = Signal(int, int)
    placeholderDropped = Signal(int, int, int)
    removeRequested = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._events = []
        self._conflict_keys = set()
        self._week = "all"
        self._compact = False
        self._ghost_events = []
        self._selected_cell = None
        self._cells = {}
        self._grid = None
        self._build_ui()

    def _build_ui(self):
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(6)
        self._grid.setVerticalSpacing(6)
        self.setMinimumWidth(760)

    def set_data(
            self,
            events,
            conflict_keys=None,
            week="all",
            compact=False,
            ghost_events=(),
            selected_cell=None,
    ):
        self._events = list(events or [])
        self._conflict_keys = (
            set(conflict_keys) if conflict_keys is not None
            else timetable.conflicting_keys(self._events)
        )
        self._week = week
        self._compact = bool(compact)
        self._ghost_events = list(ghost_events or [])
        self._selected_cell = selected_cell
        self._render()

    def _clear(self):
        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._cells = {}

    def _visible(self):
        events = timetable.visible_events(self._events, self._week)
        ghosts = timetable.visible_events(self._ghost_events, self._week)
        return events, ghosts

    def _render(self):
        self._clear()
        events, ghosts = self._visible()
        days = list(range(1, 8))

        # 表头
        corner = BodyLabel("节次", self)
        corner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._set_gray(corner)
        self._grid.addWidget(corner, 0, 0)
        for col, day in enumerate(days, start=1):
            count = len({
                ev.teaching_class_id or ev.source_id or ev.key
                for ev in events if ev.day == day
            })
            text = models.WEEKDAY_NAMES[day - 1]
            if count:
                text = f"{text} · {count} 门"
            header = StrongBodyLabel(text, self)
            header.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._grid.addWidget(header, 0, col)
            self._grid.setColumnStretch(col, 1)
        self._grid.setColumnStretch(0, 0)

        cell_events = {}
        for ev in events:
            for block_index, (low, high) in enumerate(timetable.BLOCKS):
                if ev.start <= high and ev.end >= low:
                    cell_events.setdefault((ev.day, block_index), []).append(ev)
        ghost_cells = {}
        for ev in ghosts:
            for block_index, (low, high) in enumerate(timetable.BLOCKS):
                if ev.start <= high and ev.end >= low:
                    ghost_cells.setdefault((ev.day, block_index), []).append(ev)

        min_height = 56 if self._compact else 84
        row_index = 1
        for block_index, (low, high) in enumerate(timetable.BLOCKS):
            if block_index in (2, 4):
                divider = QFrame(self)
                divider.setObjectName("blockDivider")
                divider.setFixedHeight(2)
                dark = is_dark()
                color = "rgba(255,255,255,0.12)" if dark else "rgba(0,0,0,0.08)"
                divider.setStyleSheet(
                    f"QFrame#blockDivider {{ background-color: {color}; border: none; }}"
                )
                self._grid.addWidget(divider, row_index, 0, 1, len(days) + 1)
                self._grid.setRowMinimumHeight(row_index, 2)
                row_index += 1
            row_label = BodyLabel(f"{low}-{high}节", self)
            row_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._set_gray(row_label)
            self._grid.addWidget(row_label, row_index, 0, Qt.AlignmentFlag.AlignTop)
            self._grid.setRowMinimumHeight(row_index, min_height)
            for col, day in enumerate(days, start=1):
                cell = SlotCell(day, block_index, self)
                selected = self._selected_cell == (day, block_index)
                for ev in cell_events.get((day, block_index), []):
                    card = EventCard(
                        ev,
                        conflict=ev.key in self._conflict_keys,
                        compact=self._compact,
                        parent=cell,
                    )
                    card.removeRequested.connect(self.removeRequested)
                    cell.add_card(card)
                for ev in ghost_cells.get((day, block_index), []):
                    card = EventCard(
                        ev,
                        conflict=bool(ev.conflict),
                        compact=self._compact,
                        ghost=True,
                        parent=cell,
                    )
                    cell.add_card(card)
                cell.finish_cards()
                cell.apply_style(selected, min_height)
                cell.clicked.connect(self.cellClicked)
                cell.placeholderDropped.connect(self.placeholderDropped)
                self._grid.addWidget(cell, row_index, col)
                self._cells[(day, block_index)] = cell
            row_index += 1

    @staticmethod
    def _set_gray(label):
        label.setTextColor("#606060", "#d2d2d2")

    def cell_at(self, day: int, block_index: int):
        return self._cells.get((day, block_index))

    def cells(self):
        return dict(self._cells)
