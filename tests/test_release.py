import hashlib
import json
import socket
import sys
from types import SimpleNamespace

import pytest

from deepseek_agents import cli, provider, security
from deepseek_agents.parent import review_command, short_text
from deepseek_agents.security import Denied


@pytest.mark.parametrize("verb", ["approve-ui", "revise-ui"])
def test_review_digest_is_not_free_text(verb):
    key = hashlib.sha256(b"demo-2").hexdigest()
    command = f"{verb} {key}"
    with pytest.raises(Denied):
        short_text(command, 2000)
    item = SimpleNamespace(
        prompt={"review_sha256": key, "can_revise": True}, ws=SimpleNamespace(ui_seen=key)
    )
    assert review_command(item, command) == command
    for invalid in [None, command + "\n", command + " extra", command[:-1], verb + " " + "a" * 64]:
        with pytest.raises(Denied):
            review_command(item, invalid)
    item.prompt["can_revise"] = False
    with pytest.raises(Denied):
        review_command(item, "revise-ui " + key)
    item.ws.ui_seen = None
    with pytest.raises(Denied):
        review_command(item, command)
    assert review_command(item, "deny-ui") == "deny-ui"


async def test_demo_is_offline_and_disposable(monkeypatch, tmp_path, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("demo tried to use a credential or network")

    monkeypatch.setattr(provider, "credential", forbidden)
    monkeypatch.setattr(security, "credential", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "private"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ignored")
    monkeypatch.setattr(sys, "argv", ["ds-agents", "demo"])
    await cli.main_async()
    r = json.loads(capsys.readouterr().out)
    assert r["mode"] == "offline" and r["actual_cny"] == 0
    assert r["jobs"] == ["succeeded", "succeeded"] and r["questions_answered"] == 1
    assert r["integrated"] == ["product.py", "sum.py"] and r["original_unchanged"]
    assert not list(tmp_path.iterdir())


def test_public_source_policy():
    import runpy
    from pathlib import Path

    release = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/source_release.py"))
    scan, include = release["scan"], release["include"]
    assert include("src/deepseek_agents/demo.py")
    assert not include("docs/gui-evidence.json")
    assert not include("docs/acceptance.md")
    for path in [
        "local-history/client.py",
        "scripts/.env",
        "src/../secret.md",
        "docs/app.db",
        "dist/README.md",
        "monitor/.build/Generated.swift",
    ]:
        with pytest.raises(ValueError):
            include(path)
    for blob in [
        b"sk-" + b"a" * 28,
        b"01" + b"a" * 6 + b"-aaaa" * 3 + b"-" + b"a" * 12,
        b"/Users/" + b"private-user/notes",
        b"\0",
        b"DEEPSEEK_API_KEY=" + b"2" * 32,
    ]:
        with pytest.raises(ValueError) as e:
            scan("fixture", blob)
        assert repr(blob) not in str(e.value)
