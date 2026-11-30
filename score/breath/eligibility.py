"""定稿内的可选拍判定。

换气拍只能落在该声部没有唱词的拍上。判定依据是签存时冻结的定稿快照，
因此之后修改工作谱不会改变定稿里的可选拍。
"""
from dataclasses import dataclass

from score.edition.snapshot import EditionSnapshot


class BreathValidation(ValueError):
    """申请或改窗的输入不合法。"""


@dataclass(frozen=True)
class BeatSpot:
    """定稿范围内的一拍，column 是快照列下标，beat 为从 0 起的拍位。"""

    column: int
    bar: str
    beat: int


def snapshot_columns(snapshot: EditionSnapshot) -> tuple[BeatSpot, ...]:
    return tuple(
        BeatSpot(index, column.bar, column.beat)
        for index, column in enumerate(snapshot.grid.columns)
    )


def voice_row(snapshot: EditionSnapshot, voice: str) -> tuple[tuple[str, ...], ...]:
    for entry, row in zip(snapshot.grid.voices, snapshot.grid.rows, strict=True):
        if entry.id == voice:
            return tuple(cell.words for cell in row)
    raise BreathValidation(f'声部 {voice} 不在定稿中')


def eligible_columns(snapshot: EditionSnapshot, voice: str) -> frozenset[int]:
    """该声部所有没有唱词的拍列。"""
    row = voice_row(snapshot, voice)
    return frozenset(index for index, words in enumerate(row) if not words)


def _find_spot(columns: tuple[BeatSpot, ...], bar: str, beat: int) -> BeatSpot:
    for spot in columns:
        if spot.bar == bar and spot.beat == beat:
            return spot
    raise BreathValidation(f'小节 {bar} 第 {beat + 1} 拍不在定稿范围内')


def resolve_window(snapshot: EditionSnapshot, bar: str, first_beat: int, last_beat: int) -> tuple[int, int]:
    """把含首尾拍窗解析成快照列下标区间，并校验拍号与声部可选拍。

    拍号以网页习惯从 1 显示，但内部统一使用从 0 起的拍位，本函数入参即 0 基拍位。
    """
    if type(first_beat) is not int or type(last_beat) is not int:
        raise BreathValidation('拍窗必须是整数拍位')
    if first_beat < 0 or last_beat < 0 or first_beat > last_beat:
        raise BreathValidation('换气窗的首拍不得晚于尾拍，且都不能为负')
    columns = snapshot_columns(snapshot)
    start = _find_spot(columns, bar, first_beat)
    end = _find_spot(columns, bar, last_beat)
    return start.column, end.column


def window_options(
    snapshot: EditionSnapshot, voice: str, bar: str, first_beat: int, last_beat: int
) -> frozenset[int]:
    """申请拍窗内、该声部真正可以换气的拍列。"""
    start, end = resolve_window(snapshot, bar, first_beat, last_beat)
    allowed = eligible_columns(snapshot, voice)
    return frozenset(column for column in range(start, end + 1) if column in allowed)


def column_spot(snapshot: EditionSnapshot, column: int) -> BeatSpot:
    return snapshot_columns(snapshot)[column]
