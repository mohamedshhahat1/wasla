"""Giving Meta a campaign's header files, and keeping the ids it answers with (HM-05, HMR-02).

The upload holds no transaction and no row lock. Its answer is written under the
worker's lease, in a transaction of its own, so a worker that lost the campaign
while it was uploading writes nothing.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.modules.campaigns.models.campaign import (
    Campaign,
    CampaignStatus,
    CampaignStopReason,
)
from app.modules.campaigns.repositories.campaign_repository import (
    CampaignRepository,
)
from app.modules.campaigns.services.campaign_outcomes import BatchOutcome, CampaignOutcomes
from app.modules.campaigns.services.campaign_rendering import header_parameter, upload_name
from app.modules.channels.gateway.outcomes import (
    ProviderAuthError,
    ProviderConnectionRefusedError,
    ProviderUnreachableError,
)
from app.modules.channels.public import (
    HeaderFileParameter,
    MediaUploadRefusedError,
)
from app.modules.conversations.public import (
    MessagingService,
)
from app.modules.media.public import (
    CampaignHeaderMediaService,
    HeaderMediaUnavailableError,
    find_campaign_header_upload,
    find_header_file,
    forget_campaign_header_upload,
    record_campaign_header_upload,
)
from app.shared.database.session import released
from app.shared.exceptions import (
    DependencyUnavailableError,
    ExternalServiceError,
    RateLimitedError,
    ValidationError,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import (
    record_campaign_event,
    record_template_header_upload,
)
from app.shared.security.crypto import CredentialDecryptionError
from app.shared.storage.storage import MediaStorage, StorageError

logger = get_logger(__name__)

DEFAULT_HEADER_UPLOADS_PER_MINUTE: Final = 20

# How long a campaign waits after Meta could not be reached at all (CMP-07),
# and how long an outage may last before it is paused for a person to look at.
PROVIDER_UNREACHABLE_BACKOFF: Final = timedelta(minutes=1)

# Meta: "Media IDs returned by the API expire after 30 days" - re-uploaded
# five days before (HM-05; `campaign_header_media_refresh_seconds`).
DEFAULT_HEADER_MEDIA_REFRESH: Final = timedelta(days=25)

DEFAULT_PROVIDER_UNREACHABLE_PAUSE: Final = timedelta(hours=6)

_HEADER_REFUSED_TWICE: Final = (
    "WhatsApp refused the header file twice (code 131053), once after uploading it again."
)


@dataclass(slots=True)
class HeaderState:
    """One batch's header file: what is being sent, and whether it was re-uploaded.

    With per-recipient files (HMR-02), `files` holds each file's parameter as
    this batch prepared it, and `uploads` how many it uploaded - paced to
    `CAMPAIGN_HEADER_UPLOADS_PER_MINUTE`.
    """

    file: HeaderFileParameter | None = None
    reuploaded: bool = False
    per_recipient: bool = False
    files: dict[uuid.UUID, HeaderFileParameter] = field(default_factory=dict)
    uploads: int = 0


class CampaignHeaderUpload:
    """Keeps one workspace's campaign header files uploaded."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        provider_unreachable_pause: timedelta | None = None,
        storage: MediaStorage | None = None,
        header_media_refresh: timedelta | None = None,
        header_uploads_per_minute: int = DEFAULT_HEADER_UPLOADS_PER_MINUTE,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        # How long Meta may stay unreachable before a waiting campaign is
        # paused for a person to look at (CMP-07).
        self._provider_unreachable_pause = (
            provider_unreachable_pause
            if provider_unreachable_pause is not None
            else DEFAULT_PROVIDER_UNREACHABLE_PAUSE
        )
        # Where a campaign's header file is read from, and how old Meta's id
        # for it may grow before it is uploaded again (HM-05). The worker
        # supplies the store; a request never uploads.
        self._storage = storage
        self._header_refresh = (
            header_media_refresh
            if header_media_refresh is not None
            else DEFAULT_HEADER_MEDIA_REFRESH
        )
        self._header_uploads_per_minute = header_uploads_per_minute
        self._campaigns = CampaignRepository(session, tenant_id=tenant_id)
        self._outcomes = CampaignOutcomes(session=session, tenant_id=tenant_id)

    @staticmethod
    def file_refusals(campaign: Campaign, file_id: uuid.UUID) -> int:
        return int((campaign.header_media_refusals or {}).get(str(file_id), 0))

    async def count_refusal(
        self,
        campaign: Campaign,
        file_id: uuid.UUID,
        *,
        token: uuid.UUID | None,
        lease_until: Callable[[], datetime | None],
    ) -> None:
        """One more refusal of this file, written under the lease in its own transaction."""
        if not await self._campaigns.hold(
            campaign.id, lease_token=token, lease_until=lease_until()
        ):
            return
        counts = dict(campaign.header_media_refusals or {})
        counts[str(file_id)] = int(counts.get(str(file_id), 0)) + 1
        campaign.header_media_refusals = counts
        await self._session.commit()

    async def forget_header_upload(self, campaign: Campaign, file_id: uuid.UUID) -> None:
        await forget_campaign_header_upload(
            self._session,
            tenant_id=self._tenant_id,
            campaign_id=campaign.id,
            header_media_id=file_id,
        )

    async def recipient_header_file(
        self,
        campaign: Campaign,
        file_id: uuid.UUID,
        *,
        header: HeaderState,
        token: uuid.UUID | None,
        lease_until: Callable[[], datetime | None],
        clock: Callable[[], datetime],
        messaging: MessagingService,
    ) -> HeaderFileParameter | BatchOutcome | None:
        """Meta's id for one of the campaign's files through its number (HMR-02).

        Reused while fresh - one upload per (campaign, file, connection).
        Otherwise uploaded by the worker holding the lease, with no transaction
        or row lock across the store or the call, and recorded under the lease.
        None: not uploaded now - this batch reached its upload pace, or Meta
        refused the file (counted); the person waits. A `BatchOutcome`: the
        campaign stopped or waits as a whole (Meta unreachable, a credential).
        """
        asset = await find_header_file(self._session, file_id, tenant_id=self._tenant_id)
        if asset is None or not asset.is_stored:
            return await self.header_stop(
                campaign, token=token, pause=CampaignStopReason.HEADER_MEDIA_UNAVAILABLE
            )
        found = await find_campaign_header_upload(
            self._session,
            tenant_id=self._tenant_id,
            campaign_id=campaign.id,
            header_media_id=file_id,
            connection_id=campaign.account_id,
        )
        if found is not None and clock() - found.uploaded_at < self._header_refresh:
            return header_parameter(asset, found.provider_media_id)
        if header.uploads >= self._header_uploads_per_minute:
            return None
        if not await self._campaigns.hold(
            campaign.id, lease_token=token, lease_until=lease_until()
        ):
            return await self._outcomes.stopped(campaign, sent=0, failed=0, skipped=0)
        if self._storage is None:  # pragma: no cover - the worker always supplies one
            raise RuntimeError("Sending a campaign's header file needs the media store.")
        loader = CampaignHeaderMediaService(
            session=self._session, tenant_id=self._tenant_id, storage=self._storage
        )
        try:
            async with released(self._session):
                header_bytes = await loader.load_for_upload(asset)
        except HeaderMediaUnavailableError:
            return await self.header_stop(
                campaign, token=token, pause=CampaignStopReason.HEADER_MEDIA_UNAVAILABLE
            )
        except StorageError:
            return await self._header_wait(
                campaign, token=token, until=clock() + PROVIDER_UNREACHABLE_BACKOFF
            )
        header.uploads += 1
        try:
            provider_media_id = await messaging.upload_header_file(
                connection_id=campaign.account_id,
                content=header_bytes.content,
                mime_type=header_bytes.mime_type,
                filename=upload_name(asset),
            )
        except ProviderUnreachableError:
            return await self._header_wait(
                campaign, token=token, until=clock() + PROVIDER_UNREACHABLE_BACKOFF
            )
        except (MediaUploadRefusedError, ValidationError):
            # About this file, for its people only (HMR-02).
            await self.count_refusal(campaign, file_id, token=token, lease_until=lease_until)
            return None
        except (ProviderAuthError, ProviderConnectionRefusedError) as error:
            return await self.header_stop(
                campaign,
                token=token,
                fail=(
                    CampaignStopReason.CREDENTIAL_REFUSED
                    if isinstance(error, ProviderAuthError)
                    else CampaignStopReason.CONNECTION_REFUSED
                ),
                detail=str(error),
            )
        except (DependencyUnavailableError, CredentialDecryptionError) as error:
            return await self.header_stop(
                campaign,
                token=token,
                fail=CampaignStopReason.CREDENTIAL_REFUSED,
                detail=str(error),
            )
        except (ExternalServiceError, RateLimitedError):
            return await self._header_wait(
                campaign, token=token, until=clock() + PROVIDER_UNREACHABLE_BACKOFF
            )
        if not await self._campaigns.hold(
            campaign.id, lease_token=token, lease_until=lease_until()
        ):
            # The lease was taken over during the upload: the id is unused at
            # Meta, which expires it, and nothing is sent by this worker.
            return await self._outcomes.stopped(campaign, sent=0, failed=0, skipped=0)
        await record_campaign_header_upload(
            self._session,
            tenant_id=self._tenant_id,
            campaign_id=campaign.id,
            header_media_id=file_id,
            connection_id=campaign.account_id,
            provider_media_id=provider_media_id,
            uploaded_at=clock(),
        )
        # Its own short transaction: the id is durable before anybody is sent it.
        await self._session.commit()
        campaign.provider_unreachable_since = None
        await record_template_header_upload("campaign")
        return header_parameter(asset, provider_media_id)

    async def header_file(
        self,
        campaign: Campaign,
        *,
        token: uuid.UUID | None,
        lease_until: Callable[[], datetime | None],
        clock: Callable[[], datetime],
        messaging: MessagingService,
        again: bool = False,
    ) -> HeaderFileParameter | BatchOutcome:
        """Meta's id for the campaign's header file, uploading it if it must (HM-04 .. HM-06).

        Reused while it is fresh: uploaded through the campaign's own number,
        less than `campaign_header_media_refresh_seconds` ago. Otherwise -
        never uploaded, too old, through another number, or `again` because a
        send refused it - uploaded once, by this worker, only while it holds
        the campaign:

            hold        the campaign is live and carries this worker's lease
            --          read the stored file and check its SHA-256; no
                        transaction, no row lock across the store
            --          upload it to Meta through the number's own credential;
                        no transaction across the call (ADR-080, ADR-093)
            write       Meta's id, conditioned on the lease token, in its own
                        short transaction (`record_header_upload`)

        A worker whose lease was taken over in between writes nothing and sends
        nothing: its upload is an unused file at Meta, which expires. A
        `BatchOutcome` means the batch is over - stopped, waiting or failed.
        """
        header_media_id = campaign.header_media_id
        asset = (
            await find_header_file(self._session, header_media_id, tenant_id=self._tenant_id)
            if header_media_id is not None
            else None
        )
        if (
            asset is not None
            and not again
            and campaign.header_provider_media_id is not None
            and campaign.header_provider_account_id == campaign.account_id
            and campaign.header_provider_uploaded_at is not None
            and clock() - campaign.header_provider_uploaded_at < self._header_refresh
        ):
            return header_parameter(asset, campaign.header_provider_media_id)

        if not await self._campaigns.hold(
            campaign.id, lease_token=token, lease_until=lease_until()
        ):
            return await self._outcomes.stopped(campaign, sent=0, failed=0, skipped=0)
        if asset is None:
            # Composition requires a file and the key keeps it; a row that
            # still lacks one cannot be sent with its header.
            return await self.header_stop(
                campaign, token=token, pause=CampaignStopReason.HEADER_MEDIA_UNAVAILABLE
            )
        if self._storage is None:  # pragma: no cover - the worker always supplies one
            raise RuntimeError("Sending a campaign's header file needs the media store.")
        loader = CampaignHeaderMediaService(
            session=self._session, tenant_id=self._tenant_id, storage=self._storage
        )
        try:
            # Commits what the batch staged (its RUNNING status) and ends the
            # row lock `hold` took: nothing is held across the store.
            async with released(self._session):
                header_bytes = await loader.load_for_upload(asset)
        except HeaderMediaUnavailableError:
            # Gone, or not what was stored: never sent as something else.
            return await self.header_stop(
                campaign, token=token, pause=CampaignStopReason.HEADER_MEDIA_UNAVAILABLE
            )
        except StorageError:
            # The store cannot say: like reconciliation, that decides nothing.
            return await self._header_wait(
                campaign, token=token, until=clock() + PROVIDER_UNREACHABLE_BACKOFF
            )

        refreshing = campaign.header_provider_media_id is not None
        try:
            provider_media_id = await messaging.upload_header_file(
                connection_id=campaign.account_id,
                content=header_bytes.content,
                mime_type=header_bytes.mime_type,
                filename=upload_name(asset),
            )
        except ProviderUnreachableError:
            # CMP-07's rule: nothing reached Meta, nothing is spent; the
            # campaign waits, and pauses once the outage outlasts the bound.
            since = campaign.provider_unreachable_since or clock()
            campaign.provider_unreachable_since = since
            if clock() - since >= self._provider_unreachable_pause:
                return await self.header_stop(
                    campaign, token=token, pause=CampaignStopReason.PROVIDER_UNREACHABLE
                )
            return await self._header_wait(
                campaign, token=token, until=clock() + PROVIDER_UNREACHABLE_BACKOFF
            )
        except MediaUploadRefusedError as error:
            # About the file, for everybody: the campaign fails once, with
            # Meta's code. The template is not paused - it is the asset.
            return await self.header_stop(
                campaign,
                token=token,
                fail=CampaignStopReason.HEADER_MEDIA_REFUSED,
                detail=(
                    f"WhatsApp refused the header file (code {error.provider_code})."
                    if error.provider_code is not None
                    else "WhatsApp refused the header file."
                ),
            )
        except (ProviderAuthError, ProviderConnectionRefusedError) as error:
            return await self.header_stop(
                campaign,
                token=token,
                fail=(
                    CampaignStopReason.CREDENTIAL_REFUSED
                    if isinstance(error, ProviderAuthError)
                    else CampaignStopReason.CONNECTION_REFUSED
                ),
                detail=str(error),
            )
        except (DependencyUnavailableError, CredentialDecryptionError) as error:
            # No credential to send as, or one this process cannot read - never
            # the platform's instead (ADR-034).
            return await self.header_stop(
                campaign,
                token=token,
                fail=CampaignStopReason.CREDENTIAL_REFUSED,
                detail=str(error),
            )
        except ValidationError as error:
            # The provider's own limits, or a channel without uploads.
            return await self.header_stop(
                campaign,
                token=token,
                fail=CampaignStopReason.HEADER_MEDIA_REFUSED,
                detail=error.message,
            )
        except (ExternalServiceError, RateLimitedError):
            # Throttled, or an answer that does not settle it - a 5xx, a read
            # timeout, a 2xx without an id. Meta may hold a copy; there is no
            # id to use. Nothing is recorded and the next batch uploads again:
            # a second upload is harmless, a second send is not.
            return await self._header_wait(
                campaign, token=token, until=clock() + PROVIDER_UNREACHABLE_BACKOFF
            )

        uploaded_at = clock()
        recorded = await self._campaigns.record_header_upload(
            campaign.id,
            lease_token=token,
            provider_media_id=provider_media_id,
            uploaded_at=uploaded_at,
            account_id=campaign.account_id,
        )
        # Its own short transaction: the id is durable before anybody is sent it.
        await self._session.commit()
        if not recorded:
            logger.info(
                "campaign.header_media_upload_unused",
                extra={
                    "event": "campaign.header_media_upload_unused",
                    "campaign_id": str(campaign.id),
                },
            )
            return await self._outcomes.stopped(campaign, sent=0, failed=0, skipped=0)
        # Mirrored on the snapshot without making it dirty: the statement above
        # wrote it, under the lease, and nothing else may.
        set_committed_value(campaign, "header_provider_media_id", provider_media_id)
        set_committed_value(campaign, "header_provider_uploaded_at", uploaded_at)
        set_committed_value(campaign, "header_provider_account_id", campaign.account_id)
        # Meta answered: whatever outage there was is over (CMP-07).
        campaign.provider_unreachable_since = None
        await record_template_header_upload("campaign")
        if not again:
            await record_campaign_event(
                "header_media_refreshed" if refreshing else "header_media_uploaded"
            )
        logger.info(
            "campaign.header_media_uploaded",
            extra={
                "event": "campaign.header_media_uploaded",
                "campaign_id": str(campaign.id),
                "kind": asset.kind,
                "refresh": refreshing,
                "again": again,
            },
        )
        return header_parameter(asset, provider_media_id)

    async def header_stop(
        self,
        campaign: Campaign,
        *,
        token: uuid.UUID | None,
        pause: CampaignStopReason | None = None,
        fail: CampaignStopReason | None = None,
        detail: str = "",
    ) -> BatchOutcome:
        """Pause or fail the campaign for its header file - only while it is still this worker's."""
        if not await self._campaigns.hold(campaign.id, lease_token=token, lease_until=None):
            return await self._outcomes.stopped(campaign, sent=0, failed=0, skipped=0)
        if pause is not None:
            return await self._outcomes.pause_unserved(campaign, pause)
        assert fail is not None  # noqa: S101 - one of the two is always given
        return await self._outcomes.fail(campaign, detail, reason=fail)

    async def header_refused(self, campaign: Campaign, *, token: uuid.UUID | None) -> BatchOutcome:
        """Fail the campaign for a file Meta refused twice; its id is not kept.

        Forgotten so that a campaign rescheduled after somebody looked at it
        uploads the file afresh rather than sending the refused id again.
        """
        outcome = await self.header_stop(
            campaign,
            token=token,
            fail=CampaignStopReason.HEADER_MEDIA_REFUSED,
            detail=_HEADER_REFUSED_TWICE,
        )
        if outcome.status is CampaignStatus.FAILED:
            campaign.header_provider_media_id = None
            campaign.header_provider_uploaded_at = None
            campaign.header_provider_account_id = None
        return outcome

    async def _header_wait(
        self, campaign: Campaign, *, token: uuid.UUID | None, until: datetime
    ) -> BatchOutcome:
        """End the batch without a send and come back at `until`; nobody's attempt is spent."""
        if not await self._campaigns.hold(campaign.id, lease_token=token, lease_until=None):
            return await self._outcomes.stopped(campaign, sent=0, failed=0, skipped=0)
        campaign.next_send_at = until
        campaign.lease_token = None
        return BatchOutcome(campaign.id, campaign.status)


__all__ = [
    "DEFAULT_HEADER_MEDIA_REFRESH",
    "DEFAULT_HEADER_UPLOADS_PER_MINUTE",
    "DEFAULT_PROVIDER_UNREACHABLE_PAUSE",
    "PROVIDER_UNREACHABLE_BACKOFF",
    "CampaignHeaderUpload",
    "HeaderState",
]
