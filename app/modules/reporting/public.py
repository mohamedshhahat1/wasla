"""What `reporting` offers the other modules. Everything else here is its own business."""

from __future__ import annotations

from app.modules.reporting.platform.platform_analytics import DEFAULT_PAGE as DEFAULT_WORKSPACE_PAGE
from app.modules.reporting.platform.platform_analytics import MAX_PAGE as MAX_WORKSPACE_PAGE
from app.modules.reporting.platform.platform_analytics import (
    PlatformOverview,
    WorkspacePage,
    WorkspaceRow,
)

__all__ = [
    "DEFAULT_WORKSPACE_PAGE",
    "MAX_WORKSPACE_PAGE",
    "PlatformOverview",
    "WorkspacePage",
    "WorkspaceRow",
]
