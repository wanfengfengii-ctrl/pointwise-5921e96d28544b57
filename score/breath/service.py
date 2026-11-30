"""换气排期的事务编排与公开规则。

公开规则（团员与指挥共用，领表恰逢改排时也按同一规则办理）：
1. 每条换气申请在给定的含首尾拍窗内安排一拍，只能选该声部没有唱词的拍；
2. 同一拍最多安排一个声部，同声部各条申请各占不同拍；
3. 一轮改窗为所有申请重新找齐位置，仍可变更的已排拍位可以挪动；
4. 排不齐时整轮拒绝，记录冲突申请与拍窗，原表继续生效；
5. 指挥标记小节已开唱后，该小节的安排不再增减或挪动；
6. 领表后开唱前再改窗：protect 模式保护已领拍位并拒绝冲突修改；
   reissue 模式为受影响的未开唱声部换发新表并标明旧表失效；
7. 可选拍只取自定稿快照，修改工作谱不改变定稿里的可选拍；旧表按原编号可查。
"""
import sqlite3
from dataclasses import dataclass

from score.breath import store
from score.breath.eligibility import voice_row, window_options
from score.breath.solver import (
    BreathApplication,
    ScheduleConflict,
    build_applications,
    conflict_window_text,
    solve,
)
from score.edition.readback import read_edition
from score.edition.snapshot import EditionSnapshot


class BreathNotFound(LookupError):
    """定稿或申请不存在。"""


class BreathRuleError(ValueError):
    """违反公开排期规则（含拍窗非法、撞开唱锁定、保护冲突）。"""


@dataclass(frozen=True)
class PlacementView:
    app_id: int
    voice: str
    bar: str
    beat: int
    column: int


@dataclass(frozen=True)
class PlanView:
    plan: store.PlanRow
    placements: tuple[PlacementView, ...]
    conflict_lines: tuple[str, ...]


@dataclass(frozen=True)
class BreathDesk:
    edition_number: int
    snapshot: EditionSnapshot
    applications: tuple[store.ApplicationRow, ...]
    active_plan: PlanView | None
    plans: tuple[store.PlanRow, ...]
    started_bars: frozenset[str]
    pickups: tuple[store.PickupRow, ...]


def _load(db: sqlite3.Connection, edition: int):
    try:
        published = read_edition(db, edition)
    except LookupError as error:
        raise BreathNotFound('定稿号码不存在，无法安排换气') from error
    return published.catalogue, published.snapshot


def _assert_bar_in_snapshot(snapshot: EditionSnapshot, bar: str) -> None:
    if not any(column.bar == bar for column in snapshot.grid.columns):
        raise BreathRuleError(f'小节 {bar} 不在定稿范围内')


def _assert_voice(snapshot: EditionSnapshot, voice: str) -> None:
    if not any(entry.id == voice for entry in snapshot.grid.voices):
        raise BreathRuleError(f'声部 {voice} 不在定稿中')


def _validate_window(
    snapshot: EditionSnapshot, voice: str, bar: str, first_beat: int, last_beat: int
) -> None:
    _assert_voice(snapshot, voice)
    _assert_bar_in_snapshot(snapshot, bar)
    if not window_options(snapshot, voice, bar, first_beat, last_beat):
        raise BreathRuleError(
            f'小节 {bar} 第 {first_beat + 1} 至 {last_beat + 1} 拍的窗内，'
            f'声部 {voice} 没有可换气的休止拍'
        )


def _plan_view(
    snapshot: EditionSnapshot,
    plan: store.PlanRow,
    placements: dict[int, int],
    applications: tuple[store.ApplicationRow, ...],
    conflict_lines: tuple[str, ...] = (),
) -> PlanView:
    rows = {row.app_id: row for row in applications}
    views = tuple(
        PlacementView(
            app_id,
            rows[app_id].voice,
            rows[app_id].bar,
            snapshot.grid.columns[column].beat,
            column,
        )
        for app_id, column in sorted(placements.items())
    )
    return PlanView(plan, views, conflict_lines)


def add_application(
    db: sqlite3.Connection, edition: int, voice: str, bar: str, first_beat: int, last_beat: int
) -> int:
    """登记一条换气申请，并立即在整轮里为全部申请找齐位置。"""
    _catalogue, snapshot = _load(db, edition)
    if bar in store.started_bars(db, edition):
        raise BreathRuleError(f'小节 {bar} 已开唱，安排不能再增减或挪动')
    _validate_window(snapshot, voice, bar, first_beat, last_beat)
    with db:
        db.execute('BEGIN IMMEDIATE')
        if bar in store.started_bars(db, edition):
            raise BreathRuleError(f'小节 {bar} 已开唱，安排不能再增减或挪动')
        app_id = store.insert_application(db, edition, voice, bar, first_beat, last_beat)
        _run_round(db, edition, snapshot, mode='protect')
        return app_id


def change_window(
    db: sqlite3.Connection,
    edition: int,
    app_id: int,
    first_beat: int,
    last_beat: int,
    *,
    mode: str,
) -> PlanView:
    """一轮改窗：挪动仍可变更的拍位，为所有申请找齐位置。"""
    if mode not in ('protect', 'reissue'):
        raise BreathRuleError('改窗模式必须是 protect 或 reissue')
    _catalogue, snapshot = _load(db, edition)
    with db:
        db.execute('BEGIN IMMEDIATE')
        application = store.get_application(db, app_id)
        if application is None or application.edition != edition:
            raise BreathNotFound('换气申请不存在')
        if application.bar in store.started_bars(db, edition):
            raise BreathRuleError(f'小节 {application.bar} 已开唱，安排不能再挪动')
        _validate_window(snapshot, application.voice, application.bar, first_beat, last_beat)
        db.execute('SAVEPOINT breath_round')
        db.execute(
            'UPDATE breath_applications SET first_beat = ?, last_beat = ? WHERE app_id = ?',
            (first_beat, last_beat, app_id),
        )
        return _run_round(db, edition, snapshot, mode=mode)


def _domain_applications(
    db: sqlite3.Connection, edition: int, snapshot: EditionSnapshot
) -> tuple[BreathApplication, ...]:
    raw = tuple(
        (row.app_id, row.voice, row.bar, row.first_beat, row.last_beat)
        for row in store.list_applications(db, edition)
    )
    return build_applications(snapshot, raw)


def _fixed_placements(
    db: sqlite3.Connection,
    edition: int,
    applications: tuple[BreathApplication, ...],
    mode: str,
) -> dict[int, int]:
    """根据公开规则得到本轮不可挪动的拍位。"""
    active = store.get_active_plan(db, edition)
    if active is None:
        return {}
    current = store.plan_placements(db, active.plan_id)
    started = store.started_bars(db, edition)
    app_by_id = {item.app_id: item for item in applications}
    protected_pickups = {
        pickup.voice for pickup in store.active_pickups(db, edition) if pickup.protected
    }
    fixed: dict[int, int] = {}
    for app_id, column in current.items():
        application = app_by_id[app_id]
        if application.bar in started:
            fixed[app_id] = column
        elif mode == 'protect' and application.voice in protected_pickups:
            fixed[app_id] = column
    return fixed


def _run_round(
    db: sqlite3.Connection,
    edition: int,
    snapshot: EditionSnapshot,
    *,
    mode: str,
) -> PlanView:
    applications = _domain_applications(db, edition, snapshot)
    fixed = _fixed_placements(db, edition, applications, mode)
    result = solve(applications, fixed=fixed)
    rows = store.list_applications(db, edition)

    if isinstance(result, ScheduleConflict):
        lines = conflict_window_text(result)
        reason = result.reason + '\n' + '\n'.join(lines)
        # 先回到窗口修改之前的保存点，使申请窗与原换气表保持上一轮的样子；
        # 再把被拒绝的轮次落库并提交（保存点之前无任何改动），原表继续生效。
        db.execute('ROLLBACK TO SAVEPOINT breath_round')
        db.execute('RELEASE SAVEPOINT breath_round')
        store.insert_plan(db, edition, store.PLAN_REJECTED, {}, reason)
        db.commit()
        raise BreathRuleError(
            '本轮改窗排不齐，已整笔拒绝，原换气表继续生效：' + '；'.join(lines)
        )

    previous = store.get_active_plan(db, edition)
    placements = dict(result.placements)
    plan = store.insert_plan(db, edition, store.PLAN_ACTIVE, placements, None)
    if previous is not None:
        store.supersede_plan(db, previous.plan_id, plan.plan_id)
        # 换发：旧表上的领取记录标明失效，团员可按新表重新领取。
        store.invalidate_pickups_of_plan(db, edition, previous.plan_id, plan.plan_id)
    return _plan_view(snapshot, plan, placements, rows)


def mark_bar_started(db: sqlite3.Connection, edition: int, bar: str) -> None:
    _catalogue, snapshot = _load(db, edition)
    _assert_bar_in_snapshot(snapshot, bar)
    with db:
        db.execute('BEGIN IMMEDIATE')
        store.mark_bar_started(db, edition, bar)


def pickup_table(
    db: sqlite3.Connection, edition: int, voice: str, *, protected: bool
) -> PlanView:
    """团员领取本声部当前有效的换气表。"""
    _catalogue, snapshot = _load(db, edition)
    _assert_voice(snapshot, voice)
    with db:
        db.execute('BEGIN IMMEDIATE')
        active = store.get_active_plan(db, edition)
        if active is None:
            raise BreathRuleError('还没有排好的换气表，请先完成一轮排期')
        store.record_pickup(db, edition, voice, active.plan_id, protected)
        return _plan_view(
            snapshot, active, store.plan_placements(db, active.plan_id),
            store.list_applications(db, edition),
        )


def desk_view(db: sqlite3.Connection, edition: int) -> BreathDesk:
    _catalogue, snapshot = _load(db, edition)
    applications = store.list_applications(db, edition)
    active_row = store.get_active_plan(db, edition)
    active_view = None
    if active_row is not None:
        active_view = _plan_view(
            snapshot, active_row,
            store.plan_placements(db, active_row.plan_id), applications,
        )
    return BreathDesk(
        edition,
        snapshot,
        applications,
        active_view,
        store.list_plans(db, edition),
        store.started_bars(db, edition),
        store.active_pickups(db, edition),
    )


def plan_history_view(db: sqlite3.Connection, edition: int, plan_id: int) -> PlanView:
    _catalogue, snapshot = _load(db, edition)
    plan = store.get_plan(db, edition, plan_id)
    if plan is None:
        raise BreathNotFound('换气表版本不存在')
    return _plan_view(
        snapshot, plan, store.plan_placements(db, plan_id), store.list_applications(db, edition)
    )


def eligible_beats_for(snapshot: EditionSnapshot, voice: str, bar: str) -> tuple[int, ...]:
    """页面表单使用：列出该声部在某小节所有无唱词的拍位（0 基）。"""
    row = voice_row(snapshot, voice)
    return tuple(
        column.beat
        for index, column in enumerate(snapshot.grid.columns)
        if column.bar == bar and not row[index]
    )
