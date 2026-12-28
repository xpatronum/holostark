"""One trusted, optional server-side adapter for private monitor endpoints."""

import os
from functools import cache
from importlib import import_module
from typing import Protocol

from fastapi import APIRouter

from ..agent import AgentRegistry


class IWorkspaceExtension(Protocol):
    projects: dict[str, str]
    profiles: dict[str, tuple[str, str]]

    def routes(self, store) -> list[APIRouter]: ...
    def execution_type(self, base: type) -> type: ...
    async def decorate(self, board: dict) -> None: ...
    async def changed(self, board: dict) -> bool: ...


class DefaultExtension:
    def __init__(self):
        self.projects = {}
        self.profiles = {}

    def routes(self, store):
        return []

    def execution_type(self, base):
        return base

    async def decorate(self, board):
        pass

    async def changed(self, board):
        return False


@cache
def plugin() -> IWorkspaceExtension:
    module = os.getenv("HOLOSTARK_HUB_EXTENSION")
    return import_module(module) if module else DefaultExtension()


@cache
def agents() -> AgentRegistry:
    """The trusted workspace extension can supply long-lived Python agents."""
    registry = AgentRegistry()
    register = getattr(plugin(), "register_agents", None)
    if register is not None:
        register(registry)
    return registry
