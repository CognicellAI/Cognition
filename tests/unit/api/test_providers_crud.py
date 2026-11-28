"""Unit tests for /models/providers API endpoints (CRUD)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from server.app.api.dependencies import set_config_store
from server.app.main import app
from server.app.storage.config_store import DefaultConfigStore

client = TestClient(app)


@pytest.fixture(scope="module", autouse=True)
def setup_registry(tmp_path_factory):
    tmpdir = tmp_path_factory.mktemp("workspace")
    from server.app.storage.config_registry import MemoryConfigRegistry

    config_registry = MemoryConfigRegistry()
    config_store = DefaultConfigStore(
        config_registry=config_registry,
        workspace_path=tmpdir,
    )
    set_config_store(config_store)
    yield


@pytest.fixture(autouse=True)
def operator_grants(monkeypatch):
    from server.app.capability_bindings import ProviderBinding
    from server.app.settings import get_settings

    names = ("sort-a-provider", "sort-b-provider", "sort-c-provider", "test-provider-create",
             "test-provider-dup", "test-provider-patch", "test-provider-priority",
             "test-provider-invalid-patch", "test-provider-invalid-type",
             "test-provider-delete", "test-provider-gone")
    grants = {name: ProviderBinding(scope={}, provider="openai", models=["gpt-4", "gpt-4o", "gpt-3.5-turbo"]) for name in names}
    grants["openrouter-legacy-extra-fields"] = ProviderBinding(scope={}, provider="openai_compatible",
        base_url="https://openrouter.ai/api/v1", models=["gpt-4o"])
    grants["test-provider-full"] = ProviderBinding(scope={}, provider="bedrock", region="us-east-1",
        api_key_env="AWS_ACCESS_KEY_ID", role_arn="arn:aws:iam::123456789:role/TestRole", models=["claude-3-sonnet"])
    monkeypatch.setattr(get_settings(), "provider_bindings", grants)


class TestListProviders:
    def test_list_returns_200(self):
        response = client.get("/models/providers")
        assert response.status_code == 200

    def test_list_response_shape(self):
        response = client.get("/models/providers")
        data = response.json()
        assert "providers" in data
        assert "count" in data
        assert isinstance(data["providers"], list)

    def test_list_is_sorted_by_priority_then_id(self):
        for provider_id, priority in [
            ("sort-c-provider", 30),
            ("sort-a-provider", 10),
            ("sort-b-provider", 10),
        ]:
            response = client.post(
                "/models/providers",
                json={
                    "id": provider_id,
                    "provider": "openai",
                    "model": "gpt-4o",
                    "priority": priority,
                },
            )
            assert response.status_code == 201

        response = client.get("/models/providers")
        assert response.status_code == 200
        providers = [
            provider
            for provider in response.json()["providers"]
            if provider["id"] in {"sort-a-provider", "sort-b-provider", "sort-c-provider"}
        ]
        assert [provider["id"] for provider in providers] == [
            "sort-a-provider",
            "sort-b-provider",
            "sort-c-provider",
        ]

    def test_count_matches_providers_length(self):
        response = client.get("/models/providers")
        data = response.json()
        assert data["count"] == len(data["providers"])


class TestCreateProvider:
    def test_create_provider_succeeds(self):
        payload = {
            "id": "test-provider-create",
            "provider": "openai",
            "model": "gpt-4o",
        }
        response = client.post("/models/providers", json=payload)
        assert response.status_code == 201
        data = response.json()
        assert data["id"] == "test-provider-create"
        assert data["provider"] == "openai"
        assert data["model"] == "gpt-4o"

    def test_create_provider_with_all_fields(self):
        payload = {
            "id": "test-provider-full",
            "provider": "bedrock",
            "model": "claude-3-sonnet",
            "display_name": "Claude 3 Sonnet",
            "enabled": True,
            "priority": 1,
            "max_retries": 3,
            "timeout": 30,
            "api_key_env": "AWS_ACCESS_KEY_ID",
            "region": "us-east-1",
            "role_arn": "arn:aws:iam::123456789:role/TestRole",
            "extra": {},
            "scope": {},
        }
        response = client.post("/models/providers", json=payload)
        assert response.status_code == 201
        data = response.json()
        assert data["model"] == "claude-3-sonnet"
        assert data["display_name"] == "Claude 3 Sonnet"
        assert data["region"] == "us-east-1"
        assert data["timeout"] == 30

    def test_create_provider_upserts_on_duplicate(self):
        """Creating a provider that already exists overwrites it (upsert semantics)."""
        payload = {"id": "test-provider-dup", "provider": "openai", "model": "gpt-4"}
        client.post("/models/providers", json=payload)
        payload["model"] = "gpt-4o"
        response = client.post("/models/providers", json=payload)
        assert response.status_code == 201
        assert response.json()["model"] == "gpt-4o"

    def test_create_provider_missing_id_returns_422(self):
        response = client.post("/models/providers", json={"provider": "openai", "model": "gpt-4"})
        assert response.status_code == 422

    def test_create_provider_missing_provider_returns_422(self):
        response = client.post("/models/providers", json={"id": "x", "model": "gpt-4"})
        assert response.status_code == 422

    def test_create_provider_missing_model_returns_422(self):
        response = client.post("/models/providers", json={"id": "x", "provider": "openai"})
        assert response.status_code == 422

    def test_create_provider_rejects_unknown_provider_type(self):
        response = client.post(
            "/models/providers",
            json={"id": "x", "provider": "mystic_cloud", "model": "foo-1"},
        )
        assert response.status_code == 422
        assert response.json()["detail"] == "Invalid provider configuration"

    def test_create_openai_compatible_requires_base_url(self):
        response = client.post(
            "/models/providers",
            json={"id": "openrouter", "provider": "openai_compatible", "model": "gpt-4o"},
        )
        assert response.status_code == 422
        assert response.json()["detail"] == "Invalid provider configuration"

    def test_create_openai_compatible_accepts_legacy_extra_fields_base_url(self):
        response = client.post(
            "/models/providers",
            json={
                "id": "openrouter-legacy-extra-fields",
                "provider": "openai_compatible",
                "model": "gpt-4o",
                "extra_fields": {"base_url": "https://openrouter.ai/api/v1"},
            },
        )
        assert response.status_code == 201
        data = response.json()
        assert data["base_url"] == "https://openrouter.ai/api/v1"
        assert data["extra"]["base_url"] == "https://openrouter.ai/api/v1"

    def test_create_openai_rejects_base_url(self):
        response = client.post(
            "/models/providers",
            json={
                "id": "openai-invalid-base-url",
                "provider": "openai",
                "model": "gpt-4o",
                "base_url": "https://api.example.com/v1",
            },
        )
        assert response.status_code == 422
        assert response.json()["detail"] == "Invalid provider configuration"

    def test_create_bedrock_requires_region(self):
        response = client.post(
            "/models/providers",
            json={
                "id": "bedrock-missing-region",
                "provider": "bedrock",
                "model": "claude-3-sonnet",
            },
        )
        assert response.status_code == 422
        assert response.json()["detail"] == "Invalid provider configuration"


class TestUpdateProvider:
    def test_patch_provider_partial_update(self):
        """PATCH should update only the supplied fields."""
        client.post(
            "/models/providers",
            json={"id": "test-provider-patch", "provider": "openai", "model": "gpt-3.5-turbo"},
        )
        response = client.patch(
            "/models/providers/test-provider-patch",
            json={"model": "gpt-4o", "enabled": False},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["model"] == "gpt-4o"
        assert data["enabled"] is False
        # Unchanged fields preserved
        assert data["provider"] == "openai"

    def test_patch_missing_provider_returns_404(self):
        response = client.patch(
            "/models/providers/no-such-provider-xyz",
            json={"model": "gpt-4"},
        )
        assert response.status_code == 404

    def test_patch_provider_priority(self):
        client.post(
            "/models/providers",
            json={"id": "test-provider-priority", "provider": "openai", "model": "gpt-4"},
        )
        response = client.patch(
            "/models/providers/test-provider-priority",
            json={"priority": 5},
        )
        assert response.status_code == 200
        assert response.json()["priority"] == 5

    def test_patch_provider_rejects_invalid_provider_specific_field(self):
        client.post(
            "/models/providers",
            json={"id": "test-provider-invalid-patch", "provider": "openai", "model": "gpt-4o"},
        )
        response = client.patch(
            "/models/providers/test-provider-invalid-patch",
            json={"region": "us-east-1"},
        )
        assert response.status_code == 422
        assert response.json()["detail"] == "Invalid provider configuration"

    def test_patch_provider_rejects_invalid_provider_type(self):
        client.post(
            "/models/providers",
            json={"id": "test-provider-invalid-type", "provider": "openai", "model": "gpt-4o"},
        )
        response = client.patch(
            "/models/providers/test-provider-invalid-type",
            json={"provider": "mystic_cloud"},
        )
        assert response.status_code == 422
        assert response.json()["detail"] == "Invalid provider configuration"


class TestDeleteProvider:
    def test_delete_existing_provider(self):
        client.post(
            "/models/providers",
            json={"id": "test-provider-delete", "provider": "openai", "model": "gpt-4"},
        )
        response = client.delete("/models/providers/test-provider-delete")
        assert response.status_code == 204

    def test_delete_missing_provider_returns_404(self):
        response = client.delete("/models/providers/no-such-provider-delete-xyz")
        assert response.status_code == 404

    def test_deleted_provider_not_in_list(self):
        """After deletion the provider should not appear in list."""
        client.post(
            "/models/providers",
            json={"id": "test-provider-gone", "provider": "openai", "model": "gpt-4"},
        )
        client.delete("/models/providers/test-provider-gone")
        response = client.get("/models/providers")
        ids = [p["id"] for p in response.json()["providers"]]
        assert "test-provider-gone" not in ids
