"""Compaction: once a request got too big, summarize the old part of the conversation.

Used as the agent's view (``agent.view = Compactor(agent, limit=50_000)``). Before each call it looks
at the real input-token count of the last call; over ``limit``, it asks the model once to summarize
everything except the first user message (the task) and the last ``keep`` messages. From then on the
model sees: task, summary, recent messages. A later compaction folds the old summary into the new one.
The history itself is never changed, so the log keeps everything.
"""
from typing import Callable

from my_agent.messages import Request

PROMPT = (
    "Summarize the conversation below so that you can continue the task from your summary alone. "
    "Keep: the task and its rules, what you have learned (facts, what each action or tool does), what you "
    "tried and what happened, the current state, and your plan. Drop repetition and details that no longer "
    "matter. Be concise.")


class Compactor:
    def __init__(self, agent, *, limit: int, keep: int = 6, prompt: str = PROMPT,
                 inner: Callable[[list[dict]], list[dict]] = list) -> None:
        self.agent, self.limit, self.keep, self.prompt, self.inner = agent, limit, keep, prompt, inner
        self.summary = ""
        self.upto = 1          # history[1:upto] is covered by the summary (history[0] is the task)
        self.done_at = -1      # agent.calls at the last compaction: compact at most once per call

    def __call__(self, history: list[dict]) -> list[dict]:
        if self.agent.last_usage.get("input", 0) > self.limit and self.done_at != self.agent.calls:
            self.compact(history)
        head = history[:1]
        middle = [{"role": "user", "content": f"[Summary of the earlier conversation]\n{self.summary}"}] if self.summary else []
        return self.inner(head + middle + history[self.upto:])

    def cut(self, history: list[dict]) -> int:
        """Where the kept part starts: ``keep`` messages from the end, never on a tool result
        (so a tool call always stays with its results)."""
        cut = len(history) - self.keep
        while cut > self.upto and history[cut]["role"] == "tool":
            cut -= 1
        return cut

    def compact(self, history: list[dict]) -> None:
        cut = self.cut(history)
        if cut <= self.upto:
            return
        before = self.agent.last_usage.get("input", 0)
        parts = [f"Earlier summary:\n{self.summary}"] if self.summary else []
        parts += [render(message) for message in history[self.upto:cut]]
        request = Request("You write summaries of agent conversations.",
                          [{"role": "user", "content": self.prompt + "\n\n" + "\n\n".join(parts)}],
                          [], dict(self.agent.settings))
        reply = self.agent.provider.call(request)
        self.summary, self.upto, self.done_at = reply.text.strip(), cut, self.agent.calls
        self.agent.count(reply)
        self.agent.on_event("compaction", reply=reply, before=before, summarized=cut - 1)


def render(message: dict) -> str:
    """One message as plain text for the summarizer (thinking left out)."""
    role = message["role"]
    if role == "tool":
        return f"[tool result]\n{message['content']}"
    text = message.get("content") or ""
    calls = "\n".join(f"[tool call] {call['name']}({call['arguments']})" for call in message.get("tool_calls") or [])
    return f"[{role}]\n" + "\n".join(part for part in (text, calls) if part)
