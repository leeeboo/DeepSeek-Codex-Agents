"""Use local fixtures only. No desktop prompts, network, Keychain or user projects."""

import importlib
import json
from pathlib import Path

import httpx
import pytest
from test_runtime import reply, service, task

from deepseek_agents import policy
from deepseek_agents.security import Denied, atomic


@pytest.fixture
def release(root, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    package = importlib.import_module("distribution")
    monkeypatch.setattr(package, "DATA", root)
    monkeypatch.setattr(package, "current", lambda: {"registered": True})
    return package


async def test_submit_needs_explicit_delegation_then_local_confirmation(root, monkeypatch):
    prompts = []
    monkeypatch.setattr(policy, "prompt", lambda text: prompts.append(text))
    assert policy.read(root) == "standard"
    policy.save(root, "strict")

    async def post(body):
        return reply()

    s = service(root, post)
    try:
        with pytest.raises(Denied):
            await s.submit([task()], "DS 是什么？")
        assert not prompts
        with pytest.raises(Denied, match="local approval"):
            await s.submit([task()], "委派 DS")
        assert len(prompts) == 1 and "alpha" in prompts[0] and "demo" in prompts[0]
        with pytest.raises(Denied):
            s.spawn([task()], "委派 DS")
        monkeypatch.setattr(policy, "prompt", lambda _: True)
        token = await policy.approve(root, s.cfg, [task()], "委派 DS")
        with pytest.raises(Denied):
            policy.enforce(root, [task(allowed_paths=["beta"])], token)
        ids = await s.submit([task()], "委派 DS")
        assert (await s.wait(ids[0], 10))["status"] == "succeeded"
    finally:
        await s.close()


@pytest.mark.parametrize("options", [{"mode": "write"}, {"run_tests": True}, {"run_build": True}])
def test_read_only_and_corrupt_policy(root, options):
    policy.save(root, "read-only")
    policy.enforce(root, [task()], None)
    with pytest.raises(Denied):
        policy.enforce(root, [task(), task(**options)], None)
    with pytest.raises(Denied):
        policy.save(root, "full")
    atomic(root / "delegation-policy.json", b'{"mode":"bypass"}')
    with pytest.raises(Denied):
        policy.enforce(root, [task()], None)


def test_gui_grants_require_exact_consent_and_fixed_argv(release, monkeypatch):
    calls = []
    monkeypatch.setattr(release, "call", lambda *args: calls.append(args))
    data = {
        "action": "register",
        "path": str(release.DATA.parent / "git"),
        "id": "sample",
        "consent": False,
        "paths": ["alpha"],
        "write": False,
        "tests": False,
    }
    for req in [data, dict(data, consent=1), dict(data, consent=True, paths=["--allow-write"])]:
        with pytest.raises(Denied):
            release.project_action(req)
    assert not calls
    release.project_action(dict(data, consent=True))
    assert calls[0][1:] == (
        "register",
        "sample",
        data["path"],
        "--allow",
        "alpha",
        "--share-with-deepseek",
    )
    release.project_action({"action": "revoke", "id": "sample"})
    assert calls[1][1:] == ("revoke", "sample")


def test_update_versions(release):
    (
        release.DATA / "venv/lib/python3.12/site-packages/deepseek_codex_agents-1.2.0.dist-info"
    ).mkdir(parents=True)
    assert release.eligible("1.3.0", "all", "1.3.0", True)
    assert not release.eligible("1.2.9", "all", "1.3.0", False)
    assert not release.eligible("1.3.0", "monitor", "1.3.0", True)
    assert release.eligible("1.3.0", "monitor", "1.3.0", False)
    assert not release.eligible("1.1.0", "mcp", "1.3.0", False)
    for bad in ["1.4.1-beta", "latest", "../1.4.1", "1.3.0\n"]:
        with pytest.raises(Denied):
            release.version(bad)


def test_release_discovery_download_and_untrusted_redirect(release, monkeypatch):
    url = "https://github.com/test/repo/releases/download/v1.3.1/" + release.IMAGE
    client = httpx.Client
    asset = {"browser_download_url": url}
    dest = "https://release-assets.githubusercontent.com/asset"

    def handler(request):
        if request.url.host == "api.github.com":
            return httpx.Response(
                200, content=json.dumps({"tag_name": "v1.3.1", "assets": [asset]})
            )
        if str(request.url) == url:
            return httpx.Response(302, headers={"Location": dest})
        assert request.url.host == "release-assets.githubusercontent.com"
        return httpx.Response(200, content=b"test")

    monkeypatch.setattr(
        httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handler), **kw)
    )
    assert release.latest("test/repo") == ("1.3.1", url)
    release.fetch(url, release.DATA / "image")
    assert (release.DATA / "image").read_bytes() == b"test"
    dest = "https://example.org/foreign"
    with pytest.raises(Denied):
        release.fetch(url, release.DATA / "other")
    asset["browser_download_url"] = dest
    with pytest.raises(Denied):
        release.latest("test/repo")
    with pytest.raises(Denied):
        release.latest("test/repo?unsafe")
