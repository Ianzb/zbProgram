"""任务页（计划 todo 14）：任务卡片（状态/进度/参数/控制）+ 任务列表页。

线程约定：
- 任务状态/进度/倒计时的更新**只经信号**（``setStatusSignal`` / ``setProgressSignal`` /
  ``setCountdownSignal``）回主线程，工作线程严禁直接操作 QWidget；
- 本模块可在**无 zbProgram 宿主**的测试环境运行：``setting`` 经构造参数注入，
  默认 None 时不持久化（测试传 stub setting 验证写回）；
- 参数改动（延迟区间/重复次数）只发 ``paramsChanged`` 供装配层即时同步给
  **当前任务**的调度器（``scheduler.set_task_params``）并随任务记录落盘；非法输入
  （负数/超大/非数字）被校验拦截并回退旧值。任务级参数**不写回**全局默认配置，
  与设置页「新建任务默认值」相互隔离（新建任务只读设置页的值）；
- **开始时间可编辑**：``beginTimeEdit``（fluent ``CalendarPicker`` + ``TimeEdit``
  组合的 ``_DateTimePicker``）默认取平台批次开始时间，
  用户可自定义；严格校验格式 ``yyyy-MM-dd HH:mm:ss``、不早于当前、不晚于批次结束，
  非法输入回退旧值；合法改动经 ``paramsChanged``（``begin_time``）即时同步给调度器；
- **同一课程可多任务**：任务唯一键为 ``task_id``（装配层生成），``teaching_class_id``
  仅标识课程；``TaskCard``/``TaskPage`` 均以 ``task_id`` 为键，重复点「加入抢课」即新增；
- 「定时开始」开关切换发 ``timedStartToggled``，由装配层直连
  ``scheduler.set_timed_start``，**切换即生效**（开→进入倒计时或立即开抢；
  关→取消倒计时回到等待中），无需重新点「开始」；
- 任务状态经 :meth:`TaskCard.apply_state` 统一驱动「开始/继续」与「停止」按钮的
  可用性与文案，避免按钮与实际状态不同步。

输入校验说明：计划引用的 ``zbWidgetLib.StrictIntValidator`` 在 zbWidgetLib
3.6.3 中**不存在**（已全量搜索 site-packages 确认，仅有 BoolValidator /
RangeValidator / OptionsValidator 等），按「换用可用组件」规则改用 PySide6 的
``QIntValidator`` / ``QDoubleValidator``。
"""
from __future__ import annotations

from qtpy.QtCore import QDateTime, Qt, Signal
from qtpy.QtGui import QDoubleValidator, QIntValidator
from qtpy.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QWidget

from qfluentwidgets import (
    BodyLabel,
    CalendarPicker,
    FluentIcon as FIF,
    InfoBar,
    InfoBarIcon,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SmoothScrollArea,
    TimeEdit,
    ToolButton,
)

import zbWidgetLib as zbw

from ..core import settings as core_settings
from ..core import state
from ..core.scheduler import TaskState
from .info import info_parent
from .layout import MARGIN, SPACING, apply_card_margins, apply_page_margins, apply_tool_row
from .text_select import make_selectable


class _NoWheelTimeEdit(TimeEdit):
    """时间选择器：忽略鼠标滚轮，避免页面滚动时误改时间。

    默认的 ``QTimeEdit``（``TimeEdit`` 基类）会响应滚轮改值，任务卡片又在滚动
    列表里，鼠标滚动很容易误触。这里直接 ``ignore()`` 滚轮事件（不 accept），
    既不改值，事件也能继续冒泡给外层滚动区，页面照常滚动。键盘/上下按钮仍可用。
    """

    def wheelEvent(self, event):
        event.ignore()


class _DateTimePicker(QWidget):
    """Fluent 日期时间选择器：``CalendarPicker``（日期）+ ``TimeEdit``（时间）。

    qfluentwidgets 的 ``DateTimeEdit`` 只是套了样式的 ``QDateTimeEdit``，
    ``setCalendarPopup(True)`` 弹出的是 Qt 原生 ``QCalendarWidget``（未套 fluent
    样式，在插件主题下显示错乱）。这里改用 fluent 组件库自带的
    ``CalendarPicker``（点击弹出 fluent ``CalendarView``）与 ``TimeEdit`` 组合，
    对外暴露与 ``QDateTimeEdit`` 相近的 ``text`` / ``dateTime`` /
    ``setDateTime`` / ``setMaximumDateTime`` / ``maximumDateTime`` 接口及
    ``dateTimeChanged`` 信号，便于 ``TaskCard`` 无感替换。
    """

    dateTimeChanged = Signal(QDateTime)

    _FORMAT = "yyyy-MM-dd HH:mm:ss"

    def __init__(self, parent=None):
        super().__init__(parent)
        self._max = QDateTime.fromString("9999-12-31 23:59:59", self._FORMAT)
        self._suppress = False

        self.datePicker = CalendarPicker(self)
        self.datePicker.setDateFormat("yyyy-MM-dd")
        self.timeEdit = _NoWheelTimeEdit(self)
        self.timeEdit.setDisplayFormat("HH:mm:ss")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.datePicker)
        layout.addWidget(self.timeEdit)

        self.datePicker.dateChanged.connect(self._on_changed)
        self.timeEdit.timeChanged.connect(self._on_changed)

        now = QDateTime.currentDateTime()
        self._suppress = True
        try:
            self.datePicker.setDate(now.date())
            self.timeEdit.setTime(now.time())
        finally:
            self._suppress = False

    def _current(self) -> QDateTime:
        return QDateTime(self.datePicker.getDate(), self.timeEdit.time())

    def _on_changed(self, *_args):
        if self._suppress:
            return
        self.dateTimeChanged.emit(self._current())

    def text(self) -> str:
        return self._current().toString(self._FORMAT)

    def dateTime(self) -> QDateTime:
        return self._current()

    def setDateTime(self, dt: QDateTime):
        dt = QDateTime(dt)
        self._suppress = True
        try:
            self.datePicker.setDate(dt.date())
            self.timeEdit.setTime(dt.time())
        finally:
            self._suppress = False

    def setMaximumDateTime(self, dt: QDateTime):
        self._max = QDateTime(dt)

    def maximumDateTime(self) -> QDateTime:
        return self._max


class TaskCard(zbw.CardWidget):
    """单任务卡片：标题 / 状态 / 进度 / 参数区 / 控制按钮。

    信号：
        taskStartRequested(str) —— 点击「开始/继续」，参数为 task_id
        taskStopRequested(str)  —— 点击「停止」
        taskRemoved(str)        —— 点击「移除」
        timedStartToggled(str, bool) —— 「定时开始」开关切换（task_id, 是否启用），
            由装配层直连 ``scheduler.set_timed_start``，切换即生效（不经过 start()）
        paramsChanged(str, dict) —— 参数（延迟区间/重复次数/开始时间）改动，
            由装配层直连 ``scheduler.set_task_params``，下一次尝试即生效
        setStatusSignal(str)    —— 线程安全更新状态文本
        setProgressSignal(int, int) —— 线程安全更新进度 (done, total)；total<=0 表示不限
        setCountdownSignal(str) —— 线程安全更新倒计时文本
        setFinishedSignal(bool, str) —— 线程安全更新终态 (ok, msg)
    """

    taskStartRequested = Signal(str)
    taskStopRequested = Signal(str)
    taskRemoved = Signal(str)
    timedStartToggled = Signal(str, bool)
    paramsChanged = Signal(str, dict)
    setStatusSignal = Signal(str)
    setProgressSignal = Signal(int, int)
    setSeatCheckSignal = Signal(int)
    setCountdownSignal = Signal(str)
    setFinishedSignal = Signal(bool, str)

    def __init__(self, course, setting=None, parent=None, task_id=None):
        super().__init__(parent)
        self.course = course
        #: 任务唯一键（同一课程可建多个任务）；未指定时回退 teaching_class_id
        self.task_id = task_id or course.teaching_class_id
        self.teaching_class_id = course.teaching_class_id
        self._setting = setting
        self._status = "等待中"
        self._done = 0
        self._total = 0
        self._begin_time = ""
        #: 批次结束时间（QDateTime）；用于「开始时间不得晚于批次结束」的严格校验
        self._end_dt = None
        #: 上次校验通过的开始时间（用户输入非法时回退到它）
        self._begin_dt = QDateTime.currentDateTime()
        #: 程序化设置开始时间时抑制 dateTimeChanged 回调（避免误判非法 + 回退）
        self._suppress_begin_edit = False
        # 是否曾进入终态（停止/失败）：决定「开始」按钮文案是「开始」还是「继续」
        self._stopped_before = False

        cfg = self._load_config()
        self._delay_min = float(cfg.get("delay_min", 1.0))
        self._delay_max = float(cfg.get("delay_max", 2.0))
        self._repeat = int(cfg.get("repeat", 0))
        # 新建卡片「定时开始」开关初始值来自全局默认配置（设置页可改）；
        # 仅影响新建卡片的初始勾选态，创建后用户可随时用开关改（切换即生效）
        self._initial_timed = bool(cfg.get("use_timed_start", True))
        # 新建卡片「直接抢课」开关初始值同样来自全局默认配置（默认关 = 先查余量）
        self._initial_direct = bool(cfg.get("direct_grab", False))

        self._build_ui()
        self._connect_signals()
        self._apply_config_to_edits()

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------

    def _build_ui(self):
        self.titleLabel = make_selectable(BodyLabel(self))
        self.titleLabel.setText(
            f"{self.course.course_name}（{self.course.course_number}）"
        )
        self.statusLabel = make_selectable(BodyLabel(self._status, self))
        self.statusLabel.setTextColor("#606060", "#d2d2d2")
        self.progressLabel = make_selectable(BodyLabel("已尝试 0 次", self))
        self.progressLabel.setTextColor("#606060", "#d2d2d2")
        self.progressLabel.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.progressBar = zbw.CustomProgressBar(self, useAni=False, indeterminate=False)

        self.timerSwitch = zbw.SwitchButton(self)
        # 开关前加功能文本（开关本身不再显示 On/Off 文案）
        self.timerSwitch.setOnText("")
        self.timerSwitch.setOffText("")
        self.timerLabel = make_selectable(BodyLabel("定时开始抢课", self))
        # 新建任务默认值来自设置页（core.settings.scheduler.use_timed_start，
        # 2026-08-31 需求默认 True）：此时 _connect_signals 尚未执行，
        # 不会误发 timedStartToggled 信号。
        self.timerSwitch.setChecked(getattr(self, "_initial_timed", True))
        # 「直接抢课」开关：开 = 跳过余量检测一直直接发抢课请求；关（默认）=
        # 先查余量、有名额才发请求。切换经 paramsChanged 即时同步调度器并落盘
        self.directSwitch = zbw.SwitchButton(self)
        self.directSwitch.setOnText("")
        self.directSwitch.setOffText("")
        self.directLabel = make_selectable(BodyLabel("直接抢课", self))
        self.directSwitch.setChecked(getattr(self, "_initial_direct", False))
        # 开始时间：fluent 日期时间选择器（默认平台批次开始时间，可自定义）。
        # 严格校验：格式固定 yyyy-MM-dd HH:mm:ss；不早于当前、不晚于批次结束。
        self.beginTimeEdit = _DateTimePicker(self)
        self.beginTimeEdit.setToolTip("定时开始时间（不早于当前，且不晚于批次结束）")
        # 两种请求数量分别标注：抢课请求（volunteer）+ 余量检测。所有任务统一走
        # 抢课逻辑（开始先无条件申请一次，之后每轮查余量），因此恒显示
        self._seat_checks = 0
        self.requestStatsLabel = make_selectable(
            BodyLabel("抢课请求 0 次 · 余量检测 0 次", self)
        )
        self.requestStatsLabel.setTextColor("#606060", "#d2d2d2")

        self.delayMinEdit = LineEdit(self)
        self.delayMaxEdit = LineEdit(self)
        self.repeatEdit = LineEdit(self)
        self.delayMinEdit.setValidator(QDoubleValidator(0.0, 3600.0, 2, self))
        self.delayMaxEdit.setValidator(QDoubleValidator(0.0, 3600.0, 2, self))
        self.repeatEdit.setValidator(QIntValidator(0, 999999, self))
        self.delayMinEdit.setFixedWidth(64)
        self.delayMaxEdit.setFixedWidth(64)
        self.repeatEdit.setFixedWidth(64)

        self.startButton = PrimaryPushButton(FIF.PLAY, "开始", self)
        self.stopButton = PushButton(FIF.CLOSE, "停止", self)
        self.removeButton = ToolButton(FIF.DELETE, self)
        self.removeButton.setToolTip("移除任务")

        # 第一行：标题 + 控制按钮
        row1 = QHBoxLayout()
        row1.addWidget(self.titleLabel, 1)
        row1.addWidget(self.startButton)
        row1.addWidget(self.stopButton)
        row1.addWidget(self.removeButton)

        # 第二行：状态 + 进度文本
        row2 = QHBoxLayout()
        row2.addWidget(self.statusLabel, 1)
        row2.addWidget(self.progressLabel)

        # 第三行：定时开始开关 + 批次开始时间（可编辑）
        row3 = QHBoxLayout()
        row3.addWidget(self.timerLabel)
        row3.addWidget(self.timerSwitch)
        row3.addWidget(make_selectable(BodyLabel("批次开始：", self)))
        row3.addWidget(self.beginTimeEdit)
        row3.addStretch(1)
        row3.addWidget(self.requestStatsLabel)

        # 第四行：随机延迟区间 + 重复次数（参数说明文字同样可选中复制）
        row4 = QHBoxLayout()
        row4.addWidget(make_selectable(BodyLabel("延迟", self)))
        row4.addWidget(self.delayMinEdit)
        row4.addWidget(make_selectable(BodyLabel("~", self)))
        row4.addWidget(self.delayMaxEdit)
        row4.addWidget(make_selectable(BodyLabel("秒", self)))
        row4.addSpacing(12)
        row4.addWidget(make_selectable(BodyLabel("重复", self)))
        row4.addWidget(self.repeatEdit)
        row4.addWidget(make_selectable(BodyLabel("次（0=不限）", self)))
        row4.addSpacing(12)
        row4.addWidget(self.directLabel)
        row4.addWidget(self.directSwitch)
        row4.addStretch(1)

        self.vBoxLayout = QVBoxLayout(self)
        # 边距/间距统一取自 ui.layout（与选课页、收藏页、设置对话框同一套常量）
        apply_card_margins(self.vBoxLayout)
        self.vBoxLayout.addLayout(row1)
        self.vBoxLayout.addLayout(row2)
        self.vBoxLayout.addWidget(self.progressBar)
        self.vBoxLayout.addLayout(row3)
        self.vBoxLayout.addLayout(row4)

    def _connect_signals(self):
        self.startButton.clicked.connect(
            lambda: self.taskStartRequested.emit(self.task_id)
        )
        self.stopButton.clicked.connect(
            lambda: self.taskStopRequested.emit(self.task_id)
        )
        self.removeButton.clicked.connect(
            lambda: self.taskRemoved.emit(self.task_id)
        )
        self.setStatusSignal.connect(self._on_status)
        self.setProgressSignal.connect(self._on_progress)
        self.setSeatCheckSignal.connect(self._on_seat_check)
        self.setCountdownSignal.connect(self._on_countdown)
        self.setFinishedSignal.connect(self._on_finished)
        self.delayMinEdit.editingFinished.connect(self._on_delay_min_edited)
        self.delayMaxEdit.editingFinished.connect(self._on_delay_max_edited)
        self.repeatEdit.editingFinished.connect(self._on_repeat_edited)
        # 开始时间：用户改动即严格校验，通过后即时同步给调度器并持久化
        self.beginTimeEdit.dateTimeChanged.connect(self._on_begin_time_edited)
        # 定时开始开关：切换即发信号（装配层直连 scheduler.set_timed_start）
        self.timerSwitch.checkedChanged.connect(
            lambda checked: self.timedStartToggled.emit(
                self.task_id, bool(checked)
            )
        )
        # 直接抢课开关：切换即发 paramsChanged（装配层直连 scheduler.set_task_params）
        self.directSwitch.checkedChanged.connect(
            lambda checked: self.paramsChanged.emit(
                self.task_id, {"direct_grab": bool(checked)}
            )
        )

    # ------------------------------------------------------------------
    # 线程安全更新（工作线程只调 set_*，内部经信号回主线程）
    # ------------------------------------------------------------------

    def set_status(self, text: str):
        """线程安全更新状态文本（等待中/第 N 次尝试/成功/失败/已停止）。"""
        self.setStatusSignal.emit(text)

    def set_progress(self, done: int, total: int):
        """线程安全更新进度：total<=0 表示不限次数，显示「已尝试 N 次」。"""
        self.setProgressSignal.emit(int(done), int(total))

    def set_seat_check(self, count: int):
        """线程安全更新余量检测次数。"""
        self.setSeatCheckSignal.emit(int(count))

    def set_countdown(self, seconds: int):
        """线程安全更新倒计时（秒）；等待中状态下状态文本显示「倒计时 Ns」。"""
        self.setCountdownSignal.emit(str(int(seconds)))

    def set_finished(self, ok: bool, msg: str):
        """线程安全更新终态：状态置「成功/失败」，进度区显示结果消息。"""
        self.setFinishedSignal.emit(bool(ok), str(msg))

    def _on_finished(self, ok: bool, msg: str):
        self._on_status("成功" if ok else "失败")
        self.progressLabel.setText(msg)

    def _on_status(self, text: str):
        self._status = text
        self.statusLabel.setText(text)

    def _on_progress(self, done: int, total: int):
        self._done = done
        self._total = total
        self._refresh_progress()

    def _on_seat_check(self, count: int):
        self._seat_checks = int(count)
        self._refresh_progress()

    def _refresh_progress(self):
        """刷新进度：总数 = 抢课请求 + 余量检测，两种请求数量分别标注。"""
        total_requests = self._done + self._seat_checks
        if self._total > 0:
            pct = min(100, int(total_requests / self._total * 100))
            self.progressBar.setValue(pct)
            self.progressLabel.setText(
                f"已尝试 {total_requests} / 总数 {self._total}"
            )
        else:
            self.progressBar.setValue(0)
            self.progressLabel.setText(f"已尝试 {total_requests} 次")
        self.requestStatsLabel.setText(
            f"抢课请求 {self._done} 次 · 余量检测 {self._seat_checks} 次"
        )

    def apply_state(self, state: str):
        """按调度器状态统一切换「开始/继续」与「停止」按钮的可用性与文案。

        用户实测反馈「开始/停止按钮与实际状态不同步」（运行中还能点开始、已停止
        还能点停止），这里把状态 → 按钮的映射收敛到一处：

        - ``waiting``（未开始/倒计时中）→ 「开始」可用、「停止」禁用；若曾停止过
          且已尝试过（``attempts > 0``），文案改为「继续」。倒计时期间要取消定时
          用「定时开始」开关（``timedStartToggled`` → ``set_timed_start(False)``），
          而不是「停止」；
        - ``running`` → 「开始/继续」禁用、「停止」可用；
        - ``stopped`` / ``failed`` → 「继续」可用、「停止」禁用；
        - ``success`` → 两者都禁用，「开始」按钮文案显示「已完成」。

        ``state`` 取 :class:`~njuxk.core.scheduler.TaskState` 常量；未知值按
        ``waiting`` 处理（保守：允许手动开始）。本方法**不改**状态文本
        （那是 :meth:`set_status` 的职责），避免与 ``clear_finished`` 的
        中文状态判定冲突。
        """
        state = (state or "").strip().lower()
        if state in (TaskState.STOPPED, TaskState.FAILED):
            self._stopped_before = True

        if state == TaskState.RUNNING:
            self.startButton.setEnabled(False)
            self.stopButton.setEnabled(True)
            return
        if state == TaskState.SUCCESS:
            self.startButton.setText("已完成")
            self.startButton.setEnabled(False)
            self.stopButton.setEnabled(False)
            return
        if state in (TaskState.STOPPED, TaskState.FAILED):
            self.startButton.setText("继续")
            self.startButton.setEnabled(True)
            self.stopButton.setEnabled(False)
            return
        # waiting（含未知状态）
        resume = self._stopped_before and self._done > 0
        self.startButton.setText("继续" if resume else "开始")
        self.startButton.setEnabled(True)
        self.stopButton.setEnabled(False)

    def _on_countdown(self, seconds_text: str):
        # 开始时间由 beginTimeEdit 单独展示，倒计时只更新状态文本
        if self._status in ("等待中",) or self._status.startswith("倒计时"):
            self._status = f"倒计时 {seconds_text}s"
            self.statusLabel.setText(self._status)

    # ------------------------------------------------------------------
    # 参数区：校验 + 写回 state
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_float(text: str):
        try:
            value = float(text.strip())
        except (TypeError, ValueError):
            return None
        if value < 0 or value > 3600:
            return None
        return value

    @staticmethod
    def _parse_int(text: str):
        try:
            value = int(float(text.strip()))
        except (TypeError, ValueError):
            return None
        if value < 0 or value > 999999:
            return None
        return value

    def _on_delay_min_edited(self):
        value = self._parse_float(self.delayMinEdit.text())
        if value is None:
            self.delayMinEdit.setText(f"{self._delay_min:g}")
            return
        if value > self._delay_max:
            # 区间倒置：交换（与 state._normalize_scheduler 语义一致）
            self._delay_min, self._delay_max = self._delay_max, value
            self.delayMinEdit.setText(f"{self._delay_min:g}")
            self.delayMaxEdit.setText(f"{self._delay_max:g}")
        else:
            self._delay_min = value
        self._persist_config()

    def _on_delay_max_edited(self):
        value = self._parse_float(self.delayMaxEdit.text())
        if value is None:
            self.delayMaxEdit.setText(f"{self._delay_max:g}")
            return
        if value < self._delay_min:
            self._delay_min, self._delay_max = value, self._delay_min
            self.delayMinEdit.setText(f"{self._delay_min:g}")
            self.delayMaxEdit.setText(f"{self._delay_max:g}")
        else:
            self._delay_max = value
        self._persist_config()

    def _on_repeat_edited(self):
        value = self._parse_int(self.repeatEdit.text())
        if value is None:
            self.repeatEdit.setText(str(self._repeat))
            return
        self._repeat = value
        self._persist_config()

    def _persist_config(self):
        """参数改动：只即时同步给**当前任务**，不写回全局默认调度配置。

        ``paramsChanged`` 由装配层直连 ``scheduler.set_task_params``，使改动在
        **下一次尝试**即生效（不必重新点「开始」），并随任务记录落盘（装配层
        ``_on_task_params_changed`` → ``_persist_tasks``）。

        刻意**不**调用 ``state.save_scheduler_config``：任务级参数与设置页的
        「新建任务默认值」相互隔离——修改某个任务的延迟/重复次数，不应影响
        之后新建任务读取到的默认值（默认值只由设置页决定）。
        """
        self.paramsChanged.emit(self.task_id, {
            "delay_min": self._delay_min,
            "delay_max": self._delay_max,
            "repeat": self._repeat,
        })

    def _load_config(self) -> dict:
        if self._setting is not None:
            return state.load_scheduler_config(self._setting)
        return dict(core_settings.DEFAULTS["scheduler"])

    def _apply_config_to_edits(self):
        self.delayMinEdit.setText(f"{self._delay_min:g}")
        self.delayMaxEdit.setText(f"{self._delay_max:g}")
        self.repeatEdit.setText(str(self._repeat))

    def apply_config(self, config: dict):
        """外部注入任务级配置（延迟区间/重复次数/直接抢课），非法值忽略。

        ``direct_grab`` 为布尔键：静默设置开关勾选态（抑制信号），用于重启
        恢复任务时不误发 ``paramsChanged``。
        """
        if not isinstance(config, dict):
            return
        if "delay_min" in config:
            v = self._parse_float(str(config["delay_min"]))
            if v is not None:
                self._delay_min = v
        if "delay_max" in config:
            v = self._parse_float(str(config["delay_max"]))
            if v is not None:
                self._delay_max = v
        if "repeat" in config:
            v = self._parse_int(str(config["repeat"]))
            if v is not None:
                self._repeat = v
        if "direct_grab" in config:
            self.directSwitch.blockSignals(True)
            try:
                self.directSwitch.setChecked(bool(config["direct_grab"]))
            finally:
                self.directSwitch.blockSignals(False)
        if self._delay_min > self._delay_max:
            self._delay_min, self._delay_max = self._delay_max, self._delay_min
        self._apply_config_to_edits()

    #: 开始时间显示/解析格式（与调度器 _parse_time 一致）
    _DT_FORMAT = "yyyy-MM-dd HH:mm:ss"

    @staticmethod
    def _parse_dt(text):
        """解析 ``yyyy-MM-dd HH:mm:ss``；空/非法返回 None。"""
        if not text:
            return None
        dt = QDateTime.fromString(str(text).strip(), TaskCard._DT_FORMAT)
        return dt if dt.isValid() else None

    def set_begin_time(self, begin_time: str, end_time: str = ""):
        """设置开始时间（默认取平台批次开始时间）与批次结束时间（校验上界）。

        程序化设置不触发校验回调（用抑制标志），以便恢复历史任务时能显示
        已过去的开始时间；用户手动改动才走 :meth:`_on_begin_time_edited` 校验。
        """
        self._end_dt = self._parse_dt(end_time)
        dt = self._parse_dt(begin_time) or QDateTime.currentDateTime()
        self._suppress_begin_edit = True
        try:
            if self._end_dt is not None and self._end_dt >= dt:
                self.beginTimeEdit.setMaximumDateTime(self._end_dt)
            else:
                self.beginTimeEdit.setMaximumDateTime(
                    QDateTime.fromString("9999-12-31 23:59:59", self._DT_FORMAT)
                )
            self.beginTimeEdit.setDateTime(dt)
        finally:
            self._suppress_begin_edit = False
        self._begin_dt = dt
        self._begin_time = dt.toString(self._DT_FORMAT)

    def _on_begin_time_edited(self, dt):
        """用户改动开始时间：严格校验（不早于当前、不晚于批次结束）。"""
        if self._suppress_begin_edit:
            return
        if dt < QDateTime.currentDateTime():
            self._warn_begin_time("开始时间不能早于当前时间")
            self._revert_begin_time()
            return
        if self._end_dt is not None and dt > self._end_dt:
            self._warn_begin_time("开始时间不能晚于批次结束时间")
            self._revert_begin_time()
            return
        self._begin_dt = dt
        self._begin_time = dt.toString(self._DT_FORMAT)
        self.paramsChanged.emit(self.task_id, {"begin_time": self._begin_time})

    def _revert_begin_time(self):
        self._suppress_begin_edit = True
        try:
            self.beginTimeEdit.setDateTime(self._begin_dt)
        finally:
            self._suppress_begin_edit = False

    def _warn_begin_time(self, content: str):
        InfoBar.warning(
            title="开始时间无效",
            content=content,
            orient=Qt.Orientation.Vertical,
            isClosable=True,
            duration=3000,
            position=InfoBarPosition.TOP_RIGHT,
            parent=info_parent(self),
        )

    # ------------------------------------------------------------------
    # 只读属性
    # ------------------------------------------------------------------

    @property
    def status(self) -> str:
        return self._status

    def config(self) -> dict:
        """当前任务参数（供调度器读取）。"""
        return {
            "delay_min": self._delay_min,
            "delay_max": self._delay_max,
            "repeat": self._repeat,
            "begin_time": self._begin_time,
            "timed": self.timerSwitch.isChecked(),
            "direct_grab": self.directSwitch.isChecked(),
        }


class TaskPage(QWidget):
    """任务列表页：滚动区里的 CardGroup 装 TaskCard，wid = task_id。

    布局（用户要求「收藏和任务界面的顶栏也要固定」，对齐 ``ui/course.py``）：
    本页**不再**继承 ``zbw.CardGroup``（其整页即列表，清空按钮行会跟着任务卡片
    一起滚走），改为普通 ``QWidget`` 页根布局 + 内部唯一一个纵向
    ``SmoothScrollArea``（``taskScroll``）——「一键清空」工具行固定在页根
    （保持原位置：列表上方），只有任务卡片列表（innerGroup / emptyLabel）在
    ``taskScroll`` 里滚动。``BasicTabPage.addPage`` 只要求 widget 本身，页签
    行为不变。

    **CardGroup 兼容**：本页对外仍被装配层/测试当作 CardGroup 使用（addCard /
    clearCard / removeCard / count / getCards 等），这些 API 一律转发给滚动
    内容里的 ``innerGroup``；``cardCountChanged`` 由 innerGroup 转发重发。

    信号：
        taskStartRequested(str) —— 转发自卡片
        taskStopRequested(str)
        taskRemoved(str)
        timedStartToggled(str, bool) —— 转发自卡片（定时开始开关切换）
        paramsChanged(str, dict)     —— 转发自卡片（延迟/重复次数改动）
        cardCountChanged(int)        —— 转发自 innerGroup（卡片数量变化）
        startAllRequested()          —— 「一键开始」点击，由装配层启动全部可开始的任务
            （已在跑 / 已完成的任务按卡片自身状态跳过）
        stopAllRequested()           —— 「一键停止」点击，由装配层停止全部运行中的任务
        clearAllRequested()          —— 「一键清空」二次确认后发出，
            由装配层执行（停止全部任务 + 调度器任务表清空 + 移除全部卡片）

    设置入口在 MainPage 顶栏的账号菜单里（原任务页「设置」按钮已移除）。
    """

    # 通知/对话框挂载标记：早期 ``ui/cards.py::_dialog_parent`` 依赖它识别插件页；
    # 现在通知统一由 ``ui/info.info_parent`` 提升到插件最高层级页面（MainPage），
    # 本标记保留以兼容既有测试/外部引用
    _info_parent_flag = True

    taskStartRequested = Signal(str)
    taskStopRequested = Signal(str)
    taskRemoved = Signal(str)
    timedStartToggled = Signal(str, bool)
    paramsChanged = Signal(str, dict)
    cardCountChanged = Signal(int)
    startAllRequested = Signal()
    stopAllRequested = Signal()
    clearAllRequested = Signal()

    def __init__(self, setting=None, parent=None):
        super().__init__(parent)
        self._setting = setting
        self._clear_confirm_btn = None
        self._clear_cancel_btn = None
        self._build_ui()
        # innerGroup 的计数变化 → 重发本页信号（驱动空态显隐 + 外部订阅者）
        self.innerGroup.cardCountChanged.connect(self.cardCountChanged.emit)
        self.innerGroup.cardCountChanged.connect(self._update_empty_visibility)

    def _build_ui(self):
        # 页根布局：工具行 + 任务列表滚动区（前者固定，后者滚动）。
        # 左右边距收 0：右侧滚动条贴窗口边缘（侧边距移到工具行与滚动内容上）
        self.vBoxLayout = QVBoxLayout(self)
        apply_page_margins(self.vBoxLayout, bottom=0, side=0)

        # 顶部工具行：「一键开始 / 一键停止 / 一键清空」
        # —— 固定在页根（保持原位置：列表上方），不随列表滚动
        toolRow = apply_tool_row(QHBoxLayout(), side=MARGIN)
        toolRow.addStretch(1)
        self.startAllButton = PrimaryPushButton(FIF.PLAY, "一键开始", self)
        self.startAllButton.setToolTip("开始所有可开始的任务（已在跑/已完成的任务跳过）")
        self.startAllButton.clicked.connect(self._on_start_all_clicked)
        toolRow.addWidget(self.startAllButton)
        self.stopAllButton = PushButton(FIF.PAUSE, "一键停止", self)
        self.stopAllButton.setToolTip("停止所有正在运行的任务")
        self.stopAllButton.clicked.connect(self._on_stop_all_clicked)
        toolRow.addWidget(self.stopAllButton)
        self.clearAllButton = PushButton(FIF.DELETE, "一键清空", self)
        self.clearAllButton.setToolTip("停止并移除全部任务（含运行中）")
        self.clearAllButton.clicked.connect(self._on_clear_all_clicked)
        toolRow.addWidget(self.clearAllButton)
        self.vBoxLayout.addLayout(toolRow)

        # ---- 列表区：唯一纵向滚动区（顶栏固定在滚动内容之外）----
        # 用户需求「收藏和任务界面的顶栏也要固定」：范式对齐 ui/course.py /
        # ui/settings.py（SmoothScrollArea + widgetResizable + NoFrame + 透明背景）。
        # 卡片高度随换行变化时滚动范围的实时跟随由 ``zbw.CardGroup`` 自带
        # （组件库 3.6.4+ 的滚动内容尺寸同步）。
        self.taskScroll = SmoothScrollArea(self)
        self.taskScroll.setWidgetResizable(True)
        self.taskScroll.setFrameShape(QFrame.NoFrame)
        self.taskScroll.enableTransparentBackground()

        # 滚动内容容器：页根左右边距收 0 后，侧边距移到这里（顶部与固定工具行
        # 拉开一点、底部留呼吸）
        inner = QWidget(self.taskScroll)
        self.taskScroll.setWidget(inner)
        # inner 必须显式透明：qfw enableTransparentBackground() 只给「当时已
        # setWidget 的内容 widget」设透明样式（本页在其之前调用 → inner 拿不到）；
        # 而宿主 FluentWindow 的 FLUENT_WINDOW qss 会层叠进页面，使 inner
        # autoFillBackground=True 并涂上系统窗口色（亮 #efefef，暗色主题下与
        # 页面背景形成大色块）。
        inner.setStyleSheet("QWidget {background-color: rgba(0,0,0,0); border: none}")
        innerLayout = QVBoxLayout(inner)
        innerLayout.setContentsMargins(MARGIN, 4, MARGIN, 0)
        innerLayout.setSpacing(SPACING)

        # 任务卡片列表（在滚动内容里，自然高度不占 stretch）
        self.innerGroup = zbw.CardGroup(inner, show_title=False, is_v=True)
        innerLayout.addWidget(self.innerGroup)

        self.emptyLabel = make_selectable(BodyLabel("暂无任务", inner))
        self.emptyLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.emptyLabel.setTextColor("#606060", "#d2d2d2")
        innerLayout.addWidget(self.emptyLabel)

        # 末尾弹簧吸收多余纵向空间：CardGroup 纵向策略是 Preferred，滚动内容又被
        # widgetResizable(True) 撑到整个视口高，没有弹簧时列表区会被拉得比卡片总高
        # 出一截（用户反馈各页多出的空白还不一样）。弹簧让列表按内容自然高度贴顶。
        innerLayout.addStretch(1)

        # 任务列表滚动区独占剩余纵向空间（stretch=1），工具行保持固有高度
        self.vBoxLayout.addWidget(self.taskScroll, 1)

    # ------------------------------------------------------------------
    # CardGroup 兼容转发（外部仍把 TaskPage 当 CardGroup 使用）
    # ------------------------------------------------------------------

    @property
    def boxLayout(self):
        """兼容别名：历史上 TaskPage 是 CardGroup，``boxLayout`` 指列表布局；
        现指向滚动内容里 innerGroup 的布局（无外部写引用，只读兜底）。"""
        return self.innerGroup.boxLayout

    def addCard(self, card, wid: str | int = None, pos: int = -1):
        return self.innerGroup.addCard(card, wid, pos)

    def addWidget(self, card, wid: str | int = None, pos: int = -1):
        return self.innerGroup.addWidget(card, wid, pos)

    def removeCard(self, wid: str | int):
        return self.innerGroup.removeCard(wid)

    def removeWidget(self, wid: int | str):
        return self.innerGroup.removeWidget(wid)

    def getCard(self, wid: str | int):
        return self.innerGroup.getCard(wid)

    def getWidget(self, wid: str | int):
        return self.innerGroup.getWidget(wid)

    def getCards(self):
        return self.innerGroup.getCards()

    def getWidgets(self):
        return self.innerGroup.getWidgets()

    def getWids(self):
        return self.innerGroup.getWids()

    def getCardMap(self):
        return self.innerGroup.getCardMap()

    def getWidgetMap(self):
        return self.innerGroup.getWidgetMap()

    def count(self):
        return self.innerGroup.count()

    def clearCard(self):
        self.innerGroup.clearCard()

    def clearWidget(self):
        self.innerGroup.clearWidget()

    # ------------------------------------------------------------------
    # 任务增删
    # ------------------------------------------------------------------

    def add_task(self, course, begin_time: str = "", config: dict = None,
                 task_id: str = None, end_time: str = "") -> TaskCard:
        """新增任务卡片。

        ``task_id`` 未指定时回退 ``course.teaching_class_id``；同一 task_id 已存在
        时提示并返回已有卡片。装配层为「同一课程多个任务」显式传入唯一 task_id，
        即可重复创建（每次点「加入抢课」都是一条独立任务）。
        """
        tid = task_id or course.teaching_class_id
        existing = self.getCard(tid)
        if existing is not None:
            InfoBar.warning(
                title="任务已存在",
                content=f"「{course.course_name}」已在任务列表中",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=3000,
                position=InfoBarPosition.TOP_RIGHT,
                # 提示统一挂插件最高层级页面（MainPage），随插件页面显示
                parent=info_parent(self),
            )
            return existing
        card = TaskCard(course, setting=self._setting, parent=self, task_id=tid)
        # 开始时间默认取平台批次开始时间；end_time 作为「不得晚于」的校验上界
        card.set_begin_time(begin_time, end_time)
        if config:
            card.apply_config(config)
        card.taskStartRequested.connect(self.taskStartRequested)
        card.taskStopRequested.connect(self.taskStopRequested)
        card.taskRemoved.connect(self._on_card_removed)
        card.timedStartToggled.connect(self.timedStartToggled)
        card.paramsChanged.connect(self.paramsChanged)
        self.addCard(card, wid=tid)
        return card

    def remove_task(self, task_id) -> TaskCard | None:
        """按 task_id 移除任务卡片；不存在返回 None。

        ``task_id`` 也接受 ``teaching_class_id``（回退匹配该课程的第一个任务）。
        """
        card = self.get_task(task_id)
        if card is not None:
            self.removeCard(card.task_id)
        return card

    def clear_finished(self):
        """移除所有已结束（成功/失败/已停止）的任务卡片。"""
        for card in list(self.getCards()):
            if card.status in ("成功", "失败", "已停止"):
                self.removeCard(card.task_id)

    def clear_all(self):
        """移除全部任务卡片（「一键清空」的页面侧动作）。

        调度器侧（停止 + 任务表清除）由装配层在 ``clearAllRequested`` 处理；
        这里只清卡片，不逐卡发 ``taskRemoved``（避免与装配层的批量移除重复）。
        """
        self.clearCard()

    # ------------------------------------------------------------------
    # 一键开始 / 一键停止（交装配层执行，尊重各卡片自身状态）
    # ------------------------------------------------------------------

    def _on_start_all_clicked(self):
        """「一键开始」：请求装配层启动全部可开始的任务（跳过已在跑/已完成）。"""
        if self.count() == 0:
            return
        self.startAllRequested.emit()

    def _on_stop_all_clicked(self):
        """「一键停止」：请求装配层停止全部运行中的任务。"""
        if self.count() == 0:
            return
        self.stopAllRequested.emit()

    # ------------------------------------------------------------------
    # 一键清空（二次确认后交装配层执行）
    # ------------------------------------------------------------------

    def _on_clear_all_clicked(self):
        """「一键清空」：二次确认（InfoBar 确定/取消，沿用清空收藏范式）。

        确认 → 发 ``clearAllRequested``（执行在装配层）；取消 → 无任何变化。
        没有任务时不弹确认框直接返回。
        """
        if self.count() == 0:
            return
        infoBar = InfoBar(
            InfoBarIcon.WARNING,
            "一键清空",
            "确定清空全部任务？（正在运行的任务也会停止，该操作无法撤销！）",
            isClosable=False,
            duration=-1,
            # 提示统一挂插件最高层级页面（MainPage），随插件页面显示
            parent=info_parent(self),
        )

        def confirm():
            infoBar.close()
            self.clearAllRequested.emit()

        def cancel():
            infoBar.close()

        self._clear_confirm_btn = PushButton(text="确定")
        self._clear_confirm_btn.clicked.connect(confirm)
        infoBar.addWidget(self._clear_confirm_btn)

        self._clear_cancel_btn = PushButton(text="取消")
        self._clear_cancel_btn.clicked.connect(cancel)
        infoBar.addWidget(self._clear_cancel_btn)
        infoBar.show()

    def get_task(self, task_id) -> TaskCard | None:
        """按 task_id 取卡片；未命中时回退按 teaching_class_id 返回第一个任务。"""
        card = self.getCard(task_id)
        if card is not None:
            return card
        for candidate in self.getCards():
            if getattr(candidate, "teaching_class_id", None) == task_id:
                return candidate
        return None

    def _on_card_removed(self, tid: str):
        self.removeCard(tid)
        self.taskRemoved.emit(tid)

    def _update_empty_visibility(self, count: int):
        self.emptyLabel.setHidden(count > 0)
