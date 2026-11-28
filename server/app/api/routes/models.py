"""Model management API routes.

Provides endpoints for browsing the model catalog, managing provider
configurations, and testing provider connectivity.

Model catalog data comes from models.dev (configurable via
``COGNITION_MODEL_CATALOG_URL``). The catalog is enrichment only —
if it is unreachable, endpoints degrade gracefully.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from fastapi import APIRouter, Depends, HTTPException, Query

from server.app.agent.resolver import RuntimeResolver, SelectedModelTarget
from server.app.api.dependencies import (
    debit_runtime_request,
    get_config_store,
    get_model_catalog_dep,
    get_runtime_resolver,
    get_scope_dep,
    get_settings_dep,
)
from server.app.api.models import (
    ModelInfo,
    ModelList,
    ProviderConfigList,
    ProviderCreate,
    ProviderResponse,
    ProviderTestResponse,
    ProviderUpdate,
)
from server.app.api.scoping import SessionScope
from server.app.llm.model_catalog import ModelCatalog
from server.app.exceptions import LLMProviderConfigError
from server.app.storage.config_models import ProviderConfig
from server.app.settings import Settings
from server.app.storage.config_registry import ConfigRevisionConflictError
from server.app.storage.config_store import ConfigStore

if TYPE_CHECKING:
    from server.app.llm.model_catalog import CatalogModel

router = APIRouter(prefix="/models", tags=["models"])


def _catalog_model_to_info(
    m: CatalogModel,
    provider_label: str | None = None,
) -> ModelInfo:
    """Convert a CatalogModel to a ModelInfo API response."""
    capabilities: list[str] = []
    if m.tool_call:
        capabilities.append("tool_call")
    if m.reasoning:
        capabilities.append("reasoning")
    if m.structured_output:
        capabilities.append("structured_output")
    if m.modalities:
        input_modes = m.modalities.get("input", [])
        if "image" in input_modes:
            capabilities.append("vision")
        if "audio" in input_modes:
            capabilities.append("audio_input")
        if "pdf" in input_modes:
            capabilities.append("pdf_input")
        output_modes = m.modalities.get("output", [])
        if "image" in output_modes:
            capabilities.append("image_output")
        if "audio" in output_modes:
            capabilities.append("audio_output")

    return ModelInfo(
        id=m.id,
        provider=provider_label or m.provider_slug,
        display_name=m.name,
        context_window=m.context_window or None,
        output_limit=m.output_limit or None,
        capabilities=capabilities,
        input_cost=m.input_cost if m.input_cost > 0 else None,
        output_cost=m.output_cost if m.output_cost > 0 else None,
        modalities=m.modalities or None,
        family=m.family or None,
        status=m.status,
    )


# ---------------------------------------------------------------------------
# Model catalog endpoints
# ---------------------------------------------------------------------------


@router.get("", response_model=ModelList)
async def list_models(
    scope: SessionScope = Depends(get_scope_dep),  # noqa: B008
    config_store: ConfigStore = Depends(get_config_store),  # noqa: B008
    catalog: ModelCatalog = Depends(get_model_catalog_dep),  # noqa: B008
    provider: str | None = Query(
        None,
        description="Filter by Cognition provider type (e.g., 'openai', 'anthropic')",
    ),
    tool_call: bool | None = Query(None, description="Filter by tool call support"),
    q: str | None = Query(None, description="Search by model name or ID"),
) -> ModelList:
    """List catalog models for configured provider types visible in scope.

    Returns models from the models.dev catalog only for enabled provider types that
    have at least one configured provider row visible in the current scope. Use
    query parameters to filter by provider, tool call support, or search.

    If the catalog is unreachable, returns an empty list.
    """
    try:
        provider_configs = await config_store.list_providers(scope=scope.get_all() or None)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=f"ConfigStore unavailable: {e}") from e

    configured_provider_types = {p.provider for p in provider_configs if p.enabled}
    if provider is not None:
        configured_provider_types &= {provider}

    catalog_models = []
    for provider_type in sorted(configured_provider_types):
        catalog_models.extend(await catalog.get_models_for_cognition_provider(provider_type))

    if q or tool_call is not None:
        query = q.lower() if q else None
        catalog_models = [
            m
            for m in catalog_models
            if (query is None or query in m.id.lower() or query in m.name.lower())
            and (tool_call is None or m.tool_call == tool_call)
        ]

    models = [_catalog_model_to_info(m) for m in catalog_models]
    return ModelList(models=models)


# ---------------------------------------------------------------------------
# Provider config CRUD endpoints
# ---------------------------------------------------------------------------


@router.get("/providers", response_model=ProviderConfigList)
async def list_providers(
    scope: SessionScope = Depends(get_scope_dep),  # noqa: B008
    config_store: ConfigStore = Depends(get_config_store),  # noqa: B008
) -> ProviderConfigList:
    """List all provider configs from the ConfigStore visible in the given scope."""
    try:
        providers = await config_store.list_providers(scope=scope.get_all() or None)
        return ProviderConfigList(
            providers=[
                ProviderResponse(
                    id=p.id,
                    provider=p.provider,
                    model=p.model,
                    display_name=p.display_name,
                    enabled=p.enabled,
                    priority=p.priority,
                    max_retries=p.max_retries,
                    timeout=p.timeout,
                    api_key_env=p.api_key_env,
                    base_url=p.base_url,
                    region=p.region,
                    role_arn=p.role_arn,
                    extra=p.extra,
                    scope=p.scope,
                    source=p.source,
                )
                for p in providers
            ],
            count=len(providers),
        )
    except RuntimeError as e:
        raise HTTPException(
            status_code=503,
            detail=f"ConfigStore unavailable: {e}",
        ) from e


@router.get("/providers/{provider_id}/models", response_model=ModelList)
async def list_models_for_provider(
    provider_id: str,
    scope: SessionScope = Depends(get_scope_dep),  # noqa: B008
    config_store: ConfigStore = Depends(get_config_store),  # noqa: B008
    catalog: ModelCatalog = Depends(get_model_catalog_dep),  # noqa: B008
) -> ModelList:
    """List catalog models available for a specific provider config.

    Looks up the ProviderConfig by ``provider_id``, maps its provider type
    to the models.dev catalog, and returns enriched model metadata.

    For ``openai_compatible`` providers, returns an empty model list since
    the available models depend on the upstream service (OpenRouter, vLLM, etc.).
    """
    provider_config = await config_store.get_provider(provider_id, scope=scope.get_all() or None)
    if provider_config is None:
        raise HTTPException(
            status_code=404,
            detail=f"Provider '{provider_id}' not found",
        )

    catalog_models = await catalog.get_models_for_cognition_provider(provider_config.provider)

    models = [
        _catalog_model_to_info(m, provider_label=provider_config.provider) for m in catalog_models
    ]
    return ModelList(models=models)


@router.post("/providers", response_model=ProviderResponse, status_code=201)
async def create_provider(
    body: ProviderCreate,
    settings: Settings = Depends(get_settings_dep),
    scope: SessionScope = Depends(get_scope_dep),  # noqa: B008
    config_store: ConfigStore = Depends(get_config_store),  # noqa: B008
) -> ProviderResponse:
    """Create or replace a provider config in the ConfigStore."""
    try:
        effective_scope = scope.get_all()
        if "scope" in body.model_fields_set and body.scope != effective_scope:
            raise HTTPException(status_code=400, detail="Conflicting configuration scope")
        provider_config = ProviderConfig.model_validate(body.model_dump() | {"scope": effective_scope, "source": "api"})
        RuntimeResolver(config_store, settings).admit_target(
            SelectedModelTarget.from_provider(provider_config), effective_scope, require_credential=False
        )
        await config_store.upsert_provider(provider_config)
        provider = await config_store.get_provider(body.id, scope=effective_scope)
        if provider is None:
            raise HTTPException(status_code=500, detail="Provider not found after creation")
        return ProviderResponse(
            id=provider.id,
            provider=provider.provider,
            model=provider.model,
            display_name=provider.display_name,
            enabled=provider.enabled,
            priority=provider.priority,
            max_retries=provider.max_retries,
            timeout=provider.timeout,
            api_key_env=provider.api_key_env,
            base_url=provider.base_url,
            region=provider.region,
            role_arn=provider.role_arn,
            extra=provider.extra,
            scope=provider.scope,
            source=provider.source,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="Invalid provider configuration") from exc
    except LLMProviderConfigError as exc:
        raise HTTPException(status_code=403, detail="Provider binding unavailable") from exc
    except ConfigRevisionConflictError as exc:
        raise HTTPException(status_code=409, detail="Configuration ownership conflict") from exc


@router.patch("/providers/{provider_id}", response_model=ProviderResponse)
async def update_provider(
    provider_id: str,
    body: ProviderUpdate,
    settings: Settings = Depends(get_settings_dep),
    scope: SessionScope = Depends(get_scope_dep),  # noqa: B008
    config_store: ConfigStore = Depends(get_config_store),  # noqa: B008
) -> ProviderResponse:
    """Partially update a provider config."""
    try:
        scope_dict = scope.get_all() or None
        provider = await config_store.get_provider(provider_id, scope=scope_dict)
        if provider is None or provider.scope != scope.get_all():
            raise HTTPException(status_code=404, detail=f"Provider '{provider_id}' not found")

        if provider.source == "file":
            raise HTTPException(status_code=409, detail="Configuration is deployment-managed")
        updates = body.model_dump(exclude_none=True)
        updated = provider.__class__.model_validate(provider.model_dump() | updates)
        RuntimeResolver(config_store, settings).admit_target(
            SelectedModelTarget.from_provider(updated), scope.get_all(), require_credential=False
        )
        await config_store.upsert_provider(updated)

        return ProviderResponse(
            id=updated.id,
            provider=updated.provider,
            model=updated.model,
            display_name=updated.display_name,
            enabled=updated.enabled,
            priority=updated.priority,
            max_retries=updated.max_retries,
            timeout=updated.timeout,
            api_key_env=updated.api_key_env,
            base_url=updated.base_url,
            region=updated.region,
            role_arn=updated.role_arn,
            extra=updated.extra,
            scope=updated.scope,
            source=updated.source,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="Invalid provider configuration") from exc
    except LLMProviderConfigError as exc:
        raise HTTPException(status_code=403, detail="Provider binding unavailable") from exc
    except HTTPException:
        raise
    except ConfigRevisionConflictError as exc:
        raise HTTPException(status_code=409, detail="Configuration ownership conflict") from exc


@router.delete("/providers/{provider_id}", status_code=204)
async def delete_provider(
    provider_id: str,
    scope: SessionScope = Depends(get_scope_dep),  # noqa: B008
    config_store: ConfigStore = Depends(get_config_store),  # noqa: B008
) -> None:
    """Delete a provider config from the ConfigStore."""
    try:
        deleted = await config_store.delete_provider(provider_id, scope=scope.get_all() or None)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Provider '{provider_id}' not found")
    except HTTPException:
        raise
    except ConfigRevisionConflictError as exc:
        raise HTTPException(status_code=409, detail="Configuration ownership conflict") from exc


@router.post("/providers/{provider_id}/test", response_model=ProviderTestResponse, dependencies=[Depends(debit_runtime_request)])
async def test_provider(
    provider_id: str,
    scope: SessionScope = Depends(get_scope_dep),  # noqa: B008
    settings: Settings = Depends(get_settings_dep),  # noqa: B008
    config_store: ConfigStore = Depends(get_config_store),  # noqa: B008
    runtime_resolver: RuntimeResolver = Depends(get_runtime_resolver),  # noqa: B008
) -> ProviderTestResponse:
    """Test provider connectivity and credentials.

    Resolves the provider config from the store, builds a LangChain model,
    and makes a lightweight call to verify credentials and reachability.
    Returns the actual provider error message on failure so GUI settings pages
    can surface actionable diagnostics.

    Example success response:
        {"success": true, "provider": "openai_compatible", "model": "gpt-4o-mini",
         "message": "Connection successful", "response_preview": "Hello!"}

    Example failure response:
        {"success": false, "provider": "openai_compatible", "model": "gpt-4o-mini",
         "message": "Provider 'openai_compatible' configuration error: The api_key client
                     option must be set ...", "response_preview": null}
    """
    import os

    from langchain_core.messages import HumanMessage

    from server.app.exceptions import LLMProviderConfigError

    # 1. Fetch the provider config
    provider_config = await config_store.get_provider(provider_id, scope=scope.get_all() or None)
    if provider_config is None:
        raise HTTPException(status_code=404, detail=f"Provider '{provider_id}' not found")

    target = SelectedModelTarget.from_provider(provider_config)
    try:
        runtime_resolver.admit_target(target, scope.get_all())
    except LLMProviderConfigError as exc:
        raise HTTPException(status_code=403, detail="Provider binding unavailable") from exc

    # 2. Resolve API key from environment
    api_key = os.environ.get(provider_config.api_key_env) if provider_config.api_key_env else None

    # 3. Build the model — surfaces credential / config errors immediately
    try:
        model = runtime_resolver.build_model(
            provider=provider_config.provider,
            model_id=provider_config.model,
            api_key=api_key,
            base_url=provider_config.base_url,
            region=provider_config.region,
            role_arn=provider_config.role_arn,
        )
    except LLMProviderConfigError:
        return ProviderTestResponse(
            success=False,
            provider=provider_config.provider,
            model=provider_config.model,
            message="provider_configuration_failed",
        )

    # 4. Make a minimal call to verify reachability and credentials
    try:
        response = await model.ainvoke([HumanMessage(content="Reply with one word: hello")])
        preview = str(response.content)[:120] if response.content else ""
        return ProviderTestResponse(
            success=True,
            provider=provider_config.provider,
            model=provider_config.model,
            message="Connection successful",
            response_preview=preview,
        )
    except Exception:
        return ProviderTestResponse(
            success=False,
            provider=provider_config.provider,
            model=provider_config.model,
            message="connection_failed",
        )
