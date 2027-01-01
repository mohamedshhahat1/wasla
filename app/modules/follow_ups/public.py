"""What `follow_ups` offers the other modules. Everything else here is its own business."""

from __future__ import annotations

from app.modules.follow_ups.models.follow_up import MAX_BODY_LENGTH, MAX_REASON_LENGTH
from app.modules.follow_ups.models.follow_up_sequence import SequenceEndReason
from app.modules.follow_ups.services.follow_up_cancelling import FollowUpCancelling
from app.modules.follow_ups.services.follow_up_scheduling import MAX_DELAY as MAX_FOLLOW_UP_DELAY
from app.modules.follow_ups.services.follow_up_scheduling import MIN_DELAY as MIN_FOLLOW_UP_DELAY
from app.modules.follow_ups.services.follow_up_scheduling import FollowUpScheduling
from app.modules.follow_ups.services.follow_up_sequences import SequenceService
from app.modules.follow_ups.services.follow_up_settings_service import default_settings_row

__all__ = [
    "MAX_BODY_LENGTH",
    "MAX_FOLLOW_UP_DELAY",
    "MAX_REASON_LENGTH",
    "MIN_FOLLOW_UP_DELAY",
    "FollowUpCancelling",
    "FollowUpScheduling",
    "SequenceEndReason",
    "SequenceService",
    "default_settings_row",
]
