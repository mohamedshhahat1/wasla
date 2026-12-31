"""The messaging channels, and the column type that stores one."""

from __future__ import annotations

from enum import StrEnum

from app.shared.database.enum_types import _enum_type


class Channel(StrEnum):
    """The customer messaging channels Wasla's model can represent.

    A label here is vocabulary, not support. WhatsApp is the only channel with
    an adapter, a webhook route, a connect flow, a policy and a credential
    resolver; a connection on any other channel has none of those, and every
    path that would act on one refuses rather than guessing (ADR-117). Adding
    Instagram or Messenger is adapter work - the model does not change.

    Telegram and TikTok are labels a plan can name in its allowed channel types
    and a top-up can be typed for (ENT-21, ADR-131); like Instagram and
    Messenger they have no adapter, so nothing can connect or send on them yet.
    """

    WHATSAPP = "whatsapp"
    INSTAGRAM = "instagram"
    MESSENGER = "messenger"
    TELEGRAM = "telegram"
    TIKTOK = "tiktok"


CHANNEL_TYPE = _enum_type(Channel, name="channel_kind")


__all__ = ["CHANNEL_TYPE", "Channel"]
