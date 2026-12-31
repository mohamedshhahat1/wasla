"""Who acts, as the audit log is told."""

from __future__ import annotations

import uuid
from typing import Protocol


class Actor(Protocol):
    """The person an entry names: what the log copies of them, and nothing else."""

    @property
    def id(self) -> uuid.UUID: ...
    @property
    def email(self) -> str: ...
    @property
    def platform_role(self) -> str | None: ...
