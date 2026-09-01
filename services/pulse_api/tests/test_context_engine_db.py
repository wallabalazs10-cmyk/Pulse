"""Context Engine against a real database (TASK 15).

Two things only a database can prove: that context never crosses a user
boundary, and that an unreachable layer degrades visibly instead of looking
empty.

Requires ``TEST_DATABASE_URL``; skips entirely without it.
"""

from __future__ import annotations

import asyncio
import math
import os
import random
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from app.auth.devices import ProfileRegistry
from app.common.config import Settings
from app.common.database import Database
from app.context.contracts import (
    ContextAuthority,
    ContextLayer,
    ContextRequest,
    ContextUnavailableReason,
)
from app.context.engine import ContextEngine
from app.context.resolver import render
from app.conversation.repository import ASSISTANT_ROLE, USER_ROLE, ConversationRepository
from app.embedding_gateway.contracts import Embedding, EmbeddingBatch
from app.embedding_gateway.errors import EmbeddingUnavailableError
from app.embedding_gateway.gateway import EmbeddingGateway
from app.memory.repository import MemoryCategory, MemoryRepository
from app.permissions.capabilities import Capability, PermissionState
from app.permissions.service import PermissionCenter
from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed context tests skipped",
)

DIMS = 1536


@pytest.fixture(scope="module", autouse=True)
def migrated_schema() -> Iterator[None]:
    asyncio.run(_apply_migrations())
    yield


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    db = Database(Settings(_env_file=None, database_url=SecretStr(TEST_DSN)))
    await db.connect(min_size=1, max_size=5)
    try:
        yield db
    finally:
        await db.disconnect()


def unit_vector(seed: int) -> tuple[float, ...]:
    rng = random.Random(seed)
    raw = [rng.gauss(0, 1) for _ in range(DIMS)]
    norm = math.sqrt(sum(v * v for v in raw))
    return tuple(v / norm for v in raw)


def _seed(text: str) -> int:
    return int.from_bytes(text.encode()[:8].ljust(8, b"\0"), "big") % 100_000


class SeededAdapter:
    provider_id = "seeded"
    is_configured = True

    def capabilities(self) -> object:
        from app.embedding_gateway.contracts import EmbeddingCapabilities

        return EmbeddingCapabilities("seeded", "seeded", DIMS)

    async def embed(self, texts: list[str]) -> EmbeddingBatch:
        return EmbeddingBatch(
            embeddings=tuple(
                Embedding(unit_vector(_seed(t)), "seeded") for t in texts
            ),
            model_id="seeded",
        )

    async def health(self) -> bool:
        return True


class BrokenAdapter(SeededAdapter):
    """Stands in for a provider outage."""

    async def embed(self, texts: list[str]) -> EmbeddingBatch:
        from app.embedding_gateway.contracts import EmbeddingUnavailableReason

        raise EmbeddingUnavailableError.of(
            EmbeddingUnavailableReason.PROVIDER_ERROR, "down", retryable=True
        )


def gateway(broken: bool = False) -> EmbeddingGateway:
    adapter = BrokenAdapter() if broken else SeededAdapter()
    return EmbeddingGateway(adapter, dimensions=DIMS)  # type: ignore[arg-type]


async def _user(database: Database, *, memory: bool = True) -> UUID:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await ProfileRegistry(session).ensure_exists()
        if memory:
            await PermissionCenter(session).set_state(
                Capability.LONG_TERM_MEMORY, PermissionState.ALWAYS
            )
    return user_id


async def _conversation(database: Database, user_id: UUID, *turns: str) -> UUID:
    async with database.authenticated_session(user_id) as session:
        repository = ConversationRepository(session)
        conversation = await repository.create(title="Test")
        for index, text in enumerate(turns):
            await repository.append_turn(
                conversation_id=conversation.id,
                role=USER_ROLE if index % 2 == 0 else ASSISTANT_ROLE,
                content=text,
            )
    return conversation.id


async def _memory(database: Database, user_id: UUID, title: str) -> UUID:
    async with database.authenticated_session(user_id) as session:
        memory = await MemoryRepository(session).create(
            category=MemoryCategory.PREFERENCE, title=title
        )
        values = unit_vector(_seed(title))
        await session.execute(
            "update memories set embedding = $1::vector where id = $2",
            "[" + ",".join(f"{v:.7g}" for v in values) + "]",
            memory.id,
        )
    return memory.id


# ---------------------------------------------------------------------------
# Ownership
# ---------------------------------------------------------------------------
async def test_another_users_conversation_yields_no_history(
    database: Database,
) -> None:
    owner = await _user(database)
    other = await _user(database)
    conversation = await _conversation(database, owner, "a secret", "noted")

    async with database.authenticated_session(other) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(conversation_id=conversation)
        )

    assert bundle.by_layer(ContextLayer.RECENT_HISTORY) == ()


async def test_another_users_memory_never_enters_context(
    database: Database,
) -> None:
    owner = await _user(database)
    other = await _user(database)
    await _memory(database, owner, "Their private preference")

    async with database.authenticated_session(other) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(
                query="Their private preference", needs_long_term_memory=True
            )
        )

    texts = [item.text for item in bundle.items]
    assert "Their private preference" not in texts


# ---------------------------------------------------------------------------
# Layered resolution
# ---------------------------------------------------------------------------
async def test_conversation_history_is_authoritative(database: Database) -> None:
    user_id = await _user(database)
    conversation = await _conversation(database, user_id, "I said this", "you replied")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(conversation_id=conversation)
        )

    history = bundle.by_layer(ContextLayer.RECENT_HISTORY)
    assert len(history) == 2
    assert all(item.authority is ContextAuthority.AUTHORITATIVE for item in history)


async def test_history_is_ordered_oldest_first(database: Database) -> None:
    """A model reads a conversation forwards."""
    user_id = await _user(database)
    conversation = await _conversation(database, user_id, "first", "second", "third")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(conversation_id=conversation)
        )

    texts = [item.text for item in bundle.by_layer(ContextLayer.RECENT_HISTORY)]
    assert "first" in texts[0]
    assert "third" in texts[-1]


async def test_memory_is_recalled_not_authoritative(database: Database) -> None:
    user_id = await _user(database)
    await _memory(database, user_id, "Prefers tea")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(query="Prefers tea", needs_long_term_memory=True)
        )

    recalled = bundle.by_layer(ContextLayer.LONG_TERM_MEMORY)
    assert recalled
    assert all(item.authority is ContextAuthority.RECALLED for item in recalled)


async def test_memory_is_not_queried_unless_required(database: Database) -> None:
    """v0.2 §10: retrieve only when long-term information is needed."""
    user_id = await _user(database)
    await _memory(database, user_id, "Prefers tea")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(query="tea", needs_long_term_memory=False)
        )

    layer = next(
        result
        for result in bundle.layers
        if result.layer is ContextLayer.LONG_TERM_MEMORY
    )
    assert layer.unavailable is ContextUnavailableReason.NOT_REQUESTED
    assert layer.items == ()


async def test_a_broken_provider_does_not_prevent_retrieval_being_skipped(
    database: Database,
) -> None:
    """No query means no embedding call, so an outage is irrelevant."""
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway(broken=True)).resolve(
            ContextRequest(needs_long_term_memory=False)
        )

    assert bundle.degraded is False


# ---------------------------------------------------------------------------
# Degradation
# ---------------------------------------------------------------------------
async def test_denied_permission_degrades_visibly(database: Database) -> None:
    """"No memories" and "memory switched off" must not look alike."""
    user_id = await _user(database, memory=False)

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(query="anything", needs_long_term_memory=True)
        )

    layer = next(
        r for r in bundle.layers if r.layer is ContextLayer.LONG_TERM_MEMORY
    )
    assert layer.unavailable is ContextUnavailableReason.PERMISSION_DENIED
    assert bundle.degraded is True


async def test_an_unavailable_provider_degrades_visibly(database: Database) -> None:
    user_id = await _user(database)
    await _memory(database, user_id, "Prefers tea")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway(broken=True)).resolve(
            ContextRequest(query="tea", needs_long_term_memory=True)
        )

    layer = next(
        r for r in bundle.layers if r.layer is ContextLayer.LONG_TERM_MEMORY
    )
    assert layer.unavailable is ContextUnavailableReason.RETRIEVAL_UNAVAILABLE
    assert bundle.degraded is True


async def test_degradation_does_not_lose_the_conversation(
    database: Database,
) -> None:
    """An answer from the conversation alone beats no answer."""
    user_id = await _user(database)
    conversation = await _conversation(database, user_id, "I said this")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway(broken=True)).resolve(
            ContextRequest(
                conversation_id=conversation,
                query="tea",
                needs_long_term_memory=True,
            )
        )

    assert bundle.degraded is True
    assert bundle.by_layer(ContextLayer.RECENT_HISTORY)


async def test_the_external_layer_reports_not_implemented(
    database: Database,
) -> None:
    """Legible absence rather than a user who looks to have nothing connected."""
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(ContextRequest())

    layer = next(r for r in bundle.layers if r.layer is ContextLayer.EXTERNAL)
    assert layer.unavailable is ContextUnavailableReason.NOT_IMPLEMENTED
    assert bundle.degraded is False


# ---------------------------------------------------------------------------
# Reliability and explainability
# ---------------------------------------------------------------------------
async def test_no_context_means_no_reliable_context(database: Database) -> None:
    """v0.1 §3: with nothing reliable, ask rather than guess."""
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(ContextRequest())

    assert bundle.has_reliable_context is False


async def test_recalled_memory_alone_is_not_reliable_context(
    database: Database,
) -> None:
    """Answering a follow-up purely from an old memory is the guess v0.1 §3 warns of."""
    user_id = await _user(database)
    await _memory(database, user_id, "Prefers tea")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(query="Prefers tea", needs_long_term_memory=True)
        )

    assert bundle.recalled
    assert bundle.has_reliable_context is False


async def test_the_bundle_explains_its_sources(database: Database) -> None:
    """v0.1 §4 and v0.2 §11."""
    user_id = await _user(database)
    conversation = await _conversation(database, user_id, "hello")
    await _memory(database, user_id, "Prefers tea")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(
                conversation_id=conversation,
                query="Prefers tea",
                needs_long_term_memory=True,
            )
        )

    explanation = " ".join(bundle.explain())
    assert "RECENT_HISTORY" in explanation
    assert "LONG_TERM_MEMORY" in explanation


async def test_every_item_carries_its_source(database: Database) -> None:
    user_id = await _user(database)
    conversation = await _conversation(database, user_id, "hello")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(conversation_id=conversation)
        )

    assert all(item.source_id is not None for item in bundle.items)


# ---------------------------------------------------------------------------
# Rendering for the Brain
# ---------------------------------------------------------------------------
async def test_rendered_context_labels_recalled_material(
    database: Database,
) -> None:
    """Unlabelled, a model treats a six-week-old memory as present fact."""
    user_id = await _user(database)
    conversation = await _conversation(database, user_id, "hello")
    await _memory(database, user_id, "Prefers tea")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(
                conversation_id=conversation,
                query="Prefers tea",
                needs_long_term_memory=True,
            )
        )

    text = render(bundle)
    assert text is not None
    assert "remembers" in text.lower()
    assert "may be out of date" in text.lower()


async def test_rendering_an_empty_bundle_returns_none(database: Database) -> None:
    """"No context" must be distinguishable from "context that was blank"."""
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(ContextRequest())

    assert render(bundle) is None


async def test_degradation_is_stated_in_the_rendered_text(
    database: Database,
) -> None:
    """A model that knows context is missing can hedge instead of asserting."""
    user_id = await _user(database)
    conversation = await _conversation(database, user_id, "hello")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway(broken=True)).resolve(
            ContextRequest(
                conversation_id=conversation,
                query="tea",
                needs_long_term_memory=True,
            )
        )

    text = render(bundle)
    assert text is not None
    assert "could not be retrieved" in text


# ---------------------------------------------------------------------------
# Budget and determinism
# ---------------------------------------------------------------------------
async def test_context_stays_within_budget(database: Database) -> None:
    user_id = await _user(database)
    conversation = await _conversation(
        database, user_id, *[f"turn {i} " + "x" * 400 for i in range(30)]
    )

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(conversation_id=conversation, budget_tokens=300)
        )

    assert bundle.total_tokens <= 300
    assert bundle.budget_tokens == 300


async def test_resolution_is_deterministic(database: Database) -> None:
    user_id = await _user(database)
    conversation = await _conversation(database, user_id, "one", "two", "three")

    async with database.authenticated_session(user_id) as session:
        engine = ContextEngine(session, gateway())
        first = await engine.resolve(ContextRequest(conversation_id=conversation))
        second = await engine.resolve(ContextRequest(conversation_id=conversation))

    assert [i.source_id for i in first.items] == [i.source_id for i in second.items]


async def test_resolving_context_writes_nothing(database: Database) -> None:
    """Master §12: temporary context must not become long-term knowledge."""
    user_id = await _user(database)
    conversation = await _conversation(database, user_id, "hello")

    async with database.authenticated_session(user_id) as session:
        before = await MemoryRepository(session).count(include_deleted=True)
        await ContextEngine(session, gateway()).resolve(
            ContextRequest(
                conversation_id=conversation,
                query="hello",
                needs_long_term_memory=True,
            )
        )
        after = await MemoryRepository(session).count(include_deleted=True)

    assert before == after


# ---------------------------------------------------------------------------
# The twelve explicit requirements, covered individually
# ---------------------------------------------------------------------------
async def test_req04_denied_permission_injects_no_memory_item(
    database: Database,
) -> None:
    """Requirement 4: denial prevents unauthorized context *injection*.

    Stronger than checking the layer reports denied -- this asserts no memory
    item reaches ``bundle.items`` at all, which is what would actually be sent
    to a model.
    """
    user_id = await _user(database, memory=False)
    await _memory(database, user_id, "Prefers tea")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(
                current_message="what do I like?",
                query="Prefers tea",
                needs_long_term_memory=True,
            )
        )

    assert bundle.by_layer(ContextLayer.LONG_TERM_MEMORY) == ()
    assert all(item.layer is not ContextLayer.LONG_TERM_MEMORY for item in bundle.items)
    assert "Prefers tea" not in (render(bundle) or "")


async def test_req10_truncation_never_removes_the_current_turn(
    database: Database,
) -> None:
    """Requirement 10, against the database rather than in isolation."""
    user_id = await _user(database)
    conversation = await _conversation(
        database, user_id, *[f"turn {i} " + "x" * 600 for i in range(20)]
    )
    await _memory(database, user_id, "Prefers tea")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(
                conversation_id=conversation,
                current_message="What did I want to buy?",
                query="Prefers tea",
                needs_long_term_memory=True,
                budget_tokens=60,
            )
        )

    current = bundle.by_layer(ContextLayer.ACTIVE_CONVERSATION)
    assert len(current) == 1
    assert current[0].text == "What did I want to buy?"


async def test_req11_a_failed_retrieval_is_distinguishable_from_having_no_memories(
    database: Database,
) -> None:
    """Requirement 11, tested as the contrast that actually matters.

    Both cases produce zero memory items. Only the reason separates
    "retrieval broke" from "this user genuinely has nothing", and answering as
    though the second were true when the first is would misinform the user
    about their own data.
    """
    has_memories = await _user(database)
    await _memory(database, has_memories, "Prefers tea")
    has_none = await _user(database)

    async with database.authenticated_session(has_memories) as session:
        broken = await ContextEngine(session, gateway(broken=True)).resolve(
            ContextRequest(query="tea", needs_long_term_memory=True)
        )

    async with database.authenticated_session(has_none) as session:
        empty = await ContextEngine(session, gateway()).resolve(
            ContextRequest(query="tea", needs_long_term_memory=True)
        )

    broken_layer = next(
        r for r in broken.layers if r.layer is ContextLayer.LONG_TERM_MEMORY
    )
    empty_layer = next(
        r for r in empty.layers if r.layer is ContextLayer.LONG_TERM_MEMORY
    )

    # Identical observable content...
    assert broken_layer.items == ()
    assert empty_layer.items == ()

    # ...but never confusable.
    assert broken_layer.unavailable is ContextUnavailableReason.RETRIEVAL_UNAVAILABLE
    assert broken.degraded is True
    assert empty_layer.unavailable is None
    assert empty.degraded is False


async def test_req12_context_uses_no_service_role_shortcut() -> None:
    """Requirement 12, checked structurally.

    Retrieval must run under the caller's RLS-scoped session. A privileged
    session would bypass row level security and make every ownership test in
    this file meaningless.
    """
    import ast
    from pathlib import Path

    context_package = Path(__file__).resolve().parents[1] / "app" / "context"
    offences: list[str] = []

    for path in context_package.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in (
                "privileged_session",
                "service_role",
            ):
                offences.append(f"{path.name}:{node.attr}")
        if "SUPABASE_SERVICE_ROLE" in source:
            offences.append(f"{path.name}:SUPABASE_SERVICE_ROLE")

    assert offences == []


async def test_req08_retrieval_never_gains_conversation_authority(
    database: Database,
) -> None:
    """Requirement 8, asserted on a bundle containing both kinds at once."""
    user_id = await _user(database)
    conversation = await _conversation(database, user_id, "I said this out loud")
    await _memory(database, user_id, "Prefers tea")

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(
                conversation_id=conversation,
                current_message="and this",
                query="Prefers tea",
                needs_long_term_memory=True,
            )
        )

    for item in bundle.items:
        expected = (
            ContextAuthority.RECALLED
            if item.layer is ContextLayer.LONG_TERM_MEMORY
            else ContextAuthority.AUTHORITATIVE
        )
        assert item.authority is expected

    assert bundle.recalled
    assert bundle.authoritative
    assert set(bundle.recalled).isdisjoint(bundle.authoritative)


async def test_req09_budget_overflow_is_deterministic(database: Database) -> None:
    """Requirement 9: the same overflow drops the same items every time."""
    user_id = await _user(database)
    conversation = await _conversation(
        database, user_id, *[f"turn {i} " + "y" * 400 for i in range(25)]
    )

    async with database.authenticated_session(user_id) as session:
        engine = ContextEngine(session, gateway())
        request = ContextRequest(
            conversation_id=conversation,
            current_message="now",
            budget_tokens=200,
        )
        first = await engine.resolve(request)
        second = await engine.resolve(request)
        third = await engine.resolve(request)

    signatures = {
        tuple(str(item.source_id) for item in bundle.items)
        for bundle in (first, second, third)
    }
    assert len(signatures) == 1
    assert first.total_tokens <= 200


async def test_the_active_layer_reports_absence_when_no_message_is_given(
    database: Database,
) -> None:
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(ContextRequest())

    layer = next(
        r for r in bundle.layers if r.layer is ContextLayer.ACTIVE_CONVERSATION
    )
    assert layer.unavailable is ContextUnavailableReason.NOT_REQUESTED
    assert bundle.degraded is False


async def test_the_current_message_makes_context_reliable(
    database: Database,
) -> None:
    """v0.1 §3: with something authoritative present, Pulse need not ask."""
    user_id = await _user(database)

    async with database.authenticated_session(user_id) as session:
        bundle = await ContextEngine(session, gateway()).resolve(
            ContextRequest(current_message="What did I want to buy?")
        )

    assert bundle.has_reliable_context is True
    assert bundle.by_layer(ContextLayer.ACTIVE_CONVERSATION)
