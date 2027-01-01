"""What `media` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `CampaignHeaderMedia`
- `MessageMedia`
"""

from __future__ import annotations

from app.modules.media.access import (
    begin_media_upload,
    count_unresolved_media,
    due_media_purges,
    find_campaign_header_upload,
    find_header_file,
    first_media_of,
    forget_campaign_header_upload,
    give_up_on_media,
    header_files_by_id,
    mark_media_sent,
    mark_media_stored,
    media_by_message,
    media_of_message,
    outstanding_media_purges,
    owe_media_deletes,
    record_campaign_header_upload,
    record_media,
    record_refused_media_purge,
    require_header_file,
    require_media,
    return_media_to_queue,
    settle_media_purge,
)
from app.modules.media.library.header_files import (
    CampaignHeaderMediaService,
    HeaderMediaUnavailableError,
)
from app.modules.media.library.template_headers import TemplateHeaderMediaService
from app.modules.media.models.header_files import (
    CampaignHeaderMedia,
    HeaderMediaKind,
)
from app.modules.media.models.media import (
    UNRESOLVED_MEDIA_STATUSES,
    MediaStatus,
    MediaStorageState,
    MessageMedia,
)
from app.modules.media.rules.media_horizons import claim_lease as media_claim_lease
from app.modules.media.rules.media_horizons import release_horizon as media_release_horizon
from app.modules.media.rules.media_horizons import unclaimed_horizon as media_unclaimed_horizon
from app.modules.media.rules.media_outcomes import MediaReason
from app.modules.media.services.media_reader import MediaReader
from app.modules.media.services.media_retention_service import purge_reason as media_purge_reason
from app.modules.media.services.media_service import MediaService
from app.modules.media.workers.media_queue import BLOCK_SECONDS as MEDIA_BLOCK_SECONDS
from app.modules.media.workers.media_queue import MediaJob, MediaQueue

__all__ = [
    "MEDIA_BLOCK_SECONDS",
    "UNRESOLVED_MEDIA_STATUSES",
    "CampaignHeaderMedia",
    "CampaignHeaderMediaService",
    "HeaderMediaKind",
    "HeaderMediaUnavailableError",
    "MediaJob",
    "MediaQueue",
    "MediaReader",
    "MediaReason",
    "MediaService",
    "MediaStatus",
    "MediaStorageState",
    "MessageMedia",
    "TemplateHeaderMediaService",
    "begin_media_upload",
    "count_unresolved_media",
    "due_media_purges",
    "find_campaign_header_upload",
    "find_header_file",
    "first_media_of",
    "forget_campaign_header_upload",
    "give_up_on_media",
    "header_files_by_id",
    "mark_media_sent",
    "mark_media_stored",
    "media_by_message",
    "media_claim_lease",
    "media_of_message",
    "media_purge_reason",
    "media_release_horizon",
    "media_unclaimed_horizon",
    "outstanding_media_purges",
    "owe_media_deletes",
    "record_campaign_header_upload",
    "record_media",
    "record_refused_media_purge",
    "require_header_file",
    "require_media",
    "return_media_to_queue",
    "settle_media_purge",
]
