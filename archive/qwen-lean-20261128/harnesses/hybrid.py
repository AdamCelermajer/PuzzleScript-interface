"""``hybrid`` harness: the lean harness's model calls, for the hybrid framework (frameworks/hybrid/).

Each call is one streamed chat completion with no conversation kept: the controller sets the system
prompt and passes one question (and the board picture). Everything else is the ``lean`` harness
(harnesses/lean.py), unchanged: OpenRouter pinned to one upstream or a vast vLLM server, the recorder
(``calls/``), the 15k thinking counter and early cut, the belt, and the thinking cap. One difference
in use, not in code: a reply over the limit is marked ``thinking_fail`` and comes back empty, and the
hybrid controller logs it and goes on instead of ending the run.
"""
from __future__ import annotations

from harnesses.base import HarnessError
from harnesses.lean import LeanSession


class HybridSession(LeanSession):
    harness_id = "hybrid"

    def prepare(self) -> None:
        if self.driver != "hybrid":
            raise HarnessError("the hybrid harness runs only under --framework hybrid")
        self.driver = "lean"  # the lean checks and set-up, unchanged
        try:
            super().prepare()
        finally:
            self.driver = "hybrid"
        self.session_id = f"hybrid-{self.private.name}"
        self.manifest_extra["loop"] = ("frameworks/hybrid (a deterministic controller plays; each call is one small "
                                       "question, no conversation kept)")
