"""可视化课表纯逻辑层（无 Qt）：事件构建、周次过滤、冲突、指标、候选匹配、摘要。"""
from __future__ import annotations

from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..api import models

MAX_PERIOD = 14
MAX_WEEK = 20
BLOCKS: Tuple[Tuple[int, int], ...] = (
    (1, 2), (3, 4), (5, 6), (7, 8), (9, 10), (11, 12), (13, 14),
)
BLOCK_LABELS: Tuple[str, ...] = tuple(f"{a}-{b}" for a, b in BLOCKS)
DEFAULT_DAY_BLOCKS = len(BLOCKS)

LAYER_COURSE = "course"
LAYER_ENROLL = "enroll"
LAYER_PLAN = "plan"
LAYER_PLACEHOLDER = "placeholder"
LAYER_GHOST = "ghost"
READ_ONLY_LAYERS = (LAYER_COURSE, LAYER_ENROLL)
EDITABLE_LAYERS = (LAYER_PLAN, LAYER_PLACEHOLDER)


@dataclass
class TimetableEvent:
    """课表事件（一门课的一个上课时段 / 一个占位）。"""

    key: str = ""
    layer: str = LAYER_PLAN
    source_id: str = ""
    title: str = ""
    teacher: str = ""
    course_number: str = ""
    teaching_class_id: str = ""
    credit: float = 0.0
    credit_text: str = ""
    day: int = 0
    start: int = 0
    end: int = 0
    weeks: frozenset = field(default_factory=frozenset)
    weeks_text: str = ""
    room: str = ""
    raw: str = ""
    conflict: bool = False


@dataclass
class TimetableMetrics:
    credits: float = 0.0
    conflict_count: int = 0
    free_half_days: List[str] = field(default_factory=list)
    early_days: List[str] = field(default_factory=list)


def default_state() -> dict:
    return {
        "planned": [],
        "placeholders": [],
        "next_placeholder_id": 1,
        "view": {
            "week": "all",
            "compact": False,
            "hide_conflicts": False,
            "show_enroll": True,
        },
    }


def _as_bool(value, default: bool) -> bool:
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


def _as_int(value, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def parse_credit(value: Any) -> float:
    try:
        credit = float(value)
    except (TypeError, ValueError):
        return 0.0
    if credit < 0:
        return 0.0
    return credit


def format_credits(total: float) -> str:
    """学分展示：整数不带小数点，非整数最多 2 位并去掉末尾 0。"""
    total = float(total or 0.0)
    if abs(total - round(total)) < 1e-9:
        return str(int(round(total)))
    return f"{total:.2f}".rstrip("0").rstrip(".")


def block_label_for(start: int, end: int) -> Optional[str]:
    for (low, high), label in zip(BLOCKS, BLOCK_LABELS):
        if start == low and end == high:
            return label
    return None


def parse_block_label(label: Any) -> Optional[Tuple[int, int]]:
    text = str(label or "").strip()
    for (low, high), known in zip(BLOCKS, BLOCK_LABELS):
        if text == known:
            return low, high
    return None


def block_index_for_period(period: int) -> int:
    for index, (low, high) in enumerate(BLOCKS):
        if low <= period <= high:
            return index
    return 0


def normalize_state(raw: Any) -> dict:
    """把任意持久化值归一化为合法课表状态（容错、补默认、去重）。"""
    state = default_state()
    if not isinstance(raw, dict):
        return state
    planned = []
    seen_ids = set()
    for item in raw.get("planned") or []:
        if not isinstance(item, dict):
            continue
        record = {k: ("" if v is None else v) for k, v in item.items() if isinstance(k, str)}
        tid = str(record.get("teaching_class_id") or "")
        if not tid or tid in seen_ids:
            continue
        record["teaching_class_id"] = tid
        seen_ids.add(tid)
        planned.append(record)
    state["planned"] = planned

    placeholders = []
    seen_pids = set()
    max_pid = 0
    for item in raw.get("placeholders") or []:
        if not isinstance(item, dict):
            continue
        pid = _as_int(item.get("id"), 0)
        if pid <= 0 or pid in seen_pids:
            continue
        seen_pids.add(pid)
        max_pid = max(max_pid, pid)
        day = _as_int(item.get("day"), 0)
        if day < 0 or day > 7:
            day = 0
        block = str(item.get("block") or BLOCK_LABELS[0])
        if parse_block_label(block) is None:
            block = BLOCK_LABELS[0]
        name = str(item.get("name") or "").strip() or f"占位 {pid}"
        credit = parse_credit(item.get("credit", 2))
        placeholders.append({
            "id": pid,
            "name": name,
            "day": day,
            "block": block,
            "credit": credit,
        })
    state["placeholders"] = placeholders
    next_id = _as_int(raw.get("next_placeholder_id"), 1)
    state["next_placeholder_id"] = max(next_id, max_pid + 1, 1)

    view_raw = raw.get("view") if isinstance(raw.get("view"), dict) else {}
    week = view_raw.get("week", "all")
    if week != "all":
        week_num = _as_int(week, 0)
        week = week_num if 1 <= week_num <= MAX_WEEK else "all"
    state["view"] = {
        "week": week,
        "compact": _as_bool(view_raw.get("compact"), False),
        "hide_conflicts": _as_bool(view_raw.get("hide_conflicts"), False),
        "show_enroll": _as_bool(view_raw.get("show_enroll"), True),
    }
    return state


def course_from_dict(record: Any) -> Optional[models.Course]:
    if isinstance(record, models.Course):
        return record
    if not isinstance(record, dict):
        return None
    valid = {f.name for f in dataclass_fields(models.Course)}
    data = {
        k: ("" if v is None else str(v))
        for k, v in record.items()
        if k in valid
    }
    return models.Course(**data)


def course_to_dict(course: models.Course, tactic_name: str = "") -> dict:
    from dataclasses import asdict

    record = asdict(course)
    record["tactic_name"] = tactic_name or ""
    return record


def _event_identity(event: TimetableEvent) -> Optional[str]:
    if event.layer == LAYER_PLACEHOLDER or event.layer == LAYER_GHOST and not event.teaching_class_id:
        return None
    if event.teaching_class_id:
        return f"tc:{event.teaching_class_id}"
    if event.course_number:
        return f"no:{event.course_number}"
    return None


def _event_identity_for_course(course: models.Course) -> Optional[str]:
    if course.teaching_class_id:
        return f"tc:{course.teaching_class_id}"
    if course.course_number:
        return f"no:{course.course_number}"
    return None


def _course_identity_compare(course: models.Course, event: TimetableEvent) -> bool:
    """True 表示二者属于同一课程（不构成冲突）。"""
    if course.teaching_class_id and event.teaching_class_id:
        if course.teaching_class_id == event.teaching_class_id:
            return True
    if course.course_number and event.course_number:
        return course.course_number == event.course_number
    return False


def event_slot(event: TimetableEvent) -> models.CourseSlot:
    return models.CourseSlot(
        day=event.day,
        start=event.start,
        end=event.end,
        weeks=frozenset(event.weeks or ()),
        weeks_text=event.weeks_text,
        room=event.room,
        raw=event.raw,
    )


def event_active_in_week(event: TimetableEvent, week: Any) -> bool:
    if week in (None, "", "all", 0, "0"):
        return True
    try:
        week_num = int(week)
    except (TypeError, ValueError):
        return True
    if not event.weeks:
        return True
    return week_num in event.weeks


def visible_events(events: Iterable[TimetableEvent], week: Any) -> List[TimetableEvent]:
    return [ev for ev in events if event_active_in_week(ev, week)]


def events_conflict(first: TimetableEvent, second: TimetableEvent) -> bool:
    if first.day != second.day or first.day <= 0:
        return False
    if first.start > second.end or second.start > first.end:
        return False
    id_first = _event_identity(first)
    id_second = _event_identity(second)
    if id_first is None and id_second is None:
        return False
    if id_first is not None and id_second is not None and id_first == id_second:
        return False
    if first.teaching_class_id and first.teaching_class_id == second.teaching_class_id:
        return False
    if first.course_number and first.course_number == second.course_number:
        return False
    if first.weeks and second.weeks and first.weeks.isdisjoint(second.weeks):
        return False
    return True


def conflict_pairs(events: Sequence[TimetableEvent]) -> List[Tuple[TimetableEvent, TimetableEvent]]:
    pairs = []
    for i, first in enumerate(events):
        for second in events[i + 1:]:
            if events_conflict(first, second):
                pairs.append((first, second))
    return pairs


def conflicting_keys(events: Sequence[TimetableEvent]) -> set:
    keys = set()
    for first, second in conflict_pairs(events):
        keys.add(first.key)
        keys.add(second.key)
    return keys


def build_events(
        my_courses: Iterable[Any] = (),
        my_enroll: Iterable[Any] = (),
        planned: Iterable[Any] = (),
        placeholders: Iterable[Any] = (),
) -> List[TimetableEvent]:
    events: List[TimetableEvent] = []
    readonly_tids = set()
    for items in (my_courses or (), my_enroll or ()):
        for item in items:
            course = course_from_dict(item)
            if course is not None and course.teaching_class_id:
                readonly_tids.add(course.teaching_class_id)
    layers = (
        (LAYER_COURSE, my_courses),
        (LAYER_ENROLL, my_enroll),
        (LAYER_PLAN, planned),
    )
    for layer, items in layers:
        for item in items or ():
            course = course_from_dict(item)
            if course is None or not course.teaching_class_id:
                continue
            # 计划中的课程已在「我的课程/我的报名」中存在时，以只读层为准，避免同格重复卡片
            if layer == LAYER_PLAN and course.teaching_class_id in readonly_tids:
                continue
            slots = models.parse_teaching_slots(course.teaching_place)
            credit = parse_credit(course.credit)
            for index, slot in enumerate(slots):
                events.append(TimetableEvent(
                    key=f"{layer}:{course.teaching_class_id}:{index}",
                    layer=layer,
                    source_id=course.teaching_class_id,
                    title=course.course_name or course.course_number or course.teaching_class_id,
                    teacher=course.teacher_name,
                    course_number=course.course_number,
                    teaching_class_id=course.teaching_class_id,
                    credit=credit,
                    credit_text=course.credit,
                    day=slot.day,
                    start=slot.start,
                    end=slot.end,
                    weeks=slot.weeks,
                    weeks_text=slot.weeks_text,
                    room=slot.room,
                    raw=slot.raw,
                ))
    for item in placeholders or ():
        if not isinstance(item, dict):
            continue
        pid = _as_int(item.get("id"), 0)
        day = _as_int(item.get("day"), 0)
        block = parse_block_label(item.get("block"))
        if pid <= 0 or day <= 0 or day > 7 or block is None:
            continue
        start, end = block
        events.append(TimetableEvent(
            key=f"{LAYER_PLACEHOLDER}:{pid}",
            layer=LAYER_PLACEHOLDER,
            source_id=str(pid),
            title=str(item.get("name") or "").strip() or f"占位 {pid}",
            credit=parse_credit(item.get("credit", 2)),
            credit_text=str(item.get("credit", "")),
            day=day,
            start=start,
            end=end,
            weeks=frozenset(),
            weeks_text="全周",
            room="",
            raw=BLOCK_LABELS[block_index_for_period(start)],
        ))
    return events


def preview_events(course: Any, conflict: bool = False) -> List[TimetableEvent]:
    course = course_from_dict(course)
    if course is None:
        return []
    events = []
    for index, slot in enumerate(models.parse_teaching_slots(course.teaching_place)):
        events.append(TimetableEvent(
            key=f"{LAYER_GHOST}:{course.teaching_class_id}:{index}",
            layer=LAYER_GHOST,
            source_id=course.teaching_class_id,
            title=course.course_name or course.course_number or "课程预览",
            teacher=course.teacher_name,
            course_number=course.course_number,
            teaching_class_id=course.teaching_class_id,
            credit=parse_credit(course.credit),
            credit_text=course.credit,
            day=slot.day,
            start=slot.start,
            end=slot.end,
            weeks=slot.weeks,
            weeks_text=slot.weeks_text,
            room=slot.room,
            raw=slot.raw,
            conflict=bool(conflict),
        ))
    return events


def course_conflicts(course: Any, events: Sequence[TimetableEvent]) -> bool:
    """课程（任意时段）是否与现有事件冲突（周次有交集才算）。"""
    course = course_from_dict(course)
    if course is None:
        return False
    slots = models.parse_teaching_slots(course.teaching_place)
    if not slots:
        return False
    for event in events:
        if _course_identity_compare(course, event):
            continue
        if event.layer == LAYER_GHOST:
            continue
        target = event_slot(event)
        for slot in slots:
            if models.slot_overlap(slot, target):
                return True
    return False


def conflicting_event_titles(course: Any, events: Sequence[TimetableEvent]) -> List[str]:
    course = course_from_dict(course)
    if course is None:
        return []
    slots = models.parse_teaching_slots(course.teaching_place)
    names: List[str] = []
    for event in events:
        if event.layer == LAYER_GHOST or _course_identity_compare(course, event):
            continue
        target = event_slot(event)
        if any(models.slot_overlap(slot, target) for slot in slots):
            if event.title and event.title not in names:
                names.append(event.title)
    return names


def unplaced_courses(
        my_courses: Iterable[Any] = (),
        my_enroll: Iterable[Any] = (),
        planned: Iterable[Any] = (),
) -> List[Tuple[str, models.Course]]:
    result: List[Tuple[str, models.Course]] = []
    seen = set()
    for layer, items in (
            (LAYER_COURSE, my_courses),
            (LAYER_ENROLL, my_enroll),
            (LAYER_PLAN, planned),
    ):
        for item in items or ():
            course = course_from_dict(item)
            if course is None or not course.teaching_class_id:
                continue
            if course.teaching_class_id in seen:
                continue
            if models.parse_teaching_slots(course.teaching_place):
                continue
            seen.add(course.teaching_class_id)
            result.append((layer, course))
    return result


def candidates_for_slot(
        favorites: Iterable[Any],
        planned: Iterable[Any],
        day: int,
        start: int,
        end: int,
        week: Any = "all",
) -> List[models.Course]:
    """反查某格（日次 + 节次区间 + 可选周次）覆盖的候选课程。"""
    target_weeks = frozenset()
    if week not in (None, "", "all", 0, "0"):
        try:
            target_weeks = frozenset({int(week)})
        except (TypeError, ValueError):
            target_weeks = frozenset()
    target = models.CourseSlot(day=int(day), start=int(start), end=int(end), weeks=target_weeks)
    seen = set()
    result: List[models.Course] = []
    for items in (favorites or (), planned or ()):
        for item in items:
            course = course_from_dict(item)
            if course is None or not course.teaching_class_id:
                continue
            if course.teaching_class_id in seen:
                continue
            slots = models.parse_teaching_slots(course.teaching_place)
            if any(models.slot_overlap(slot, target) for slot in slots):
                seen.add(course.teaching_class_id)
                result.append(course)
    return result


def capacity_ratio(course: Any) -> Optional[float]:
    course = course_from_dict(course)
    if course is None:
        return None
    try:
        capacity = float(course.class_capacity)
    except (TypeError, ValueError):
        return None
    if capacity <= 0:
        return None
    try:
        selected = float(course.number_of_selected)
    except (TypeError, ValueError):
        selected = 0.0
    return max(0.0, selected / capacity)


def ratio_label(course: Any) -> str:
    ratio = capacity_ratio(course)
    if ratio is None:
        return "报录比 —"
    return f"报录比 {round(ratio * 100)}%"


def sort_candidates(
        courses: Iterable[Any],
        planned_ids: Iterable[str] = (),
        events: Sequence[TimetableEvent] = (),
) -> List[models.Course]:
    planned_set = set(planned_ids or ())

    def sort_key(course: models.Course):
        planned = course.teaching_class_id in planned_set
        conflict = course_conflicts(course, events)
        ratio = capacity_ratio(course)
        ratio_value = ratio if ratio is not None else float("inf")
        return (
            0 if planned else 1,
            1 if conflict else 0,
            ratio_value,
            course.course_name or "",
        )

    return sorted(
        [c for c in (course_from_dict(item) for item in courses) if c is not None],
        key=sort_key,
    )


def total_credits(
        my_courses: Iterable[Any] = (),
        my_enroll: Iterable[Any] = (),
        planned: Iterable[Any] = (),
        placeholders: Iterable[Any] = (),
        show_enroll: bool = True,
) -> float:
    seen = set()
    total = 0.0
    groups = [my_courses, planned]
    if show_enroll:
        groups.insert(1, my_enroll)
    for items in groups:
        for item in items or ():
            course = course_from_dict(item)
            if course is None:
                continue
            key = course.course_number or course.teaching_class_id or course.course_name
            if not key or key in seen:
                continue
            seen.add(key)
            total += parse_credit(course.credit)
    for item in placeholders or ():
        if not isinstance(item, dict):
            continue
        key = f"placeholder:{item.get('id')}"
        if key in seen:
            continue
        seen.add(key)
        total += parse_credit(item.get("credit", 2))
    return total


def _overlaps(event: TimetableEvent, low: int, high: int) -> bool:
    return event.start <= high and event.end >= low


def compute_metrics(
        my_courses: Iterable[Any] = (),
        my_enroll: Iterable[Any] = (),
        planned: Iterable[Any] = (),
        placeholders: Iterable[Any] = (),
        events: Sequence[TimetableEvent] = (),
        week: Any = "all",
        show_enroll: bool = True,
) -> TimetableMetrics:
    active = visible_events(events, week)
    free = []
    early = []
    for day in range(1, 6):
        day_name = models.WEEKDAY_NAMES[day - 1]
        morning = not any(ev.day == day and _overlaps(ev, 1, 4) for ev in active)
        afternoon = not any(ev.day == day and _overlaps(ev, 5, 8) for ev in active)
        if morning:
            free.append(f"{day_name}上午")
        if afternoon:
            free.append(f"{day_name}下午")
    early_days = sorted({
        ev.day for ev in active
        if 1 <= ev.day <= 7 and ev.start <= 2 and ev.end >= 1
    })
    early = [models.WEEKDAY_NAMES[day - 1] for day in early_days]
    return TimetableMetrics(
        credits=total_credits(
            my_courses=my_courses,
            my_enroll=my_enroll,
            planned=planned,
            placeholders=placeholders,
            show_enroll=show_enroll,
        ),
        conflict_count=len(conflict_pairs(events)),
        free_half_days=free,
        early_days=early,
    )


def free_summary(metrics: TimetableMetrics) -> str:
    if not metrics.free_half_days:
        return "本周暂无空闲半天"
    return "空闲半天：" + "、".join(metrics.free_half_days)


def build_summary(
        course_groups: Iterable[Iterable[Any]],
        placeholders: Iterable[Any] = (),
) -> str:
    lines: List[str] = []
    seen = set()
    for group in course_groups or ():
        for item in group or ():
            course = course_from_dict(item)
            if course is None or not course.course_name:
                continue
            label = course.teacher_name or course.teaching_class_id or ""
            key = (course.course_name, label)
            if key in seen:
                continue
            seen.add(key)
            lines.append(f"{course.course_name} {label}".strip())
    for item in placeholders or ():
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip() or "占位"
        lines.append(f"{name}（占位）")
    return "\n".join(lines)
