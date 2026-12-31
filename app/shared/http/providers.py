"""What a route asks for: a client for one provider call, and the file store."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

import httpx
from fastapi import Depends

from app.shared.http.dependencies import SettingsDep
from app.shared.openai.embeddings import build_http_client as build_embeddings_http_client
from app.shared.storage.storage import MediaStorage, build_media_storage


async def get_provider_http() -> AsyncIterator[httpx.AsyncClient]:
    """One request's HTTP client for a provider call; replaced in tests at the transport."""
    async with build_embeddings_http_client() as http:
        yield http


ProviderHttpDep = Annotated[httpx.AsyncClient, Depends(get_provider_http)]


def get_media_storage(settings: SettingsDep) -> MediaStorage:
    """The file store this deployment is configured with.

    Returned as the protocol rather than the concrete class, which is what makes
    the choice between local disk and an object store a line here rather than a
    change in every service that touches a file (ADR-023, ADR-077).

    A deployment that selected `s3` and configured it incompletely never reaches
    this function: `Settings` refuses to construct. That matters more than it
    looks - falling back to local disk on a missing credential would give the
    API and the worker each their own copy on their own container, and every
    download would be a coin toss with nothing anywhere to say why.
    """
    return build_media_storage(settings)


MediaStorageDep = Annotated[MediaStorage, Depends(get_media_storage)]
