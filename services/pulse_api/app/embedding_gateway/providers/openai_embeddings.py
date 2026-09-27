"""OpenAI embedding adapter.

The only module in Pulse that knows this provider exists. Implemented directly
against the HTTP API with ``httpx`` rather than a vendor SDK, for the same
reason as the Claude adapter: the translation has to be written either way, and
doing it here means no vendor type exists in the process at all.

Endpoint: ``POST https://api.openai.com/v1/embeddings`` with
``{"model": ..., "input": [...], "dimensions": ...}``, returning
``{"data": [{"index": n, "embedding": [...]}], "usage": {...}}``.

Two details the code depends on:

**``index`` is authoritative, not array position.** The response is documented
to carry an index per item; sorting by it rather than trusting arrival order is
what stops a reordered response attaching the wrong vector to the wrong memory.

**``dimensions`` is requested explicitly.** ``text-embedding-3-small`` natively
returns 1536, which is what the column expects, but stating it makes the
contract with the schema explicit rather than incidental — and the returned
width is checked regardless.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Final

import httpx

from app.common.config import Settings
from app.embedding_gateway.contracts import (
    CANONICAL_MODEL,
    Embedding,
    EmbeddingBatch,
    EmbeddingCapabilities,
    EmbeddingUnavailableReason,
)
from app.embedding_gateway.errors import EmbeddingUnavailableError

API_BASE: Final = "https://api.openai.com"
EMBEDDINGS_PATH: Final = "/v1/embeddings"

#: The provider accepts large batches; Pulse caps lower so one failure loses
#: less work and a retry stays cheap.
MAX_BATCH_SIZE: Final = 64

#: Roughly the model's 8191-token ceiling in characters, with headroom.
MAX_INPUT_CHARACTERS: Final = 24_000

#: ``error.code`` / ``error.type`` values the provider sends with a 429 that
#: no retry can fix: the account, not the request rate, is the problem.
#: Anything else on a 429 is a rate limit and is retried.
_QUOTA_CODES: Final[frozenset[str]] = frozenset(
    {
        "insufficient_quota",
        "billing_hard_limit_reached",
        "billing_not_active",
        "credit_balance_exhausted",
        "project_spend_limit_exceeded",
        "organization_spend_limit_exceeded",
    }
)

#: The only shape of provider error code that is ever echoed into a detail:
#: a short snake_case token. A message, a body or anything with spaces is not.
_ERROR_CODE: Final = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

_STATUS_REASONS: Final[dict[int, tuple[EmbeddingUnavailableReason, bool]]] = {
    400: (EmbeddingUnavailableReason.PROVIDER_ERROR, False),
    401: (EmbeddingUnavailableReason.NOT_CONFIGURED, False),
    403: (EmbeddingUnavailableReason.NOT_CONFIGURED, False),
    404: (EmbeddingUnavailableReason.PROVIDER_ERROR, False),
    413: (EmbeddingUnavailableReason.INPUT_TOO_LARGE, False),
    429: (EmbeddingUnavailableReason.RATE_LIMITED, True),
    500: (EmbeddingUnavailableReason.PROVIDER_ERROR, True),
    502: (EmbeddingUnavailableReason.PROVIDER_ERROR, True),
    503: (EmbeddingUnavailableReason.PROVIDER_ERROR, True),
}


class OpenAIEmbeddingAdapter:
    """OpenAI embeddings behind the Pulse adapter interface."""

    provider_id = "openai"

    __slots__ = ("_api_key", "_client", "_dimensions", "_model_id", "_timeout")

    def __init__(
        self, settings: Settings, *, client: httpx.AsyncClient | None = None
    ) -> None:
        key = settings.openai_api_key
        self._api_key = key.get_secret_value() if key is not None else ""
        self._model_id = settings.embedding_model.strip() or CANONICAL_MODEL
        self._dimensions = int(settings.embedding_dimensions)
        self._timeout = float(settings.embedding_timeout_seconds)
        self._client = client

    # ------------------------------------------------------------------
    @property
    def is_configured(self) -> bool:
        return bool(self._api_key and self._model_id and self._dimensions > 0)

    def capabilities(self) -> EmbeddingCapabilities:
        return EmbeddingCapabilities(
            provider_id=self.provider_id,
            model_id=self._model_id,
            dimensions=self._dimensions,
            max_batch_size=MAX_BATCH_SIZE,
            max_input_characters=MAX_INPUT_CHARACTERS,
        )

    async def health(self) -> bool:
        if not self.is_configured:
            return False
        try:
            await self.embed(["ping"])
        except EmbeddingUnavailableError:
            return False
        return True

    # ------------------------------------------------------------------
    async def embed(self, texts: Sequence[str]) -> EmbeddingBatch:
        """Embed a batch, preserving input order."""
        self._require_configuration()

        if not texts:
            raise EmbeddingUnavailableError.of(
                EmbeddingUnavailableReason.PROVIDER_ERROR,
                "No input supplied.",
                retryable=False,
            )
        if len(texts) > MAX_BATCH_SIZE:
            raise EmbeddingUnavailableError.of(
                EmbeddingUnavailableReason.INPUT_TOO_LARGE,
                f"Batch of {len(texts)} exceeds the limit of {MAX_BATCH_SIZE}.",
                retryable=False,
            )
        for text in texts:
            if len(text) > MAX_INPUT_CHARACTERS:
                raise EmbeddingUnavailableError.of(
                    EmbeddingUnavailableReason.INPUT_TOO_LARGE,
                    "An input exceeds the model's context.",
                    retryable=False,
                )

        document = await self._post(
            {
                "model": self._model_id,
                "input": list(texts),
                "dimensions": self._dimensions,
            }
        )
        return self._to_batch(document, expected=len(texts))

    # ------------------------------------------------------------------
    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        client = self._client or httpx.AsyncClient(timeout=self._timeout)
        owns_client = self._client is None
        try:
            response = await client.post(
                f"{API_BASE}{EMBEDDINGS_PATH}",
                json=payload,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "content-type": "application/json",
                },
            )
        except httpx.TimeoutException as exc:
            raise EmbeddingUnavailableError.of(
                EmbeddingUnavailableReason.TIMEOUT, "Request timed out.", retryable=True
            ) from exc
        except httpx.HTTPError as exc:
            raise EmbeddingUnavailableError.of(
                EmbeddingUnavailableReason.PROVIDER_ERROR,
                f"Transport failure: {type(exc).__name__}",
                retryable=True,
            ) from exc
        finally:
            if owns_client:
                await client.aclose()

        if response.status_code >= 400:
            raise self._status_error(response.status_code, _error_code(response))

        try:
            document = response.json()
        except ValueError as exc:
            raise EmbeddingUnavailableError.of(
                EmbeddingUnavailableReason.INVALID_RESPONSE,
                "Response body was not JSON.",
                retryable=True,
            ) from exc

        if not isinstance(document, dict):
            raise EmbeddingUnavailableError.of(
                EmbeddingUnavailableReason.INVALID_RESPONSE,
                "Response body was not an object.",
                retryable=True,
            )
        return document

    def _to_batch(self, document: dict[str, Any], *, expected: int) -> EmbeddingBatch:
        raw_items = document.get("data")
        if not isinstance(raw_items, list) or len(raw_items) != expected:
            raise EmbeddingUnavailableError.of(
                EmbeddingUnavailableReason.INVALID_RESPONSE,
                f"Expected {expected} embeddings.",
                retryable=True,
            )

        # Order by the provider's index rather than arrival order: the caller
        # matches vectors to memories positionally.
        ordered = sorted(
            raw_items,
            key=lambda item: item.get("index", 0) if isinstance(item, dict) else 0,
        )

        embeddings: list[Embedding] = []
        for item in ordered:
            values = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(values, list) or not values:
                raise EmbeddingUnavailableError.of(
                    EmbeddingUnavailableReason.INVALID_RESPONSE,
                    "An embedding was missing from the response.",
                    retryable=True,
                )
            if len(values) != self._dimensions:
                # Never pad or truncate. The column is a fixed width and a
                # wrong-width vector corrupts it.
                raise EmbeddingUnavailableError.of(
                    EmbeddingUnavailableReason.DIMENSION_MISMATCH,
                    f"Provider returned {len(values)} dimensions, "
                    f"expected {self._dimensions}.",
                    retryable=False,
                )
            embeddings.append(
                Embedding(
                    values=tuple(float(value) for value in values),
                    model_id=str(document.get("model") or self._model_id),
                )
            )

        usage = document.get("usage") or {}
        return EmbeddingBatch(
            embeddings=tuple(embeddings),
            model_id=str(document.get("model") or self._model_id),
            input_tokens=int(usage.get("prompt_tokens") or 0),
        )

    def _status_error(
        self, status_code: int, error_code: str | None = None
    ) -> EmbeddingUnavailableError:
        """Map a status without echoing the provider's body.

        ``error_code`` is the provider's own vocabulary token, already checked
        against :data:`_ERROR_CODE`; it is the one fragment of the body that
        reaches a detail. It matters for 429, which the provider uses both for
        "slow down" and for "no credit": the first is retried, the second is
        not, and telling them apart is what lets an indexing backlog stop
        hammering a dead account.
        """
        reason, retryable = _STATUS_REASONS.get(
            status_code,
            (EmbeddingUnavailableReason.PROVIDER_ERROR, status_code >= 500),
        )
        if status_code == 429 and error_code in _QUOTA_CODES:
            reason, retryable = EmbeddingUnavailableReason.QUOTA_EXHAUSTED, False
        detail = f"Provider returned HTTP {status_code}"
        if error_code:
            detail += f" ({error_code})"
        return EmbeddingUnavailableError.of(reason, detail + ".", retryable=retryable)

    def _require_configuration(self) -> None:
        if not self._api_key:
            raise EmbeddingUnavailableError.of(
                EmbeddingUnavailableReason.NOT_CONFIGURED,
                "OPENAI_API_KEY is not set.",
                retryable=False,
            )
        if self._dimensions <= 0:
            raise EmbeddingUnavailableError.of(
                EmbeddingUnavailableReason.NOT_CONFIGURED,
                "EMBEDDING_DIMENSIONS is not set.",
                retryable=False,
            )


def _error_code(response: httpx.Response) -> str | None:
    """The provider's ``error.code`` (or ``error.type``) from an error body.

    Best effort and deliberately narrow: only a short snake_case token is
    returned, so a message, a request id or anything resembling a credential
    can never travel out of the body on this path. Any failure to parse is
    simply "no code".
    """
    try:
        document = response.json()
    except ValueError:
        return None
    error = document.get("error") if isinstance(document, dict) else None
    if not isinstance(error, dict):
        return None
    for field in ("code", "type"):
        value = error.get(field)
        if isinstance(value, str) and _ERROR_CODE.match(value):
            return value
    return None


__all__ = ["MAX_BATCH_SIZE", "MAX_INPUT_CHARACTERS", "OpenAIEmbeddingAdapter"]
