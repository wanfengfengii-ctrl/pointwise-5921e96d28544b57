"""换气排期的 SQLite 存储。

一张定稿（edition）下累积多条换气申请；每轮求解生成一个换气表版本（plan）。
成功的轮次把旧表置为 superseded，被拒绝的轮次以 rejected 留痕，原表继续生效。
团员领取按 (定稿, 声部, 表版本) 登记，改窗换发时旧领取记录标明失效。
"""
import sqlite3
from dataclasses import dataclass


PLAN_ACTIVE = 'active'
PLAN_SUPERSEDED = 'superseded'
PLAN_REJECTED = 'rejected'


@dataclass(frozen=True)
class ApplicationRow:
    app_id: int
    edition: int
    voice: str
    bar: str
    first_beat: int
    last_beat: int


@dataclass(frozen=True)
class PlanRow:
    plan_id: int
    edition: int
    round: int
    status: str
    reason: str | None
    superseded_by: int | None


@dataclass(frozen=True)
class PickupRow:
    pickup_id: int
    edition: int
    voice: str
    plan_id: int
    protected: bool
    active: bool
    superseded_by_plan: int | None


def initialize_breath_store(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS breath_applications (
            app_id INTEGER PRIMARY KEY AUTOINCREMENT,
            edition INTEGER NOT NULL REFERENCES editions(number),
            voice TEXT NOT NULL,
            bar TEXT NOT NULL,
            first_beat INTEGER NOT NULL,
            last_beat INTEGER NOT NULL,
            CHECK (last_beat >= first_beat),
            CHECK (first_beat >= 0)
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS breath_plans (
            plan_id INTEGER PRIMARY KEY AUTOINCREMENT,
            edition INTEGER NOT NULL REFERENCES editions(number),
            round INTEGER NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('active', 'superseded', 'rejected')),
            reason TEXT,
            superseded_by INTEGER REFERENCES breath_plans(plan_id),
            UNIQUE (edition, round)
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS breath_placements (
            plan_id INTEGER NOT NULL REFERENCES breath_plans(plan_id),
            app_id INTEGER NOT NULL REFERENCES breath_applications(app_id),
            column_index INTEGER NOT NULL,
            PRIMARY KEY (plan_id, app_id)
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS breath_pickups (
            pickup_id INTEGER PRIMARY KEY AUTOINCREMENT,
            edition INTEGER NOT NULL REFERENCES editions(number),
            voice TEXT NOT NULL,
            plan_id INTEGER NOT NULL REFERENCES breath_plans(plan_id),
            protected INTEGER NOT NULL CHECK (protected IN (0, 1)),
            active INTEGER NOT NULL CHECK (active IN (0, 1)),
            superseded_by_plan INTEGER REFERENCES breath_plans(plan_id),
            UNIQUE (edition, voice, plan_id)
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS breath_started_bars (
            edition INTEGER NOT NULL REFERENCES editions(number),
            bar TEXT NOT NULL,
            PRIMARY KEY (edition, bar)
        )
    ''')


def insert_application(
    db: sqlite3.Connection, edition: int, voice: str, bar: str, first_beat: int, last_beat: int
) -> int:
    cursor = db.execute(
        'INSERT INTO breath_applications (edition, voice, bar, first_beat, last_beat) '
        'VALUES (?, ?, ?, ?, ?)',
        (edition, voice, bar, first_beat, last_beat),
    )
    return cursor.lastrowid


def list_applications(db: sqlite3.Connection, edition: int) -> tuple[ApplicationRow, ...]:
    rows = db.execute(
        'SELECT app_id, edition, voice, bar, first_beat, last_beat '
        'FROM breath_applications WHERE edition = ? ORDER BY app_id',
        (edition,),
    )
    return tuple(ApplicationRow(*row) for row in rows)


def get_application(db: sqlite3.Connection, app_id: int) -> ApplicationRow | None:
    row = db.execute(
        'SELECT app_id, edition, voice, bar, first_beat, last_beat '
        'FROM breath_applications WHERE app_id = ?',
        (app_id,),
    ).fetchone()
    return ApplicationRow(*row) if row else None


def _next_round(db: sqlite3.Connection, edition: int) -> int:
    row = db.execute(
        'SELECT COALESCE(MAX(round), 0) + 1 FROM breath_plans WHERE edition = ?', (edition,)
    ).fetchone()
    return row[0]


def get_active_plan(db: sqlite3.Connection, edition: int) -> PlanRow | None:
    row = db.execute(
        'SELECT plan_id, edition, round, status, reason, superseded_by '
        'FROM breath_plans WHERE edition = ? AND status = ? ORDER BY round DESC LIMIT 1',
        (edition, PLAN_ACTIVE),
    ).fetchone()
    return PlanRow(*row) if row else None


def get_plan(db: sqlite3.Connection, edition: int, plan_id: int) -> PlanRow | None:
    row = db.execute(
        'SELECT plan_id, edition, round, status, reason, superseded_by '
        'FROM breath_plans WHERE edition = ? AND plan_id = ?',
        (edition, plan_id),
    ).fetchone()
    return PlanRow(*row) if row else None


def list_plans(db: sqlite3.Connection, edition: int) -> tuple[PlanRow, ...]:
    rows = db.execute(
        'SELECT plan_id, edition, round, status, reason, superseded_by '
        'FROM breath_plans WHERE edition = ? ORDER BY round',
        (edition,),
    )
    return tuple(PlanRow(*row) for row in rows)


def insert_plan(
    db: sqlite3.Connection,
    edition: int,
    status: str,
    placements: dict[int, int],
    reason: str | None,
) -> PlanRow:
    round_number = _next_round(db, edition)
    cursor = db.execute(
        'INSERT INTO breath_plans (edition, round, status, reason) VALUES (?, ?, ?, ?)',
        (edition, round_number, status, reason),
    )
    plan_id = cursor.lastrowid
    if placements:
        db.executemany(
            'INSERT INTO breath_placements (plan_id, app_id, column_index) VALUES (?, ?, ?)',
            [(plan_id, app_id, column) for app_id, column in sorted(placements.items())],
        )
    return PlanRow(plan_id, edition, round_number, status, reason, None)


def plan_placements(db: sqlite3.Connection, plan_id: int) -> dict[int, int]:
    rows = db.execute(
        'SELECT app_id, column_index FROM breath_placements WHERE plan_id = ? ORDER BY app_id',
        (plan_id,),
    )
    return {app_id: column for app_id, column in rows}


def supersede_plan(db: sqlite3.Connection, old_plan_id: int, new_plan_id: int) -> None:
    db.execute(
        'UPDATE breath_plans SET status = ?, superseded_by = ? WHERE plan_id = ?',
        (PLAN_SUPERSEDED, new_plan_id, old_plan_id),
    )


def mark_bar_started(db: sqlite3.Connection, edition: int, bar: str) -> None:
    db.execute(
        'INSERT INTO breath_started_bars (edition, bar) VALUES (?, ?) '
        'ON CONFLICT(edition, bar) DO NOTHING',
        (edition, bar),
    )


def started_bars(db: sqlite3.Connection, edition: int) -> frozenset[str]:
    rows = db.execute('SELECT bar FROM breath_started_bars WHERE edition = ?', (edition,))
    return frozenset(row[0] for row in rows)


def active_pickups(db: sqlite3.Connection, edition: int) -> tuple[PickupRow, ...]:
    rows = db.execute(
        'SELECT pickup_id, edition, voice, plan_id, protected, active, superseded_by_plan '
        'FROM breath_pickups WHERE edition = ? AND active = 1 ORDER BY pickup_id',
        (edition,),
    )
    return tuple(PickupRow(*row) for row in rows)


def pickup_for_voice_on_plan(
    db: sqlite3.Connection, edition: int, voice: str, plan_id: int
) -> PickupRow | None:
    row = db.execute(
        'SELECT pickup_id, edition, voice, plan_id, protected, active, superseded_by_plan '
        'FROM breath_pickups WHERE edition = ? AND voice = ? AND plan_id = ?',
        (edition, voice, plan_id),
    ).fetchone()
    return PickupRow(*row) if row else None


def list_pickups(db: sqlite3.Connection, edition: int, voice: str | None = None) -> tuple[PickupRow, ...]:
    if voice is None:
        rows = db.execute(
            'SELECT pickup_id, edition, voice, plan_id, protected, active, superseded_by_plan '
            'FROM breath_pickups WHERE edition = ? ORDER BY pickup_id',
            (edition,),
        )
    else:
        rows = db.execute(
            'SELECT pickup_id, edition, voice, plan_id, protected, active, superseded_by_plan '
            'FROM breath_pickups WHERE edition = ? AND voice = ? ORDER BY pickup_id',
            (edition, voice),
        )
    return tuple(PickupRow(*row) for row in rows)


def record_pickup(
    db: sqlite3.Connection, edition: int, voice: str, plan_id: int, protected: bool
) -> PickupRow:
    """同一声部对同一表版本的领取幂等，仅更新保护意愿。"""
    db.execute(
        'INSERT INTO breath_pickups (edition, voice, plan_id, protected, active) '
        'VALUES (?, ?, ?, ?, 1) '
        'ON CONFLICT(edition, voice, plan_id) DO UPDATE SET protected = excluded.protected',
        (edition, voice, plan_id, 1 if protected else 0),
    )
    row = pickup_for_voice_on_plan(db, edition, voice, plan_id)
    assert row is not None
    return row


def invalidate_pickups_of_plan(
    db: sqlite3.Connection, edition: int, old_plan_id: int, new_plan_id: int
) -> int:
    cursor = db.execute(
        'UPDATE breath_pickups SET active = 0, superseded_by_plan = ? '
        'WHERE edition = ? AND plan_id = ? AND active = 1',
        (new_plan_id, edition, old_plan_id),
    )
    return cursor.rowcount
