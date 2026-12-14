"""Compose a fresh Deep Agent graph for the selected sandbox and session."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple, cast

import structlog
from deepagents import create_deep_agent as _create_deep_agent

from server.app.capability_bindings import CapabilityDeniedError, admit_delegate
from server.app.declarative import OutputFormat, resolve_output_schema
from server.app.storage.common import canonical_json_digest

logger = structlog.get_logger(__name__)

from server.app.agent.definition import PublicationPolicy, SubagentDefinition  # noqa: E402
from server.app.agent.mcp_client import McpServerConfig, load_mcp_tools_per_server  # noqa: E402
from server.app.agent.middleware import (  # noqa: E402
    CognitionObservabilityMiddleware,
    CognitionStreamingMiddleware,
    ToolArgumentValidationMiddleware,
    ToolSecurityMiddleware,
    ToolVisibilityMiddleware,
    TrustedRuntimeContextMiddleware,
)
from server.app.agent.prompts import SYSTEM_PROMPT  # noqa: E402
from server.app.agent.sandbox_backend import create_sandbox_backend  # noqa: E402
from server.app.execution.initialization import bind_runtime_initializer  # noqa: E402
from server.app.observability import (  # noqa: E402
    SANDBOX_LIFECYCLE_DURATION,
    SANDBOX_LIFECYCLE_TOTAL,
    STRICT_EXECUTION_REJECTIONS_TOTAL,
)
from server.app.settings import Settings, get_settings  # noqa: E402
from server.app.storage.config_models import SandboxProfile  # noqa: E402
from server.app.storage.config_store import ConfigStore  # noqa: E402

DeepAgentResponseFormat = Any
create_deep_agent: Any = _create_deep_agent


@dataclass
class CognitionContext:
    """Invocation context passed to each agent run.

    LangGraph threads this through ``runtime.context`` so nodes and middleware
    can scope Store namespaces to the builder-authorized effective scope
    without needing to pass scope explicitly through every tool call.

    Attributes:
        effective_scope: Builder-defined scope key-value pairs (e.g.
            ``{"tenant": "acme", "project": "ios", "end_user": "user_123"}``).
            Cognition does not hardcode a vocabulary — builders own scope keys.
        session_id: Cognition session identifier, when available.
        task_id: Durable task owner, required for outbound A2A across run attempts.
        thread_id: LangGraph checkpoint thread id, when available.
        agent_name: Agent definition bound to the session, when available.
        metadata: Builder-provided session metadata. This is not a secret channel.
        request_deadline: Absolute Unix-millisecond execution deadline, when configured.
    """

    effective_scope: dict[str, str] = field(default_factory=dict)
    session_id: str | None = None
    run_id: str | None = None
    thread_id: str | None = None
    agent_name: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)
    request_deadline: int | None = None
    # Process-local invocation state. This field is supplied for every run and
    # is intentionally absent from durable checkpoints and manifests.
    sandbox_backend: Any | None = field(default=None, repr=False)
    task_id: str | None = None
    outbound_a2a_target: Any | None = field(default=None, repr=False)
    outbound_a2a_transport: Any | None = field(default=None, repr=False)
    outbound_a2a_store: Any | None = field(default=None, repr=False)

    @classmethod
    def from_scope(
        cls,
        scope: dict[str, str] | None,
        *,
        session_id: str | None = None,
        run_id: str | None = None,
        thread_id: str | None = None,
        agent_name: str | None = None,
        metadata: dict[str, str] | None = None,
        request_deadline: int | None = None,
        sandbox_backend: Any | None = None,
        task_id: str | None = None,
        outbound_a2a_target: Any | None = None,
        outbound_a2a_transport: Any | None = None,
        outbound_a2a_store: Any | None = None,
    ) -> CognitionContext:
        return cls(
            effective_scope=dict(scope or {}),
            session_id=session_id,
            run_id=run_id,
            thread_id=thread_id,
            agent_name=agent_name,
            metadata=dict(metadata or {}),
            request_deadline=request_deadline,
            sandbox_backend=sandbox_backend,
            task_id=task_id,
            outbound_a2a_target=outbound_a2a_target,
            outbound_a2a_transport=outbound_a2a_transport,
            outbound_a2a_store=outbound_a2a_store,
        )


def _async_subagent_dict(async_subagent: Any) -> dict[str, Any]:
    if hasattr(async_subagent, "model_dump"):
        return cast(dict[str, Any], async_subagent.model_dump(exclude_none=True))
    if isinstance(async_subagent, Mapping):
        return dict(async_subagent)
    return {
        "name": getattr(async_subagent, "name", ""),
        "description": getattr(async_subagent, "description", ""),
        "graph_id": getattr(async_subagent, "graph_id", ""),
        "url": getattr(async_subagent, "url", ""),
    }


def _resolve_async_subagents(async_subagents: Sequence[Any] | None, settings: Settings, scope: dict[str, str]) -> list[dict[str, Any]]:
    if not async_subagents:
        return []
    resolved: list[dict[str, Any]] = []
    for item in async_subagents:
        data = _async_subagent_dict(item)
        admit_delegate(settings.async_delegate_bindings, data.get("url"), str(data["graph_id"]), scope)
        spec = {
            "name": str(data["name"]),
            "description": str(data["description"]),
            "graph_id": str(data["graph_id"]),
        }
        if data.get("url"):
            spec["url"] = str(data["url"])
        resolved.append(spec)
    return resolved


def _context_policy_enables_summarization_tool(context_policy: Any | None) -> bool:
    if context_policy is None:
        return False
    if hasattr(context_policy, "summarization_enabled"):
        return bool(context_policy.summarization_enabled)
    if isinstance(context_policy, Mapping):
        return bool(context_policy.get("summarization_enabled", False))
    return False


def _permission_dict(permission: Any) -> dict[str, Any]:
    if hasattr(permission, "model_dump"):
        return cast(dict[str, Any], permission.model_dump())
    if isinstance(permission, Mapping):
        return dict(permission)
    return {
        "operations": list(getattr(permission, "operations", [])),
        "paths": list(getattr(permission, "paths", [])),
        "mode": getattr(permission, "mode", "allow"),
    }


def _resolve_filesystem_permissions(permissions: Sequence[Any] | None) -> list[Any] | None:
    if not permissions:
        return None

    from deepagents.middleware.filesystem import FilesystemPermission

    return [FilesystemPermission(**_permission_dict(permission)) for permission in permissions]


class CognitionAgentResult(NamedTuple):
    agent: Any
    sandbox_backend: Any | None = None


@dataclass
class CognitionAgentParams:
    """Parameter object for create_cognition_agent().

    Replaces the previous 17-arg signature with a single structured object.
    Callers construct this explicitly, making it clear what inputs affect the
    agent graph.
    """

    project_path: str | Path
    model: Any = None
    store: Any = None
    artifact_store: Any = None
    checkpointer: Any = None
    system_prompt: str | None = None
    memory: Sequence[str] | None = None
    subagents: Sequence[Any] | None = None
    async_subagents: Sequence[Any] | None = None
    interrupt_on: Mapping[str, Any] | None = None
    permissions: Sequence[Any] | None = None
    response_format: OutputFormat | type[Any] | None = None
    tool_token_limit_before_evict: int | None = None
    context_policy: Any | None = None
    excluded_tools: Sequence[str] | None = None
    blocked_tools: Sequence[str] | None = None
    middleware: Sequence[Any] | None = None
    tools: Sequence[Any] | None = None
    settings: Settings | None = None
    mcp_configs: Sequence[McpServerConfig] | None = None
    mcp_oauth_repository: Any | None = None
    mcp_readiness_repository: Any | None = None
    scope: dict[str, str] | None = None
    config_store: ConfigStore | None = None
    publication_policy: PublicationPolicy | None = None
    publication_agent_name: str | None = None
    publication_agent_source: str | None = None
    sandbox_profile: str | None = None
    sandbox_execution_role_arn: str | None = None
    model_cache_key: str | None = None
    manifest_digest: str | None = None
    pinned_sandbox_profile_config: SandboxProfile | None = None
    enable_outbound_a2a: bool = False
    # Internal session ownership hook; not an agent-definition/configuration field.
    _sandbox_acquirer: Callable[[str, Callable[[], Any]], Any] | None = field(
        default=None, repr=False
    )


def _create_sandbox(
    project_path: Path,
    sandbox_id: str,
    settings: Settings,
    k8s_labels: dict[str, str] | None,
    sandbox_profile: str | None = None,
    sandbox_execution_role_arn: str | None = None,
    sandbox_profile_config: SandboxProfile | None = None,
    acquirer: Callable[[str, Callable[[], Any]], Any] | None = None,
    runtime_initializer: Callable[[str], dict[str, Any]] | None = None,
    shell_file_tools: bool = False,
) -> Any:
    if acquirer is not None:
        construction_settings = {
            key: value for key, value in settings.model_dump(mode="json").items()
            if key.startswith(("sandbox_", "docker_", "k8s_"))
            or key == "unsafe_local_execution"
        }
        identity = hashlib.sha256(json.dumps({
            "settings": construction_settings,
            "path": str(project_path), "id": sandbox_id, "labels": k8s_labels,
            "profile": sandbox_profile or settings.aws_lambda_microvm_default_profile,
            "role": sandbox_execution_role_arn, "shell_file_tools": shell_file_tools,
            "profile_config": sandbox_profile_config.model_dump(mode="json")
            if sandbox_profile_config is not None else None,
        }, sort_keys=True).encode()).hexdigest()
        return acquirer(identity, lambda: _create_sandbox(
            project_path, sandbox_id, settings, k8s_labels, sandbox_profile,
            sandbox_execution_role_arn, sandbox_profile_config,
            runtime_initializer=runtime_initializer, shell_file_tools=shell_file_tools,
        ))
    start = time.monotonic()
    outcome = "success"
    if settings.sandbox_backend == "local" and not settings.unsafe_local_execution:
        outcome = "rejected"
        STRICT_EXECUTION_REJECTIONS_TOTAL.labels(reason="local_execution").inc()
        SANDBOX_LIFECYCLE_TOTAL.labels(
            backend=settings.sandbox_backend,
            stage="create",
            outcome=outcome,
        ).inc()
        SANDBOX_LIFECYCLE_DURATION.labels(
            backend=settings.sandbox_backend,
            stage="create",
        ).observe(time.monotonic() - start)
        raise RuntimeError(
            "Local execution is disabled. Select a production sandbox backend or "
            "set COGNITION_ALLOW_UNSAFE_LOCAL_EXECUTION=true for standalone development."
        )
    resolved_profile = sandbox_profile or settings.aws_lambda_microvm_default_profile
    try:
        return create_sandbox_backend(
            root_dir=project_path,
            sandbox_id=sandbox_id,
            sandbox_backend=settings.sandbox_backend,
            docker_image=settings.docker_image,
            docker_network=settings.docker_network,
            docker_memory_limit=settings.docker_memory_limit,
            docker_cpu_limit=settings.docker_cpu_limit,
            docker_host_workspace="",
            sandbox_workspace_root=settings.sandbox_workspace_root,
            k8s_template=settings.k8s_sandbox_template,
            k8s_namespace=settings.k8s_sandbox_namespace,
            k8s_router_url=settings.k8s_sandbox_router_url,
            k8s_ttl=settings.k8s_sandbox_ttl,
            k8s_warm_pool=settings.k8s_sandbox_warm_pool,
            labels=k8s_labels or None,
            aws_lambda_microvm_profile=resolved_profile,
            shell_file_tools=shell_file_tools,
            aws_lambda_microvm_execution_role_arn=sandbox_execution_role_arn,
            aws_lambda_microvm_profile_config=sandbox_profile_config,
            runtime_initializer=runtime_initializer,
        )
    except Exception:
        outcome = "failure"
        raise
    finally:
        SANDBOX_LIFECYCLE_TOTAL.labels(
            backend=settings.sandbox_backend,
            stage="create",
            outcome=outcome,
        ).inc()
        SANDBOX_LIFECYCLE_DURATION.labels(
            backend=settings.sandbox_backend,
            stage="create",
        ).observe(time.monotonic() - start)


async def _resolve_sandbox_profile_config(
    *,
    settings: Settings,
    config_store: ConfigStore | None,
    profile_name: str,
    scope: dict[str, str] | None,
) -> SandboxProfile | None:
    """Resolve a trusted SandboxProfile only when the Lambda backend is active."""
    if settings.sandbox_backend != "aws_lambda_microvm":
        return None
    if config_store is None:
        raise RuntimeError(
            "COGNITION_SANDBOX_BACKEND=aws_lambda_microvm requires ConfigStore "
            f"access to resolve SandboxProfile {profile_name!r}."
        )
    profile = await config_store.get_sandbox_profile(profile_name, scope)
    if profile is None:
        raise RuntimeError(
            f"SandboxProfile {profile_name!r} was not found for the current scope. "
            "Register it through /sandbox/profiles or seed sandbox_profiles in "
            ".cognition/config.yaml before selecting the aws_lambda_microvm backend."
        )
    return profile


def _child_requires_bounded_files(child: Any) -> bool:
    """A shared backend must honor a child's independent filesystem or approval policy."""
    if isinstance(child, SubagentDefinition):
        child = child.model_dump(exclude_none=True)
    if not isinstance(child, dict):
        return True
    return bool(
        child.get("permissions") or child.get("middleware") or "tools" in child
        or "execute" in (child.get("interrupt_on") or {})
    )


def _inject_subagent_middleware(subagents: list[Any], middleware: list[Any]) -> list[Any]:
    """Inject Cognition security/observability middleware into subagent specs.

    Without this, blocked tools can be called through subagents without audit
    logging or prevention — a security bypass.
    """
    security_middleware = [
        m
        for m in middleware
        if isinstance(m, (
            ToolSecurityMiddleware, ToolVisibilityMiddleware, TrustedRuntimeContextMiddleware,
            ToolArgumentValidationMiddleware, CognitionObservabilityMiddleware,
        ))
    ]
    if not security_middleware:
        return subagents

    result: list[Any] = []
    for s in subagents:
        if isinstance(s, dict):
            if "graph_id" in s:
                result.append(s)
                continue
            # The parent's policy remains authoritative even if a child supplies
            # a middleware instance of the same class with different settings.
            inherited_types = tuple(type(m) for m in security_middleware)
            existing = [m for m in s.get("middleware", []) if not isinstance(m, inherited_types)]
            result.append({**s, "middleware": [*existing, *security_middleware]})
        else:
            result.append(s)
    return result


async def create_cognition_agent(params: CognitionAgentParams) -> CognitionAgentResult:
    """Create a Deep Agent for the Cognition system.

    Args:
        params: Structured agent configuration. See CognitionAgentParams.

    Returns:
        Configured Deep Agent ready to handle coding tasks with multi-step support.
    """
    settings = params.settings or get_settings()
    project_path = Path(params.project_path).resolve()

    sandbox_id = "cognition-" + canonical_json_digest({"workspace": str(project_path), "scope": params.scope or {}})[:32]
    k8s_labels = {"cognition.io/assignment": canonical_json_digest(
        {"session": sandbox_id, "scope": params.scope or {}}
    )[:32]}

    config_store = params.config_store
    resolved_sandbox_profile = params.sandbox_profile or settings.aws_lambda_microvm_default_profile
    current_profile = await _resolve_sandbox_profile_config(
        settings=settings,
        config_store=config_store,
        profile_name=resolved_sandbox_profile,
        scope=params.scope,
    )
    sandbox_profile_config = params.pinned_sandbox_profile_config
    if sandbox_profile_config is not None and settings.sandbox_backend == "aws_lambda_microvm":
        if (
            current_profile is None
            or sandbox_profile_config.model_dump() != current_profile.model_dump()
        ):
            raise RuntimeError(
                "Pinned sandbox profile no longer matches current authorized configuration"
            )
    else:
        sandbox_profile_config = current_profile

    if sandbox_profile_config is not None:
        from server.app.agent.capability_policy import admit_profile
        role = params.sandbox_execution_role_arn or sandbox_profile_config.default_execution_role_arn
        admit_profile(sandbox_profile_config, role, params.scope or {}, settings)

    runtime_initializer = None
    if sandbox_profile_config is not None and sandbox_profile_config.runtime_initialization_required:
        if settings.sandbox_initialization_url is None or settings.sandbox_initialization_token is None:
            raise RuntimeError("Required sandbox initialization authority is not configured")
        runtime_initializer = bind_runtime_initializer(
            url=str(settings.sandbox_initialization_url),
            token=settings.sandbox_initialization_token,
            scope=dict(params.scope or {}),
            profile_name=resolved_sandbox_profile,
            image_arn=sandbox_profile_config.image_arn,
            image_version=sandbox_profile_config.image_version,
            maximum_duration_seconds=sandbox_profile_config.maximum_duration_seconds,
            ca_file=settings.sandbox_initialization_ca_file,
        )

    defaults_resolved = False
    agent_defaults: Any = None

    async def _defaults() -> Any:
        nonlocal defaults_resolved, agent_defaults
        if not defaults_resolved and config_store is not None:
            agent_defaults = await config_store.get_global_agent_defaults(params.scope)
            defaults_resolved = True
        return agent_defaults

    if params.memory is not None:
        agent_memory = list(params.memory)
    else:
        defaults = await _defaults()
        agent_memory = defaults.memory if defaults else ["AGENTS.md"]

    if params.subagents is not None:
        raw_subagents = list(params.subagents)
    else:
        defaults = await _defaults()
        raw_subagents = list(defaults.subagents) if defaults else []

    if params.async_subagents is not None:
        raw_async_subagents = list(params.async_subagents)
    else:
        defaults = await _defaults()
        raw_async_subagents = list(defaults.async_subagents) if defaults else []

    agent_interrupt_on: dict[str, Any]
    agent_permissions: Sequence[Any] | None
    agent_response_format: OutputFormat | type[Any] | None = params.response_format
    agent_context_policy = params.context_policy

    if params.permissions is not None:
        agent_permissions = list(params.permissions)
    else:
        defaults = await _defaults()
        agent_permissions = (
            list(defaults.permissions) if defaults and defaults.permissions else None
        )

    if params.interrupt_on is not None:
        agent_interrupt_on = dict(params.interrupt_on)
    else:
        defaults = await _defaults()
        if defaults:
            agent_interrupt_on = dict(defaults.interrupt_on)
        else:
            agent_interrupt_on = {}

    defaults = await _defaults()
    if defaults:
        if agent_response_format is None:
            agent_response_format = defaults.response_format
        if agent_context_policy is None:
            agent_context_policy = defaults.context_policy

    settings_blocked_tools = settings.blocked_tools if hasattr(settings, "blocked_tools") else []
    excluded_tools = sorted({*(str(tool) for tool in (params.excluded_tools or []))})
    blocked_tools = sorted(
        {
            *(str(tool) for tool in settings_blocked_tools),
            *(str(tool) for tool in (params.blocked_tools or [])),
        }
    )

    # ToolSecurityMiddleware checks the named Agent tool. Trusted file operations
    # can use the command transport even when the Agent cannot invoke execute.
    shell_file_tools = (
        settings.sandbox_backend == "aws_lambda_microvm"
        and "execute" not in agent_interrupt_on
        and not agent_permissions
        and not any(_child_requires_bounded_files(child) for child in raw_subagents)
        # Middleware may observe or restrict file operations. Each installed
        # instance must explicitly declare compatibility with shell-backed files.
        and all(
            getattr(middleware, "requires_bounded_files", True) is False
            for middleware in (params.middleware or ())
        )
    )
    construct_sandbox = partial(_create_sandbox,
        project_path,
        sandbox_id,
        settings,
        k8s_labels,
        sandbox_profile=resolved_sandbox_profile,
        sandbox_execution_role_arn=params.sandbox_execution_role_arn,
        sandbox_profile_config=sandbox_profile_config,
        acquirer=params._sandbox_acquirer,
        shell_file_tools=shell_file_tools,
        runtime_initializer=runtime_initializer,
    )
    sandbox_backend = (
        await asyncio.to_thread(construct_sandbox)
        if params._sandbox_acquirer is not None else construct_sandbox()
    )

    agent_skills = [sandbox_backend.skills_root]

    routes: dict[str, Any] = {}
    if params.artifact_store is not None:
        from server.app.agent.artifacts_backend import ArtifactBackend

        artifact_backend = ArtifactBackend(artifact_store=params.artifact_store, scope=params.scope)
        for path in ("/scratch/", "/artifacts/", "/files/", "/contracts/", "/evals/", "/memories/", "/policies/"):
            routes[path] = artifact_backend

    # Deep Agents 0.7 deliberately accepts only initialized backend instances,
    # not runtime factories. A compiled graph therefore captures its sandbox;
    # caching that graph would cross a session's execution boundary. Build each
    # run with its assigned sandbox instead of retaining a stale graph.
    if routes:
        from deepagents.backends.composite import CompositeBackend

        backend = CompositeBackend(default=sandbox_backend, routes=routes)
    else:
        backend = sandbox_backend

    if params.system_prompt:
        prompt = params.system_prompt
    else:
        if config_store is not None:
            prov_defaults = await config_store.get_global_provider_defaults(params.scope)
            prompt_type = prov_defaults.system_prompt_type
            prompt_value = prov_defaults.system_prompt_value
            from server.app.models import PromptConfig

            try:
                admitted = PromptConfig(type=prompt_type, value=prompt_value).admitted(settings)
                prompt = admitted.get_prompt_text(str(settings.workspace_path / ".cognition" / "prompts"))
            except FileNotFoundError:
                if prompt_type != "file" or prompt_value != "system" or admitted.value != "system.md":
                    raise ValueError("Registered prompt unavailable") from None
                prompt = SYSTEM_PROMPT
        else:
            prompt = SYSTEM_PROMPT

    agent_middleware = list(params.middleware) if params.middleware else []
    if settings.artifact_publication_enabled:
        from server.app.agent.publication import PublicationMiddleware
        from server.app.agent.publication_policy import CurrentPublicationPolicy, PublicationLimits
        from server.app.storage.artifact_store import S3ArtifactStore

        limits = PublicationLimits(
            enabled=True,
            inline_limit=settings.artifact_publication_inline_max_bytes,
            max_bytes=settings.artifact_publication_max_bytes,
            require_agent_policy=settings.artifact_publication_require_agent_policy,
        )
        limits = limits.narrow(params.publication_policy) if params.publication_agent_name is None else limits
        policy_resolver = None
        if params.publication_agent_name is not None:
            if config_store is None:
                raise ValueError("Publication requires the current Agent configuration")
            source = params.publication_agent_source
            if source is None:
                record = await config_store.get_agent_record(
                    params.publication_agent_name, params.scope or {}
                )
                source = record.source if record is not None else "file"
            if source not in {"api", "file"}:
                raise ValueError("Invalid publication Agent source")
            policy_resolver = CurrentPublicationPolicy(
                config_store, params.publication_agent_name,
                tuple(sorted((params.scope or {}).items())),
                cast(Any, source), limits,
            )
            limits = await policy_resolver()
        if limits.enabled:
            publication_store = params.artifact_store
            if not isinstance(publication_store, S3ArtifactStore) or not hasattr(
                sandbox_backend, "download_file_bounded"
            ):
                raise ValueError("Artifact publication requires S3 and a bounded-download sandbox")
            agent_middleware.append(PublicationMiddleware(
                sandbox_backend, publication_store, params.scope or {},
                inline_limit=limits.inline_limit,
                max_bytes=limits.max_bytes,
                policy_resolver=policy_resolver,
                agent_name=params.publication_agent_name,
            ))

    agent_tools = list(params.tools) if params.tools else []

    if (
        params.enable_outbound_a2a and settings.outbound_a2a_enabled
        and "a2a_peer_send" not in blocked_tools
        and "a2a_peer_send" not in excluded_tools
    ):
        if not any(getattr(tool, "name", None) == "a2a_peer_send" for tool in agent_tools):
            from server.app.agent.outbound_a2a import create_a2a_peer_send_tool

            agent_tools.append(create_a2a_peer_send_tool())
    else:
        agent_tools = [tool for tool in agent_tools if getattr(tool, "name", None) != "a2a_peer_send"]

    if params.mcp_configs:
        from server.app.agent.mcp_client import (
            _build_mcp_callbacks,
        )

        if params.mcp_configs:
            if not settings.mcp_outbound_transport_enabled:
                STRICT_EXECUTION_REJECTIONS_TOTAL.labels(reason="mcp_outbound_transport").inc()
                raise RuntimeError(
                    "Outbound MCP transport is disabled. Set "
                    "COGNITION_MCP_OUTBOUND_TRANSPORT_ENABLED=true and configure "
                    "COGNITION_MCP_ALLOWED_ORIGINS for approved MCP origins."
                )
            try:
                mcp_callbacks = _build_mcp_callbacks()
                mcp_tools = await load_mcp_tools_per_server(
                    params.mcp_configs,
                    settings,
                    callbacks=mcp_callbacks,
                    oauth_repository=params.mcp_oauth_repository,
                    readiness_repository=params.mcp_readiness_repository,
                )
                agent_tools.extend(mcp_tools)
                logger.info("MCP tools loaded", count=len(mcp_tools))
            except Exception as e:
                logger.error("Failed to initialize MCP tools", error_type=type(e).__name__)
                raise RuntimeError("Configured MCP tools failed to initialize") from e

    if _context_policy_enables_summarization_tool(agent_context_policy):
        try:
            from deepagents.middleware.summarization import (
                create_summarization_tool_middleware,
            )

            agent_middleware.append(create_summarization_tool_middleware(params.model, backend))
        except Exception as e:
            logger.warning(
                "Failed to add Deep Agents summarization tool",
                error_type=type(e).__name__,
            )

    agent_middleware.extend(
        [
            CognitionObservabilityMiddleware(),
            CognitionStreamingMiddleware(),
            TrustedRuntimeContextMiddleware(),
            ToolVisibilityMiddleware(excluded_tools=excluded_tools),
            ToolSecurityMiddleware(blocked_tools=blocked_tools),
            ToolArgumentValidationMiddleware(),
        ]
    )

    from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT

    from server.app.agent.definition import AgentConfig
    from server.app.agent.resolver import RuntimeResolver

    agent_subagents: list[Any] = []
    for child in raw_subagents:
        if isinstance(child, SubagentDefinition):
            child = child.model_dump(exclude_none=True)
        if not isinstance(child, dict):
            raise ValueError("A delegated agent requires an explicit definition")
        spec = {**child, "description": child.get("description") or ""}
        child_config = AgentConfig.model_validate(spec.pop("config", {}))
        if child_config.provider or child_config.model:
            resolver = RuntimeResolver(config_store, settings)
            target = resolver.declared_target(child_config.provider, child_config.model, params.scope or {})
            resolved = resolver.resolve_model_config_for_target(target, scope=params.scope or {}, session=None, agent_def=None)
            spec["model"] = resolver.build_model(provider=resolved.provider, model_id=resolved.model_id,
                base_url=resolved.base_url, api_key=resolved.api_key, region=resolved.region, role_arn=resolved.role_arn,
                temperature=child_config.temperature, max_tokens=child_config.max_tokens)
        # A provider:model string would let the framework construct its own
        # client. The execution graph supplies the already admitted parent model.
        if isinstance(spec.get("model"), str):
            raise CapabilityDeniedError("A child model requires a resolved provider binding")
        if agent_permissions and "permissions" in spec:
            # Narrow the inherited rules. A child cannot independently introduce
            # an allow exception into a parent's ordered permission list.
            parent = [_permission_dict(rule) for rule in agent_permissions]
            restrictions = [_permission_dict(rule) for rule in spec["permissions"]]
            if any(rule["mode"] == "allow" and rule not in parent for rule in restrictions):
                raise CapabilityDeniedError("Child filesystem permission exceeds parent policy")
            spec["permissions"] = _resolve_filesystem_permissions(
                [rule for rule in restrictions if rule["mode"] == "deny"] + parent
            )
        if agent_interrupt_on and "interrupt_on" in spec:
            spec["interrupt_on"] = {**spec["interrupt_on"], **agent_interrupt_on}
        child_middleware = [ToolVisibilityMiddleware(sorted(set(excluded_tools) | set(child_config.excluded_tools)))
            if isinstance(m, ToolVisibilityMiddleware) else ToolSecurityMiddleware(sorted(set(blocked_tools) | set(child_config.blocked_tools)))
            if isinstance(m, ToolSecurityMiddleware) else m for m in agent_middleware]
        agent_subagents.extend(_inject_subagent_middleware([spec], child_middleware))
    if not any(child["name"] == GENERAL_PURPOSE_SUBAGENT["name"] for child in agent_subagents):
        agent_subagents.extend(_inject_subagent_middleware([{**GENERAL_PURPOSE_SUBAGENT, "skills": agent_skills}], agent_middleware))
    agent_subagents.extend(_resolve_async_subagents(raw_async_subagents, settings, params.scope or {}))


    logger.debug(
        "creating_deep_agent",
        skills=agent_skills,
        backend_type="runtime_factory",
        has_composite_routes=bool(routes),
    )

    resolved_response_format = _runtime_response_format(params.model, agent_response_format)

    create_kwargs = cast(
        Any,
        {
            "model": params.model,
            "tools": agent_tools,
            "system_prompt": prompt,
            "backend": backend,
            "checkpointer": params.checkpointer,
            "store": params.store,
            "context_schema": CognitionContext,
            "memory": agent_memory,
            "skills": agent_skills,
            "subagents": cast(Any, agent_subagents),
            "interrupt_on": cast(Any, agent_interrupt_on),
            "response_format": resolved_response_format,
            "middleware": agent_middleware,
        },
    )
    if agent_permissions is not None:
        create_kwargs["permissions"] = _resolve_filesystem_permissions(agent_permissions)

    agent = cast(Any, create_deep_agent)(**create_kwargs)

    result = CognitionAgentResult(agent=agent, sandbox_backend=sandbox_backend)

    return result


def _runtime_response_format(model: Any, schema: OutputFormat | type[Any] | None) -> DeepAgentResponseFormat:
    """Select tool validation for Bedrock's legacy InvokeModel adapter."""
    resolved = _resolve_response_format(schema)
    if resolved is not None and getattr(model, "_llm_type", None) == "amazon_bedrock_chat":
        from langchain.agents.structured_output import ToolStrategy

        return ToolStrategy(resolved)
    return resolved


def _resolve_response_format(
    response_format: OutputFormat | type[Any] | None,
) -> dict[str, Any] | type[Any] | None:
    if response_format is None or isinstance(response_format, type):
        return response_format
    return resolve_output_schema(response_format)
