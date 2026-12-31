"""What a full plan actually stops, and what it deliberately does not.

The second half matters as much as the first. A limit that refused a customer's
inbound message, or dead-lettered an agent job, would turn a billing problem
into lost words and stuck queues — so those paths are asserted to keep working
while the plan is exhausted (ADR-030).

The guard is a dependency, so these drive it through the real routes with the
real dependency wiring. Only the entitlement service is replaced, by one that
refuses.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.db.models import Membership, Tenant, TenantRole, TenantStatus, User
from app.modules.billing.dependencies import get_entitlement_service
from app.modules.billing.entitlements.entitlement_service import Entitlement
from app.modules.billing.models.billing import LimitKey
from app.modules.channels.capacity.guard import ChannelCapacityExceededError
from app.modules.channels.dependencies import get_whatsapp_account_service
from app.modules.workspaces.dependencies import ActiveWorkspace, get_active_workspace
from app.shared.exceptions import PlanLimitExceededError
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration

TENANT_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
USER_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")


class ExhaustedEntitlements:
    """Refuses everything, the way a workspace on a full plan is refused."""

    def __init__(self) -> None:
        self.asked: list[LimitKey] = []

    async def check(self, key: LimitKey, *, additional: int = 1) -> Entitlement:
        self.asked.append(key)
        return Entitlement(key=key, limit=1, used=1, allowed=False, plan_code="starter")

    async def reserve_or_refuse(self, key: LimitKey, *, additional: int = 1) -> Entitlement:
        return await self.require(key, additional=additional)

    async def require(self, key: LimitKey, *, additional: int = 1) -> Entitlement:
        # Recorded, then refused: the real service does the same.
        await self.check(key, additional=additional)
        raise PlanLimitExceededError(
            f"This workspace's plan allows 1 {key.value}, and 1 has been used. "
            "Upgrade the plan to continue."
        )

    async def allows(self, key: LimitKey, *, additional: int = 1) -> bool:
        self.asked.append(key)
        return False

    async def snapshot(self, keys: Sequence[LimitKey] | None = None) -> list[Entitlement]:
        return [await self.check(key, additional=0) for key in LimitKey]


def _workspace(role: TenantRole = TenantRole.TENANT_OWNER) -> ActiveWorkspace:
    return ActiveWorkspace(
        user=User(id=USER_ID, email="owner@example.com", is_active=True),
        membership=Membership(id=uuid.uuid4(), user_id=USER_ID, tenant_id=TENANT_ID, role=role),
        tenant=Tenant(
            timezone=TEST_TIMEZONE,
            id=TENANT_ID,
            name="Acme",
            slug="acme",
            status=TenantStatus.ACTIVE,
        ),
    )


@pytest.fixture
def exhausted(app: FastAPI) -> ExhaustedEntitlements:
    stub = ExhaustedEntitlements()
    app.dependency_overrides[get_entitlement_service] = lambda: stub
    app.dependency_overrides[get_active_workspace] = lambda: _workspace()
    return stub


# ----------------------------------------------------------------- refusals


async def test_a_full_plan_refuses_another_agent(
    client: AsyncClient, app: FastAPI, exhausted: ExhaustedEntitlements
) -> None:
    response = await client.post(
        "/api/v1/agents",
        json={"name": "Second", "system_prompt": "Be helpful."},
    )

    assert response.status_code == 402
    assert response.json()["error"]["code"] == "plan_limit_exceeded"
    assert exhausted.asked == [LimitKey.AGENTS]


async def test_the_refusal_says_what_to_do_about_it(
    client: AsyncClient, app: FastAPI, exhausted: ExhaustedEntitlements
) -> None:
    """402 rather than 403 because the answer is "upgrade", not "ask an
    administrator" - a client that cannot tell them apart shows the wrong
    dialogue to somebody trying to give us money."""
    response = await client.post(
        "/api/v1/agents",
        json={"name": "Second", "system_prompt": "Be helpful."},
    )

    assert "Upgrade" in response.json()["error"]["message"]


class FullChannels:
    """A WhatsApp service whose channel capacity guard refuses, as a full plan's does."""

    async def connect(self, **_kwargs: object) -> object:
        raise ChannelCapacityExceededError(
            details={"effective_limit": 1, "active": 1, "channel": "whatsapp"}
        )


async def test_a_full_plan_refuses_another_number_with_a_409(
    client: AsyncClient, app: FastAPI, exhausted: ExhaustedEntitlements
) -> None:
    """Channel capacity is 409, not 402, and is the service's own guard (ENT-08).

    There is no per-key dependency on the connect route any more: which channel
    is being connected decides whether a typed slot can take it, so the guard
    runs inside the service, before Meta and again under the lock. The real
    refusal, against real rows and a fake Meta, is in `test_channel_capacity.py`.
    """
    app.dependency_overrides[get_whatsapp_account_service] = FullChannels
    response = await client.post(
        "/api/v1/whatsapp/accounts",
        json={
            "phone_number_id": "109876543210",
            "waba_id": "555000111",
            "access_token": "EAAG-test-token",
        },
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "channel_capacity_exceeded"
    assert exhausted.asked == []


async def test_a_full_plan_refuses_another_colleague(
    client: AsyncClient, app: FastAPI, exhausted: ExhaustedEntitlements
) -> None:
    """Checked when the invitation is issued rather than when it is accepted:
    refusing somebody at the moment they click is worse than telling the
    inviter now."""
    response = await client.post(
        "/api/v1/invitations",
        json={"email": "colleague@example.com", "role": "member"},
    )

    assert response.status_code == 402
    assert exhausted.asked == [LimitKey.TEAM_MEMBERS]


# Knowledge documents are no longer refused here, before the handler: RQ-09
# (RV-10) moved the document limit inside `KnowledgeService.submit`, after the
# text is extracted and only when a new document would really be created - a
# repeat or a replacement needs no free slot. Proved against a refusing slot in
# `test_document_replacement.py::test_a_replacement_needs_no_free_plan_slot`.
# The routes' half - a new document refused with 402 on the JSON and the
# multipart route, a replacement accepted on the same full plan - is driven
# through the real routes in `test_knowledge_plan_limit_routes.py` (RGM-01).


async def test_the_guard_runs_before_the_handler_touches_anything(
    client: AsyncClient, app: FastAPI, exhausted: ExhaustedEntitlements
) -> None:
    """The refusal is a dependency, so nothing in the handler has run - which
    is why an unbound session in these tests never gets queried."""
    response = await client.post(
        "/api/v1/agents",
        json={"name": "Second", "system_prompt": "Be helpful."},
    )

    assert response.status_code == 402
    assert len(exhausted.asked) == 1


# ------------------------------------------------------- deliberately allowed


class StubAgents:
    """Only the read the next test performs."""

    async def list_agents(self, *, limit: int = 50) -> list[Any]:
        return []

    async def knowledge_unreachable(self) -> bool:
        return False


async def test_reading_is_never_refused(
    client: AsyncClient, app: FastAPI, exhausted: ExhaustedEntitlements
) -> None:
    """A workspace over its limit can still see what it has. Locking somebody
    out of their own data over a bill is not a limit, it is a hostage."""
    from app.modules.agents.dependencies import get_agent_service

    app.dependency_overrides[get_agent_service] = StubAgents

    response = await client.get("/api/v1/agents")

    assert response.status_code == 200
    assert exhausted.asked == []


async def test_a_customers_message_is_never_refused_for_a_billing_reason(
    client: AsyncClient, app: FastAPI, exhausted: ExhaustedEntitlements
) -> None:
    """The inbound path carries no limit check at all, and this is the test that
    says so. Meta retries a non-2xx until it disables the subscription, and the
    words belong to a customer who owes us nothing (ADR-030).
    """
    response = await client.post(
        "/api/v1/webhooks/whatsapp",
        json={"entry": []},
        headers={"X-Hub-Signature-256": "sha256=unverified"},
    )

    # Whatever the signature check decides, no limit was consulted on the way.
    assert exhausted.asked == []
    assert response.status_code != 402


# ------------------------------------------------------------- the AI worker
#
# A workspace out of AI turns is no longer asked about with a fake entitlement
# here. The worker now charges a turn in the same transaction that engages it
# and hands a refused turn to a person, and that is pinned against the real
# worker, PostgreSQL and Redis in tests/integration/test_ai_metering.py.
