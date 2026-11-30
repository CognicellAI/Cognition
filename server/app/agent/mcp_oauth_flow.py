"""Resumable, single-use MCP OAuth handoffs across runtime replicas."""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, parse_qsl, urlsplit

import httpx
from cryptography.fernet import Fernet
from mcp.client.auth.utils import handle_token_response_scopes

from server.app.agent.definition import McpOAuthConfig
from server.app.agent.mcp_auth import McpAuthenticationError, create_mcp_oauth_auth
from server.app.capability_bindings import CapabilityDeniedError, McpBinding
from server.app.settings import Settings
from server.app.storage.common import effective_scope_key
from server.app.storage.config_store import ConfigStore
from server.app.storage.mcp_oauth import (
    EncryptedMcpOAuthTokenStorage,
    McpOAuthStateRepository,
    McpOAuthStorageError,
)

McpOAuthFlowStatus = Literal[
    "pending", "authorization_required", "authorized", "failed", "exchange_uncertain"
]


class McpOAuthFlowError(RuntimeError):
    def __init__(self, category: str) -> None:
        self.category = category
        super().__init__(category)


@dataclass
class McpOAuthFlowView:
    flow_id: str | None
    status: McpOAuthFlowStatus
    authorization_url: str | None = None
    expires_in_seconds: int | None = None
    failure_category: str | None = None


class _PreparedRequestError(Exception):
    """The SDK built the PKCE token request. No bytes were sent to the endpoint."""


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class McpOAuthFlowCoordinator:
    def __init__(
        self,
        *,
        settings: Settings,
        repository: McpOAuthStateRepository,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._repository = repository
        self._transport = transport

    def _admit(self, url: str, scope: dict[str, str]) -> McpBinding:
        from server.app.agent.mcp_client import admitted_mcp_binding

        try:
            return admitted_mcp_binding(self._settings, url, "mcp_oauth", None, scope)
        except CapabilityDeniedError as exc:
            raise McpOAuthFlowError("oauth_configuration_binding_unavailable") from exc

    def _cipher(self) -> Fernet:
        key = self._settings.mcp_oauth_encryption_key
        if key is None or self._settings.mcp_oauth_redirect_uri is None:
            raise McpOAuthFlowError("oauth_configuration_unavailable")
        return Fernet(key.get_secret_value())

    async def begin(
        self,
        *,
        agent_name: str,
        server_alias: str,
        server_url: str,
        effective_scope: dict[str, str],
    ) -> McpOAuthFlowView:
        from server.app.agent.mcp_client import mcp_request_guard

        binding = self._admit(server_url, effective_scope)
        cipher = self._cipher()
        assert self._settings.mcp_oauth_encryption_key is not None
        storage = EncryptedMcpOAuthTokenStorage(
            repository=self._repository,
            encryption_key=self._settings.mcp_oauth_encryption_key,
            agent_name=agent_name,
            canonical_server_uri=server_url,
            effective_scope=effective_scope,
        )
        flow_id = secrets.token_urlsafe(24)
        ttl = self._settings.mcp_oauth_timeout_seconds
        try:
            if await storage.get_tokens() is not None:
                return McpOAuthFlowView(None, "authorized")
            await self._repository.reserve_flow(
                {
                    "flow_id": flow_id,
                    "scope_key": effective_scope_key(effective_scope),
                    "partition_key": storage.partition_key,
                    "status": "pending",
                    "expires": time.time() + ttl,
                }
            )
        except McpOAuthStorageError as exc:
            raise McpOAuthFlowError(exc.category) from exc

        state = ""
        browser_url = ""
        # The upstream SDK owns discovery, registration, PKCE and client authentication.
        # Intercept its prepared request before transport and resume it with the real code on callback.
        placeholder = secrets.token_urlsafe(32)
        guard = mcp_request_guard(binding)

        async def redirect(url: str) -> None:
            nonlocal state, browser_url
            await guard(httpx.Request("GET", url))
            values = parse_qs(urlsplit(url).query).get("state", [])
            if len(values) != 1 or not values[0]:
                raise McpOAuthFlowError("authorization_state_invalid")
            state, browser_url = values[0], url

        async def callback() -> tuple[str, str]:
            return placeholder, state

        async def intercept(req: httpx.Request) -> None:
            await guard(req)
            if not browser_url:
                return
            form = dict(parse_qsl((await req.aread()).decode(), strict_parsing=True))
            if (
                req.method != "POST"
                or form.pop("code", None) != placeholder
                or form.get("grant_type") != "authorization_code"
                or not form.get("code_verifier")
            ):
                raise McpOAuthFlowError("authorization_exchange_invalid")
            material = {
                "server": server_url,
                "alias": server_alias,
                "agent": agent_name,
                "endpoint": str(req.url),
                "form": form,
                "authorization": req.headers.get("authorization"),
                "binding": binding.model_dump(mode="json"),
            }
            await self._repository.prepare_flow(
                flow_id, _hash(state), cipher.encrypt(json.dumps(material).encode()).decode()
            )
            raise _PreparedRequestError()

        try:
            auth = create_mcp_oauth_auth(
                settings=self._settings,
                repository=self._repository,
                agent_name=agent_name,
                effective_scope=effective_scope,
                canonical_server_uri=server_url,
                redirect_handler=redirect,
                callback_handler=callback,
            )
            async with (
                asyncio.timeout(ttl),
                httpx.AsyncClient(
                    auth=auth,
                    transport=self._transport,
                    trust_env=False,
                    follow_redirects=False,
                    event_hooks={"request": [intercept]},
                    timeout=ttl,
                ) as client,
            ):
                await client.post(
                    server_url,
                    json={
                        "jsonrpc": "2.0",
                        "id": "cognition-oauth",
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {},
                            "clientInfo": {"name": "Cognition", "version": "1"},
                        },
                    },
                )
        except _PreparedRequestError:
            return McpOAuthFlowView(flow_id, "authorization_required", browser_url, int(ttl))
        except (McpAuthenticationError, McpOAuthStorageError) as exc:
            await self._repository.finish_flow(flow_id, "failed")
            raise McpOAuthFlowError(exc.category) from exc
        except Exception:
            pass
        await self._repository.finish_flow(flow_id, "failed")
        raise McpOAuthFlowError("authorization_failed")

    async def complete(
        self,
        *,
        code: str,
        state: str,
        effective_scope: dict[str, str],
        config_store: ConfigStore | None = None,
    ) -> McpOAuthFlowView:
        from server.app.agent.mcp_client import mcp_request_guard

        cipher = self._cipher()
        try:
            row = await self._repository.claim_flow(
                effective_scope_key(effective_scope), _hash(state)
            )
        except McpOAuthStorageError as exc:
            raise McpOAuthFlowError(exc.category) from exc
        if row is None:
            raise McpOAuthFlowError("authorization_state_unknown")
        flow_id = row["flow_id"]
        try:
            material = json.loads(cipher.decrypt(row["ciphertext"].encode()))
            if config_store is not None:
                agent = await config_store.get_agent_definition(material["agent"], effective_scope)
                server = (
                    agent.mcp.servers.get(material["alias"]) if agent and not agent.hidden else None
                )
                if (
                    server is None
                    or not isinstance(server.auth, McpOAuthConfig)
                    or httpx.URL(server.url) != httpx.URL(material["server"])
                ):
                    raise McpOAuthFlowError("authorization_binding_changed")
            grant = self._admit(material["server"], effective_scope)
            if grant.model_dump(mode="json") != material["binding"]:
                raise McpOAuthFlowError("authorization_binding_changed")
            if material["form"]["redirect_uri"] != str(self._settings.mcp_oauth_redirect_uri):
                raise McpOAuthFlowError("authorization_binding_changed")
            headers = (
                {"Authorization": material["authorization"]} if material["authorization"] else {}
            )
            async with httpx.AsyncClient(
                transport=self._transport,
                trust_env=False,
                follow_redirects=False,
                event_hooks={"request": [mcp_request_guard(grant)]},
                timeout=self._settings.mcp_oauth_timeout_seconds,
            ) as client:
                response = await client.post(
                    material["endpoint"], data=material["form"] | {"code": code}, headers=headers
                )
            if response.status_code != 200:
                raise McpOAuthFlowError("authorization_exchange_failed")
            token = await handle_token_response_scopes(response)
            await self._repository.finish_flow(
                flow_id, "authorized", cipher.encrypt(token.model_dump_json().encode()).decode()
            )
        except McpOAuthFlowError:
            await self._repository.finish_flow(flow_id, "failed")
            raise
        except Exception as exc:
            # A remote exchange may have completed. The durable claim forbids retry.
            raise McpOAuthFlowError("authorization_exchange_uncertain") from exc
        return McpOAuthFlowView(flow_id, "authorized")

    async def get(self, *, flow_id: str, effective_scope: dict[str, str]) -> McpOAuthFlowView:
        row = await self._repository.observe_flow(effective_scope_key(effective_scope), flow_id)
        if row is None:
            raise McpOAuthFlowError("authorization_flow_unknown")
        return McpOAuthFlowView(
            flow_id, row["status"], expires_in_seconds=max(0, int(row["expires"] - time.time()))
        )

    async def close(self) -> None:
        """Each outbound client closes with its request. The application owns the repository."""
