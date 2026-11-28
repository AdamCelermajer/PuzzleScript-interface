# A correct rules.py for Modality in the model's format, written by hand from the game's source.
# TEST DATA ONLY (council work order item 13): it shows whether the format can express a real game
# and whether the planner reaches the shortest plans. Nothing from it goes into the prompt or the tools.
#
# Tile numbers (visible-cell encoding, as recorded in the 5 Nov run): a number is one picture, so a
# cell's number says its floor, whether a target shows, and what stands on it. The player covers a
# target completely (5 and 7 are the same with or without a target), and a crate on a target is never
# seen (every level has one crate, and the winning board turns into the next level at once): 100 and
# 101 are made-up numbers for it, used only between step() and won().
ACTIONS = ["ACTION1", "ACTION2", "ACTION3", "ACTION4"]
DIRS = {"ACTION1": (-1, 0), "ACTION2": (1, 0), "ACTION3": (0, -1), "ACTION4": (0, 1)}
# number -> (floor, target, thing); target None = not visible (under the player)
CELL = {0: ("white", True, None), 1: ("white", False, None), 2: ("black", False, None), 9: ("black", True, None),
        4: ("grey", False, None), 3: ("white", False, "crate"), 8: ("black", False, "crate"),
        10: ("grey", False, "crate"), 100: ("white", True, "crate"), 101: ("black", True, "crate"),
        7: ("white", None, "player"), 5: ("black", None, "player"), 6: ("grey", False, "player")}
NUMBER = {(floor, target, thing): number for number, (floor, target, thing) in CELL.items() if target is not None}
NUMBER.update({("white", True, "player"): 7, ("black", True, "player"): 5,
               ("white", False, "player"): 7, ("black", False, "player"): 5})


def decode(board):
    """{(r, c): [floor, target, thing]}, or None when a number is unknown."""
    cells = {}
    for r, row in enumerate(board):
        for c, number in enumerate(row):
            if number not in CELL:
                return None
            cells[(r, c)] = list(CELL[number])
    targets = sum(1 for floor, target, thing in cells.values() if target)
    for cell in cells.values():
        if cell[1] is None:  # the player hides a target only when none is visible elsewhere
            cell[1] = targets == 0
    return cells


def encode(board, cells):
    out = copy(board)
    for (r, c), (floor, target, thing) in cells.items():
        out[r][c] = NUMBER[(floor, target, thing)]
    return out


def light(floor):
    return floor in ("white", "grey")


def step(board, action):
    if action not in DIRS:
        return None
    cells = decode(board)
    if cells is None:
        return None
    players = [cell for cell, (floor, target, thing) in cells.items() if thing == "player"]
    if len(players) != 1:
        return None
    (r, c), (dr, dc) = players[0], DIRS[action]
    ahead = (r + dr, c + dc)
    if ahead not in cells:
        return copy(board)
    here_floor, ahead_floor = cells[(r, c)][0], cells[ahead][0]
    if (here_floor, ahead_floor) in (("white", "black"), ("black", "white")):
        return copy(board)  # white and black never touch: the move is cancelled
    if cells[ahead][2] == "crate":
        same_side = (light(here_floor) and light(ahead_floor)) or (here_floor == "black" and ahead_floor == "black")
        beyond = (ahead[0] + dr, ahead[1] + dc)
        if not same_side or beyond not in cells or cells[beyond][2] is not None:
            return copy(board)  # the crate stays, so the player cannot step there
        cells[beyond][2] = "crate"
    cells[ahead][2] = "player"
    cells[(r, c)][2] = None
    return encode(board, cells)


def won(board):
    cells = decode(board)
    if cells is None:
        return False
    crates = [cell for cell in cells.values() if cell[2] == "crate"]
    return bool(crates) and all(target for floor, target, thing in crates)
