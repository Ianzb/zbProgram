"""课表页：可视化周课表 + 候选课程池 + 计划课程 + 自定义占位。

数据来源：
- 我的课程 / 我的报名：由装配层从两个 ``CourseResultPage`` 的 ``resultsLoaded``
  信号回填（只读层）；
- 计划课程 / 自定义占位 / 视图偏好：``core.state`` 按学号分桶持久化；
- 候选课程池：本地收藏（收藏页与选课页实时同步）。

线程约定：本页只做本地渲染与持久化，无网络请求；跨线程信号由装配层转发到
主线程后再调用本页方法。
"""
from __future__ import annotations

from qtpy.QtCore import QMimeData, Qt, QTimer, Signal
from qtpy.QtGui import QDrag
from qtpy.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from qfluentwidgets import (
    BodyLabel,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PushButton,
    SmoothScrollArea,
    StrongBodyLabel,
    ToolButton,
    TransparentToolButton,
)

from ..api import models
from ..api.client import XkClient
from ..core import state, timetable
from .info import info_parent
from .layout import MARGIN, SPACING, apply_page_margins, apply_tool_row
from .login import _host_program, _host_setting
from .timetable_board import PLACEHOLDER_MIME, TimetableBoard, is_dark

_LAYER_NAMES = {
    timetable.LAYER_COURSE: "我的课程",
    timetable.LAYER_ENROLL: "我的报名",
    timetable.LAYER_PLAN: "我的课表计划",
}


def _clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()


def _row_qss(conflict=False, planned=False, hover=False) -> str:
    dark = is_dark()
    if dark:
        bg = "rgba(255,255,255,0.09)" if hover else "rgba(255,255,255,0.035)"
        border = "rgba(255,255,255,0.09)"
        if conflict:
            border = "#ff8a8a"
        elif planned:
            border = "#b39bf2"
    else:
        bg = "rgba(0,0,0,0.055)" if hover else "rgba(0,0,0,0.02)"
        border = "rgba(0,0,0,0.08)"
        if conflict:
            border = "#d13438"
        elif planned:
            border = "#7b5cd6"
    return (
        f"QFrame#listRow {{ background-color: {bg}; border: 1px solid {border};"
        f" border-radius: 8px; }}"
    )


class CandidateRow(QFrame):
    """左侧候选课程行：点击加入/移出计划，悬停预览课表位置。"""

    clicked = Signal(object)
    hovered = Signal(object)
    hoverLeft = Signal()

    def __init__(self, course, conflict=False, planned=False, conflict_titles=(),
                 parent=None):
        super().__init__(parent)
        self.course = course
        self.conflict = bool(conflict)
        self.planned = bool(planned)
        self.conflict_titles = list(conflict_titles or [])
        self.setObjectName("listRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(2)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self.titleLabel = BodyLabel(course.course_name or course.course_number, self)
        self.titleLabel.setWordWrap(True)
        self.badgeLabel = BodyLabel("", self)
        self.badgeLabel.hide()
        top.addWidget(self.titleLabel, 1, Qt.AlignmentFlag.AlignTop)
        top.addWidget(self.badgeLabel, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)

        info_parts = [p for p in (course.teacher_name, course.teaching_place) if p]
        self.infoLabel = BodyLabel(" · ".join(info_parts) or course.course_number, self)
        self.infoLabel.setWordWrap(True)
        layout.addWidget(self.infoLabel)
        self.conflictLabel = BodyLabel("", self)
        self.conflictLabel.setWordWrap(True)
        self.conflictLabel.setVisible(False)
        layout.addWidget(self.conflictLabel)
        self.ratioLabel = BodyLabel(timetable.ratio_label(course), self)
        layout.addWidget(self.ratioLabel)

        dark = is_dark()
        title_color = "#f0f0f0" if dark else "#1a1a1a"
        gray = "#c8c8c8" if dark else "#606060"
        self.titleLabel.setStyleSheet(
            f"color: {title_color}; background: transparent; font-weight: 600;"
        )
        self.infoLabel.setStyleSheet(f"color: {gray}; background: transparent;")
        self.ratioLabel.setStyleSheet(f"color: {gray}; background: transparent;")
        badge_parts = []
        if self.planned:
            badge_parts.append("已计划")
        if self.conflict:
            badge_parts.append("时间冲突")
        if badge_parts:
            self.badgeLabel.setText(" · ".join(badge_parts))
            color = "#ff99a4" if (dark and self.conflict) else (
                "#c42b1c" if self.conflict else ("#c3b0ff" if dark else "#6b4fc4")
            )
            self.badgeLabel.setStyleSheet(
                f"color: {color}; background: transparent; font-weight: 600;"
            )
            self.badgeLabel.show()
        if self.conflict and self.conflict_titles:
            text = "与 " + "、".join(f"「{t}」" for t in self.conflict_titles[:3]) + " 冲突"
            self.conflictLabel.setText(text)
            self.conflictLabel.setStyleSheet(
                "color: #c42b1c; background: transparent;"
                if not dark else "color: #ff99a4; background: transparent;"
            )
            self.conflictLabel.show()
        for label in (self.titleLabel, self.badgeLabel, self.infoLabel,
                      self.conflictLabel, self.ratioLabel):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setStyleSheet(_row_qss(self.conflict, self.planned, False))
        self.setMinimumWidth(1)

    def enterEvent(self, e):  # noqa: N802
        self.setStyleSheet(_row_qss(self.conflict, self.planned, True))
        self.hovered.emit(self.course)
        super().enterEvent(e)

    def leaveEvent(self, e):  # noqa: N802
        self.setStyleSheet(_row_qss(self.conflict, self.planned, False))
        self.hoverLeft.emit()
        super().leaveEvent(e)

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.course)
        super().mousePressEvent(e)


class PlannedRow(QFrame):
    """「我的课表计划」行：悬停预览 + 移除按钮。"""

    removed = Signal(object)
    hovered = Signal(object)
    hoverLeft = Signal()

    def __init__(self, course, parent=None):
        super().__init__(parent)
        self.course = course
        self.setObjectName("listRow")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 6, 7)
        layout.setSpacing(2)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self.titleLabel = BodyLabel(course.course_name or course.course_number, self)
        self.titleLabel.setWordWrap(True)
        self.removeButton = TransparentToolButton(FIF.CLOSE, self)
        self.removeButton.setFixedSize(22, 22)
        self.removeButton.setToolTip("移出课表计划")
        self.removeButton.clicked.connect(lambda: self.removed.emit(self.course))
        top.addWidget(self.titleLabel, 1, Qt.AlignmentFlag.AlignTop)
        top.addWidget(self.removeButton, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)
        info_parts = [p for p in (course.teacher_name, course.teaching_place) if p]
        self.infoLabel = BodyLabel(" · ".join(info_parts) or course.course_number, self)
        self.infoLabel.setWordWrap(True)
        layout.addWidget(self.infoLabel)
        dark = is_dark()
        title_color = "#f0f0f0" if dark else "#1a1a1a"
        gray = "#c8c8c8" if dark else "#606060"
        self.titleLabel.setStyleSheet(
            f"color: {title_color}; background: transparent; font-weight: 600;"
        )
        self.infoLabel.setStyleSheet(f"color: {gray}; background: transparent;")
        for label in (self.titleLabel, self.infoLabel):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setStyleSheet(_row_qss(False, True, False))
        self.setMinimumWidth(1)

    def enterEvent(self, e):  # noqa: N802
        self.setStyleSheet(_row_qss(False, True, True))
        self.hovered.emit(self.course)
        super().enterEvent(e)

    def leaveEvent(self, e):  # noqa: N802
        self.setStyleSheet(_row_qss(False, True, False))
        self.hoverLeft.emit()
        super().leaveEvent(e)


class _DragHandle(BodyLabel):
    """占位行拖拽手柄：按下拖动到课表格子。"""

    def __init__(self, placeholder_id, parent=None):
        super().__init__(parent)
        self.setText("⋮⋮")
        self.placeholder_id = int(placeholder_id)
        self._press_pos = None
        self.setFixedWidth(18)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("拖拽到课表格子放置占位")
        self.setTextColor("#606060", "#c8c8c8")

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            self._press_pos = e.pos()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):  # noqa: N802
        if (
                self._press_pos is not None
                and e.buttons() & Qt.MouseButton.LeftButton
                and (e.pos() - self._press_pos).manhattanLength()
                >= QApplication.startDragDistance()
        ):
            self._press_pos = None
            drag = QDrag(self)
            mime = QMimeData()
            mime.setData(
                PLACEHOLDER_MIME, str(self.placeholder_id).encode("utf-8")
            )
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.MoveAction)
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._press_pos = None
        super().mouseReleaseEvent(e)


class PlaceholderRow(QFrame):
    """自定义占位编辑行：名称 / 星期 / 节次块 / 学分 / 拖拽 / 删除。"""

    changed = Signal(int, str, object)
    deleteRequested = Signal(int)

    def __init__(self, placeholder: dict, parent=None):
        super().__init__(parent)
        self.pid = int(placeholder.get("id", 0))
        self.setObjectName("listRow")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        self.dragHandle = _DragHandle(self.pid, self)
        self.nameEdit = LineEdit(self)
        self.nameEdit.setPlaceholderText("占位名称")
        self.nameEdit.setText(str(placeholder.get("name") or ""))
        self.deleteButton = TransparentToolButton(FIF.DELETE, self)
        self.deleteButton.setFixedSize(22, 22)
        self.deleteButton.setToolTip("删除占位")
        top.addWidget(self.dragHandle, 0)
        top.addWidget(self.nameEdit, 1)
        top.addWidget(self.deleteButton, 0)
        layout.addLayout(top)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(4)
        self.dayCombo = ComboBox(self)
        self.dayCombo.addItems(["未排"] + list(models.WEEKDAY_NAMES))
        day = int(placeholder.get("day", 0) or 0)
        self.dayCombo.setCurrentIndex(day if 0 <= day <= 7 else 0)
        self.dayCombo.setFixedWidth(72)
        self.blockCombo = ComboBox(self)
        self.blockCombo.addItems(list(timetable.BLOCK_LABELS))
        block = str(placeholder.get("block") or timetable.BLOCK_LABELS[0])
        block_index = next(
            (i for i, label in enumerate(timetable.BLOCK_LABELS) if label == block),
            0,
        )
        self.blockCombo.setCurrentIndex(block_index)
        self.blockCombo.setFixedWidth(66)
        self.creditLabel = BodyLabel("学分", self)
        self.creditLabel.setTextColor("#606060", "#d2d2d2")
        self.creditEdit = LineEdit(self)
        self.creditEdit.setFixedWidth(44)
        credit = placeholder.get("credit", 2)
        self.creditEdit.setText(timetable.format_credits(timetable.parse_credit(credit)))
        self.creditEdit.setToolTip("占位学分")
        bottom.addWidget(self.dayCombo)
        bottom.addWidget(self.blockCombo)
        bottom.addWidget(self.creditLabel)
        bottom.addWidget(self.creditEdit)
        layout.addLayout(bottom)

        self.nameEdit.textChanged.connect(
            lambda text: self.changed.emit(self.pid, "name", text)
        )
        self.creditEdit.textChanged.connect(
            lambda text: self.changed.emit(self.pid, "credit", text)
        )
        self.dayCombo.currentIndexChanged.connect(
            lambda index: self.changed.emit(self.pid, "day", int(index))
        )
        self.blockCombo.currentIndexChanged.connect(
            lambda index: self.changed.emit(
                self.pid,
                "block",
                timetable.BLOCK_LABELS[int(index)]
                if 0 <= int(index) < len(timetable.BLOCK_LABELS)
                else timetable.BLOCK_LABELS[0],
            )
        )
        self.deleteButton.clicked.connect(lambda: self.deleteRequested.emit(self.pid))
        self.setStyleSheet(_row_qss(False, False, False))
        self.setMinimumWidth(1)


class TimetablePage(QWidget):
    """可视化课表安排页。"""

    _info_parent_flag = True

    #: 计划课程发生变化（增删/替换）：装配层据此刷新选课/收藏页的「加入/移出课表」按钮
    plannedChanged = Signal()
    #: 请求刷新服务器课程层：True=强制刷新（工具栏按钮），False=页签进入按需刷新
    refreshRequested = Signal(bool)
    #: 请求从「我的课程」「我的报名」拉取并导入全部课程
    importRequested = Signal()

    def __init__(self, parent=None, client=None, setting=None, program=None):
        super().__init__(parent)
        self.client = client if client is not None else XkClient()
        self._setting = setting
        self._program = program
        self._main_page = None
        self._server_courses = {"course": [], "enroll": []}
        self._server_errors = {"course": "", "enroll": ""}
        self._server_loading = {"course": False, "enroll": False}
        self._state = timetable.default_state()
        self._favorites = []
        self._events = []
        self._conflict_keys = set()
        self._metrics = timetable.TimetableMetrics()
        self._selected_cell = None
        self._preview_course = None
        self.candidateRows = []
        self.plannedRows = []
        self.placeholderRows = []
        self.inspectorCandidateRows = []
        self.inspectorPlaceholderButtons = []
        self.inspectorNewButton = None
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(180)
        self._save_timer.timeout.connect(self._persist_state)
        self._build_ui()
        self._connect_signals()
        self.load_account_data()

    # ------------------------------------------------------------------
    # 宿主兜底
    # ------------------------------------------------------------------

    @property
    def program(self):
        if self._program is not None:
            return self._program
        return _host_program()

    @property
    def setting(self):
        if self._setting is not None:
            return self._setting
        return _host_setting()

    def set_main_page(self, page):
        self._main_page = page

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------

    def _build_ui(self):
        root = QVBoxLayout(self)
        apply_page_margins(root, bottom=0, side=0)

        toolRow = apply_tool_row(QHBoxLayout(), side=MARGIN)
        self.titleLabel = StrongBodyLabel("课表", self)
        self.weekCombo = ComboBox(self)
        self.weekCombo.addItems(["全部周次"] + [f"第{w}周" for w in range(1, timetable.MAX_WEEK + 1)])
        self.weekCombo.setFixedWidth(108)
        self.weekCombo.setToolTip("周次筛选：只显示该周有课的事件")
        self.compactCheck = CheckBox("紧凑", self)
        self.compactCheck.setToolTip("紧凑布局：隐藏教室并压缩行高")
        self.hideConflictCheck = CheckBox("隐藏冲突候选", self)
        self.hideConflictCheck.setToolTip("在左侧候选课程中隐藏与当前课表冲突的课程")
        self.showEnrollCheck = CheckBox("显示报名中", self)
        self.showEnrollCheck.setToolTip("显示/计入「我的报名」中的课程")
        self.importButton = PushButton(FIF.DOWNLOAD, "导入课表", self)
        self.importButton.setToolTip(
            "从「我的课程」「我的报名」列表拉取并导入全部课程到课表"
        )
        self.copyButton = PushButton(FIF.COPY, "复制摘要", self)
        self.copyButton.setToolTip("把当前课表安排复制为文本摘要")
        self.refreshButton = ToolButton(FIF.SYNC, self)
        self.refreshButton.setToolTip("刷新课表：重新拉取我的课程与我的报名")
        toolRow.addWidget(self.titleLabel)
        toolRow.addWidget(self.weekCombo)
        toolRow.addWidget(self.compactCheck)
        toolRow.addWidget(self.hideConflictCheck)
        toolRow.addWidget(self.showEnrollCheck)
        toolRow.addStretch(1)
        toolRow.addWidget(self.importButton)
        toolRow.addWidget(self.copyButton)
        toolRow.addWidget(self.refreshButton)
        root.addLayout(toolRow)

        metricsRow = QHBoxLayout()
        metricsRow.setContentsMargins(MARGIN, 0, MARGIN, 0)
        metricsRow.setSpacing(18)
        self.creditsLabel = BodyLabel("总学分：0", self)
        self.conflictLabel = BodyLabel("无冲突", self)
        self.freeCountLabel = BodyLabel("空半天：0 个", self)
        self.earlyLabel = BodyLabel("早八：0 天", self)
        metricsRow.addWidget(self.creditsLabel)
        metricsRow.addWidget(self.conflictLabel)
        metricsRow.addWidget(self.freeCountLabel)
        metricsRow.addWidget(self.earlyLabel)
        metricsRow.addStretch(1)
        root.addLayout(metricsRow)

        statusRow = QHBoxLayout()
        statusRow.setContentsMargins(MARGIN, 0, MARGIN, 0)
        statusRow.setSpacing(0)
        self.statusLabel = BodyLabel("", self)
        self.statusLabel.setWordWrap(True)
        self.statusLabel.setTextColor("#c42b1c", "#ff99a4")
        self.statusLabel.hide()
        statusRow.addWidget(self.statusLabel, 1)
        root.addLayout(statusRow)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setChildrenCollapsible(False)
        root.addWidget(self.splitter, 1)

        # ---------------- 左栏 ----------------
        self.leftScroll = SmoothScrollArea(self.splitter)
        self.leftScroll.setWidgetResizable(True)
        self.leftScroll.setFrameShape(QFrame.NoFrame)
        self.leftPanel = QWidget(self.leftScroll)
        self.leftScroll.setWidget(self.leftPanel)
        self.leftScroll.enableTransparentBackground()
        self.leftPanel.setStyleSheet("QWidget {background-color: rgba(0,0,0,0); border: none}")
        leftLayout = QVBoxLayout(self.leftPanel)
        leftLayout.setContentsMargins(MARGIN, 4, MARGIN, 0)
        leftLayout.setSpacing(SPACING)

        candHeader = QHBoxLayout()
        candHeader.setContentsMargins(0, 0, 0, 0)
        candHeader.addWidget(StrongBodyLabel("候选课程", self.leftPanel))
        candHeader.addStretch(1)
        self.candidateCountLabel = BodyLabel("", self.leftPanel)
        self.candidateCountLabel.setTextColor("#606060", "#d2d2d2")
        candHeader.addWidget(self.candidateCountLabel)
        leftLayout.addLayout(candHeader)
        self.searchEdit = LineEdit(self.leftPanel)
        self.searchEdit.setPlaceholderText("搜索课程名 / 教师 / 时间地点")
        self.searchEdit.setClearButtonEnabled(True)
        leftLayout.addWidget(self.searchEdit)
        self.candidateContainer = QWidget(self.leftPanel)
        self.candidateLayout = QVBoxLayout(self.candidateContainer)
        self.candidateLayout.setContentsMargins(0, 0, 0, 0)
        self.candidateLayout.setSpacing(6)
        leftLayout.addWidget(self.candidateContainer)
        self.candidateEmptyLabel = BodyLabel("", self.leftPanel)
        self.candidateEmptyLabel.setWordWrap(True)
        self.candidateEmptyLabel.setTextColor("#606060", "#d2d2d2")
        leftLayout.addWidget(self.candidateEmptyLabel)

        plannedHeader = QHBoxLayout()
        plannedHeader.setContentsMargins(0, 0, 0, 0)
        plannedHeader.addWidget(StrongBodyLabel("我的课表计划", self.leftPanel))
        plannedHeader.addStretch(1)
        leftLayout.addLayout(plannedHeader)
        self.plannedContainer = QWidget(self.leftPanel)
        self.plannedLayout = QVBoxLayout(self.plannedContainer)
        self.plannedLayout.setContentsMargins(0, 0, 0, 0)
        self.plannedLayout.setSpacing(6)
        leftLayout.addWidget(self.plannedContainer)
        self.plannedEmptyLabel = BodyLabel(
            "暂无计划课程：可在课程卡片或上方候选中点击「加入课表」", self.leftPanel
        )
        self.plannedEmptyLabel.setWordWrap(True)
        self.plannedEmptyLabel.setTextColor("#606060", "#d2d2d2")
        leftLayout.addWidget(self.plannedEmptyLabel)

        phHeader = QHBoxLayout()
        phHeader.setContentsMargins(0, 0, 0, 0)
        phHeader.addWidget(StrongBodyLabel("自定义占位", self.leftPanel))
        phHeader.addStretch(1)
        self.addPlaceholderButton = PushButton(FIF.ADD, "新增占位", self.leftPanel)
        phHeader.addWidget(self.addPlaceholderButton)
        leftLayout.addLayout(phHeader)
        self.placeholderContainer = QWidget(self.leftPanel)
        self.placeholderLayout = QVBoxLayout(self.placeholderContainer)
        self.placeholderLayout.setContentsMargins(0, 0, 0, 0)
        self.placeholderLayout.setSpacing(6)
        leftLayout.addWidget(self.placeholderContainer)
        self.placeholderEmptyLabel = BodyLabel(
            "暂无占位，可新增占位并拖拽到课表格子", self.leftPanel
        )
        self.placeholderEmptyLabel.setWordWrap(True)
        self.placeholderEmptyLabel.setTextColor("#606060", "#d2d2d2")
        leftLayout.addWidget(self.placeholderEmptyLabel)

        leftLayout.addWidget(StrongBodyLabel("无固定时间课程", self.leftPanel))
        self.unplacedContainer = QWidget(self.leftPanel)
        self.unplacedLayout = QVBoxLayout(self.unplacedContainer)
        self.unplacedLayout.setContentsMargins(0, 0, 0, 0)
        self.unplacedLayout.setSpacing(4)
        leftLayout.addWidget(self.unplacedContainer)
        leftLayout.addStretch(1)

        # ---------------- 右栏 ----------------
        self.rightScroll = SmoothScrollArea(self.splitter)
        self.rightScroll.setWidgetResizable(True)
        self.rightScroll.setFrameShape(QFrame.NoFrame)
        self.rightPanel = QWidget(self.rightScroll)
        self.rightScroll.setWidget(self.rightPanel)
        self.rightScroll.enableTransparentBackground()
        self.rightPanel.setStyleSheet("QWidget {background-color: rgba(0,0,0,0); border: none}")
        rightLayout = QVBoxLayout(self.rightPanel)
        rightLayout.setContentsMargins(MARGIN, 4, MARGIN, 0)
        rightLayout.setSpacing(SPACING)

        self.board = TimetableBoard(self.rightPanel)
        rightLayout.addWidget(self.board)

        self.inspectorGroup = QWidget(self.rightPanel)
        inspectorLayout = QVBoxLayout(self.inspectorGroup)
        inspectorLayout.setContentsMargins(0, 0, 0, 0)
        inspectorLayout.setSpacing(6)
        inspectorHeader = QHBoxLayout()
        inspectorHeader.setContentsMargins(0, 0, 0, 0)
        self.inspectorTitle = StrongBodyLabel("", self.inspectorGroup)
        self.inspectorCloseButton = ToolButton(FIF.CLOSE, self.inspectorGroup)
        self.inspectorCloseButton.setToolTip("关闭时段候选")
        inspectorHeader.addWidget(self.inspectorTitle, 1)
        inspectorHeader.addWidget(self.inspectorCloseButton, 0)
        inspectorLayout.addLayout(inspectorHeader)
        self.inspectorContainer = QWidget(self.inspectorGroup)
        self.inspectorListLayout = QVBoxLayout(self.inspectorContainer)
        self.inspectorListLayout.setContentsMargins(0, 0, 0, 0)
        self.inspectorListLayout.setSpacing(6)
        inspectorLayout.addWidget(self.inspectorContainer)
        self.inspectorEmptyLabel = BodyLabel("", self.inspectorGroup)
        self.inspectorEmptyLabel.setWordWrap(True)
        self.inspectorEmptyLabel.setTextColor("#606060", "#d2d2d2")
        self.inspectorEmptyLabel.hide()
        inspectorLayout.addWidget(self.inspectorEmptyLabel)
        self.inspectorQuickContainer = QWidget(self.inspectorGroup)
        self.inspectorQuickLayout = QVBoxLayout(self.inspectorQuickContainer)
        self.inspectorQuickLayout.setContentsMargins(0, 0, 0, 0)
        self.inspectorQuickLayout.setSpacing(4)
        inspectorLayout.addWidget(self.inspectorQuickContainer)
        self.inspectorGroup.hide()
        rightLayout.addWidget(self.inspectorGroup)

        self.freeSummaryLabel = BodyLabel("", self.rightPanel)
        self.freeSummaryLabel.setWordWrap(True)
        self.freeSummaryLabel.setTextColor("#606060", "#d2d2d2")
        rightLayout.addWidget(self.freeSummaryLabel)
        rightLayout.addStretch(1)

        self.splitter.addWidget(self.leftScroll)
        self.splitter.addWidget(self.rightScroll)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([320, 760])

    def _connect_signals(self):
        self.weekCombo.currentIndexChanged.connect(self._on_week_changed)
        self.compactCheck.toggled.connect(self._on_compact_toggled)
        self.hideConflictCheck.toggled.connect(self._on_hide_conflicts_toggled)
        self.showEnrollCheck.toggled.connect(self._on_show_enroll_toggled)
        self.searchEdit.textChanged.connect(self._on_search_changed)
        self.addPlaceholderButton.clicked.connect(self._on_add_placeholder_clicked)
        self.importButton.clicked.connect(self._on_import_clicked)
        self.copyButton.clicked.connect(self._on_copy_clicked)
        self.refreshButton.clicked.connect(lambda: self.refreshRequested.emit(True))
        self.board.cellClicked.connect(self._on_cell_clicked)
        self.board.placeholderDropped.connect(self._on_placeholder_dropped)
        self.board.removeRequested.connect(self._on_event_remove_requested)
        self.inspectorCloseButton.clicked.connect(self._close_inspector)

    # ------------------------------------------------------------------
    # 外部数据接入
    # ------------------------------------------------------------------

    def _load_favorites(self):
        setting = self.setting
        if setting is None:
            return []
        result = []
        for record in state.list_favorites(setting):
            course = timetable.course_from_dict(record)
            if course is not None and course.teaching_class_id:
                result.append(course)
        return result

    def refresh_favorites(self):
        """重新读取本地收藏并刷新页面（收藏变化后由装配层调用）。"""
        self._favorites = self._load_favorites()
        self._rebuild_all()

    def load_account_data(self):
        """账号登录/切换：加载该账号的课表安排、收藏并清空服务器课程层。"""
        self._save_timer.stop()
        self._state = (
            state.load_timetable(self.setting)
            if self.setting is not None else timetable.default_state()
        )
        self._favorites = self._load_favorites()
        self._server_courses = {"course": [], "enroll": []}
        self._server_errors = {"course": "", "enroll": ""}
        self._server_loading = {"course": False, "enroll": False}
        self._selected_cell = None
        self._preview_course = None
        self._sync_toolbar_from_state()
        self._rebuild_all()

    def reset_for_logout(self):
        """退出登录：清空服务器层与页面显示（账号桶数据保留）。"""
        self._save_timer.stop()
        self._state = timetable.default_state()
        self._favorites = []
        self._server_courses = {"course": [], "enroll": []}
        self._server_errors = {"course": "", "enroll": ""}
        self._server_loading = {"course": False, "enroll": False}
        self._selected_cell = None
        self._preview_course = None
        self._sync_toolbar_from_state()
        self._rebuild_all()

    def clear_server_layers(self):
        """只清空服务器课程层（保留本地计划/占位显示）。"""
        self._server_courses = {"course": [], "enroll": []}
        self._server_errors = {"course": "", "enroll": ""}
        self._server_loading = {"course": False, "enroll": False}
        self._rebuild_all()

    def set_server_loading(self, other, loading):
        key = "course" if str(other) == "99" else "enroll"
        self._server_loading[key] = bool(loading)
        if loading:
            self._server_errors[key] = ""
        self._update_status()

    def set_server_courses(self, other, courses):
        key = "course" if str(other) == "99" else "enroll"
        self._server_courses[key] = list(courses or [])
        self._server_errors[key] = ""
        self._server_loading[key] = False
        self._rebuild_all()

    def set_server_error(self, other, msg):
        key = "course" if str(other) == "99" else "enroll"
        self._server_loading[key] = False
        self._server_errors[key] = str(msg or "")
        self._update_status()

    def import_server_courses(self, other, courses):
        """把「我的课程」(99) / 「我的报名」(01) 列表的全部课程导入课表。

        导入会替换该只读层的快照（按 teaching_class_id 去重），清除对应错误
        提示；导入「我的报名」时若之前关闭了「显示报名中」会自动重新开启，
        确保导入的课程在网格中可见。返回实际导入的课程数。
        """
        key = "course" if str(other) == "99" else "enroll"
        deduped = []
        seen = set()
        for item in courses or []:
            course = timetable.course_from_dict(item)
            if course is None or not course.teaching_class_id:
                continue
            if course.teaching_class_id in seen:
                continue
            seen.add(course.teaching_class_id)
            deduped.append(course)
        self._server_courses[key] = deduped
        self._server_errors[key] = ""
        self._server_loading[key] = False
        if key == "enroll" and not self._state["view"].get("show_enroll", True):
            self._state["view"]["show_enroll"] = True
            self._persist_state()
            self._sync_toolbar_from_state()
        self._rebuild_all()
        return len(deduped)

    def on_shown(self):
        """页签切到本页：刷新收藏并请求按需刷新服务器课程层。"""
        self.refresh_favorites()
        self.refreshRequested.emit(False)

    # ------------------------------------------------------------------
    # 视图状态
    # ------------------------------------------------------------------

    def _sync_toolbar_from_state(self):
        view = self._state["view"]
        week = view.get("week", "all")
        week_index = 0 if week == "all" else int(week)
        for widget, value in (
                (self.weekCombo, week_index),
                (self.compactCheck, bool(view.get("compact"))),
                (self.hideConflictCheck, bool(view.get("hide_conflicts"))),
                (self.showEnrollCheck, bool(view.get("show_enroll", True))),
        ):
            widget.blockSignals(True)
            if isinstance(widget, ComboBox):
                widget.setCurrentIndex(max(0, min(week_index, widget.count() - 1)))
            else:
                widget.setChecked(value)
            widget.blockSignals(False)

    def _on_week_changed(self, index):
        week = "all" if index <= 0 else min(int(index), timetable.MAX_WEEK)
        self._state["view"]["week"] = week
        self._persist_state()
        self._rebuild_all()

    def _on_compact_toggled(self, checked):
        self._state["view"]["compact"] = bool(checked)
        self._persist_state()
        self._refresh_board_only()

    def _on_hide_conflicts_toggled(self, checked):
        self._state["view"]["hide_conflicts"] = bool(checked)
        self._persist_state()
        self._preview_course = None
        self._refresh_board_only()
        self._rebuild_candidates()

    def _on_show_enroll_toggled(self, checked):
        self._state["view"]["show_enroll"] = bool(checked)
        self._persist_state()
        self._rebuild_all()

    def _on_search_changed(self, _text=""):
        self._preview_course = None
        self._refresh_board_only()
        self._rebuild_candidates()

    def _persist_state(self):
        if self._setting is not None:
            self._state = state.save_timetable(self._setting, self._state)

    def flush_pending_save(self):
        """立即落盘尚未写入的占位防抖修改。"""
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._persist_state()

    # ------------------------------------------------------------------
    # 计算与刷新
    # ------------------------------------------------------------------

    def _planned_courses(self):
        result = []
        for record in self._state.get("planned") or []:
            course = timetable.course_from_dict(record)
            if course is not None and course.teaching_class_id:
                result.append(course)
        return result

    def planned_ids(self):
        return {c.teaching_class_id for c in self._planned_courses()}

    def _enroll_events_courses(self):
        return (
            self._server_courses["enroll"]
            if self._state["view"].get("show_enroll", True) else []
        )

    def _recalculate(self):
        planned = self._planned_courses()
        show_enroll = bool(self._state["view"].get("show_enroll", True))
        enroll = self._enroll_events_courses()
        self._events = timetable.build_events(
            my_courses=self._server_courses["course"],
            my_enroll=enroll,
            planned=planned,
            placeholders=self._state.get("placeholders") or [],
        )
        self._conflict_keys = timetable.conflicting_keys(self._events)
        self._metrics = timetable.compute_metrics(
            my_courses=self._server_courses["course"],
            my_enroll=enroll,
            planned=planned,
            placeholders=self._state.get("placeholders") or [],
            events=self._events,
            week=self._state["view"].get("week", "all"),
            show_enroll=show_enroll,
        )

    def _ghost_events(self):
        if self._preview_course is None:
            return []
        conflict = timetable.course_conflicts(self._preview_course, self._events)
        return timetable.preview_events(self._preview_course, conflict)

    def _refresh_board_only(self):
        view = self._state["view"]
        self.board.set_data(
            self._events,
            conflict_keys=self._conflict_keys,
            week=view.get("week", "all"),
            compact=bool(view.get("compact")),
            ghost_events=self._ghost_events(),
            selected_cell=self._selected_cell,
        )

    def _update_metrics_ui(self):
        metrics = self._metrics
        self.creditsLabel.setText(f"总学分：{timetable.format_credits(metrics.credits)}")
        if metrics.conflict_count:
            self.conflictLabel.setText(f"冲突 {metrics.conflict_count} 处")
            self.conflictLabel.setTextColor("#c42b1c", "#ff99a4")
        else:
            self.conflictLabel.setText("无冲突")
            self.conflictLabel.setTextColor("#107c10", "#6ccb5f")
        self.freeCountLabel.setText(f"空半天：{len(metrics.free_half_days)} 个")
        self.earlyLabel.setText(f"早八：{len(metrics.early_days)} 天")
        self.freeSummaryLabel.setText(timetable.free_summary(metrics))

    def _recalculate_and_refresh(self):
        self._recalculate()
        self._update_metrics_ui()
        self._refresh_board_only()

    def _rebuild_all(self):
        self._preview_course = None
        self._recalculate()
        self._update_metrics_ui()
        self._refresh_board_only()
        self._rebuild_candidates()
        self._rebuild_planned()
        self._rebuild_placeholders()
        self._rebuild_unplaced()
        self._rebuild_inspector()
        self._update_status()

    def _update_status(self):
        messages = []
        has_error = False
        for key, label in (("course", "我的课程"), ("enroll", "我的报名")):
            if self._server_loading[key]:
                messages.append(f"正在同步{label}…")
            if self._server_errors[key]:
                messages.append(self._server_errors[key])
                has_error = True
        if not messages:
            self.statusLabel.setText("")
            self.statusLabel.hide()
            return
        self.statusLabel.setText(" · ".join(messages))
        self.statusLabel.setTextColor(
            "#c42b1c" if has_error else "#606060",
            "#ff99a4" if has_error else "#d2d2d2",
        )
        self.statusLabel.show()

    # ------------------------------------------------------------------
    # 左栏渲染
    # ------------------------------------------------------------------

    def _candidate_entries(self):
        query = self.searchEdit.text().strip().lower()
        planned_ids = self.planned_ids()
        hide_conflicts = bool(self._state["view"].get("hide_conflicts"))
        entries = []
        for course in self._favorites:
            if query:
                haystack = " ".join((
                    course.course_name, course.teacher_name,
                    course.teaching_place, course.course_number,
                )).lower()
                if query not in haystack:
                    continue
            conflict = timetable.course_conflicts(course, self._events)
            if hide_conflicts and conflict:
                continue
            planned = course.teaching_class_id in planned_ids
            titles = timetable.conflicting_event_titles(course, self._events) if conflict else []
            ratio = timetable.capacity_ratio(course)
            ratio_value = ratio if ratio is not None else float("inf")
            key = (
                0 if planned else 1,
                1 if conflict else 0,
                ratio_value,
                course.course_name or "",
            )
            entries.append((key, course, conflict, planned, titles))
        entries.sort(key=lambda item: item[0])
        return [(course, conflict, planned, titles)
                for _key, course, conflict, planned, titles in entries]

    def _rebuild_candidates(self):
        _clear_layout(self.candidateLayout)
        self.candidateRows = []
        entries = self._candidate_entries()
        for course, conflict, planned, titles in entries:
            row = CandidateRow(course, conflict, planned, titles, self.candidateContainer)
            row.clicked.connect(self._on_candidate_clicked)
            row.hovered.connect(self._on_row_hovered)
            row.hoverLeft.connect(self._clear_preview)
            self.candidateLayout.addWidget(row)
            self.candidateRows.append(row)
        total = len(self._favorites)
        self.candidateCountLabel.setText(f"{len(entries)} 门" if total else "")
        if not total:
            self.candidateEmptyLabel.setText(
                "暂无收藏候选课程：可在选课页收藏课程，或在课程卡片点击「加入课表」"
            )
        elif not entries:
            self.candidateEmptyLabel.setText("没有符合筛选条件的候选课程")
        self.candidateEmptyLabel.setVisible(not entries)

    def _rebuild_planned(self):
        _clear_layout(self.plannedLayout)
        self.plannedRows = []
        courses = self._planned_courses()
        for course in courses:
            row = PlannedRow(course, self.plannedContainer)
            row.removed.connect(self._on_planned_removed)
            row.hovered.connect(self._on_row_hovered)
            row.hoverLeft.connect(self._clear_preview)
            self.plannedLayout.addWidget(row)
            self.plannedRows.append(row)
        self.plannedEmptyLabel.setVisible(not courses)

    def _rebuild_placeholders(self):
        _clear_layout(self.placeholderLayout)
        self.placeholderRows = []
        placeholders = self._state.get("placeholders") or []
        for placeholder in placeholders:
            row = PlaceholderRow(placeholder, self.placeholderContainer)
            row.changed.connect(self._on_placeholder_changed)
            row.deleteRequested.connect(self.remove_placeholder)
            self.placeholderLayout.addWidget(row)
            self.placeholderRows.append(row)
        self.placeholderEmptyLabel.setVisible(not placeholders)

    def _rebuild_unplaced(self):
        _clear_layout(self.unplacedLayout)
        show_enroll = bool(self._state["view"].get("show_enroll", True))
        unplaced = timetable.unplaced_courses(
            my_courses=self._server_courses["course"],
            my_enroll=self._enroll_events_courses() if show_enroll else [],
            planned=self._planned_courses(),
        )
        if not unplaced:
            label = BodyLabel("暂无", self.unplacedContainer)
            label.setTextColor("#606060", "#d2d2d2")
            self.unplacedLayout.addWidget(label)
            return
        for layer, course in unplaced:
            layer_name = _LAYER_NAMES.get(layer, "课程")
            credit = timetable.format_credits(timetable.parse_credit(course.credit))
            label = BodyLabel(
                f"{course.course_name or course.course_number}（{layer_name} · {credit} 学分）",
                self.unplacedContainer,
            )
            label.setWordWrap(True)
            self.unplacedLayout.addWidget(label)

    # ------------------------------------------------------------------
    # 时段候选面板
    # ------------------------------------------------------------------

    def _rebuild_inspector(self):
        _clear_layout(self.inspectorListLayout)
        _clear_layout(self.inspectorQuickLayout)
        self.inspectorCandidateRows = []
        self.inspectorPlaceholderButtons = []
        self.inspectorNewButton = None
        if self._selected_cell is None:
            self.inspectorGroup.hide()
            return
        day, block_index = self._selected_cell
        if block_index < 0 or block_index >= len(timetable.BLOCKS):
            self._selected_cell = None
            self.inspectorGroup.hide()
            return
        low, high = timetable.BLOCKS[block_index]
        week = self._state["view"].get("week", "all")
        title = f"{models.WEEKDAY_NAMES[day - 1]} {low}-{high}节"
        if week != "all":
            title += f" · 第{week}周"
        self.inspectorTitle.setText(f"{title} 可选课程")
        self.inspectorGroup.show()

        candidates = timetable.candidates_for_slot(
            self._favorites,
            self._planned_courses(),
            day, low, high, week,
        )
        planned_ids = self.planned_ids()
        entries = []
        for course in candidates:
            conflict = timetable.course_conflicts(course, self._events)
            planned = course.teaching_class_id in planned_ids
            titles = timetable.conflicting_event_titles(course, self._events) if conflict else []
            ratio = timetable.capacity_ratio(course)
            key = (
                0 if planned else 1,
                1 if conflict else 0,
                ratio if ratio is not None else float("inf"),
                course.course_name or "",
            )
            entries.append((key, course, conflict, planned, titles))
        entries.sort(key=lambda item: item[0])
        for _key, course, conflict, planned, titles in entries:
            row = CandidateRow(course, conflict, planned, titles, self.inspectorContainer)
            row.clicked.connect(self._on_candidate_clicked)
            row.hovered.connect(self._on_row_hovered)
            row.hoverLeft.connect(self._clear_preview)
            self.inspectorListLayout.addWidget(row)
            self.inspectorCandidateRows.append(row)
        if not entries:
            self.inspectorEmptyLabel.setText(
                "该时段暂无收藏候选课程，可在下方放置占位或新建占位"
            )
            self.inspectorEmptyLabel.show()
        else:
            self.inspectorEmptyLabel.setText("")
            self.inspectorEmptyLabel.hide()

        block_label = timetable.BLOCK_LABELS[block_index]
        for placeholder in self._state.get("placeholders") or []:
            if int(placeholder.get("day", 0) or 0) != 0:
                continue
            pid = int(placeholder.get("id", 0))
            name = str(placeholder.get("name") or f"占位 {pid}")
            button = PushButton(f"放入占位：{name}", self.inspectorQuickContainer)
            button.clicked.connect(
                lambda _checked=False, pid=pid, d=day, b=block_label:
                self.move_placeholder(pid, d, b)
            )
            self.inspectorQuickLayout.addWidget(button)
            self.inspectorPlaceholderButtons.append(button)
        new_button = PushButton(FIF.ADD, "新建占位并放入此格", self.inspectorQuickContainer)
        new_button.clicked.connect(
            lambda _checked=False, d=day, b=block_label:
            self._add_placeholder_at(d, b)
        )
        self.inspectorQuickLayout.addWidget(new_button)
        self.inspectorNewButton = new_button

    # ------------------------------------------------------------------
    # 计划课程操作
    # ------------------------------------------------------------------

    def toggle_plan_course(self, course):
        """加入/移出课表计划；同课程号已有其他教学班时替换。

        返回 ``{"action": "added"|"removed"|"replaced"|"noop", "name": ...,
        "replaced_name": ...}``。
        """
        course = timetable.course_from_dict(course)
        if course is None or not course.teaching_class_id:
            return {"action": "noop", "name": "", "replaced_name": ""}
        self.flush_pending_save()
        name = course.course_name or course.course_number or course.teaching_class_id
        planned = self._state.setdefault("planned", [])
        tid = course.teaching_class_id
        if any(str(item.get("teaching_class_id")) == tid for item in planned):
            self._state["planned"] = [
                item for item in planned
                if str(item.get("teaching_class_id")) != tid
            ]
            self._persist_state()
            self._rebuild_all()
            self.plannedChanged.emit()
            return {"action": "removed", "name": name, "replaced_name": ""}

        replaced_name = ""
        if course.course_number:
            kept = []
            for item in planned:
                if (
                        str(item.get("course_number") or "") == course.course_number
                        and str(item.get("teaching_class_id")) != tid
                ):
                    replaced_name = str(item.get("course_name") or item.get("teaching_class_id") or "")
                    continue
                kept.append(item)
            planned = kept
        planned.append(timetable.course_to_dict(course))
        self._state["planned"] = planned
        self._persist_state()
        self._rebuild_all()
        self.plannedChanged.emit()
        return {
            "action": "replaced" if replaced_name else "added",
            "name": name,
            "replaced_name": replaced_name,
        }

    def remove_planned_course(self, teaching_class_id) -> bool:
        self.flush_pending_save()
        planned = self._state.get("planned") or []
        kept = [
            item for item in planned
            if str(item.get("teaching_class_id")) != str(teaching_class_id)
        ]
        if len(kept) == len(planned):
            return False
        self._state["planned"] = kept
        self._persist_state()
        self._rebuild_all()
        self.plannedChanged.emit()
        return True

    def notify_plan_result(self, result):
        action = result.get("action")
        name = result.get("name") or "课程"
        parent = info_parent(self)
        if action == "added":
            InfoBar.success(
                title="已加入课表",
                content=f"「{name}」已加入课表计划",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=3000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=parent,
            )
        elif action == "replaced":
            replaced = result.get("replaced_name") or "同课程号原教学班"
            InfoBar.info(
                title="已替换课表计划",
                content=f"「{name}」已加入课表，替换了「{replaced}」",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=3500,
                position=InfoBarPosition.TOP_RIGHT,
                parent=parent,
            )
        elif action == "removed":
            InfoBar.info(
                title="已移出课表",
                content=f"「{name}」已移出课表计划",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=2500,
                position=InfoBarPosition.TOP_RIGHT,
                parent=parent,
            )

    def _on_candidate_clicked(self, course):
        result = self.toggle_plan_course(course)
        self.notify_plan_result(result)

    def _on_planned_removed(self, course):
        if course is not None:
            self.remove_planned_course(course.teaching_class_id)

    # ------------------------------------------------------------------
    # 占位操作
    # ------------------------------------------------------------------

    def add_placeholder(self, name=None, day=0, block=None, credit=2.0):
        """新增占位并保存，返回新占位记录。"""
        self.flush_pending_save()
        placeholders = self._state.setdefault("placeholders", [])
        existing = {int(p.get("id", 0)) for p in placeholders if isinstance(p, dict)}
        pid = max(int(self._state.get("next_placeholder_id") or 1), 1)
        while pid in existing:
            pid += 1
        parsed_block = timetable.parse_block_label(block)
        if parsed_block is not None:
            block_label = timetable.block_label_for(*parsed_block)
        else:
            block_label = timetable.BLOCK_LABELS[0]
        day_value = int(day) if 0 <= int(day) <= 7 else 0
        record = {
            "id": pid,
            "name": str(name).strip() if name else f"占位 {pid}",
            "day": day_value,
            "block": block_label,
            "credit": timetable.parse_credit(credit if credit is not None else 2.0),
        }
        placeholders.append(record)
        self._state["next_placeholder_id"] = pid + 1
        self._persist_state()
        self._rebuild_all()
        return record

    def remove_placeholder(self, placeholder_id):
        self.flush_pending_save()
        pid = int(placeholder_id)
        placeholders = self._state.get("placeholders") or []
        kept = [p for p in placeholders if int(p.get("id", 0)) != pid]
        if len(kept) == len(placeholders):
            return False
        self._state["placeholders"] = kept
        self._persist_state()
        self._rebuild_all()
        return True

    def move_placeholder(self, placeholder_id, day, block):
        self.flush_pending_save()
        pid = int(placeholder_id)
        day_value = int(day)
        if day_value < 0 or day_value > 7:
            return False
        parsed = timetable.parse_block_label(block)
        if parsed is None:
            return False
        block_label = timetable.block_label_for(*parsed)
        for placeholder in self._state.get("placeholders") or []:
            if int(placeholder.get("id", 0)) == pid:
                placeholder["day"] = day_value
                placeholder["block"] = block_label
                self._persist_state()
                self._rebuild_all()
                return True
        return False

    def _on_add_placeholder_clicked(self):
        self.add_placeholder()

    def _add_placeholder_at(self, day, block_label):
        self.add_placeholder(day=day, block=block_label)

    def _on_placeholder_changed(self, pid, field, value):
        target = None
        for placeholder in self._state.get("placeholders") or []:
            if int(placeholder.get("id", 0)) == int(pid):
                target = placeholder
                break
        if target is None:
            return
        if field == "name":
            target["name"] = str(value or "")
            self._save_timer.start()
        elif field == "credit":
            target["credit"] = timetable.parse_credit(value)
            self._save_timer.start()
        elif field == "day":
            target["day"] = int(value)
        elif field == "block":
            target["block"] = str(value)
        else:
            return
        if field in ("day", "block"):
            self.flush_pending_save()
            self._persist_state()
        self._recalculate_and_refresh()

    def _on_placeholder_dropped(self, placeholder_id, day, block_index):
        if 0 <= block_index < len(timetable.BLOCK_LABELS):
            self.move_placeholder(
                placeholder_id, day, timetable.BLOCK_LABELS[block_index]
            )

    def _on_event_remove_requested(self, layer, source_id):
        self._clear_preview()
        if layer == timetable.LAYER_PLAN:
            self.remove_planned_course(source_id)
        elif layer == timetable.LAYER_PLACEHOLDER:
            try:
                pid = int(source_id)
            except (TypeError, ValueError):
                return
            for placeholder in self._state.get("placeholders") or []:
                if int(placeholder.get("id", 0)) == pid:
                    self.move_placeholder(pid, 0, placeholder.get("block"))
                    return

    # ------------------------------------------------------------------
    # 悬停预览 / 格子选中
    # ------------------------------------------------------------------

    def _on_row_hovered(self, course):
        self._preview_course = course
        self._refresh_board_only()

    def _clear_preview(self):
        if self._preview_course is None:
            return
        self._preview_course = None
        self._refresh_board_only()

    def _on_cell_clicked(self, day, block_index):
        self._clear_preview()
        cell = (int(day), int(block_index))
        if self._selected_cell == cell:
            self._selected_cell = None
        else:
            self._selected_cell = cell
        self._refresh_board_only()
        self._rebuild_inspector()

    def _close_inspector(self):
        self._selected_cell = None
        self._clear_preview()
        self._refresh_board_only()
        self._rebuild_inspector()

    # ------------------------------------------------------------------
    # 摘要复制
    # ------------------------------------------------------------------

    def summary_text(self) -> str:
        planned = self._planned_courses()
        groups = [self._server_courses["course"]]
        if self._state["view"].get("show_enroll", True):
            groups.append(self._server_courses["enroll"])
        groups.append(planned)
        return timetable.build_summary(groups, self._state.get("placeholders") or [])

    def _on_import_clicked(self):
        self.flush_pending_save()
        self.importRequested.emit()

    def _on_copy_clicked(self):
        text = self.summary_text()
        parent = info_parent(self)
        if not text.strip():
            InfoBar.warning(
                title="暂无可复制内容",
                content="课表中还没有课程或占位",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=2500,
                position=InfoBarPosition.TOP_RIGHT,
                parent=parent,
            )
            return
        QApplication.clipboard().setText(text)
        InfoBar.success(
            title="已复制排课摘要",
            content=f"共 {len(text.splitlines())} 行，已复制到剪贴板",
            orient=Qt.Orientation.Vertical,
            isClosable=True,
            duration=3000,
            position=InfoBarPosition.TOP_RIGHT,
            parent=parent,
        )
