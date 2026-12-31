"""What the audit log asks of the module that knows the people it names."""

from __future__ import annotations

import uuid
from collections.abc import Callable

from sqlalchemy import ScalarSelect
from sqlalchemy.orm import InstrumentedAttribute

from app.shared.ports import Port

#: The full name of the person a column names, as SQL for the query that has it.
FullNameOf = Callable[[InstrumentedAttribute[uuid.UUID | None]], ScalarSelect[str | None]]

full_name_of: Port[FullNameOf] = Port("audit.full_name_of")
