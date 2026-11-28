"""rules.py - model of the puzzle game.

Cell values encode (background, object):
    backgrounds: 1=white(W), 2=dark(D), 4=checkered(C)
    objects:      None, B=blue square, F=orange frame, R=robot
    0=(W,B)  1=(W,-)  2=(D,-)  3=(W,F)  4=(C,-)  5=(D,R)  6=(C,R)
    7=(W,R)  8=(D,F)  9=(D,B)   [9 and (C,F)=12, (C,B)=13 are inferred]
    10 = frame pushed onto a blue square (level-complete composite)

A robot standing on a blue tile shows the robot composite of that
tile's background (7/5/6), hiding the blue beneath it; the blue
reappears when the robot leaves.

Mechanics:
    ACTION1/2/3/4 = move the robot up/down/left/right one cell.
    A step is legal iff source and destination backgrounds are
    compatible: W<->D is blocked in both directions, C (checkered)
    bridges W and D, same backgrounds are always OK.
    The orange frame (3/8) is solid. Moving the robot into it pushes
    the frame one cell further in the same direction; legal iff the
    push destination is in-bounds, not a frame, and the robot's own
    step is compatible. The frame re-renders for the destination's
    background (3 on W, 8 on D). Pushing the frame onto a blue
    square completes the level.
    ACTION7 = random direction (not deterministic). RESET = level
    restart (not a board transition).
"""

DECODE = {
    0: ('W', 'B'), 1: ('W', None), 2: ('D', None), 3: ('W', 'F'),
    4: ('C', None), 5: ('D', 'R'), 6: ('C', 'R'), 7: ('W', 'R'),
    8: ('D', 'F'), 9: ('D', 'B'), 10: ('W', 'FB'), 12: ('C', 'F'),
    13: ('C', 'B'),
}
ENC_NONE = {'W': 1, 'D': 2, 'C': 4}
ENC_B = {'W': 0, 'D': 9, 'C': 13}
ENC_F = {'W': 3, 'D': 8, 'C': 12}
ENC_R = {'W': 7, 'D': 5, 'C': 6}
DIRS = {'ACTION1': (-1, 0), 'ACTION2': (1, 0), 'ACTION3': (0, -1), 'ACTION4': (0, 1)}
COMPAT = {('W', 'W'), ('D', 'D'), ('C', 'C'), ('W', 'C'), ('C', 'W'),
          ('D', 'C'), ('C', 'D')}

_state = {'cells': None}


def _norm(board):
    return [list(row) for row in board]


def _encode(cells):
    out = []
    for row in cells:
        out.append([])
        for bg, obj, _hidden in row:
            if obj == 'FB':
                out[-1].append(10)
            elif obj == 'R':
                out[-1].append(ENC_R[bg])
            elif obj == 'F':
                out[-1].append(ENC_F[bg])
            elif obj == 'B':
                out[-1].append(ENC_B[bg])
            else:
                out[-1].append(ENC_NONE[bg])
    return out


def _decode(board):
    return [[[DECODE[v][0], DECODE[v][1], None] for v in row] for row in board]


TARGETS = [(0, 3)]
def _resync(board):
    board = _norm(board)
    prev = _state['cells']
    if prev is not None and _encode(prev) == board:
        return prev
    cells = _decode(board)
    if (prev is not None and len(prev) == len(cells)
            and all(len(pr) == len(cr) for pr, cr in zip(prev, cells))):
        for r in range(len(cells)):
            for c in range(len(cells[r])):
                p = prev[r][c]
                if (cells[r][c][1] == 'R' and p[1] == 'R'
                        and p[2] == 'B' and p[0] == cells[r][c][0]):
                    cells[r][c][2] = 'B'
    for (tr, tc) in TARGETS:
        if tr < len(cells) and tc < len(cells[0]) and cells[tr][tc][1] == 'R':
            cells[tr][tc][2] = 'B'
    return cells


def step(board, action):
    if action not in DIRS:
        return None
    board = _norm(board)
    cells = _resync(board)
    h, w = len(cells), len(cells[0])
    rs = cs = None
    for r in range(h):
        for c in range(w):
            if cells[r][c][1] == 'R':
                rs, cs = r, c
    if rs is None:
        return None
    dr, dc = DIRS[action]
    r2, c2 = rs + dr, cs + dc
    if not (0 <= r2 < h and 0 <= c2 < w):
        return board
    bg1, _o1, hid1 = cells[rs][cs]
    bg2, obj2, _h2 = cells[r2][c2]
    if (bg1, bg2) not in COMPAT:
        return board
    if obj2 == 'F':
        r3, c3 = r2 + dr, c2 + dc
        if not (0 <= r3 < h and 0 <= c3 < w) or cells[r3][c3][1] == 'F':
            return board
        bg3, obj3, _h3 = cells[r3][c3]
        cells[rs][cs] = [bg1, 'B' if hid1 == 'B' else None, None]
        cells[r2][c2] = [bg2, 'R', None]
        cells[r3][c3] = [bg3, 'FB' if obj3 == 'B' else 'F', None]
    else:
        cells[rs][cs] = [bg1, 'B' if hid1 == 'B' else None, None]
        cells[r2][c2] = [bg2, 'R', 'B' if obj2 == 'B' else None]
    _state['cells'] = cells
    return _encode(cells)


def won(board):
    return any(v == 10 for row in _norm(board) for v in row)
