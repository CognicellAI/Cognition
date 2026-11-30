"""Operator-owned scope grants for credential-bearing runtime capabilities."""

from __future__ import annotations

import os
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ScopeGrant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # An explicitly empty selector grants access at any trusted scope.
    scope: dict[str, str]

    def admits(self, scope: dict[str, str]) -> bool:
        return self.scope.items() <= scope.items()


_SCOPE_FIELD = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_ROUTE_SEGMENT = re.compile(r"[A-Za-z0-9_-]{1,128}")


class ProviderBinding(ScopeGrant):
    provider: str
    models: list[str] = Field(min_length=1)
    base_url: str | None = None
    base_url_template: str | None = None
    api_key_env: str | None = None
    role_arn: str | None = None
    region: str | None = None

    @model_validator(mode="after")
    def validate_template(self) -> ProviderBinding:
        template = self.base_url_template
        if template is None:
            return self
        parts = urlsplit(template)
        segments = parts.path.split("/")[1:]
        if (
            self.base_url is not None
            or self.provider != "openai_compatible"
            or not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(?::[0-9]+)?/[^?#]+", template)
            or not parts.hostname
            or parts.port == 0
            or not any(_SCOPE_FIELD.fullmatch(s) for s in segments)
            or any(not (_SCOPE_FIELD.fullmatch(s) or _ROUTE_SEGMENT.fullmatch(s)) for s in segments)
        ):
            raise ValueError("Expected a fixed HTTP(S) gateway and whole path-segment scope fields")
        return self

    def for_scope(self, scope: dict[str, str]) -> ProviderBinding | None:
        """Resolve an exact endpoint using only the authenticated scope."""
        if not self.admits(scope):
            return None
        template = self.base_url_template
        if template is None:
            return self
        for field in _SCOPE_FIELD.findall(template):
            if not _ROUTE_SEGMENT.fullmatch(scope.get(field, "")):
                return None
        return self.model_copy(
            update={"base_url": template.format_map(scope), "base_url_template": None}
        )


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
