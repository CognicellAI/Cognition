"""Agent factory tests for Lambda MicroVM SandboxProfile resolution."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from server.app.agent.cognition_agent import CognitionAgentParams, create_cognition_agent
from server.app.agent.sandbox_backend import CognitionAwsLambdaMicroVmSandboxBackend
from server.app.settings import Settings
from server.app.storage.config_models import SandboxProfile
from server.app.storage.config_registry import MemoryConfigRegistry
from server.app.storage.config_store import DefaultConfigStore

IMAGE_ARN = "arn:aws:lambda:us-west-2:123456789012:microvm-image:cognition-runtime"
DEFAULT_ROLE_ARN = "arn:aws:iam::123456789012:role/default-agent-runtime"
EXPLICIT_ROLE_ARN = "arn:aws:iam::123456789012:role/explicit-agent-runtime"


def _settings(tmp_path: Path) -> Settings:
    from server.app.storage.common import canonical_json_digest

    digests = [canonical_json_digest(_profile().model_copy(update={"runtime_initialization_required": required})
        .model_dump(mode="json", exclude={"scope", "source"})) for required in (False, True)]
    return Settings.model_validate(
        {
            "workspace_path": tmp_path,
            "sandbox_backend": "aws_lambda_microvm",
            "sandbox_bindings": [
                {"scope": {}, "profile_name": "lambda-default", "profile_digest": digest, "execution_role_arn": role}
                for digest in digests for role in (DEFAULT_ROLE_ARN, EXPLICIT_ROLE_ARN, "arn:aws:iam::123456789012:role/changed")
            ],
            "aws_lambda_microvm_default_profile": "lambda-default",
        }
    )


def _profile(name: str = "lambda-default") -> SandboxProfile:
    return SandboxProfile(
        name=name,
        image_arn=IMAGE_ARN,
        image_version="1.0",
        region="us-west-2",
        default_execution_role_arn=DEFAULT_ROLE_ARN,
    )


@pytest.mark.asyncio
async def test_create_agent_resolves_lambda_microvm_profile_from_config_store(
    tmp_path: Path,
) -> None:
    store = DefaultConfigStore(MemoryConfigRegistry(), workspace_path=tmp_path)
    await store.upsert_sandbox_profile(_profile())

    with patch("server.app.agent.cognition_agent.create_deep_agent", return_value=MagicMock()):
        result = await create_cognition_agent(
            CognitionAgentParams(
                project_path=tmp_path,
                model=MagicMock(),
                store=MagicMock(),
                checkpointer=MagicMock(),
                settings=_settings(tmp_path),
                config_store=store,
                sandbox_profile="lambda-default",
                sandbox_execution_role_arn=EXPLICIT_ROLE_ARN,
            )
        )

    backend = result.sandbox_backend
    assert isinstance(backend, CognitionAwsLambdaMicroVmSandboxBackend)
    assert backend.profile == "lambda-default"
    assert backend.execution_role_arn == EXPLICIT_ROLE_ARN
    assert backend.runtime_metadata["image"] == IMAGE_ARN
    assert backend.runtime_metadata["image_version"] == "1.0"


@pytest.mark.asyncio
async def test_create_agent_fails_when_lambda_microvm_profile_is_missing(
    tmp_path: Path,
) -> None:
    store = DefaultConfigStore(MemoryConfigRegistry(), workspace_path=tmp_path)

    with pytest.raises(RuntimeError, match="SandboxProfile 'missing-profile' was not found"):
        await create_cognition_agent(
            CognitionAgentParams(
                project_path=tmp_path,
                model=MagicMock(),
                store=MagicMock(),
                checkpointer=MagicMock(),
                settings=_settings(tmp_path),
                config_store=store,
                sandbox_profile="missing-profile",
            )
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "changed", "foreign_scope"])
async def test_pinned_profile_cannot_bypass_current_registry_admission(
    tmp_path: Path, case: str
) -> None:
    store = DefaultConfigStore(MemoryConfigRegistry(), workspace_path=tmp_path)
    pinned = _profile().model_copy(update={"scope": {"tenant": "a"}})
    if case != "missing":
        current = (
            pinned.model_copy(update={"image_version": "2.0"}) if case == "changed" else pinned
        )
        await store.upsert_sandbox_profile(current)
    with patch("server.app.agent.cognition_agent._create_sandbox") as create_backend:
        with pytest.raises(RuntimeError):
            await create_cognition_agent(
                CognitionAgentParams(
                    project_path=tmp_path,
                    model=MagicMock(),
                    store=MagicMock(),
                    checkpointer=MagicMock(),
                    settings=_settings(tmp_path),
                    config_store=store,
                    scope={"tenant": "b" if case == "foreign_scope" else "a"},
                    sandbox_profile=pinned.name,
                    pinned_sandbox_profile_config=pinned,
                )
            )
        create_backend.assert_not_called()


@pytest.mark.asyncio
async def test_required_initializer_fails_before_allocation_without_deployment_config(tmp_path):
    store = DefaultConfigStore(MemoryConfigRegistry(), workspace_path=tmp_path)
    await store.upsert_sandbox_profile(_profile().model_copy(update={"runtime_initialization_required": True}))
    with patch("server.app.agent.cognition_agent._create_sandbox") as create_backend:
        with pytest.raises(RuntimeError, match="authority is not configured"):
            await create_cognition_agent(CognitionAgentParams(
                project_path=tmp_path, model=MagicMock(), settings=_settings(tmp_path), config_store=store,
            ))
        create_backend.assert_not_called()


@pytest.mark.asyncio
async def test_required_initializer_reaches_sdk_with_exact_scope(tmp_path):
    from pydantic import SecretStr

    store = DefaultConfigStore(MemoryConfigRegistry(), workspace_path=tmp_path)
    scope = {"project": "a", "principal": "caller"}
    profile = _profile().model_copy(update={"scope": scope, "runtime_initialization_required": True})
    await store.upsert_sandbox_profile(profile)
    settings = _settings(tmp_path).model_copy(update={
        "sandbox_initialization_url": "https://initializer.example/run",
        "sandbox_initialization_token": SecretStr("test-bearer"),
    })
    with (
        patch("server.app.agent.cognition_agent.create_deep_agent", return_value=MagicMock()),
        patch("server.app.agent.cognition_agent.bind_runtime_initializer") as bind,
    ):
        result = await create_cognition_agent(CognitionAgentParams(
            project_path=tmp_path, model=MagicMock(), store=MagicMock(), checkpointer=MagicMock(),
            settings=settings, config_store=store, scope=scope,
        ))
    assert bind.call_args.kwargs["scope"] == scope
    assert bind.call_args.kwargs["profile_name"] == profile.name
    with patch("langchain_aws_lambda_microvms.LambdaMicroVmSandbox") as sdk:
        result.sandbox_backend.execute("true")
        assert sdk.call_args.kwargs["runtime_initializer"] is bind.return_value


@pytest.mark.parametrize("policy, inherited", [
    ({}, True),
    ({"middleware": [SimpleNamespace(requires_bounded_files=False)]}, True),
    ({"middleware": [SimpleNamespace(requires_bounded_files=False), object()]}, False),
    ({"middleware": [object(), SimpleNamespace(requires_bounded_files=False)]}, False),
    ({"middleware": [SimpleNamespace(requires_bounded_files=False),
                     SimpleNamespace(requires_bounded_files=True)]}, False),
    ({"middleware": [SimpleNamespace(requires_bounded_files=0)]}, False),
    ({"middleware": [SimpleNamespace(requires_bounded_files=False)],
      "interrupt_on": {"execute": True}}, False),
    ({"middleware": [SimpleNamespace(requires_bounded_files=False)],
      "permissions": [{"operations": ["write"], "paths": ["/data/**"], "mode": "deny"}]}, False),
    ({"middleware": [SimpleNamespace(requires_bounded_files=False)],
      "subagents": [{"name": "reader", "system_prompt": "Read files.", "tools": []}]}, False),
    ({"blocked_tools": ["execute"]}, True),
    ({"excluded_tools": ["execute"]}, True),
    ({"interrupt_on": {"execute": True}}, False),
    ({"permissions": [{"operations": ["write"], "paths": ["/data/**"], "mode": "deny"}]}, False),
    ({"subagents": [{"name": "coder", "system_prompt": "Use the workspace."}]}, True),
    ({"subagents": [{"name": "reader", "system_prompt": "Read files.",
                     "config": {"blocked_tools": ["execute"]}}]}, True),
])
async def test_microvm_graph_selects_file_transport(tmp_path, policy, inherited):
    store = DefaultConfigStore(MemoryConfigRegistry(), workspace_path=tmp_path)
    await store.upsert_sandbox_profile(_profile())
    with patch("server.app.agent.cognition_agent.create_deep_agent", return_value=MagicMock()):
        result = await create_cognition_agent(CognitionAgentParams(
            project_path=tmp_path, model=MagicMock(), settings=_settings(tmp_path),
            config_store=store, **policy,
        ))
    backend = result.sandbox_backend
    with patch.object(backend, "_get_backend") as sdk:
        target, path = backend._file_target("/src/main.py")
    if inherited:
        from deepagents.backends.sandbox import BaseSandbox
        assert isinstance(target, BaseSandbox)
        assert path == "/workspace/src/main.py"
        sdk.assert_not_called()
    else:
        assert target is sdk.return_value
        assert path == "/src/main.py"
