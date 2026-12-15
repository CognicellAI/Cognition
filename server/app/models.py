"""Shared models for Cognition.

Core domain models used across the application.
These are separate from API models to avoid circular imports.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from server.app.settings import Settings

from pydantic import BaseModel

from server.app.declarative import OutputFormat


class SessionStatus(StrEnum):
    """Session lifecycle status enumeration.

    v0.10.0: Expanded to 11 states for long-running agent lifecycles.
    """

    QUEUED = "queued"
    STARTING = "starting"
    ACTIVE = "active"
    IDLE = "idle"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    STALLED = "stalled"
    ABORTING = "aborting"
    ABORTED = "aborted"
    FAILED = "failed"
    DONE = "done"
    EXPIRED = "expired"

    # Legacy aliases for backward compatibility
    INACTIVE = "inactive"
    ERROR = "error"

    @classmethod
    def can_transition(cls, current: SessionStatus | str, target: SessionStatus | str) -> bool:
        """Check if a transition from current to target is valid."""
        current_str = current.value if isinstance(current, SessionStatus) else current
        target_str = target.value if isinstance(target, SessionStatus) else target

        # Terminal states cannot transition out
        if current_str in {"done", "expired"}:
            return False

        # Valid transitions
        valid: dict[str, set[str]] = {
            "queued": {"starting", "failed", "expired"},
            "starting": {"active", "failed"},
            "active": {"idle", "waiting_for_approval", "stalled", "aborting", "failed", "done"},
            "idle": {"active", "stalled", "aborting", "failed", "expired"},
            "waiting_for_approval": {"active", "aborting", "stalled", "failed"},
            "stalled": {"active", "aborting", "failed", "expired"},
            "aborting": {"aborted", "failed"},
            "aborted": set(),
            "failed": set(),
            "done": set(),
            "expired": set(),
            "inactive": {"active", "expired"},
            "error": {"active", "failed"},
        }
        return target_str in valid.get(current_str, set())

    @classmethod
    def is_terminal(cls, status: SessionStatus | str) -> bool:
        """Check if a status is terminal (no further transitions)."""
        status_str = status.value if isinstance(status, SessionStatus) else status
        return status_str in {"done", "aborted", "failed", "expired"}


class RunStatus(StrEnum):
    """Durable execution status for a single session run."""

    QUEUED = "queued"
    STARTING = "starting"
    ACTIVE = "active"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    INTERRUPTED = "interrupted"
    STALLED = "stalled"
    ABORTING = "aborting"
    ABORTED = "aborted"
    FAILED = "failed"
    REJECTED = "rejected"
    DONE = "done"

    @classmethod
    def is_terminal(cls, status: RunStatus | str) -> bool:
        """Check whether a run status is terminal."""
        status_str = status.value if isinstance(status, RunStatus) else status
        return status_str in {"interrupted", "aborted", "failed", "rejected", "done"}


class TaskStatus(StrEnum):
    """Protocol-neutral lifecycle state for a durable unit of requested work."""

    SUBMITTED = "submitted"
    WORKING = "working"
    INPUT_REQUIRED = "input_required"
    AUTH_REQUIRED = "auth_required"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"
    REJECTED = "rejected"

    @classmethod
    def is_terminal(cls, status: TaskStatus | str) -> bool:
        """Return whether a task state is immutable and terminal."""
        value = status.value if isinstance(status, TaskStatus) else status
        return value in {"completed", "failed", "canceled", "rejected"}

    @classmethod
    def can_transition(cls, current: TaskStatus | str, target: TaskStatus | str) -> bool:
        """Return whether the neutral task state transition is valid."""
        current_value = current.value if isinstance(current, TaskStatus) else current
        target_value = target.value if isinstance(target, TaskStatus) else target
        if current_value == target_value:
            return True
        transitions: dict[str, set[str]] = {
            "submitted": {"working", "failed", "canceled", "rejected"},
            "working": {
                "input_required",
                "auth_required",
                "completed",
                "failed",
                "canceled",
                "rejected",
            },
            "input_required": {"working", "failed", "canceled", "rejected"},
            "auth_required": {"working", "failed", "canceled", "rejected"},
            "completed": set(),
            "failed": set(),
            "canceled": set(),
            "rejected": set(),
        }
        return target_value in transitions.get(current_value, set())


class PromptConfig(BaseModel):
    """Prompt configuration with explicit type and value.

    Supports three prompt sources:
    - file: Load from .cognition/prompts/{value}.md
    - inline: Use value directly as prompt text
    - mlflow: Load from MLflow registry (requires mlflow_enabled)

    Examples:
        file: "security-expert" -> loads .cognition/prompts/security-expert.md
        inline: "You are a helpful assistant" -> uses text directly
        mlflow: "my-prompt:v1" -> loads from MLflow registry
    """

    type: Literal["file", "inline", "mlflow"] = "file"
    value: str = "system"

    def admitted(self, settings: Settings | None = None) -> PromptConfig:
        """Resolve a builder-visible prompt name using deployment-owned bindings."""
        from server.app.settings import get_settings

        if self.type == "inline":
            return self
        settings = settings or get_settings()
        registry = (settings.registered_file_prompts if self.type == "file"
                    else settings.registered_mlflow_prompts)
        if self.value not in registry:
            raise ValueError("Unknown registered prompt")
        return PromptConfig(type=self.type, value=registry[self.value])

    def get_prompt_text(self, prompts_dir: str = ".cognition/prompts") -> str:
        """Resolve prompt configuration to actual text.

        Args:
            prompts_dir: Directory for file-type prompts

        Returns:
            Resolved prompt text

        Raises:
            FileNotFoundError: If file-type prompt not found
            RuntimeError: If mlflow-type but MLflow not available
        """
        from pathlib import Path

        if self.type == "inline":
            return self.value

        elif self.type == "file":
            from server.app.execution.workspace_files import open_directory, read_bytes

            relative = Path(self.value)
            if relative.is_absolute() or ".." in relative.parts or not relative.name:
                raise ValueError("Invalid registered prompt path")
            folders: tuple[str, ...]
            directory = Path(prompts_dir)
            if directory.parts[-2:] == (".cognition", "prompts"):
                anchor, folders = str(directory.parent.parent), (".cognition", "prompts")
            else:
                anchor, folders = prompts_dir, ()
            with open_directory(anchor, folders + relative.parts[:-1]) as parent:
                try:
                    data = read_bytes(parent, relative.name + ".md")
                except FileNotFoundError:
                    data = read_bytes(parent, relative.name)
                return data.decode("utf-8")

        elif self.type == "mlflow":
            # Lazy import to avoid dependency when MLflow not used
            try:
                import mlflow  # noqa: F401
                from mlflow.genai import load_prompt

                registered = load_prompt(self.value)
                prompt_text = getattr(registered, "template", registered)
                if not isinstance(prompt_text, str):
                    raise ValueError("Registered prompt must contain text")
                return prompt_text
            except ImportError:
                raise RuntimeError(
                    "MLflow not installed. Install with: pip install mlflow[genai]"
                ) from None
            except Exception as e:
                raise RuntimeError("Failed to load MLflow prompt") from e

        else:
            raise ValueError(f"Unknown prompt type: {self.type}")


class SessionConfig(BaseModel):
    """Session configuration options.

    Provider resolution priority (highest to lowest):
    1. ``provider_id`` — looks up a specific ProviderConfig by ID from the
       ConfigRegistry. Overrides ``provider``/``model``.
    2. ``provider`` + ``model`` — direct provider type / model override.
    3. First enabled ProviderConfig from ConfigRegistry (sorted by priority).
    """

    provider_id: str | None = None
    provider: (
        Literal[
            "openai",
            "anthropic",
            "bedrock",
            "mock",
            "openai_compatible",
            "google_genai",
            "google_vertexai",
        ]
        | None
    ) = None
    model: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    recursion_limit: int | None = None
    response_format: OutputFormat | None = None
    system_prompt: str | None = None  # Kept for backward compatibility


@dataclass
class Session:
    """Core session domain model."""

    id: str
    workspace_path: str
    title: str | None
    thread_id: str
    status: SessionStatus
    config: SessionConfig
    created_at: str
    updated_at: str
    agent_name: str
    message_count: int = 0
    scopes: dict[str, str] = field(default_factory=dict)
    metadata: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        """Convert to dictionary for storage."""
        return {
            "id": self.id,
            "workspace_path": self.workspace_path,
            "title": self.title,
            "thread_id": self.thread_id,
            "status": self.status.value,
            "config": {
                "provider_id": self.config.provider_id,
                "provider": self.config.provider,
                "model": self.config.model,
                "temperature": self.config.temperature,
                "max_tokens": self.config.max_tokens,
                "recursion_limit": self.config.recursion_limit,
                "response_format": self.config.response_format,
                "system_prompt": self.config.system_prompt,
            },
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "message_count": self.message_count,
            "agent_name": self.agent_name,
            "scopes": self.scopes,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Session:
        """Create from dictionary."""
        config_data = data.get("config", {})
        return cls(
            id=data["id"],
            workspace_path=data["workspace_path"],
            title=data.get("title"),
            thread_id=data["thread_id"],
            status=SessionStatus(data.get("status", "active")),
            config=SessionConfig(
                provider_id=config_data.get("provider_id"),
                provider=config_data.get("provider"),
                model=config_data.get("model"),
                temperature=config_data.get("temperature"),
                max_tokens=config_data.get("max_tokens"),
                recursion_limit=config_data.get("recursion_limit"),
                response_format=config_data.get("response_format"),
                system_prompt=config_data.get("system_prompt"),
            ),
            created_at=data["created_at"],
            updated_at=data["updated_at"],
            agent_name=data["agent_name"],
            message_count=data.get("message_count", 0),
            scopes=data.get("scopes", {}),
            metadata=data.get("metadata", {}),
        )


@dataclass
class ToolCall:
    """Tool call invocation details."""

    name: str
    args: dict[str, Any]
    id: str


@dataclass
class Message:
    """Core message domain model."""

    id: str
    session_id: str
    role: Literal["user", "assistant", "system", "tool"]
    content: str | None
    parent_id: str | None
    created_at: datetime
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None
    token_count: int | None = None
    model_used: str | None = None
    metadata: dict[str, Any] | None = None


@dataclass
class RuntimeTask:
    """Durable protocol-neutral unit of requested agent work."""

    id: str
    context_id: str
    session_id: str
    agent_name: str
    status: TaskStatus
    effective_scope: dict[str, str]
    created_at: str
    updated_at: str
    current_run_id: str | None = None
    last_run_id: str | None = None
    idempotency_key: str | None = None
    status_reason: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SessionRun:
    """Durable execution attempt inside a session."""

    id: str
    session_id: str
    thread_id: str
    status: RunStatus
    effective_scope: dict[str, str]
    attempt: int
    created_at: str
    updated_at: str
    agent_revision: int = 1
    runtime_manifest: dict[str, Any] = field(default_factory=dict)
    manifest_digest: str = ""
    idempotency_key: str | None = None
    parent_run_id: str | None = None
    started_at: str | None = None
    last_activity_at: str | None = None
    completed_at: str | None = None
    error_code: str | None = None
    status_reason: str | None = None
    trace_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    task_id: str | None = None


@dataclass
class SessionEvent:
    """Append-only durable runtime event for a session run."""

    id: str
    session_id: str
    run_id: str
    sequence: int
    event_type: str
    visibility: Literal["internal", "builder", "end_user"]
    payload: dict[str, Any]
    effective_scope: dict[str, str]
    created_at: str
    trace_id: str | None = None
    span_id: str | None = None
    task_id: str | None = None


@dataclass
class ExecutionResult:
    """Result of sandbox command execution."""

    output: str
    exit_code: int
    duration_ms: int | None = None


@dataclass(frozen=True)
class OutboundA2aCallRecord:
    """Durable state for one idempotent outbound A2A tool invocation."""

    thread_id: str
    tool_call_id: str
    operation_id: str
    scope_key: str | None
    session_id: str | None
    task_id: str | None
    target_digest: str | None
    request_digest: str | None
    message_id: str
    status: str
    created_at: str
    updated_at: str
    external_task_id: str | None = None
    external_context_id: str | None = None
    result_json: Any | None = None
    resume_count: int = 0
    version: int = 0
