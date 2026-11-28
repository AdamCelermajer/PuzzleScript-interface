"""Boards: printing, differences and the change report.

A board is a list of rows of tile numbers (``board[r][c]``). Nothing here knows any game: objects
are found only by tile number and position.
"""
from __future__ import annotations

from collections import Counter
from typing import Iterable

Board = list[list[int]]


def key(board: Board) -> tuple:
    return tuple(tuple(row) for row in board)


def render(board: Board) -> str:
    """The board with row and column numbers, columns aligned."""
    if not board:
        return "(empty board)"
    width = max(2, max(len(str(value)) for row in board for value in row))
    label = len(str(len(board) - 1))
    head = "c" + " " * (label + 1) + " ".join(f"{c:>{width}}" for c in range(len(board[0])))
    rows = [f"r{r:<{label}} " + " ".join(f"{value:>{width}}" for value in row) for r, row in enumerate(board)]
    return "\n".join([head] + rows)


def changes(before: Board, after: Board) -> list[tuple[int, int, int, int]]:
    """(row, column, before, after) for every cell that differs; boards of the same shape."""
    return [(r, c, b, a) for r, (rb, ra) in enumerate(zip(before, after))
            for c, (b, a) in enumerate(zip(rb, ra)) if b != a]


def same_shape(first: Board, second: Board) -> bool:
    return len(first) == len(second) and all(len(a) == len(b) for a, b in zip(first, second))


def cells(items: Iterable[tuple[int, int]]) -> str:
    return " ".join(f"({r},{c})" for r, c in sorted(items))


def events(before: Board, after: Board, limit: int = 4, cell_limit: int = 8) -> list[str]:
    """What one move changed, as short lines: tiles that moved, then every other changed cell as old->new.

    A tile number moved when it left exactly one cell and arrived in exactly one in the same row or
    column or next to it (or a group of its cells shifted together); at most ``limit`` moves are named.
    Rare tile numbers are tried first, so the floor under a moving piece is not reported as a move of
    its own. Cells no move explains are listed as "(r,c) old->new", so
    nothing is lost when a tile changes number (for example when it stands on something else).
    """
    if not same_shape(before, after):
        return [f"the board changed size ({len(before)}x{len(before[0]) if before else 0} -> "
                f"{len(after)}x{len(after[0]) if after else 0})"]
    diff = changes(before, after)
    if not diff:
        return ["nothing changed"]
    lost: dict[int, set] = {}
    gained: dict[int, set] = {}
    for r, c, b, a in diff:
        lost.setdefault(b, set()).add((r, c))
        gained.setdefault(a, set()).add((r, c))
    total = Counter(value for row in before for value in row) + Counter(value for row in after for value in row)
    claimed: set = set()                     # cells a described move covers (the floor rule uses it)
    described: list[tuple[str, set]] = []    # (line, its cells)
    for tile in sorted(set(lost) | set(gained), key=lambda t: (total[t], t)):
        out, into = lost.get(tile, set()), gained.get(tile, set())
        if (out | into) <= claimed:
            continue
        old_cells, new_cells = positions(before, tile), positions(after, tile)
        if 1 < len(old_cells) == len(new_cells) <= 20 and _shift(old_cells, new_cells):
            dr, dc = _shift(old_cells, new_cells)
            line = f"{len(old_cells)} tiles {tile} moved together by ({dr:+d},{dc:+d}), now at {cells(new_cells)}"
        elif len(out) == len(into) == 1 and _in_line(next(iter(out)), next(iter(into))):
            (r0, c0), (r1, c1) = next(iter(out)), next(iter(into))
            steps = abs(r1 - r0) + abs(c1 - c0)
            line = (f"tile {tile} moved ({r0},{c0})->({r1},{c1})" + (f" ({steps} cells)" if steps > 1 else "")
                    + f"; ({r1},{c1}) was {before[r1][c1]}, ({r0},{c0}) is now {after[r0][c0]}")
        else:
            continue  # a far jump or several cells: shown cell by cell below
        claimed |= out | into
        described.append((line, out | into))
    kept = described[:limit]
    explained = set().union(*(cells_of for _, cells_of in kept)) if kept else set()
    lines = [line for line, _ in kept]
    rest = [(r, c, b, a) for r, c, b, a in diff if (r, c) not in explained]  # nothing is silently dropped
    if rest:
        shown = ", ".join(f"({r},{c}) {b}->{a}" for r, c, b, a in rest[:cell_limit])
        lines.append(("cells changed: " if not lines else "other cells: ") + shown
                     + (f" (+{len(rest) - cell_limit} more)" if len(rest) > cell_limit else ""))
    return lines


def _in_line(first: tuple[int, int], second: tuple[int, int]) -> bool:
    """Two cells that are neighbours, or in one row or one column: a move, not a far jump."""
    (r0, c0), (r1, c1) = first, second
    return r0 == r1 or c0 == c1 or (abs(r1 - r0) <= 1 and abs(c1 - c0) <= 1)


def positions(board: Board, tile: int) -> set:
    return {(r, c) for r, row in enumerate(board) for c, value in enumerate(row) if value == tile}


def _shift(out: set, into: set) -> tuple[int, int] | None:
    """The common offset when ``into`` is ``out`` moved as one block, else None."""
    first_out, first_in = min(out), min(into)
    dr, dc = first_in[0] - first_out[0], first_in[1] - first_out[1]
    return (dr, dc) if {(r + dr, c + dc) for r, c in out} == into else None


def describe_diff(before: Board, predicted: Board, observed: Board, limit: int = 6) -> str:
    """Where a prediction and the observed board differ, cell by cell."""
    if not same_shape(predicted, observed):
        return "predicted board has a different size"
    wrong = changes(predicted, observed)
    parts = [f"({r},{c}) predicted {p}, saw {o}" for r, c, p, o in wrong[:limit]]
    if len(wrong) > limit:
        parts.append(f"+{len(wrong) - limit} more cells")
    return "; ".join(parts)
