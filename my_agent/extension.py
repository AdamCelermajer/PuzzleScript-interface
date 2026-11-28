"""An extension: whatever one source (an MCP server, a local folder) adds to the agent."""
from dataclasses import dataclass, field

from my_agent.skills.loader import Skill
from my_agent.tools.base import Tool


@dataclass
class Extension:
    name: str
    tools: list[Tool] = field(default_factory=list)
    skills: list[Skill] = field(default_factory=list)
    instructions: str = ""
