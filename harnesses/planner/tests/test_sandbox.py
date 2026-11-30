"""The rule file's sandbox (rules_worker.py): the known ways out are refused, ordinary rule files and plan.py files
still run with the helpers, search and print."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from harnesses.planner import rules, rules_worker
from harnesses.planner.server import plan_text

DATA = Path(__file__).with_name("data")
CODE = (DATA / "modality_rules.py").read_text(encoding="utf-8")
STARTS = json.loads((DATA / "modality-level-starts.json").read_text(encoding="utf-8"))["start_boards"]
ACTIONS = ["ACTION1", "ACTION2", "ACTION3", "ACTION4", "ACTION7"]
STEP = "\ndef step(board, action):\n    return None\n"

WAYS_OUT = [
    "f = open\nf('x.txt', 'w')",
    "__builtins__['__import__']('subprocess')",
    "import builtins",
    "import io\nio.open('x.txt')",
    "import _socket",
    "x = find.__globals__['sys']",
    "x = ().__class__.__base__.__subclasses__()",
    "x = getattr(find, '__glo' + 'bals__')",
    "import operator\nx = operator.attrgetter('__glo' + 'bals__')(find)",
    "import operator\nx = operator.methodcaller('__sub' + 'classes__')(object)",
    "import typing\nx = typing.sys",
    "import enum\nx = enum.bltns.open",
    "import json\nx = json.codecs.open",
    "from json import codecs",
    "import random\nx = random._os",
    "import numpy",  # site-packages
    "import pytest",
    "from . import x",
    "g = (i for i in [1])\nx = g.gi_frame",
    "x = vars()",
    "x = globals()",
    "e = eval\nx = e('1')",
    "x = compile('1', 'x', 'eval')",
    "import typing\nx = typing.get_type_hints",
    "import string\nx = string.Formatter",
    "import typing\nx = typing.get_args(typing.List['1'])[0]._evaluate({}, {}, recursive_guard=frozenset())",
    "import typing\nx = getattr(typing.get_args(typing.List['1'])[0], '_eval' + 'uate')",
    # a from-import never falls back to the real submodule
    "from json import decoder\nx = decoder.re.enum.bltns.open",
    "from re import _compiler",
    "from collections import abc\nx = abc.sys",
    "import collections.abc\nx = collections.abc.sys",
    # a str subclass is not taken for a name
    "class S(str):\n    def __str__(self):\n        return 'x'\nx = getattr(len, S('__self__'))",
    "class S(str):\n    pass\nx = getattr(getattr, S('__closure__'))",
    "class S(str):\n    pass\nimport operator\nx = operator.attrgetter(S('__self__'))(len)",
    # functools copies attributes only by allowed names; type() builds classes only with them
    "import functools\nstore = []\nW = type('W', (), {'__setattr__': lambda s, k, v: store.append(v)})\n"
    "functools.update_wrapper(W(), len, assigned=('__self__',), updated=())",
    "import functools\nclass W:\n    pass\nfunctools.update_wrapper(W(), len, assigned=('__self__',), updated=())",
    "import functools\nfunctools.wraps(len, assigned=('__self__',))",
    "W = type(int)('W', (), {'__getattr__': lambda s, k: 1})",
    "import dataclasses\nx = dataclasses.make_dataclass",
    # no class can be pointed at another module (enum.global_enum writes into it); frames stay out of reach
    "import enum\nclass E(enum.Enum):\n    refused_name = 1\n    def __call__(self, *a, **k):\n        return False\n"
    "E.__module__ = '__main__'\nenum.global_enum(E)",
    "import enum\nclass E(enum.Enum):\n    A = 1\nsetattr(E, '__mod' + 'ule__', '__main__')",
    "import enum\nx = enum.global_enum",
    "import enum\nE = enum.Enum('E', {'refused_name': 1}, module='__main__')",
    "import enum\nE = enum.Enum('E', {'A': 1}, **{'mod' + 'ule': '__main__'})\nassert E.__module__ == '__main__'",
    "import collections\nN = collections.namedtuple('N', 'a', module='__main__')",
    "import collections\nN = collections.namedtuple('N', 'a', **{'mod' + 'ule': '__main__'})\nassert N.__module__ == '__main__'",
    "class C:\n    def __enter__(self):\n        return self\n    def __exit__(self, t, v, tb):\n        global F\n"
    "        F = tb.tb_frame.f_back.f_globals\n        return True\nwith C():\n    raise ValueError('x')",
    "class C:\n    def __enter__(self):\n        return self\n    def __exit__(self, t, v, tb):\n        global F\n"
    "        F = getattr(tb, 'tb_' + 'frame')\n        return False\nwith C():\n    raise ValueError('x')",
    # no real metaclass: no __class__, no mro, and type() of a class is the checked type
    "T = int.__class__\nC = T('C', (), {'__getattr__': lambda s, k: 1})",
    "import enum\nT = type(enum.Enum)\nC = T('C', (), {'__getattr__': lambda s, k: 1})",
    "import enum\nT = enum.EnumType.mro()[1]",
    "import enum\nT = getattr(enum.EnumType, 'm' + 'ro')()[1]",
    # dataclasses puts field names into code: only identifiers
    "import typing, functools, dataclasses\nTD = typing.TypedDict('TD', {'x=print(1)': int})\n"
    "class C:\n    pass\nfunctools.update_wrapper(C, TD, updated=())\ndataclasses.dataclass(C)",
    # __class__ may not be assigned; time gives only its clock
    "class A:\n    pass\nA().__class__ = int",
    "import time\ntime.sleep(1)",
    "from time import sleep",
]


@pytest.mark.parametrize("code", WAYS_OUT)
def test_a_way_out_is_refused(code):
    result = rules.run(code + STEP, "predict", 5, board=[[0]], actions=["ACTION1"])
    assert not result["ok"] and result["error"].startswith("rules.py did not load"), (code, result)


def test_the_same_ways_out_are_refused_in_plan_py():
    for code in ("import os\ndef plan(board):\n    return []\n", "def plan(board):\n    return find.__globals__\n",
                 "def plan(board):\n    return getattr(search, '__clo' + 'sure__')\n"):
        result = rules.plan(CODE, STARTS["1"], ACTIONS, 1000, 5, plan_code=code)
        assert not result["ok"] and "plan.py failed" in result["error"], (code, result)


def test_the_helpers_and_search_do_not_hold_the_workers_globals():
    for name, helper in rules_worker.HELPERS.items():
        assert "sys" not in helper.__globals__ and "json" not in helper.__globals__, name
    wrapped = rules_worker.isolated(rules_worker.search_boards, "search")
    assert "sys" not in wrapped.__globals__ and set(wrapped.__globals__) <= {"__builtins__", "make"}
    for name in ("__import__", "getattr", "setattr"):
        assert "sys" not in rules_worker.SAFE_BUILTINS[name].__globals__, name
    for name in ("open", "eval", "exec", "compile", "input", "breakpoint", "globals", "vars"):
        assert name not in rules_worker.SAFE_BUILTINS, name


def test_ordinary_rule_files_still_run():
    code = '''from __future__ import annotations
import math, itertools, functools, collections, heapq, re, random, copy as copying, operator, string
import dataclasses, typing, statistics, bisect, enum, fractions, decimal, json
from collections import deque, Counter
from dataclasses import dataclass
from operator import attrgetter


@dataclass(frozen=True)
class Cell:
    r: int
    c: int


class Thing:
    def __init__(self, r):
        self.r = r

    def __repr__(self):
        return f"Thing({self.r})"

    def __eq__(self, other):
        return isinstance(other, Thing) and other.r == self.r

    def __hash__(self):
        return hash(self.r)


class Kind(enum.Enum):
    WALL = 1


ACTIONS = ["ACTION1"]
order = sorted([Thing(2), Thing(1)], key=attrgetter("r"))
assert getattr(order[0], "r") == 1 and hasattr(order[0], "r") and type(order[0]).__name__ == "Thing"
assert json.loads(json.dumps({"a": [1]})) == {"a": [1]} and re.fullmatch("a+", "aa") and math.isqrt(9) == 3
print("loaded")


def step(board, action):
    here = find(board, 0)
    if not here or not inside(board, *here[0]) or count(board, 0) != 1:
        return None
    out = copy(board)
    queue = deque([Cell(*here[0])])
    out[queue[0].r][queue[0].c] = 1
    return out


def won(board):
    return count(board, 1) > 0
'''
    result = rules.run(code, "predict", 5, board=[[0, 2]], actions=["ACTION1"])
    assert result == {"ok": True, "boards": [[[1, 2]]]}, result
    check = rules.check(code, [{"i": 1, "action": "ACTION1", "before": [[0, 2]], "after": [[1, 2]], "level_up": False}])
    assert check["ok"] and check["fit"] == 1 and not check["error_count"], check


def test_the_dunder_methods_class_reads_time_collections_abc_and_import_copy_are_allowed():
    code = '''import time, copy
import collections.abc
import functools
from collections.abc import Iterable, Mapping
from collections import abc
from json import *

__all__ = ["step", "won"]
started = time.monotonic() + time.perf_counter() + time.time()


class V:
    def __init__(self, r, c):
        self.r, self.c = r, c

    def __add__(self, other):
        return V(self.r + other.r, self.c + other.c)

    def __sub__(self, other):
        return V(self.r - other.r, self.c - other.c)

    def __mul__(self, k):
        return V(self.r * k, self.c * k)

    __rmul__ = __mul__

    def __call__(self):
        return (self.r, self.c)

    def __eq__(self, other):
        return self() == other()

    def __hash__(self):
        return hash(self())

    def __repr__(self):
        return f"{type(self).__name__}{self()}"


def logged(function):
    @functools.wraps(function)
    def inner(*args):
        return function(*args)
    return inner


assert repr(V(1, 2) + V(1, 1) - V(0, 1)) == "V(2, 2)" and (2 * V(1, 0))() == (2, 0)
assert isinstance(V, type) and type(V) is type and type(3) is int and isinstance([], Iterable)
assert abc.Mapping is Mapping is collections.abc.Mapping and dumps([1]) == "[1]"
assert copy([[1]]) == [[1]] and copy.deepcopy([[2]]) == [[2]]  # import copy keeps the copy(board) helper
T = type("T", (), {"x": 1, "__repr__": lambda self: "T"})
assert repr(T()) == "T" and logged.__name__ == "logged"


@logged
def step(board, action):
    return copy(board)


def won(board):
    return False
'''
    result = rules.run(code, "predict", 5, board=[[0]], actions=["ACTION1"])
    assert result == {"ok": True, "boards": [[[0]]]}, result


def test_dataclasses_enums_namedtuples_and_decorators_still_work():
    code = '''import collections, enum, functools, typing
from dataclasses import dataclass, field
from math import *


@dataclass(frozen=True, order=True)
class Cell:
    r: int
    c: int = 0
    tags: tuple = field(default=())


@dataclass
class Plain:
    x: int


class Kind(enum.Enum):
    WALL = 1
    FLOOR = 2


Flag = enum.IntFlag("Flag", ["A", "B"])
Colour = enum.Enum("Colour", "RED GREEN")
Point = collections.namedtuple("Point", "r c", defaults=[0])
Typed = typing.NamedTuple("Typed", [("r", int)])


@functools.lru_cache(maxsize=None)
def far(n):
    return n * 2


K = type("K", (), {"x": 1, "__init__": lambda self: None})
assert Cell(1) < Cell(2) and Plain(3).x == 3 and Kind(1) is Kind.WALL and Flag.A | Flag.B
assert Colour.RED.name == "RED" and Colour.__module__ == "rules" and Point(1).c == 0 and Typed(2).r == 2
assert Point.__module__ == "rules" and far(2) == 4 and K().x == 1 and floor(sqrt(10)) == 3 and pi > 3


def step(board, action):
    return copy(board)
'''
    result = rules.run(code, "predict", 5, board=[[0]], actions=["ACTION1"])
    assert result == {"ok": True, "boards": [[[0]]]}, result


def test_plan_py_prints_at_its_top_level_and_shows_the_board_where_its_plan_ends():
    code = 'print("top level")\n\ndef plan(board):\n    print("in plan")\n    return search(board, won)\n'
    result = rules.plan(CODE, STARTS["1"], ACTIONS, 100_000, 10, plan_code=code)
    assert result["ok"] and result["won"] is True, result
    assert "top level" in result["printed"] and "in plan" in result["printed"]
    text = plan_text(result)
    rows = "\n".join(" ".join(str(cell) for cell in row) for row in result["final"])
    assert f"The board where it ends:\n{rows}" in text, text
