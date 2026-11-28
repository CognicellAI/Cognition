"""Encrypted, exact-scope persistence for the upstream MCP OAuth client."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Mapping
from typing import Any, Protocol

from cryptography.fernet import Fernet, InvalidToken
from mcp.client.auth import TokenStorage
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import SecretStr, ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from server.app.storage.schema import mcp_handoffs, mcp_oauth_state_table


class McpOAuthStorageError(RuntimeError):
    """Typed, redacted OAuth persistence failure."""

    def __init__(self, category: str) -> None:
        self.category = category
        super().__init__(f"MCP OAuth storage failed: {category}")


class McpOAuthStateRepository(Protocol):
    """Opaque ciphertext repository used by the SDK storage adapter."""

    async def reserve_flow(self, row: dict[str, Any]) -> None: ...
    async def prepare_flow(self, flow_id: str, state_hash: str, ciphertext: str) -> None: ...
    async def claim_flow(self, scope_key: str, state_hash: str) -> dict[str, Any] | None: ...
    async def observe_flow(self, scope_key: str, flow_id: str) -> dict[str, Any] | None: ...
    async def finish_flow(self, flow_id: str, status: str, tokens: str | None = None) -> None: ...

    async def get_ciphertext(self, partition_key: str, field: str) -> str | None: ...

    async def set_ciphertext(self, partition_key: str, field: str, value: str) -> None: ...

    async def initialize(self) -> None: ...

    async def close(self) -> None: ...


class MemoryMcpOAuthStateRepository:
    """Process-local OAuth state repository for memory-backed development."""

    def __init__(self) -> None:
        self._flows: dict[str, dict[str, Any]] = {}
        self._rows: dict[str, dict[str, str]] = {}

    async def initialize(self) -> None:
        return None

    async def close(self) -> None:
        self._flows.clear()
        self._rows.clear()

    async def reserve_flow(self, row: dict[str, Any]) -> None:
        now = time.time()
        self._flows = {k: v for k, v in self._flows.items() if v["expires"] > now}
        if any(v["partition_key"] == row["partition_key"] and v["status"] in ("pending", "authorization_required", "exchange_uncertain") for v in self._flows.values()):
            raise McpOAuthStorageError("authorization_flow_in_progress")
        self._flows[row["flow_id"]] = dict(row)

    async def prepare_flow(self, flow_id: str, state_hash: str, ciphertext: str) -> None:
        row = self._flows.get(flow_id)
        if not row or row["status"] != "pending" or row["expires"] <= time.time():
            raise McpOAuthStorageError("authorization_expired")
        row.update(state_hash=state_hash, ciphertext=ciphertext, status="authorization_required")

    async def claim_flow(self, scope_key: str, state_hash: str) -> dict[str, Any] | None:
        for row in self._flows.values():
            if row["scope_key"] == scope_key and row.get("state_hash") == state_hash and row["expires"] > time.time():
                if row["status"] != "authorization_required":
                    raise McpOAuthStorageError("authorization_callback_replayed")
                claimed = dict(row)
                row.update(status="exchange_uncertain", ciphertext=None)
                return claimed
        return None

    async def observe_flow(self, scope_key: str, flow_id: str) -> dict[str, Any] | None:
        row = self._flows.get(flow_id)
        if row and row["scope_key"] == scope_key and row["expires"] > time.time():
            return {k: row[k] for k in ("flow_id", "status", "expires")}
        return None

    async def finish_flow(self, flow_id: str, status: str, tokens: str | None = None) -> None:
        row = self._flows.get(flow_id)
        if not row or row["expires"] <= time.time():
            raise McpOAuthStorageError("authorization_expired")
        if tokens is not None:
            if row["status"] != "exchange_uncertain":
                raise McpOAuthStorageError("authorization_state_unknown")
            await self.set_ciphertext(row["partition_key"], "tokens_ciphertext", tokens)
        row.update(status=status, ciphertext=None)

    async def get_ciphertext(self, partition_key: str, field: str) -> str | None:
        return self._rows.get(partition_key, {}).get(field)

    async def set_ciphertext(self, partition_key: str, field: str, value: str) -> None:
        self._rows.setdefault(partition_key, {})[field] = value


class SqlMcpOAuthStateRepository:
    """SQLAlchemy repository shared by SQLite and PostgreSQL deployments."""

    _FIELDS = frozenset({"tokens_ciphertext", "client_info_ciphertext"})

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def initialize(self) -> None:
        async with self._engine.begin() as connection:
            await connection.run_sync(
                lambda sync_connection: mcp_oauth_state_table.create(
                    sync_connection,
                    checkfirst=True,
                )
            )

            await connection.run_sync(lambda conn: mcp_handoffs.create(conn, checkfirst=True))

    async def reserve_flow(self, row: dict[str, Any]) -> None:
        try:
            async with self._engine.begin() as conn:
                await conn.execute(delete(mcp_handoffs).where(mcp_handoffs.c.expires <= time.time()))
                await conn.execute(mcp_handoffs.insert().values(**row))
        except IntegrityError as exc:
            raise McpOAuthStorageError("authorization_flow_in_progress") from exc

    async def prepare_flow(self, flow_id: str, state_hash: str, ciphertext: str) -> None:
        async with self._engine.begin() as conn:
            updated = await conn.execute(update(mcp_handoffs).where(
                mcp_handoffs.c.flow_id == flow_id, mcp_handoffs.c.status == "pending",
                mcp_handoffs.c.expires > time.time(),
            ).values(status="authorization_required", state_hash=state_hash, ciphertext=ciphertext))
            if updated.rowcount != 1:
                raise McpOAuthStorageError("authorization_expired")

    async def claim_flow(self, scope_key: str, state_hash: str) -> dict[str, Any] | None:
        where = (mcp_handoffs.c.scope_key == scope_key, mcp_handoffs.c.state_hash == state_hash,
                 mcp_handoffs.c.expires > time.time())
        async with self._engine.begin() as conn:
            row = (await conn.execute(update(mcp_handoffs).where(
                *where, mcp_handoffs.c.status == "authorization_required"
            ).values(status="exchange_uncertain").returning(mcp_handoffs))).mappings().first()
            if row is None:
                if (await conn.execute(select(mcp_handoffs.c.flow_id).where(*where))).first():
                    raise McpOAuthStorageError("authorization_callback_replayed")
                return None
            await conn.execute(update(mcp_handoffs).where(mcp_handoffs.c.flow_id == row["flow_id"]).values(ciphertext=None))
            return dict(row)

    async def observe_flow(self, scope_key: str, flow_id: str) -> dict[str, Any] | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(select(mcp_handoffs.c.flow_id, mcp_handoffs.c.status, mcp_handoffs.c.expires)
                .where(mcp_handoffs.c.scope_key == scope_key, mcp_handoffs.c.flow_id == flow_id,
                       mcp_handoffs.c.expires > time.time()))).mappings().first()
            return dict(row) if row else None

    async def finish_flow(self, flow_id: str, status: str, tokens: str | None = None) -> None:
        async with self._engine.begin() as conn:
            query = update(mcp_handoffs).where(mcp_handoffs.c.flow_id == flow_id, mcp_handoffs.c.expires > time.time())
            if tokens is not None:
                query = query.where(mcp_handoffs.c.status == "exchange_uncertain")
            key = (await conn.execute(query.values(status=status, ciphertext=None).returning(mcp_handoffs.c.partition_key))).scalar_one_or_none()
            if key is None:
                raise McpOAuthStorageError("authorization_expired")
            if tokens is not None:
                insert = postgres_insert if self._engine.dialect.name == "postgresql" else sqlite_insert
                await conn.execute(insert(mcp_oauth_state_table).values(partition_key=key, tokens_ciphertext=tokens)
                    .on_conflict_do_update(index_elements=["partition_key"], set_={"tokens_ciphertext": tokens}))

    async def close(self) -> None:
        await self._engine.dispose()

    async def get_ciphertext(self, partition_key: str, field: str) -> str | None:
        column = self._column(field)
        async with self._engine.connect() as connection:
            result = await connection.execute(
                select(column).where(mcp_oauth_state_table.c.partition_key == partition_key)
            )
        value = result.scalar_one_or_none()
        return str(value) if value is not None else None

    async def set_ciphertext(self, partition_key: str, field: str, value: str) -> None:
        self._column(field)
        dialect = self._engine.dialect.name
        values = {"partition_key": partition_key, field: value}
        if dialect == "sqlite":
            statement: Any = sqlite_insert(mcp_oauth_state_table).values(**values)
        elif dialect == "postgresql":
            statement = postgres_insert(mcp_oauth_state_table).values(**values)
        else:  # pragma: no cover - factory admits only supported SQL backends
            raise McpOAuthStorageError("backend_unsupported")
        statement = statement.on_conflict_do_update(
            index_elements=[mcp_oauth_state_table.c.partition_key],
            set_={field: value},
        )
        async with self._engine.begin() as connection:
            await connection.execute(statement)

    @classmethod
    def _column(cls, field: str) -> Any:
        if field not in cls._FIELDS:
            raise McpOAuthStorageError("field_invalid")
        return mcp_oauth_state_table.c[field]


class EncryptedMcpOAuthTokenStorage(TokenStorage):
    """MCP SDK token storage encrypted and partitioned by trusted runtime identity."""

    def __init__(
        self,
        *,
        repository: McpOAuthStateRepository,
        encryption_key: SecretStr,
        agent_name: str,
        effective_scope: Mapping[str, str],
        canonical_server_uri: str,
    ) -> None:
        try:
            key = encryption_key.get_secret_value().encode("ascii")
            self._fernet = Fernet(key)
        except (ValueError, UnicodeEncodeError) as exc:
            raise McpOAuthStorageError("encryption_key_invalid") from exc
        self._repository = repository
        self._partition_key = _partition_key(
            key=key,
            agent_name=agent_name,
            effective_scope=effective_scope,
            canonical_server_uri=canonical_server_uri,
        )

    @property
    def partition_key(self) -> str:
        return self._partition_key

    def seal(self, payload: str) -> str:
        return self._fernet.encrypt(payload.encode()).decode("ascii")

    def unseal(self, ciphertext: str) -> str:
        return self._fernet.decrypt(ciphertext.encode("ascii")).decode()

    async def get_tokens(self) -> OAuthToken | None:
        payload = await self._read("tokens_ciphertext")
        if payload is None:
            return None
        try:
            return OAuthToken.model_validate_json(payload)
        except ValidationError as exc:
            raise McpOAuthStorageError("state_invalid") from exc

    async def set_tokens(self, tokens: OAuthToken) -> None:
        await self._write("tokens_ciphertext", tokens.model_dump_json())

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        payload = await self._read("client_info_ciphertext")
        if payload is None:
            return None
        try:
            return OAuthClientInformationFull.model_validate_json(payload)
        except ValidationError as exc:
            raise McpOAuthStorageError("state_invalid") from exc

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        await self._write("client_info_ciphertext", client_info.model_dump_json())

    async def _read(self, field: str) -> str | None:
        ciphertext = await self._repository.get_ciphertext(self._partition_key, field)
        if ciphertext is None:
            return None
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError, UnicodeEncodeError) as exc:
            raise McpOAuthStorageError("state_unreadable") from exc

    async def _write(self, field: str, payload: str) -> None:
        ciphertext = self._fernet.encrypt(payload.encode("utf-8")).decode("ascii")
        await self._repository.set_ciphertext(self._partition_key, field, ciphertext)


def _partition_key(
    *,
    key: bytes,
    agent_name: str,
    effective_scope: Mapping[str, str],
    canonical_server_uri: str,
) -> str:
    canonical = json.dumps(
        {
            "agent_name": agent_name,
            "canonical_server_uri": canonical_server_uri,
            "effective_scope": dict(sorted(effective_scope.items())),
        },
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hmac.new(key, canonical, hashlib.sha256).hexdigest()


__all__ = [
    "EncryptedMcpOAuthTokenStorage",
    "McpOAuthStateRepository",
    "McpOAuthStorageError",
    "MemoryMcpOAuthStateRepository",
    "SqlMcpOAuthStateRepository",
]
