"""The rules a usage figure is only trustworthy under.

Three of them carry the phase: every meter knows what it counts, a caller cannot
choose the unit, and nothing that would corrupt a total ever becomes a row.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.modules.usage.models import EVENT_UNITS, UsageEvent, UsageEventType, UsageUnit, unit_for
from app.modules.usage.repository import UsageTotal
from app.modules.usage.service import (
    DEFAULT_WINDOW,
    MAX_WINDOW,
    UsageWindow,
    resolve_window,
    summarise,
)
from app.shared.exceptions import ValidationError
from tests.fakes import as_table

NOW = datetime(2026, 8, 23, 12, 0, tzinfo=UTC)


def test_every_meter_declares_what_it_counts() -> None:
    """A member added without a unit has no answer to "how much"."""
    assert set(EVENT_UNITS) == set(UsageEventType)


def test_the_unit_comes_from_the_meter() -> None:
    assert unit_for(UsageEventType.AI_INPUT_TOKEN) is UsageUnit.TOKEN
    assert unit_for(UsageEventType.STORAGE_USED) is UsageUnit.BYTE
    # A count of recordings, not their length: the configured transcription
    # models report no duration, and a guess does not belong in a bill.
    assert unit_for(UsageEventType.VOICE_TRANSCRIPTION) is UsageUnit.COUNT
    assert unit_for(UsageEventType.WHATSAPP_MESSAGE_SENT) is UsageUnit.COUNT


def test_the_table_carries_no_updated_at() -> None:
    """Append-only. A column nothing can ever set is a claim the table cannot
    keep, and an update would make a past month's figure irreproducible."""
    assert "updated_at" not in as_table(UsageEvent.__table__).columns
    assert "occurred_at" in as_table(UsageEvent.__table__).columns


def test_the_aggregate_queries_have_indexes_to_run_on() -> None:
    names = {index.name for index in as_table(UsageEvent.__table__).indexes}
    assert "ix_usage_events_tenant_id" in names
    assert "ix_usage_events_tenant_id_occurred_at" in names
    assert "ix_usage_events_tenant_id_event_type_occurred_at" in names
    # The platform total spans every workspace, so no tenant-leading index
    # serves it.
    assert "ix_usage_events_occurred_at" in names


def test_an_unbounded_request_looks_back_thirty_days() -> None:
    window = resolve_window(now=NOW)
    assert window.until == NOW
    assert window.since == NOW - DEFAULT_WINDOW


def test_a_naive_time_is_read_as_utc() -> None:
    """The API declares its times in UTC, so this is unambiguous rather than
    sloppy - and refusing it gives a caller nothing to act on."""
    window = resolve_window(since=datetime(2026, 8, 1, 0, 0), now=NOW)
    assert window.since == datetime(2026, 8, 1, tzinfo=UTC)


def test_a_backwards_window_is_refused() -> None:
    with pytest.raises(ValidationError):
        resolve_window(since=NOW, until=NOW - timedelta(days=1))


def test_an_empty_window_is_refused() -> None:
    """`since == until` is a half-open range containing nothing, which is never
    what a caller meant."""
    with pytest.raises(ValidationError):
        resolve_window(since=NOW, until=NOW)


def test_a_window_wider_than_a_year_is_refused() -> None:
    with pytest.raises(ValidationError):
        resolve_window(since=NOW - MAX_WINDOW - timedelta(days=1), until=NOW)


def _total(event_type: UsageEventType, quantity: int) -> UsageTotal:
    return UsageTotal(
        event_type=event_type,
        unit=unit_for(event_type),
        quantity=quantity,
        events=1,
    )


def test_totals_fold_into_the_named_counters() -> None:
    window = UsageWindow(since=NOW - DEFAULT_WINDOW, until=NOW)
    summary = summarise(
        [
            _total(UsageEventType.WHATSAPP_MESSAGE_RECEIVED, 12),
            _total(UsageEventType.AI_INPUT_TOKEN, 900),
            _total(UsageEventType.AI_OUTPUT_TOKEN, 100),
        ],
        window=window,
    )
    assert summary.messages_received == 12
    assert summary.input_tokens == 900
    assert summary.output_tokens == 100
    assert summary.total_tokens == 1000
    # A meter nothing was recorded for reads as zero, not as absent.
    assert summary.campaign_messages == 0


def test_the_unabridged_totals_survive_the_fold() -> None:
    """A meter added later is visible before anything is renamed to carry it."""
    window = UsageWindow(since=NOW - DEFAULT_WINDOW, until=NOW)
    totals = [_total(UsageEventType.RAG_QUERY, 4)]
    assert summarise(totals, window=window).totals == tuple(totals)


def test_cached_and_reasoning_tokens_are_read_from_the_usage_details() -> None:
    from app.shared.openai.types import TokenUsage

    usage = TokenUsage.from_payload(
        {
            "input_tokens": 1200,
            "output_tokens": 300,
            "total_tokens": 1500,
            "input_tokens_details": {"cached_tokens": 1024},
            "output_tokens_details": {"reasoning_tokens": 128},
        }
    )
    assert (usage.cached_input_tokens, usage.reasoning_tokens) == (1024, 128)
    # Optional, as the provider documents them: absent or unusable is zero.
    bare = TokenUsage.from_payload({"input_tokens": 5, "output_tokens": 1, "total_tokens": 6})
    assert (bare.cached_input_tokens, bare.reasoning_tokens) == (0, 0)
    odd = TokenUsage.from_payload(
        {
            "input_tokens": 5,
            "input_tokens_details": {"cached_tokens": -3},
            "output_tokens_details": "x",
        }
    )
    assert (odd.cached_input_tokens, odd.reasoning_tokens) == (0, 0)


def test_the_repository_names_the_knowledge_tool_as_the_registry_does() -> None:
    from app.modules.agents import tool_names as registry
    from app.modules.rag import repository as knowledge_repository

    assert knowledge_repository.SEARCH_KNOWLEDGE_TOOL == registry.SEARCH_KNOWLEDGE_TOOL
