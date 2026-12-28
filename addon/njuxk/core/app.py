"""应用装配层（计划 todo 16）：调度器 ↔ 任务页 ↔ 课程页 ↔ 收藏页 的信号接线。

职责：
- 持有共享 ``client`` / ``scheduler`` 与三个页面（``course_page`` /
  ``favorites_page`` / ``task_page``）；
- 把页面信号（抢课 / 收藏 / 任务控制）接到调度器与本地收藏；
- 把调度器信号（状态 / 进度 / 消息 / 完成）接到任务卡片与 InfoBar；
- **即时生效**：任务卡片的「定时开始」开关与「延迟/重复次数」参数改动直连
  ``scheduler.set_timed_start`` / ``scheduler.set_task_params``，不经过 ``start()``，
  切换/改动即生效；
- **状态驱动按钮**：``taskStateChanged`` 除更新状态文本外，还调
  ``TaskCard.apply_state`` 同步「开始/继续」与「停止」的可用性与文案；
- **收藏实时同步**：收藏切换 / 清空收藏 / 清空任务后都调
  ``CoursePage.refresh_favorite_badges()``，使选课页徽标与本地收藏集一致；
- **同课程多任务**：任务唯一键 ``task_id``（``teaching_class_id#随机后缀``），
  重复点「加入抢课」即新增独立任务；任务卡「开始时间」可自定义（默认平台批次
  开始时间，严格校验不早于当前、不晚于批次结束），改动即时重排倒计时；某任务
  成功后自动停止同课程其余任务；
- **账号数据（收藏 / 任务按学号绑定 + 任务持久化）**：登录成功后
  ``load_account_data`` 写入当前学号并加载该账号的收藏与抢课任务；任务增删 /
  状态迁移 / 参数改动即时落盘（进度计数节流），重启后 ``_restore_tasks``
  恢复任务卡片与调度器任务，运行中的任务自动继续；退出登录 / 切号先
  ``_suspend_tasks`` 按旧账号落盘再清空，账号之间互不影响；
- **立即报名（单次）**：课程卡「立即报名」→ ``enrollRequested`` → 提交一次
  ``volunteer.do``（会话失效自动重登一次并重试一次），结果经 ``enrollFinished``
  回主线程弹 InfoBar；``self._enrolling`` 防重复点击；
- **退选（带二次确认）**：课程卡/收藏卡「退选」→ ``dropRequested`` → 主线程弹
  ``MessageBox`` 二次确认 → 工作线程 ``delete_volunteer`` + ``poll_result(op_type="0")``
  （退课轮询用 ``type="0"``，报名才是 ``"1"``）→ 结果经 ``dropFinished`` 回主线程
  弹 InfoBar 并刷新列表；``self._dropping`` 防重复点击；
- **登录态编排**：登录卡（``MainPage`` 登录层）登录成功 → 切页签层 + 账号按钮 +
  课程页加载批次；启动自动登录（本地存了账号密码 → 工作线程完整登录一次）也由
  本层编排（``start_auto_login``），UI 反馈经 ``main_page``；
- **账号菜单（MainPage 顶栏）**：退出登录 → 工作线程 ``client.logout()`` → 清会话
  （**账号记录保留**）→ 课程页清空 + 切回登录层；
- **设置页**：MainPage 顶栏「设置」按钮（账号按钮右侧，未登录也可见）→
  ``SettingsDialog``（``ui.settings``）编辑全局默认调度配置（新建任务默认值 +
  调度器参数，本地读写无网络请求）；
- **提示挂插件页**：跨页 InfoBar / 确认框一律挂 ``main_page``
  （``_info_parent``），绝不挂宿主主窗口；MainPage 未创建时（纯装配层测试）
  退回任务页自身；
- **关闭时自动退出登录**（三层保障，见 ``logout_on_exit``）：``addonDelete()`` /
  ``QApplication.aboutToQuit`` / 宿主主窗口 ``Close`` 事件过滤器。串行两步
  ``logout.do`` → ``authlogout.do``（``client.logout()`` 已封装），**不调用 CAS
  登出**；只清会话、保留本地账号密码（留给下次自动登录）；短超时 + 全异常兜底，
  任何异常都不得阻止关闭；
- ``shutdown()`` 供 ``addonDelete`` 调用（内含退出登录）。

线程约定：
- 调度器工作线程 → UI 只经 ``pyqtSignal`` 回主线程，严禁直接操作 QWidget；
- 本层所有 ``_on_*`` 槽都在**主线程**执行（跨线程信号自动排队到接收者线程）；
- 收藏纯本地（``core.state``，以 ``teaching_class_id`` 为唯一键），严禁调用
  任何服务端收藏接口（favorite.do / queryfavorite.do）。
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields

from qtpy.QtCore import QEvent, QObject, Qt, Signal
from qtpy.QtWidgets import QApplication, QWidget

from qfluentwidgets import InfoBar, InfoBarPosition, MessageBox

from ..api import models
from ..api.client import XkClient
from . import state
from .ratings import RatingsStore
from .scheduler import GrabTask, TaskScheduler, TaskState
from .settings import DEFAULTS, get_scheduler_config
from ..ui.course import CoursePage
from ..ui.favorites import FavoritesPage
from ..ui.results import CourseResultPage
from ..ui.settings import SettingsDialog
from ..ui.tasks import TaskPage
from ..ui.timetable import TimetablePage

# 调度器状态 → 任务卡片状态文案（与 ui/tasks.py 的 clear_finished 判定一致）
_STATE_TEXT = {
    TaskState.WAITING: "等待中",
    TaskState.RUNNING: "运行中",
    TaskState.SUCCESS: "成功",
    TaskState.FAILED: "失败",
    TaskState.STOPPED: "已停止",
}

# 关闭时退出登录的最长等待（秒）：关闭流程不能被网络拖住
_LOGOUT_TIMEOUT = 3.0

# 一键清空：等待运行中任务停止的最长时间（秒）。stop_all() 后，运行中的
# worker 会在当前尝试结束后的下一个停止检查点退出（此时停止事件仍挂在
# 调度器任务表上，必须先等它停止再 remove，否则事件被 pop、worker 永远
# 看不到停止标志而无限重试）；超过该时长则照常移除（与单任务「移除」
# 按钮的既有语义一致，清空流程不被卡死的网络请求拖住）。
_CLEAR_ALL_STOP_TIMEOUT = 5.0


class _CloseEventFilter(QObject):
    """宿主主窗口 ``Close`` 事件过滤器（插件自装，不改宿主源码）。

    宿主 ``MainWindow.closeEvent`` 会 ``QCloseEvent.ignore()``，然后按全局设置
    ``hideWhenClose`` 二选一：为真 → 只 ``hide()``（缩到托盘，进程还在，不能登出）；
    为假 → ``program.close()``（真的退出，此时必须登出，否则占用服务端登录会话）。

    因此这里只在「关闭即退出」时触发登出，并且**始终返回 False**（不拦截事件），
    保证宿主自己的关闭逻辑照常执行。
    """

    def __init__(self, setting, callback, parent=None):
        super().__init__(parent)
        self._setting = setting
        self._callback = callback

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 回调命名
        if event.type() == QEvent.Type.Close:
            try:
                if not self._hide_when_close():
                    self._callback()
            except Exception:
                # 关闭流程里任何异常都不得冒泡（会打断宿主关闭）
                logging.exception("关闭时退出登录失败")
        return False

    def _hide_when_close(self) -> bool:
        """读取宿主全局设置 ``hideWhenClose``（非插件命名空间）。"""
        setting = self._setting
        if setting is None:
            return False
        try:
            return bool(setting.read("hideWhenClose", use_addon_path=False))
        except TypeError:
            # 老 setting 代理不支持 use_addon_path 关键字
            return bool(setting.read("hideWhenClose"))


class XkApp(QObject):
    """应用装配层：把调度器与三个页面接线成完整应用。

    构造参数：
        setting —— 本地设置（AddonSettingProxy 或测试 stub）；
        program —— 宿主 program（可为 None，测试环境用本地兜底）；
        client  —— 共享 API 客户端（测试注入 stub；缺省创建真实 XkClient）；
        window  —— 宿主主窗口（可为 None；非 None 时安装关闭事件过滤器，
                   用于关闭时自动退出登录）。
    """

    # 立即报名结果：(teaching_class_id, ok, msg) —— 工作线程 emit，主线程槽接收
    enrollFinished = Signal(str, bool, str)
    # 退选结果：(teaching_class_id, ok, msg) —— 工作线程 emit，主线程槽接收
    dropFinished = Signal(str, bool, str)
    # 账号菜单「退出登录」：工作线程调完 client.logout() 后 emit，主线程槽收尾
    _logoutReady = Signal()
    # 启动自动登录结果：(ok, msg) —— 工作线程 emit，主线程槽收尾
    _autoLoginReady = Signal(bool, str)
    # 一键清空：工作线程完成「等停止 + 调度器任务表移除」后 emit，主线程清卡片
    _clearAllReady = Signal()
    # 红黑榜同步结果：(ok, msg) —— 工作线程 emit，主线程收尾（刷徽标 / 弹提示）
    _ratingsReady = Signal(bool, str)

    def __init__(self, setting, program=None, client=None, window=None):
        super().__init__()
        self._setting = setting
        self._program = program
        self._window = window
        self.client = client if client is not None else XkClient()
        # 会话失效自动重登：凭据 provider 接本地保存的账号密码（_post 层消化
        # 302 失效响应；选课页/调度器/报名退选的既有过期处理保留为兜底）
        if hasattr(self.client, "set_credential_provider"):
            self.client.set_credential_provider(
                lambda: state.load_account(self._setting)
            )
        # 多账号列表迁移：老设置（只有顶层 user/pwd）首次运行种子化 accounts
        if self._setting is not None:
            state.migrate_accounts(self._setting)
        self._fallback_pool = None
        # 插件主页面（MainPage）引用：MainPage 创建时经 attach_main_page 回填。
        # 跨页 InfoBar / 确认框都挂它（提示弹在插件页面上，不挂宿主主窗口）
        self.main_page = None
        # 正在报名中的 teaching_class_id（防重复点击）
        self._enrolling = set()
        # 报名请求时的课程名（结果提示用，避免刷新后查不到）
        self._enroll_names = {}
        # 正在退选中的 teaching_class_id（防重复点击）
        self._dropping = set()
        # 退选请求时的课程名（结果提示用，避免刷新后查不到）
        self._drop_names = {}
        # 课表页「导入课表」等待两结果页返回的导入上下文（None 表示无导入进行中）
        self._import_pending = None
        # 启动自动登录只做一次（MainPage.sync_login_state 触发）
        self._auto_login_started = False
        # 关闭登出只做一次（三层保障可能同时命中）
        self._logout_done = False
        self._close_filter = None
        self._about_to_quit_connected = False
        # 任务持久化：状态变化强制落盘，进度节流落盘；登出/关闭收尾时抑制
        # 落盘（避免 worker 的 STOPPED 终态覆盖「停止前」的持久化状态）
        self._suppress_task_persist = False
        self._last_task_persist = 0.0
        # 全局令牌桶最小请求间隔（秒）：来自设置页（scheduler.min_interval），
        # 无 setting（纯测试）时用出厂默认
        if setting is not None:
            min_interval = float(get_scheduler_config(setting)["min_interval"])
        else:
            min_interval = float(DEFAULTS["scheduler"]["min_interval"])
        self.scheduler = TaskScheduler(
            self.client, setting=setting, program=program,
            min_interval=min_interval,
        )
        # 红黑榜数据仓库：真实 client 提供 fetch_ratings 时云端同步，否则仅用
        # 本地缓存（测试注入的 stub client 无该方法 → 不发起网络请求）
        self._ratings_fetcher = (
            self.client.fetch_ratings
            if hasattr(self.client, "fetch_ratings") else None
        )
        self.ratings = RatingsStore(setting=setting, fetcher=self._ratings_fetcher)
        self._ratings_manual = False
        self.course_page = CoursePage(
            client=self.client, setting=setting, program=program,
            ratings=self.ratings,
        )
        self.favorites_page = FavoritesPage(
            client=self.client, setting=setting, program=program,
            ratings=self.ratings,
        )
        # 选课结果两页（courseResult.do 抓包 [2]/[3]）：other="99"=我的课程
        # （已选中，selectStatus 全 "99"）、other="01"=我的报名（报名/抽签队列，
        # selectStatus 全 "01"）。两页行 canDelete=="1" 均可删除（我的课程页
        # 显示「退选」、我的报名页显示「取消报名」，同一 delete_volunteer 流程）。
        # 构造不自动加载：页签首次进入（MainPage.currentChanged → on_shown）
        # 或手动刷新时才拉取。
        self.my_courses_page = CourseResultPage(
            client=self.client, setting=setting, program=program,
            other="99", title="我的课程",
        )
        self.my_enroll_page = CourseResultPage(
            client=self.client, setting=setting, program=program,
            other="01", title="我的报名",
        )
        self.timetable_page = TimetablePage(
            client=self.client, setting=setting, program=program,
        )
        self.task_page = TaskPage(setting=setting)
        self._fallback_parent = None  # 无父窗口时给确认框用的隐藏占位
        self._connect()
        self._install_exit_hooks()

    # ------------------------------------------------------------------
    # 宿主注入对象的只读访问（MainPage 构造登录卡时需要）
    # ------------------------------------------------------------------

    @property
    def setting(self):
        """本地设置（AddonSettingProxy 或测试 stub）。"""
        return self._setting

    @property
    def program(self):
        """宿主 program（可为 None）。"""
        return self._program

    # ------------------------------------------------------------------
    # 接线清单
    # ------------------------------------------------------------------

    def _connect(self):
        # 1/3. 课程页 / 收藏页 单卡「加入抢课」→ 创建任务并启动
        self.course_page.grabRequested.connect(self._on_grab_requested)
        self.favorites_page.grabRequested.connect(self._on_grab_requested)
        # 1a. 课程页/收藏页卡片「加入/移出课表」→ 本地课表计划
        self.course_page.planRequested.connect(self._on_plan_requested)
        self.favorites_page.planRequested.connect(self._on_plan_requested)
        self.timetable_page.plannedChanged.connect(self._on_timetable_planned_changed)
        self.timetable_page.refreshRequested.connect(self._on_timetable_refresh_requested)
        self.timetable_page.importRequested.connect(self._on_timetable_import_requested)
        # 收藏页集合变化（移除/清空）→ 同步选课页徽标与课表候选池
        self.favorites_page.favoritesChanged.connect(self._on_favorites_changed)
        # 结果页数据回传课表页：我的课程（99）/ 我的报名（01）
        for result_page in (self.my_courses_page, self.my_enroll_page):
            result_page.resultsLoading.connect(self._on_result_loading)
            result_page.resultsLoaded.connect(self._on_result_loaded)
            result_page.resultsFailed.connect(self._on_result_failed)
            result_page.importAllRequested.connect(self._on_result_import_requested)
        # 1b. 课程页/收藏页单卡「立即报名」→ 单次提交，结果经 enrollFinished 回主线程
        self.course_page.enrollRequested.connect(self._on_enroll_requested)
        self.favorites_page.enrollRequested.connect(self._on_enroll_requested)
        self.enrollFinished.connect(self._on_enroll_finished)
        # 1c. 课程页/收藏页/结果页「退选」→ 二次确认 → 单次退课，结果经
        # dropFinished（结果页卡片 from_result_row 自带 batch_code，同流程）
        self.course_page.dropRequested.connect(self._on_drop_requested)
        self.favorites_page.dropRequested.connect(self._on_drop_requested)
        self.my_courses_page.dropRequested.connect(self._on_drop_requested)
        self.my_enroll_page.dropRequested.connect(self._on_drop_requested)
        self.dropFinished.connect(self._on_drop_finished)
        # 2. 课程页收藏切换 → 刷新收藏页（state 写入由 CoursePage 完成）
        self.course_page.favoriteToggled.connect(self._on_course_favorite_toggled)
        # 4. 收藏页「一键开始全部抢课」→ 批量创建任务并启动全部
        self.favorites_page.grabAllRequested.connect(self._on_grab_all_requested)
        # 5. 任务页控制 → 调度器
        self.task_page.taskStartRequested.connect(self._on_task_start_requested)
        self.task_page.taskStopRequested.connect(self._on_task_stop_requested)
        self.task_page.taskRemoved.connect(self._on_task_removed)
        # 5a. 任务页「一键开始 / 一键停止」→ 批量启动可开始 / 停止运行中的任务
        self.task_page.startAllRequested.connect(self._on_start_all_requested)
        self.task_page.stopAllRequested.connect(self._on_stop_all_requested)
        # 5b. 任务页「一键清空」→ 停止并移除全部任务（二次确认在任务页完成）
        self.task_page.clearAllRequested.connect(self._on_clear_all_requested)
        self._clearAllReady.connect(self._on_clear_all_ready)
        # 5c. 参数/开关即时生效：直连调度器，不经过 start()；改动后持久化任务
        self.task_page.timedStartToggled.connect(self._on_timed_start_toggled)
        self.task_page.paramsChanged.connect(self._on_task_params_changed)
        # 6/7/8/9. 调度器信号 → 任务页 / InfoBar
        self.scheduler.taskStateChanged.connect(self._on_task_state_changed)
        self.scheduler.taskProgress.connect(self._on_task_progress)
        self.scheduler.taskSeatCheck.connect(self._on_task_seat_check)
        self.scheduler.taskMessage.connect(self._on_task_message)
        self.scheduler.taskFinished.connect(self._on_task_finished)
        # 启动自动登录：结果经信号回主线程收尾（切页签层 + 加载批次）
        self._autoLoginReady.connect(self._on_auto_login_ready)
        # 账号菜单「退出登录」（MainPage 顶栏）：工作线程登出 → 主线程收尾
        self._logoutReady.connect(self._on_account_logout_ready)
        # 红黑榜同步结果 → 主线程刷新徽标 / 提示
        self._ratingsReady.connect(self._on_ratings_ready)
        # 选课页「同步评价」按钮 → 云端同步红黑榜
        self.course_page.ratingsSyncRequested.connect(self.request_ratings_sync)

    # ------------------------------------------------------------------
    # MainPage 装配（main.addonWidget 创建 MainPage 后调用）
    # ------------------------------------------------------------------

    def attach_main_page(self, page):
        """MainPage 创建后回填引用并接线登录态（装配层职责）。

        - ``main_page`` 引用：跨页 InfoBar / 确认框挂插件页（不挂宿主窗口）；
        - 登录卡登录成功 → 切页签层 + 账号按钮显示学号 + 课程页加载批次；
        - 课程页会话失效且重登失败（``loginRequired``）→ 切回登录层。
        """
        self.main_page = page
        if page.login_card is not None:
            page.login_card.loginFinishedSignal.connect(self._on_login_card_finished)
        # 收藏页 Loading 遮罩挂 MainPage（覆盖整个插件页区域，不挂宿主窗口）
        self.favorites_page.set_main_page(page)
        self.timetable_page.set_main_page(page)
        self.course_page.loginRequired.connect(page.show_login_layer)
        # 顶栏「设置」按钮（账号按钮右侧，未登录也可见）→ 打开设置弹窗
        page.settingsRequested.connect(self._open_settings)

    def _open_settings(self):
        """打开设置对话框（挂 MainPage，绝不挂宿主窗口；本地读写无网络请求）。

        保存成功后 ``configSaved`` → ``scheduler.reload_config()``，使最小请求间隔 /
        QoS 退避等调度器参数**即时生效**（不必重启任务）。
        """
        dialog = SettingsDialog(setting=self._setting, parent=self._info_parent())
        dialog.configSaved.connect(self.scheduler.reload_config)
        dialog.exec()

    def _on_login_card_finished(self, ok, msg):
        """登录卡登录成功（主线程）：进入页签层 + 账号按钮 + 加载批次。

        登录卡自身的收尾（关 Loading / 恢复按钮 / 状态标签 / InfoBar）由
        ``LoginCard._on_login_finished`` 完成（先连接先执行）。
        """
        if not ok:
            return
        if self.main_page is not None:
            self.main_page.enter_logged_in(
                str(getattr(self.client, "student_code", "") or "")
            )
        self.course_page.load_batches()
        self.load_account_data()
        self.load_ratings()

    # ------------------------------------------------------------------
    # 账号数据（收藏 / 抢课任务按学号绑定）
    # ------------------------------------------------------------------

    def _account_key(self) -> str:
        """当前登录学号：client.student_code 优先，回退本地保存的账号。"""
        code = str(getattr(self.client, "student_code", "") or "")
        if code:
            return code
        if self._setting is not None:
            user, _pwd = state.load_account(self._setting)
            return user
        return ""

    def load_account_data(self):
        """登录成功后加载当前账号的收藏与抢课任务（切号时先保存并清空旧任务）。

        顺序很关键：
        1. ``_suspend_tasks`` 先按**旧账号**落盘并停止 / 移除旧任务（同账号重登
           则原样恢复，不丢数据）；
        2. 写入 ``current_account`` 并把旧全局收藏 / 任务迁移进该账号桶；
        3. 刷新收藏页 / 课程页收藏徽标；
        4. 从账号桶恢复任务卡片与调度器任务，之前运行中的任务自动继续。
        """
        if self._setting is None:
            return
        account = self._account_key()
        if not account:
            return
        # 切号前先把旧账号尚未落盘的课表占位编辑写入旧账号桶
        self._import_pending = None
        try:
            self.timetable_page.flush_pending_save()
        except Exception as e:  # noqa: BLE001
            logging.debug("刷新课表待保存数据失败：%s", e)
        self._suspend_tasks()
        state.set_current_account(self._setting, account)
        state.migrate_account_data(self._setting, account)
        try:
            self.timetable_page.load_account_data()
        except Exception as e:  # noqa: BLE001 - 课表加载失败不影响任务恢复
            logging.debug("加载课表数据失败：%s", e)
        try:
            self.favorites_page.refresh_list()
        except Exception as e:  # noqa: BLE001 - 刷新失败不影响任务恢复
            logging.debug("刷新收藏页失败：%s", e)
        try:
            self.course_page.refresh_favorite_badges()
            self.course_page.refresh_plan_badges()
        except Exception as e:  # noqa: BLE001
            logging.debug("刷新课程页徽标失败：%s", e)
        self._restore_tasks()

    # ------------------------------------------------------------------
    # 课表安排（结果页回传 / 卡片加入 / 刷新）
    # ------------------------------------------------------------------

    def _on_result_loading(self, other):
        self.timetable_page.set_server_loading(other, True)

    def _on_result_loaded(self, other, courses):
        self.timetable_page.set_server_courses(other, courses)
        pending = self._import_pending
        if pending is None:
            return
        key = "course" if str(other) == "99" else "enroll"
        if key in pending["remaining"]:
            pending["remaining"].discard(key)
            pending["counts"][key] = len(courses or [])
            self._finish_timetable_import_if_done()

    def _on_result_failed(self, other, msg):
        self.timetable_page.set_server_error(other, msg)
        pending = self._import_pending
        if pending is None:
            return
        key = "course" if str(other) == "99" else "enroll"
        if key in pending["remaining"]:
            pending["remaining"].discard(key)
            pending["errors"].append(str(msg or "加载失败"))
            self._finish_timetable_import_if_done()

    def _on_timetable_import_requested(self):
        """课表页工具栏「导入课表」→ 拉取并导入「我的课程」「我的报名」全部课程。"""
        if self._setting is not None:
            batch_code, _category = state.load_selection(self._setting)
            if not batch_code:
                InfoBar.warning(
                    title="无法导入课表",
                    content="请先在选课页选择批次",
                    orient=Qt.Orientation.Vertical,
                    isClosable=True,
                    duration=3000,
                    position=InfoBarPosition.TOP_RIGHT,
                    parent=self._info_parent(),
                )
                return
        self._import_pending = {
            "remaining": {"course", "enroll"},
            "counts": {"course": 0, "enroll": 0},
            "errors": [],
        }
        self.my_courses_page.load_results()
        self.my_enroll_page.load_results()

    def _finish_timetable_import_if_done(self):
        pending = self._import_pending
        if pending is None or pending["remaining"]:
            return
        self._import_pending = None
        counts = pending["counts"]
        errors = pending["errors"]
        parent = self._info_parent()
        if errors:
            InfoBar.warning(
                title="课表导入未完成",
                content="；".join(errors),
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=4000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=parent,
            )
            return
        total = counts["course"] + counts["enroll"]
        if total <= 0:
            InfoBar.warning(
                title="暂无可导入课程",
                content="「我的课程」和「我的报名」当前都没有课程",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=3000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=parent,
            )
            return
        InfoBar.success(
            title="已导入课表",
            content=(
                f"已导入我的课程 {counts['course']} 门、"
                f"我的报名 {counts['enroll']} 门"
            ),
            orient=Qt.Orientation.Vertical,
            isClosable=True,
            duration=3500,
            position=InfoBarPosition.TOP_RIGHT,
            parent=parent,
        )

    def _on_result_import_requested(self, other, courses):
        """「我的课程」/「我的报名」页点击「全部导入课表」→ 导入课表页并提示。"""
        label = "我的课程" if str(other) == "99" else "我的报名"
        count = self.timetable_page.import_server_courses(other, courses)
        parent = self._info_parent()
        if count:
            InfoBar.success(
                title="已导入课表",
                content=(
                    f"已将「{label}」中的 {count} 门课程导入课表，"
                    "可在「课表」页签查看"
                ),
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=3500,
                position=InfoBarPosition.TOP_RIGHT,
                parent=parent,
            )
        else:
            InfoBar.warning(
                title="暂无可导入课程",
                content=f"「{label}」当前没有可导入的课程",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=3000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=parent,
            )

    def _on_plan_requested(self, teaching_class_id):
        """课程/收藏卡片点击「加入课表 / 移出课表」→ 切换计划并提示。"""
        course = self._find_course(teaching_class_id)
        if course is None:
            InfoBar.warning(
                title="无法加入课表",
                content="未找到课程信息，请刷新列表后重试",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=3000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self._info_parent(),
            )
            return
        result = self.timetable_page.toggle_plan_course(course)
        self.timetable_page.notify_plan_result(result)

    def _on_timetable_planned_changed(self):
        """课表计划变化 → 刷新选课页/收藏页卡片的「加入/移出课表」按钮。"""
        try:
            self.course_page.refresh_plan_badges()
        except Exception as e:  # noqa: BLE001 - 刷新失败不影响课表操作
            logging.debug("刷新选课页课表按钮失败：%s", e)
        try:
            self.favorites_page.refresh_plan_badges()
        except Exception as e:  # noqa: BLE001
            logging.debug("刷新收藏页课表按钮失败：%s", e)

    def _on_timetable_refresh_requested(self, force):
        """课表页请求刷新服务器课程层。

        force=True（工具栏刷新按钮）→ 强制重新拉取两个结果页；
        force=False（进入课表页签）→ 走结果页 on_shown 按需刷新（仅置脏时请求）。
        """
        if force:
            self.my_courses_page.load_results()
            self.my_enroll_page.load_results()
        else:
            self.my_courses_page.on_shown()
            self.my_enroll_page.on_shown()

    def _on_favorites_changed(self):
        """收藏页移除/清空 → 刷新选课页徽标与课表候选池。"""
        try:
            self.course_page.refresh_favorite_badges()
            self.course_page.refresh_plan_badges()
        except Exception as e:  # noqa: BLE001
            logging.debug("刷新选课页徽标失败：%s", e)
        try:
            self.timetable_page.refresh_favorites()
        except Exception as e:  # noqa: BLE001
            logging.debug("刷新课表候选池失败：%s", e)

    # ------------------------------------------------------------------
    # 抢课任务持久化 / 恢复
    # ------------------------------------------------------------------

    def _persist_tasks(self, force: bool = False):
        """把调度器任务表序列化写入当前账号桶（节流：默认 2 秒最多一次）。

        ``force=True`` 用于状态迁移 / 增删 / 参数变更 / 关闭前落盘；进度更新走
        节流路径，避免每次尝试都写盘。
        """
        if self._setting is None or self._suppress_task_persist:
            return
        now = time.monotonic()
        if not force and now - self._last_task_persist < 2.0:
            return
        self._last_task_persist = now
        try:
            records = [t.to_dict() for t in self.scheduler.tasks()]
            state.save_tasks(self._setting, records)
        except Exception as e:  # noqa: BLE001 - 落盘失败不影响抢课
            logging.debug("持久化抢课任务失败：%s", e)

    def _restore_tasks(self):
        """从当前账号桶恢复任务卡片与调度器任务。

        - 之前处于 ``RUNNING`` / ``WAITING`` 的任务恢复后自动继续（重新走
          ``scheduler.start``，会按批次时间重新判定倒计时 / 立即开始）；
        - ``SUCCESS`` / ``FAILED`` / ``STOPPED`` 原样恢复终态与计数，不自动运行。
        """
        if self._setting is None:
            return
        records = state.list_tasks(self._setting)
        if not records:
            return
        # 恢复期间抑制落盘（add_task/start 会发状态信号触发落盘，会写入不完整
        # 的任务表），全部恢复完成后再整体落盘一次
        self._suppress_task_persist = True
        try:
            resume = []
            for record in records:
                if not isinstance(record, dict):
                    continue
                task = GrabTask.from_dict(record)
                if task is None:
                    continue
                tid = task.task_id
                # 仅当用户此前希望任务运行（want_running）且运行时状态为运行/等待时
                # 才自动继续；用户已停止的任务（want_running=False）恢复为已停止，
                # 绝不自动开始
                resumable = (
                        bool(task.want_running)
                        and task.state in (TaskState.RUNNING, TaskState.WAITING)
                )
                if resumable:
                    # 恢复到 WAITING，交给 start() 重新判定倒计时 / 立即开抢
                    task.state = TaskState.WAITING
                elif task.state in (TaskState.RUNNING, TaskState.WAITING):
                    task.state = TaskState.STOPPED
                card = self.task_page.add_task(
                    self._task_record_to_course(record),
                    begin_time=task.begin_time,
                    end_time=task.end_time,
                    task_id=task.task_id,
                )
                if card is None:
                    continue
                card.apply_config({
                    "delay_min": task.delay_min,
                    "delay_max": task.delay_max,
                    "repeat": task.repeat,
                    "direct_grab": task.direct_grab,
                })
                # 静默设置「定时开始」开关（避免恢复时误发 timedStartToggled：
                # 此时任务尚未加入调度器）
                card.timerSwitch.blockSignals(True)
                card.timerSwitch.setChecked(bool(task.use_timed_start))
                card.timerSwitch.blockSignals(False)
                card.set_progress(task.attempts, task.repeat)
                card.set_seat_check(task.seat_checks)
                if task.state == TaskState.SUCCESS:
                    card.set_finished(True, task.last_msg or "选课成功")
                elif task.state == TaskState.FAILED:
                    card.set_finished(False, task.last_msg or "已达最大尝试次数")
                elif task.state == TaskState.STOPPED:
                    card.set_status("已停止")
                card.apply_state(task.state)
                if self.scheduler.add_task(task, reset=False) and resumable:
                    resume.append(tid)
            for tid in resume:
                self.scheduler.start(tid)
        finally:
            self._suppress_task_persist = False
        self.task_page._update_empty_visibility(self.task_page.count())
        self._persist_tasks(force=True)
        logging.info("已恢复 %d 个抢课任务（其中 %d 个继续运行）", len(records), len(resume))

    @staticmethod
    def _task_record_to_course(record) -> models.Course:
        """任务记录 dict → Course（只取 Course 有的字段，忽略多余键）。"""
        valid = {f.name for f in fields(models.Course)}
        return models.Course(**{
            k: ("" if v is None else str(v))
            for k, v in record.items()
            if k in valid
        })

    def _suspend_tasks(self, clear_cards: bool = True):
        """按当前账号落盘并停止 / 移除全部任务（登出、切号、恢复前调用）。

        先落盘再停止：``_persist_tasks(force=True)`` 保存「停止前」的状态，随后
        置 ``_suppress_task_persist``，使 worker 收尾产生的 STOPPED 信号不再覆盖
        已保存的状态。

        ``clear_cards``：是否顺带清空任务卡片。默认 True（调用方在主线程）；
        登出 worker 在工作线程调用时必须传 False（QWidget 只能主线程操作），
        由主线程收尾时清卡片。

        仅当调度器里**确有任务**时才落盘：首次登录 / 启动恢复前调度器为空，
        若无条件 ``_persist_tasks`` 会把空任务表写进账号桶，抹掉待恢复的记录。
        """
        if self.scheduler.tasks():
            self._persist_tasks(force=True)
        self._suppress_task_persist = True
        try:
            self._remove_all_tasks_blocking()
            if clear_cards:
                self.task_page.clear_all()
        finally:
            self._suppress_task_persist = False

    def _remove_all_tasks_blocking(self, timeout: float = _CLEAR_ALL_STOP_TIMEOUT):
        """停止并移除调度器里的全部任务（等工作线程到达终态，避免僵尸 worker）。"""
        tids = [t.task_id for t in self.scheduler.tasks()]
        if not tids:
            return []
        tid_set = set(tids)
        self.scheduler.stop_all()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            tasks = [
                t for t in self.scheduler.tasks()
                if t.task_id in tid_set
            ]
            if all(t.state != TaskState.RUNNING for t in tasks):
                break
            time.sleep(0.05)
        for tid in tids:
            self.scheduler.remove(tid)
        return tids

    # ------------------------------------------------------------------
    # 红黑榜（NJU-Hub 公共评价库）
    # ------------------------------------------------------------------

    def load_ratings(self, force: bool = False):
        """加载红黑榜数据：已有缓存且非强制 → 直接刷新徽标；否则工作线程同步。

        网络请求只走 ``self.ratings`` 注入的 fetcher（真实为
        ``XkClient.fetch_ratings``）；stub client 无该方法时 fetcher 为 None，
        同步直接失败、不影响任何功能。
        """
        if self.ratings is None:
            return
        if self.ratings.loaded and not force:
            self._apply_ratings()
            return
        self._ratings_manual = bool(force)
        self._thread_pool().submit(self._ratings_worker, force)

    def request_ratings_sync(self):
        """手动「同步评价」：强制云端同步红黑榜（结果弹 InfoBar）。"""
        self.load_ratings(force=True)

    def _ratings_worker(self, force: bool):
        """工作线程：同步红黑榜数据，结果经 ``_ratingsReady`` 回主线程。"""
        try:
            ok, msg = self.ratings.refresh()
        except Exception as e:  # noqa: BLE001 - 任何异常都要回主线程收尾
            ok, msg = False, f"红黑榜同步失败：{e}"
        self._ratingsReady.emit(ok, msg)

    def _on_ratings_ready(self, ok: bool, msg: str):
        """主线程：刷新课程/收藏卡片徽标；手动同步时弹提示。"""
        self._apply_ratings()
        if self._ratings_manual:
            if ok:
                InfoBar.success(
                    title="红黑榜已同步",
                    content=msg,
                    orient=Qt.Orientation.Vertical,
                    isClosable=True,
                    duration=4000,
                    position=InfoBarPosition.TOP_RIGHT,
                    parent=self._info_parent(),
                )
            else:
                InfoBar.warning(
                    title="红黑榜同步失败",
                    content=msg,
                    orient=Qt.Orientation.Vertical,
                    isClosable=True,
                    duration=5000,
                    position=InfoBarPosition.TOP_RIGHT,
                    parent=self._info_parent(),
                )
        elif not ok:
            logging.info("红黑榜自动同步失败：%s", msg)
        self._ratings_manual = False

    def _apply_ratings(self):
        """按最新红黑榜数据重刷选课页卡片徽标与收藏页列表。"""
        try:
            self.course_page.refresh_rating_badges()
        except Exception as e:  # noqa: BLE001 - 刷新失败不影响主流程
            logging.debug("刷新选课页红黑榜徽标失败：%s", e)
        try:
            self.favorites_page.refresh_list()
        except Exception as e:  # noqa: BLE001
            logging.debug("刷新收藏页红黑榜徽标失败：%s", e)

    # ------------------------------------------------------------------
    # 启动自动登录（本地保存了账号密码 → 每次打开重新登录一次）
    # ------------------------------------------------------------------

    def start_auto_login(self):
        """用本地保存的账号密码在工作线程自动登录一次。

        走完整 ``client.login``（含验证码识别）而非只恢复 session：用户要求
        「每次打开重新登录一次」，且只恢复 session 拿不到 ``student_code``。
        UI 上先切到登录层并把状态标签置为「正在自动登录（识别验证码）…」，
        成功后切到页签层并弹 InfoBar，失败则留在登录层并给出中文原因。
        由 ``MainPage.sync_login_state`` 触发。
        """
        if self._auto_login_started:
            return
        user, pwd = ("", "")
        if self._setting is not None:
            # 多账号场景：自动登录**最近使用**的账号（accounts 列表按
            # last_used 降序取首个；列表为空回退顶层键）
            user, pwd = state.load_last_account(self._setting)
        if not user or not pwd:
            if self.main_page is not None:
                self.main_page.show_login_layer()
            return
        self._auto_login_started = True
        if self.main_page is not None:
            self.main_page.show_login_layer()
            self.main_page.set_login_busy(True, "正在自动登录（识别验证码）…")
        self._thread_pool().submit(self._auto_login_worker, user, pwd)

    def _auto_login_worker(self, user, pwd):
        """工作线程：init_session → login → 持久化会话 → 信号回主线程。

        严禁在此操作任何 QWidget；所有 UI 更新只通过 ``_autoLoginReady``。
        """
        try:
            if hasattr(self.client, "init_session"):
                self.client.init_session()
            ok, msg = self.client.login(user, pwd)
            if ok and self._setting is not None and hasattr(self.client, "export_session"):
                session = self.client.export_session()
                state.save_session(
                    self._setting,
                    session.get("cookies", {}),
                    session.get("token", ""),
                )
            self._autoLoginReady.emit(ok, msg)
        except Exception as e:
            logging.error(f"自动登录失败：{traceback.format_exc()}")
            self._autoLoginReady.emit(False, f"自动登录失败：{e}")

    def _on_auto_login_ready(self, ok, msg):
        """主线程槽：成功 → 页签层 + InfoBar + 加载批次；失败 → 登录层 + 原因。"""
        if self.main_page is not None:
            self.main_page.set_login_busy(False)
        if ok:
            if self.main_page is not None:
                self.main_page.set_login_status(msg or "已登录")
                self.main_page.enter_logged_in(
                    str(getattr(self.client, "student_code", "") or "")
                )
                InfoBar.success(
                    title="已自动登录",
                    content=msg or "已登录",
                    orient=Qt.Orientation.Vertical,
                    isClosable=True,
                    duration=5000,
                    position=InfoBarPosition.TOP_RIGHT,
                    parent=self._info_parent(),
                )
            self.course_page.load_batches()
            self.load_account_data()
            self.load_ratings()
        else:
            # 不静默失败：把中文原因留在登录卡状态标签上
            if self.main_page is not None:
                self.main_page.set_login_status(f"自动登录失败：{msg}")

    # ------------------------------------------------------------------
    # 抢课任务创建
    # ------------------------------------------------------------------

    def _on_grab_requested(self, teaching_class_id):
        """课程页/收藏页单卡「加入抢课」→ 创建任务加入任务页与调度器并启动。

        同一课程**允许创建多个任务**：每次点击都生成唯一 ``task_id``，因此重复
        点击「加入抢课」会新增一条独立任务（例如先快后慢两个任务）。
        """
        course = self._find_course(teaching_class_id)
        if course is None:
            return
        existing = sum(
            1 for t in self.scheduler.tasks()
            if t.teaching_class_id == course.teaching_class_id
        )
        task_id = self._new_task_id(course.teaching_class_id)
        card = self.task_page.add_task(
            course,
            begin_time=self._batch_begin_time(course.batch_code),
            end_time=self._batch_end_time(course.batch_code),
            task_id=task_id,
        )
        task = self._build_task(course, card)
        if self.scheduler.add_task(task):
            self.scheduler.start(task_id)
            self._persist_tasks(force=True)
            if existing:
                title = "已加入抢课任务（重复任务）"
                content = (
                    f"「{course.course_name}」已有 {existing} 个抢课任务，"
                    f"本次为第 {existing + 1} 个"
                )
            else:
                title = "已加入抢课任务"
                content = f"「{course.course_name}」已加入抢课"
            InfoBar.info(
                title=title,
                content=content,
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=3000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self._info_parent(),
            )

    @staticmethod
    def _new_task_id(teaching_class_id) -> str:
        """生成任务唯一键：``teaching_class_id#随机后缀``（同课程多任务不冲突）。"""
        return f"{teaching_class_id}#{uuid.uuid4().hex[:8]}"

    def _find_task_by_course(self, teaching_class_id):
        """按 ``teaching_class_id`` 找调度器里的第一个任务（无则 None）。"""
        for task in self.scheduler.tasks():
            if task.teaching_class_id == teaching_class_id:
                return task
        return None

    def _on_grab_all_requested(self, teaching_class_ids):
        """收藏页「一键开始全部抢课」→ 批量创建任务并启动全部。

        收藏页会先逐条发 ``grabRequested`` 再发 ``grabAllRequested``，因此这里
        只补建尚未存在的任务，避免重复弹「已加入」提示。
        """
        for tid in teaching_class_ids:
            if self._find_task_by_course(tid) is None:
                self._on_grab_requested(tid)
        self.scheduler.start_all()
        logging.info("一键开始全部抢课：%d 个任务", len(teaching_class_ids))

    def _build_task(self, course, card) -> GrabTask:
        """用课程数据 + 任务卡片当前参数构造 GrabTask。"""
        cfg = card.config()
        return GrabTask(
            teaching_class_id=course.teaching_class_id,
            task_id=card.task_id,
            course_name=course.course_name,
            course_number=course.course_number,
            course_kind=course.course_kind,
            teaching_class_type=course.teaching_class_type,
            batch_code=course.batch_code,
            is_choose=course.is_choose,
            begin_time=cfg["begin_time"],
            end_time=self._batch_end_time(course.batch_code),
            delay_min=cfg["delay_min"],
            delay_max=cfg["delay_max"],
            repeat=cfg["repeat"],
            use_timed_start=cfg["timed"],
            direct_grab=cfg["direct_grab"],
        )

    def _find_course(self, teaching_class_id):
        """从课程页/收藏页/两个结果页取 Course；都没有返回 None。"""
        card = self.course_page.cardGroup.getCard(teaching_class_id)
        if card is not None and card.course is not None:
            return card.course
        card = self.favorites_page.cardGroup.getCard(teaching_class_id)
        if card is not None and card.course is not None:
            return card.course
        for page in (self.my_courses_page, self.my_enroll_page):
            course = page.find_course(teaching_class_id)
            if course is not None:
                return course
        return None

    def _batch_begin_time(self, batch_code) -> str:
        for b in self.course_page._batches:
            if b.code == batch_code:
                return b.begin_time
        return ""

    def _batch_end_time(self, batch_code) -> str:
        for b in self.course_page._batches:
            if b.code == batch_code:
                return b.end_time
        return ""

    # ------------------------------------------------------------------
    # 立即报名（单次提交 + 即时弹结果）
    # ------------------------------------------------------------------

    def _on_enroll_requested(self, teaching_class_id):
        """课程卡「立即报名」→ 单次提交一次 volunteer.do，结果经信号回主线程。

        与「加入抢课」的区别：本方法**只试一次**，不进任务列表、不重试、不轮询
        多轮（``code=="1"`` 时只调一次 ``poll_result`` 取真实结果）。

        防重复点击：``self._enrolling`` 记录正在报名中的 id，重复触发直接返回
        （用户连点不会刷请求）。
        """
        course = self._find_enroll_course(teaching_class_id)
        if course is None:
            InfoBar.warning(
                title="无法报名",
                content="未找到课程信息，请刷新列表后重试",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=3000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self._info_parent(),
            )
            return
        if teaching_class_id in self._enrolling:
            InfoBar.info(
                title="正在报名",
                content="正在报名中，请稍候",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=2000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self._info_parent(),
            )
            return
        self._enrolling.add(teaching_class_id)
        self._enroll_names[teaching_class_id] = course.course_name
        self._thread_pool().submit(self._enroll_worker, course)

    def _find_enroll_course(self, teaching_class_id):
        """取报名所需 Course：先选课页当前列表，再收藏页卡片 / 结果页 / 本地收藏记录。

        顺序：选课页卡片 → 收藏页卡片 → 结果页已加载列表（我的课程 / 我的报名）→
        本地收藏。都没有返回 ``None``（调用方弹「未找到课程信息」）。收藏记录是
        dict，转成 ``models.Course`` 后与选课页卡片走同一条提交路径。
        """
        card = self.course_page.cardGroup.getCard(teaching_class_id)
        if card is not None and getattr(card, "course", None) is not None:
            return card.course
        card = self.favorites_page.cardGroup.getCard(teaching_class_id)
        if card is not None and getattr(card, "course", None) is not None:
            return card.course
        for page in (self.my_courses_page, self.my_enroll_page):
            course = page.find_course(teaching_class_id)
            if course is not None:
                return course
        if self._setting is not None:
            for fav in state.list_favorites(self._setting):
                if isinstance(fav, dict) and fav.get("teaching_class_id") == teaching_class_id:
                    return self._favorite_to_course(fav)
        return None

    @staticmethod
    def _favorite_to_course(record) -> models.Course:
        """收藏 dict → Course（只取 Course 有的字段，忽略多余键）。"""
        valid = {f.name for f in fields(models.Course)}
        return models.Course(**{
            k: ("" if v is None else str(v))
            for k, v in record.items()
            if k in valid
        })

    def _enroll_worker(self, course):
        """工作线程：提交一次报名并取结果，**严禁**操作 QWidget。

        兜底捕获：任何未预期异常也要 emit 结果，否则该 id 会永久卡在
        ``self._enrolling`` 里（用户再也点不动「立即报名」）。
        """
        teaching_class_id = course.teaching_class_id
        try:
            ok, msg = self._do_enroll(course)
        except Exception as e:
            ok, msg = False, f"报名异常：{e}"
        self.enrollFinished.emit(teaching_class_id, ok, msg)

    def _do_enroll(self, course, allow_relogin: bool = True):
        """执行一次报名，返回 ``(ok, msg)``。

        - 会话失效 → 用本地凭据重新登录**一次**，成功后立即重试一次；
        - ``code=="1"``（已入队）→ ``poll_result`` 取真实结果（成功/失败/超时）；
        - 其他 code → 直接把服务端 msg 作为结果（如「当前时间不在选课开放时间
          范围内」）；
        - 网络异常 → 「网络异常：{e}」。
        """
        try:
            resp = self.client.volunteer(
                teaching_class_id=course.teaching_class_id,
                course_kind=course.course_kind,
                teaching_class_type=course.teaching_class_type,
                batch_code=course.batch_code,
            )
        except Exception as e:
            return False, f"网络异常：{e}"

        if self.client.is_session_expired(resp):
            if not allow_relogin:
                return False, "会话失效，请重新登录"
            ok, msg = self._relogin()
            if not ok:
                return False, f"重新登录失败：{msg}"
            return self._do_enroll(course, allow_relogin=False)

        if not isinstance(resp, dict):
            return False, f"响应格式异常：{resp!r}"

        code = str(resp.get("code", ""))
        # 服务端可能返回 "msg": null（键存在值为 null），get 默认值不生效，
        # 必须 or 兜底为空串，避免 f-string 拼出 "...None"
        msg = str(resp.get("msg") or "")
        if code != "1":
            # 未开放 / 人数已满 / 参数错误等：服务端 msg 即最终结果
            return False, msg or f"返回 code={code}"

        # code=="1" 只表示已入队，真实结果需轮询 studentstatus.do
        try:
            poll = self.client.poll_result(course.teaching_class_id)
        except Exception as e:
            return False, f"网络异常：{e}"
        poll_code = str(poll.get("code", "")) if isinstance(poll, dict) else ""
        poll_msg = str(poll.get("msg") or "") if isinstance(poll, dict) else ""
        if poll_code == "1":
            return True, poll_msg or "选课成功"
        if poll_code == "-1":
            return False, poll_msg or "选课失败"
        if poll_code == "timeout":
            return False, "未能确认结果，请稍后查看选课结果"
        return False, poll_msg or f"轮询未知状态：code={poll_code}"

    def _relogin(self):
        """凭据从 ``state.load_account(setting)`` 取，重新登录一次。"""
        if self._setting is None:
            return False, "无凭据（setting 为空）"
        user, pwd = state.load_account(self._setting)
        if not user or not pwd:
            return False, "未配置账号"
        try:
            return self.client.login(user, pwd)
        except Exception as e:
            return False, f"登录异常：{e}"

    def _on_enroll_finished(self, teaching_class_id, ok, msg):
        """主线程：弹结果 InfoBar；成功时同步本地收藏、刷新课程列表与收藏页。

        成功后的刷新与退选成功一致（用户实测反馈）：重新加载当前类别课程列表
        （复用「刷新课程」路径，不重拉批次）+ 刷新收藏页 + 刷新课程页徽标，
        使卡片从「未报名态」更新为「已报名态」。
        """
        self._enrolling.discard(teaching_class_id)
        name = self._enroll_names.pop(teaching_class_id, "") or teaching_class_id
        # 兜底：服务端 msg 可能为 null/空，拼接前统一清洗，绝不出现 "...None"
        msg = (msg or "").strip()
        if ok:
            if self._setting is not None:
                # 已收藏则标记 is_choose="1"（未收藏时 update_favorite 返回 False）
                state.update_favorite(
                    self._setting, teaching_class_id, {"is_choose": "1"}
                )
            self.course_page.refresh_favorite_badges()
            self.favorites_page.refresh_list()
            # 与退选成功相同：重新查询当前类别，让卡片回到最新报名态
            self.course_page.reload_current_category()
            # 报名成功后服务端选课结果变了：两个结果页置脏（页签再次进入时刷新）
            self.my_courses_page.mark_stale()
            self.my_enroll_page.mark_stale()
            logging.info(f"立即报名成功：{teaching_class_id}（{name}）")
            InfoBar.success(
                title="报名成功",
                content=f"「{name}」{msg}",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=5000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self._info_parent(),
            )
        else:
            logging.info(f"立即报名失败：{teaching_class_id}（{name}）：{msg}")
            InfoBar.warning(
                title="报名失败",
                content=f"「{name}」{msg}",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=5000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self._info_parent(),
            )

    # ------------------------------------------------------------------
    # 退选（二次确认 + 单次退课 + 结果轮询 type="0"）
    # ------------------------------------------------------------------

    def _on_drop_requested(self, teaching_class_id):
        """课程卡/收藏卡「退选」→ 二次确认 → 工作线程退课，结果经信号回主线程。

        防重复点击：``self._dropping`` 记录正在退选中的 id，重复触发直接返回
        （用户连点不会刷请求）。确认框在**主线程**弹出（``MessageBox.exec``），
        未确认前**不会**发出任何网络请求。
        """
        course = self._find_enroll_course(teaching_class_id)
        if course is None:
            InfoBar.warning(
                title="无法退选",
                content="未找到课程信息，请刷新列表后重试",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=3000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self._info_parent(),
            )
            return
        if teaching_class_id in self._dropping:
            InfoBar.info(
                title="正在退选",
                content="正在退选中，请稍候",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=2000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self._info_parent(),
            )
            return
        if not self._confirm_drop(course):
            return
        self._dropping.add(teaching_class_id)
        self._drop_names[teaching_class_id] = course.course_name
        self._thread_pool().submit(self._drop_worker, course)

    def _confirm_drop(self, course) -> bool:
        """退选二次确认（网页也是强制的）：确定 → True，取消/关闭 → False。

        文案含课程名 + 课程号 + 一行警示，按钮为「确定退选」「取消」，避免误触。
        """
        parent = self._info_parent()
        if parent is None:
            # MaskDialogBase 构造会对 parent 取 width/height，None 会崩溃；
            # 用隐藏占位 QWidget 兜底（必须持有引用，否则被回收会连带删除对话框）
            parent = QWidget()
            self._fallback_parent = parent
        box = MessageBox(
            "确认退选？",
            f"课程：{course.course_name}（课程号 {course.course_number}）\n"
            "退选后可能需要重新抢课，且名额可能被他人占用。",
            parent,
        )
        box.yesButton.setText("确定退选")
        box.cancelButton.setText("取消")
        try:
            return box.exec() == MessageBox.Accepted
        finally:
            box.deleteLater()

    def _drop_worker(self, course):
        """工作线程：退课并取结果，**严禁**操作 QWidget。

        兜底捕获：任何未预期异常也要 emit 结果，否则该 id 会永久卡在
        ``self._dropping`` 里（用户再也点不动「退选」）。
        """
        teaching_class_id = course.teaching_class_id
        try:
            ok, msg = self._do_drop(course)
        except Exception as e:
            ok, msg = False, f"退选异常：{e}"
        self.dropFinished.emit(teaching_class_id, ok, msg)

    def _do_drop(self, course, allow_relogin: bool = True):
        """执行一次退选，返回 ``(ok, msg)``。

        - 会话失效 → 用本地凭据重新登录**一次**，成功后立即重试一次；
        - ``code=="1"``（已受理）→ ``poll_result(..., op_type="0")`` 取真实结果
          （退课轮询用 ``type="0"``，报名才是 ``"1"``，网页源码确证）；
        - 其他 code → 直接把服务端 msg 作为结果；
        - 网络异常 → 「网络异常：{e}」。
        """
        try:
            resp = self.client.delete_volunteer(
                teaching_class_id=course.teaching_class_id,
                batch_code=course.batch_code,
            )
        except Exception as e:
            return False, f"网络异常：{e}"

        if self.client.is_session_expired(resp):
            if not allow_relogin:
                return False, "会话失效，请重新登录"
            ok, msg = self._relogin()
            if not ok:
                return False, f"重新登录失败：{msg}"
            return self._do_drop(course, allow_relogin=False)

        if not isinstance(resp, dict):
            return False, f"响应格式异常：{resp!r}"

        code = str(resp.get("code", ""))
        # 服务端可能返回 "msg": null（键存在值为 null），get 默认值不生效，
        # 必须 or 兜底为空串，避免 f-string 拼出 "...None"
        msg = str(resp.get("msg") or "")
        if code != "1":
            # 未开放 / 参数错误等：服务端 msg 即最终结果
            return False, msg or f"返回 code={code}"

        # code=="1" 只表示已受理，真实结果需轮询 studentstatus.do（退课 type="0"）
        try:
            poll = self.client.poll_result(
                course.teaching_class_id, op_type="0"
            )
        except Exception as e:
            return False, f"网络异常：{e}"
        poll_code = str(poll.get("code", "")) if isinstance(poll, dict) else ""
        poll_msg = str(poll.get("msg") or "") if isinstance(poll, dict) else ""
        if poll_code == "1":
            return True, poll_msg or "退选成功"
        if poll_code == "-1":
            return False, poll_msg or "退选失败"
        if poll_code == "timeout":
            return False, "未能确认结果，请稍后查看选课结果"
        return False, poll_msg or f"轮询未知状态：code={poll_code}"

    def _on_drop_finished(self, teaching_class_id, ok, msg):
        """主线程：弹结果 InfoBar；成功时同步本地收藏、刷新列表与徽标。"""
        self._dropping.discard(teaching_class_id)
        name = self._drop_names.pop(teaching_class_id, "") or teaching_class_id
        # 兜底：服务端 msg 可能为 null/空，拼接前统一清洗，绝不出现 "...None"
        msg = (msg or "").strip()
        if ok:
            if self._setting is not None:
                # 已收藏则把 is_choose 恢复为 "0"（未收藏时 update_favorite 返回 False）
                state.update_favorite(
                    self._setting, teaching_class_id, {"is_choose": "0"}
                )
            self.course_page.refresh_favorite_badges()
            self.favorites_page.refresh_list()
            # 重新查询当前类别：让卡片回到未报名态（隐藏「退选」、显示报名按钮）
            self.course_page.reload_current_category()
            # 退选成功后服务端选课结果变了：两个结果页置脏（页签再次进入时刷新）
            self.my_courses_page.mark_stale()
            self.my_enroll_page.mark_stale()
            logging.info(f"退选成功：{teaching_class_id}（{name}）")
            InfoBar.success(
                title="退选成功",
                content=f"「{name}」{msg}",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=5000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self._info_parent(),
            )
        else:
            logging.info(f"退选失败：{teaching_class_id}（{name}）：{msg}")
            InfoBar.warning(
                title="退选失败",
                content=f"「{name}」{msg}",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=5000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self._info_parent(),
            )

    # ------------------------------------------------------------------
    # 收藏
    # ------------------------------------------------------------------

    def _on_course_favorite_toggled(self, teaching_class_id, favorited):
        """课程页收藏切换（state 写入由 CoursePage 完成）→ 刷新收藏页 + 课程页徽标。

        课程页徽标也要刷：同一门课可能在多个类别下出现多张卡片，点收藏后其他
        卡片不会自动刷新（用户实测反馈）。
        """
        logging.debug("收藏切换：%s -> %s", teaching_class_id, bool(favorited))
        self.favorites_page.refresh_list()
        self.course_page.refresh_favorite_badges()
        try:
            self.timetable_page.refresh_favorites()
        except Exception as e:  # noqa: BLE001
            logging.debug("刷新课表候选池失败：%s", e)

    # ------------------------------------------------------------------
    # 任务页控制 → 调度器
    # ------------------------------------------------------------------

    def _on_task_start_requested(self, teaching_class_id):
        """任务卡「开始/继续」→ 先把卡片当前参数同步到调度器任务，再启动。

        停止/失败后点「继续」走同一条路径：``scheduler.start`` 支持从
        ``STOPPED``/``FAILED`` 重启（清空停止标志、复位提交标志、attempts 继续计数）。
        """
        self._sync_task_params_from_card(teaching_class_id)
        self.scheduler.start(teaching_class_id)
        self._persist_tasks(force=True)

    def _sync_task_params_from_card(self, task_id):
        """把任务卡片当前参数同步到调度器任务（开始前调用；缺失则忽略）。"""
        task = self.scheduler.get_task(task_id)
        card = self.task_page.get_task(task_id)
        if task is not None and card is not None:
            cfg = card.config()
            task.delay_min = cfg["delay_min"]
            task.delay_max = cfg["delay_max"]
            task.repeat = cfg["repeat"]
            task.begin_time = cfg["begin_time"]
            task.use_timed_start = cfg["timed"]
            task.direct_grab = cfg["direct_grab"]

    def _on_start_all_requested(self):
        """「一键开始」：启动全部**可开始**的任务。

        「可开始」以各卡片自身状态为准（对齐卡片「开始/继续」按钮的可用性）：
        已在跑（``RUNNING``）或已完成（``SUCCESS``）的任务跳过，其余
        （``WAITING`` / ``STOPPED`` / ``FAILED``）逐个按卡片当前参数启动。
        """
        started = 0
        for card in self.task_page.getCards():
            tid = getattr(card, "task_id", None)
            if tid is None:
                continue
            task = self.scheduler.get_task(tid)
            if task is None or task.state in (
                    TaskState.RUNNING, TaskState.SUCCESS):
                continue
            self._sync_task_params_from_card(tid)
            if self.scheduler.start(tid):
                started += 1
        self._persist_tasks(force=True)
        logging.info("一键开始：已启动 %d 个任务", started)
        InfoBar.success(
            title="一键开始",
            content=f"已开始 {started} 个任务",
            orient=Qt.Orientation.Vertical,
            isClosable=True,
            duration=3000,
            position=InfoBarPosition.TOP_RIGHT,
            parent=self._info_parent(),
        )

    def _on_stop_all_requested(self):
        """「一键停止」：停止全部**正在运行**的任务（其余状态按卡片自身状态跳过）。"""
        stopped = 0
        for card in self.task_page.getCards():
            tid = getattr(card, "task_id", None)
            if tid is None:
                continue
            task = self.scheduler.get_task(tid)
            if task is None or task.state != TaskState.RUNNING:
                continue
            if self.scheduler.stop(tid):
                stopped += 1
        self._persist_tasks(force=True)
        logging.info("一键停止：已停止 %d 个任务", stopped)
        InfoBar.info(
            title="一键停止",
            content=f"已停止 {stopped} 个任务",
            orient=Qt.Orientation.Vertical,
            isClosable=True,
            duration=3000,
            position=InfoBarPosition.TOP_RIGHT,
            parent=self._info_parent(),
        )

    def _on_task_stop_requested(self, teaching_class_id):
        self.scheduler.stop(teaching_class_id)
        self._persist_tasks(force=True)

    def _on_task_removed(self, teaching_class_id):
        self.scheduler.remove(teaching_class_id)
        self._persist_tasks(force=True)

    def _on_timed_start_toggled(self, teaching_class_id, enabled):
        """「定时开始」开关切换：即时生效（直连调度器）并持久化。"""
        self.scheduler.set_timed_start(teaching_class_id, enabled)
        self._persist_tasks(force=True)

    def _on_clear_all_requested(self):
        """任务页「一键清空」（已二次确认）：停止全部 → 调度器任务表清空 →
        移除全部任务卡片。

        语义是**全清**（不只是清已完成）。顺序很关键：先 ``stop_all()``，
        **等运行中的 worker 到达终态后再** ``remove``——remove 会把停止事件从
        调度器任务表 pop 掉，若 worker 还卡在一次尝试里，它永远看不到停止
        标志而无限重试（僵尸 worker）。等待在工作线程做（受
        ``_CLEAR_ALL_STOP_TIMEOUT`` 上限约束，不卡 UI），完成后经
        ``_clearAllReady`` 回主线程清卡片并提示。
        """
        tids = [
            card.task_id
            for card in self.task_page.getCards()
            if getattr(card, "task_id", None) is not None
        ]
        self.scheduler.stop_all()
        logging.info("一键清空：停止全部任务（共 %d 个）", len(tids))
        self._thread_pool().submit(self._clear_all_worker, tids)

    def _clear_all_worker(self, tids):
        """工作线程：等运行中任务到达终态后，从调度器任务表移除全部任务。

        严禁操作 QWidget；完成后经 ``_clearAllReady`` 回主线程收尾。
        """
        tid_set = set(tids)
        deadline = time.monotonic() + _CLEAR_ALL_STOP_TIMEOUT
        while time.monotonic() < deadline:
            tasks = [
                t for t in self.scheduler.tasks()
                if t.task_id in tid_set
            ]
            if all(t.state != TaskState.RUNNING for t in tasks):
                break
            time.sleep(0.05)
        for tid in tids:
            self.scheduler.remove(tid)
        logging.info("一键清空：已从调度器移除全部任务（共 %d 个）", len(tids))
        self._clearAllReady.emit()

    def _on_clear_all_ready(self):
        """主线程收尾：移除全部任务卡片、清空账号桶并提示。"""
        self.task_page.clear_all()
        self._persist_tasks(force=True)
        InfoBar.success(
            title="已清空",
            content="已清空全部任务",
            orient=Qt.Orientation.Vertical,
            isClosable=True,
            duration=3000,
            position=InfoBarPosition.TOP_RIGHT,
            parent=self._info_parent(),
        )

    def _on_task_params_changed(self, teaching_class_id, params):
        """任务卡片参数改动 → 即时同步给调度器（下一次尝试即生效）。

        直连 ``scheduler.set_task_params``，不经过 ``start()``：运行中改延迟/重复
        次数不必重新点「开始」。任务不存在时调度器返回 False，静默忽略。
        """
        if isinstance(params, dict):
            logging.debug("任务参数变更：%s %s", teaching_class_id, params)
            self.scheduler.set_task_params(teaching_class_id, **params)
            self._persist_tasks(force=True)

    # ------------------------------------------------------------------
    # 调度器信号 → 任务页 / InfoBar
    # ------------------------------------------------------------------

    def _on_task_state_changed(self, teaching_class_id, state):
        card = self.task_page.get_task(teaching_class_id)
        if card is not None:
            card.set_status(_STATE_TEXT.get(state, state))
            # 状态驱动按钮：开始/继续 与 停止 的可用性与文案跟随实际状态
            card.apply_state(state)
        # 状态迁移是持久化的关键时点（强制落盘，保证「停止前状态」不丢）
        self._persist_tasks(force=True)

    def _on_task_progress(self, teaching_class_id, attempts, repeat):
        card = self.task_page.get_task(teaching_class_id)
        if card is not None:
            card.set_progress(attempts, repeat)
        # 计数节流落盘（避免每次尝试都写盘）
        self._persist_tasks()

    def _on_task_seat_check(self, teaching_class_id, count):
        card = self.task_page.get_task(teaching_class_id)
        if card is not None:
            card.set_seat_check(count)
        self._persist_tasks()

    def _on_task_message(self, teaching_class_id, msg):
        card = self.task_page.get_task(teaching_class_id)
        if card is not None:
            card.set_status(msg)

    def _on_task_finished(self, task_id, ok, msg):
        """任务终态：更新卡片、弹 InfoBar；成功时标记 is_choose="1"。

        - 任务已被移除（``task is None``）→ 忽略；
        - 已停止（用户主动 stop）→ 状态已由 taskStateChanged 置为「已停止」，
          不弹失败提示；
        - 成功 → 卡片「成功」+ ``InfoBar.success``，并把本地收藏该课程的
          ``is_choose`` 标记为 ``"1"``（默认不从收藏移除，避免误删）；
        - 失败 → 卡片「失败」+ ``InfoBar.warning``。
        """
        task = self.scheduler.get_task(task_id)
        if task is None:
            return
        if task.state == TaskState.STOPPED:
            return
        # 同一课程可能有多个任务：收藏标记/课程名一律用课程号，不用任务键
        course_id = task.teaching_class_id
        # 终态强制落盘（保存成功/失败结果与计数）
        self._persist_tasks(force=True)
        # 兜底：服务端 msg 可能为 null/空，拼接前统一清洗，绝不出现 "...None"
        msg = (msg or "").strip()
        card = self.task_page.get_task(task_id)
        if card is not None:
            card.set_finished(ok, msg)
        if ok:
            # 同一课程可能有多个任务：一旦其中一个成功，其余同课程任务立即停止，
            # 避免已选中后仍继续发请求（既无意义又有风控风险）。
            self._stop_sibling_tasks(task)
            if self._setting is not None:
                state.update_favorite(
                    self._setting, course_id, {"is_choose": "1"}
                )
                self.favorites_page.refresh_list()
            InfoBar.success(
                title="抢课成功",
                content=f"「{self._course_name(course_id)}」{msg}",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=5000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self._info_parent(),
            )
        else:
            InfoBar.warning(
                title="抢课失败",
                content=msg,
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                duration=5000,
                position=InfoBarPosition.TOP_RIGHT,
                parent=self._info_parent(),
            )

    def _stop_sibling_tasks(self, finished_task):
        """停止同一课程下其余仍在运行/等待的任务（一个成功即全部收手）。

        只停未到终态的同课程任务；``stop()`` 会经 ``taskStateChanged`` 更新对应
        卡片状态并触发落盘，无需在此重复处理。
        """
        for other in self.scheduler.tasks():
            if other.task_id == finished_task.task_id:
                continue
            if other.teaching_class_id != finished_task.teaching_class_id:
                continue
            if other.state in (TaskState.SUCCESS, TaskState.FAILED, TaskState.STOPPED):
                continue
            self.scheduler.stop(other.task_id)

    def _course_name(self, key) -> str:
        """课程名：先按任务键查任务，再按课程号查课程；都没有则回退 key。"""
        task = self.scheduler.get_task(key)
        if task is not None and task.course_name:
            return task.course_name
        course = self._find_course(key)
        if course is not None:
            return course.course_name
        return key

    # ------------------------------------------------------------------
    # 账号菜单（MainPage 顶栏）：退出登录
    # ------------------------------------------------------------------

    def request_logout(self):
        """账号菜单「退出登录」→ 工作线程调 ``client.logout()``，结果经信号回主线程。

        与关闭时自动登出（``logout_on_exit``）的区别：这里是**显式退出**，清掉
        本地会话并回到登录层，但**账号记录保留**（多账号管理：账号密码留在
        accounts 列表与顶层键，下次登录界面上仍可见、可一键回填或自动登录）。
        登出请求走工作线程（网络 IO，不能卡 UI 线程），严禁在线程里碰 QWidget。
        """
        self._thread_pool().submit(self._account_logout_worker)

    def _account_logout_worker(self):
        """工作线程：串行两步登出（logout.do → authlogout.do），**严禁**操作 QWidget。

        登出失败也要 emit：本地清理与回到登录层必须照常执行（用户点了退出登录，
        不能因为服务端没响应就卡在已登录界面）。
        """
        try:
            logout = getattr(self.client, "logout", None)
            if callable(logout):
                logout()
        except Exception as e:  # noqa: BLE001 - 登出失败不影响本地清理
            logging.debug(f"退出登录请求失败：{e}")
        # 停任务 + 按当前账号落盘（工作线程不碰 QWidget；卡片清空在主线程收尾）
        try:
            self._suspend_tasks(clear_cards=False)
        except Exception as e:  # noqa: BLE001
            logging.debug(f"退出登录时挂起任务失败：{e}")
        self._logoutReady.emit()

    def _on_account_logout_ready(self):
        """主线程：清会话（**账号记录保留**）→ 课程页清空 + 切回登录层 → 弹提示。"""
        try:
            self.timetable_page.flush_pending_save()
        except Exception as e:  # noqa: BLE001
            logging.debug("退出前保存课表失败：%s", e)
        if self._setting is not None:
            state.clear_session(self._setting)
            # 显式退出 ≠ 删除账号：user/pwd 与 accounts 列表都保留（多账号
            # 管理），用户回到登录界面可从「已保存的账号」一键回填重新登录
        self._clear_session_only()
        # 清空任务卡片（任务已由 worker 落盘并停止 / 移除，卡片只在主线程清）
        self.task_page.clear_all()
        self._enter_logged_out()
        logging.info("已退出登录并清除本地会话（账号记录保留）")
        InfoBar.success(
            title="已退出登录",
            content="已清除本地会话与保存的账号密码",
            orient=Qt.Orientation.Vertical,
            isClosable=True,
            duration=3000,
            position=InfoBarPosition.TOP_RIGHT,
            parent=self._info_parent(),
        )

    def _enter_logged_out(self):
        """进入未登录态：课程页/结果页清空 + MainPage 切回登录层并隐藏账号按钮。"""
        self._import_pending = None
        self.course_page.reset_to_login()
        self.my_courses_page.clear_results()
        self.my_enroll_page.clear_results()
        try:
            self.timetable_page.reset_for_logout()
        except Exception as e:  # noqa: BLE001
            logging.debug("重置课表页失败：%s", e)
        if self.main_page is not None:
            self.main_page.on_logged_out()

    # ------------------------------------------------------------------
    # 工具
    # ------------------------------------------------------------------

    def _thread_pool(self):
        """返回线程池：宿主 ``program.THREAD_POOL``，无宿主时用本地兜底池。

        与 ``CoursePage._thread_pool`` 同一套兜底机制（立即报名是短请求，不占
        用调度器自有池，避免与抢课任务互相饿死）。
        """
        program = self._program
        if program is not None and hasattr(program, "THREAD_POOL"):
            return program.THREAD_POOL
        if self._fallback_pool is None:
            self._fallback_pool = ThreadPoolExecutor(max_workers=1)
        return self._fallback_pool

    def _info_parent(self):
        """InfoBar / 对话框父窗口：插件主页面（MainPage）。

        需求「插件的所有提示要展示在插件的页面上不是主窗口」：跨页提示一律挂
        ``main_page``（随插件页面显示）；MainPage 尚未创建时（纯装配层测试）
        退回任务页自身 —— 仍是插件页面，绝不挂宿主主窗口。
        """
        if self.main_page is not None:
            return self.main_page
        for page in (self.task_page, self.course_page, self.favorites_page,
                     self.timetable_page):
            if page is not None:
                return page
        return None

    # ------------------------------------------------------------------
    # 关闭时自动退出登录（三层保障）
    # ------------------------------------------------------------------

    def _install_exit_hooks(self):
        """安装关闭登出的第二、三层保障（第一层是 ``addonDelete`` → ``shutdown``）。

        - 第二层：``QApplication.aboutToQuit``（正常退出）；
        - 第三层：宿主主窗口 ``Close`` 事件过滤器（``window`` 非 None 时安装）。
          宿主 ``closeEvent`` 里 ``hideWhenClose`` 为真只是缩到托盘（进程还在，
          不能登出），为假才真的退出 —— 由 ``_CloseEventFilter`` 判断。

        注意（宿主限制）：``program.close()`` 内部直接 ``os._exit(0)``，极端情况下
        （如登出请求卡在网络上）清理来不及执行。因此账号菜单里的「退出登录」
        手动入口必须始终可用，作为保底手段。
        """
        window = self._window
        if window is None:
            # 无宿主窗口（测试环境）：不装全局钩子，避免 XkApp 被 aboutToQuit
            # 长期持有而无法回收
            return
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._on_about_to_quit)
            self._about_to_quit_connected = True
        self._close_filter = _CloseEventFilter(
            self._setting, self.logout_on_exit, window
        )
        window.installEventFilter(self._close_filter)

    def _uninstall_exit_hooks(self):
        """摘掉关闭钩子（``shutdown`` 调用，避免对象销毁后仍被回调）。"""
        if self._about_to_quit_connected:
            self._about_to_quit_connected = False
            app = QApplication.instance()
            if app is not None:
                try:
                    app.aboutToQuit.disconnect(self._on_about_to_quit)
                except Exception as e:
                    logging.debug("断开 aboutToQuit 失败：%s", e)
        if self._close_filter is not None and self._window is not None:
            try:
                self._window.removeEventFilter(self._close_filter)
            except Exception as e:
                logging.debug("移除关闭事件过滤器失败：%s", e)
            self._close_filter = None

    def _on_about_to_quit(self):
        """``QApplication.aboutToQuit`` 槽：任何异常都不得阻止退出。"""
        try:
            self.logout_on_exit()
        except Exception:
            logging.exception("退出时登出失败")

    def logout_on_exit(self, timeout: float = _LOGOUT_TIMEOUT) -> bool:
        """关闭时退出登录：串行两步，短超时，全异常兜底，返回是否成功。

        规格（网页源码确证）：``POST /student/logout.do``（体 ``studentNumber``）
        → 成功后 ``POST /student/authlogout.do``（体空），由 ``client.logout()``
        封装。**不调用 CAS 登出**（本页 ``loginType='ldap'``，CAS 分支不触发，且会
        踢掉用户统一身份认证的单点登录）。

        设计约束：
        - 未登录（无 token）或客户端不支持 logout → 直接返回，不发请求；
        - 用**独立守护线程**执行并 ``join(timeout)``（默认 3 秒），不依赖宿主
          线程池的生命周期，也绝不把关闭流程拖过 3 秒；
        - 任何异常都吞掉（调用方是关闭流程，抛异常会中断退出）；
        - 只清会话（``state.clear_session`` + 客户端内存会话），**保留本地保存的
          账号密码**，留给下次启动自动登录；
        - ``_logout_done`` 保证三层保障只真正执行一次。
        """
        if self._logout_done:
            return False
        client = self.client
        if not getattr(client, "token", ""):
            return False  # 未登录，没有会话可释放
        logout = getattr(client, "logout", None)
        if not callable(logout):
            return False
        self._logout_done = True

        box = {}

        def worker():
            try:
                box["result"] = logout()
            except Exception as e:  # noqa: BLE001 - 关闭流程吞掉一切
                box["error"] = e

        thread = threading.Thread(target=worker, name="xk-logout", daemon=True)
        try:
            thread.start()
        except Exception as e:
            logging.debug(f"启动登出线程失败：{e}")
            return False
        thread.join(timeout)
        if thread.is_alive():
            logging.warning("退出登录超时（%.1fs），放弃等待", timeout)
        try:
            self._clear_session_only()
        except Exception as e:
            logging.debug(f"清理本地会话失败：{e}")
        result = box.get("result")
        if isinstance(result, (tuple, list)) and result:
            return bool(result[0])
        return bool(result)

    def _clear_session_only(self):
        """只清会话（本地 + 客户端内存），**保留**本地保存的账号密码。"""
        if self._setting is not None:
            state.clear_session(self._setting)
        client = self.client
        if hasattr(client, "clear_session"):
            client.clear_session()
        else:
            client.token = ""
            client.student_code = ""
            session = getattr(client, "session", None)
            if session is not None and hasattr(session, "cookies"):
                session.cookies.clear()

    def shutdown(self):
        """退出登录 + 停止调度器并关闭线程池（供 addonDelete 调用）。

        第一层关闭保障：宿主卸载插件 / 正常关闭时调用。登出失败不影响后续清理。
        """
        try:
            self.timetable_page.flush_pending_save()
        except Exception as e:  # noqa: BLE001
            logging.debug("关闭前保存课表失败：%s", e)
        try:
            self.logout_on_exit()
        except Exception:
            logging.exception("关闭时退出登录失败")
        self._uninstall_exit_hooks()
        # 关闭前先按「停止前状态」落盘（RUNNING 等），随后抑制 worker 收尾产生的
        # STOPPED 终态再次写盘，保证重启后能恢复关闭前的开始/结束状态
        self._persist_tasks(force=True)
        self._suppress_task_persist = True
        self.scheduler.shutdown()
