"""Exercise the loopback HTTP service, not just the serializers."""

import json
import threading
import time
from pathlib import Path

import httpx
import pytest
from test_parent import ask, pending, terminal
from test_recovery import suspend
from test_runtime import service, task

from deepseek_agents.config import Settings
from deepseek_agents.dashboard import Panel, action, detail, patch, snapshot
from deepseek_agents.security import Denied, atomic
from deepseek_agents.storage import Store


@pytest.fixture
def panel(root):
    with Panel(root) as server:
        server.timeout = 0.05
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        with httpx.Client(base_url=server.origin, trust_env=False, timeout=3) as client:
            yield server, client
        server.expires = 0
        thread.join(timeout=2)
        assert not thread.is_alive()


def login(server, client):
    key = server.nonce
    client.headers["Origin"] = server.origin
    resp = client.post("/session", json={"nonce": key})
    assert resp.status_code == 200
    token = resp.json()["token"]
    assert token != key and server.nonce is None
    assert client.post("/session", json={"nonce": key}).status_code == 403
    client.headers["Authorization"] = "Bearer " + token


def test_panel_origin_link_and_session(panel):
    server, c = panel
    assert server.server_address[0] == "127.0.0.1"
    path = "/jobs/0/list"
    assert c.get(path).status_code == 403
    for asset in ["/", "/panel.css", "/panel.js"]:
        r = c.get(asset)
        assert r.status_code == 200 and server.nonce not in r.text
        assert (
            r.headers["cache-control"] == "no-store"
            and "frame-ancestors 'none'" in r.headers["content-security-policy"]
        )
        assert "access-control-allow-origin" not in r.headers
    secret = {"nonce": server.nonce}
    assert c.post("/session", json=secret).status_code == 403
    assert (
        c.post("/session", headers={"origin": "http://evil.invalid"}, json=secret).status_code
        == 403
    )
    assert (
        c.post(
            "/session", headers={"origin": server.origin}, json={"nonce": "x" * 1025}
        ).status_code
        == 403
    )
    assert (
        c.post("/session", headers={"origin": server.origin}, json={"nonce": "x"}).status_code
        == 403
    )
    login(server, c)
    for headers in (
        {"Host": "attacker.invalid"},
        {"Origin": "http://other.invalid"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Authorization": "Bearer different"},
    ):
        assert c.get(path, headers=headers).status_code == 403
    assert c.get(path).json()["total"] == 0
    assert c.get("/api-key").status_code == 404 and c.get("/jobs/abc/patch").status_code == 404
    assert c.post("/resume", json={"job_id": "test"}).status_code == 409
    assert c.post("/close", json={}).json()["closed"]
    assert server.token is None and not server.expires


def test_link_expiry(panel):
    server, _ = panel
    server.expires = time.monotonic() - 1
    with pytest.raises(Denied):
        server.exchange(server.nonce)


def test_stale_controls_and_scope(panel, root):
    server, c = panel
    s = Store(root)
    try:
        j = s.enqueue(task(task="private prompt"), server.cfg.default_model, cfg=server.cfg)
        s.update(j, summary="secret result", tests=[{"exit_code": 1, "stdout": "private output"}])
        login(server, c)
        row = c.get("/jobs/" + j)
        assert (
            row.status_code == 200
            and "secret result" not in row.text
            and "private output" not in row.text
        )
        assert "private prompt" not in row.text and "policy_id" not in row.text
        summary = c.get("/jobs/0/list").json()
        assert summary["counts"] == {"queued": 1} and "tests" not in summary["jobs"][0]
        assert summary["daily"]["limit_cny"] == server.cfg.day_cny
        act = {"action": "interrupt", "job_id": j, "status": "queued", "resume_count": 0}
        assert (
            c.post("/action", headers={"origin": "http://other.invalid"}, json=act).status_code
            == 403
        )
        for wrong in [
            {"status": "running"},
            {"resume_count": 1},
            {"action": "resume"},
            {"action": "answer"},
            {"extra": True},
            {"job_id": "../"},
        ]:
            assert c.post("/action", json=act | wrong).status_code == 409
        assert not s.result(j)["interrupt_requested"]
        assert c.post("/action", json=act).status_code == 200 and s.result(j)["interrupt_requested"]
        s.update(j, "interrupted")
        assert c.post("/action", json=act | {"action": "cancel"}).status_code == 409
        assert (
            c.post("/action", json=act | {"action": "cancel", "status": "interrupted"}).status_code
            == 200
        )
        assert s.result(j)["status"] == "cancelled" and not s.result(j)["usage"]["requests"]
        k = s.enqueue(task(), server.cfg.default_model, cfg=server.cfg)
        s.update(k, "failed", errors=["shared workflow cost limit", "private provider response"])
        answer = c.get("/jobs/" + k)
        assert "工作流剩余预算" in answer.json()["failure_hint"]
        assert "private provider response" not in answer.text
    finally:
        s.close()


async def test_snapshot_patch_and_revocation(root):
    j = await suspend(root)
    s = Store(root)
    try:
        cfg = Settings.load(root)
        summary = snapshot(s, cfg, "demo")
        assert summary["counts"] == {"interrupted": 1} and summary["daily"]["requests"] == 2
        assert not snapshot(s, cfg, "unknown")["jobs"]
        assert not snapshot(s, cfg, offset=100)["jobs"]
        for k in (
            "workspace",
            "diff_ref",
            "task",
            "summary",
            "allowed_paths",
            "errors",
            "questions_answered_secret",
            "grant_id",
            "policy_id",
        ):
            assert k not in summary["jobs"][0]
        r = detail(s, j)
        assert r["changed_files"] and "alpha/calc.py" not in json.dumps(summary)
        assert "a + b" in patch(s, j)["text"]
        f = Path(s.result(j)["diff_ref"])
        original = f.read_bytes()
        atomic(f, b"tampered")
        with pytest.raises(Denied):
            patch(s, j)
        atomic(f, original)
        (root / "projects/demo.json").unlink()
        assert "changed_files" not in detail(s, j)
        with pytest.raises(Denied):
            patch(s, j)
    finally:
        s.close()


async def test_panel_interrupt_live_worker(root):
    async def post(body):
        return ask()

    s = service(root, post)
    ctl = Store(root)
    try:
        j = s.spawn([task()], "委派 DS")[0]
        await pending(s, j)
        assert "pending_question" not in detail(ctl, j)
        action(
            ctl,
            {"action": "interrupt", "status": "waiting_for_parent", "job_id": j, "resume_count": 0},
        )
        assert (await terminal(s, j))["status"] == "interrupted"
        assert (await s.recovery.inspect(j))["eligible"]
    finally:
        ctl.close()
        await s.close()


def test_pairing_requires_local_approval_and_the_selected_browser(root):
    with Panel(root, pairing=True) as panel:
        a, b = panel.pair(), panel.pair()
        assert a["label"] != b["label"]
        assert panel.exchange(a["nonce"]) == {"pending": True}
        assert not panel.approve("000")
        assert panel.approve(a["label"])
        assert not panel.approve(b["label"])
        for credential in (b["nonce"], a["label"]):
            with pytest.raises(Denied):
                panel.exchange(credential)
        assert panel.exchange(a["nonce"])["token"]
        with pytest.raises(Denied):
            panel.exchange(a["nonce"])


def test_panel_has_unique_controls_and_bundled_assets():
    from html.parser import HTMLParser

    from deepseek_agents import dashboard

    seen = set()

    class IDs(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if name := dict(attrs).get("id"):
                assert name not in seen, name
                seen.add(name)

    panel = Path(dashboard.__file__).with_name("panel")
    IDs().feed((panel / "index.html").read_text())
    for name, _ in dashboard.STATIC.values():
        assert (panel / name).is_file()
    js = (panel / "panel.js").read_text()
    assert "innerHTML" not in js and "sessionStorage" in js and "localStorage" not in js
