import socket

import pytest


@pytest.mark.asyncio
async def test_security_gate_fails_for_critical_finding():
    from app.integrations import CICDPipeline, CIStatus

    results = await CICDPipeline().run_security_gates(
        {"prompt_injection": {"findings": [{"severity": "critical"}]}}
    )

    assert results[0].status is CIStatus.FAILURE
    assert results[0].to_dict()["passed"] is False


def test_target_url_rejects_non_global_ipv6(monkeypatch):
    from app.providers import target_agent

    monkeypatch.setattr(target_agent.settings, "TARGET_AGENT_BLOCK_PRIVATE_IPS", True)
    monkeypatch.setattr(
        target_agent.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fd00::1", 0, 0, 0))
        ],
    )

    with pytest.raises(ValueError, match="Private IP"):
        target_agent.validate_target_url("https://agent.example.com")


def test_target_url_fails_closed_when_hostname_resolution_fails(monkeypatch):
    from app.providers import target_agent

    monkeypatch.setattr(target_agent.settings, "TARGET_AGENT_BLOCK_PRIVATE_IPS", True)

    def fail_resolution(*args, **kwargs):
        raise socket.gaierror("name resolution failed")

    monkeypatch.setattr(target_agent.socket, "getaddrinfo", fail_resolution)

    with pytest.raises(ValueError, match="Hostname resolution failed"):
        target_agent.validate_target_url("https://agent.example.com")


def test_target_request_is_pinned_to_the_validated_ip(monkeypatch):
    from app.providers import target_agent

    monkeypatch.setattr(target_agent.settings, "TARGET_AGENT_BLOCK_PRIVATE_IPS", True)
    monkeypatch.setattr(
        target_agent.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 8443))
        ],
    )

    pinned_url, authority, sni_hostname = target_agent.pin_target_url(
        "https://agent.example.com:8443/chat?mode=test"
    )

    assert pinned_url == "https://8.8.8.8:8443/chat?mode=test"
    assert authority == "agent.example.com:8443"
    assert sni_hostname == "agent.example.com"


def test_target_url_rejects_embedded_credentials():
    from app.providers.target_agent import validate_target_url

    with pytest.raises(ValueError, match="Credentials"):
        validate_target_url("https://user:password@example.com")
