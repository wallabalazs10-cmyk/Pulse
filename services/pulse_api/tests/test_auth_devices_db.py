"""Device and profile persistence against a real database (TASK 04).

Exercises the parts of authentication that only PostgreSQL can prove: that
device and profile writes obey row level security, that revocation actually
removes the record, and that one user cannot reach another's devices even
holding the id.

Requires ``TEST_DATABASE_URL``; skips entirely without it. The schema is
prepared by the same helpers the row level security matrix uses.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from app.auth.devices import DeviceRegistry, ProfileRegistry
from app.auth.errors import DeviceNotRegisteredError
from app.common.config import Settings
from app.common.database import Database
from tests.test_rls_policies import _apply_migrations

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_DSN,
    reason="TEST_DATABASE_URL is not set; database-backed auth tests skipped",
)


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


async def _new_user(database: Database) -> UUID:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        await ProfileRegistry(session).ensure_exists(locale="hu")
    return user_id


async def test_profile_is_created_on_first_contact(database: Database) -> None:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        created = await ProfileRegistry(session).ensure_exists(locale="hu")
        assert created is True
        assert await session.fetchval("select count(*) from profiles") == 1


async def test_profile_creation_is_idempotent(database: Database) -> None:
    user_id = uuid4()
    async with database.authenticated_session(user_id) as session:
        assert await ProfileRegistry(session).ensure_exists() is True
        assert await ProfileRegistry(session).ensure_exists() is False


async def test_device_registration_and_listing(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        registry = DeviceRegistry(session)
        device = await registry.register(platform="android", device_name="Pixel")
        devices = await registry.list_devices()

    assert device.platform == "android"
    assert [d.id for d in devices] == [device.id]


async def test_re_registering_refreshes_rather_than_duplicates(
    database: Database,
) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        registry = DeviceRegistry(session)
        first = await registry.register(platform="android", device_name="Pixel")
        again = await registry.register(
            platform="android", device_name="Pixel 8", device_id=first.id
        )
        devices = await registry.list_devices()

    assert again.id == first.id
    assert again.device_name == "Pixel 8"
    assert len(devices) == 1


async def test_revocation_removes_the_device(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        registry = DeviceRegistry(session)
        device = await registry.register(platform="windows")
        await registry.revoke(device.id)

        assert await registry.list_devices() == []
        with pytest.raises(DeviceNotRegisteredError):
            await registry.ensure_device_registered(device.id)


async def test_revoking_twice_reports_not_registered(database: Database) -> None:
    user_id = await _new_user(database)
    async with database.authenticated_session(user_id) as session:
        registry = DeviceRegistry(session)
        device = await registry.register(platform="android")
        await registry.revoke(device.id)
        with pytest.raises(DeviceNotRegisteredError):
            await registry.revoke(device.id)


async def test_user_cannot_revoke_another_users_device(database: Database) -> None:
    owner = await _new_user(database)
    other = await _new_user(database)

    async with database.authenticated_session(owner) as session:
        device = await DeviceRegistry(session).register(platform="android")

    async with database.authenticated_session(other) as session:
        registry = DeviceRegistry(session)
        with pytest.raises(DeviceNotRegisteredError):
            await registry.revoke(device.id)
        assert await registry.list_devices() == []

    async with database.authenticated_session(owner) as session:
        assert len(await DeviceRegistry(session).list_devices()) == 1


async def test_registering_with_another_users_device_id_creates_a_new_device(
    database: Database,
) -> None:
    """Guessing a device id must not let a caller adopt someone else's record."""
    owner = await _new_user(database)
    other = await _new_user(database)

    async with database.authenticated_session(owner) as session:
        victim = await DeviceRegistry(session).register(
            platform="android", device_name="Owner phone"
        )

    async with database.authenticated_session(other) as session:
        adopted = await DeviceRegistry(session).register(
            platform="android", device_name="Attacker", device_id=victim.id
        )

    assert adopted.id != victim.id

    async with database.authenticated_session(owner) as session:
        devices = await DeviceRegistry(session).list_devices()
    assert len(devices) == 1
    assert devices[0].device_name == "Owner phone"


async def test_profile_cannot_be_created_for_another_user(database: Database) -> None:
    """The RLS WITH CHECK binds profiles.id to the authenticated identity."""
    import asyncpg

    caller = uuid4()
    victim = uuid4()
    async with database.authenticated_session(caller) as session:
        with pytest.raises(asyncpg.PostgresError):
            await session.execute(
                "insert into profiles (id, display_name) values ($1, $2)",
                victim,
                "planted",
            )
