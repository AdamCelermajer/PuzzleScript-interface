"""Reading a reply: the blocks <act>, <rules>, <notes> and <query> in the model's answer text.

Only the answer is read, never the thinking. When a block occurs more than once the last one counts.
``A1`` ... ``A7`` (the short names the model uses in its notes) are read as ``ACTION1`` ... ``ACTION7``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

ACTION = re.compile(r"\b(ACTION[1-7]|A[1-7]|RESET|PLAN)(?:\s*[*x×]\s*(\d{1,3}))?\b", re.I)
FENCE = re.compile(r"^\s*```[a-zA-Z]*\s*\n(.*?)\n?\s*```\s*$", re.S)


@dataclass
class Reply:
    moves: list[str] = field(default_factory=list)   # in order; "PLAN" stands for the planner's plan
    rules: str | None = None
    notes: str | None = None
    query: str | None = None
    unknown_moves: list[str] = field(default_factory=list)
    act_seen: bool = False   # an <act> block was there, even if nothing in it was understood

    @property
    def empty(self) -> bool:
        return not self.act_seen and not self.moves and self.rules is None and self.notes is None and self.query is None


def block(text: str, name: str) -> str | None:
    found = re.findall(rf"<{name}>(.*?)</{name}>", text, re.S | re.I)
    if not found:  # an unclosed last block (the reply was cut): take the rest
        match = re.search(rf"<{name}>(.*)\Z", text, re.S | re.I)
        if not match or name in ("rules", "notes"):  # never install half a file
            return None
        found = [match[1]]
    content = found[-1].strip("\n")
    fenced = FENCE.match(content)
    return fenced[1] if fenced else content


def moves(text: str) -> tuple[list[str], list[str]]:
    """Actions in order (``ACTION4*3`` = three times) and any words that are not actions."""
    out: list[str] = []
    for match in ACTION.finditer(text):
        name = match[1].upper()
        if re.fullmatch(r"A[1-7]", name):
            name = "ACTION" + name[1]
        out += [name] * min(int(match[2] or 1), 200)
    leftover = ACTION.sub(" ", text)
    unknown = [word for word in re.split(r"[\s,;]+", leftover) if word and re.search(r"[A-Za-z0-9]", word)]
    return out, unknown


def parse(text: str) -> Reply:
    reply = Reply(rules=block(text, "rules"), notes=block(text, "notes"), query=block(text, "query"))
    act = block(text, "act")
    if act is not None:
        reply.act_seen = True
        reply.moves, reply.unknown_moves = moves(act)
    return reply
