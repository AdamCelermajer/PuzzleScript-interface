"""Turn one MCP server into an Extension: its tools, its skills, its instructions.

Skills come from two places:
- our convention: a resource whose uri starts with ``skill://`` is a skill (any MCP client still
  sees it as a plain resource);
- standard MCP prompts that need no arguments.
"""
import json

from my_agent.extension import Extension
from my_agent.mcp.client import McpClient
from my_agent.skills.loader import Skill
from my_agent.tools.base import Tool, schema

SKILL_PREFIX = "skill://"


def _content_text(parts: list[dict]) -> str:
    return "\n".join(part["text"] if part.get("type") == "text" or "text" in part else json.dumps(part)
                     for part in parts)


def _tool(client: McpClient, spec: dict) -> Tool:
    def run(arguments: dict) -> str:
        result = client.call_tool(spec["name"], arguments)
        text = _content_text(result.get("content") or [])
        return f"Error: {text}" if result.get("isError") else text

    return Tool(spec["name"], spec.get("description") or "", spec.get("inputSchema") or schema(), run)


def mcp_extension(client: McpClient, name: str = "") -> Extension:
    skills = []
    for resource in client.resources():
        uri = resource.get("uri", "")
        if uri.startswith(SKILL_PREFIX):
            text = _content_text(client.read_resource(uri).get("contents") or [])
            skills.append(Skill(resource.get("name") or uri[len(SKILL_PREFIX):], resource.get("description") or "", text))
    for prompt in client.prompts():
        if any(argument.get("required") for argument in prompt.get("arguments") or []):
            continue
        messages = client.get_prompt(prompt["name"]).get("messages") or []
        text = "\n\n".join(_content_text([message.get("content") or {}]) for message in messages)
        skills.append(Skill(prompt["name"], prompt.get("description") or "", text))
    return Extension(name or client.server.get("name", "mcp"), [_tool(client, spec) for spec in client.tools()],
                     skills, client.instructions)
