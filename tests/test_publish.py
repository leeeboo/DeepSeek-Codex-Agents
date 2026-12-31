"""No publishing credentials, remote writes, model calls or real installation."""

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def p(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    return importlib.import_module("publish")


@pytest.mark.parametrize("tag", ["v1.3", "1.2.3", "v1.02.0", "v1.2.3-rc", "v1.2.3/../../x"])
def test_invalid_release(p, tag):
    with pytest.raises(RuntimeError):
        p.number(tag)


def test_independent_commit(p, tmp_path, monkeypatch):
    monkeypatch.setattr(p, "version_info", lambda items: ("v2.0.0", 42, "sample"))
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(key, raising=False)
    pub = tmp_path / "empty"
    pub.mkdir()
    p.git(pub, "init", "-q", "-b", "main")
    base = p.stage(pub, {"removed.md": (0o644, b"previous")})
    (pub / "removed.md").unlink()
    (pub / "private").write_text("never upload")
    files = {"scripts/sample.sh": (0o755, b"#!/bin/sh\n"), "test.md": (0o644, b"ok")}
    head = p.stage(pub, files)
    assert p.git_tree(pub, head) == p.tree(files)
    assert p.git(pub, "log", "-1", "--format=%P %ae %ce") == f"{base} {p.MAIL} {p.MAIL}"
    assert not p.git(pub, "remote")


def test_local_default_cannot_publish(p, tmp_path, monkeypatch):
    tested = []
    monkeypatch.setattr(p, "ROOT", tmp_path)
    monkeypatch.setattr(p, "OUTPUT", tmp_path / "output")
    monkeypatch.setattr(p.source, "indexed", lambda: {"source.md": (0o644, b"ok")})
    monkeypatch.setattr(p, "version_info", lambda items: ("v1.2.0", 2, "demo"))
    monkeypatch.setattr(p, "release", lambda *a: pytest.fail("publication invoked"))
    monkeypatch.setattr(p, "api", lambda *a: pytest.fail("network invoked"))
    monkeypatch.setattr(p, "test_candidate", lambda repo: tested.append(repo))
    monkeypatch.setattr(sys, "argv", ["publish.py"])
    monkeypatch.setattr(p.os, "environ", p.os.environ.copy())
    p.main()
    assert len(tested) == 1 and not tested[0].exists()
    sys.argv.extend(["--publish", "v1.2.1"])
    with pytest.raises(RuntimeError, match="版本"):
        p.main()


def test_exact_ci_and_failure(p, monkeypatch):
    def job(ref, sha, status):
        return {
            "head_branch": ref,
            "head_sha": sha,
            "event": "push",
            "status": "completed",
            "conclusion": status,
            "html_url": "fixture",
        }

    jobs = [job("main", "ok", "success"), job("v1", "old", "success"), job("v1", "ok", "failure")]
    monkeypatch.setattr(p, "api", lambda _: {"workflow_runs": jobs})
    monkeypatch.setattr(p.time, "sleep", lambda _: pytest.fail("unexpected wait"))
    p.wait_ci("main", "ok", lambda *args: None)
    with pytest.raises(RuntimeError, match="托管"):
        p.wait_ci("v1", "ok", lambda *args: None)


def test_notary_rejection_saves_id_without_stapling(p, tmp_path, monkeypatch):
    events = []
    monkeypatch.setenv("DS_NOTARY_PROFILE", "fixture")

    def fake(cmd, **opts):
        status = "Invalid" if "wait" in cmd else "Submitted"
        return subprocess.CompletedProcess(
            cmd, int(status == "Invalid"), json.dumps({"id": "abc", "status": status})
        )

    monkeypatch.setattr(p.subprocess, "run", fake)
    monkeypatch.setattr(p, "run", lambda *a: pytest.fail("stapling rejected package"))
    with pytest.raises(RuntimeError, match="公证"):
        p.notarize(tmp_path / "test.zip", tmp_path, lambda *a: events.append(a))
    assert events[-2:] == [("test.zip", "abc"), ("abc", "Invalid")]


def test_wrong_digest_stops_before_publication(p, tmp_path, monkeypatch):
    repo = tmp_path / "public"
    repo.mkdir()
    for name in (p.IMAGE, "SHA256SUMS"):
        (repo / name).write_bytes(b"test")
    assets = [
        {"name": f.name, "state": "uploaded", "size": 4, "digest": "sha256:" + p.digest(f)}
        for f in repo.iterdir()
    ]
    draft = {"tag_name": "v2.0.0", "draft": True, "prerelease": False, "assets": assets, "id": 8}
    p.check_assets(draft, "v2.0.0", repo, True)
    assets[0]["digest"] = "bad"
    commands = []
    monkeypatch.setattr(p, "check_refs", lambda *a: None)
    monkeypatch.setattr(p, "api", lambda path: [draft])
    monkeypatch.setattr(p, "run", lambda *args: commands.append(args))
    with pytest.raises(RuntimeError, match="校验"):
        p.publish_assets(repo, "v2.0.0", "head", repo, "notes", lambda *a: None)
    assert len(commands) == 1 and "--draft" in commands[0] and "--verify-tag" in commands[0]


def test_notary_config_stays_external(p, tmp_path, monkeypatch):
    private = tmp_path / "dev"
    (private / "dist").mkdir(parents=True)
    monkeypatch.setattr(p, "ROOT", private)
    monkeypatch.delenv("DS_NOTARY_PROFILE", raising=False)
    pointer = private / "dist/release-auth.path"
    external = tmp_path / "external"
    key = tmp_path / "fake-key"
    key.touch()
    external.write_text(f"ASC_PRIVATE_KEY_PATH={key}\nASC_KEY_ID=sample\nASC_ISSUER_ID=issuer\n")
    pointer.write_text(str(external))
    pointer.chmod(0o644)
    with pytest.raises(RuntimeError):
        p.notary_auth()
    pointer.chmod(0o600)
    assert p.notary_auth() == ["--key", str(key), "--key-id", "sample", "--issuer", "issuer"]
    monkeypatch.setenv("DS_NOTARY_PROFILE", "test-profile")
    assert p.notary_auth() == ["--keychain-profile", "test-profile"]


def test_end_to_end_with_local_bare_remote(p, tmp_path, monkeypatch):
    """Use real commits, branch and tag pushes. Replace Apple, GitHub API and installation."""
    from contextlib import nullcontext

    dev = tmp_path / "private"
    repo = tmp_path / "publish"
    remote = tmp_path / "public.git"
    for folder in (repo, dev, remote):
        folder.mkdir()
        p.git(folder, "init", "-q", "-b", "main", *(["--bare"] if folder == remote else []))
    monkeypatch.setattr(p, "URL", str(remote))
    monkeypatch.setattr(p, "ROOT", dev)
    monkeypatch.setattr(p, "OUTPUT", dev / "dist/releases")
    p.OUTPUT.mkdir(parents=True)
    (dev / ".git/info/exclude").write_text("/dist/\n")
    monkeypatch.setattr(p.upgrade, "DEFAULT", tmp_path / "fake-install")
    monkeypatch.delenv("DS_AGENTS_HOME", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(p, "version_info", lambda _: ("v2.0.0", 22, "release"))
    secret = p.stage(dev, {"private.md": (0o644, b"private")})
    base = p.stage(repo, {"code.md": (0o644, b"public")})
    (repo / "code.md").unlink()
    (repo / ".git/info/exclude").write_text("/dist/\n")
    p.git(repo, "push", str(remote), "main")
    entries = {"code.md": (0o644, b"new")}
    monkeypatch.setattr(p.source, "indexed", lambda: entries)
    monkeypatch.setattr(p, "preflight", lambda *a: ("v1.0.0", base))
    monkeypatch.setattr(p, "prior_image", lambda _: tmp_path / "previous")
    monkeypatch.setattr(p.dist, "team_for", lambda _: "DEMO")
    monkeypatch.setattr(p, "prepare_signing", lambda _: None)
    monkeypatch.setattr(p, "mounted", lambda *a: nullcontext())
    monkeypatch.setattr(p.upgrade, "idle", lambda _: None)
    monkeypatch.setattr(
        p,
        "test_candidate",
        lambda path: (path / "dist/releases/deepseek-codex-agents-2.0.0").mkdir(parents=True),
    )
    events = []

    def build(repo, entries, folder, *args):
        (folder / "DSMonitor.zip").touch()
        app = folder / "sample.app"
        app.mkdir()
        events.append("signed")
        return app

    monkeypatch.setattr(p, "build_signed", build)
    monkeypatch.setattr(p, "check_refs", lambda *a: None)
    monkeypatch.setattr(p, "api", lambda _: {"object": {"sha": p.git(remote, "rev-parse", "main")}})
    monkeypatch.setattr(p, "wait_ci", lambda ref, *args: events.append(ref))

    def install(repo, *cmd):
        assert cmd[:3] == ("./scripts/upgrade.sh", "all", "--signed-app")
        events.append("upgrade")
        p.upgrade.DEFAULT.mkdir()
        (p.upgrade.DEFAULT / "upgrade-status.json").write_text(
            '{"component":"all","state":"passed","id":"demo"}'
        )

    monkeypatch.setattr(p, "run", install)
    monkeypatch.setattr(p.monitor, "signature", lambda _: "same")
    monkeypatch.setattr(p, "publish_assets", lambda *a: events.append("release"))
    monkeypatch.setattr(p, "verify", lambda tag, old: p.git(remote, "rev-parse", tag))
    p.release(repo, entries, "v2.0.0", 22, "release")
    assert events == ["signed", "main", "v2.0.0", "upgrade", "release"]
    assert p.git(remote, "rev-parse", "main") == p.git(remote, "rev-parse", "v2.0.0")
    assert p.git(remote, "rev-parse", "main^") == base
    assert p.git_tree(remote, "main") == p.tree(entries)
    assert secret not in p.git(remote, "rev-list", "--all")
    assert not p.git(dev, "remote") and p.git(dev, "rev-parse", "HEAD") == secret
    with pytest.raises(RuntimeError, match="重复"):
        p.release(repo, entries, "v2.0.0", 22, "release")
