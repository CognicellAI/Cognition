"""Scoped provider and Agent defaults and read-only deployment information."""
from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException

from server.app.agent.capability_policy import admit_agent_defaults, admit_provider_defaults
from server.app.api.dependencies import (
    get_config_store,
    get_model_catalog_dep,
    get_scope_dep,
    get_settings_dep,
)
from server.app.api.models import (
    ConfigResponse,
    GlobalAgentDefaultsResponse,
    GlobalAgentDefaultsUpdate,
    GlobalProviderDefaultsResponse,
    GlobalProviderDefaultsUpdate,
)
from server.app.api.scoping import SessionScope
from server.app.capability_bindings import CapabilityDeniedError
from server.app.config_loader import load_config
from server.app.llm.model_catalog import ModelCatalog
from server.app.settings import Settings, get_settings
from server.app.storage.config_models import GlobalAgentDefaults
from server.app.storage.config_store import ConfigStore

router = APIRouter(prefix="/config", tags=["config"])

logger = structlog.get_logger(__name__)

def _provider_defaults_response(defaults: Any) -> GlobalProviderDefaultsResponse:
    return GlobalProviderDefaultsResponse(
        provider=defaults.provider,
        model=defaults.model,
        max_tokens=defaults.max_tokens,
        system_prompt_type=defaults.system_prompt_type,
        system_prompt_value=defaults.system_prompt_value,
    )


def _agent_defaults_response(defaults: Any) -> GlobalAgentDefaultsResponse:
    return GlobalAgentDefaultsResponse(
        memory=list(defaults.memory),
        subagents=list(defaults.subagents),
        async_subagents=list(defaults.async_subagents),
        interrupt_on={
            name: config.model_dump(exclude_none=True)
            if hasattr(config, "model_dump")
            else dict(config)
            for name, config in defaults.interrupt_on.items()
        },
        permissions=list(defaults.permissions),
        response_format=defaults.response_format,
        tool_token_limit_before_evict=defaults.tool_token_limit_before_evict,
        context_policy=defaults.context_policy,
        recursion_limit=defaults.recursion_limit,
    )


@router.get("", response_model=ConfigResponse)
async def get_config(
    scope: SessionScope = Depends(get_scope_dep),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    config_store: ConfigStore = Depends(get_config_store),  # noqa: B008
    catalog: ModelCatalog = Depends(get_model_catalog_dep),  # noqa: B008
) -> ConfigResponse:
    """Get server configuration."""
    yaml_config = load_config(cwd=settings.workspace_path)

    available_providers: list[dict[str, Any]] = []
    try:
        providers = await config_store.list_providers(scope=scope.get_all())

        seen_types: set[str] = set()
        for p in providers:
            if p.provider in seen_types:
                continue
            seen_types.add(p.provider)
            catalog_models = await catalog.get_models_for_cognition_provider(p.provider)
            available_providers.append(
                {
                    "id": p.provider,
                    "name": p.provider.replace("_", " ").title(),
                    "models": [m.id for m in catalog_models[:50]],  # Cap for response size
                }
            )
    except Exception:
        logger.warning("Failed to load providers for config response", exc_info=True)

    # LLM/provider defaults are now managed through ConfigStore.
    # GET /config returns infrastructure settings only.
    return ConfigResponse(
        server={
            "host": yaml_config.get("server", {}).get("host", settings.host),
            "port": yaml_config.get("server", {}).get("port", settings.port),
            "log_level": yaml_config.get("server", {}).get("log_level", settings.log_level),
            "scoping_enabled": settings.scoping_enabled,
        },
        llm={
            "available_providers": available_providers,
        },
        rate_limit={
            "per_minute": yaml_config.get("rate_limit", {}).get(
                "per_minute", settings.rate_limit_per_minute
            ),
            "burst": yaml_config.get("rate_limit", {}).get("burst", settings.rate_limit_burst),
        },
    )


@router.get("/defaults/provider", response_model=GlobalProviderDefaultsResponse)
async def get_provider_defaults(
    scope: SessionScope = Depends(get_scope_dep),  # noqa: B008
    config_store: ConfigStore = Depends(get_config_store),  # noqa: B008
) -> GlobalProviderDefaultsResponse:
    """Return effective global provider defaults from ConfigStore."""
    defaults = await config_store.get_global_provider_defaults(scope.get_all())
    return _provider_defaults_response(defaults)


@router.patch("/defaults/provider", response_model=GlobalProviderDefaultsResponse)
async def patch_provider_defaults(
    updates: GlobalProviderDefaultsUpdate,
    scope: SessionScope = Depends(get_scope_dep),  # noqa: B008
    config_store: ConfigStore = Depends(get_config_store),  # noqa: B008
) -> GlobalProviderDefaultsResponse:
    """Partially update global provider defaults in ConfigStore."""
    current = await config_store.get_global_provider_defaults(scope.get_all())
    merged = current.model_copy(update=updates.model_dump(exclude_none=True))
    try:
        admit_provider_defaults(merged, scope.get_all(), get_settings())
    except CapabilityDeniedError as exc:
        raise HTTPException(status_code=403, detail="Provider binding unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Unknown registered prompt") from exc
    await config_store.set_global_provider_defaults(merged, scope.get_all())
    return _provider_defaults_response(merged)


@router.get("/defaults/agent", response_model=GlobalAgentDefaultsResponse)
async def get_agent_defaults(
    scope: SessionScope = Depends(get_scope_dep),  # noqa: B008
    config_store: ConfigStore = Depends(get_config_store),  # noqa: B008
) -> GlobalAgentDefaultsResponse:
    """Return effective global agent defaults from ConfigStore."""
    defaults = await config_store.get_global_agent_defaults(scope.get_all())
    return _agent_defaults_response(defaults)


@router.patch("/defaults/agent", response_model=GlobalAgentDefaultsResponse)
async def patch_agent_defaults(
    updates: GlobalAgentDefaultsUpdate,
    scope: SessionScope = Depends(get_scope_dep),  # noqa: B008
    config_store: ConfigStore = Depends(get_config_store),  # noqa: B008
) -> GlobalAgentDefaultsResponse:
    """Partially update global agent defaults in ConfigStore."""
    current = await config_store.get_global_agent_defaults(scope.get_all())
    merged = GlobalAgentDefaults.model_validate(
        {
            **current.model_dump(mode="json"),
            **updates.model_dump(exclude_none=True, mode="json"),
        }
    )
    try:
        await admit_agent_defaults(merged, scope.get_all(), config_store, get_settings())
    except CapabilityDeniedError as exc:
        raise HTTPException(status_code=403, detail="Agent capability binding unavailable") from exc
    await config_store.set_global_agent_defaults(merged, scope.get_all())
    return _agent_defaults_response(merged)
