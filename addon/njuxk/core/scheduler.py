"""抢课调度器（计划 todo 15）：定时开始 / 随机延迟 / 重复次数 / 并发上限 / 令牌桶 / QoS 退避 / 失效重登。

线程模型（对齐计划 Execution strategy）：
- 抢课任务跑在**插件自有** ``ThreadPoolExecutor``（不用宿主池：限速与退避会
  ``sleep`` 阻塞线程，占满宿主池会饿死其他插件）；
- 工作线程 → UI 只经 ``pyqtSignal`` 回传，严禁直接操作 QWidget；
- 定时开始用 ``QTimer``（50ms 心跳）在主线程倒计时，到点后提交任务。

状态机（每个转换点都明确，避免「成功后又发一次请求」或「停止后仍在跑」）：
- ``WAITING`` → ``RUNNING``：``start()`` 提交任务，工作线程开始循环；
- ``WAITING`` → ``FAILED``：``start()`` 发现当前时间已过 ``end_time``（批次已结束）；
- ``WAITING`` → ``STOPPED``：``stop()`` 在任务尚未提交（倒计时中）时生效；
- ``RUNNING`` → ``SUCCESS``：轮询 ``studentstatus.do`` 得 ``code=="1"``（成功即停）；
- ``RUNNING`` → ``FAILED``：重登失败 / 重复次数耗尽 / 未捕获异常；
- ``RUNNING`` → ``STOPPED``：``stop()`` 置停止标志，工作线程在**下一次尝试前**检查退出；
- ``STOPPED``/``FAILED`` → ``WAITING``：``start()`` 从终态**重启**（清空停止标志、
  复位提交标志、状态回 ``WAITING`` 并发 ``taskStateChanged``）。

停止语义：``stop()`` 置 ``threading.Event``，任务循环在每次尝试前检查；进行中的
请求最多再等一个超时窗口（不强杀线程）。等待间隔用 ``event.wait`` 实现，停止可
立即打断睡眠。

语义约定（已与用户确认）：``repeat=0`` 表示不限次数（成功即停）；``repeat>0``
表示**每轮**最大**总请求数**（抢课请求 ``attempts`` + 余量检测 ``seat_checks``，
``start()`` 重启即开启新一轮）；**成功即停**与重复次数无关。计数是累计值，重启
**不归零**（继续计数），``attempts_base`` 记录本轮起点总请求数；若要从头开始，
调用方应先 ``remove()`` 再 ``add_task()``。

任务键约定：所有任务表 / 定时器 / 信号一律以 ``GrabTask.task_id`` 为键（同一课程
可建多个任务）；``get_task`` 在 ``task_id`` 未命中时回退按 ``teaching_class_id``
返回该课程的第一个任务，兼容仍以课程号查询的调用方。``set_task_params`` 更新
``begin_time`` 后，若任务正在倒计时则立即按新时间重排（未来→重新倒计时，
已到/已过→立即开抢）。
"""
from __future__ import annotations

import logging
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any, Dict, Optional

from qtpy.QtCore import QCoreApplication, QObject, QTimer, Signal

from ..api import models
from . import settings as core_settings
from . import state

logger = logging.getLogger(__name__)

# 与参考脚本 xk_quick.py 对齐的速率控制常量
MIN_INTERVAL = 0.35  # 全局最小请求间隔(秒)，约 2.8 req/s

# 「余量检测发现有名额」→ 发起抢课请求之间的随机等待区间（秒）。
# 检测到余量后**不立即**抢，也不套用令牌桶那个统一的最小间隔，而是随机等
# 0.5~1.0s 再发 volunteer：每次等待值都不同，避免固定请求节奏被识别。
SEAT_FOUND_DELAY_MIN = 0.5
SEAT_FOUND_DELAY_MAX = 1.0

# 「选课数量过多」类提示 → **立即终态失败，不再重试**。
#
# 这类提示是**账户级**限选（本轮次/本类别可选门数已用完），重试既不可能成功，
# 又会在服务端留下高频请求记录（有风控风险），所以命中即停。
#
# 查证说明（2026-08-31）：在网页 JS（``选课_files/*.js``，已解码 ``\uXXXX``）、
# i18n 中文语言包（``[27] response_xkres.nju.edu.cn_message.txt``）、
# ``tests/fixtures/`` 与宿主日志 ``logging.log`` 中**均未找到**该类服务端原文。
# 语言包里只有**课程级/人数级**上限文案（换一门课或等人退课即可重试，不属于
# 账户级限选），**刻意不纳入**本列表，避免误伤：
#   index.onlineNumberLimitError = 在线人数超过上限
#   home.maleLimitWarning        = 男生人数超过上限
#   home.femaleLimitWarning      = 女生人数超过上限
#   home.isFullWarning           = 课程已满，无法选课
#
# 因此下列文案为**保守兜底**的同义子串：文案未经真实响应确认，保留扩展点
# （拿到真实文案后直接往元组里追加即可；判定方式为「msg 包含任一子串」）。
# 注意：不要加入裸的「已达上限」——它会误伤「男生人数已达上限」这类课程级限制。
#
# 2026-08-31 追加（用户实测）：
#   - 用户真实遇到「专业报名不得超过1门」类提示（报名不得超过X门），要求与
#     「立即报名」按钮一致：任务自动完成（失败），不再重试；
#   - 「报名不得超过」为实测句式的精确子串；
#   - 「不得超过」为**更宽的兜底**——用户明确要求该句式一律停止（即使它与
#     某些尚未见过的服务端提示冲突，也以用户需求优先）；
#   - 上述追加与既有排除逻辑（人数/性别类上限提示不在停止模式内）经核对
#     **不冲突**：「男生人数超过上限」「在线人数超过上限」「课程已满」均不含
#     「不得超过」子串，仍按普通重试。
LIMIT_STOP_PATTERNS: tuple[str, ...] = (
    "选课数量过多",
    "选课门数过多",
    "选课数量超过",
    "选课门数超过",
    "选课数量已达上限",
    "选课门数已达上限",
    "选课门数上限",
    "超过限选门数",
    "超出限选门数",
    "超过限选数量",
    "超出限选数量",
    "限选门数",
    "超过限选",
    "超出限选",
    "已达限选上限",
    "超过可选门数",
    "超出可选门数",
    "可选门数已达上限",
    "数量过多",
    "报名不得超过",
    "不得超过",
)

# 倒计时日志节流点（剩余秒数落在这些值上才记一条，避免每秒刷屏）
_COUNTDOWN_LOG_MILESTONES = (60, 30, 10, 5, 1)


def is_limit_stop_msg(msg: Any) -> bool:
    """``msg`` 是否命中「选课数量过多」类账户级限选提示。

    空值/非字符串一律返回 ``False``（拿不到文案就不做停止判定，退回普通重试）。
    """
    if not msg:
        return False
    text = str(msg)
    return any(pattern in text for pattern in LIMIT_STOP_PATTERNS)


class TaskState:
    """任务状态常量。"""

    WAITING = "waiting"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    STOPPED = "stopped"


@dataclass
class GrabTask:
    """一个抢课任务：课程参数 + 调度参数 + 运行时状态。"""

    teaching_class_id: str
    #: 任务唯一键（同一课程可创建多个任务）。未显式指定时由 ``__post_init__``
    #: 回退为 ``teaching_class_id``，兼容旧数据与单任务场景。
    task_id: str = ""
    course_name: str = ""
    course_number: str = ""
    course_kind: str = ""
    teaching_class_type: str = ""
    batch_code: str = ""
    is_choose: str = "0"
    begin_time: str = ""
    end_time: str = ""
    delay_min: float = 1.0
    delay_max: float = 2.0
    repeat: int = 100
    # 新建任务默认开启定时开始（2026-08-31 需求）：批次 begin_time 在未来 →
    # 进倒计时；已过 → start() 立即开抢（_dispatch 语义不变）
    use_timed_start: bool = True
    #: 用户是否希望该任务运行（开始/停止意图）：start() 置 True，stop() 置 False。
    #: 与运行时 ``state`` 分离——运行中的任务被停止时，worker 可能还没把 state
    #: 落到 STOPPED，但 ``want_running`` 已即时为 False 并随任务持久化，重启恢复
    #: 时据此判定「原来停止的不要自动开始」。
    want_running: bool = True
    state: str = TaskState.WAITING
    #: 抢课请求次数（每次真正发 volunteer +1；首抢也计入）
    attempts: int = 0
    #: 本轮起始**总请求数**（抢课请求 + 余量检测；start() 重启时置为当前总数）
    attempts_base: int = 0
    #: 余量检测次数（每次真正发起余量查询 +1；开始时的无条件首抢不计）
    seat_checks: int = 0
    last_msg: str = ""

    def __post_init__(self):
        # 任务唯一键回退：未指定 task_id 时用 teaching_class_id（旧数据 / 单任务）
        if not self.task_id:
            self.task_id = self.teaching_class_id

    @property
    def total_requests(self) -> int:
        """总请求数 = 抢课请求（``attempts``）+ 余量检测（``seat_checks``）。"""
        return self.attempts + self.seat_checks

    def should_skip(self) -> bool:
        """已在课表（``is_choose=="1"``）视为已完成，不发起请求。"""
        return self.is_choose == "1"

    # ---- 持久化（按账号存 dict 列表，供重启恢复） ----

    def to_dict(self) -> dict:
        """序列化为可持久化的 dict（全部字段，含运行时计数与状态）。"""
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data) -> Optional["GrabTask"]:
        """从持久化 dict 还原任务；数据损坏 / 缺 teaching_class_id 返回 ``None``。

        类型宽松校正：字符串字段非字符串时转字符串，数值字段转换失败回退默认，
        ``state`` 非法时回退 ``WAITING``。老记录缺字段时用数据类默认值补齐。
        """
        if not isinstance(data, dict):
            return None
        tid = data.get("teaching_class_id")
        if not tid:
            return None
        task = cls(teaching_class_id=str(tid))
        task.task_id = _as_str(data.get("task_id"), "") or task.task_id
        task.course_name = _as_str(data.get("course_name"), "")
        task.course_number = _as_str(data.get("course_number"), "")
        task.course_kind = _as_str(data.get("course_kind"), "")
        task.teaching_class_type = _as_str(data.get("teaching_class_type"), "")
        task.batch_code = _as_str(data.get("batch_code"), "")
        task.is_choose = _as_str(data.get("is_choose"), "0")
        task.begin_time = _as_str(data.get("begin_time"), "")
        task.end_time = _as_str(data.get("end_time"), "")
        task.delay_min = _as_float(data.get("delay_min"), 1.0)
        task.delay_max = _as_float(data.get("delay_max"), 2.0)
        if task.delay_min > task.delay_max:
            task.delay_min, task.delay_max = task.delay_max, task.delay_min
        task.repeat = _as_int(data.get("repeat"), 100)
        task.use_timed_start = _as_bool(data.get("use_timed_start"), True)
        task.want_running = _as_bool(data.get("want_running"), True)
        task.attempts = _as_int(data.get("attempts"), 0)
        task.attempts_base = _as_int(data.get("attempts_base"), 0)
        task.seat_checks = _as_int(data.get("seat_checks"), 0)
        task.last_msg = _as_str(data.get("last_msg"), "")
        state = _as_str(data.get("state"), TaskState.WAITING)
        if state not in (
                TaskState.WAITING, TaskState.RUNNING, TaskState.SUCCESS,
                TaskState.FAILED, TaskState.STOPPED,
        ):
            state = TaskState.WAITING
        task.state = state
        return task


def _as_str(value, default: str = "") -> str:
    if value is None:
        return default
    return value if isinstance(value, str) else str(value)


def _as_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    return default


class _RateLimiter:
    """简易令牌桶：保证全局请求间隔 ≥ min_interval 秒（参考 xk_quick.py）。"""

    def __init__(self, min_interval: float):
        self._min_interval = min_interval
        self._lock = threading.Lock()
        self._last_time = 0.0

    def set_min_interval(self, min_interval: float) -> None:
        """即时更新最小请求间隔（设置页改动后立即生效，无需重启任务）。"""
        with self._lock:
            self._min_interval = max(0.0, float(min_interval))

    def acquire(self) -> float:
        """等待到可发下一个请求，返回实际等待秒数（供日志记录）。"""
        with self._lock:
            now = time.monotonic()
            wait = self._last_time + self._min_interval - now
            if wait > 0:
                time.sleep(wait)
            self._last_time = time.monotonic()
        return max(0.0, wait)


class TaskScheduler(QObject):
    """抢课调度器：管理任务表、并发池、令牌桶、定时开始与停止。"""

    taskStateChanged = Signal(str, str)  # (task_id, state)
    taskProgress = Signal(str, int, int)  # (task_id, attempts, repeat)
    taskSeatCheck = Signal(str, int)  # (task_id, seat_checks)
    taskMessage = Signal(str, str)  # (task_id, msg)
    taskFinished = Signal(str, bool, str)  # (task_id, ok, msg)

    def __init__(
            self,
            client,
            setting=None,
            program=None,
            min_interval: float = MIN_INTERVAL,
    ):
        super().__init__()
        self._client = client
        self._setting = setting
        self._program = program  # 宿主引用（可为 None，测试环境用本地兜底）
        cfg = self._load_config()
        self._max_workers = max(1, int(cfg.get("max_workers", 3)))
        self._qos_backoff_base = float(cfg.get("qos_backoff_base", 3.0))
        self._qos_backoff_max = float(cfg.get("qos_backoff_max", 15.0))
        self._min_interval = max(0.0, float(min_interval))
        # 插件自有线程池：限速/退避会 sleep 阻塞线程，不用宿主池
        self._pool = ThreadPoolExecutor(
            max_workers=self._max_workers, thread_name_prefix="nju-xk-grab"
        )
        self._rate_limiter = _RateLimiter(self._min_interval)
        self._tasks: Dict[str, GrabTask] = {}
        self._stop_events: Dict[str, threading.Event] = {}
        self._submitted: Dict[str, bool] = {}
        self._timers: Dict[str, QTimer] = {}
        self._countdown_targets: Dict[str, datetime] = {}
        #: 每个任务上次已通知/记录的整秒数（50ms 心跳下避免重复刷屏）
        self._countdown_last_seconds: Dict[str, int] = {}
        self._lock = threading.Lock()
        self._shutdown = False

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------

    def _load_config(self) -> dict:
        if self._setting is not None:
            return state.load_scheduler_config(self._setting)
        return dict(core_settings.DEFAULTS["scheduler"])

    def reload_config(self) -> dict:
        """重新读取本地调度配置并**即时应用**（设置页保存后由装配层调用）。

        - ``min_interval``：立即写入令牌桶，后续请求即按新间隔限速；
        - ``qos_backoff_base`` / ``qos_backoff_max``：立即更新，下一次 QoS 退避生效；
        - ``max_workers``：重建插件自有线程池（旧池 ``shutdown(wait=False)``，
          在跑的任务自然跑完，新提交走新池）；
        - ``delay_*`` / ``repeat`` / ``use_timed_start``：属任务级参数，不在此处
          覆盖运行中的任务（由任务卡片 ``paramsChanged`` 即时同步）。

        返回归一化后的配置 dict（便于测试断言）。
        """
        cfg = self._load_config()
        with self._lock:
            self._qos_backoff_base = float(cfg.get("qos_backoff_base", 3.0))
            self._qos_backoff_max = float(cfg.get("qos_backoff_max", 15.0))
            self._min_interval = max(
                0.0, float(cfg.get("min_interval", MIN_INTERVAL))
            )
        self._rate_limiter.set_min_interval(self._min_interval)
        desired = max(1, int(cfg.get("max_workers", 3)))
        if desired != self._max_workers:
            self._recreate_pool(desired)
        logger.info(
            "调度配置已即时重载：并发=%d 最小间隔=%.2fs QoS基数=%.1fs 上限=%.1fs",
            self._max_workers, self._min_interval,
            self._qos_backoff_base, self._qos_backoff_max,
        )
        return cfg

    def _recreate_pool(self, max_workers: int) -> None:
        """重建插件自有线程池（``max_workers`` 动态调整用）。"""
        old_pool = self._pool
        self._max_workers = max(1, int(max_workers))
        self._pool = ThreadPoolExecutor(
            max_workers=self._max_workers, thread_name_prefix="nju-xk-grab"
        )
        if old_pool is not None:
            try:
                old_pool.shutdown(wait=False)
            except Exception as e:  # noqa: BLE001 - 旧池关闭失败不影响新池
                logger.debug("关闭旧线程池失败：%s", e)

    # ------------------------------------------------------------------
    # 任务表管理
    # ------------------------------------------------------------------

    def add_task(self, task: GrabTask, reset: bool = True) -> bool:
        """加入任务表；重复 id 返回 False。

        ``reset=True``（默认，新建任务）：状态与计数归零后从 ``WAITING`` 开始；
        ``reset=False``（重启恢复）：保留任务自带的计数 / 状态 / 消息，仅注册
        停止事件与提交标志，并按现有状态发一次 ``taskStateChanged``。
        """
        if not isinstance(task, GrabTask):
            return False
        tid = task.task_id
        with self._lock:
            if tid in self._tasks:
                return False
            self._tasks[tid] = task
            self._stop_events[tid] = threading.Event()
            self._submitted[tid] = False
        if reset:
            task.state = TaskState.WAITING
            task.want_running = True
            task.attempts = 0
            task.attempts_base = 0
            task.seat_checks = 0
            task.last_msg = ""
        self.taskStateChanged.emit(tid, task.state)
        return True

    def get_task(self, task_id) -> Optional[GrabTask]:
        """按任务唯一键取任务。

        兼容回退：``task_id`` 未命中时，按 ``teaching_class_id`` 返回该课程的
        第一个任务（供仍以 teaching_class_id 查询的调用方/测试使用）。
        """
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None:
                return task
            for candidate in self._tasks.values():
                if candidate.teaching_class_id == task_id:
                    return candidate
            return None

    def tasks(self) -> list:
        with self._lock:
            return list(self._tasks.values())

    def remove(self, task_id) -> bool:
        """停止并移除任务；不存在返回 False。"""
        task = self.get_task(task_id)
        if task is None:
            return False
        key = task.task_id
        self.stop(key)
        with self._lock:
            self._tasks.pop(key, None)
            self._stop_events.pop(key, None)
            self._submitted.pop(key, None)
        self._cancel_timer(key)
        return True

    # ------------------------------------------------------------------
    # 启动 / 停止
    # ------------------------------------------------------------------

    def start(self, task_id) -> bool:
        """启动任务（支持从终态重启：停止后继续 / 失败后重开）。

        边界：
        - 当前时间已过 ``end_time`` → 直接置 ``FAILED``，不发起任何请求；
        - ``use_timed_start`` 且 ``begin_time`` 可解析：未来 → QTimer 倒计时，
          已过期 → 立即开始；不可解析 → 立即开始。

        重启约定：
        - 允许启动：``WAITING``（首次/空闲）、``STOPPED``、``FAILED``；
        - 拒绝：``RUNNING``（已在跑，防重复提交）、``SUCCESS``（已抢到，无需再抢）；
        - 重启时做三件事：清空停止标志 ``_stop_events``、复位 ``_submitted``、
          状态回 ``WAITING`` 并发 ``taskStateChanged``；
        - 重启**保留** ``attempts``（继续计数，不归零），``repeat`` 表示**每轮**
          次数（``attempts_base`` 记录本轮起点）；若要从头开始，调用方应先
          ``remove()`` 再 ``add_task()``。

        返回：``True`` = 已启动/已安排/已判定结束；``False`` = 无法启动。
        """
        task = self.get_task(task_id)
        if task is None:
            return False
        key = task.task_id
        with self._lock:
            state = task.state
            restarted = False
            if state == TaskState.RUNNING or self._submitted.get(key):
                return False
            if state == TaskState.SUCCESS:
                blocked_by_success = True
            else:
                blocked_by_success = False
                restarted = state in (TaskState.STOPPED, TaskState.FAILED)
                if restarted:
                    # 终态重启：清空停止标志，否则新一轮会立刻退出
                    event = self._stop_events.get(key)
                    if event is not None:
                        event.clear()
                    task.attempts_base = task.total_requests
                    task.state = TaskState.WAITING
                # 用户意图：开始/继续 → 希望运行（与运行时 state 分离，供持久化）
                task.want_running = True
                self._submitted[key] = True
        if blocked_by_success:
            self.taskMessage.emit(key, "任务已成功，无需再抢")
            return False
        if restarted:
            self.taskStateChanged.emit(key, TaskState.WAITING)
        return self._dispatch(task)

    def _dispatch(self, task: GrabTask) -> bool:
        """按任务当前参数决定「直接失败 / 倒计时 / 立即提交」。

        供 ``start()`` 与 ``set_timed_start()`` 共用，保证两条路径的判定一致。
        """
        # 时间窗边界：批次已结束 → 直接失败，不发起请求
        end_dt = self._parse_time(task.end_time)
        if end_dt is not None and time.time() > end_dt.timestamp():
            logger.warning(
                "任务失败: tid=%s 累计尝试=%d 原因=该批次已结束(end=%s)",
                task.teaching_class_id, task.attempts, task.end_time,
            )
            self._finish(task, TaskState.FAILED, False, "该批次已结束")
            return True

        # 定时开始
        if task.use_timed_start:
            begin_dt = self._parse_time(task.begin_time)
            if begin_dt is not None:
                if time.time() >= begin_dt.timestamp():
                    self._submit(task)
                else:
                    self._start_countdown(task, begin_dt)
                return True

        self._submit(task)
        return True

    def start_all(self) -> int:
        """启动所有**空闲**任务；已在跑/已终态的跳过（重启是显式单任务动作）。"""
        started = 0
        for tid in list(self._tasks.keys()):
            task = self.get_task(tid)
            if task is None or task.state != TaskState.WAITING:
                continue
            if self.start(tid):
                started += 1
        return started

    def stop(self, task_id) -> bool:
        """置停止标志；任务在下次尝试前检查并退出（不强杀线程）。"""
        task = self.get_task(task_id)
        if task is None:
            return False
        key = task.task_id
        event = self._stop_events.get(key)
        if event is not None:
            event.set()
        self._cancel_timer(key)
        with self._lock:
            waiting = task.state == TaskState.WAITING
            # 用户意图：停止 → 不希望运行（即时持久化，worker 是否已到 STOPPED
            # 都不影响「重启后不自动开始」的判定）
            task.want_running = False
        if waiting:
            # 尚未提交（倒计时中）：直接置 STOPPED
            logger.info(
                "任务停止: tid=%s 累计尝试=%d 原因=倒计时中收到停止信号",
                key, task.attempts,
            )
            self._finish(task, TaskState.STOPPED, False, "已停止")
        return True

    def stop_all(self):
        for tid in list(self._tasks.keys()):
            self.stop(tid)

    # ------------------------------------------------------------------
    # 即时生效的参数更新（供 UI 直接调用，无需重新点「开始」）
    # ------------------------------------------------------------------

    def set_timed_start(self, task_id, enabled: bool) -> bool:
        """即时切换「定时开始」开关（UI 开关切换后无需重新点「开始」）。

        ``enabled=True``：
        - 任务**运行中** → 只保存设置，不打断当前轮次，返回 True 并提示
          「任务运行中，定时设置已保存，下次启动生效」；
        - 任务**空闲**（WAITING/STOPPED/FAILED）→ ``begin_time`` 可解析且在
          未来则取消旧定时器并立即进入倒计时（提示「将在 N 秒后开始」），
          已过期或不可解析则立即提交开抢；
        - 任务已 ``SUCCESS`` → 返回 False（已抢到，无需再抢）。

        ``enabled=False``：
        - 正在**倒计时**（尚未提交）→ 取消定时器、复位提交标志，状态回到
          ``WAITING``，提示「已取消定时，等待手动开始」；
        - 任务**运行中** → 不打断，继续抢，返回 True。

        全程持 ``self._lock`` 读写状态，且复用 ``_submitted`` 保证不重复提交。
        """
        task = self.get_task(task_id)
        if task is None:
            return False
        key = task.task_id
        enabled = bool(enabled)
        with self._lock:
            task.use_timed_start = enabled
            state = task.state
            submitted = bool(self._submitted.get(key))
            counting_down = (
                    state == TaskState.WAITING
                    and submitted
                    and key in self._timers
            )

        if not enabled:
            if counting_down:
                with self._lock:
                    self._submitted[key] = False
                self._cancel_timer(key)
                self.taskMessage.emit(key, "已取消定时，等待手动开始")
            return True

        if state == TaskState.RUNNING:
            self.taskMessage.emit(
                key, "任务运行中，定时设置已保存，下次启动生效"
            )
            return True
        if state == TaskState.SUCCESS:
            self.taskMessage.emit(key, "任务已成功，无需再抢")
            return False

        begin_dt = self._parse_time(task.begin_time)
        future = begin_dt is not None and time.time() < begin_dt.timestamp()
        if counting_down:
            # 已在倒计时：先撤旧定时器，再按（可能刚更新的）begin_time 重新判定
            self._cancel_timer(key)
            if future:
                self._announce_countdown(key, begin_dt)
            return self._dispatch(task)
        if future:
            self._announce_countdown(key, begin_dt)
        return self.start(key)

    # 允许 set_task_params 即时更新的字段
    _UPDATABLE_PARAMS = (
        "delay_min", "delay_max", "repeat", "use_timed_start", "begin_time",
    )

    def set_task_params(self, task_id, **params) -> bool:
        """即时更新任务参数（运行中/等待中都可调，下一次尝试即生效）。

        支持：``delay_min`` / ``delay_max`` / ``repeat`` / ``use_timed_start`` /
        ``begin_time``。非法值（负数、非数字）忽略；``delay_min > delay_max``
        时自动交换。未知键忽略。任务不存在返回 False。

        注意：``use_timed_start`` 这里只写值；若需要「开关即时生效」的调度语义
        （进入/取消倒计时），请调用 :meth:`set_timed_start`。
        ``begin_time`` 改动后，若任务正处于倒计时（尚未提交），会立即按新时间
        重新排定（未来 → 重新倒计时；已到/已过 → 立即提交开抢）。
        """
        task = self.get_task(task_id)
        if task is None:
            return False
        with self._lock:
            for key in self._UPDATABLE_PARAMS:
                if key not in params:
                    continue
                value = self._coerce_param(key, params[key])
                if value is None:
                    continue
                setattr(task, key, value)
            if task.delay_min > task.delay_max:
                task.delay_min, task.delay_max = task.delay_max, task.delay_min
        if "begin_time" in params:
            self._reschedule_if_counting_down(task)
        return True

    def _reschedule_if_counting_down(self, task: GrabTask) -> None:
        """begin_time 变更后：若任务正在倒计时（尚未提交）则按新时间重排。

        - 未来 → ``_dispatch`` 重新进入倒计时；
        - 已到/已过 → ``_dispatch`` 立即提交开抢。
        未在倒计时（未开始 / 运行中 / 已终态）时不做任何调度动作。
        """
        key = task.task_id
        with self._lock:
            counting_down = (
                    task.state == TaskState.WAITING
                    and bool(self._submitted.get(key))
                    and key in self._timers
            )
        if counting_down and task.use_timed_start:
            self._cancel_timer(key)
            self._dispatch(task)

    @staticmethod
    def _coerce_param(key: str, value):
        """把外部传入的参数值规整为字段类型；非法返回 ``None``（忽略）。"""
        if key in ("delay_min", "delay_max"):
            try:
                number = float(value)
            except (TypeError, ValueError):
                return None
            return number if number >= 0 else None
        if key == "repeat":
            try:
                number = int(value)
            except (TypeError, ValueError):
                return None
            return number if number >= 0 else None
        if key == "use_timed_start":
            return bool(value)
        if key == "begin_time":
            return "" if value is None else str(value)
        return None

    def shutdown(self):
        """停止所有任务并关闭线程池（供 addonDelete 调用）。"""
        self._shutdown = True
        for tid in list(self._tasks.keys()):
            event = self._stop_events.get(tid)
            if event is not None:
                event.set()
            self._cancel_timer(tid)
        self._pool.shutdown(wait=False)

    # ------------------------------------------------------------------
    # 定时开始（QTimer 50ms 心跳）
    # ------------------------------------------------------------------

    def _start_countdown(self, task: GrabTask, begin_dt: datetime):
        tid = task.task_id
        if QCoreApplication.instance() is None:
            # 无事件循环（纯测试/无 Qt 宿主）：退化为立即开始
            self._submit(task)
            return
        self._cancel_timer(tid)
        timer = QTimer(self)
        timer.setInterval(50)
        timer.timeout.connect(lambda: self._on_countdown_tick(tid))
        with self._lock:
            self._timers[tid] = timer
            self._countdown_targets[tid] = begin_dt
        logger.info(
            "倒计时开始: tid=%s 目标=%s 剩余=%ds",
            tid, begin_dt.strftime("%Y-%m-%d %H:%M:%S"),
            max(0, int(begin_dt.timestamp() - time.time())),
        )
        timer.start()
        self._on_countdown_tick(tid)

    def _on_countdown_tick(self, tid: str):
        task = self.get_task(tid)
        if task is None:
            self._cancel_timer(tid)
            return
        if self._is_stopped(tid):
            self._cancel_timer(tid)
            self._finish(task, TaskState.STOPPED, False, "已停止")
            return
        target = self._countdown_targets.get(tid)
        if target is None:
            self._cancel_timer(tid)
            return
        remaining = target.timestamp() - time.time()
        if remaining <= 0:
            logger.info("倒计时结束，立即提交开抢: tid=%s", tid)
            self._cancel_timer(tid)
            # 到点后（提交）→ 真正发出第一次请求之间，可能依次出现这些延时：
            #   [延时1] _submit 线程池排队（3 个 worker 全忙时）
            #   [延时2] _do_attempt 全局令牌桶 min_interval（默认 0.35s）
            #   [延时3] 首次跳过余量检测；之后的尝试才有余量检测 + 0.5~1.0s 随机等
            #   [延时4] 入队后 poll_result 轮询间隔 1.0s（最多 10 次）
            #   [延时5] 两次尝试之间 delay_min~delay_max（默认 1~2s）/ QoS 退避
            self._submit(task)
            return
        # 倒计时期间批次结束
        end_dt = self._parse_time(task.end_time)
        if end_dt is not None and time.time() > end_dt.timestamp():
            logger.warning("倒计时期间批次已结束: tid=%s end=%s", tid, task.end_time)
            self._cancel_timer(tid)
            self._finish(task, TaskState.FAILED, False, "该批次已结束")
            return
        # 节流：50ms 心跳下同一整秒会 tick 多次，仅在整秒变化时记录/通知，
        # 避免日志与 UI 信号刷屏（里程碑秒数也因此只记一条）。
        seconds_left = int(remaining)
        if self._countdown_last_seconds.get(tid) != seconds_left:
            self._countdown_last_seconds[tid] = seconds_left
            if seconds_left in _COUNTDOWN_LOG_MILESTONES:
                logger.info("倒计时: tid=%s 剩余=%ds", tid, seconds_left)
            self.taskMessage.emit(tid, f"倒计时 {seconds_left}s")

    def _announce_countdown(self, tid: str, begin_dt: datetime):
        """进入倒计时前发一条中文提示（UI 直接展示）。"""
        remaining = max(0, int(begin_dt.timestamp() - time.time()))
        self.taskMessage.emit(tid, f"将在 {remaining} 秒后开始")

    def _cancel_timer(self, tid: str):
        with self._lock:
            timer = self._timers.pop(tid, None)
            self._countdown_targets.pop(tid, None)
            self._countdown_last_seconds.pop(tid, None)
        if timer is not None:
            timer.stop()
            timer.deleteLater()

    # ------------------------------------------------------------------
    # 工作线程
    # ------------------------------------------------------------------

    def _submit(self, task: GrabTask):
        if self._shutdown:
            return
        # [延时1] 插件自有线程池排队：max_workers（默认 3）全忙时，任务在此等待
        # 空闲线程，等待时间不确定。
        self._pool.submit(self._run_task, task)

    def _run_task(self, task: GrabTask):
        try:
            self._run_task_inner(task)
        except Exception as e:
            task.last_msg = f"任务异常: {e}"
            logger.exception(
                "任务未捕获异常: tid=%s 累计尝试=%d 异常=%s",
                task.task_id, task.attempts, e,
            )
            self._finish(task, TaskState.FAILED, False, task.last_msg)

    def _run_task_inner(self, task: GrabTask):
        tid = task.task_id
        self._set_state(task, TaskState.RUNNING)
        logger.info(
            "任务启动: tid=%s 课程=%s 课程类型=%s 教学班类型=%s 批次码=%s "
            "定时开始=%s 重复次数=%s",
            tid, task.course_name or "-", task.course_kind or "-",
                 task.teaching_class_type or "-", task.batch_code or "-",
            bool(task.use_timed_start), task.repeat,
        )
        qos_hit_count = 0
        # 开始任务时**先无条件发一次抢课申请**（跳过余量检测）：抽课（随机分配）
        # 的报名靠这一次请求完成，抢课课程也借此立即抢一次；之后进入循环按余量
        # 检测 + 重试的抢课逻辑继续。两种模式因此共用同一套逻辑，无需预先判断。
        first_attempt = True
        while True:
            # 停止检查（每次尝试前）
            if self._is_stopped(tid):
                logger.info(
                    "任务停止: tid=%s 累计尝试=%d 原因=收到停止信号",
                    tid, task.attempts,
                )
                self._finish(task, TaskState.STOPPED, False, "已停止")
                return
            # 已在课表检查
            if task.should_skip():
                logger.info(
                    "任务结束: tid=%s 累计尝试=%d 结果=已在课表中，跳过请求",
                    tid, task.attempts,
                )
                self._finish(task, TaskState.SUCCESS, True, "已在课表中")
                return
            # 重复次数检查（repeat 表示「每轮」**总请求数**上限：抢课请求 +
            # 余量检测；attempts_base 为本轮起点总请求数）
            if (task.repeat > 0
                    and task.total_requests - task.attempts_base >= task.repeat):
                logger.warning(
                    "任务失败: tid=%s 累计总请求=%d 原因=已达最大尝试次数(%d)",
                    tid, task.total_requests, task.repeat,
                )
                self._finish(task, TaskState.FAILED, False, "已达最大尝试次数")
                return

            before_total = task.total_requests
            outcome, msg = self._do_attempt(task, skip_seat_check=first_attempt)
            first_attempt = False
            if outcome not in ("stopped", "wait"):
                task.attempts += 1
            # 本轮只要产生了新请求（抢课或余量检测）就刷新进度
            if task.total_requests != before_total:
                self.taskProgress.emit(tid, task.attempts, task.repeat)
            logger.debug(
                "尝试结束: tid=%s 累计抢课=%d 累计检测=%d 结果=%s msg=%s",
                tid, task.attempts, task.seat_checks, outcome, msg,
            )

            if outcome == "success":
                logger.info(
                    "任务成功: tid=%s 累计尝试=%d msg=%s", tid, task.attempts, msg,
                )
                self._finish(task, TaskState.SUCCESS, True, msg)
                return
            if outcome == "failed":
                logger.warning(
                    "任务失败: tid=%s 累计尝试=%d 原因=%s", tid, task.attempts, msg,
                )
                self._finish(task, TaskState.FAILED, False, msg)
                return
            if outcome == "stopped":
                logger.info(
                    "任务停止: tid=%s 累计尝试=%d 原因=%s", tid, task.attempts, msg,
                )
                self._finish(task, TaskState.STOPPED, False, msg)
                return

            # wait / retry / qos → 决定间隔
            # [延时5] 两次尝试之间的间隔：正常/无余量为 delay_min~delay_max
            # （默认 1~2s）；QoS 为指数退避 qos_backoff_base×2^n（上限 qos_backoff_max，
            # 默认 3s→15s）再加 0~30% 抖动。以下三处 _sleep_interruptible 即延时点。
            if outcome == "wait":
                # 先到先得：当前无剩余名额。未发请求、**不计尝试次数**，
                # 延迟后继续检测（不受 repeat 限制，直到出现余量或用户停止）。
                qos_hit_count = max(0, qos_hit_count - 1)
                delay = random.uniform(
                    max(0.0, float(task.delay_min)),
                    max(0.0, float(task.delay_max)),
                )
                logger.debug("先到先得无余量，等待: tid=%s 计划 sleep=%.2fs", tid, delay)
                self._sleep_interruptible(tid, delay)
            elif outcome == "qos":
                qos_hit_count += 1
                backoff = min(
                    self._qos_backoff_base * (2 ** (qos_hit_count - 1)),
                    self._qos_backoff_max,
                )
                jitter = random.uniform(0, backoff * 0.3)
                delay = backoff + jitter
                logger.warning(
                    "服务器繁忙(QoS): tid=%s 连续命中=%d 退避=%.1fs(上限%.1fs)",
                    tid, qos_hit_count, delay, self._qos_backoff_max,
                )
                self.taskMessage.emit(tid, f"服务器繁忙，退避 {delay:.1f}s")
                self._sleep_interruptible(tid, delay)
            else:
                qos_hit_count = max(0, qos_hit_count - 1)  # 成功后逐步恢复
                delay = random.uniform(
                    max(0.0, float(task.delay_min)),
                    max(0.0, float(task.delay_max)),
                )
                logger.debug("正常间隔: tid=%s 计划 sleep=%.2fs", tid, delay)
                self._sleep_interruptible(tid, delay)

    def _do_attempt(self, task: GrabTask, allow_relogin: bool = True,
                    skip_seat_check: bool = False):
        """执行一次尝试，返回 (outcome, msg)。

        outcome: ``"success"`` / ``"failed"`` / ``"stopped"`` / ``"retry"`` /
        ``"qos"`` / ``"wait"``
        （``"wait"`` = 当前无剩余名额，未发请求、不计尝试次数）。

        ``skip_seat_check=True`` 时跳过余量检测直接发请求 —— 用于任务开始的
        第一次无条件申请（抽课报名靠它完成；抢课课程也借此立即抢一次）。
        """
        tid = task.task_id
        attempt_no = task.attempts + 1
        # [延时2] 全局令牌桶限速：距上一次任意请求不足 min_interval（默认 0.35s）
        # 时在此阻塞，保证请求节奏不超速。
        waited = self._rate_limiter.acquire()
        logger.debug(
            "限速等待: tid=%s 第%d次尝试 等待=%.3fs", tid, attempt_no, waited,
        )
        if self._is_stopped(tid):
            logger.debug("限速等待后检测到停止标志: tid=%s 第%d次尝试", tid, attempt_no)
            return "stopped", "已停止"

        # 余量检测：发请求前实时检测剩余名额，无余量则不发请求（等待下一轮）。
        # 开始任务的第一次尝试跳过该检测（无条件发一次申请）。
        if not skip_seat_check:
            # 记录余量检测次数（仅统计真正发起查询的情况，供任务卡片展示）
            if task.course_number:
                task.seat_checks += 1
                self.taskSeatCheck.emit(tid, task.seat_checks)
            seats = self._refresh_seats(task)
            if seats is not None and seats <= 0:
                task.last_msg = "暂无剩余名额，等待中"
                logger.info(
                    "无余量: tid=%s 第%d次尝试", tid, attempt_no,
                )
                self.taskMessage.emit(tid, task.last_msg)
                return "wait", task.last_msg
            if seats is not None:
                # [延时3] 发现余量：随机等待 0.5~1.0s 再抢（不用统一延迟数值），
                # 避免固定请求节奏被识别。
                delay = random.uniform(SEAT_FOUND_DELAY_MIN, SEAT_FOUND_DELAY_MAX)
                logger.debug(
                    "发现余量=%d，随机等待 %.2fs 后抢课: tid=%s 第%d次尝试",
                    seats, delay, tid, attempt_no,
                )
                self._sleep_interruptible(tid, delay)
                if self._is_stopped(tid):
                    return "stopped", "已停止"
            if task.course_number:
                # 余量查询已消耗一次请求：再取一次令牌，保证 volunteer 与
                # 查询之间间隔 ≥ min_interval（限速不因多一次查询而漏算）
                self._rate_limiter.acquire()
                if self._is_stopped(tid):
                    return "stopped", "已停止"

        logger.debug("调用 volunteer: tid=%s 第%d次尝试", tid, attempt_no)
        try:
            resp = self._client.volunteer(
                teaching_class_id=task.teaching_class_id,
                course_kind=task.course_kind,
                teaching_class_type=task.teaching_class_type,
                batch_code=task.batch_code,
            )
        except Exception as e:
            task.last_msg = f"网络异常: {e}"
            logger.warning(
                "volunteer 异常: tid=%s 第%d次尝试 异常=%s", tid, attempt_no, e,
            )
            self.taskMessage.emit(tid, task.last_msg)
            return "qos", task.last_msg

        # 会话失效 → 自动重新登录一次后立即重试本次尝试（不消耗额外延迟）
        if self._client.is_session_expired(resp):
            logger.warning("会话失效: tid=%s 第%d次尝试", tid, attempt_no)
            if not allow_relogin:
                task.last_msg = "会话失效，重登后仍失效"
                logger.warning("重登后会话仍失效: tid=%s", tid)
                self.taskMessage.emit(tid, task.last_msg)
                return "retry", task.last_msg
            self.taskMessage.emit(tid, "会话失效，正在重新登录...")
            ok, msg = self._relogin()
            if not ok:
                task.last_msg = f"重新登录失败: {msg}"
                logger.error("重新登录失败: tid=%s 原因=%s", tid, msg)
                self.taskMessage.emit(tid, task.last_msg)
                return "failed", task.last_msg
            logger.info("重新登录成功: tid=%s，立即重试本次尝试", tid)
            self.taskMessage.emit(tid, "重新登录成功，立即重试")
            return self._do_attempt(task, allow_relogin=False)

        if not isinstance(resp, dict):
            task.last_msg = f"响应格式异常: {resp!r}"
            logger.warning("响应格式异常: tid=%s resp=%r", tid, resp)
            self.taskMessage.emit(tid, task.last_msg)
            return "retry", task.last_msg

        code = str(resp.get("code", ""))
        msg = str(resp.get("msg", ""))
        logger.info(
            "volunteer 响应: tid=%s 第%d次尝试 code=%s msg=%s",
            tid, attempt_no, code, msg,
        )

        # 账户级限选（「选课数量过多」类）→ 立即终态，不再重试。
        # 判定位置：会话失效重登之后、QoS 退避/正常重试之前——既不是会话问题，
        # 也不是临时繁忙，重试无意义且可能触发风控。
        if is_limit_stop_msg(msg):
            logger.warning(
                "检测到限选类提示，立即停止: tid=%s 第%d次尝试 msg=%s",
                tid, attempt_no, msg,
            )
            task.last_msg = msg
            self.taskMessage.emit(tid, msg)
            return "failed", msg

        if code == "1":
            # volunteer.do 返回 code="1" 只表示已入队，需轮询真实结果
            logger.debug("已入队，开始轮询: tid=%s 第%d次尝试", tid, attempt_no)
            try:
                # [延时4] 轮询 studentstatus.do：code="0"（处理中）时每 interval
                # （默认 1.0s）轮询一次，最多 max_attempts（默认 10）次 → 最长约 10s。
                poll = self._client.poll_result(teaching_class_id=task.teaching_class_id)
            except Exception as e:
                task.last_msg = f"轮询异常: {e}"
                logger.warning("轮询异常: tid=%s 异常=%s", tid, e)
                self.taskMessage.emit(tid, task.last_msg)
                return "retry", task.last_msg
            poll_code = str(poll.get("code", "")) if isinstance(poll, dict) else ""
            poll_msg = str(poll.get("msg", "")) if isinstance(poll, dict) else ""
            logger.info(
                "轮询结果: tid=%s 第%d次尝试 code=%s msg=%s",
                tid, attempt_no, poll_code, poll_msg,
            )
            # 轮询结果里的限选文案同样立即停止（服务端常在异步结果里才给出原因）
            if is_limit_stop_msg(poll_msg):
                logger.warning(
                    "检测到限选类提示，立即停止: tid=%s 轮询 msg=%s", tid, poll_msg,
                )
                task.last_msg = poll_msg
                self.taskMessage.emit(tid, poll_msg)
                return "failed", poll_msg
            if poll_code == "1":
                task.last_msg = poll_msg or "选课成功"
                logger.info("轮询确认选课成功: tid=%s msg=%s", tid, task.last_msg)
                return "success", task.last_msg
            if poll_code == "-1":
                task.last_msg = f"选课失败: {poll_msg}"
                logger.info("轮询判定选课失败: tid=%s msg=%s", tid, poll_msg)
                self.taskMessage.emit(tid, task.last_msg)
                return "retry", task.last_msg
            if poll_code == "timeout":
                task.last_msg = "未能确认结果"
                logger.warning("轮询超时，未能确认结果: tid=%s", tid)
                self.taskMessage.emit(tid, task.last_msg)
                return "retry", task.last_msg
            task.last_msg = f"轮询未知状态: code={poll_code}"
            logger.warning("轮询未知状态: tid=%s code=%s", tid, poll_code)
            self.taskMessage.emit(tid, task.last_msg)
            return "retry", task.last_msg

        if "NullPointer" in msg:
            task.last_msg = "服务器繁忙"
            logger.warning("服务器繁忙(NullPointer): tid=%s 第%d次尝试", tid, attempt_no)
            self.taskMessage.emit(tid, task.last_msg)
            return "qos", task.last_msg

        task.last_msg = msg or f"返回 code={code}"
        logger.debug(
            "本次尝试未成功，准备重试: tid=%s 第%d次尝试 code=%s msg=%s",
            tid, attempt_no, code, task.last_msg,
        )
        self.taskMessage.emit(tid, task.last_msg)
        return "retry", task.last_msg

    def _refresh_seats(self, task: GrabTask) -> Optional[int]:
        """先到先得：用课程号反查该教学班最新剩余名额；无法确定返回 ``None``。

        - 未记录课程号（老收藏记录）→ ``None``（无法反查，放行请求）；
        - 查询/解析失败、未找到该教学班 → ``None``（保守放行，避免漏抢）；
        - 命中且 ``isFull=="1"`` → ``0``；否则 ``容量 - 已选``（可能为负）。
        """
        course_number = task.course_number
        if not course_number:
            return None
        try:
            rows, _is_last = self._client.fetch_courses(
                batch_code=task.batch_code,
                teaching_class_type=task.teaching_class_type,
                course_kind=task.course_kind,
                query_content=course_number,
                page_number=0,
                page_size=50,
            )
        except Exception as e:  # noqa: BLE001 - 查询失败保守放行
            logger.warning(
                "先到先得余量查询失败: tid=%s 异常=%s",
                task.teaching_class_id, e,
            )
            return None
        for course in models.parse_course_rows(
                rows, task.teaching_class_type, task.course_kind, task.batch_code):
            if course.teaching_class_id != task.teaching_class_id:
                continue
            if course.is_full == "1":
                return 0
            return models.remaining_seats(course)
        return None

    def _relogin(self):
        """凭据从 ``state.load_account(setting)`` 取，重新登录一次。"""
        if self._setting is None:
            return False, "无凭据（setting 为空）"
        user, pwd = state.load_account(self._setting)
        if not user or not pwd:
            return False, "未配置账号"
        try:
            return self._client.login(user, pwd)
        except Exception as e:
            return False, f"登录异常: {e}"

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------

    def _set_state(self, task: GrabTask, new_state: str):
        with self._lock:
            task.state = new_state
        self.taskStateChanged.emit(task.task_id, new_state)

    def _finish(self, task: GrabTask, state: str, ok: bool, msg: str):
        """置终态并通知；幂等（已终态则忽略，避免重复通知）。"""
        with self._lock:
            if task.state in (TaskState.SUCCESS, TaskState.FAILED, TaskState.STOPPED):
                logger.debug(
                    "终态已存在，忽略重复通知: tid=%s 当前=%s 忽略=%s msg=%s",
                    task.task_id, task.state, state, msg,
                )
                return
            task.state = state
            task.last_msg = msg
            self._submitted[task.task_id] = False
        logger.debug(
            "置终态: tid=%s state=%s ok=%s 累计尝试=%d msg=%s",
            task.task_id, state, ok, task.attempts, msg,
        )
        self.taskStateChanged.emit(task.task_id, state)
        self.taskFinished.emit(task.task_id, ok, msg)

    def _is_stopped(self, tid: str) -> bool:
        event = self._stop_events.get(tid)
        return event is not None and event.is_set()

    def _sleep_interruptible(self, tid: str, seconds: float) -> float:
        """可被 ``stop()`` 打断的睡眠：停止标志置位时立即返回实际睡眠秒数。"""
        start = time.monotonic()
        event = self._stop_events.get(tid)
        if event is not None:
            event.wait(seconds)
        else:
            time.sleep(seconds)
        elapsed = time.monotonic() - start
        logger.debug(
            "间隔等待结束: tid=%s 计划=%.2fs 实际=%.2fs", tid, seconds, elapsed,
        )
        return elapsed

    @staticmethod
    def _parse_time(text: str) -> Optional[datetime]:
        if not text:
            return None
        try:
            return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            return None
