"""Synthetic providers only. No external requests, live projects or real keys."""

import asyncio
import json
from contextlib import closing

import httpx
import pytest
from test_runtime import reply, task

from deepseek_agents import audit, provider, security
from deepseek_agents.config import Settings
from deepseek_agents.providers import Profile, configure, normalize
from deepseek_agents.scheduler import Scheduler
from deepseek_agents.security import Denied, atomic
from deepseek_agents.storage import Store


def state(root):
    return configure(root, {"action": "providers"})


def update(root, action, pid="a" * 32, **kw):
    return configure(
        root,
        {"revision": state(root)["revision"], "action": action, "id": pid, "confirm": True, **kw},
    )


def install(root, *, grant=True, **kwargs):
    model = "team/model:7b"
    p = Profile.model_validate(
        {
            "id": "a" * 32,
            "base": "https://relay.invalid/prefix/v1/",
            "name": "Relay",
            "model": model,
            "prices": {model: [1, 2, 3]},
            "grants": state(root)["available"] if grant else {},
            **kwargs,
        }
    )
    update(root, "save_provider", p.id, profile=p.model_dump())
    update(root, "activate_provider", p.id)
    return p


@pytest.mark.parametrize(
    "base",
    [
        "http://relay.invalid/v1",
        "https://" + "u:p@relay.invalid",
        "http://localhost.evil.invalid",
        "http://127.0.0.1@evil.invalid",
        "http://127.0.0.1:0",
        "https://host.invalid/v1?key=demo",
        "https://host.invalid/v1#x",
        "https://host.invalid/a/../b",
        "https://host.invalid/%2F",
        "https://host.invalid/v1/chat/completions",
        "https://host.invalid\\@other.invalid",
        "https://169.254.169.254",
        "file:///tmp",
    ],
)
def test_bad_address(base):
    with pytest.raises(ValueError):
        normalize(base)


def test_boundary_and_preservation(root):
    with closing(Store(root)):
        before = (root / "config.toml").read_bytes()
        assert Settings.load(root).profile.account == "api"
        assert normalize("http://localhost:11434/v1/") == ("http://127.0.0.1:11434/v1", True)
        a = install(root)
        b = Profile.model_validate(a.model_dump() | {"id": "b" * 32})
        assert a.account != b.account != "api"
        with pytest.raises(ValueError):
            Profile.model_validate(a.model_dump() | {"id": "deepseek", "name": "DeepSeek"})
        with pytest.raises(ValueError):
            Profile.model_validate(a.model_dump() | {"keyless": True})
        with pytest.raises(ValueError):
            Profile.model_validate(a.model_dump() | {"prices": {a.model: [0, 0, 0]}})
        with pytest.raises(Denied, match="destination"):
            update(root, "save_provider", profile=a.model_dump() | {"base": "https://bad.invalid"})
        with pytest.raises(Denied, match="reload"):
            update(root, "activate_provider", "deepseek", revision="")
        with pytest.raises(Denied):
            update(root, "delete_provider")
        update(root, "activate_provider", "deepseek")
        update(root, "delete_provider")
        assert len(state(root)["registry"]["profiles"]) == 1
        assert before == (root / "config.toml").read_bytes()
        assert (root / "providers.json").stat().st_mode & 0o777 == 0o600


async def test_live_reload_isolation_approval_and_shared_limits(root, monkeypatch):
    keys = []
    calls = []

    async def handle(req):
        calls.append(req.url.path)
        assert req.headers["authorization"] == "Bearer relay-only"
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": profile.model}]})
        body = json.loads(req.content)
        assert "thinking" not in body and body["tools"]
        assert body["model"] == profile.model
        with pytest.raises(Denied, match="active"):
            update(root, "activate_provider", "deepseek")
        data = (
            reply("read_file", {"path": "alpha/calc.py"}).json()
            if len(calls) == 2
            else reply().json()
        )
        if len(calls) == 3:
            assert "a - b" in body["messages"][-1]["content"]
        data["model"] = "team/version:1"
        data["usage"] = {
            "prompt_tokens": 25,
            "completion_tokens": 10,
            "prompt_tokens_details": {"cached_tokens": 5},
        }
        return httpx.Response(200, json=data)

    s = Scheduler(root, httpx.MockTransport(handle))
    try:
        profile = install(root, grant=False, aliases={"team/version:1": "team/model:7b"})
        monkeypatch.setattr(
            provider,
            "credential",
            lambda _, account: (keys.append(account) or "relay-only", "test"),
        )
        with pytest.raises(Denied):
            s.spawn([task()], "DS 是什么？")
        with pytest.raises(Denied, match="authorize"):
            s.spawn([task()], "委派 DS")
        assert not calls and not keys
        profile.grants = state(root)["available"]
        with pytest.raises(Denied):
            update(root, "save_provider", profile=profile.model_dump(), confirm=False)
        update(root, "save_provider", profile=profile.model_dump())
        j = (await s.submit([task()], "委派 DS"))[0]
        result = await s.wait(j, 10)
        assert result["status"] == "succeeded", result["errors"]
        assert result["usage"]["estimated_cny"] == 0.00015
        assert calls == ["/prefix/v1/models"] + ["/prefix/v1/chat/completions"] * 2
        assert keys == [profile.account] * 3
        assert b"relay-only" not in (root / "providers.json").read_bytes()
        record = audit.audit(s.store, j)
        assert record["verified"] and record["requests"][0]["provider_id"] == profile.id
        await asyncio.sleep(0)
        file = root / "projects/demo.json"
        atomic(file, file.read_bytes())
        with pytest.raises(Denied, match="authorize"):
            s.spawn([task()], "委派 DS")
        update(root, "activate_provider", "deepseek")
        s.refresh_provider()
        assert s.cfg.profile.official and audit.audit(s.store, j) == record
        assert s.store.db.execute("SELECT sum(cost) FROM requests").fetchone()[0] == 0.00015
    finally:
        await s.close()


@pytest.mark.parametrize("mode", ["normal", "billing", "identity", "redirect"])
async def test_local_server_over_loopback(root, monkeypatch, mode):
    seen = []

    async def handler(reader, writer):
        line = await reader.readuntil(b"\r\n\r\n")
        headers = httpx.Headers([tuple(v.split(b": ", 1)) for v in line.split(b"\r\n")[1:] if v])
        seen.append((line.split()[1], "authorization" in headers))
        await reader.readexactly(int(headers.get("Content-Length", 0)))
        payload = reply().json()
        payload["model"] = "wrong" if mode == "identity" else "team/model:7b"
        if mode == "billing":
            del payload["usage"]
        data = json.dumps(payload).encode()
        code = b"307 Redirect\r\nLocation: /elsewhere" if mode == "redirect" else b"200 OK"
        writer.write(
            b"HTTP/1.1 "
            + code
            + b"\r\nConnection: close\r\nContent-Length: "
            + str(len(data)).encode()
            + b"\r\n\r\n"
            + data
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    async with server:
        s = Scheduler(root)
        try:
            port = server.sockets[0].getsockname()[1]
            install(
                root,
                base=f"http://127.0.0.1:{port}/v1",
                keyless=True,
                manual=True,
                prices={"team/model:7b": [0, 0, 0]},
            )
            monkeypatch.setattr(provider, "credential", lambda *_: pytest.fail("no key access"))
            j = s.spawn([task()], "委派 DS")[0]
            result = await s.wait(j, 10)
            assert seen == [(b"/v1/chat/completions", False)]
            assert result["usage"]["estimated_cny"] == 0
            assert (result["status"] == "succeeded") == (mode == "normal")
            assert audit.audit(s.store, j)["verified"] == (mode == "normal")
        finally:
            await s.close()


def test_no_fallback_and_separate_account(root, monkeypatch):
    with closing(Store(root)):
        p = install(root)
        monkeypatch.setattr(
            security, "_lookup", lambda _, account: b"test" if account == p.account else None
        )
        assert security.credential(root, p.account)[0] == "test"
        assert security.credential(root, "f" * 64)[0] == ""
        atomic(root / "providers.json", b"{}")
        with pytest.raises(Denied, match="configuration"):
            Settings.load(root)
