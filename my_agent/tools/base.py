"""One tool: what the model is told about it, and the function that runs it."""
from dataclasses import dataclass
from typing import Callable


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict                 # JSON schema of the arguments
    run: Callable[[dict], str]       # arguments -> result text

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description, "parameters": self.parameters}


def schema(properties: dict | None = None, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties or {}, "required": required or [],
            "additionalProperties": False}
