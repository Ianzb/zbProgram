"""本地持久化默认配置（计划 todo 9）。

单一数据源：`DEFAULTS` 与 `main.py` 中 `setting.adds({...})` 注册的 7 项保持一致。
`register_defaults` 供 `addonInit` 调用，避免两处维护默认值。
"""
from __future__ import annotations

DEFAULTS = {
    "user": "",
    "pwd": "",
    # 多账号列表（高级多账户管理）：元素 {"user": str, "pwd": str, "last_used": float}
    "accounts": [],
    "session": {"cookies": {}, "token": "", "timestamp": 0},
    # 旧全局收藏 / 任务（老版本遗留）：登录时经 state.migrate_account_data
    # 迁移进按账号的桶，保留键以兼容升级与旧测试
    "favorites": [],
    "tasks": [],
    # 当前账号（学号）：登录成功后写入，收藏 / 任务据此分桶
    "current_account": "",
    # 按账号分桶的本地收藏：{学号: [收藏记录, ...]}
    "favorites_by_account": {},
    # 按账号分桶的抢课任务：{学号: [任务记录, ...]}
    "tasks_by_account": {},
    # 课表安排（计划课程 / 自定义占位 / 视图偏好）：无账号时回退全局键，
    # 有账号时按学号分桶到 timetable_by_account
    "timetable": {},
    "timetable_by_account": {},
    "scheduler": {
        # 随机延迟默认 1~2 秒（2026-08-31 由 0.5~1.5 调整；旧值经
        # get_scheduler_config 的迁移逻辑自动升级，见 _OLD_DELAY_DEFAULTS）
        "delay_min": 1.0,
        "delay_max": 2.0,
        # 每轮最大请求次数（抢课请求 + 余量检测合计）；0 = 不限次数
        "repeat": 100,
        # 新建任务默认开启定时开始（2026-08-31 需求，设置页可改）
        "use_timed_start": True,
        # 新建任务默认「直接抢课」模式（2026-09-14 需求，设置页可改）：
        # False = 先余量检测（无名额不发抢课请求）；True = 跳过余量检测，
        # 一直直接发送抢课请求（首次无条件申请之后每轮也直接抢）
        "direct_grab": False,
        # 全局令牌桶最小请求间隔（秒）：设置页可改，scheduler.MIN_INTERVAL 为出厂默认
        "min_interval": 0.35,
        "qos_backoff_base": 3.0,
        "qos_backoff_max": 15.0,
    },
    "selected_batch": "",
    "selected_category": "",
    # 课程红黑榜（NJU-Hub 公共评价库）本地缓存：{"timestamp": int, "raw": {...}}
    "ratings_cache": {},
}


def _to_int(value):
    """宽松 int 转换：int(float(value))；失败抛异常由 _coerce 兜底回退默认值。"""
    return int(float(value))


def _coerce(value, default, cast):
    try:
        return cast(value)
    except (TypeError, ValueError):
        return default


# scheduler 数值字段 -> (默认值, 转换函数)
_SCHEDULER_NUMERIC = {
    "delay_min": (1.0, float),
    "delay_max": (2.0, float),
    "repeat": (100, _to_int),
    "min_interval": (0.35, float),
    "qos_backoff_base": (3.0, float),
    "qos_backoff_max": (15.0, float),
}


def _to_bool(value, default=True):
    """宽松 bool 转换：bool 直通；str 识别 true/false/1/0/on/off；其余回退默认。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    return default

# 旧版默认延迟区间（0.5, 1.5）：老用户 settings.json 里已持久化了这对值
# （setting.adds 注册时会把默认值写进实际存储），读取时视为「未定制」迁移到新默认。
_OLD_DELAY_DEFAULTS = (0.5, 1.5)


def _normalize_scheduler(raw) -> dict:
    """将任意读取值归一化为合法调度配置（缺失键补默认、类型校正、交换倒置区间）。"""
    cfg = dict(DEFAULTS["scheduler"])
    if isinstance(raw, dict):
        cfg.update(raw)
    for key, (default, cast) in _SCHEDULER_NUMERIC.items():
        cfg[key] = _coerce(cfg[key], default, cast)
    cfg["use_timed_start"] = _to_bool(cfg["use_timed_start"], True)
    cfg["direct_grab"] = _to_bool(cfg.get("direct_grab"), False)
    if cfg["delay_min"] > cfg["delay_max"]:
        cfg["delay_min"], cfg["delay_max"] = cfg["delay_max"], cfg["delay_min"]
    return cfg


def register_defaults(setting):
    """注册默认设置项（供 addonInit 调用，保持单一数据源）。"""
    setting.adds(DEFAULTS)


def get_scheduler_config(setting) -> dict:
    """读取调度配置并与 DEFAULTS 合并、做类型校正。

    - 缺失键用默认值补齐
    - 数值字段转 float/int（转换失败回退默认值）
    - delay_min > delay_max 时交换
    - 迁移：保存值恰好等于旧默认对 (0.5, 1.5) 视为「未定制」，
      替换为新默认 (1.0, 2.0)；用户自定义过的其他值不动
    """
    cfg = _normalize_scheduler(setting.read("scheduler"))
    if (cfg["delay_min"], cfg["delay_max"]) == _OLD_DELAY_DEFAULTS:
        cfg["delay_min"] = DEFAULTS["scheduler"]["delay_min"]
        cfg["delay_max"] = DEFAULTS["scheduler"]["delay_max"]
    return cfg
