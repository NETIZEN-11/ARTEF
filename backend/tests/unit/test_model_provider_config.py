from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.api.v1.settings import ModelConfigCreate, ModelConfigResponse
from app.core.exceptions import LLMProviderError
from app.domain.enums import ModelProvider
from app.providers.llm import LLMProviderFactory


def test_model_config_creation_rejects_secret_fields():
    with pytest.raises(ValueError, match="server environment settings"):
        ModelConfigCreate(
            provider=ModelProvider.OPENAI,
            model_name="gpt-4o-mini",
            model_version="latest",
            role="comparison",
            config={"provider_options": {"api_key": "must-not-be-persisted"}},
        )


def test_model_config_response_redacts_legacy_secret_fields():
    model = SimpleNamespace(
        id=uuid4(),
        provider=ModelProvider.OPENAI,
        model_name="gpt-4o-mini",
        model_version="latest",
        role="comparison",
        config={
            "temperature": 0.1,
            "api_key": "legacy-secret",
            "provider_options": {"access_token": "legacy-token"},
        },
        is_active=True,
        is_default=False,
    )

    response = ModelConfigResponse.model_validate(model)

    assert response.config == {
        "temperature": 0.1,
        "api_key": "[REDACTED]",
        "provider_options": {"access_token": "[REDACTED]"},
    }


def test_provider_configuration_is_resolved_from_role_environment(monkeypatch):
    settings = SimpleNamespace(
        PRIMARY_JUDGE_PROVIDER="google",
        PRIMARY_JUDGE_API_KEY="server-only-key",
        PRIMARY_JUDGE_BASE_URL="",
        SECONDARY_JUDGE_PROVIDER="anthropic",
        SECONDARY_JUDGE_API_KEY="",
        SECONDARY_JUDGE_BASE_URL="",
        GENERATOR_PROVIDER="openai",
        GENERATOR_API_KEY="",
        GENERATOR_BASE_URL="",
        PLANNER_PROVIDER="openai",
        PLANNER_API_KEY="",
        PLANNER_BASE_URL="",
    )
    monkeypatch.setattr("app.providers.llm.get_settings", lambda: settings)

    assert LLMProviderFactory.resolve_configuration("google") == ("server-only-key", "")
    with pytest.raises(LLMProviderError, match="No server-side credentials"):
        LLMProviderFactory.resolve_configuration("openai_compatible")


def test_model_connection_endpoint_uses_server_config_and_returns_no_completion(
    client,
    admin_headers,
    monkeypatch,
):
    class _TestProvider:
        async def complete(self, prompt, temperature=0.0, max_tokens=2048):
            assert prompt == "Reply with OK."
            assert max_tokens == 8
            return {"text": "OK; never return this body"}

    monkeypatch.setattr(
        LLMProviderFactory,
        "create_configured_provider",
        staticmethod(lambda _provider, _model, timeout=60: _TestProvider()),
    )

    response = client.post(
        "/api/v1/settings/models/test-connection",
        headers=admin_headers,
        json={"provider": "openai", "model_name": "gpt-4o-mini"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "connected"
    assert "never return this body" not in response.text
