"""Exercise SDK discovery, registration and resumed PKCE exchange on separate coordinators."""

import asyncio
import os
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import create_async_engine

from server.app.agent.mcp_oauth_flow import McpOAuthFlowCoordinator, McpOAuthFlowError
from server.app.settings import Settings
from server.app.storage.mcp_oauth import MemoryMcpOAuthStateRepository, SqlMcpOAuthStateRepository

RESOURCE = "https://mcp.example.test/github"
ISSUER = "https://identity.example.test"


@pytest.fixture(params=["memory", "sqlite", "postgres"])
async def repositories(request, tmp_path):
    if request.param == "memory":
        repo = MemoryMcpOAuthStateRepository()
        yield repo, repo
        return
    url = f"sqlite+aiosqlite:///{tmp_path}/oauth.db"
    if request.param == "postgres":
        dsn = os.getenv("COGNITION_TEST_POSTGRES_DSN")
        if not dsn:
            pytest.skip("PostgreSQL OAuth acceptance requires COGNITION_TEST_POSTGRES_DSN")
        url = dsn.replace("postgresql://", "postgresql+asyncpg://")
    a, b = [SqlMcpOAuthStateRepository(create_async_engine(url)) for _ in range(2)]
    try:
        await a.initialize()
        await b.initialize()
        yield a, b
    finally:
        await a.close()
        await b.close()


@pytest.mark.parametrize("lose_exchange", [False, True])
async def test_scoped_single_use_handoff_after_restart(repositories, lose_exchange):
    settings = Settings.model_validate({
        "mcp_oauth_encryption_key": Fernet.generate_key().decode(),
        "mcp_oauth_redirect_uri": "https://builder.example.test/callback",
        "mcp_outbound_transport_enabled": True, "mcp_allowed_origins": ["https://mcp.example.test"],
        "mcp_bindings": [{"url": RESOURCE, "auth_type": "mcp_oauth", "scope": {},
                          "oauth_origins": ["https://mcp.example.test", ISSUER]}],
    })
    exchanges = []
    challenge = None

    def answer(req):
        if str(req.url) == RESOURCE:
            return httpx.Response(401, headers={"WWW-Authenticate": 'Bearer resource_metadata="https://mcp.example.test/metadata"'})
        if req.url.path == "/metadata":
            return httpx.Response(200, json={"resource": RESOURCE, "authorization_servers": [ISSUER]})
        if ".well-known" in req.url.path:
            return httpx.Response(200, json={"issuer": ISSUER, "authorization_endpoint": ISSUER+"/authorize",
                "token_endpoint": ISSUER+"/token", "registration_endpoint": ISSUER+"/register",
                "response_types_supported":["code"], "code_challenge_methods_supported":["S256"]})
        if req.url.path == "/register":
            return httpx.Response(201, json={"client_id":"test-client", "redirect_uris":[str(settings.mcp_oauth_redirect_uri)]})
        assert str(req.url) == ISSUER + "/token"
        form = parse_qs(req.content.decode())
        import base64
        import hashlib
        assert base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"][0].encode()).digest()).rstrip(b"=").decode() == challenge
        assert form["code"] == ["one-code"]
        exchanges.append(1)
        if lose_exchange:
            raise httpx.ReadTimeout("simulated lost exchange result")
        return httpx.Response(200, json={"access_token": "test-only", "token_type": "Bearer"})

    a, b = [McpOAuthFlowCoordinator(settings=settings, repository=r, transport=httpx.MockTransport(answer)) for r in repositories]
    scope = {"tenant": uuid4().hex}
    begin = {"agent_name": "support", "server_alias": "git", "server_url": RESOURCE, "effective_scope": scope}
    handoff = await a.begin(**begin)
    assert handoff.status == "authorization_required"
    assert not exchanges
    from unittest.mock import AsyncMock
    revoked = await a.begin(**(begin | {"agent_name": "removed-agent"}))
    revoked_state = parse_qs(urlsplit(revoked.authorization_url).query)["state"][0]
    store = AsyncMock()
    store.get_agent_definition.return_value = None
    with pytest.raises(McpOAuthFlowError, match="binding_changed"):
        await b.complete(code="unused", state=revoked_state, effective_scope=scope, config_store=store)
    assert (await b.get(flow_id=revoked.flow_id, effective_scope=scope)).status == "failed"
    assert not exchanges
    params = parse_qs(urlsplit(handoff.authorization_url).query)
    state = params["state"][0]
    challenge = params["code_challenge"][0]
    await a.close()
    with pytest.raises(McpOAuthFlowError, match="state_unknown"):
        await b.complete(code="one-code", state=state, effective_scope={})
    with pytest.raises(McpOAuthFlowError, match="flow_unknown"):
        await b.get(flow_id=handoff.flow_id, effective_scope={})
    results = await asyncio.gather(*(b.complete(code="one-code", state=state, effective_scope=scope) for _ in range(2)), return_exceptions=True)
    assert exchanges == [1]
    assert sum(isinstance(r, McpOAuthFlowError) and r.category == "authorization_callback_replayed" for r in results) == 1
    observed = await b.get(flow_id=handoff.flow_id, effective_scope=scope)
    assert observed.status == ("exchange_uncertain" if lose_exchange else "authorized")
    if not lose_exchange:
        assert (await b.begin(**begin)).status == "authorized"
