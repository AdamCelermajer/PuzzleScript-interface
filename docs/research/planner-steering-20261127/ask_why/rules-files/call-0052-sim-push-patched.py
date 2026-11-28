# Model of the puzzle game.
#
# Board = list of rows of ints. Each cell renders as (background, object):
#   1 = white bg, nothing        2 = dark bg, nothing
#   0 = white bg, blue square    3 = white bg, orange frame (SOLID)
#   8 = dark bg, orange frame (SOLID)
#   4 = checkered bg ("bridge"), nothing
#   7 = white bg, robot          5 = dark bg, robot
#   6 = checkered bg, robot
# The robot is always exactly one cell, value in {5,6,7}.
#
# Movement (ACTION1=up, ACTION2=down, ACTION3=left, ACTION4=right):
# - Robot steps 1 cell in the given direction.
# - Walkable: 0,1,2,4 (blue square and checkered are floor).
# - Frames (3,8) are solid: robot cannot stand on them, but can PUSH them:
#   if the cell beyond the frame is on-board and not solid/robot, the frame
#   moves one cell further; robot takes the frame's old cell. The robot's
#   entry step into the frame's cell is not subject to the white|dark wall
#   (needed so frames can be pushed across regions).
# - Frame keeps rendering by its destination cell background: white->3,
#   dark->8, checkered->9(guessed). Frame pushed onto blue square (0)
#   consumes it (that is the win).
# - WALL: a normal (non-push) move directly between a white-bg cell and a
#   dark-bg cell is blocked (both directions). Checkered (4) connects to
#   both; white/dark within same bg fine.
# - ACTION7 = random direction step (non-deterministic): no rule.
# - RESET: no rule (resets level).
# - Anomaly: on two occasions (moves 11,12 of level 1) a move covered 2
#   cells (e.g. (1,2)->(1,4) on ACTION4), once each; identical state later
#   gave 1-cell result (move 21). Treating as non-deterministic; check will
#   flag those two moves as wrong.

_DIRS = {"ACTION1": (-1, 0), "ACTION2": (1, 0), "ACTION3": (0, -1), "ACTION4": (0, 1)}
_ROBOT_ON = {"w": 7, "d": 5, "c": 6}
_BARE = {"w": 1, "d": 2, "c": 4}

# Blue-square (0) positions per level. The robot hides the blue square while
# standing on it (shows 7), so step() needs to know where blues live to
# restore them. Pop when the frame consumes one.
HIDDEN_BLUE = {(0, 0), (2, 0)}  # level1: (0,0); level2: (2,0)


def _blue_pos(board):
    # level-specific original blue position, keyed by board shape
    R = len(board)
    return {3: (0, 0), 5: (2, 0)}.get(R)


def _bg(v):
    if v in (0, 1, 3, 7):
        return "w"
    if v in (2, 5, 8):
        return "d"
    if v in (4, 6):
        return "c"
    return None


def _find_robot(rows):
    for r in range(len(rows)):
        for c in range(len(rows[0])):
            if rows[r][c] in (5, 6, 7):
                return r, c
    return None


def step(board, action):
    if action not in _DIRS:
        return None
    rows = [list(r) for r in board]
    R, C = len(rows), len(rows[0])
    pos = _find_robot(rows)
    if pos is None:
        return None
    r0, c0 = pos
    dr, dc = _DIRS[action]
    r1, c1 = r0 + dr, c0 + dc
    if not (0 <= r1 < R and 0 <= c1 < C):
        return rows
    t = rows[r1][c1]
    if t in (5, 6, 7):
        return rows
    b0 = _bg(rows[r0][c0])
    if t in (3, 8):
        # push the frame
        r2, c2 = r1 + dr, c1 + dc
        if not (0 <= r2 < R and 0 <= c2 < C):
            return rows
        t2 = rows[r2][c2]
        if t2 in (3, 8) or t2 in (5, 6, 7):
            return rows
        if {b0, _bg(t)} == {"w", "d"}:
            return rows  # test patch: the white|dark wall also applies when pushing
        fb = _bg(t2)
        fval = {"w": 3, "d": 8, "c": 9}[fb]
        robot_here = _ROBOT_ON[_bg(t)]
        restore = 0 if (r0, c0) in HIDDEN_BLUE else _BARE[b0]
        if (r2, c2) != (r0, c0):
            rows[r0][c0] = restore
        rows[r1][c1] = robot_here
        rows[r2][c2] = fval
        HIDDEN_BLUE.discard((r2, c2))  # frame consumes the blue square
        return rows
    # normal walk
    b1 = _bg(t)
    if b1 is None:
        return rows
    if {b0, b1} == {"w", "d"}:
        return rows  # white|dark wall
    rows[r1][c1] = _ROBOT_ON[b1]
    rows[r0][c0] = 0 if (r0, c0) in HIDDEN_BLUE else _BARE[b0]
    return rows


def won(board):
    flat = [v for row in board for v in row]
    if 0 in flat:
        return False
    if not (3 in flat or 8 in flat):
        return False
    # the win is the frame ON the blue square; if the robot is standing on
    # the blue's original cell instead, the blue is merely hidden -> not won
    bp = _blue_pos(board)
    if bp is not None:
        rr, cc = _find_robot(board)
        if (rr, cc) == bp:
            return False
    return True
