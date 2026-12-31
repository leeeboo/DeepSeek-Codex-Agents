"""No fixture is allowed to read, replace or remove the user's Keychain item."""

from pathlib import Path

import httpx
import pytest
from test_runtime import finish, reply

from deepseek_agents import provider, security
from deepseek_agents.scheduler import Scheduler


def test_shared_item_contract():
    repo = Path(__file__).resolve().parents[1]
    host = (repo / "scripts/keychain_host.c").read_text()
    app = (repo / "monitor/Sources/APIHealth/MonitorKey.swift").read_text()
    for value in ('"local.codex.deepseek.monitor.health"', '"api"'):
        assert value in host and value in app
    assert "kSecAttrSynchronizable" in host and "kSecAttrSynchronizable" in app


def test_no_legacy_lookup_or_plaintext_fallback(root, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "legacy-only")
    security.atomic(root / "api-key", b"plaintext-only")
    monkeypatch.setattr(security, "_lookup", lambda secret: None)
    assert not security.credential_present()
    assert security.credential(root) == ("", "missing")
    monkeypatch.setattr(security, "_lookup", lambda secret: b"synthetic\nheader")
    with pytest.raises(security.Denied):
        security.credential(root)


async def test_rotation_within_a_single_running_job(root, monkeypatch):
    calls = []
    keys = iter([b"first-key-placeholder", b"second-key-placeholder", b"third-key-placeholder"])
    monkeypatch.setattr(security, "_lookup", lambda secret: next(keys))
    monkeypatch.setattr(provider, "credential", security.credential)

    async def transport(request):
        calls.append((request.url.path, request.headers["Authorization"]))
        if len(calls) == 1:
            return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})
        if len(calls) == 2:
            return reply("read_file", {"path": "alpha/calc.py"})
        return reply(text="done")

    result = await finish(Scheduler(root, httpx.MockTransport(transport)))
    assert result["status"] == "succeeded"
    assert calls == [
        ("/models", "Bearer first-key-placeholder"),
        ("/chat/completions", "Bearer second-key-placeholder"),
        ("/chat/completions", "Bearer third-key-placeholder"),
    ]
    assert "placeholder" not in str(result)


@pytest.mark.parametrize("denied", [True, False])
async def test_removal_or_denial_stops_before_reservation(root, monkeypatch, denied):
    calls = []

    def lookup(secret):
        if not calls:
            return b"first-key-placeholder"
        if denied:
            raise security.Denied("Keychain unavailable")
        return None

    monkeypatch.setenv("DEEPSEEK_API_KEY", "legacy-only")
    monkeypatch.setattr(security, "_lookup", lookup)
    monkeypatch.setattr(provider, "credential", security.credential)

    async def transport(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})

    result = await finish(Scheduler(root, httpx.MockTransport(transport)))
    assert result["status"] == "failed" and calls == ["/models"]
    assert result["usage"]["reserved_cny"] == 0 and result["usage"]["requests"] == 0
    assert "placeholder" not in str(result) and "legacy-only" not in str(result)
