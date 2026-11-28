# Game model:
# A picture-grid puzzle. Tiles:
#   1 = white floor, 2 = dark floor, 4 = checkered floor (bridge)
#   0 = blue square ("picture"), walkable, on white background
#   3 = orange frame on white (solid, pushable)   8 = orange frame on dark
#   robot: 7 = on white/blue, 5 = on dark, 6 = on checkered
# Actions: ACTION1=up, ACTION2=down, ACTION3=left, ACTION4=right,
#          ACTION7=unknown (random step), RESET=restore level start.
# Movement: robot may move to a neighbor iff backgrounds are compatible:
#   never directly white<->dark; checkered bridges both sides.
# Pushing: if the target cell holds the frame, the frame is pushed one
#   further cell, but only when the robot's own step is legal, the cell
#   beyond is on-board and free of frame/robot. Frame re-renders per
#   background (3 on white, 8 on dark). Pushing the frame onto the blue
#   square (0) wins the level (cell renders as 9 in the model).

DIRS = {"ACTION1": (-1, 0), "ACTION2": (1, 0), "ACTION3": (0, -1), "ACTION4": (0, 1)}

LEVEL1 = [[0, 1, 2, 2, 2],
          [3, 1, 4, 2, 5],
          [1, 1, 1, 2, 2]]
LEVEL2 = [[1, 1, 1, 1, 7],
          [1, 2, 8, 2, 1],
          [0, 1, 1, 2, 1],
          [1, 4, 2, 2, 1],
          [1, 1, 1, 1, 1]]
LEVEL3 = [[2, 2, 2, 2, 2, 2],
          [2, 1, 1, 2, 1, 2],
          [2, 1, 7, 1, 1, 2],
          [2, 2, 0, 2, 1, 1],
          [4, 2, 8, 2, 1, 1],
          [1, 1, 1, 1, 1, 1]]

_BLUE_MEMO = {}  # (rows, cols) -> set of blue cells seen in that level


def _initial(rows, cols):
    for lv in (LEVEL1, LEVEL2, LEVEL3):
        if len(lv) == rows and len(lv[0]) == cols:
            return [row[:] for row in lv]
    return None


def _bg(v):
    if v in (1, 0, 3, 7):
        return 'W'
    if v in (2, 5, 8):
        return 'D'
    if v in (4, 6):
        return 'C'
    return None


def _robot_on(bg):
    return {'W': 7, 'D': 5, 'C': 6}[bg]


def _frame_on(bg):
    return {'W': 3, 'D': 8, 'C': 3}[bg]


def _floor_of(bg):
    return {'W': 1, 'D': 2, 'C': 4}[bg]


def _ok(a, b):
    return a == b or a == 'C' or b == 'C'


def _parse(board):
    R, C = len(board), len(board[0])
    robot = frame = None
    key = (R, C)
    known = set(_BLUE_MEMO.get(key, ()))
    for r in range(R):
        for c in range(C):
            v = board[r][c]
            if v in (5, 6, 7):
                robot = (r, c)
            elif v in (3, 8):
                frame = (r, c)
            elif v == 0:
                known.add((r, c))
    _BLUE_MEMO[key] = known
    blues = set(known)
    return robot, frame, blues


def step(board, action):
    if action == "RESET":
        return _initial(len(board), len(board[0]))
    if action not in DIRS:
        return None  # ACTION7: direction unknown
    dr, dc = DIRS[action]
    R, C = len(board), len(board[0])
    robot, frame, blues = _parse(board)
    if robot is None:
        return None
    r, c = robot
    nr, nc = r + dr, c + dc
    if not (0 <= nr < R and 0 <= nc < C):
        return [row[:] for row in board]
    t = board[nr][nc]
    if t not in (0, 1, 2, 3, 4, 8):
        return [row[:] for row in board]
    cur, tgt = _bg(board[r][c]), _bg(t)
    if not _ok(cur, tgt):
        return [row[:] for row in board]
    new = [row[:] for row in board]
    vacate = 0 if (r, c) in blues else _floor_of(cur)
    if t in (3, 8):
        fr, fc = nr + dr, nc + dc
        if not (0 <= fr < R and 0 <= fc < C):
            return [row[:] for row in board]
        ft = board[fr][fc]
        if ft in (3, 8, 5, 6, 7):
            return [row[:] for row in board]
        new[fr][fc] = 9 if ft == 0 else _frame_on(_bg(ft))
        new[nr][nc] = _robot_on(tgt)
        new[r][c] = vacate
        return new
    new[nr][nc] = _robot_on(tgt)
    new[r][c] = vacate
    return new


def won(board):
    for row in board:
        if 9 in row:
            return True
    return False
