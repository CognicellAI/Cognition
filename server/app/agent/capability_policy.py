"""Admit builder-selected capabilities before persisting or executing a definition."""

from __future__ import annotations

from server.app.agent.definition import AgentDefinition, AsyncSubagentConfig
from server.app.agent.mcp_client import admitted_mcp_binding
from server.app.agent.resolver import RuntimeResolver
from server.app.capability_bindings import CapabilityDeniedError, admit_delegate
from server.app.exceptions import LLMProviderConfigError
from server.app.models import PromptConfig
from server.app.settings import Settings
from server.app.storage.common import canonical_json_digest
from server.app.storage.config_models import (
    GlobalAgentDefaults,
    GlobalProviderDefaults,
    SandboxProfile,
)
from server.app.storage.config_store import ConfigStore


def admit_profile(
    profile: SandboxProfile, role: str | None, scope: dict[str, str], settings: Settings
) -> None:
    digest = canonical_json_digest(profile.model_dump(mode="json", exclude={"scope", "source"}))
    if not any(
        g.admits(scope)
        and g.profile_name == profile.name
        and g.profile_digest == digest
        and g.execution_role_arn == role
        for g in settings.sandbox_bindings
    ):
        raise CapabilityDeniedError("Sandbox binding unavailable")


def admit_delegates(
    delegates: list[AsyncSubagentConfig], scope: dict[str, str], settings: Settings
) -> None:
    for child in delegates:
        admit_delegate(settings.async_delegate_bindings, child.url, child.graph_id, scope)


async def admit_definition(
    agent: AgentDefinition, scope: dict[str, str], store: ConfigStore | None, settings: Settings
) -> None:
    for server in agent.mcp.servers.values():
        credential = getattr(server.auth, "env", None) or getattr(server.auth, "profile", None)
        admitted_mcp_binding(settings, server.url, server.auth.type, credential, scope)
    admit_delegates(agent.async_subagents, scope, settings)
    resolver = RuntimeResolver(store, settings)
    for cfg in [agent.config, *(child.config for child in agent.subagents if child.config)]:
        if cfg.provider or cfg.model:
            try:
                resolver.admit_target(
                    resolver.declared_target(cfg.provider, cfg.model, scope),
                    scope,
                    require_credential=False,
                )
            except LLMProviderConfigError as exc:
                raise CapabilityDeniedError("Provider binding unavailable") from exc
        if cfg.sandbox_profile or cfg.sandbox_execution_role_arn:
            if store is None:
                raise CapabilityDeniedError("Sandbox configuration store unavailable")
            profile = await store.get_sandbox_profile(
                cfg.sandbox_profile or settings.aws_lambda_microvm_default_profile, scope
            )
            if profile is None:
                raise CapabilityDeniedError("Sandbox binding unavailable")
            admit_profile(
                profile,
                cfg.sandbox_execution_role_arn or profile.default_execution_role_arn,
                scope,
                settings,
            )


def admit_provider_defaults(
    defaults: GlobalProviderDefaults, scope: dict[str, str], settings: Settings
) -> None:
    PromptConfig(type=defaults.system_prompt_type, value=defaults.system_prompt_value).admitted(
        settings
    )
    resolver = RuntimeResolver(None, settings)
    try:
        target = resolver.declared_target(defaults.provider, defaults.model, scope)
        resolver.admit_target(target, scope, require_credential=False)
    except LLMProviderConfigError as exc:
        raise CapabilityDeniedError("Provider binding unavailable") from exc


async def admit_agent_defaults(
    defaults: GlobalAgentDefaults, scope: dict[str, str], store: ConfigStore, settings: Settings
) -> None:
    fields = defaults.model_dump(include=set(AgentDefinition.model_fields), exclude_none=True)
    agent = AgentDefinition.model_validate(
        dict(fields, name="defaults", system_prompt="Default policy")
    )
    await admit_definition(agent, scope, store, settings)
