"""One trusted, optional server-side adapter for private monitor endpoints."""

import os
from functools import cache
from importlib import import_module
from typing import Protocol

from fastapi import APIRouter

from ..agent import AgentRegistry
from .monitoring import MonitorRegistry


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
    name = os.getenv("HOLOSTARK_HUB_EXTENSION")
    if not name:
        return DefaultExtension()
    module = import_module(name)
    # Existing extensions export module functions. A small adapter can inherit
    # the standard workspace behavior and export just one configured instance.
    return getattr(module, "workspace_extension", module)


@cache
def agents() -> AgentRegistry:
    """The trusted workspace extension can supply long-lived Python agents."""
    registry = AgentRegistry()
    register = getattr(plugin(), "register_agents", None)
    if register is not None:
        register(registry)
    return registry


def monitors() -> MonitorRegistry:
    """Bind the workspace's trusted sources once per app, without probing them."""
    registry = MonitorRegistry()
    register = getattr(plugin(), "register_monitors", None)
    if register is not None:
        register(registry, agents())
    return registry
