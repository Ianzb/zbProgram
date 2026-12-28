"""数据层：课程 / 批次 / 类别数据类、课程响应解析器、选中概率计算。

字段命名约定
------------
- 数据类字段一律 snake_case，默认 ``""``（字符串），避免 None 传播到 UI。
- 服务端 JSON 字段为 camelCase（如 ``teachingClassID``、``numberOfFirstVolunteer``），
  解析器负责映射；缺失或为 None 的字段安全降级为 ``""``。

关键约定（依据抓包）
--------------------
- ``course_kind`` 一律由外部（所选类别菜单）注入，解析器**不得**从课程行读取：
  抓包 ``#44`` 提交的是菜单值 ``"6,7"``，而课程行自身值为 ``7``。
- ``numberOfFirstVolunteer`` 恒为 null（先选先得批次不下发），``kcjj`` 常为空串/None，
   因此选中概率**只用卡片上已显示的两个数字**按抽签制计算：概率 =
   ``classCapacity``（容量）/ ``numberOfSelected``（报名人数），**不依赖**
   ``numberOfFirstVolunteer`` 与 ``tacticName``（详见 :func:`selection_probability`）。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List

#: 上课日次中文名（下标 0~6 对应周一~周日；与 ``teachingPlace`` 文案一致）
WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

#: ``teachingPlace`` 中的节次写法：``N-M节`` / ``N节``（如 ``5-6节``、``9节``）
_PERIOD_RE = re.compile(r"(\d+)\s*(?:[-~]\s*(\d+))?\s*节")

#: 周次写法：``4-18周``、``6周``、``1-16周(单)``、``1-16周(双)``、
#: ``1-3,5-7周``（逗号多段共享末尾「周」/单双标记）
_WEEK_TOKEN_RE = re.compile(
    r"((?:\d+\s*[-~]\s*\d+|\d+)"
    r"(?:\s*[,，、]\s*(?:\d+\s*[-~]\s*\d+|\d+))*)"
    r"\s*周\s*(?:[（(]?\s*([单双])\s*周?\s*[）)]?)?"
)
_WEEK_PART_RE = re.compile(r"(\d+)(?:\s*[-~]\s*(\d+))?")


@dataclass(frozen=True)
class CourseSlot:
    """一段上课时间（日次 + 节次区间 + 周次 + 地点）。

    ``weeks`` 为空 ``frozenset`` 表示文案未给出可解析周次（周次未知），
    冲突判定按「保守视为全周」处理，展示层显示原文/未知。
    """

    day: int = 0
    start: int = 0
    end: int = 0
    weeks: frozenset = field(default_factory=frozenset)
    weeks_text: str = ""
    room: str = ""
    raw: str = ""

    @property
    def periods(self):
        return range(self.start, self.end + 1)


def parse_weeks(weeks_text: Any) -> frozenset:
    """解析周次文案 → 周次数字集合；无法解析返回空集（未知）。"""
    text = _s(weeks_text)
    if not text:
        return frozenset()
    weeks = set()
    for match in _WEEK_TOKEN_RE.finditer(text):
        mode = match.group(2) or ""
        for part in re.split(r"[,，、]", match.group(1)):
            part_match = _WEEK_PART_RE.fullmatch(part.strip())
            if not part_match:
                continue
            low = int(part_match.group(1))
            high = int(part_match.group(2)) if part_match.group(2) else low
            if low > high:
                low, high = high, low
            for week in range(low, high + 1):
                if week <= 0:
                    continue
                if mode == "单" and week % 2 == 0:
                    continue
                if mode == "双" and week % 2 == 1:
                    continue
                weeks.add(week)
    return frozenset(weeks)


def _weekday_in_segment(segment: str) -> tuple:
    """返回 (day, 匹配到的星期词)；无星期返回 (0, "")。"""
    for index, name in enumerate(WEEKDAY_NAMES, start=1):
        if name in segment:
            return index, name
    if "周天" in segment:
        return 7, "周天"
    return 0, ""


def parse_teaching_slots(teaching_place: Any) -> tuple:
    """解析 ``teachingPlace`` 文案 → ``(CourseSlot, ...)``。

    支持多段用 ``;`` / ``；`` 分隔；同一段可包含星期、节次区间（或单节）、
    周次（区间/单节/单双周/逗号多段）与地点。无星期、无节次的行（如
    「自由时间 7-18周 自由地点」「手工排课保存」）返回空元组。
    """
    text = _s(teaching_place)
    if not text:
        return ()
    slots = []
    for raw_segment in re.split(r"[;；]", text):
        segment = raw_segment.strip()
        if not segment:
            continue
        day, day_token = _weekday_in_segment(segment)
        if not day:
            continue
        period_matches = list(_PERIOD_RE.finditer(segment))
        if not period_matches:
            continue
        week_matches = list(_WEEK_TOKEN_RE.finditer(segment))
        weeks_text = ",".join(
            m.group(0).strip() for m in week_matches if m.group(0).strip()
        )
        weeks = parse_weeks(weeks_text)
        # 地点 = 去掉星期词 / 节次 / 周次后的剩余文案
        spans = [(m.start(), m.end()) for m in period_matches]
        spans.extend((m.start(), m.end()) for m in week_matches)
        day_pos = segment.find(day_token)
        if day_pos >= 0:
            spans.append((day_pos, day_pos + len(day_token)))
        room = segment
        for start_pos, end_pos in sorted(spans, reverse=True):
            room = room[:start_pos] + room[end_pos:]
        room = room.strip(" \t,，、;；-")
        for match in period_matches:
            low = int(match.group(1))
            high = int(match.group(2)) if match.group(2) else low
            if low > high:
                low, high = high, low
            if low <= 0:
                continue
            slots.append(CourseSlot(
                day=day,
                start=low,
                end=high,
                weeks=weeks,
                weeks_text=weeks_text,
                room=room,
                raw=segment,
            ))
    return tuple(slots)


def slot_overlap(first: CourseSlot, second: CourseSlot) -> bool:
    """两段上课时间是否冲突：同一天、节次重叠、周次有交集（未知视为全周）。"""
    if first.day != second.day or first.day <= 0:
        return False
    if first.start > second.end or second.start > first.end:
        return False
    if first.weeks and second.weeks:
        return not first.weeks.isdisjoint(second.weeks)
    return True


def parse_course_time_slots(teaching_place: Any) -> frozenset:
    """解析 ``teachingPlace`` 文案 → ``{(日次, 节次), ...}`` 的集合。

    文案形态（服务端 ``teachingPlace`` 实证）：

    - ``"周一 5-6节 4-18周 仙I-102"`` —— 日次 + 节次区间 + 周次 + 地点；
    - 多段上课时间用 ``;`` 分隔（每段各自的日次/节次/周次/地点）；
    - 无固定时间的行解析为空集：如「自由时间 7-18周 自由地点」（无日次、
      无节次）、「手工排课保存」等。

    日次用 1~7 表示周一~周日；节次为节序号整数（``5-6节`` 展开 5、6 两节）。
    返回 ``frozenset``：空集表示无法判定上课时间（调用方应放行、不参与
    时间筛选/冲突判定）。周次与地点信息见 :func:`parse_teaching_slots`。
    """
    return frozenset(
        (slot.day, period)
        for slot in parse_teaching_slots(teaching_place)
        for period in slot.periods
    )


def time_slots_conflict(first: frozenset, second: frozenset) -> bool:
    """两组上课时间槽位是否有交集（同一天同一节即冲突）。"""
    if not first or not second:
        return False
    return not first.isdisjoint(second)


def _s(value: Any) -> str:
    """把任意值安全转成字符串；None 降级为空串。"""
    if value is None:
        return ""
    return str(value)


def _kind_str(value: Any, _depth: int = 0) -> str:
    """courseKind 专用字符串化：**绝不**让整坨 dict 流入展示/提交链路。

    用户实测：某些来源的 ``courseKind`` 值本身是**嵌套菜单对象**（dict），此前
    多处用 ``_s()`` 直接字符串化，整坨 ``{'grade': None, ...}`` 文本经
    ``Menu.course_kind`` → ``Course.course_kind`` 渲染进弹窗「课程类别」行。
    规则（宁缺勿滥）：
    - str → 原样（去首尾空格）；
    - dict → 递归取其 ``"courseKind"`` 字段；dict 里也没有 → ``""``；
    - None / 其他类型 → ``""``（不 ``str()``，防 int/对象泄漏）。
    ``_depth`` 防自引用 dict 无限递归（超过 5 层按脏值丢弃）。
    """
    if _depth > 5:
        return ""
    if isinstance(value, dict):
        return _kind_str(value.get("courseKind"), _depth + 1)
    if isinstance(value, str):
        return value.strip()
    return ""


# 类别代码 → 中文名静态映射（teachingClassType → 类别名）。
#
# 对照表（同时给出 courseKind 数字，此处只取展示用的中文名）：
#
#   | 类别            | teachingClassType | courseKind |
#   |-----------------|-------------------|------------|
#   | 专业            | ZY                | 1          |
#   | 体育            | TY                | 2          |
#   | 科学之光        | GG06              | 3          |
#   | 公选课          | GG01              | 4          |
#   | 美育            | MY                | 5          |
#   | 导学/研讨/通识  | GG02              | 6, 7       |
#   | 悦读            | YD                | 8          |
#   | 跨专业          | KZY               | 12         |
#   | 大学数学        | TX01              | 13         |
#   | 大学英语        | TX02              | 14         |
#   | 思政军事类      | TX03              | 15         |
#   | 计算机          | TX04              | 16         |
#
# 为什么需要它：抓包 ``#24``（batch.do）的 ``limitMenuList`` 中 ``menuName`` 多为
# null（本仓库夹具 53 条菜单全为 null），直接退化显示 ``menuCode`` 会出现「TY」
# 这类代码。这里按 ``menu_name → MENU_CODE_NAMES → menu_code`` 三级回退取展示名。
#
# 未收录的 code（如 ``GG03``/``GG04``/``GG05``）**不编造**：回退显示代码本身
# （见 :func:`menu_display_name`）。
MENU_CODE_NAMES: Dict[str, str] = {
    "ZY": "专业",
    "TY": "体育",
    "GG06": "科学之光",
    "GG01": "公选课",
    "MY": "美育",
    "GG02": "导学/研讨/通识",
    "YD": "悦读",
    "KZY": "跨专业",
    "TX01": "大学数学",
    "TX02": "大学英语",
    "TX03": "思政军事类",
    "TX04": "计算机",
}


def menu_display_name(menu: "Menu") -> str:
    """类别展示名：``menu_name → MENU_CODE_NAMES → menu_code`` 三级回退。

    抓包中 ``menuName`` 常为 null，此时用静态中文名表；表里也没有的 code
    （如 ``GG03``/``GG04``/``GG05``）回退为 code 本身，**不编造**中文名。
    """
    if menu.menu_name:
        return menu.menu_name
    return MENU_CODE_NAMES.get(menu.menu_code) or menu.menu_code


@dataclass
class Course:
    """一门可展示/可报名的课程（教学班粒度）。

    所有字段默认 ``""``，保证 UI 层不会遇到 None。
    """

    teaching_class_id: str = ""
    course_number: str = ""
    course_name: str = ""
    credit: str = ""
    teacher_name: str = ""
    teaching_place: str = ""
    campus_name: str = ""
    class_capacity: str = ""
    number_of_selected: str = ""
    number_of_first_volunteer: str = ""
    is_full: str = ""
    is_choose: str = ""
    course_kind: str = ""
    teaching_class_type: str = ""
    elective_type: str = ""
    hours: str = ""
    kcjj: str = ""
    batch_code: str = ""
    # 选课结果行（courseResult.do，抓包 [2]/[3]）附加字段；其余解析器不填，
    # 保持默认空串（不影响既有构造 / 测试 / 收藏记录兼容）
    #: 备注（服务端 ``extInfo``，如「请选课学生加入QQ群：364878154」，可为多行
    #: 长通知），``extInfo`` 为空回落 ``comment``；``comment`` 非 str 脏值吞为空串
    remark: str = ""
    #: 是否可退选（服务端 ``canDelete``："1"/"0"）
    can_delete: str = ""
    #: 类别显示名：结果行 ``kclx``（如「体育」「专业平台」），空时回落到
    #: ``MENU_CODE_NAMES.get(teachingClassType, teachingClassType)``（见
    #: :func:`from_result_row`）
    category_name: str = ""


@dataclass
class Batch:
    """选课批次。``limit_menu_list`` 保留服务端原始 dict 列表。"""

    code: str = ""
    name: str = ""
    begin_time: str = ""
    end_time: str = ""
    type_name: str = ""
    tactic_name: str = ""
    school_term: str = ""
    limit_menu_list: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class Menu:
    """类别菜单（来自批次的 ``limitMenuList``）。"""

    menu_code: str = ""
    menu_name: str = ""
    course_kind: str = ""
    limit_volunteer: str = ""
    is_open: str = ""
    is_allow_select: str = ""
    parent_menu_code: str = ""


def _remark_from_row(row: Dict[str, Any]) -> str:
    """课程行备注：``extInfo`` 优先，依次回落 ``comment`` / ``extMsg`` / ``extmsg``。

    抓包实证：结果行与 publicCourse 行的备注承载字段都是 ``extInfo``（单行如
    「请选课学生加入QQ群：…」，也可为多行长通知）；``comment`` 仅接受 str，
    非 str 脏值吞为空串（防 dict/int 流进展示层）；programCourse 父级与详情
    接口分别用 ``extMsg`` / ``extmsg`` 承载同类信息，作为兜底。
    """
    remark = _s(row.get("extInfo")).strip()
    if remark:
        return remark
    comment = row.get("comment")
    if isinstance(comment, str) and comment.strip():
        return comment.strip()
    return _s(row.get("extMsg")).strip() or _s(row.get("extmsg")).strip()


def from_public_course(
        row: Dict[str, Any],
        course_kind: str,
        teaching_class_type: str,
        batch_code: str,
) -> Course:
    """解析 ``publicCourse.do`` 的扁平行（抓包 ``#41``）。

    ``course_kind`` / ``teaching_class_type`` / ``batch_code`` 由外部注入，
    不从课程行读取（课程行自身的 ``courseKind`` 与所选菜单值可能不一致）；
    注入值过 ``_kind_str``（防上游 dict 脏值，见 :func:`_kind_str`）。
    """
    return Course(
        teaching_class_id=_s(row.get("teachingClassID")),
        course_number=_s(row.get("courseNumber")),
        course_name=_s(row.get("courseName")),
        credit=_s(row.get("credit")),
        teacher_name=_s(row.get("teacherName")),
        teaching_place=_s(row.get("teachingPlace")),
        campus_name=_s(row.get("campusName")),
        class_capacity=_s(row.get("classCapacity")),
        number_of_selected=_s(row.get("numberOfSelected")),
        number_of_first_volunteer=_s(row.get("numberOfFirstVolunteer")),
        is_full=_s(row.get("isFull")),
        is_choose=_s(row.get("isChoose")),
        course_kind=_kind_str(course_kind),
        teaching_class_type=_s(teaching_class_type),
        elective_type=_s(row.get("electiveType")),
        hours=_s(row.get("hours")),
        kcjj=_s(row.get("kcjj")),
        batch_code=_s(batch_code),
        remark=_remark_from_row(row),
    )


def from_program_course(
        course_row: Dict[str, Any],
        tc: Dict[str, Any],
        course_kind: str,
        teaching_class_type: str,
        batch_code: str,
) -> Course:
    """解析 ``programCourse.do`` 的父子结构（抓包 ``#39``）。

    父子合并规则：
    - ``course_name`` / ``credit`` / ``hours`` 取**父级** ``course_row``
      （``tcList`` 子行里这些字段为空串/缺失）；
    - ``teaching_class_id`` / ``course_number`` / ``teacher_name`` /
      ``teaching_place`` / ``class_capacity`` / ``number_of_selected`` /
      ``number_of_first_volunteer`` / ``is_full`` / ``is_choose`` /
      ``campus_name`` / ``elective_type`` 取**子行** ``tc``。
    """
    return Course(
        teaching_class_id=_s(tc.get("teachingClassID")),
        course_number=_s(tc.get("courseNumber")),
        course_name=_s(course_row.get("courseName")),
        credit=_s(course_row.get("credit")),
        teacher_name=_s(tc.get("teacherName")),
        teaching_place=_s(tc.get("teachingPlace")),
        campus_name=_s(tc.get("campusName")),
        class_capacity=_s(tc.get("classCapacity")),
        number_of_selected=_s(tc.get("numberOfSelected")),
        number_of_first_volunteer=_s(tc.get("numberOfFirstVolunteer")),
        is_full=_s(tc.get("isFull")),
        is_choose=_s(tc.get("isChoose")),
        course_kind=_kind_str(course_kind),
        teaching_class_type=_s(teaching_class_type),
        elective_type=_s(tc.get("electiveType")),
        hours=_s(course_row.get("hours")),
        kcjj=_s(course_row.get("kcjj")),
        batch_code=_s(batch_code),
        # 备注可能在父级 course_row，也可能挂在子教学班 tc 上，两处都取
        remark=_remark_from_row(course_row) or _remark_from_row(tc),
    )


def from_result_row(
        row: Dict[str, Any],
        batch_code: str,
) -> Course:
    """解析 ``courseResult.do`` 的单行（抓包 ``[2]`` 我的报名 / ``[3]`` 我的课程）。

    与 ``from_public_course`` 的差异（结果行字段集不同）：
    - ``selectStatus``（"99"=已选中 / "01"=报名队列）映射 ``is_choose``（仅
      "99" 记 "1"，报名队列尚未选中不记）；
    - ``remark`` 取 ``extInfo``（抓包 [2]/[3] 实证：备注承载字段是 ``extInfo``
      ——单行如「请选课学生加入QQ群：364878154」，也可是含换行的多行长通知，
      两份抓包里 ``comment`` 全为 null）；``extInfo`` 为空时回落 ``comment``
      （防御：两字段都可能承载备注）；``comment`` 非 str 的脏值一律吞为空串
      （个别批次可能下发「让报名的人加QQ群XXX」这类文案，绝不让 dict/int
      流进展示层，也严禁写日志）；
    - ``can_delete`` 取 ``canDelete``（"1" 才显示「退选」）；
    - ``category_name`` 取 ``kclx``（如「体育」「专业平台」）；``[3]`` 里该值
      可能为**空串**，此时回落 ``MENU_CODE_NAMES.get(teachingClassType,
      teachingClassType)``（未收录的 code 原样展示，不编造中文名）；
    - ``numberOfFirstVolunteer`` 在 ``[3]`` 里是**「已满」这类字符串**：原样
      存入 ``number_of_first_volunteer`` 即可不崩（结果卡片不做概率计算，
      不参与任何数值分支）；
    - 结果行没有 ``numberOfSelected`` / ``kcjj``，保持默认空串。
    """
    teaching_class_type = _s(row.get("teachingClassType"))
    kclx = _s(row.get("kclx")).strip()
    category = kclx or MENU_CODE_NAMES.get(teaching_class_type, teaching_class_type)
    # 备注：extInfo 优先（抓包实证的承载字段），为空回落 comment / extMsg
    remark = _remark_from_row(row)
    return Course(
        teaching_class_id=_s(row.get("teachingClassID")),
        course_number=_s(row.get("courseNumber")),
        course_name=_s(row.get("courseName")),
        credit=_s(row.get("credit")),
        teacher_name=_s(row.get("teacherName")),
        teaching_place=_s(row.get("teachingPlace")),
        campus_name=_s(row.get("campusName")),
        class_capacity=_s(row.get("classCapacity")),
        number_of_selected=_s(row.get("numberOfSelected")),
        # 「已满」这类字符串原样透传（不参与数值计算，见 docstring）
        number_of_first_volunteer=_s(row.get("numberOfFirstVolunteer")),
        is_full=_s(row.get("isFull")),
        is_choose="1" if _s(row.get("selectStatus")) == "99" else "",
        course_kind=_kind_str(row.get("courseKind")),
        teaching_class_type=teaching_class_type,
        elective_type=_s(row.get("electiveType")),
        hours=_s(row.get("hours")),
        kcjj=_s(row.get("kcjj")),
        batch_code=_s(batch_code),
        remark=remark,
        can_delete=_s(row.get("canDelete")),
        category_name=category,
    )


def parse_batch(batch_dict: Dict[str, Any]) -> Batch:
    """解析 ``batch.do`` 的单个批次（抓包 ``#24``）。"""
    return Batch(
        code=_s(batch_dict.get("code")),
        name=_s(batch_dict.get("name")),
        begin_time=_s(batch_dict.get("beginTime")),
        end_time=_s(batch_dict.get("endTime")),
        type_name=_s(batch_dict.get("typeName")),
        tactic_name=_s(batch_dict.get("tacticName")),
        school_term=_s(batch_dict.get("schoolTerm")),
        limit_menu_list=list(batch_dict.get("limitMenuList") or []),
    )


def parse_menu(menu_dict: Dict[str, Any]) -> Menu:
    """解析 ``limitMenuList`` 中的单个菜单项。

    ``courseKind`` 走 ``_kind_str``：用户实测某些来源的该值本身是嵌套菜单
    dict，直接 ``_s()`` 会把整坨 dict 文本流进 ``Menu.course_kind``。
    """
    return Menu(
        menu_code=_s(menu_dict.get("menuCode")),
        menu_name=_s(menu_dict.get("menuName")),
        course_kind=_kind_str(menu_dict.get("courseKind")),
        limit_volunteer=_s(menu_dict.get("limitVolunteer")),
        is_open=_s(menu_dict.get("isopen")),
        is_allow_select=_s(menu_dict.get("isAllowSelect")),
        parent_menu_code=_s(menu_dict.get("parentMenuCode")),
    )


def filter_selectable_menus(menus: List[Menu]) -> List[Menu]:
    """过滤出可参与选课的类别菜单（用于类别区 Tab）。

    过滤规则：
    1. 显式剔除 ``menu_code`` 为 ``SC``（服务端收藏入口，本插件禁用）与
       ``QB``（课表查询）的项；
    2. 剔除 ``course_kind`` 为 ``None``/空/``"-"`` 的**父级菜单**——父级菜单
       即被其他菜单以 ``parentMenuCode`` 引用的分组节点（抓包实证：``GG``、
       ``TX`` 等父级在 ``limitMenuList`` 中 ``courseKind`` 为 null，在
       ``sysparam.menuMap`` 中为 ``"-"``）。叶子菜单（``ZY``/``TY``/``GG01``
       等）即使 ``courseKind`` 为空也保留，其真实取值来自 ``menuMap``。
    """
    parent_codes = {m.parent_menu_code for m in menus if m.parent_menu_code}
    result: List[Menu] = []
    for m in menus:
        if m.menu_code in ("SC", "QB"):
            continue
        if m.course_kind in ("", "-") and m.menu_code in parent_codes:
            continue
        result.append(m)
    return result


def _menu_kind_pairs(menu_list: Any) -> Dict[str, str]:
    """从 ``limitMenuList`` 形态的列表抽取 ``{menu_code: course_kind}``。

    跳过 ``menu_code`` 为空、``course_kind`` 为 None/空/``"-"`` 的项（``"-"`` 是
    父级菜单在 ``sysparam.menuMap`` 中的占位值，抓包 ``#26`` 实证）。
    """
    pairs: Dict[str, str] = {}
    for item in menu_list or []:
        if not isinstance(item, dict):
            continue
        code = _s(item.get("menuCode"))
        # courseKind 可能是嵌套菜单 dict（用户实测）→ 走 _kind_str 防整坨入 map
        kind = _kind_str(item.get("courseKind"))
        if not code or not kind or kind == "-":
            continue
        pairs[code] = kind
    return pairs


def build_course_kind_map(client, batch_limit_menu_list=None) -> Dict[str, str]:
    """构建 ``menu_code → course_kind`` 映射（三级降级，高级覆盖低级）。

    抓包 ``#24``（batch.do）的 ``limitMenuList`` 中 ``courseKind`` 可能全为 null
    （本仓库夹具 53 条菜单全为 null），真实取值在两处：

    1. 抓包 ``#26``（sysparam.do）的 ``data.menuMap``：``GG02 → "6,7"``、
       ``ZY → "1"``、``TY → "2"``、``GG01 → "4"``、``MY → "5"``、``KZY → "12"``
       （父级 ``GG``/``TX``/``SC``/``QB`` 为 ``"-"``）；
    2. 抓包 ``#33``（student/{code}.do）的 ``data.electiveBatchList[].limitMenuList``。

    按 3（batch 兜底）→ 2（学生信息）→ 1（sysparam）的顺序写入，后者覆盖前者，
    因此返回的是「高级优先」的合并映射。任一步抛异常（含 client 未实现该方法）
    只记 ``logging.debug`` 并降级，**不冒泡**；网络不可用时返回已得到的部分或空 dict。

    ``course_kind`` 一律保持字符串（可能是 ``"6,7"`` 这类含逗号值），禁止转 int。
    """
    mapping: Dict[str, str] = {}

    # 3. 兜底：batch.do 的 limitMenuList（可能全为空）
    mapping.update(_menu_kind_pairs(batch_limit_menu_list))

    # 2. student/{code}.do 的 electiveBatchList[].limitMenuList
    try:
        data = client.fetch_student() or {}
        for batch in data.get("electiveBatchList") or []:
            mapping.update(_menu_kind_pairs((batch or {}).get("limitMenuList")))
    except Exception as e:
        logging.debug("从学生信息接口构建 course_kind 映射失败：%s", e)

    # 1. sysparam.do 的 menuMap（优先级最高）
    try:
        data = client.fetch_sysparam() or {}
        menu_map = data.get("menuMap") or {}
        if isinstance(menu_map, dict):
            for code, kind in menu_map.items():
                # menuMap 值同样可能是嵌套菜单 dict（用户实测）→ 走 _kind_str
                code_s, kind_s = _s(code), _kind_str(kind)
                if code_s and kind_s and kind_s != "-":
                    mapping[code_s] = kind_s
    except Exception as e:
        logging.debug("从 sysparam 构建 course_kind 映射失败：%s", e)

    return mapping


def _to_float(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def selection_probability(course: Course, tactic_name: str | None = None) -> str:
    """抽签制选中概率 = 容量 / 报名人数（展示用）。

    用户原话：「选课的逻辑是从报名人数中抽取指定人数，如果1000个人报容量
    100人的课程，概率就是10%」。卡片 ``X/Y`` 中 ``X``（``number_of_selected``）
    是**报名人数**，``Y``（``class_capacity``）是**容量**，概率即
    ``容量 / 报名人数``。

    规则（**顺序即语义，不可调换**）：
    1. ``is_full == "1"``（服务端标记已满）→ ``"0%"``，优先于一切；
    2. 容量不可解析（缺失/非数字）→ ``"—"``；容量 ``<= 0`` → ``"0%"``；
    3. 已选（报名人数）**为空**（缺失/空串/纯空白，卡片显示 ``/XXX``）→ ``"无"``
       （没有报名人数，无法计算概率）；
    4. 报名人数不可解析/``<= 0``（如 ``"0"``）→ 视为无人报名 → 无人竞争
       → ``"100%"``（如 ``0/185``）；
    5. ``pct = round(容量 / 报名人数 * 100)``，夹取到 ``[0, 100]``
       （容量 > 报名人数时结果 ``> 100%``，夹取为 ``"100%"``）。

    为什么只用这两个数字（用户明确要求）：
    - ``numberOfFirstVolunteer`` 在真实响应中**恒为 null**（夹具 12 条全为 null），
      此前依赖它做分支是显示「—」的根因，故**不再读取**；
    - ``tacticName`` 在不同批次下取值不一致（「先选先得」/「可选可退」/…），
      分支判断不稳定，故**不再依赖**。``tactic_name`` 形参仅为兼容既有调用保留
      （``ui/cards.py``、``ui/favorites.py`` 仍按位置传参），**不参与计算**。

    健壮性：字段为 ``None``/空串/非数字都不抛异常（``_to_float`` 返回 ``None``）。
    """
    # tactic_name 不参与计算（见 docstring），仅为兼容既有调用保留
    if course.is_full == "1":
        return "0%"  # 1. 服务端标记已满，优先于一切
    capacity = _to_float(course.class_capacity)
    if capacity is None:
        return "—"  # 2. 容量缺失，无法计算
    if capacity <= 0:
        return "0%"  # 2. 容量为 0（或异常负值），无人能被抽中
    selected = course.number_of_selected
    if selected is None or not str(selected).strip():
        return "无"  # 3. 已选为空（卡片显示 /XXX）→ 无法计算概率
    applicants = _to_float(selected)
    if applicants is None or applicants <= 0:
        return "100%"  # 4. 无人报名（0/185）→ 无人竞争 → 100%
    pct = round(capacity / applicants * 100)  # 5. 抽签：容量 / 报名人数
    pct = max(0, min(100, pct))  # 夹取：容量 > 报名人数等异常数据 → 100%
    return f"{pct}%"


def remaining_seats(course: Course) -> int | None:
    """先到先得课程的剩余名额 = 容量 - 已选人数（展示/抢课门控用）。

    - 容量不可解析（缺失/非数字）→ ``None``（无法判断，调用方应放行请求）；
    - 已选人数不可解析/为空 → 视为 0（尚未有人占用）；
    - 结果为 ``int``，可能为负（超额），调用方按 ``<= 0`` 视为已满。
    """
    capacity = _to_float(course.class_capacity)
    if capacity is None:
        return None
    selected = _to_float(course.number_of_selected)
    if selected is None:
        selected = 0.0
    return int(capacity - selected)


def parse_course_rows(
        rows,
        teaching_class_type: str,
        course_kind: str,
        batch_code: str,
) -> List[Course]:
    """把课程查询 ``dataList`` 行解析成 ``Course`` 列表（按类别路由）。

    - ``teaching_class_type == "ZY"`` → ``programCourse.do`` 父子结构，逐条
      ``tcList`` 展开（``from_program_course``）；
    - 其余 → 扁平行（``from_public_course``）。

    非 dict 行安全跳过；``tcList`` 非 list 时按空处理。供选课页、收藏页刷新
    占用与调度器「先到先得余量检测」共用，避免各处重复实现路由逻辑。
    """
    courses: List[Course] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if teaching_class_type == "ZY":
            for tc in row.get("tcList") or []:
                if isinstance(tc, dict):
                    courses.append(
                        from_program_course(
                            row, tc, course_kind, teaching_class_type, batch_code
                        )
                    )
        else:
            courses.append(
                from_public_course(
                    row, course_kind, teaching_class_type, batch_code
                )
            )
    return courses
