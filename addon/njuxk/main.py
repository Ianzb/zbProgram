import logging

from app.addon import *

try:
    from zbProgram.app.addon import *
except Exception as e:
    # 兜底语义不变：导入失败不抛异常，回退 app.addon；仅留 debug 日志便于排查
    logging.debug("zbProgram.app.addon 导入失败，回退 app.addon：%s", e)

from qtpy.QtCore import QPoint, Signal
from qtpy.QtWidgets import QHBoxLayout, QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import (
    Action,
    BodyLabel,
    FluentIcon as FIF,
    InfoBadge,
    InfoBadgePosition,
    PushButton,
    RoundMenu,
    SubtitleLabel,
    ToolButton,
)

import zbWidgetLib as zbw

from .ui.layout import LOGIN_CARD_MAX_WIDTH, SPACING, apply_page_margins
from .ui.login import LoginCard

addonBase = AddonBase()

# 全局应用装配层实例（addonInit 创建，addonDelete 关闭）
xk_app = None


def addonInit():
    global program, setting, window, progressCenter, addonInfo, xk_app
    program = addonBase.program
    setting = addonBase.setting
    window = addonBase.window
    progressCenter = addonBase.progress_center
    addonInfo = addonBase.addon_info
    # 注册默认设置项（单一数据源：core.settings.DEFAULTS，键名不变）
    from .core.settings import register_defaults
    register_defaults(setting)
    # 创建应用装配层（调度器 ↔ 选课/收藏/任务 三页接线）
    # window 用于安装关闭事件过滤器：宿主关闭窗口真的退出时自动调用退出登录 API
    from .core.app import XkApp
    xk_app = XkApp(setting=setting, program=program, window=window)


def addonDelete():
    # 关闭时先调退出登录 API（logout.do → authlogout.do，串行两步，短超时兜底），
    # 再关闭调度器线程池与定时器；不得抛异常（异常留日志，便于排查）
    global xk_app
    try:
        if xk_app is not None:
            xk_app.shutdown()
    except Exception:
        logging.exception("关闭选课插件失败")
    finally:
        xk_app = None


def addonWidget():
    global xk_app
    if xk_app is None:
        from .core.app import XkApp
        xk_app = XkApp(setting=setting, program=program, window=window)
    return MainPage(window, xk_app)


class MainPage(QWidget):
    """南大选课主页面：顶栏（标题 + 账号按钮）+ 登录层/页签层堆叠。

    结构（需求「登录界面处于三个标签页上层」「账号按钮显示在页签区域之外的
    右上角」）::

        MainPage(QWidget)
        ├── 顶栏（左：标题「南大选课」；右：账号按钮 + 下拉菜单）
        └── QStackedWidget
            ├── index 0: 登录层（LoginCard 居中）
            └── index 1: BasicTabPage（选课 / 课表 / 收藏 / 任务 / 我的课程 / 我的报名）

    - 未登录：堆叠停在登录层（三页签被盖住，不可见也不可切换），账号按钮隐藏；
    - 登录成功：切到页签层，账号按钮显示学号；
    - 登出（账号菜单）：切回登录层，账号按钮隐藏。

    登录态判定与切换由装配层 ``XkApp`` 编排（``attach_main_page`` 接线）；
    本页只提供登录层 / 页签层 / 账号按钮的展示与切换方法。

    宿主契约：``addonWidget()`` 返回对象仍提供 ``title()`` / ``icon()``。
    """

    #: 插件最高层级页面标记：``ui.info.info_parent`` 沿 parent 链据此找到本页，
    #: 使所有 InfoBar / 遮罩 / 对话框统一挂到这里（见需求「统一通知挂最高层级」）
    _is_main_page = True

    #: 点击顶栏「设置」按钮（由装配层 XkApp 接线 → 打开 SettingsDialog）
    settingsRequested = Signal()

    def title(self):
        return "南大选课"

    def icon(self):
        return FIF.EDUCATION

    def __init__(self, parent=None, app=None):
        super().__init__(parent)
        self._app = app
        self.login_card = None
        self._build_ui()
        if app is not None:
            self._build_login_layer(app)
            self._build_tabs(app)
            # 回填装配层引用并接线登录态：
            # 登录卡成功 → 页签层；课程页会话失效 → 切回登录层
            app.attach_main_page(self)
            self.sync_login_state()
        else:
            # 占位分支（app is None）：保持构造可用，直接显示占位页签
            self._build_placeholder_tabs()
            self.stack.setCurrentWidget(self.tabs)

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------

    def _build_ui(self):
        # 页面级边距/间距统一取自 ui.layout（与各页同一套常量，不写死）。
        # 底部边距为 0：滚动列表页本身也去掉了底部边距，这里再收掉容器边距，
        # 使列表滚动到窗口最下方时无留白。
        root = QVBoxLayout(self)
        apply_page_margins(root, bottom=0)

        # ---- 顶栏：左标题 + 右账号按钮（页签区域之外的插件页级常驻区域）----
        self.topBar = QWidget(self)
        topLayout = QHBoxLayout(self.topBar)
        topLayout.setContentsMargins(0, 0, 0, 0)
        topLayout.setSpacing(SPACING)
        self.titleLabel = SubtitleLabel("南大选课", self.topBar)
        topLayout.addWidget(self.titleLabel)
        topLayout.addStretch(1)
        self.accountButton = PushButton(FIF.PEOPLE, "未登录", self.topBar)
        self.accountButton.setToolTip("当前账号：点击打开菜单（退出登录）")
        self.accountButton.setVisible(False)
        self.accountButton.clicked.connect(self._show_account_menu)
        topLayout.addWidget(self.accountButton)
        # 设置入口（需求：位于账号按钮右侧）。始终可见（含未登录）——设置是
        # 全局默认值，不依赖登录态；点击只发信号，弹窗由装配层 XkApp 打开
        self.settingsButton = ToolButton(FIF.SETTING, self.topBar)
        self.settingsButton.setToolTip("设置")
        self.settingsButton.clicked.connect(self.settingsRequested.emit)
        topLayout.addWidget(self.settingsButton)
        root.addWidget(self.topBar)

        # ---- 登录层 / 页签层堆叠：未登录停在登录层，三页签被盖住不可切换 ----
        self.stack = QStackedWidget(self)
        root.addWidget(self.stack, 1)

        # index 0: 登录层（LoginCard 由 _build_login_layer 填充）
        self.loginLayer = QWidget(self)
        self.stack.addWidget(self.loginLayer)

        self._build_account_menu()

    def _build_login_layer(self, app):
        """登录层（index 0）：LoginCard 居中 + 限宽（复用登录卡组件）。"""
        loginLayout = QVBoxLayout(self.loginLayer)
        loginLayout.setContentsMargins(0, 0, 0, 0)
        loginLayout.addStretch(1)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)
        self.login_card = LoginCard(
            client=app.client, program=app.program, setting=app.setting,
            main_page=self,
        )
        self.login_card.setMaximumWidth(LOGIN_CARD_MAX_WIDTH)
        row.addWidget(self.login_card)
        row.addStretch(1)
        loginLayout.addLayout(row)
        loginLayout.addStretch(1)

    def _build_tabs(self, app):
        """页签层（index 1）：选课 / 课表 / 收藏 / 任务 / 我的课程 / 我的报名 六个页签。"""
        self.tabs = zbw.BasicTabPage(self)
        self.tabs.addPage(app.course_page, "选课", FIF.EDUCATION)
        self.tabs.addPage(app.timetable_page, "课表", FIF.CALENDAR)
        self.tabs.addPage(app.favorites_page, "收藏", FIF.HEART)
        self.tabs.addPage(app.task_page, "任务", FIF.PLAY)
        # 选课结果两页（courseResult.do）：我的报名（报名/抽签队列，other=01）/
        # 我的课程（已选中，other=99）
        self.tabs.addPage(app.my_enroll_page, "我的报名", FIF.SEND)
        self.tabs.addPage(app.my_courses_page, "我的课程", FIF.ACCEPT)
        # 页签切换 → 结果页按需刷新（置脏或从未加载过才拉取，见
        # CourseResultPage.on_shown）；currentChanged 在页签填充期间也会发
        # （首个 addPage），槽里对非结果页直接 no-op
        self.tabs.stackedWidget.currentChanged.connect(self._on_tab_changed)
        self.stack.addWidget(self.tabs)
        # 任务页签数字徽标（当前任务数量），随任务增删实时更新
        self._setup_task_badge(app)

    def _setup_task_badge(self, app):
        """在「任务」页签上挂一个数字徽标（qfluentwidgets InfoBadge）。

        徽标附着在 ``Pivot`` 的「任务」项（``PivotItem``）右上角；数量为 0 时
        隐藏。任务卡片增删经 ``app.task_page.cardCountChanged`` 通知刷新。

        位置修正：``InfoBadgePosition.TOP_RIGHT`` 把徽标**中心**对到页签右上角，
        徽标有一半越过页签顶边，会被上方组件（页头 / Pivot 顶边）挡住（用户
        实测反馈）。这里把 manager 算出的位置整体下移半个徽标高度，改为顶边
        对齐，使徽标完整落在页签内；resize/move 时 manager 仍走同一份位置逻辑。
        """
        item = getattr(self.tabs.pivot, "items", {}).get("任务")
        if item is None:
            return
        self._taskBadge = InfoBadge.attension(
            "0",
            parent=self.tabs.pivot,
            target=item,
            position=InfoBadgePosition.TOP_RIGHT,
        )
        manager = self._taskBadge.manager
        if manager is not None:
            base_position = manager.position

            def _nudged_position():
                # TOP_RIGHT 默认把徽标**中心**对到页签右上角（一半越过顶边、一半
                # 探出右边）。这里整体往左下挪：左移半个徽标宽（右边缘与页签右边缘
                # 对齐）、下移一个徽标高（落在页签内侧中上部），避免被上方组件挡住。
                pos = base_position()
                return QPoint(
                    pos.x() - self._taskBadge.width() // 2,
                    pos.y() + self._taskBadge.height(),
                )

            manager.position = _nudged_position
        self._taskBadge.hide()
        app.task_page.cardCountChanged.connect(self._on_task_count_changed)

    def _on_task_count_changed(self, count):
        """任务数量变化：更新/隐藏任务页签徽标。"""
        badge = getattr(self, "_taskBadge", None)
        if badge is None:
            return
        if count and count > 0:
            badge.setText(str(int(count)))
            badge.adjustSize()
            badge.show()
            if badge.manager is not None:
                badge.move(badge.manager.position())
        else:
            badge.hide()

    def _on_tab_changed(self, index):
        """页签切换：结果页置脏/从未加载过时刷新；课表页按需刷新服务器课程层。"""
        app = self._app
        if app is None:
            return
        widget = self.tabs.stackedWidget.widget(index)
        if widget is app.timetable_page:
            app.timetable_page.on_shown()
            return
        for page in (app.my_courses_page, app.my_enroll_page):
            if widget is page:
                page.on_shown()

    def _build_placeholder_tabs(self):
        """占位页签（app is None 时保持构造可用）。"""
        self.tabs = zbw.BasicTabPage(self)
        self.tabs.addPage(BodyLabel("选课页占位", self), "选课", FIF.EDUCATION)
        self.tabs.addPage(BodyLabel("课表页占位", self), "课表", FIF.CALENDAR)
        self.tabs.addPage(BodyLabel("收藏页占位", self), "收藏", FIF.HEART)
        self.tabs.addPage(BodyLabel("任务页占位", self), "任务", FIF.PLAY)
        self.stack.addWidget(self.tabs)

    # ------------------------------------------------------------------
    # 登录态切换
    # ------------------------------------------------------------------

    def sync_login_state(self):
        """启动登录态判定：已登录 → 页签层；本地存了账号 → 自动登录；否则登录层。"""
        app = self._app
        if app is None:
            return
        if app.course_page.is_logged_in():
            self.enter_logged_in(
                str(getattr(app.client, "student_code", "") or "")
            )
            # 恢复当前账号的收藏与抢课任务（含继续运行关闭前运行中的任务）
            app.load_account_data()
        elif app.course_page.has_saved_account():
            # 重启后没有可用会话，但本地存了账号密码 → 自动重新登录一次
            app.start_auto_login()
        else:
            self.show_login_layer()

    def enter_logged_in(self, student_code: str = ""):
        """登录成功：切到页签层，账号按钮显示学号。"""
        self.stack.setCurrentWidget(self.tabs)
        self.set_account(student_code)

    def show_login_layer(self):
        """未登录：切回登录层（三页签被盖住，不可见也不可切换），账号按钮隐藏。

        每次切回登录层都复位登录卡（清空状态标签 / 恢复按钮 / 关闭遗留
        Loading），避免上一次登录的「登录成功」文案残留（用户实测反馈）。
        覆盖三条路径：启动初始态、账号菜单登出完成、课程页会话失效。
        """
        self.stack.setCurrentWidget(self.loginLayer)
        if self.login_card is not None:
            self.login_card.reset()
        self.set_account("")

    def on_logged_out(self):
        """登出收尾：切回登录层并隐藏账号按钮。"""
        self.show_login_layer()

    def set_account(self, student_code: str):
        """显示当前账号（学号）；空串表示未登录，此时隐藏账号按钮。"""
        code = (student_code or "").strip()
        self.accountButton.setText(code or "未登录")
        self.accountButton.setVisible(bool(code))

    # ------------------------------------------------------------------
    # 登录卡状态反馈（启动自动登录期间由装配层调用）
    # ------------------------------------------------------------------

    def set_login_busy(self, busy: bool, status_text: str = ""):
        """自动登录期间禁用登录按钮并显示状态文案。"""
        if self.login_card is None:
            return
        self.login_card.loginButton.setEnabled(not busy)
        if status_text:
            self.login_card.statusLabel.setText(status_text)

    def set_login_status(self, text: str):
        """更新登录卡状态标签（自动登录结果等）。"""
        if self.login_card is not None:
            self.login_card.statusLabel.setText(text)

    # ------------------------------------------------------------------
    # 顶栏账号菜单（自选课页迁来）：退出登录
    # ------------------------------------------------------------------

    def _build_account_menu(self):
        """账号下拉菜单：退出登录（交给装配层执行）。

        菜单项用 ``Action`` 持有，测试可直接 ``trigger()`` 断言行为，不必依赖
        菜单的弹出动画或坐标命中。
        """
        self.accountMenu = RoundMenu(parent=self)
        self.logoutAction = Action(FIF.POWER_BUTTON, "退出登录")
        self.logoutAction.triggered.connect(self._on_logout_action)
        self.accountMenu.addAction(self.logoutAction)

    def _show_account_menu(self):
        """点击账号按钮 → 在按钮下方弹出菜单（``popup`` 非阻塞，不用 ``exec``）。"""
        if self._app is None:
            return
        pos = self.accountButton.mapToGlobal(
            QPoint(0, self.accountButton.height())
        )
        self.accountMenu.popup(pos)

    def _on_logout_action(self):
        if self._app is not None:
            self._app.request_logout()
