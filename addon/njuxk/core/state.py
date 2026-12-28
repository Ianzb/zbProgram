"""本地持久化层

全部经 `AddonSettingProxy` 读写（命名空间 addonSettings/nju-xk/），
不直接打开 settings.json。收藏完全本地实现，严禁调用任何服务端收藏接口
（favorite.do / queryfavorite.do）。收藏以 `teaching_class_id` 为唯一键。

账号绑定：收藏与抢课任务都按**当前学号**（``current_account``，登录时写入，
回退顶层 ``user``）分桶存储 —— ``favorites_by_account`` / ``tasks_by_account``。
未设置当前账号时（纯本地测试 / 老数据）回退到旧的全局键 ``favorites`` /
``tasks``；登录时经 :func:`migrate_account_data` 把旧全局数据迁移进账号桶。
"""
from __future__ import annotations

import time

from . import settings as _settings
from . import timetable as _timetable


# ==================== 当前账号 ====================


def current_account(setting) -> str:
    """当前账号（学号）：``current_account`` 优先，回退顶层 ``user``。

    两者都缺失 / 非字符串时返回空串（此时收藏/任务走旧全局键，兼容老数据）。
    """
    if setting is None:
        return ""
    value = setting.read("current_account")
    if isinstance(value, str) and value:
        return value
    user = setting.read("user")
    return user if isinstance(user, str) else ""


def set_current_account(setting, user) -> None:
    """设置当前账号（学号）；登录成功后由装配层调用。"""
    setting.save("current_account", str(user or ""))


def _resolve_account(setting, account=None) -> str:
    """显式 ``account`` 优先，否则取 :func:`current_account`。"""
    if account:
        return str(account)
    return current_account(setting)


# ==================== 收藏（本地，按账号） ====================


def _favorites_map(setting) -> dict:
    value = setting.read("favorites_by_account")
    return value if isinstance(value, dict) else {}


def list_favorites(setting, account=None) -> list:
    """返回当前账号的本地收藏列表；数据损坏（非 list）时返回空列表。"""
    key = _resolve_account(setting, account)
    if key:
        value = _favorites_map(setting).get(key)
        return value if isinstance(value, list) else []
    value = setting.read("favorites")
    return value if isinstance(value, list) else []


def _save_favorites(setting, favorites: list, account=None) -> None:
    """写回收藏：有账号 → 账号桶；无账号 → 旧全局键（兼容测试/老数据）。"""
    key = _resolve_account(setting, account)
    if key:
        mapping = dict(_favorites_map(setting))
        mapping[key] = favorites
        setting.save("favorites_by_account", mapping)
    else:
        setting.save("favorites", favorites)


def add_favorite(setting, course: dict, account=None) -> bool:
    """新增收藏，以 `teaching_class_id` 为唯一键。

    已存在则幂等返回 False（不重复添加）；新增加入并返回 True。
    course 非 dict 或缺 teaching_class_id 时返回 False。
    """
    if not isinstance(course, dict):
        return False
    tid = course.get("teaching_class_id")
    if tid is None:
        return False
    favorites = list_favorites(setting, account)
    for fav in favorites:
        if isinstance(fav, dict) and fav.get("teaching_class_id") == tid:
            return False
    favorites.append(dict(course))
    _save_favorites(setting, favorites, account)
    return True


def remove_favorite(setting, teaching_class_id, account=None) -> bool:
    """按 teaching_class_id 移除收藏；不存在返回 False。"""
    favorites = list_favorites(setting, account)
    kept = [
        fav for fav in favorites
        if not (isinstance(fav, dict) and fav.get("teaching_class_id") == teaching_class_id)
    ]
    if len(kept) == len(favorites):
        return False
    _save_favorites(setting, kept, account)
    return True


def is_favorited(setting, teaching_class_id, account=None) -> bool:
    return any(
        isinstance(fav, dict) and fav.get("teaching_class_id") == teaching_class_id
        for fav in list_favorites(setting, account)
    )


def update_favorite(setting, teaching_class_id, patch: dict, account=None) -> bool:
    """按 teaching_class_id 精确匹配后合并字段（刷新人数/容量/概率）。

    只更新目标那条，同 course_number 的其他教学班不受影响；不存在返回 False。
    """
    if not isinstance(patch, dict):
        return False
    favorites = list_favorites(setting, account)
    for i, fav in enumerate(favorites):
        if isinstance(fav, dict) and fav.get("teaching_class_id") == teaching_class_id:
            merged = dict(fav)
            merged.update(patch)
            favorites[i] = merged
            _save_favorites(setting, favorites, account)
            return True
    return False


def clear_favorites(setting, account=None) -> None:
    _save_favorites(setting, [], account)


# ==================== 抢课任务（本地，按账号） ====================


def _tasks_map(setting) -> dict:
    value = setting.read("tasks_by_account")
    return value if isinstance(value, dict) else {}


def list_tasks(setting, account=None) -> list:
    """返回当前账号的持久化抢课任务记录（dict 列表）；损坏时返回空列表。"""
    key = _resolve_account(setting, account)
    if key:
        value = _tasks_map(setting).get(key)
        return value if isinstance(value, list) else []
    value = setting.read("tasks")
    return value if isinstance(value, list) else []


def save_tasks(setting, tasks: list, account=None) -> None:
    """写回当前账号的抢课任务记录；非 list 忽略。"""
    if not isinstance(tasks, list):
        return
    key = _resolve_account(setting, account)
    if key:
        mapping = dict(_tasks_map(setting))
        mapping[key] = tasks
        setting.save("tasks_by_account", mapping)
    else:
        setting.save("tasks", tasks)


def clear_tasks(setting, account=None) -> None:
    save_tasks(setting, [], account)


# ==================== 课表安排（按账号） ====================


def _timetable_map(setting) -> dict:
    value = setting.read("timetable_by_account")
    return value if isinstance(value, dict) else {}


def load_timetable(setting, account=None) -> dict:
    """读取当前账号的课表安排并归一化（无账号回退全局 ``timetable``）。"""
    if setting is None:
        return _timetable.default_state()
    key = _resolve_account(setting, account)
    if key:
        raw = _timetable_map(setting).get(key)
    else:
        raw = setting.read("timetable")
    return _timetable.normalize_state(raw)


def save_timetable(setting, data, account=None) -> dict:
    """保存课表安排（归一化后落盘），返回归一化结果。"""
    normalized = _timetable.normalize_state(data)
    if setting is None:
        return normalized
    key = _resolve_account(setting, account)
    if key:
        mapping = dict(_timetable_map(setting))
        mapping[key] = normalized
        setting.save("timetable_by_account", mapping)
    else:
        setting.save("timetable", normalized)
    return normalized


def timetable_planned_ids(setting, account=None) -> set:
    """当前账号课表计划里的 teaching_class_id 集合。"""
    if setting is None:
        return set()
    data = load_timetable(setting, account)
    return {
        str(item.get("teaching_class_id"))
        for item in data.get("planned") or []
        if isinstance(item, dict) and item.get("teaching_class_id")
    }


# ==================== 旧数据迁移（全局 → 账号桶） ====================


def migrate_account_data(setting, account) -> None:
    """把旧全局 ``favorites`` / ``tasks`` 迁移进指定账号桶（幂等）。

    仅当账号桶尚不存在且旧全局数据非空时迁移，迁移后清空旧全局键。
    重复调用安全（第二次账号桶已存在，直接返回）。
    """
    if setting is None:
        return
    key = str(account or "")
    if not key:
        return
    _migrate_bucket(setting, "favorites", "favorites_by_account", key)
    _migrate_bucket(setting, "tasks", "tasks_by_account", key)


def _migrate_bucket(setting, legacy_key, map_key, account) -> None:
    mapping = setting.read(map_key)
    if not isinstance(mapping, dict):
        mapping = {}
    if account in mapping:
        return
    legacy = setting.read(legacy_key)
    if isinstance(legacy, list) and legacy:
        mapping[account] = legacy
        setting.save(map_key, mapping)
        setting.save(legacy_key, [])


# ==================== 账号与会话 ====================


def save_account(setting, user, pwd):
    """保存当前账号（顶层键 user/pwd）并同时 upsert 进多账号列表 accounts。

    - 顶层键维持既有语义（凭据 provider / has_saved_account 依赖）；
    - ``user`` 非空时同步 upsert 进 ``accounts`` 列表（同 user 覆盖 pwd 与
      ``last_used``，否则追加）——登录界面据此展示「已保存的账号」；
    - ``user`` 为空串（清空场景）只写顶层键，不往列表里塞空账号。
    """
    setting.save("user", user)
    setting.save("pwd", pwd)
    if isinstance(user, str) and user:
        accounts = list_accounts(setting)
        _upsert_account(accounts, user, pwd)
        setting.save("accounts", accounts)


def load_account(setting) -> tuple:
    """读取账号；缺失或非字符串时回退空串。"""
    user = setting.read("user")
    pwd = setting.read("pwd")
    if not isinstance(user, str):
        user = ""
    if not isinstance(pwd, str):
        pwd = ""
    return user, pwd


def list_accounts(setting) -> list:
    """返回多账号列表（按 ``last_used`` 降序，最近使用的在前）。

    容错：键缺失 / 非 list / 元素非 dict / 学号非字符串或为空 —— 一律过滤，
    只返回合法账号（元素形如 ``{"user": str, "pwd": str, "last_used": float}``）。
    """
    value = setting.read("accounts")
    if not isinstance(value, list):
        return []
    accounts = [
        acc for acc in value
        if isinstance(acc, dict) and isinstance(acc.get("user"), str) and acc["user"]
    ]
    accounts.sort(key=_account_last_used, reverse=True)
    return accounts


def _account_last_used(acc) -> float:
    """取 ``last_used`` 并宽松转 float（缺失 / 非法一律 0.0，排最后）。"""
    try:
        return float(acc.get("last_used"))
    except (TypeError, ValueError):
        return 0.0


def _upsert_account(accounts: list, user: str, pwd: str) -> list:
    """同 user 覆盖 pwd / last_used，否则追加；返回同一列表（原地修改）。"""
    now = time.time()
    for acc in accounts:
        if isinstance(acc, dict) and acc.get("user") == user:
            acc["pwd"] = pwd
            acc["last_used"] = now
            return accounts
    accounts.append({"user": user, "pwd": pwd, "last_used": now})
    return accounts


def delete_account(setting, user) -> bool:
    """从多账号列表**永久**移除该账号；返回是否真的删除了。

    若被删的正是当前顶层账号（``user`` 顶层键），同步清空顶层键
    （等价 ``save_account(setting, "", "")``，不产生空列表元素）。
    """
    value = setting.read("accounts")
    accounts = value if isinstance(value, list) else []
    kept = [
        acc for acc in accounts
        if not (isinstance(acc, dict) and acc.get("user") == user)
    ]
    if len(kept) == len(accounts):
        return False
    setting.save("accounts", kept)
    current = setting.read("user")
    if isinstance(current, str) and current == user:
        save_account(setting, "", "")
    return True


def load_last_account(setting) -> tuple:
    """最近使用的账号 -> (user, pwd)；列表为空回退顶层键 user/pwd。

    供启动自动登录使用：多账号场景下自动登录最近一次用过的账号。
    """
    accounts = list_accounts(setting)
    if accounts:
        user = accounts[0].get("user")
        pwd = accounts[0].get("pwd")
        return (
            user if isinstance(user, str) else "",
            pwd if isinstance(pwd, str) else "",
        )
    return load_account(setting)


def migrate_accounts(setting) -> None:
    """老设置迁移：``accounts`` 为空且顶层 ``user`` 非空 → 种子化列表（幂等）。

    老用户 settings.json 里只有顶层 user/pwd，首次运行新版本时把这对凭据
    种进 accounts 列表（无感迁移）；已有 accounts 或顶层无账号时不做任何事，
    可安全重复调用。
    """
    if setting is None:
        return
    accounts = setting.read("accounts")
    if isinstance(accounts, list) and accounts:
        return
    user = setting.read("user")
    if not (isinstance(user, str) and user):
        return
    pwd = setting.read("pwd")
    setting.save("accounts", [{
        "user": user,
        "pwd": pwd if isinstance(pwd, str) else "",
        "last_used": time.time(),
    }])


def save_session(setting, cookies: dict, token: str):
    setting.save("session", {
        "cookies": cookies,
        "token": token,
        "timestamp": int(time.time()),
    })


def load_session(setting) -> tuple:
    """读取会话 -> (cookies, token, timestamp)；缺失/损坏时回退 ({}, "", 0)。"""
    value = setting.read("session")
    if not isinstance(value, dict):
        return {}, "", 0
    cookies = value.get("cookies")
    if not isinstance(cookies, dict):
        cookies = {}
    token = value.get("token")
    if not isinstance(token, str):
        token = ""
    timestamp = value.get("timestamp")
    if not isinstance(timestamp, int):
        try:
            timestamp = int(timestamp)
        except (TypeError, ValueError):
            timestamp = 0
    return cookies, token, timestamp


def clear_session(setting):
    setting.save("session", {"cookies": {}, "token": "", "timestamp": 0})


# ==================== 调度配置 ====================


def save_scheduler_config(setting, cfg: dict):
    """保存调度配置：与当前配置合并（部分更新不丢其他键），归一化后落盘。"""
    if not isinstance(cfg, dict):
        return
    merged = _settings.get_scheduler_config(setting)
    merged.update(cfg)
    setting.save("scheduler", _settings._normalize_scheduler(merged))


def load_scheduler_config(setting) -> dict:
    """读取调度配置（复用 settings.get_scheduler_config：合并默认值 + 类型校正）。"""
    return _settings.get_scheduler_config(setting)


# ==================== 选中状态 ====================


def save_selection(setting, batch_code, category):
    setting.save("selected_batch", batch_code)
    setting.save("selected_category", category)


def load_selection(setting) -> tuple:
    """读取选中批次/类别；缺失或非字符串时回退空串。"""
    batch = setting.read("selected_batch")
    category = setting.read("selected_category")
    if not isinstance(batch, str):
        batch = ""
    if not isinstance(category, str):
        category = ""
    return batch, category


# ==================== 红黑榜缓存 ====================


def load_ratings_cache(setting) -> dict:
    """读取红黑榜原始数据缓存（``{"timestamp", "raw"}`` 的 ``raw``）。

    缺失 / 损坏 / 非 dict 一律回退空 dict（调用方视为「无缓存」）。
    """
    value = setting.read("ratings_cache")
    if isinstance(value, dict):
        raw = value.get("raw")
        if isinstance(raw, dict):
            return raw
    return {}


def save_ratings_cache(setting, raw: dict) -> None:
    """写入红黑榜原始数据缓存（带同步时间戳）；非 dict 忽略。"""
    if not isinstance(raw, dict):
        return
    setting.save("ratings_cache", {
        "timestamp": int(time.time()),
        "raw": raw,
    })


def ratings_cache_timestamp(setting) -> int:
    """读取红黑榜缓存同步时间戳（秒）；缺失 / 损坏回退 0。"""
    value = setting.read("ratings_cache")
    if isinstance(value, dict):
        ts = value.get("timestamp")
        try:
            return int(ts)
        except (TypeError, ValueError):
            return 0
    return 0
