# zb小程序插件开发与 API 文档

> 适用版本：zbProgram 5.12.3（Addon API 9）

本文档说明 zb小程序（下称“宿主”）的插件结构、配置字段、生命周期，以及插件可用的宿主 API。插件代码位于 `addon/<id>/`，最小可运行示例见 [`addon/example`](../addon/example)。

---

## 1. 快速开始

### 1.1 目录结构

一个插件是一个标准 Python 包：

```text
addon/myaddon/
├─ addon.json       # 插件元信息（必需）
├─ __init__.py      # 插件包入口，导出生命周期函数（必需）
├─ main.py          # 插件主模块（推荐，文件名不固定）
├─ myaddon.png      # 插件图标（可选）
└─ icons/           # 自定义图标目录（可选）
```

- 文件夹名称必须与 `addon.json` 中的 `id` 一致，宿主按 `id` 导入模块并定位插件目录。
- 开发时把插件放在仓库的 `addon/` 下，启动源码版程序即可直接加载，无需安装到数据目录。

### 1.2 最小示例

`addon/myaddon/__init__.py`：

```python
from .main import *
```

`addon/myaddon/main.py`：

```python
import logging

from app.addon import *

try:
    from zbProgram.app.addon import *
except Exception:
    pass

import zbToolLib as zb
import zbWidgetLib as zbw
from zbWidgetLib import ZBF
from qfluentwidgets import FluentIcon as FIF

addonBase = AddonBase()


def addonInit():
    global program, setting, window, progress_center, addon_info
    program = addonBase.program
    setting = addonBase.setting
    window = addonBase.window
    progress_center = addonBase.progress_center
    addon_info = addonBase.addon_info

    # 注册插件默认设置（保存于 addonSettings/<id>/ 命名空间）
    setting.adds({"enabled": True, "interval": 1.0})


def addonDelete():
    # 卸载 / 更新插件时调用：停止线程与定时器、释放资源；不要抛出异常
    pass


def addonWidget():
    return MainPage(window)


class MainPage(zbw.BasicPage):
    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setTitle("我的插件")
        self.setIcon(FIF.HOME)
```

`addon/myaddon/addon.json`：

```json
{
  "id": "myaddon",
  "name": "我的插件",
  "author": "Your Name",
  "description": "插件简介",
  "version": "1.0.0",
  "version_code": 1,
  "api_version": 9,
  "icon": "myaddon.png",
  "file": "https://drive.ianzb.cn/code/zbProgram/addon/myaddon/myaddon.zip",
  "history": {
    "1.0.0": {
      "time": "2026年1月1日",
      "log": "首个版本。"
    }
  },
  "packages": [],
  "url": "https://drive.ianzb.cn/code/zbProgram/addon/myaddon/addon.json"
}
```

### 1.3 开发与运行

项目使用 [uv](https://docs.astral.sh/uv/) 管理 Python 与依赖：

```bash
uv sync
uv run python zbProgram/main.pyw
```

- 源码运行时，宿主的 `program.ADDON_PATH` 指向仓库根目录的 `addon/`。
- 打包运行时，`program.ADDON_PATH` 指向 `%USERPROFILE%\zb\addon`。
- 修改插件代码后，可在宿主主页对插件执行“重新安装”以重载；插件初始化逻辑有异常时，出错信息会写入 `%USERPROFILE%\zb\logging.log`。

---

## 2. `addon.json` 字段说明

| 字段           | 类型   | 必填 | 说明                                                                                                    |
|----------------|--------|------|---------------------------------------------------------------------------------------------------------|
| `id`           | string | 是   | 插件唯一标识；必须与插件目录名、Python 包名一致                                                         |
| `name`         | string | 是   | 插件显示名称                                                                                            |
| `author`       | string | 否   | 作者                                                                                                    |
| `description`  | string | 否   | 插件简介，显示在插件信息弹窗与插件卡片中                                                                |
| `version`      | string | 是   | 版本号，如 `1.0.0`                                                                                      |
| `version_code` | int    | 是   | 版本序数，用于判断更新：在线 `version_code` 大于本地显示“更新”，相等显示“重新安装”，小于显示“降级”      |
| `api_version`  | int    | 是   | 插件 API 版本；当前宿主对应 `program.ADDON_API_VERSION = 9`                                             |
| `icon`         | string | 否   | 插件图标：相对插件目录的文件路径，或完整 URL；为空表示不显示图标                                        |
| `file`         | string | 否   | 插件 zip 包地址；在线安装/更新时下载并解压到插件目录（在线发布时必填）                                  |
| `history`      | object | 否   | 更新日志，格式为 `{ "版本号": { "time": "日期", "log": "日志" } }`；宿主按当前 `version` 取对应条目展示 |
| `packages`     | array  | 否   | 运行库依赖列表，每项为 requirement 字符串，如 `["onnxruntime>=1.20.0"]`                                 |
| `url`          | string | 否   | 当前 `addon.json` 的在线地址，通常由发布工作流写入                                                      |

补充说明：

- **`api_version`**：当前宿主为 9。当插件加载失败且 `api_version` 与宿主不一致时，界面提示“与当前程序版本不兼容”；`api_version` 一致但初始化抛异常时提示安装失败。
- **`packages`**：在线安装时，宿主会在解压插件 zip 前把依赖安装到 `program.PACKAGE_PATH`（`%USERPROFILE%\zb\package`，已加入 `sys.path`）。安装逻辑只接受与当前 Python 版本、操作系统匹配的 wheel（来源为阿里云 PyPI 镜像），不支持源码构建。
- **zip 包结构**：`file` 指向的 zip 解压后，`addon.json` 与 `__init__.py` 应直接位于插件目录根下（由发布工作流对插件目录打包得到）。
- **插件索引**：`addon/addon.json` 维护“插件 ID → `addon.json` 地址”的映射，宿主主页据此拉取在线插件列表。

### 发布流程

仓库提供 `.github/workflows/addon-release.yml`（手动触发）：

1. 输入 `addon_id`、可选的 `version` 与 `changelog`；
2. 若指定了新版本，自动更新 `addon.json` 的 `version`、递增 `version_code` 并写入 `history`；
3. 将 `icon`、`file`、`url` 改写为 `https://drive.ianzb.cn/code/zbProgram/addon/<id>/...` 直链；
4. 打包插件目录为 `<id>.zip` 并上传 zip、图标、`addon.json`；
5. 更新并上传 `addon/addon.json` 索引。

---

## 3. 生命周期与宿主调用时序

宿主启动时遍历 `program.ADDON_PATH` 下的一级子目录，读取其中的 `addon.json`，然后按以下顺序加载每个插件：

1. **导入模块**：以 `id` 为模块名执行 `importlib.import_module(id)` 并 `reload`。  
   因此 `__init__.py` 必须导出模块级 `addonBase` 以及下面的生命周期函数。
2. **注入对象**：调用 `addonBase.set(program, setting, manager, window, progress_center, addon_info)`。
3. **初始化**：调用 `addonInit()`。注册默认设置、创建后台服务/定时器/线程池等。
4. **创建页面**：调用 `addonWidget()` 获取主页面对象，再由宿主注册到导航栏：  
   `window.addPage(widget, widget.title(), widget.icon(), "scroll")`。
5. **显示**：页面加入左侧导航“滚动”分组，点击导航项即可切换。

### 生命周期函数契约

| 名称            | 必需 | 说明                                                                                                                                 |
|-----------------|------|--------------------------------------------------------------------------------------------------------------------------------------|
| `addonBase`     | 是   | 模块级 `AddonBase()` 实例，宿主后续通过它注入依赖                                                                                    |
| `addonInit()`   | 是   | 无参无返回值；读取 `addonBase` 上的注入对象、注册设置默认值、初始化服务（不要在此创建页面控件）                                      |
| `addonWidget()` | 是   | 无参；返回插件主页面 `QWidget`，该对象必须提供可调用的 `title() -> str` 与 `icon()`（`zbw.BasicPage` / `zbw.BasicTab` 等基类已提供） |
| `addonDelete()` | 建议 | 无参；在插件**卸载**或**更新/重载**时由宿主调用，负责停止线程/定时器、关闭资源；不得抛出异常                                         |

### 更新、卸载与退出

- **更新 / 重新安装**：宿主先调用旧模块的 `addonDelete()`，移除旧导航页，重新导入模块并依次执行 `set → addonInit → addonWidget → addPage`，随后提示重启程序以完全生效。
- **卸载**：宿主调用 `addonDelete()`，移除导航页，并递归删除 `program.ADDON_PATH/<id>` 目录。
- **程序退出**：宿主通过 `program.close()` 直接 `os._exit(0)` 退出，**不会调用 `addonDelete()`**。需要退出前清理的逻辑请及时持久化状态，或监听 `window` 的关闭事件（可在 `window` 上安装事件过滤器）。
- **页面标题**：导航项以 `widget.title()` 为标识，卸载/更新时宿主按同名移除；插件页面标题应保持稳定且不与其它插件重名，然后 `title()` 返回的字符串应与页面显示名称一致。

---

## 4. `AddonBase` 注入对象

`addonBase` 在 `addonInit()` 之前已完成依赖注入，可读取以下属性：

| 属性                        | 类型                | 说明                                                        |
|-----------------------------|---------------------|-------------------------------------------------------------|
| `addonBase.program`         | `Program`           | 宿主程序信息与全局能力（路径、线程池、重启/关闭等）         |
| `addonBase.setting`         | `AddonSettingProxy` | 带插件命名空间的设置接口，支持回退读取全局设置              |
| `addonBase.window`          | `Window`            | 宿主主窗口（`zbw.Window` 子类，负责导航、托盘、任务中心等） |
| `addonBase.progress_center` | `ProgressCenter`    | 任务中心，用于创建进度任务、下载任务                        |
| `addonBase.addon_info`      | `dict`              | 当前插件的 `addon.json` 数据                                |
| `addonBase.manager`         | `Manager`           | 宿主共享注册表；一般插件无需使用                            |

插件目录路径：

| 成员                       | 说明                                                    |
|----------------------------|---------------------------------------------------------|
| `addonBase.addon_path`     | 属性，返回插件目录绝对路径（`program.ADDON_PATH/<id>`） |
| `addonBase.getAddonPath()` | 方法，返回同上路径                                      |
| `addonBase.addonPath()`    | `getAddonPath()` 的别名                                 |

兼容说明：当 `addon_info["api_version"] <= 5` 时，`AddonBase` 还会提供旧命名 `progressCenter`、`addonInfo`；新插件请统一使用 `progress_center` 与 `addon_info`。

---

## 5. `program` API

`program` 是宿主程序信息与运行期能力的全局对象。

### 5.1 程序信息

| 属性                                                        | 示例 / 说明                 |
|-------------------------------------------------------------|-----------------------------|
| `program.NAME`                                              | 程序名称（`zb小程序`）      |
| `program.PROJECT_NAME`                                      | 项目名（`zbProgram`）       |
| `program.VERSION`                                           | 程序版本号（如 `5.12.3`）   |
| `program.VERSION_CODE`                                      | 版本序数（整数）            |
| `program.ADDON_API_VERSION`                                 | 插件 API 版本（当前为 `9`） |
| `program.CORE_VERSION`                                      | 内核版本号                  |
| `program.TITLE`                                             | `"{NAME} {VERSION}"`        |
| `program.URL` / `program.GITHUB_URL` / `program.AUTHOR_URL` | 相关链接                    |
| `program.AUTHOR_NAME` / `program.LICENSE` / `program.INFO`  | 作者、许可证、版权信息      |

### 5.2 路径

| 属性 / 方法                                 | 说明                                                                     |
|---------------------------------------------|--------------------------------------------------------------------------|
| `program.MAIN_FILE_PATH` / `MAIN_FILE_NAME` | 主程序文件路径 / 文件名                                                  |
| `program.INSTALL_PATH`                      | 程序安装目录                                                             |
| `program.RESOURCE_PATH`                     | 程序资源目录；`program.resource(*args)` 拼接其下路径                     |
| `program.DATA_PATH`                         | 程序用户数据目录：`%USERPROFILE%\zb`                                     |
| `program.SETTING_FILE_PATH`                 | 全局设置文件：`%USERPROFILE%\zb\settings.json`                           |
| `program.LOGGING_FILE_PATH`                 | 日志文件：`%USERPROFILE%\zb\logging.log`                                 |
| `program.ADDON_PATH`                        | 插件目录：源码运行为 `<仓库>/addon`，打包运行为 `%USERPROFILE%\zb\addon` |
| `program.PACKAGE_PATH`                      | 插件运行库目录：`%USERPROFILE%\zb\package`                               |
| `program.cache(*args)`                      | 程序缓存目录：`%TEMP%\zb小程序\...`                                      |

### 5.3 运行期能力

| 成员                              | 说明                                                  |
|-----------------------------------|-------------------------------------------------------|
| `program.ICON`                    | 程序图标路径（属性）                                  |
| `program.PID`                     | 当前进程 PID                                          |
| `program.STARTUP_ARGUMENT`        | 启动参数列表                                          |
| `program.isStartup`               | 是否为开机自启动拉起（属性）                          |
| `program.isExe`                   | 是否为打包后的 exe 运行（属性）                       |
| `program.THREAD_POOL`             | 全局 `ThreadPoolExecutor`，插件耗时任务推荐提交到此处 |
| `program.close()`                 | 立即退出程序（内部 `os._exit(0)`）                    |
| `program.restart()`               | 启动新进程并退出当前进程（仅 exe 模式会重新拉起）     |
| `program.checkStartup()`          | 检查是否已设置开机自启动                              |
| `program.addToStartup(mode=True)` | 添加 / 移除开机自启动项                               |

> 不建议插件调用 `program.close()` / `program.restart()` 做常规清理；关闭前请自行保存状态。

---

## 6. 设置 API（`setting` / `AddonSettingProxy`）

宿主使用单个 JSON 文件保存设置（`program.SETTING_FILE_PATH`），并按“斜杠路径”读写。插件拿到的 `addonBase.setting` 是 `AddonSettingProxy`，会自动把插件的所有读写隔离到：

```text
addonSettings/<插件 id>/<键名>
```

### 6.1 方法

| 方法                                                                             | 说明                                                                                                                          |
|----------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------|
| `get(name, use_addon_path=True)` / `read(name, use_addon_path=True)`             | 读取设置。默认先读 `addonSettings/<id>/<name>`，不存在时回退读取同名全局设置与默认值；`use_addon_path=False` 时直接读全局路径 |
| `set(name, data, use_addon_path=True)` / `save(name, data, use_addon_path=True)` | 写入设置并立即落盘，同时触发变更信号。默认写入插件命名空间                                                                    |
| `add(name, default, use_addon_path=True)`                                        | 注册默认值；当前已保存设置缺少该项时写入默认值                                                                                |
| `adds(defaults: dict, use_addon_path=True)`                                      | 批量注册默认值，推荐在 `addonInit()` 中调用                                                                                   |
| `delete(name, use_addon_path=True)`                                              | 删除已保存的设置项，返回是否成功                                                                                              |
| `reset(name=None, use_addon_path=True)`                                          | 重置指定设置项为默认值；`name=None` 时重置该插件命名空间下的设置                                                              |
| `list_settings(use_addon_path=True)`                                             | 列出当前插件命名空间下的设置路径                                                                                              |
| `connect(func, use_addon_path=True)` / `disconnect(func)`                        | 连接 / 断开设置变更回调，回调参数为变更的路径字符串                                                                           |

### 6.2 信号

| 信号                                | 说明                                                                                                  |
|-------------------------------------|-------------------------------------------------------------------------------------------------------|
| `changeSignal(str)`                 | 设置变更时发出；属于本插件命名空间的路径会自动去掉 `addonSettings/<id>/` 前缀，其它全局设置保持原路径 |
| `changeSignalWithoutAddonPath(str)` | 始终发出原始完整路径；`connect(func, use_addon_path=False)` 连接到该信号                              |

> 设置文件被外部修改时，宿主也会检测并触发变更信号，可用于配置热重载。

### 6.3 使用示例

```python
def addonInit():
    setting.adds({
        "enabled": True,
        "interval": 1.0,
    })
    setting.connect(on_setting_changed)


def on_setting_changed(key: str):
    if key == "interval":
        logging.info("interval 已更新为 %s", setting.read("interval"))


# 写入：保存到 addonSettings/<id>/interval
setting.save("interval", 2.5)

# 读取插件设置
value = setting.read("interval")

# 读取宿主全局设置（插件命名空间没有 downloadPath，会回退到全局值）
download_dir = setting.read("downloadPath")
```

### 6.4 宿主全局设置项

| 键              | 默认值                               | 说明                                                  |
|-----------------|--------------------------------------|-------------------------------------------------------|
| `theme`         | `"Theme.AUTO"`                       | 界面主题：`Theme.AUTO` / `Theme.LIGHT` / `Theme.DARK` |
| `themeColor`    | `"default"`                          | 主题色，颜色值或 `default`                            |
| `autoHide`      | `True`                               | 开机自启动时隐藏主窗口                                |
| `downloadPath`  | 系统下载文件夹（`zb.DOWNLOAD_PATH`） | 默认下载目录                                          |
| `windowEffect`  | `"Mica"`                             | 窗口背景特效                                          |
| `showTray`      | `True`                               | 是否显示托盘图标                                      |
| `hideWhenClose` | `True`                               | 关闭窗口时隐藏到托盘而不退出                          |
| `showWindow`    | `False`                              | 保留项（当前主程序未使用）                            |
| `addonSettings` | `{}`                                 | 插件设置容器，由代理维护，插件不要直接操作            |

---

## 7. 窗口与界面 API

### 7.1 `window`

`addonBase.window` 是 `Window` 实例（继承 `zbw.Window` / `FluentWindow`），常用成员：

| 成员                                            | 说明                                                       |
|-------------------------------------------------|------------------------------------------------------------|
| `window.mainPage` / `settingPage` / `aboutPage` | 宿主内置页面                                               |
| `window.progressCenter`                         | 任务中心实例（等价于 `addonBase.progress_center`）         |
| `window.showProgressCenter()`                   | 展开任务中心浮层                                           |
| `window.tray`                                   | 系统托盘对象，`showTrayMessage(title, msg)` 可发送托盘通知 |
| `window.initFinished`                           | 主窗口初始化完成信号                                       |
| `window.showSignal`                             | 主窗口显示 / 每次显示时发出的信号，可用于刷新界面          |

注册到导航栏的页面由宿主通过 `window.addPage(widget, widget.title(), widget.icon(), "scroll")` 完成，插件无需自行调用 `addPage`。

### 7.2 页面基类（`zbWidgetLib`）

从 `zbWidgetLib`（`import zbWidgetLib as zbw`）可直接使用：

| 类                                                                             | 用途                                                                                                                                 |
|--------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------|
| `zbw.BasicPage`                                                                | 带标题栏、标题/副标题与滚动区域的页面，内置 `vBoxLayout`；通过 `setTitle()` / `setIcon()` 设置标题与图标                             |
| `zbw.BasicTab`                                                                 | 无外边距的滚动页面，内置 `vBoxLayout`（适合简单页面）                                                                                |
| `zbw.BasicTabPage`                                                             | 顶部 `Pivot` 页签 + `QStackedWidget` 的多页容器；`addPage(widget, name, icon)`、`setPage(name)`、`getPage(name)`、`removePage(name)` |
| `zbw.ChangeableTab`                                                            | 简易多页面切换容器：`addPage(widget, wid, alignment)`、`showPage(wid)`                                                               |
| `zbw.BetterScrollArea`                                                         | 平滑滚动区域，含 `view` 与 `vBoxLayout`                                                                                              |
| `zbw.GrayCard`                                                                 | 灰色背景分组卡片，`addWidget()` 放入控件                                                                                             |
| `zbw.CardGroup` / `zbw.FlowCardGroup`                                          | 卡片列表容器：`addCard(card, wid, pos)`、`removeCard(wid)`、`clearCard()`、`getCard(wid)`、`setTitle(text)`                          |
| `zbw.BigInfoCard` / `zbw.SmallInfoCard` / `zbw.DisplayCard`                    | 信息展示卡片                                                                                                                         |
| `zbw.WebImage`                                                                 | 支持本地路径或网络图片的图片控件                                                                                                     |
| `zbw.LoadingCard`                                                              | 加载中卡片，`setText()` 更新提示                                                                                                     |
| `zbw.LoadingMessageBox`                                                        | 加载中遮罩弹窗，`finish()` 关闭                                                                                                      |
| `zbw.ScrollMessageBox` / `zbw.ScrollDialog`                                    | 可滚动消息框 / 对话框                                                                                                                |
| `zbw.CopyTextButton`                                                           | 复制文本按钮                                                                                                                         |
| `zbw.SaveFilePushButton` / `zbw.SaveFilePrimaryPushButton`                     | 带保存文件能力的按钮                                                                                                                 |
| `zbw.OpenFilePushButton` / `zbw.OpenFilePrimaryPushButton`                     | 带选择文件能力的按钮                                                                                                                 |
| `zbw.FileChooser`                                                              | 文件 / 文件夹选择组件，支持拖拽，`fileChoosedSignal` 通知选中路径                                                                    |
| `zbw.CustomProgressBar` / `zbw.CustomProgressRing` / `zbw.PartialProgressRing` | 进度条 / 进度环组件                                                                                                                  |
| `zbw.StatisticsWidget` / `zbw.ComboBoxWithLabel` / `zbw.LineEditWithLabel`     | 常用复合控件                                                                                                                         |

若直接继承 `QWidget`（见 `addon/njuxk`、`addon/pySeatShuffle`），需要自行实现：

```python
class MainPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent=parent)
        # ...

    def title(self) -> str:
        return "我的插件"

    def icon(self):
        return FIF.HOME  # FluentIcon 或 ZBF 图标
```

### 7.3 图标

- 内置图标使用 `qfluentwidgets.FluentIcon`（`from qfluentwidgets import FluentIcon as FIF`），如 `FIF.HOME`、`FIF.SETTING`、`FIF.SYNC`。
- 自定义图标放在插件目录（如 `icons/`）中，在 `addonInit()` 中注册：

```python
ZBF.addFromPath(zb.joinPath(addonBase.getAddonPath(), "icons"))
# 之后可用 ZBF.<文件名(不含后缀)> 作为图标，例如 icons/star.svg -> ZBF.star
```

- 也可用 `ZBF.add("name", "path/to/icon.svg")` 单个注册。

### 7.4 通知与弹窗

- 推荐使用 `qfluentwidgets.InfoBar` 并在构造时把 `parent` 设为插件最高层级页面（或 `window.mainPage`），避免显示位置异常或被裁切；保存引用（如 `self.infoBar`）以便后续关闭。
- 弹窗类组件（`MessageBox`、`zbw.ScrollMessageBox` 等）以插件页面或 `window` 作为父级。

```python
from qfluentwidgets import InfoBar, InfoBarIcon, InfoBarPosition

InfoBar.success(
    title="成功",
    content="操作完成",
    orient=Qt.Orientation.Vertical,
    isClosable=True,
    duration=3000,
    position=InfoBarPosition.TOP_RIGHT,
    parent=self,
)
```

---

## 8. 任务中心（`progress_center`）

`progress_center` 提供统一的底部任务卡视图，适合耗时操作与下载。

### 8.1 创建任务

```python
# 普通进度任务
card = progress_center.addTask(
    show_center=True,  # 创建后自动展开任务中心
    use_indeterminate=True,  # 使用不确定进度条（随机进度）
    has_image=True,  # 是否显示左侧图标
    can_pause=False,  # 是否显示暂停/继续按钮
    can_stop=True,  # 是否显示停止按钮
)

# 下载任务（自动开始下载，默认显示任务中心）
download_card = progress_center.downloadTask(
    url="https://example.com/file.zip",
    path="D:/downloads/file.zip",
    exist=False,  # 目标已存在时是否仍下载
    force=False,  # 是否强制覆盖（为 True 时自动生成不重复文件名）
    show_center=True,
)
```

> 任务卡属于主线程控件，请在主线程中创建与配置；工作线程通过下面列出的信号化方法更新状态。

### 8.2 `TaskCard` 方法与信号

| 成员                                                                             | 说明                                                                  |
|----------------------------------------------------------------------------------|-----------------------------------------------------------------------|
| `setTitle(text)`                                                                 | 设置标题（主线程调用）                                                |
| `setText(text)` / `setContent(text)` / `setDescription(text)`                    | 设置说明文字；内部通过信号切回主线程，可从工作线程调用                |
| `setValue(val)`                                                                  | 设置 0–100 进度值；内部发信号更新                                     |
| `setIndeterminate(flag)`                                                         | 切换确定 / 不确定进度条                                               |
| `setImg(img, url=None)` / `setIcon(img, url=None)`                               | 设置图标或网络图片                                                    |
| `start()` / `pause()` / `resume()` / `cancel()`                                  | 切换任务状态，并发出对应信号                                          |
| `finish(success=True)`                                                           | 标记完成（成功时进度设为 100%，失败为 0%），发出 `finishSignal(bool)` |
| `stop()`                                                                         | 已结束的任务从任务中心移除，否则取消当前任务                          |
| `startSignal` / `pauseSignal` / `resumeSignal` / `finishSignal` / `cancelSignal` | 状态信号，可用于驱动实际业务逻辑                                      |
| `setValueSignal` / `setTextSignal` / `setIndeterminateSignal` 等                 | 供工作线程安全更新 UI 的内部信号                                      |

### 8.3 推荐用法

```python
import time
from qtpy.QtCore import QObject, Signal


class Worker(QObject):
    done = Signal(bool)

    def run(self):
        try:
            for i in range(1, 101):
                time.sleep(0.05)
                card.setValue(i)
                card.setText(f"处理中… {i}%")
            self.done.emit(True)
        except Exception:
            logging.exception("任务执行失败")
            self.done.emit(False)


def start_job(self):
    card = progress_center.addTask(
        show_center=True,
        use_indeterminate=False,
        has_image=False,
        can_pause=False,
        can_stop=False,
    )
    card.setTitle("示例任务")
    card.setText("开始处理…")
    card.start()

    worker = Worker()
    self._worker = worker  # 保持引用，避免对象提前销毁
    worker.done.connect(card.finish)  # 信号回到主线程执行 finish
    program.THREAD_POOL.submit(worker.run)
```

`DownloadTaskCard` 另有 `downloadFinishedSignal(bool, str)` 信号（参数为是否成功、输出路径）。

---

## 9. 工具库与运行库

### 9.1 `zbToolLib`（`import zbToolLib as zb`）

宿主已内置并在导入插件时可用，常用能力如下。

**常量**：`USER_PATH`、`DESKTOP_PATH`、`DOWNLOAD_PATH`、`TEMP_PATH`、`REQUEST_HEADER`（默认浏览器请求头）、`SYSTEM_TYPE`、`SYSTEM_VERSION`。

**网络（`zb.web`）**：

| 函数                                                                                      | 说明                                                                                                                                                          |
|-------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `zb.getUrl(url, times=5, **kwargs)`                                                       | 可重试 GET 请求（基于 `requests.Session`，`stream=True`、忽略 SSL 校验）                                                                                      |
| `zb.postUrl(url, times=5, **kwargs)`                                                      | 可重试 POST 请求                                                                                                                                              |
| `zb.singleDownload(url, path, exist=True, force=False, header=REQUEST_HEADER)`            | 单线程下载；`path` 可以是目录或完整文件路径；返回实际保存路径或 `False`                                                                                       |
| `zb.downloadManager.download(url, path, exist=False, force=False, header=REQUEST_HEADER)` | 创建下载会话，支持 `progress()`、`isFinished()`、`stat()`（`downloading/paused/cancelled/success/failed`）、`pause()`、`resume()`、`cancel()`、`outputPath()` |
| `zb.joinUrl(*urls)` / `zb.isUrl(url)` / `zb.getFileNameFromUrl(url)`                      | URL 辅助函数                                                                                                                                                  |

**文件与路径（`zb.file`）**：

| 函数                                                                                                                | 说明                                            |
|---------------------------------------------------------------------------------------------------------------------|-------------------------------------------------|
| `zb.joinPath(*paths)` / `zb.existPath(path)` / `zb.isFile(path)` / `zb.isDir(path)`                                 | 路径拼接与判断                                  |
| `zb.createDir(path)` / `zb.createFile(path)` / `zb.deletePath(path)` / `zb.deleteFile(path)` / `zb.deleteDir(path)` | 目录/文件创建与删除（支持回收站、强制删除参数） |
| `zb.getFileName(path, has_suffix=True)` / `zb.getFileSuffix(path, ...)` / `zb.getFileDir(path)`                     | 名称、后缀、所在目录                            |
| `zb.extractZip(path, goal, delete=False)`                                                                           | 解压 zip（可选删除压缩包）                      |
| `zb.copyPath(old, new, replace=False)` / `zb.movePath(old, new, replace=False)`                                     | 复制 / 移动                                     |
| `zb.walkFile(path, only_first=False)` / `zb.walkDir(...)` / `zb.walkPath(...)`                                      | 遍历目录                                        |
| `zb.fileSize(path)` / `zb.fileHash(path, mode="md5")` / `zb.showFile(path)` / `zb.startFile(path)`                  | 文件大小、哈希、打开/定位文件                   |

**数据与其他**：`zb.compareVersionCode(v1, v2)`、`zb.numberAddUnit(value)`、`zb.fileSizeAddUnit(value)`、`zb.clearIllegalPathName(text)`、`zb.easyCmd(command, pause=False)`、`zb.threadPoolDecorator(thread_pool)`。

### 9.2 运行库

- 宿主已安装的库见 `pyproject.toml`（如 PySide6、qfluentwidgets、requests、Pillow、numpy、beautifulsoup4、packaging、pypi-simple 等），插件可直接导入。
- 额外依赖在 `addon.json` 的 `packages` 中声明，在线安装时由宿主自动下载兼容的 wheel 到 `program.PACKAGE_PATH`；开发环境可直接用 uv 安装，例如 `uv add onnxruntime`。
- 仅支持 wheel 分发的依赖，且必须与当前 Python 版本和平台兼容。

---

## 10. 日志、线程与调试

### 10.1 日志

宿主已配置根日志器：控制台输出 `INFO` 及以上，文件输出 `DEBUG` 及以上，日志文件为 `program.LOGGING_FILE_PATH`（`%USERPROFILE%\zb\logging.log`，启动时若超过 128 KB 会重置）。

插件直接使用标准库即可：

```python
import logging

logging.info("插件启动完成")
logging.warning("请求失败：%s", reason)
logging.exception("发生异常")  # 在 except 块中记录堆栈
```

### 10.2 线程规则

- Qt 控件只能在主线程创建和操作；耗时任务提交到 `program.THREAD_POOL` 或插件自建线程池。
- 工作线程需要更新界面时，通过 Qt 信号（连接目标是主线程中的 `QObject`，自动使用队列连接）回到主线程执行。
- `TaskCard.setText()` / `setValue()` / `setIndeterminate()` 内部通过信号更新，适合工作线程调用；其它直接操作控件的方法请在主线程调用。
- 在 `addonDelete()` 或页面销毁时停止定时器、取消线程池任务、断开信号，避免访问已删除的控件。

### 10.3 数据目录约定

- 插件自身文件：`addonBase.addon_path`
- 插件配置：使用 `setting`（自动写入 `addonSettings/<id>/`）
- 插件缓存 / 临时文件：`program.cache("<插件名>", ...)` 或 `zb.TEMP_PATH`
- 宿主数据目录：`program.DATA_PATH`（`%USERPROFILE%\zb`）

### 10.4 本地测试

可参考 `tests_njuxk/test_plugin_contract.py` 与 `tests_njuxk/_host_stub.py` 的做法：用轻量 `app` 包壳只加载 `app.addon` 中的 `AddonBase` / `AddonSettingProxy`，注入 stub 的 `program` / `setting` / `window` 后对 `addonInit`、`addonWidget`、`addonDelete` 做离线测试（无头环境可设置 `QT_QPA_PLATFORM=offscreen`）。

---

## 11. 兼容性与发布清单

- 插件 `api_version` 当前应填写 `9`。
- 发布新版本时递增 `version_code`，并在 `history` 中补充对应版本的 `time` / `log`。
- 完整检查项：
    - [ ] `addon.json` 的 `id` 与目录名、包名一致
    - [ ] `api_version` 与当前宿主一致（9）
    - [ ] `__init__.py` 导出 `addonBase`、`addonInit`、`addonWidget`、`addonDelete`
    - [ ] `addonWidget()` 返回对象实现 `title()` 与 `icon()`
    - [ ] 插件设置使用 `setting` 代理读写（位于 `addonSettings/<id>/`）
    - [ ] 耗时任务不阻塞主线程，UI 更新遵循线程规则
    - [ ] `addonDelete()` 可安全重复调用且不抛异常
    - [ ] `packages` 中的依赖均提供当前平台可用的 wheel
    - [ ] 更新 `version_code`、`history`，并按发布流程打包

### 常见问题

| 现象                       | 排查方向                                                                                                                            |
|----------------------------|-------------------------------------------------------------------------------------------------------------------------------------|
| 导航栏没有出现插件         | 检查 `id` 与目录名是否一致、`api_version` 是否为 9、`__init__.py` 是否可正常导入、依赖是否缺装；查看 `%USERPROFILE%\zb\logging.log` |
| 提示“与当前程序版本不兼容” | `addon.json` 的 `api_version` 与 `program.ADDON_API_VERSION` 不一致；若 API 版本一致但加载异常，则提示“安装失败”，同样查看日志定位  |
| 插件设置串到其它插件       | 确认只使用 `addonBase.setting`，不要直接读写宿主 `settings.json`                                                                    |
| 界面卡顿或随机崩溃         | 检查是否在子线程直接操作 Qt 控件；改用信号回到主线程                                                                                |
| InfoBar 不显示或位置异常   | 将 `InfoBar` 的 `parent` 设为插件最高层级页面或 `window.mainPage`                                                                   |
| 插件退出时资源未释放       | 宿主退出不会调用 `addonDelete()`；在关键操作后及时落盘，并在 `window` 关闭事件或自身逻辑中清理                                      |
