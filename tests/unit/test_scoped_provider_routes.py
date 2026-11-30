from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from server.app.agent.resolver import RuntimeResolver, SelectedModelTarget
from server.app.capability_bindings import ProviderBinding
from server.app.exceptions import LLMProviderConfigError
from server.app.settings import Settings

TEMPLATE = "https://gateway.internal/t/{tenant}/models/{agent}/v1"


def grant(template=TEMPLATE, **kwargs):
    return ProviderBinding(
        scope={},
        provider="openai_compatible",
        models=["assistant"],
        api_key_env="MODEL_KEY",
        base_url_template=template,
        **kwargs,
    )


@pytest.mark.parametrize(
    "template",
    [
        "https://{agent}/v1",
        "https://gateway/{agent.name}",
        "https://gateway/{agent}?q=x",
        "https://user@gateway/{agent}",
        "https://gateway/{agent}/../v1",
        "https://gateway/models",
        "https://gateway/pre-{agent}",
        "https://gateway/{agent}#fragment",
    ],
)
def test_template_requires_fixed_origin_and_whole_path_fields(template):
    with pytest.raises(ValidationError):
        grant(template)


def test_fixed_url_and_template_are_mutually_exclusive():
    with pytest.raises(ValidationError):
        grant(base_url="https://gateway.internal")


@pytest.mark.parametrize("value", [None, "", "..", "x/y", "a%2fb", "{agent}", "x" * 129])
def test_missing_or_invalid_scope_never_matches_a_missing_target_url(value):
    scope = {"tenant": "one"}
    if value is not None:
        scope["agent"] = value
    resolver = RuntimeResolver(None, Settings(provider_bindings={"shared": grant()}))
    with pytest.raises(LLMProviderConfigError):
        resolver.declared_target("shared", "assistant", scope)
    with pytest.raises(LLMProviderConfigError):
        resolver.admit_target(
            SelectedModelTarget(
                provider="openai_compatible",
                model_id="assistant",
                provider_id="shared",
                api_key_env="MODEL_KEY",
            ),
            scope,
            require_credential=False,
        )


def test_route_admission_and_pinned_execution_use_trusted_scope(monkeypatch):
    monkeypatch.setenv("MODEL_KEY", "fixture")
    resolver = RuntimeResolver(None, Settings(provider_bindings={"shared": grant()}))
    scope = {"tenant": "one", "agent": "a"}
    target = resolver.declared_target("shared", "assistant", scope)
    assert target.base_url == "https://gateway.internal/t/one/models/a/v1"
    resolver.admit_target(target, scope)
    for sibling in (dict(scope, tenant="two"), dict(scope, agent="b")):
        assert resolver.declared_target(None, "assistant", sibling).base_url != target.base_url
        with pytest.raises(LLMProviderConfigError):
            resolver.admit_target(target, sibling)
        with pytest.raises(LLMProviderConfigError):
            resolver.resolve_model_config_from_manifest(
                {"dependencies": {"provider": {"target": target.to_safe_manifest()}}},
                session=SimpleNamespace(scopes=sibling, config=None),
            )
