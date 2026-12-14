"""PostgreSQL startup and operator upgrades from both historical metadata types."""

import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import asyncpg
import pytest

from server.app.storage.migrations import MigrationError
from server.app.storage.postgres import PostgresStorageBackend


@pytest.fixture
async def database() -> AsyncIterator[str]:
    admin_dsn = os.getenv("COGNITION_TEST_POSTGRES_DSN")
    if not admin_dsn:
        pytest.skip("Set COGNITION_TEST_POSTGRES_DSN to run PostgreSQL upgrade tests")
    name = "upgrade_" + uuid4().hex
    admin = await asyncpg.connect(admin_dsn)
    try:
        await admin.execute(f'CREATE DATABASE "{name}"')
        yield urlunsplit(urlsplit(admin_dsn)._replace(path="/" + name))
    finally:
        try:
            await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally:
            await admin.close()


def upgrade(database: str, revision: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "server.app.cli", "db", "upgrade", "--revision", revision],
        env={
            **os.environ,
            "COGNITION_PERSISTENCE_BACKEND": "postgres",
            "COGNITION_PERSISTENCE_URI": database,
            "COGNITION_DATABASE_URL": "",
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize("column_type", ["json", "jsonb"])
async def test_upgrade_populated_007(database: str, column_type: str, tmp_path: Path) -> None:
    from alembic.script import ScriptDirectory

    from server.app.storage.migrations import get_alembic_config

    head = ScriptDirectory.from_config(get_alembic_config()).get_current_head()
    result = upgrade(database, "007")
    assert result.returncode == 0, result.stdout + result.stderr
    conn = await asyncpg.connect(database)
    backend = PostgresStorageBackend(database, str(tmp_path))
    try:
        # Revision 001 imports current metadata. Restore the pre-008 sessions shape.
        await conn.execute(
            "ALTER TABLE sessions DROP COLUMN idempotency_key, DROP COLUMN request_digest"
        )
        await conn.execute(
            f"ALTER TABLE sessions ALTER COLUMN metadata TYPE {column_type} USING metadata::{column_type}"
        )
        await conn.execute("""
            INSERT INTO sessions(id,workspace_path,thread_id,status,config,scopes,scope_key,metadata,agent_name)
            VALUES ('s1','/workspace','t1','idle','{}','{}','scope','{"idempotency_key":"legacy"}','example'),
                   ('s2','/workspace','t2','idle','{}','{}','scope','{"idempotency_key":42}','example')
        """)
        with pytest.raises(MigrationError, match="007.*cognition db upgrade"):
            await backend.initialize()
        failed = upgrade(database, "head")
        assert failed.returncode and "invalid legacy keys" in failed.stdout + failed.stderr
        assert "s2" in failed.stdout + failed.stderr
        assert await conn.fetchval("SELECT version_num FROM alembic_version") == "007"
        assert not await conn.fetchval("""SELECT EXISTS (SELECT 1 FROM information_schema.columns
            WHERE table_name='sessions' AND column_name='idempotency_key')""")

        await conn.execute("""UPDATE sessions SET metadata='{}' WHERE id='s2'""")
        result = upgrade(database, "head")
        assert result.returncode == 0, result.stdout + result.stderr
        assert await conn.fetchval("SELECT version_num FROM alembic_version") == head
        assert await conn.fetchval("SELECT count(*) FROM sessions") == 2
        assert await conn.fetchval("SELECT idempotency_key FROM sessions WHERE id='s1'") == "legacy"
        assert (
            await conn.fetchval("SELECT pg_typeof(metadata)::text FROM sessions LIMIT 1")
            == column_type
        )
        await backend.initialize()
    finally:
        await backend.close()
        await conn.close()


async def test_bootstrap_only_empty_cognition_schema(database: str, tmp_path: Path) -> None:
    backend = PostgresStorageBackend(database, str(tmp_path))
    conn = await asyncpg.connect(database)
    try:
        await conn.execute("CREATE TABLE sessions (id text PRIMARY KEY)")
        with pytest.raises(MigrationError, match="unversioned"):
            await backend.initialize()
        assert await conn.fetchval("SELECT to_regclass('alembic_version') IS NULL")
        await conn.execute("DROP TABLE sessions")
        await backend.initialize()
        await backend.close()
        rev = await conn.fetchval("SELECT version_num FROM alembic_version")
        assert rev
        await backend.initialize()
        await backend.close()
        await conn.execute("UPDATE alembic_version SET version_num='future'")
        with pytest.raises(MigrationError, match="future"):
            await backend.initialize()
    finally:
        await backend.close()
        await conn.close()


async def test_upgrade_peer_calls_012(database: str, tmp_path: Path) -> None:
    """A legacy peer result belongs to its session but cannot be reused by a task."""
    from server.app.storage.common import effective_scope_key

    result = upgrade(database, "012")
    assert result.returncode == 0, result.stdout + result.stderr
    conn = await asyncpg.connect(database)
    try:
        await conn.execute("""
            DROP TABLE outbound_a2a_calls;
            CREATE TABLE outbound_a2a_calls (
                thread_id VARCHAR(100), tool_call_id VARCHAR(128), message_id VARCHAR(128),
                status VARCHAR(30), external_task_id VARCHAR(200), result_json JSONB,
                created_at TIMESTAMPTZ DEFAULT now(), updated_at TIMESTAMPTZ DEFAULT now(),
                PRIMARY KEY (thread_id, tool_call_id)
            );
            INSERT INTO outbound_a2a_calls(thread_id,tool_call_id,message_id,status,result_json)
            VALUES ('t','call','mid','completed','{"result":"old"}');
        """)
        await conn.execute("""
            INSERT INTO sessions(id,workspace_path,thread_id,status,config,scopes,scope_key,metadata,agent_name)
            VALUES ('s','/workspace','t','idle','{}','{}',$1,'{}','example')
        """, effective_scope_key({}))
    finally:
        await conn.close()
    result = upgrade(database, "head")
    assert result.returncode == 0, result.stdout + result.stderr
    backend = PostgresStorageBackend(database, str(tmp_path))
    await backend.initialize()
    try:
        old = await backend.get_outbound_a2a_call("t", "call")
        assert old and old.task_id is None and old.session_id == "s"
        assert old.result_json == {"result": "old"}
        assert await backend.delete_session("s", {})
        assert await backend.get_outbound_a2a_call("t", "call") is None
    finally:
        await backend.close()
