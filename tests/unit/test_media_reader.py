"""Turning stored bytes into text.

Both providers are driven through `httpx.MockTransport`, so the requests that
would go to OpenAI are asserted rather than sent. What is worth pinning down
here is the shape of those requests - a data URL rather than a link, a filename
derived from the mime type rather than from the customer - and the difference
between a file that could not be read and one that had nothing in it.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.modules.media.services.media_reader import (
    DocumentBeyondLimitsError,
    MediaReader,
    ReadResult,
    ScannedDocumentError,
    SilentRecordingError,
)
from app.shared.documents import extraction
from app.shared.documents.extraction import UnreadableDocumentError
from app.shared.documents.limits import MAX_PDF_BYTES
from app.shared.exceptions import ExternalServiceError
from app.shared.openai.client import ResponsesClient
from app.shared.openai.transcription import TranscriptionClient
from tests.pdf_fixtures import (
    POISON_PDF_CLASSES,
    amplifying_pdf,
    failing_parser_child,
    paged_pdf,
    poison_pdf,
)

PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _responses(handler: Callable[[httpx.Request], httpx.Response]) -> ResponsesClient:
    transport = httpx.MockTransport(handler)
    return ResponsesClient(
        http=httpx.AsyncClient(transport=transport),
        api_key="test-key",
        max_attempts=1,
    )


def _transcription(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    model: str = "gpt-4o-mini-transcribe",
) -> TranscriptionClient:
    transport = httpx.MockTransport(handler)
    return TranscriptionClient(
        http=httpx.AsyncClient(transport=transport),
        api_key="test-key",
        model=model,
        max_attempts=1,
    )


def _reply(text: str) -> dict[str, Any]:
    return {
        "id": "resp_1",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text}],
            }
        ],
        "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
    }


async def test_an_image_is_described() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_reply("A blue sofa with a price tag reading 4,500 EGP."))

    reader = MediaReader(responses=_responses(handler))
    result = await reader.read(content=PIXEL, mime_type="image/png")

    assert "4,500 EGP" in result.transcript
    assert result.method == "vision"


async def test_an_image_is_sent_as_a_data_url_not_a_link() -> None:
    """The alternative would put every customer's attachment behind a URL.

    That is a far wider exposure than handing the bytes to one request, so the
    image travels inline and nothing has to be publicly reachable.
    """
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.read()))
        return httpx.Response(200, json=_reply("A photograph."))

    await MediaReader(responses=_responses(handler)).read(content=PIXEL, mime_type="image/png")

    content = captured[0]["input"][0]["content"]
    parts = {part["type"] for part in content}
    assert parts == {"input_text", "input_image"}

    image = next(part for part in content if part["type"] == "input_image")
    assert image["image_url"].startswith("data:image/png;base64,")


async def test_a_model_that_says_nothing_is_an_error_not_an_empty_description() -> None:
    """Inventing a description would be worse than reporting the failure."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_reply("   "))

    with pytest.raises(ExternalServiceError):
        await MediaReader(responses=_responses(handler)).read(content=PIXEL, mime_type="image/jpeg")


async def test_a_voice_note_is_transcribed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"text": "ممكن اعرف السعر؟", "language": "arabic"})

    result = await MediaReader(transcription=_transcription(handler)).read(
        content=b"ogg-bytes",
        mime_type="audio/ogg",
    )

    assert result.transcript == "ممكن اعرف السعر؟"
    assert result.method == "transcription"


async def test_the_upload_filename_comes_from_the_type_not_the_customer() -> None:
    """The provider needs a filename to infer the container format.

    Reusing the one the customer's phone sent would let an attacker choose it,
    so it is derived from the mime type instead.
    """
    captured: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.read())
        return httpx.Response(200, json={"text": "hello"})

    await MediaReader(transcription=_transcription(handler)).read(
        content=b"mp3-bytes",
        mime_type="audio/mpeg",
    )

    assert b'filename="audio.mp3"' in captured[0]


async def test_no_language_is_forced_on_the_transcription() -> None:
    """Customers switch between Arabic and English inside one sentence.

    Pinning a language makes the other half come back as nonsense rather than
    as a translation, so the hint is left unset.
    """
    captured: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.read())
        return httpx.Response(200, json={"text": "hello"})

    await MediaReader(transcription=_transcription(handler)).read(
        content=b"ogg", mime_type="audio/ogg"
    )

    assert b'name="language"' not in captured[0]


async def test_silence_is_a_decision_not_a_failure() -> None:
    """The file was opened and there was nothing in it. Retrying finds the same."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"text": "   "})

    with pytest.raises(SilentRecordingError):
        await MediaReader(transcription=_transcription(handler)).read(
            content=b"ogg", mime_type="audio/ogg"
        )


async def test_a_plain_text_document_is_read_without_a_provider() -> None:
    result = await MediaReader().read(
        content=b"the warranty lasts two years", mime_type="text/plain"
    )

    assert result.transcript == "the warranty lasts two years"
    assert result.method == "extraction"


async def test_a_document_with_no_text_layer_is_a_decision() -> None:
    from tests.unit.test_extraction import _blank_pdf

    with pytest.raises(ScannedDocumentError):
        await MediaReader().read(content=_blank_pdf(), mime_type="application/pdf")


async def test_an_unsupported_type_is_refused() -> None:
    with pytest.raises(UnreadableDocumentError):
        await MediaReader().read(content=b"...", mime_type="application/zip")


async def test_reading_an_image_without_a_client_configured_fails_clearly() -> None:
    """A worker running documents alone should not need an API key.

    It should also not silently return nothing when handed an image.
    """
    with pytest.raises(ExternalServiceError):
        await MediaReader().read(content=PIXEL, mime_type="image/png")


def test_can_read_matches_what_read_accepts() -> None:
    reader = MediaReader()
    for mime_type in ("image/jpeg", "audio/ogg", "application/pdf", "text/plain"):
        assert reader.can_read(mime_type)
    for absent in ("application/zip", "video/mp4", ""):
        assert not reader.can_read(absent)
    assert not reader.can_read(None)


# ------------------------------------------------ the bounded parser (MEDIA-02/03)


@pytest.mark.parametrize("escape_class", POISON_PDF_CLASSES)
async def test_a_parser_exception_is_unreadable_and_never_reaches_this_process(
    escape_class: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The five classes that escaped the old in-process catch list, raised by
    the parser inside the real child. Some the child catches and some crash
    it; here every one is the same fixed refusal."""
    monkeypatch.setattr(extraction, "CHILD_SCRIPT", failing_parser_child(tmp_path, escape_class))

    with pytest.raises(UnreadableDocumentError) as raised:
        await MediaReader().read(content=paged_pdf(1), mime_type="application/pdf")

    assert escape_class not in str(raised.value)
    # Nothing chained: the parent was told "no answer", never what was raised.
    assert raised.value.__cause__ is None


@pytest.mark.parametrize("escape_class", POISON_PDF_CLASSES)
async def test_an_audit_poison_pdf_is_refused_or_read_and_nothing_else(
    escape_class: str,
) -> None:
    """The audit's fuzz files against the installed `pypdf`. A release that
    has fixed the bug reads the file; one that has not refuses it. Either way
    no exception but the refusal reaches this process."""
    try:
        result = await MediaReader().read(
            content=poison_pdf(escape_class), mime_type="application/pdf"
        )
    except UnreadableDocumentError as refused:
        assert escape_class not in str(refused)
        assert refused.__cause__ is None
    else:
        assert isinstance(result, ReadResult)


async def test_a_pdf_past_the_byte_limit_is_a_decision_without_starting_a_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[object] = []

    async def spawn(*args: object, **kwargs: object) -> object:
        started.append(args)
        raise AssertionError("no parser process should start")

    monkeypatch.setattr("asyncio.create_subprocess_exec", spawn)
    oversized = b"%PDF-1.4" + b"0" * (MAX_PDF_BYTES + 1)

    with pytest.raises(DocumentBeyondLimitsError) as raised:
        await MediaReader().read(content=oversized, mime_type="application/pdf")

    assert started == []
    assert raised.value.message == DocumentBeyondLimitsError.message


async def test_a_pdf_that_expands_past_the_text_limit_is_a_decision() -> None:
    with pytest.raises(DocumentBeyondLimitsError):
        await MediaReader().read(content=amplifying_pdf(4), mime_type="application/pdf")


async def test_a_pdf_is_read_in_a_child_process_not_on_this_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Restoring an in-process parse would not spawn anything, and this fails."""
    import asyncio

    spawned: list[tuple[object, ...]] = []
    real = asyncio.create_subprocess_exec

    async def spy(*args: object, **kwargs: object) -> object:
        spawned.append(args)
        return await real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    from tests.unit.test_extraction import _pdf_with_text

    result = await MediaReader().read(
        content=_pdf_with_text("Quote 4500 EGP"), mime_type="application/pdf"
    )

    assert "Quote 4500 EGP" in result.transcript
    assert len(spawned) == 1
    assert str(spawned[0][1]).endswith("pdf_extract_child.py")
