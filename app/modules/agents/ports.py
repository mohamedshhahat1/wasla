"""What configuring an agent asks of the workflow that runs one."""

from __future__ import annotations

from collections.abc import Callable

from app.modules.agents.tool_catalogue import ToolRegistry
from app.shared.ports import Port

#: The tools a workspace can grant today. Declared by the turn that runs them,
#: because a tool's bounds and its handler are one declaration.
default_tools: Port[Callable[[], ToolRegistry]] = Port("agents.default_tools")
