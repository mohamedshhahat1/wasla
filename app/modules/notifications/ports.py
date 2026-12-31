"""What notifications asks of the module that knows the recipient."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.ports import Port

#: The language a person reads the product in; None if they never chose one.
LocaleOf = Callable[[AsyncSession, uuid.UUID], Awaitable[str | None]]

locale_of: Port[LocaleOf] = Port("notifications.locale_of")
