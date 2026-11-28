"""The main loop: build the request, call the model, store the reply, run its tools, repeat.

Every step is a method; replace any of them (subclass, or assign a function to the instance) to
control it on every call:
  build_request()            what is sent: system, messages (a view of the history), tools, settings
  store_reply(reply)         what of the reply is kept in the history
  run_tool(call)             how a tool call is run
  store_tool_result(c, r)    what of a tool result is kept
  should_stop()              end the run early after a round of tool calls
The history keeps everything; ``view`` picks what the model sees (context/views.py, or
context/compaction.py's Compactor, which summarizes once a request gets too big).
"""
import json
import time
from typing import Callable, Iterable

from my_agent.extension import Extension
from my_agent.messages import Reply, Request
from my_agent.skills.loader import load_skill_tool, skills_index
from my_agent.tools.base import Tool


class DeadlineReached(Exception):
    pass


class Agent:
    def __init__(self, provider, system: str = "", tools: Iterable[Tool] = (), settings: dict | None = None, *,
                 view: Callable[[list[dict]], list[dict]] | None = None,
                 on_event: Callable[..., None] | None = None, max_steps: int = 300) -> None:
        self.provider = provider
        self.system = system
        self.tools = {tool.name: tool for tool in tools}
        self.skills: list = []
        self.settings = dict(settings or {})
        self.view = view or list
        self.on_event = on_event or (lambda kind, **fields: None)
        self.max_steps = max_steps
        self.history: list[dict] = []
        self.usage: dict = {}        # all calls added up (compaction calls included)
        self.last_usage: dict = {}   # the last main call: its "input" is the size of the last request
        self.calls = 0               # main calls made so far

    def add(self, extension: Extension) -> None:
        """Load an extension: its tools, its skills (as an index plus load_skill), its instructions."""
        self.tools.update({tool.name: tool for tool in extension.tools})
        self.skills += extension.skills
        if self.skills:
            self.tools["load_skill"] = load_skill_tool(self.skills)
        if extension.instructions:
            self.system += f"\n\n# {extension.name}\n{extension.instructions}"

    def count(self, reply: Reply) -> None:
        for key, value in reply.usage.items():
            if isinstance(value, (int, float)):
                self.usage[key] = self.usage.get(key, 0) + value

    # -- the steps -------------------------------------------------------------------
    def build_request(self) -> Request:
        system = "\n\n".join(part for part in (self.system, skills_index(self.skills)) if part)
        return Request(system, self.view(self.history), [tool.spec() for tool in self.tools.values()],
                       dict(self.settings))

    def store_reply(self, reply: Reply) -> None:
        message: dict = {"role": "assistant", "content": reply.text}
        if reply.thinking:
            message["thinking"] = reply.thinking
        if reply.tool_calls:
            message["tool_calls"] = reply.tool_calls
        if reply.extra:
            message["extra"] = reply.extra
        self.history.append(message)

    def run_tool(self, call: dict) -> str:
        tool = self.tools.get(call["name"])
        if tool is None:
            return f"Error: unknown tool {call['name']!r}"
        try:
            return str(tool.run(json.loads(call["arguments"] or "{}")))
        except Exception as exc:
            return f"Error: {type(exc).__name__}: {exc}"

    def store_tool_result(self, call: dict, result: str) -> None:
        self.history.append({"role": "tool", "tool_call_id": call["id"], "content": result})

    def should_stop(self) -> bool:
        return False

    # -- the loop --------------------------------------------------------------------
    def run(self, text: str, images: Iterable = (), deadline: float | None = None) -> str:
        """One turn: add the user message, then loop until the model answers without a tool call."""
        message: dict = {"role": "user", "content": text}
        images = [str(path) for path in images]
        if images:
            message["images"] = images
        self.history.append(message)
        answer = ""
        for _ in range(self.max_steps):
            if deadline is not None and time.monotonic() >= deadline:
                raise DeadlineReached()
            reply = self.provider.call(self.build_request())
            self.calls += 1
            self.last_usage = reply.usage
            self.count(reply)
            self.on_event("reply", reply=reply)
            self.store_reply(reply)
            answer = reply.text
            if not reply.tool_calls:
                return answer
            for call in reply.tool_calls:
                result = self.run_tool(call)
                self.on_event("tool", call=call, result=result)
                self.store_tool_result(call, result)
            if self.should_stop():
                return answer
        return answer
