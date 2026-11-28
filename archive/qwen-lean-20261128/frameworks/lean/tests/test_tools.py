"""The lean tools on small synthetic boards: change report, rule checker, planner, move log, reply parsing.

The rule files below play the part of the model's rules for a made-up pushing game (0 floor, 1 wall,
2 player, 3 box, 4 target). They are test data, not harness code.
"""
from __future__ import annotations

from frameworks.lean import board as boards
from frameworks.lean import movelog, prompt, rules
from frameworks.lean.reply import parse

PUSH_RULES = '''
DIRS = {"ACTION1": (-1, 0), "ACTION2": (1, 0), "ACTION3": (0, -1), "ACTION4": (0, 1)}
ACTIONS = list(DIRS)
TARGETS = [(1, 4)]

def step(board, action):
    if action not in DIRS:
        return None
    b = copy(board)
    (r, c), = find(b, 2)
    dr, dc = DIRS[action]
    r1, c1 = r + dr, c + dc
    if not inside(b, r1, c1) or b[r1][c1] == 1:
        return b
    if b[r1][c1] == 3:
        r2, c2 = r1 + dr, c1 + dc
        if not inside(b, r2, c2) or b[r2][c2] in (1, 3):
            return b
        b[r2][c2] = 3
    b[r1][c1] = 2
    b[r][c] = 4 if (r, c) in TARGETS else 0
    return b

def won(board):
    return all(board[r][c] == 3 for r, c in TARGETS)
'''

START = [[1, 1, 1, 1, 1, 1],
         [1, 2, 0, 3, 4, 1],
         [1, 0, 0, 0, 0, 1],
         [1, 1, 1, 1, 1, 1]]


def run_moves(code, start, actions):
    """Moves as the harness records them, with the true game played by ``code``."""
    moves, board = [], start
    for i, action in enumerate(actions, 1):
        after = rules.predict(code, board, [action])["boards"][0]
        moves.append(movelog.Move(i, action, board, after, 0, False, boards.events(board, after)))
        board = after
    return moves, board


def test_events_moved_vanished_nothing():
    before = [[0, 2, 0], [0, 0, 0]]
    after = [[0, 0, 2], [0, 0, 0]]
    assert boards.events(before, after) == ["tile 2 moved (0,1)->(0,2); (0,2) was 0, (0,1) is now 0"]
    assert boards.events(before, before) == ["nothing changed"]
    gone = [[0, 0, 0], [0, 0, 0]]
    assert boards.events(before, gone) == ["cells changed: (0,1) 2->0"]
    # a piece that changes number as it moves onto another kind of floor: nothing is lost
    step = [[1, 1, 1], [1, 6, 4]]
    onto = [[1, 7, 1], [1, 4, 4]]
    assert boards.events(step, onto) == ["cells changed: (0,1) 1->7, (1,1) 6->4"]
    slide = [[2, 0, 0, 0, 0]]
    assert boards.events(slide, [[0, 0, 0, 0, 2]]) == ["tile 2 moved (0,0)->(0,4) (4 cells); (0,4) was 0, (0,0) is now 0"]


def test_events_floor_left_out_and_block_shift():
    before = [[5, 5, 5, 5], [5, 7, 7, 5], [5, 5, 5, 5]]
    after = [[5, 5, 5, 5], [5, 5, 7, 7], [5, 5, 5, 5]]
    # the floor (5) only fills in where the piece was: not described
    assert boards.events(before, after) == ["2 tiles 7 moved together by (+0,+1), now at (1,2) (1,3)"]
    block_before = [[0, 0, 0, 0], [8, 8, 0, 0]]
    block_after = [[0, 0, 0, 0], [0, 0, 8, 8]]
    assert boards.events(block_before, block_after) == ["2 tiles 8 moved together by (+0,+2), now at (1,2) (1,3)"]
    # two pieces with the same number, only one moves
    assert boards.events([[9, 0, 0, 9, 0, 0]], [[0, 9, 0, 9, 0, 0]]) == ["tile 9 moved (0,0)->(0,1); (0,1) was 0, (0,0) is now 0"]


def test_render_has_coordinates():
    text = boards.render([[0, 12], [3, 4]])
    assert text.splitlines()[0].split() == ["c", "0", "1"]
    assert text.splitlines()[2].split() == ["r1", "3", "4"]


def test_checker_fits_true_rules_and_flags_wrong_rule():
    moves, _ = run_moves(PUSH_RULES, START, ["ACTION4", "ACTION4", "ACTION2", "ACTION3"])
    jobs = [move.as_job() for move in moves]
    good = rules.check(PUSH_RULES, jobs)
    assert good["ok"] and good["checked"] == 4 and good["fit"] == 4 and good["mismatch_count"] == 0
    # A wrong rule: boxes cannot be pushed.
    wrong = PUSH_RULES.replace("        b[r2][c2] = 3\n", "        return b\n")
    bad = rules.check(wrong, jobs)
    assert bad["ok"] and bad["mismatch_count"] == 1 and bad["mismatch_moves"] == [2]


def test_checker_tests_won_against_level_ends():
    moves, _ = run_moves(PUSH_RULES, START, ["ACTION4"])
    jobs = [move.as_job() for move in moves]
    jobs[0]["level_up"] = True  # pretend that move ended the level: won() should accept the predicted board
    result = rules.check(PUSH_RULES, jobs)
    assert result["won_false_at_win"] == [1]
    always = PUSH_RULES.replace("    return all(board[r][c] == 3 for r, c in TARGETS)", "    return True")
    moves, _ = run_moves(PUSH_RULES, START, ["ACTION2", "ACTION1"])
    assert rules.check(always, [m.as_job() for m in moves])["won_true_no_win_count"] == 2


def test_checker_reports_errors_and_unmodelled():
    broken = "def step(board, action):\n    return board[99]\n"
    moves, _ = run_moves(PUSH_RULES, START, ["ACTION4"])
    result = rules.check(broken, [m.as_job() for m in moves])
    assert result["error_count"] == 1 and "IndexError" in result["errors"][0]["error"]
    assert "line 2: return board[99])" in result["errors"][0]["error"]
    unknown = "def step(board, action):\n    return None\n"
    assert rules.check(unknown, [m.as_job() for m in moves])["unmodelled"] == 1
    assert not rules.check("def step(:\n", [])["ok"]


def test_planner_finds_plan_and_reports_no_plan():
    found = rules.plan(PUSH_RULES, START, ["ACTION1", "ACTION2", "ACTION3", "ACTION4", "ACTION5"], 10_000, 10)
    assert found["ok"] and found["found"] and found["plan"] == ["ACTION4", "ACTION4"]
    assert found["boards"][-1][1][4] == 3
    stuck = PUSH_RULES.replace("        b[r2][c2] = 3\n", "        return b\n")
    none = rules.plan(stuck, START, ["ACTION1", "ACTION2", "ACTION3", "ACTION4"], 10_000, 10)
    assert none["ok"] and not none["found"] and none["exhausted"] and none["explored"] == 7
    idle = rules.plan("def step(b, a):\n    return b\n", START, ["ACTION1"], 100, 5)  # no won(): idle, not an error
    assert idle["ok"] and idle["no_goal"]


def test_planner_limits_and_hang():
    counter = '''
def step(board, action):
    b = copy(board)
    b[0][0] += 1
    return b

def won(board):
    return False
'''
    limited = rules.plan(counter, [[0]], ["ACTION1"], 50, 10)
    assert not limited["found"] and not limited["exhausted"] and "50 boards" in limited["limit"]
    hang = "def step(board, action):\n    while True:\n        pass\n\ndef won(board):\n    return False\n"
    result = rules.run(hang, "plan", 1, board=[[0]], actions=["ACTION1"], max_states=10)
    assert result["ok"] is False or result.get("found") is False


def test_rule_file_print_does_not_break_the_worker():
    noisy = PUSH_RULES + "\nprint('hello from the rules')\n"
    assert rules.predict(noisy, START, ["ACTION4"])["ok"]


def test_view_ignores_tiles():
    flicker = PUSH_RULES + "\ndef view(board):\n    return [[0 if v == 9 else v for v in row] for row in board]\n"
    moves, _ = run_moves(PUSH_RULES, START, ["ACTION2"])
    moves[0].after[2][4] = 9  # an animated tile the rules do not model
    assert rules.check(PUSH_RULES, [m.as_job() for m in moves])["mismatch_count"] == 1
    assert rules.check(flicker, [m.as_job() for m in moves])["mismatch_count"] == 0


def test_move_log_query_untried_and_conflicts():
    moves, board = run_moves(PUSH_RULES, START, ["ACTION4", "ACTION1", "ACTION3"])
    assert movelog.query(moves, "move 2")[1].startswith("#2 ACTION1: nothing changed")
    assert len(movelog.query(moves, "moves 1-3")) == 4
    assert "action ACTION3" in movelog.query(moves, "action ACTION3")[0]
    assert movelog.query(moves, "tile 2")[0].startswith("query 'tile 2': 2 moves")
    assert "not understood" in movelog.query(moves, "what happened")[0]
    changed = movelog.Move(9, "ACTION2", [[6, 1]], [[4, 7]], 0, False, boards.events([[6, 1]], [[4, 7]]))
    assert movelog.query([changed], "tile 7")[1].startswith("#9 ACTION2: cells changed: (0,0) 6->4, (0,1) 1->7")
    assert movelog.query([changed], "tile 6")[0].startswith("query 'tile 6': 1 moves")
    lines = movelog.untried(moves, 0, board, ["ACTION1", "ACTION2", "ACTION3", "ACTION4", "ACTION5", "RESET"])
    assert lines[0] == "never pressed on this level: ACTION2 ACTION5"
    twin = movelog.Move(4, "ACTION4", moves[0].before, START, 0, False)
    assert movelog.conflicts(moves + [twin]) == ["moves 1 and 4: the same board and ACTION4, different results"]


def test_parse_reply_blocks():
    reply = parse("I think so.\n<rules>\n```python\ndef step(b, a):\n    return b\n```\n</rules>\n"
                  "<notes>goal: box on target</notes>\n<act>ACTION4*3 ACTION1, PLAN</act>")
    assert reply.rules == "def step(b, a):\n    return b"
    assert reply.notes == "goal: box on target"
    assert reply.moves == ["ACTION4", "ACTION4", "ACTION4", "ACTION1", "PLAN"]
    assert parse("no blocks here").empty
    cut = parse("<act>ACTION2 ACTION2")
    assert cut.moves == ["ACTION2", "ACTION2"]
    assert parse("<rules>def step(b, a):").rules is None  # never install half a file
    assert parse("<act>ACTION1 jump</act>").unknown_moves == ["jump"]


def test_system_prompt_follows_switches():
    for rules_mode, checker_text in (("required", "replays your rule file"), ("optional", "replays it on every recorded move")):
        full = prompt.system_prompt(prompt.Tools(rules=rules_mode))
        assert "planner" in full and "<query>" in full and checker_text in full
        bare = prompt.system_prompt(prompt.Tools(rules=rules_mode, planner=False, checker=False, movelog=False,
                                                 untried=False, changes=False, player=False))
        assert "planner" not in bare and "<query>" not in bare and checker_text not in bare
        for word in ("box", "crate", "wall", "ice", "push"):
            assert word not in full.lower(), word


def test_optional_rules_prompt_asks_for_no_rule_file():
    text = prompt.system_prompt(prompt.Tools())  # the default
    assert prompt.Tools().rules == "optional" and "Rule file (optional)" in text
    assert "Your notes and the harness's reports are your memory" in text
    for pushing in ("Write step()", "Write rules.py once", "Add won() when", "Do not search for moves in your head",
                    "Try the actions first"):
        assert pushing not in text, pushing
    assert "A move is cheap" in text and "<notes>" in text.split("<rules>")[0]  # notes come before the rule file


def test_keep_thinking_changes_the_memory_line():
    assert "Your thinking is not kept between messages." in prompt.system_prompt(prompt.Tools())
    assert "Only the thinking of your last 2 replies is kept." in prompt.system_prompt(prompt.Tools(keep_thinking=2))


def test_change_report_drops_no_cell_and_names_no_far_jump():
    before = [[1, 0, 2, 0, 3, 0], [4, 0, 5, 0, 6, 0], [0, 0, 0, 0, 0, 0]]
    after = [[0, 1, 0, 2, 0, 3], [0, 4, 0, 5, 0, 6], [0, 0, 0, 0, 0, 0]]
    text = " ".join(boards.events(before, after))
    changed = boards.changes(before, after)
    assert len(changed) == 12
    for r, c, _, _ in changed:
        assert f"({r},{c})" in text, (r, c)
    far = boards.events([[8, 0, 0, 0, 0], [0, 0, 0, 0, 9]], [[9, 0, 0, 0, 0], [0, 0, 0, 0, 8]])
    assert far == ["cells changed: (0,0) 8->9, (1,4) 9->8"]


def test_rule_file_gets_no_key_and_no_files_processes_or_network(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret-test-key")
    env = rules.worker_env()
    assert "OPENROUTER_API_KEY" not in env and "secret-test-key" not in env.values()
    reads_env = "import os\nKEY = os.environ.get('OPENROUTER_API_KEY')\ndef step(board, action):\n    return None\n"
    refused = rules.run(reads_env, "predict", 5, board=[[0]], actions=[])
    assert not refused["ok"] and "import os (line 1)" in refused["error"]
    for code, word in (("import socket", "import socket"), ("from urllib import request", "import urllib"),
                       ("x = open('f')", "open()"), ("m = __import__('os')", "__import__()")):
        result = rules.run(code + "\ndef step(board, action):\n    return None\n", "predict", 5, board=[[0]], actions=[])
        assert not result["ok"] and word in result["error"], code
    allowed = "import itertools, math, re\ndef step(board, action):\n    return None\n"
    assert rules.run(allowed, "predict", 5, board=[[0]], actions=["ACTION1"])["ok"]


def test_rule_file_imports_are_recorded(tmp_path):
    from frameworks.lean.reply import parse
    from frameworks.lean.tests.test_recorded import replay
    player = replay("modality-0001-first60.jsonl", tmp_path)
    player.apply(parse("<rules>import math\nfrom itertools import product\ndef step(board, action):\n    return None\n</rules>"))
    assert player.imports == ["itertools", "math"]
