"""Inventory incompatible stored configuration without modifying the database or invoking providers."""

import json
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from server.app.agent.capability_policy import (
    admit_agent_defaults,
    admit_definition,
    admit_profile,
    admit_provider_defaults,
)
from server.app.agent.definition import AgentDefinition
from server.app.agent.resolver import RuntimeResolver, SelectedModelTarget
from server.app.exceptions import LLMProviderConfigError
from server.app.models import PromptConfig, SessionConfig
from server.app.settings import Settings
from server.app.storage.common import canonical_json_digest
from server.app.storage.config_models import (
    GlobalAgentDefaults,
    GlobalProviderDefaults,
    ProviderConfig,
    SandboxProfile,
)
from server.app.storage.config_registry import MemoryConfigRegistry
from server.app.storage.config_store import DefaultConfigStore


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _ambiguous_entities(
    scopes: dict[tuple[str, str], list[tuple[int, dict[str, str]]]],
) -> list[dict[str, str]]:
    conflicts: set[tuple[str, str]] = set()
    for (kind, name), rows in scopes.items():
        for (_, left), (_, right) in combinations(rows, 2):
            if len(left) != len(right) or any(
                k in right and right[k] != v for k, v in left.items()
            ):
                continue
            candidate = left | right
            matches = [
                (len(scope), ref) for ref, scope in rows if scope.items() <= candidate.items()
            ]
            depth = max(size for size, _ in matches)
            winners = [ref for size, ref in matches if size == depth]
            if len(winners) > 1:
                conflicts.update((kind, f"{name}@{ref}") for ref in winners)
    return [
        {"kind": kind, "record": ref, "field": "ambiguous_scope"} for kind, ref in sorted(conflicts)
    ]


async def inspect_configuration(database_url: str, settings: Settings) -> list[dict[str, str]]:
    url = make_url(database_url)
    backend = url.get_backend_name()
    if backend == "sqlite":
        if not url.database or not Path(url.database).is_file():
            raise ValueError("An existing SQLite database is required")
        url = url.set(drivername="sqlite+aiosqlite")
    elif backend == "postgresql":
        url = url.set(drivername="postgresql+asyncpg")
    else:
        raise ValueError("Select a SQLite or PostgreSQL database")

    engine = create_async_engine(url)
    errors = []
    scopes: dict[tuple[str, str], list[tuple[int, dict[str, str]]]] = {}
    store = DefaultConfigStore(MemoryConfigRegistry())
    resolver = RuntimeResolver(store, settings)
    try:
        async with engine.begin() as db:
            await db.execute(
                text(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                    if backend == "postgresql"
                    else "PRAGMA query_only=ON"
                )
            )
            if backend == "sqlite":
                await db.execute(text("BEGIN"))
            # Only validated profiles and provider rows enter the in-memory lookup index.
            queries = [
                (
                    "entity",
                    "SELECT id AS row_id, name AS ref, entity_type AS kind, scope, definition AS payload FROM config_entities ORDER BY CASE WHEN entity_type='sandbox_profile' THEN 0 WHEN entity_type='provider' THEN 1 ELSE 2 END, id",
                ),
                (
                    "session",
                    "SELECT id AS ref, scopes AS scope, config AS payload FROM sessions ORDER BY id",
                ),
                (
                    "manifest",
                    "SELECT id AS ref, effective_scope AS scope, runtime_manifest AS payload FROM session_runs ORDER BY id",
                ),
            ]
            for source, query in queries:
                rows = await db.stream(text(query))
                async for row in rows.mappings():
                    kind = row.get("kind", source)
                    ref = row["ref"]
                    field = kind
                    try:
                        scope, data = _json(row["scope"]) or {}, _json(row["payload"]) or {}
                        if kind in {"provider", "sandbox_profile"} or (
                            kind == "agent" and ref == "__defaults__"
                        ):
                            scopes.setdefault((kind, ref), []).append((row["row_id"], scope))
                        if kind == "sandbox_profile":
                            profile = SandboxProfile.model_validate(data)
                            admit_profile(
                                profile, profile.default_execution_role_arn, scope, settings
                            )
                            await store.upsert_sandbox_profile(
                                profile.model_copy(update={"scope": scope})
                            )
                        elif kind == "provider" and ref == "__global__":
                            defaults = GlobalProviderDefaults.model_validate(data)
                            field = "system_prompt"
                            PromptConfig(
                                type=defaults.system_prompt_type, value=defaults.system_prompt_value
                            ).admitted(settings)
                            field = "provider"
                            admit_provider_defaults(defaults, scope, settings)
                        elif kind == "provider":
                            provider = ProviderConfig.model_validate(data)
                            resolver.admit_target(
                                SelectedModelTarget.from_provider(provider),
                                scope,
                                require_credential=False,
                            )
                            await store.upsert_provider(
                                provider.model_copy(update={"scope": scope})
                            )
                        elif kind == "agent":
                            if ref == "__defaults__":
                                agent_defaults = GlobalAgentDefaults.model_validate(data)
                                await admit_agent_defaults(agent_defaults, scope, store, settings)
                            else:
                                await admit_definition(
                                    AgentDefinition.model_validate(data), scope, store, settings
                                )
                        elif kind == "session":
                            config = SessionConfig.model_validate(data)
                            if config.provider or config.model or config.provider_id:
                                field = "config.provider"
                                target = await resolver.select_model_target_for_session(
                                    SimpleNamespace(config=config), scope
                                )
                                resolver.admit_target(target, scope, require_credential=False)
                        elif kind == "manifest" and data:
                            field = "agent.definition"
                            definition = AgentDefinition.model_validate(data["agent"]["definition"])
                            await admit_definition(definition, scope, store, settings)
                            field = "dependencies.provider"
                            dependencies = data["dependencies"]
                            if selection := dependencies.get("provider"):
                                target = SelectedModelTarget.from_manifest(selection["target"])
                                resolver.admit_target(target, scope, require_credential=False)
                            field = "dependencies.sandbox_profile"
                            if sandbox := dependencies.get("sandbox_profile"):
                                profile = SandboxProfile.model_validate(sandbox["definition"])
                                current = await store.get_sandbox_profile(profile.name, scope)
                                if not current or sandbox["digest"] != canonical_json_digest(
                                    current.model_dump(mode="json")
                                ):
                                    raise ValueError("Pinned profile unavailable")
                                admit_profile(
                                    profile,
                                    definition.config.sandbox_execution_role_arn
                                    or profile.default_execution_role_arn,
                                    scope,
                                    settings,
                                )
                    except (
                        ValidationError,
                        LLMProviderConfigError,
                        KeyError,
                        TypeError,
                        ValueError,
                    ) as exc:
                        if isinstance(exc, ValidationError) and exc.errors():
                            # Only schema field names may appear in the report. Dynamic map keys may be sensitive.
                            location = exc.errors()[0]["loc"]
                            if location and location[0] in {
                                "middleware",
                                "response_format",
                                "config",
                                "mcp",
                                "subagents",
                                "async_subagents",
                            }:
                                field = str(location[0])
                        errors.append({"kind": kind, "record": ref, "field": field})
    finally:
        await engine.dispose()
    return errors + _ambiguous_entities(scopes)
