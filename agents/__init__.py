"""Agents: one persistent CLI (or in-process) session per agent role.

See ``agents/README.md`` and ``docs/architecture/revamp-contract.md`` sections 1-3.
"""
from agents.base import CliSession, TurnResult
from agents.registry import AGENT_IDS, create_session, list_agents, resolve_model_for

__all__ = ["CliSession", "TurnResult", "AGENT_IDS", "create_session", "list_agents", "resolve_model_for"]
