"""What retrieval asks of the module that owns the agents."""

from __future__ import annotations

import uuid
from collections.abc import Callable

from sqlalchemy import ColumnElement
from sqlalchemy.orm import InstrumentedAttribute

from app.shared.ports import Port

#: Whether a workspace's answering agent may search its knowledge (RC-7), as SQL
#: over the workspace id a query has.
CanSearch = Callable[[uuid.UUID | InstrumentedAttribute[uuid.UUID]], ColumnElement[bool]]

answering_agent_can_search: Port[CanSearch] = Port("rag.answering_agent_can_search")
