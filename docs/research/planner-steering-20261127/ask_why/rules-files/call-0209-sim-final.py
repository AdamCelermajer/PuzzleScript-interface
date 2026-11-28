# Model learned by playing:
#
# Cell state = (bg, obj, blue)
#   bg   in {'W' white floor, 'D' dark floor, 'C' checkered floor}
#   obj  in {None, 'frame', 'robot'}
#   blue = True when a blue square sits on this cell.  Blue squares never move;
#          they are hidden while the robot stands on them (the game still shows
#          7/5/6 there) and are consumed when the frame is pushed onto them.
#          Since they are invisible under the robot, we remember every blue
#          position that has ever been visible (keyed by board size).
#
# Observation encoding:
#   (W,None,False)=1  (D,None,False)=2  (C,None,False)=4
#   (W,None,True)=0   (D,None,True)=9
#   (W,frame,False)=3 (D,frame,False)=8 (C,frame,False)=20  # 20 placeholder, unobserved
#   (W,robot,*)=7     (D,robot,*)=5     (C,robot,*)=6
#   (*,frame,True)=21 # frame pushed onto the blue square = level completed
#
# Movement rules (learned):
#   ACTION1/2/3/4 = robot moves up/down/left/right.
#   A move is legal iff the target is on the board and the edge crossed is not a
#   direct white<->dark boundary.  Checkered cells bridge anything.
#   Blue squares are walkable.  The frame is solid and pushable: moving into its
#   cell pushes it one cell further in the same direction, legal iff the robot's
#   own step is legal, the cell beyond the frame is on the board and not
#   occupied by the robot or another frame.  Pushing the frame onto the blue
#   square completes the level (observed for levels 1-3).
#   ACTION7 takes a random step in reality (observed L,R,U,D,L(blocked),R,D...);
#   modeled as a no-op so plan never depends on it.
#   RESET restores the level's initial board (level specific -> unknown here).

# remembered blue positions per board size (blues never move)
_KNOWN_BLUE = {}

ENCODE = {
    ('W', None, False): 1,
    ('D', None, False): 2,
    ('C', None, False): 4,
    ('W', None, True): 0,
    ('D', None, True): 9,
    ('W', 'frame', False): 3,
    ('D', 'frame', False): 8,
    ('C', 'frame', False): 20,
    ('W', 'robot', False): 7,
    ('D', 'robot', False): 5,
    ('C', 'robot', False): 6,
    ('W', 'robot', True): 7,
    ('D', 'robot', True): 5,
    ('C', 'robot', True): 6,
    ('W', 'frame', True): 21,
    ('D', 'frame', True): 21,
    ('C', 'frame', True): 21,
}

DECODE = {
    1: ('W', None, False),
    2: ('D', None, False),
    4: ('C', None, False),
    0: ('W', None, True),
    9: ('D', None, True),
    3: ('W', 'frame', False),
    8: ('D', 'frame', False),
    20: ('C', 'frame', False),
    7: ('W', 'robot', False),
    5: ('D', 'robot', False),
    6: ('C', 'robot', False),
    21: ('D', 'frame', True),
}

DIRS = {
    'ACTION1': (-1, 0),
    'ACTION2': (1, 0),
    'ACTION3': (0, -1),
    'ACTION4': (0, 1),
}


def _crossable(bg1, bg2):
    if bg1 == 'C' or bg2 == 'C':
        return True
    return not ((bg1 == 'W') != (bg2 == 'W'))


def _decode_board(board):
    R = len(board)
    N = len(board[0])
    key = (R, N)
    known = _KNOWN_BLUE.setdefault(key, set())
    for r in range(R):
        for c in range(N):
            v = board[r][c]
            if v in (0, 9):
                known.add((r, c))
    cells = []
    for r in range(R):
        row = []
        for c in range(N):
            bg, obj, blue = DECODE[board[r][c]]
            if obj == 'robot' and (r, c) in known:
                blue = True
            row.append((bg, obj, blue))
        cells.append(row)
    return cells


def step(board, action):
    if action is None or action == 'RESET':
        return None
    if action == 'ACTION7':
        # random step in reality; treat as no-op
        return [row[:] for row in board]
    d = DIRS.get(action)
    if d is None:
        return None
    cells = _decode_board(board)
    R = len(cells)
    N = len(cells[0])
    rs = cs = None
    for r in range(R):
        for c in range(N):
            if cells[r][c][1] == 'robot':
                rs, cs = r, c
    if rs is None:
        return None
    nr, nc = rs + d[0], cs + d[1]
    if not (0 <= nr < R and 0 <= nc < N):
        return [row[:] for row in board]
    bg1, _, blue1 = cells[rs][cs]
    bg2, obj2, blue2 = cells[nr][nc]
    if not _crossable(bg1, bg2):
        return [row[:] for row in board]
    if obj2 == 'frame':
        pr, pc = nr + d[0], nc + d[1]
        if not (0 <= pr < R and 0 <= pc < N):
            return [row[:] for row in board]
        pb, pobj, pblue = cells[pr][pc]
        if pobj in ('frame', 'robot'):
            return [row[:] for row in board]
        key = (R, N)
        if pblue:
            _KNOWN_BLUE[key].discard((pr, pc))
        cells[rs][cs] = (bg1, None, blue1)
        cells[nr][nc] = (bg2, 'robot', blue2)
        cells[pr][pc] = (pb, 'frame', pblue)
    else:
        cells[rs][cs] = (bg1, None, blue1)
        cells[nr][nc] = (bg2, 'robot', blue2)
    return [[ENCODE[cell] for cell in row] for row in cells]


def won(board):
    # completed when the frame has been pushed onto the blue square
    for row in board:
        for v in row:
            if v == 21:
                return True
    return False
