"""Runs the model's rule file, in a process of its own: ``python -I rules_worker.py < job.json``.

Standard library only, so it runs under ``python -I`` (no project imports, no current folder on the
path). The job is JSON on stdin: {"code": <rules.py>, "task": "check" | "plan", ...};
the answer is JSON on stdout. The caller (rules.py) kills the process after a time limit;
the tasks also watch their own time and return what they have.

The rule file defines ``step(board, action)`` (the next board, or None for "no rule for this") and
``won(board)``; optionally ``ACTIONS`` (the actions the planner may use), ``view(board)`` (the board
as compared: predicted and observed boards are equal when their views are equal) and ``h(board)`` (the plan
search's heuristic: an estimate of the actions left to a won board; without it h = 0). Helpers are put in
its namespace: copy, find, count, inside.

A best-effort sandbox, not a security boundary: the agent has a shell in its own folder anyway, so this only
keeps a rule file from reaching files, processes or the network by accident or by the known routes.

- ``scan`` refuses, before anything runs, an import of a module outside ``SAFE_MODULES`` (pure modules:
  math, itertools, collections, re, ..., and the clock functions of time), a call of open, eval, exec,
  compile, input or breakpoint, any dunder name or attribute outside ``DUNDER_OK`` (the data-model methods
  of the model's own classes; ``__module__`` may be read, not assigned), the frame attributes of generators
  and tracebacks and ``mro`` (``BLOCKED_ATTRS``) and a ``module=`` keyword;
- the code runs with its own builtins (``SAFE_BUILTINS``): without open, eval, exec, compile, input,
  breakpoint, globals, locals, vars, help, exit and quit; ``__import__`` gives only the modules in
  ``SAFE_MODULES``, as copies under another name without their module-typed and private attributes (so no
  ``typing.sys``, and ``from json import decoder`` fails) and without the functions in ``HIDDEN``; getattr,
  hasattr, setattr, delattr, operator.attrgetter/methodcaller and functools.update_wrapper/wraps refuse the
  names the scan refuses, and any name that is not a plain str; ``type(name, bases, namespace)`` refuses such
  names in the namespace, and ``type(x)`` of a class gives that checked type, not a real metaclass;
  dataclasses.dataclass takes only identifiers as field names, the classes of namedtuple and of
  the enum functional API belong to the model's module;
- the helpers are defined in a namespace of their own, and this file's module is taken out of
  sys.modules before the model's code runs, so nothing the model can reach without a dunder, or name,
  holds this file's globals (sys, json, ...).

Not covered, among others: text-only attribute access in format strings, other ways an allowed module may
evaluate text as code, read attributes named by data or look a module up by a name the model chose, a real
metaclass used directly (enum.EnumType builds classes unchecked), memory use. The caller also starts this
process with ``python -I``, an empty environment and a temporary folder as working folder.
"""
from __future__ import annotations

import ast
import builtins
import collections
import dataclasses
import keyword
import functools
import io
import json
import operator
import sys
import time
import traceback
import types
import heapq
import itertools

# The only modules the model's code may import (pure computation, standard library, and the clock).
SAFE_MODULES = ("__future__", "math", "itertools", "functools", "collections", "collections.abc", "heapq", "re",
                "random", "copy", "operator", "string", "dataclasses", "typing", "statistics", "bisect", "enum",
                "fractions", "decimal", "json", "time")
# Of these modules only these names (the clock, not sleep or the time zone settings).
SHOWN = {"time": ("monotonic", "perf_counter", "process_time", "time")}
# Names of those modules that evaluate code given as text, reach attributes by a name given as data, or build
# classes from a namespace: left out.
HIDDEN = {"typing": ("get_type_hints", "ForwardRef"), "functools": ("singledispatch", "singledispatchmethod"),
          "string": ("Formatter",), "dataclasses": ("make_dataclass",),
          # these write into the namespace of the module a class names (sys.modules[cls.__module__])
          "enum": ("global_enum", "global_enum_repr", "global_flag_repr", "global_str", "pickle_by_global_name")}
# The name of the module the model's code runs in (``namespace``); classes it makes belong to it.
MODEL_MODULE = "rules"
# Dunder names the model's code may use, define and assign: data-model methods of its own classes, __all__, ...
DUNDER_OK = frozenset({
    "__init__", "__new__", "__name__", "__qualname__", "__doc__", "__all__", "__slots__", "__post_init__",
    "__repr__", "__str__", "__format__", "__hash__", "__bool__", "__call__", "__len__", "__iter__", "__next__",
    "__reversed__", "__contains__", "__getitem__", "__setitem__", "__delitem__", "__missing__", "__enter__",
    "__exit__", "__eq__", "__ne__", "__lt__", "__le__", "__gt__", "__ge__", "__int__", "__float__", "__index__",
    "__round__", "__neg__", "__pos__", "__abs__", "__invert__",
    *(f"__{prefix}{op}__" for op in ("add", "sub", "mul", "matmul", "truediv", "floordiv", "mod", "divmod", "pow",
                                    "lshift", "rshift", "and", "or", "xor") for prefix in ("", "r", "i"))})
# Dunder names the model's code may read but not assign. (Not __class__: type(x) gives the checked type.)
DUNDER_READ = frozenset({"__module__"})
# Attributes that lead from a generator, coroutine or traceback to frames (and so to globals and builtins), the
# method that evaluates a typing forward reference (typing.List["..."]) as code, and mro (it reaches the real type
# from a metaclass).
BLOCKED_ATTRS = frozenset({"gi_frame", "gi_code", "cr_frame", "cr_code", "ag_frame", "ag_code", "f_globals",
                           "f_locals", "f_builtins", "f_back", "f_code", "tb_frame", "tb_next", "_evaluate", "mro"})
# Keyword arguments the model's code may not pass: module= names the module a new class belongs to.
BLOCKED_KEYWORDS = frozenset({"module"})
FORBIDDEN_CALLS = ("open", "eval", "exec", "compile", "input", "breakpoint")
# Builtins the model's code does not get (the rest it gets as they are, but getattr & co., type and __import__).
REMOVED_BUILTINS = ("open", "eval", "exec", "compile", "input", "breakpoint", "globals", "locals", "vars", "help",
                    "exit", "quit", "copyright", "credits", "license", "__loader__", "__spec__", "memoryview")


def refused_name(name, read: bool = False) -> bool:
    """Whether the model's code may not use this name (``read``: only read it). Not a plain str: refused."""
    if type(name) is not str:
        return True
    if name.startswith("__") and name.endswith("__"):
        return name not in DUNDER_OK and not (read and name in DUNDER_READ)
    return name in BLOCKED_ATTRS


def checked_name(name, read: bool = False):
    if refused_name(name, read):
        shown = name if type(name) is str else f"of type {type(name).__name__}"
        raise AttributeError(f"the attribute {shown} is not allowed in rules.py"
                             + (" (use type(x) instead)" if name == "__class__" else ""))
    return name


def isolated(function, name: str):
    """``function`` behind a wrapper whose globals are a namespace of their own (not this file's)."""
    space: dict = {"__builtins__": {}}
    exec(f"def make(impl):\n    def {name}(*args, **kwargs):\n        return impl(*args, **kwargs)\n"
         f"    return {name}\n", space)
    return space["make"](function)


def safe_getattr(obj, name, *default):
    return getattr(obj, checked_name(name, read=True), *default)


def safe_hasattr(obj, name):
    return hasattr(obj, checked_name(name, read=True))


def safe_setattr(obj, name, value):
    setattr(obj, checked_name(name), value)


def safe_delattr(obj, name):
    delattr(obj, checked_name(name))


def safe_attrgetter(*names):
    for name in names:
        if type(name) is not str:
            checked_name(name)
        for part in name.split("."):
            checked_name(part, read=True)
    return operator.attrgetter(*names)


def safe_methodcaller(name, *args, **kwargs):
    return operator.methodcaller(checked_name(name, read=True), *args, **kwargs)


def checked_wrapper_names(assigned, updated) -> None:
    """functools.update_wrapper and wraps copy attributes by the names given: their defaults, or allowed names."""
    for name in assigned:
        if name not in functools.WRAPPER_ASSIGNMENTS:
            checked_name(name, read=True)
    for name in updated:
        if name not in functools.WRAPPER_UPDATES:
            checked_name(name)


def safe_update_wrapper(wrapper, wrapped, assigned=functools.WRAPPER_ASSIGNMENTS, updated=functools.WRAPPER_UPDATES):
    checked_wrapper_names(assigned, updated)
    return functools.update_wrapper(wrapper, wrapped, tuple(assigned), tuple(updated))


def safe_wraps(wrapped, assigned=functools.WRAPPER_ASSIGNMENTS, updated=functools.WRAPPER_UPDATES):
    checked_wrapper_names(assigned, updated)
    return functools.wraps(wrapped, tuple(assigned), tuple(updated))


class TypeCheck(type):
    """``isinstance(C, type)`` and ``issubclass`` still work in the model's code, where ``type`` is ``SafeType``."""

    def __instancecheck__(cls, obj) -> bool:
        return isinstance(obj, type)

    def __subclasscheck__(cls, sub) -> bool:
        return issubclass(sub, type)


class SafeType(metaclass=TypeCheck):
    """``type(obj)`` as it is; ``type(name, bases, namespace)`` refuses the names a class statement may not use."""

    def __new__(cls, *args, **kwargs):
        if len(args) == 3 and isinstance(args[2], dict):
            for name in args[2]:
                checked_name(name)
        made = type(*args, **kwargs)
        # type(int) is type, and checks too; any metaclass (type(SomeEnum), ...) gives this checked type as well
        return SafeType if len(args) == 1 and isinstance(made, type) and issubclass(made, type) else made


SafeType.__name__ = SafeType.__qualname__ = "type"
def field_names_checked(cls):
    """The names of a class's fields, as dataclasses reads them, must be identifiers: they are put into code."""
    for name in vars(cls).get("__annotations__", {}):
        if type(name) is not str or not name.isidentifier() or keyword.iskeyword(name):
            raise ValueError(f"field name {name!r} is not allowed in rules.py")
        checked_name(name)
    return cls


def safe_dataclass(cls=None, /, **kwargs):
    if cls is None:
        return lambda cls: dataclasses.dataclass(field_names_checked(cls), **kwargs)
    return dataclasses.dataclass(field_names_checked(cls), **kwargs)


def safe_namedtuple(typename, field_names, *, rename=False, defaults=None, module=None):
    return collections.namedtuple(typename, field_names, rename=rename, defaults=defaults, module=MODEL_MODULE)


WRAPPED = {("operator", "attrgetter"): isolated(safe_attrgetter, "attrgetter"),
           ("dataclasses", "dataclass"): isolated(safe_dataclass, "dataclass"),
           ("collections", "namedtuple"): isolated(safe_namedtuple, "namedtuple"),
           ("operator", "methodcaller"): isolated(safe_methodcaller, "methodcaller"),
           ("functools", "update_wrapper"): isolated(safe_update_wrapper, "update_wrapper"),
           ("functools", "wraps"): isolated(safe_wraps, "wraps")}
PROXIES: dict[str, types.ModuleType] = {}


class CopyModule(types.ModuleType):
    """``import copy`` would hide the copy(board) helper: this copy of the module is also the helper."""

    def __call__(self, board):
        return copy(board)


def module_copy(name: str) -> types.ModuleType:
    """The module as the model's code sees it: its public attributes, without the modules it imported (the
    allowed submodules are copies too). Its own name is not the module's, so an import never falls back to the
    real module in sys.modules."""
    if name not in PROXIES:
        __import__(name)
        real = sys.modules[name]
        proxy = (CopyModule if name == "copy" else types.ModuleType)(f"{name} (rules.py copy)")
        for attr in SHOWN.get(name, dir(real)):
            value = getattr(real, attr)
            if attr.startswith("_") or isinstance(value, types.ModuleType) or attr in HIDDEN.get(name, ()):
                continue
            setattr(proxy, attr, WRAPPED.get((name, attr), value))
        for sub in SAFE_MODULES:
            if sub.startswith(name + ".") and "." not in sub[len(name) + 1:]:
                setattr(proxy, sub[len(name) + 1:], module_copy(sub))
        PROXIES[name] = proxy
    return PROXIES[name]


def safe_import(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002 - __import__'s signature
    if type(name) is not str or level or name not in SAFE_MODULES:
        raise ImportError(f"import {name} is not allowed in rules.py (allowed: {', '.join(SAFE_MODULES[1:])})")
    module = module_copy(name)
    for item in fromlist or ():
        if item != "*" and (type(item) is not str or item.startswith("_") or not hasattr(module, item)):
            raise ImportError(f"cannot import {item} from {name} in rules.py")
    return module if fromlist else module_copy(name.split(".")[0])


SAFE_BUILTINS = {name: value for name, value in vars(builtins).items() if name not in REMOVED_BUILTINS}
SAFE_BUILTINS.update(__import__=isolated(safe_import, "__import__"), getattr=isolated(safe_getattr, "getattr"),
                     hasattr=isolated(safe_hasattr, "hasattr"), setattr=isolated(safe_setattr, "setattr"),
                     delattr=isolated(safe_delattr, "delattr"), type=SafeType)

# The helpers put in the model's namespace, defined in a namespace of their own (the worker uses them too).
HELPER_SOURCE = """
def copy(board):
    return [list(row) for row in board]


def find(board, *ids):
    wanted = set(ids)
    return [(r, c) for r, row in enumerate(board) for c, value in enumerate(row) if value in wanted]


def count(board, *ids):
    wanted = set(ids)
    return sum(1 for row in board for value in row if value in wanted)


def inside(board, r, c):
    return 0 <= r < len(board) and 0 <= c < len(board[0])
"""
HELPERS: dict = {"__builtins__": SAFE_BUILTINS}
exec(compile(HELPER_SOURCE, "helpers", "exec"), HELPERS)
HELPERS = {name: HELPERS[name] for name in ("copy", "find", "count", "inside")}
copy = HELPERS["copy"]


def namespace(name: str) -> dict:
    """A fresh namespace for the model's code: the sandbox's builtins and the helpers. It is the dict of a
    module registered under ``name`` (only in this process), so what looks a class's module up (dataclasses)
    finds one."""
    module = types.ModuleType(name)
    module.__dict__.update(__builtins__=SAFE_BUILTINS, **HELPERS)
    sys.modules[name] = module
    return module.__dict__


def scan(code: str) -> tuple[list[str], list[str]]:
    """(every module the rule file imports, the reasons it may not run). A file that does not parse
    gives no reasons here: compiling it reports the syntax error."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return [], []
    imports: list[str] = []
    problems: list[str] = []
    called: set[int] = set()  # Name nodes already reported as a call
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [("." * node.level) + (node.module or "")]
        for name in names:
            imports.append(name)
            if name not in SAFE_MODULES:
                problems.append(f"import {name} (line {node.lineno})")
        if isinstance(node, ast.ImportFrom):
            problems += [f"{alias.name} (line {node.lineno})" for alias in node.names
                         if alias.name != "*" and (alias.name.startswith("_") or refused_name(alias.name))]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and (
                node.func.id in FORBIDDEN_CALLS or refused_name(node.func.id, read=True)):
            problems.append(f"{node.func.id}() (line {node.lineno})")
            called.add(id(node.func))
        elif isinstance(node, ast.Name) and id(node) not in called and refused_name(
                node.id, read=isinstance(node.ctx, ast.Load)):
            problems.append(f"{node.id} (line {node.lineno})")
        elif isinstance(node, ast.Attribute) and refused_name(node.attr, read=isinstance(node.ctx, ast.Load)):
            problems.append(f".{node.attr} (line {node.lineno})"
                            + (" - use type(x) instead" if node.attr == "__class__" else ""))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and refused_name(node.name):
            problems.append(f"{node.name} (line {node.lineno})")
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            problems += [f"{name} (line {node.lineno})" for name in node.names if refused_name(name)]
        elif isinstance(node, ast.keyword) and node.arg in BLOCKED_KEYWORDS:
            problems.append(f"{node.arg}= (line {node.value.lineno})")
        elif isinstance(node, ast.MatchClass):
            problems += [f".{name} (line {node.lineno})" for name in node.kwd_attrs if refused_name(name, read=True)]
    return sorted(set(imports)), list(dict.fromkeys(problems))


def refusal(problems: list[str]) -> str:
    """The scan's reasons, with the modules that may be imported when an import is one of them."""
    allowed = f" (the modules you may import: {', '.join(SAFE_MODULES[1:])})"
    return "; ".join(problems) + (allowed if any(problem.startswith("import ") for problem in problems) else "")


SOURCES: dict[str, list[str]] = {}  # each model file's lines (compiled from strings, so tracebacks have no text)


def short_error(exc: BaseException) -> str:
    """The exception and the line of the model's file (rules.py) it came from."""
    frames = [frame for frame in traceback.extract_tb(exc.__traceback__) if frame.filename in SOURCES]
    if not frames:
        return f"{type(exc).__name__}: {exc}"
    name, number = frames[-1].filename, frames[-1].lineno or 0
    lines = SOURCES[name]
    text = lines[number - 1].strip() if 0 < number <= len(lines) else (frames[-1].line or "")
    return f"{type(exc).__name__}: {exc} ({name} line {number}: {text})"


def key(board) -> tuple:
    return tuple(tuple(row) for row in board)


def as_board(value):
    """The rule file's return value as a board of ints, or None; ValueError if it is not a board."""
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or not all(isinstance(row, (list, tuple)) for row in value):
        raise ValueError(f"step returned {type(value).__name__}, not a list of rows")
    return [[int(cell) for cell in row] for row in value]


class Rules:
    def __init__(self, code: str) -> None:
        problems = scan(code)[1]
        if problems:
            raise PermissionError("rules.py may not use files, processes, the network or these names: "
                                  + refusal(problems))
        self.namespace: dict = namespace(MODEL_MODULE)
        exec(compile(code, "rules.py", "exec", dont_inherit=True), self.namespace)
        self.step_fn = self.namespace.get("step")
        self.won_fn = self.namespace.get("won")
        self.view_fn = self.namespace.get("view")
        actions = self.namespace.get("ACTIONS")
        self.actions = [str(action) for action in actions] if isinstance(actions, (list, tuple)) else None
        if not callable(self.step_fn):
            raise ValueError("rules.py defines no step(board, action)")

    def step(self, board, action):
        return as_board(self.step_fn(copy(board), action))

    def won(self, board) -> bool:
        return bool(self.won_fn(copy(board)))

    def view(self, board):
        return key(as_board(self.view_fn(copy(board)))) if callable(self.view_fn) else key(board)

    def same(self, predicted, observed) -> bool:
        return len(predicted) == len(observed) and self.view(predicted) == self.view(observed)


def check(rules: Rules, job: dict) -> dict:
    """Replay every recorded move. A move is {i, action, before, after, level_up}.

    ``won()`` is tested on the board after every move that did not end a level, whatever ``step``
    returned, and on the predicted board of every move that did. Moves where ``step`` returned None
    are listed (RESET and actions outside ``ACTIONS`` are counted apart), so a None cannot hide a wrong rule.
    """
    fit, outside, mismatches, errors, none_moves = 0, 0, [], [], []
    won_false_at_win, won_true_no_win, won_errors = [], [], []
    checked = 0
    deadline = time.monotonic() + float(job.get("seconds", 10))
    moves = job["moves"]

    def summary() -> dict:
        return {"ok": True, "moves": len(moves), "checked": checked, "fit": fit,
                "unmodelled": outside + len(none_moves), "outside": outside,
                "none_moves": none_moves[:15], "none_count": len(none_moves),
                "mismatches": mismatches[:5], "mismatch_count": len(mismatches),
                "mismatch_moves": [item["i"] for item in mismatches][:30],
                "errors": errors[:3], "error_count": len(errors), "won_defined": callable(rules.won_fn),
                "won_false_at_win": won_false_at_win[:10], "won_true_no_win": won_true_no_win[:10],
                "won_true_no_win_count": len(won_true_no_win), "won_errors": won_errors[:2]}

    def test_won(move: dict, board) -> None:
        if not callable(rules.won_fn) or board is None:
            return
        try:
            if move["level_up"] and not rules.won(board):
                won_false_at_win.append(move["i"])
            elif not move["level_up"] and rules.won(board):
                won_true_no_win.append(move["i"])
        except Exception as exc:  # noqa: BLE001
            won_errors.append({"i": move["i"], "error": short_error(exc)})

    for done, move in enumerate(moves):
        if time.monotonic() > deadline:
            return {**summary(), "stopped_at": move["i"], "stopped_after": done}
        action = move["action"]
        if not move["level_up"]:  # the level went on: the board after the move must not be won
            test_won(move, move["after"])
        if action == "RESET" or (rules.actions is not None and action not in rules.actions):
            outside += 1
            continue
        try:
            predicted = rules.step(move["before"], action)
        except Exception as exc:  # noqa: BLE001 - the model's code may raise anything
            errors.append({"i": move["i"], "action": action, "error": short_error(exc)})
            continue
        if predicted is None:
            none_moves.append(move["i"])
            continue
        if move["level_up"]:  # the board after it is the next level: only won() is tested
            test_won(move, predicted)
            continue
        checked += 1
        try:
            same = rules.same(predicted, move["after"])
        except Exception as exc:  # noqa: BLE001 - view() is the model's code too
            errors.append({"i": move["i"], "action": action, "error": short_error(exc)})
            continue
        if same:
            fit += 1
        else:
            mismatches.append({"i": move["i"], "action": action, "predicted": predicted})
    return summary()


def search_boards(rules: Rules, start, goal, actions: list[str], max_states: int, deadline: float,
                  heuristic=None) -> dict:
    """A* with the rule file's ``step`` from ``start`` to a board ``goal`` accepts: every action costs 1, the
    board taken next is the one with the lowest moves-so-far + ``heuristic(board)`` (ties: the deeper board,
    then the older). Without a heuristic (h = 0) this is a uniform-cost search, every sequence of actions
    shortest first, and the plan is a shortest one; with an admissible heuristic (never more than the actions
    really left) it is still a shortest one. A board is tested with ``goal`` when it is taken, and taken
    again when a shorter way to it turns up. Stops at ``max_states`` different boards or ``deadline``; no depth
    limit. Reports how often ``step`` returned None per action (the search cannot pass a None) and, when a limit
    stops it without a heuristic, the plan length it searched completely."""
    errors: list[str] = []

    def h(board) -> float:
        if heuristic is None:
            return 0
        try:
            value = float(heuristic(copy(board)))
            return value if value >= 0 else 0
        except Exception as exc:  # noqa: BLE001 - the model's code may raise anything
            if len(errors) < 2:
                errors.append(f"h(): {short_error(exc)}")
            return 0

    parents: dict = {key(start): None}
    depth: dict = {key(start): 0}
    order = itertools.count()
    frontier = [(h(start), 0, next(order), start)]  # (f, -g, tie, board)
    changed = {action: 0 for action in actions}   # how often each action changed a board in the search
    nones = {action: 0 for action in actions}     # how often step returned None, per action
    limit, complete = "", 0
    while frontier:
        f, minus_g, _, board = frontier[0]
        state, g = key(board), -minus_g
        if g > depth[state]:  # a shorter way to this board was found after it was queued
            heapq.heappop(frontier)
            continue
        complete = max(complete, g - 1)  # uniform cost: every plan shorter than g has been tested
        if len(parents) >= max_states:
            limit = f"stopped at {max_states:,} boards"
            break
        if time.monotonic() > deadline:
            limit = "stopped at the time limit"
            break
        heapq.heappop(frontier)
        try:
            done = bool(goal(copy(board)))
        except Exception as exc:  # noqa: BLE001
            if g == 0:
                return {"ok": False, "error": "won() failed: " + short_error(exc)}
            if len(errors) < 2:
                errors.append(f"won(): {short_error(exc)}")
            done = False
        if done:
            if g == 0:
                return {"ok": True, "found": True, "plan": [], "boards": [], "explored": 1, "note": "won() is already True"}
            moves, boards, cursor = [], [], state
            while parents[cursor] is not None:
                previous, move = parents[cursor]
                moves.append(move)
                boards.append([list(row) for row in cursor])
                cursor = previous
            return {"ok": True, "found": True, "plan": moves[::-1], "boards": boards[::-1],
                    "explored": len(parents), "errors": errors, "heuristic": heuristic is not None}
        for action in actions:
            try:
                after = rules.step(board, action)
            except Exception as exc:  # noqa: BLE001
                if len(errors) < 2:
                    errors.append(f"{action}: {short_error(exc)}")
                continue
            if after is None:
                nones[action] += 1
                continue
            if after == board:
                continue
            changed[action] += 1
            nxt = key(after)
            if nxt in depth and depth[nxt] <= g + 1:
                continue
            parents[nxt] = (state, action)
            depth[nxt] = g + 1
            heapq.heappush(frontier, (g + 1 + h(after), -(g + 1), next(order), after))
    if not frontier:
        complete = max(depth.values())
    return {"ok": True, "found": False, "explored": len(parents), "exhausted": not limit, "limit": limit,
            "complete_depth": None if heuristic is not None and limit else complete, "deepest": max(depth.values()),
            "heuristic": heuristic is not None,
            "never_changed": [action for action in actions if not changed[action]],
            "nones": {action: count for action, count in nones.items() if count},
            "unmodelled": [action for action in actions if nones[action] and not changed[action]],
            "errors": errors}


def plan(rules: Rules, job: dict) -> dict:
    """A* from the board to one ``won`` accepts (``search_boards``), with the rule file's ``h(board)`` as the
    heuristic when it defines one, else h = 0 (uniform cost)."""
    if not callable(rules.won_fn):
        return {"ok": True, "found": False, "no_goal": True}
    actions = rules.actions if rules.actions is not None else list(job["actions"])
    deadline = time.monotonic() + float(job.get("seconds", 10))
    heuristic = rules.namespace.get("h")
    return search_boards(rules, [list(row) for row in job["board"]], rules.won, actions,
                         int(job.get("max_states", 100_000)), deadline, heuristic if callable(heuristic) else None)


TASKS = {"check": check, "plan": plan}


def pin_enum_module() -> None:
    """In this process only: an enum made with the functional API (Enum("E", names, module=...)) belongs to the
    model's module, whatever module it names."""
    import enum

    create = enum.EnumType._create_

    def create_in_model(cls, class_name, names, *, module=None, **kwargs):
        return create(cls, class_name, names, module=MODEL_MODULE, **kwargs)

    enum.EnumType._create_ = create_in_model


def main() -> None:
    # Nothing can look this file's namespace up by name (sys.modules[cls.__module__]) while the model's code runs;
    # its functions keep their globals, and ``worker`` keeps the module.
    worker = sys.modules.pop("__main__", None)  # noqa: F841
    pin_enum_module()
    job = json.loads(sys.stdin.read())
    SOURCES["rules.py"] = str(job.get("code", "")).splitlines()
    out, sys.stdout = sys.stdout, io.StringIO()  # whatever the rule file prints is dropped
    try:
        rules = Rules(job["code"])
    except Exception as exc:  # noqa: BLE001
        answer = {"ok": False, "error": "rules.py did not load: " + short_error(exc)}
    else:
        try:
            answer = TASKS[job["task"]](rules, job)
        except Exception as exc:  # noqa: BLE001
            answer = {"ok": False, "error": short_error(exc)}
    sys.stdout = out
    sys.stdout.write(json.dumps(answer))


if __name__ == "__main__":
    main()
