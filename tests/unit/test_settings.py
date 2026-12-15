"""Unit tests for settings module."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from pydantic_settings import SettingsConfigDict

from server.app.settings import Settings


# Test settings class that doesn't load from env file
class IsolatedSettings(Settings):
    """Test settings that don't load from env file."""

    model_config = SettingsConfigDict(
        env_file=None,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,  # Allow population by field name, not just alias
    )


class TestSettingsDefaults:
    """Test default settings values."""

    def test_default_server_settings(self):
        """Test default server settings."""
        settings = IsolatedSettings()
        assert settings.host == "127.0.0.1"
        assert settings.port == 8000
        assert settings.log_level == "info"

    def test_default_workspace_root(self):
        """Test default workspace root."""
        settings = IsolatedSettings()
        assert isinstance(settings.workspace_root, Path)
        assert settings.workspace_root.is_absolute()

    def test_default_rate_limiting(self):
        """Test default rate limiting settings."""
        settings = IsolatedSettings()
        assert settings.rate_limit_per_minute == 60
        assert settings.rate_limit_burst == 10

    def test_default_observability(self):
        """Test default observability settings."""
        settings = IsolatedSettings()
        assert settings.otel_endpoint is None
        assert settings.metrics_port == 9090

    def test_default_a2a_security_discovery_is_empty(self):
        settings = IsolatedSettings()
        assert settings.a2a_security_schemes == {}
        assert settings.a2a_security_requirements == []
        assert settings.a2a_max_raw_part_bytes == 10 * 1024 * 1024
        assert settings.a2a_max_parts == 64
        assert settings.a2a_max_message_bytes == 16 * 1024 * 1024
        assert settings.a2a_stream_chunk_bytes == 4096
        assert settings.a2a_terminal_task_ttl_seconds == 0


class TestA2ASecuritySettings:
    """Test JSON environment parsing for public Agent Card security metadata."""

    def test_parses_a2a_security_environment_json(self, monkeypatch: pytest.MonkeyPatch):
        schemes = {
            "oauth2": {
                "oauth2SecurityScheme": {
                    "flows": {
                        "clientCredentials": {
                            "tokenUrl": "https://auth.example.com/oauth/token",
                            "scopes": {"a2a.invoke": "Invoke the agent"},
                        }
                    }
                }
            }
        }
        requirements: list[dict[str, Any]] = [{"schemes": {"oauth2": {}}}]
        monkeypatch.setenv("COGNITION_A2A_SECURITY_SCHEMES", json.dumps(schemes))
        monkeypatch.setenv(
            "COGNITION_A2A_SECURITY_REQUIREMENTS",
            json.dumps(requirements),
        )

        settings = IsolatedSettings()

        assert settings.a2a_security_schemes == schemes
        assert settings.a2a_security_requirements == requirements

    def test_default_durable_file_backend_is_local(self):
        """Local and development profiles retain an explicit local backend."""
        settings = IsolatedSettings()
        assert settings.durable_file_backend == "local"
        assert not settings.s3_enabled

    def test_s3_backend_requires_bucket_and_scope_key_at_startup(self):
        with pytest.raises(ValueError, match="COGNITION_S3_BUCKET"):
            IsolatedSettings(durable_file_backend="s3").validate_deployment_storage_policy()

        with pytest.raises(ValueError, match="COGNITION_S3_SCOPE_HMAC_KEY"):
            IsolatedSettings(
                durable_file_backend="s3", s3_bucket="cognition"
            ).validate_deployment_storage_policy()

    def test_storage_validation_does_not_classify_builder_deployment(self):
        settings = IsolatedSettings(deployment_mode="production")
        settings.validate_deployment_storage_policy()

        assert settings.persistence_backend == "sqlite"
        assert settings.durable_file_backend == "local"
        assert settings.sandbox_backend == "local"

    def test_s3_compatible_durable_file_configuration(self):
        """Garage-style endpoint settings select the generic S3 backend."""
        settings = IsolatedSettings(
            durable_file_backend="s3",
            s3_bucket="cognition",
            s3_endpoint_url="http://garage:3900",
            s3_force_path_style=True,
        )
        assert settings.s3_enabled
        assert settings.s3_force_path_style


class TestMcpAuthProfiles:
    """Deployment-owned workload token-exchange profile settings."""

    def test_parses_profiles_from_environment_json(self, monkeypatch: pytest.MonkeyPatch):
        profiles = {
            "production_egress": {
                "type": "oauth_token_exchange",
                "token_endpoint": "https://identity.internal/token",
                "subject_token_source": "workload_identity",
                "audience": "canonical_server_uri",
            }
        }
        monkeypatch.setenv("COGNITION_MCP_AUTH_PROFILES", json.dumps(profiles))

        settings = IsolatedSettings()
        profile = settings.get_mcp_auth_profile("production_egress")

        assert profile.token_endpoint == "https://identity.internal/token"
        assert profile.audience == "canonical_server_uri"

    def test_rejects_unknown_profile(self) -> None:
        with pytest.raises(ValueError, match="Unknown MCP authentication profile"):
            IsolatedSettings().get_mcp_auth_profile("missing")

    @pytest.mark.parametrize(
        "profile",
        [
            {
                "type": "custom_callback",
                "token_endpoint": "https://identity.internal/token",
                "subject_token_source": "workload_identity",
                "audience": "canonical_server_uri",
            },
            {
                "type": "oauth_token_exchange",
                "token_endpoint": "https://user:secret@identity.internal/token",
                "subject_token_source": "workload_identity",
                "audience": "canonical_server_uri",
            },
            {
                "type": "oauth_token_exchange",
                "token_endpoint": "https://identity.internal/token",
                "subject_token_source": "python_callback",
                "audience": "canonical_server_uri",
            },
        ],
    )
    def test_rejects_invalid_profile(self, profile) -> None:
        with pytest.raises(ValueError):
            IsolatedSettings.model_validate({"mcp_auth_profiles": {"egress": profile}})


class TestSettingsSecrets:
    """Test SecretStr handling in settings."""

    def test_openai_api_key_is_secret(self):
        """Test that OpenAI API key is stored as SecretStr."""
        settings = IsolatedSettings(openai_api_key="sk-test-key")
        assert isinstance(settings.openai_api_key, SecretStr)
        # Should not be directly accessible
        assert settings.openai_api_key.get_secret_value() == "sk-test-key"

    def test_aws_credentials_are_secret(self):
        """Test that AWS credentials are stored as SecretStr."""
        settings = IsolatedSettings(
            aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
            aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        )
        assert isinstance(settings.aws_access_key_id, SecretStr)
        assert isinstance(settings.aws_secret_access_key, SecretStr)
        assert settings.aws_access_key_id.get_secret_value() == "AKIAIOSFODNN7EXAMPLE"
        assert (
            settings.aws_secret_access_key.get_secret_value()
            == "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
        )

    def test_compatible_api_key_is_secret(self):
        """Test that OpenAI compatible API key is stored as SecretStr."""
        settings = IsolatedSettings(openai_compatible_api_key="custom-key")
        assert isinstance(settings.openai_compatible_api_key, SecretStr)


class TestSettingsValidation:
    """Test settings validation."""

    def test_workspace_root_resolves_to_absolute(self):
        """Test that relative workspace root is resolved to absolute."""
        settings = IsolatedSettings(workspace_root=Path("./relative/path"))
        assert settings.workspace_root.is_absolute()

    def test_port_validation_valid(self):
        """Test valid port numbers."""
        settings = IsolatedSettings(port=8080)
        assert settings.port == 8080

    def test_port_validation_too_low(self):
        """Test that port < 1 raises validation error."""
        from pydantic import ValidationError as PydanticValidationError

        with pytest.raises(PydanticValidationError) as exc_info:
            IsolatedSettings(port=0)
        assert "Port must be between" in str(exc_info.value)

    def test_port_validation_too_high(self):
        """Test that port > 65535 raises validation error."""
        from pydantic import ValidationError as PydanticValidationError

        with pytest.raises(PydanticValidationError) as exc_info:
            IsolatedSettings(port=70000)
        assert "Port must be between" in str(exc_info.value)

    def test_metrics_port_validation(self):
        """Test metrics port validation."""
        from pydantic import ValidationError as PydanticValidationError

        with pytest.raises(PydanticValidationError):
            IsolatedSettings(metrics_port=0)

    def test_aws_lambda_microvm_sandbox_backend_is_valid(self):
        """AWS Lambda MicroVM is a recognized sandbox backend option."""
        settings = IsolatedSettings(sandbox_backend="aws_lambda_microvm")
        assert settings.sandbox_backend == "aws_lambda_microvm"
        assert settings.aws_lambda_microvm_default_profile == "default"
