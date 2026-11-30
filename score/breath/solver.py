"""换气申请的排期求解。

规则：
- 每条申请在给定的含首尾拍窗内安排一拍，且只能选该声部没有唱词的拍；
- 同一拍最多安排一个声部；
- 同声部的各条申请必须各占不同拍；
- 一轮改窗要为所有申请找齐位置，仍可变更的已排拍位可以挪动；
- 已开唱小节与已领取受保护的拍位作为固定约束，不可挪动。
"""
from dataclasses import dataclass, field

from score.breath.eligibility import BreathValidation, window_options
from score.edition.snapshot import EditionSnapshot


@dataclass(frozen=True)
class BreathApplication:
    app_id: int
    voice: str
    bar: str
    first_beat: int
    last_beat: int
    options: frozenset[int] = field(hash=False, compare=False)


@dataclass(frozen=True)
class ScheduleResult:
    placements: dict[int, int]
    """申请号到快照拍列的映射。"""


@dataclass(frozen=True)
class ScheduleConflict:
    """排不齐时指出发生冲突的申请和拍窗。"""

    applications: tuple[BreathApplication, ...]
    reason: str


def build_applications(
    snapshot: EditionSnapshot,
    raw: tuple[tuple[int, str, str, int, int], ...],
) -> tuple[BreathApplication, ...]:
    applications = []
    seen_ids = set()
    for app_id, voice, bar, first_beat, last_beat in raw:
        if app_id in seen_ids:
            raise BreathValidation(f'换气申请 {app_id} 重复登记')
        seen_ids.add(app_id)
        options = window_options(snapshot, voice, bar, first_beat, last_beat)
        applications.append(BreathApplication(app_id, voice, bar, first_beat, last_beat, options))
    return tuple(applications)


def _impossible_application(
    applications: tuple[BreathApplication, ...], fixed: dict[int, int]
) -> BreathApplication | None:
    for application in applications:
        if application.app_id in fixed:
            continue
        if not application.options:
            return application
    return None


def solve(
    applications: tuple[BreathApplication, ...],
    *,
    fixed: dict[int, int] | None = None,
) -> ScheduleResult | ScheduleConflict:
    """为全部申请寻找互不冲突的拍列。

    fixed 给出不可挪动的拍位（已开唱或受保护的领取），其合法性先单独核验。
    """
    fixed = dict(fixed or {})
    by_id = {application.app_id: application for application in applications}

    # 固定约束本身可能已经落在唱词拍上或互相撞拍。
    used_beats: set[int] = set()
    used_by_voice: dict[str, set[int]] = {}
    for app_id, column in fixed.items():
        application = by_id.get(app_id)
        if application is None:
            return ScheduleConflict((), f'固定拍位引用了不存在的申请 {app_id}')
        if column not in application.options:
            return ScheduleConflict(
                (application,),
                f'申请 {app_id} 的受保护拍位已不在其拍窗可选拍内',
            )
        if column in used_beats:
            rivals = tuple(
                other for other in applications
                if other.app_id != app_id and fixed.get(other.app_id) == column
            )
            return ScheduleConflict((application, *rivals), f'受保护拍位在同一拍 {column + 1} 相撞')
        if column in used_by_voice.setdefault(application.voice, set()):
            return ScheduleConflict((application,), f'声部 {application.voice} 的受保护拍位重复')
        used_beats.add(column)
        used_by_voice[application.voice].add(column)

    blocked = _impossible_application(applications, fixed)
    if blocked is not None:
        return ScheduleConflict((blocked,), f'申请 {blocked.app_id} 的拍窗内没有该声部的休止拍')

    movable = [application for application in applications if application.app_id not in fixed]

    def backtrack(index: int) -> dict[int, int] | None:
        if index == len(movable):
            return {}
        # 最少可选值优先（MRV），按申请在序列中的顺序打破平局。
        ordered = sorted(
            range(index, len(movable)),
            key=lambda pos: (
                len(movable[pos].options - used_beats - used_by_voice.setdefault(movable[pos].voice, set())),
                movable[pos].app_id,
            ),
        )
        chosen_pos = ordered[0]
        movable[index], movable[chosen_pos] = movable[chosen_pos], movable[index]
        application = movable[index]
        voice_beats = used_by_voice.setdefault(application.voice, set())
        candidates = sorted(application.options - used_beats - voice_beats)
        for column in candidates:
            used_beats.add(column)
            voice_beats.add(column)
            rest = backtrack(index + 1)
            if rest is not None:
                rest[application.app_id] = column
                return rest
            used_beats.remove(column)
            voice_beats.remove(column)
        movable[index], movable[chosen_pos] = movable[chosen_pos], movable[index]
        return None

    placements = backtrack(0)
    if placements is None:
        return ScheduleConflict(tuple(movable), '现有拍窗无法让所有申请各占一个不同的休止拍')
    placements.update(fixed)
    return ScheduleResult(placements)


def conflict_window_text(conflict: ScheduleConflict) -> list[str]:
    return [
        f'申请 {application.app_id}（{application.voice} · 小节 {application.bar} · '
        f'第 {application.first_beat + 1} 至 {application.last_beat + 1} 拍）'
        for application in conflict.applications
    ]
