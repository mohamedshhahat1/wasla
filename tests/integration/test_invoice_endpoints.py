"""The invoice routes, and the line between a workspace and the platform.

The line is the point of this file, and it is drawn in the URL: a workspace
reads its own invoices under `/invoices`, while recording a payment and voiding
a bill live under `/platform/invoices` because a customer able to mark their own
invoice paid is a customer who pays nothing.

Keeping them on separate routers is also what lets the per-workspace rate limit
be attached to the whole of the first one (ADR-032). A platform administrator
has no active workspace, so a workspace-scoped guard would refuse them.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.db.models import Membership, PlatformRole, Tenant, TenantRole, TenantStatus, User
from app.modules.billing.dependencies import get_invoice_service, get_platform_billing_service
from app.modules.billing.models.invoice import (
    Invoice,
    InvoicePurpose,
    InvoiceStatus,
    Payment,
    PaymentStatus,
)
from app.modules.identity.dependencies import get_current_user
from app.modules.workspaces.dependencies import ActiveWorkspace, get_active_workspace
from app.shared.exceptions import ConflictError, TenantIsolationError
from tests.workspace_timezone import TEST_TIMEZONE

pytestmark = pytest.mark.integration

PATH = "/api/v1/invoices"
PLATFORM_PATH = "/api/v1/platform/invoices"
TENANT_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
USER_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")
INVOICE_ID = uuid.UUID("55555555-5555-5555-5555-555555555555")
PERIOD_START = datetime(2026, 7, 1, tzinfo=UTC)
NOW = datetime(2026, 8, 1, tzinfo=UTC)


def _invoice(**overrides: Any) -> Invoice:
    values = {
        "id": INVOICE_ID,
        "tenant_id": TENANT_ID,
        "subscription_id": None,
        "status": InvoiceStatus.OPEN,
        "plan_code": "pro",
        "amount_due": Decimal("99.00"),
        "amount_paid": Decimal("0.00"),
        "currency": "EGP",
        "purpose": InvoicePurpose.RENEWAL,
        "period_start": PERIOD_START,
        "period_end": NOW,
        "issued_at": NOW,
        "paid_at": None,
        "lines": [
            {"kind": "subscription", "description": "Pro plan", "quantity": 1, "amount": "99.00"},
            {
                "kind": "usage",
                "description": "whatsapp_message_sent",
                "quantity": 120,
                "unit": "count",
                "amount": "0.00",
            },
        ],
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    return Invoice(**values)


class StubInvoices:
    """A workspace's own invoices."""

    def __init__(self) -> None:
        self.missing = False
        self.invoice = _invoice()

    def _guard(self) -> None:
        if self.missing:
            raise TenantIsolationError()

    async def list_invoices(self, *, limit: int = 50) -> list[Any]:
        return [self.invoice]

    async def get(self, invoice_id: uuid.UUID) -> Invoice:
        self._guard()
        return self.invoice

    async def payments_for(self, invoice_id: uuid.UUID) -> list[Any]:
        self._guard()
        return [
            Payment(
                id=uuid.uuid4(),
                tenant_id=TENANT_ID,
                invoice_id=invoice_id,
                status=PaymentStatus.FAILED,
                amount=Decimal("99.00"),
                currency="EGP",
                provider="card",
                failure_reason="The card was declined.",
                processed_at=NOW,
                created_at=NOW,
                updated_at=NOW,
            )
        ]


class StubPlatformBilling:
    """The platform's side: recording money and withdrawing bills."""

    def __init__(self) -> None:
        self.recorded: list[dict[str, Any]] = []
        self.voided: list[uuid.UUID] = []
        self.conflict = False

    async def record_payment(
        self,
        *,
        invoice_id: uuid.UUID,
        amount: Decimal,
        provider: str,
        reference: str | None = None,
        actor: User | None = None,
    ) -> Payment:
        self.recorded.append({"invoice_id": invoice_id, "amount": amount, "provider": provider})
        return Payment(
            id=uuid.uuid4(),
            tenant_id=TENANT_ID,
            invoice_id=invoice_id,
            status=PaymentStatus.SUCCEEDED,
            amount=amount,
            currency="EGP",
            provider=provider,
            provider_reference=reference,
            processed_at=NOW,
            created_at=NOW,
            updated_at=NOW,
        )

    async def void(
        self,
        invoice_id: uuid.UUID,
        *,
        reason: str | None = None,
        actor: User | None = None,
    ) -> Invoice:
        if self.conflict:
            raise ConflictError("A paid invoice cannot be voided. Refund it instead.")
        self.voided.append(invoice_id)
        return _invoice(status=InvoiceStatus.VOID)


def _workspace(role: TenantRole) -> ActiveWorkspace:
    return ActiveWorkspace(
        user=User(
            id=USER_ID,
            email="owner@example.com",
            is_active=True,
            email_verified_at=NOW,
        ),
        membership=Membership(id=uuid.uuid4(), user_id=USER_ID, tenant_id=TENANT_ID, role=role),
        tenant=Tenant(
            timezone=TEST_TIMEZONE,
            id=TENANT_ID,
            name="Acme",
            slug="acme",
            status=TenantStatus.ACTIVE,
        ),
    )


def _as(app: FastAPI, role: TenantRole) -> None:
    app.dependency_overrides[get_active_workspace] = lambda: _workspace(role)


def _as_platform(app: FastAPI, platform_role: PlatformRole | None) -> None:
    from app.modules.identity.dependencies import CurrentUser
    from app.shared.security.security import TokenClaims, TokenType

    user = User(
        id=uuid.uuid4(),
        email="staff@example.com",
        is_active=True,
        email_verified_at=NOW,
        platform_role=platform_role,
    )
    claims = TokenClaims(
        subject=user.id,
        token_type=TokenType.ACCESS,
        token_id=uuid.uuid4(),
        issued_at=NOW,
        authenticated_at=datetime.now(UTC),
        expires_at=NOW + timedelta(minutes=15),
        tenant_id=None,
    )
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(user=user, claims=claims)


@pytest.fixture
def invoices(app: FastAPI) -> StubInvoices:
    stub = StubInvoices()
    app.dependency_overrides[get_invoice_service] = lambda: stub
    return stub


@pytest.fixture
def platform_billing(app: FastAPI) -> StubPlatformBilling:
    stub = StubPlatformBilling()
    app.dependency_overrides[get_platform_billing_service] = lambda: stub
    return stub


# ----------------------------------------------------------------- reading


async def test_an_owner_can_read_their_invoices(
    client: AsyncClient, app: FastAPI, invoices: StubInvoices
) -> None:
    _as(app, TenantRole.TENANT_OWNER)

    response = await client.get(PATH)

    assert response.status_code == 200
    invoice = response.json()[0]
    assert invoice["plan_code"] == "pro"
    # Amounts are strings: a JSON number is a double in most clients, and 19.99
    # does not survive that trip intact.
    assert invoice["amount_due"] == "99.00"
    assert invoice["outstanding"] == "99.00"


async def test_the_lines_are_returned_as_they_were_written(
    client: AsyncClient, app: FastAPI, invoices: StubInvoices
) -> None:
    _as(app, TenantRole.TENANT_OWNER)

    lines = (await client.get(f"{PATH}/{INVOICE_ID}")).json()["lines"]

    assert lines[0]["kind"] == "subscription"
    assert lines[1]["quantity"] == 120
    # Present at zero rather than omitted: no per-unit price is stored anywhere,
    # and the shape of a line should not change on the day one is.
    assert lines[1]["amount"] == "0.00"


async def test_a_member_cannot_read_invoices(
    client: AsyncClient, app: FastAPI, invoices: StubInvoices
) -> None:
    """What the company spends is not something everyone staffing an inbox is
    entitled to see."""
    _as(app, TenantRole.MEMBER)

    response = await client.get(PATH)

    assert response.status_code == 403


async def test_another_workspaces_invoice_is_not_found(
    client: AsyncClient, app: FastAPI, invoices: StubInvoices
) -> None:
    _as(app, TenantRole.TENANT_OWNER)
    invoices.missing = True

    response = await client.get(f"{PATH}/{INVOICE_ID}")

    assert response.status_code == 404


async def test_failed_attempts_are_shown_to_the_customer(
    client: AsyncClient, app: FastAPI, invoices: StubInvoices
) -> None:
    """Somebody whose card was declined twice should see that without asking."""
    _as(app, TenantRole.TENANT_OWNER)

    payments = (await client.get(f"{PATH}/{INVOICE_ID}/payments")).json()

    assert payments[0]["status"] == "failed"
    assert payments[0]["failure_reason"] == "The card was declined."


# --------------------------------------------------------------- platform


async def test_platform_staff_can_record_money_that_arrived(
    client: AsyncClient, app: FastAPI, platform_billing: StubPlatformBilling
) -> None:
    _as_platform(app, PlatformRole.PLATFORM_ADMIN)

    response = await client.post(
        f"{PLATFORM_PATH}/{INVOICE_ID}/payments",
        json={"amount": "99.00", "provider": "manual", "reference": "transfer-1"},
    )

    assert response.status_code == 200
    assert platform_billing.recorded[0]["amount"] == Decimal("99.00")
    assert response.json()["status"] == "succeeded"


async def test_a_workspace_owner_cannot_mark_their_own_invoice_paid(
    client: AsyncClient,
    app: FastAPI,
    platform_billing: StubPlatformBilling,
) -> None:
    """The whole reason this is a platform route: a customer who can do this
    pays nothing."""
    _as_platform(app, None)

    response = await client.post(
        f"{PLATFORM_PATH}/{INVOICE_ID}/payments",
        json={"amount": "99.00", "provider": "manual"},
    )

    assert response.status_code == 403
    assert platform_billing.recorded == []


async def test_a_payment_for_nothing_is_rejected_before_the_service(
    client: AsyncClient,
    app: FastAPI,
    platform_billing: StubPlatformBilling,
) -> None:
    _as_platform(app, PlatformRole.PLATFORM_OWNER)

    response = await client.post(
        f"{PLATFORM_PATH}/{INVOICE_ID}/payments",
        json={"amount": "0.00", "provider": "manual"},
    )

    assert response.status_code == 422
    assert platform_billing.recorded == []


async def test_platform_staff_can_withdraw_an_invoice(
    client: AsyncClient, app: FastAPI, platform_billing: StubPlatformBilling
) -> None:
    _as_platform(app, PlatformRole.PLATFORM_OWNER)

    response = await client.post(
        f"{PLATFORM_PATH}/{INVOICE_ID}/void", json={"reason": "Issued in error."}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "void"
    assert platform_billing.voided == [INVOICE_ID]


async def test_voiding_a_paid_invoice_conflicts(
    client: AsyncClient, app: FastAPI, platform_billing: StubPlatformBilling
) -> None:
    """That is a refund, and a different conversation."""
    _as_platform(app, PlatformRole.PLATFORM_OWNER)
    platform_billing.conflict = True

    response = await client.post(f"{PLATFORM_PATH}/{INVOICE_ID}/void", json={})

    assert response.status_code == 409


async def test_a_workspace_cannot_void_its_own_bill(
    client: AsyncClient, app: FastAPI, platform_billing: StubPlatformBilling
) -> None:
    _as_platform(app, None)

    response = await client.post(f"{PLATFORM_PATH}/{INVOICE_ID}/void", json={})

    assert response.status_code == 403
    assert platform_billing.voided == []
