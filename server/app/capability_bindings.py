"""Operator-owned scope grants for credential-bearing runtime capabilities."""

from __future__ import annotations

import os
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ScopeGrant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # An explicitly empty selector grants access at any trusted scope.
    scope: dict[str, str]

    def admits(self, scope: dict[str, str]) -> bool:
        return self.scope.items() <= scope.items()


class ProviderBinding(ScopeGrant):
    provider: str
    models: list[str] = Field(min_length=1)
    base_url: str | None = None
    api_key_env: str | None = None
    role_arn: str | None = None
    region: str | None = None


class McpBinding(ScopeGrant):
    url: str
    auth_type: Literal["static_bearer", "workload_token_exchange", "mcp_oauth", "none"]
    credential: str | None = None
    oauth_origins: list[str] = Field(default_factory=list)
    oauth_endpoints: list[str] = Field(default_factory=list)


class SandboxBinding(ScopeGrant):
    profile_name: str
    profile_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    execution_role_arn: str | None = None


class AsyncDelegateBinding(ScopeGrant):
    url: str
    graph_id: str
    api_key_env: Literal["LANGGRAPH_API_KEY", "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY"] | None = (
        None
    )


class CapabilityDeniedError(ValueError):
    """A capability selection exceeds the deployment's grant."""


def admit_mcp(
    bindings: list[McpBinding],
    url: str,
    kind: str,
    credential: str | None,
    scope: dict[str, str],
) -> McpBinding:
    import httpx

    matches = [
        grant
        for grant in bindings
        if grant.admits(scope)
        and httpx.URL(grant.url) == httpx.URL(url)
        and grant.auth_type == kind
        and grant.credential == credential
    ]
    if len(matches) != 1:
        raise CapabilityDeniedError("MCP binding unavailable")
    return matches[0]


def admit_delegate(
    bindings: list[AsyncDelegateBinding],
    url: str | None,
    graph_id: str,
    scope: dict[str, str],
) -> None:
    # The pinned remote executor loads the first populated SDK credential at dispatch.
    # Bind that selection explicitly even for deployments that use LangSmith solely for tracing.
    selected = next(
        (
            name
            for name in ("LANGGRAPH_API_KEY", "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY")
            if os.environ.get(name)
        ),
        None,
    )
    grants = [
        grant
        for grant in bindings
        if grant.admits(scope)
        and grant.url == url
        and grant.graph_id == graph_id
        and grant.api_key_env == selected
    ]
    if len(grants) != 1:
        raise CapabilityDeniedError("Remote delegate binding unavailable")
