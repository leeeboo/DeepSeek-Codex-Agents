import httpx
import pytest
from test_integration import batch, worker
from test_parent import terminal
from test_recovery import EDIT, RESUME, suspend
from test_runtime import reply, service, task

from deepseek_agents.audit import audit, settle_response
from deepseek_agents.config import Project, Settings, Target
from deepseek_agents.preflight import capture, content
from deepseek_agents.security import Denied, atomic, explicit
from deepseek_agents.worktree import Workspace


@pytest.mark.parametrize(
    "case",
    ["pro", "missing", "invalid", "unknown", "usage", "amount", "details", "later", "resume"],
)
async def test_no_tools_for_unverified_reply(root, case):
    seen = []

    async def post(body):
        seen.append(body)
        if case == "later" and len(seen) == 1:
            return reply("list_files")
        data = reply("apply_patch", EDIT, text="All done. All tests passed.").json()
        data["model"] = {
            "pro": "deepseek-v4-pro",
            "invalid": "bad name",
            "usage": "deepseek-flash",
            "amount": "deepseek-flash",
            "details": "deepseek-flash",
        }.get(case, "surprise")
        if case == "missing":
            del data["model"]
        if case == "usage":
            data["usage"]["prompt_tokens"] = False
        if case == "amount":
            data["usage"]["completion_tokens"] = 30000
        if case == "details":
            data["usage"]["total_tokens"] = 99
        return httpx.Response(200, json=data)

    j = await suspend(root, write=False) if case == "resume" else None
    s = service(root, post)
    try:
        if j:
            info = await s.recovery.inspect(j)
            await s.recovery.resume(j, RESUME, info["checkpoint_id"], "inspect")
        else:
            j = s.spawn([task(mode="write")], "委派 DS")[0]
        result = await terminal(s, j)
        assert result["status"] == "failed" and not result["changed_files"]
        assert len(seen) == 1 + (case == "later")
        r = audit(s.store, j)
        assert not r["verified"] and r["usage"]["reserved_cny"] > 0
        last = r["requests"][-1]
        assert last["state"] == "held" and not last["estimated_cny"] and last["usage"]
        assert not s.store.db.execute(
            "select * from logs where job=? and event like 'tool apply_patch%'", (j,)
        ).fetchall()
    finally:
        await s.close()


async def test_exact_alias_and_duplicate(root):
    label = "flash-2026-local"

    async def post(body):
        return httpx.Response(200, json={**reply().json(), "model": label, "id": "req-1"})

    s = service(root, post)
    try:
        s.cfg.model_aliases = {label: "deepseek-flash"}
        j = s.spawn([task()], "委派 DS")[0]
        assert (await terminal(s, j))["status"] == "succeeded"
        bill = audit(s.store, j)
        rec = bill["requests"][0]
        assert bill["verified"] and rec["request_id"] == "req-1" and rec["reported"] == label
        with pytest.raises(Denied):
            settle_response(s.store, rec["local_id"], reply().json(), s.cfg, "deepseek-flash")
        assert audit(s.store, j) == bill
        s.store.db.execute("update requests set cost=0 where job=?", (j,))
        assert not audit(s.store, j)["verified"]
    finally:
        await s.close()


async def test_selected_text(root):
    p = Project.load(root, "demo")
    cfg = Settings.load(root)
    f = p.path / "sample.txt"
    f.write_text("selected")
    key = (await capture(root, cfg, "demo", ["sample.txt"]))["snapshot_id"]
    f.write_text("later private edit")
    t = task(snapshot_id=key, allowed_paths=["sample.txt"])
    w = Workspace(root, "inspect", p, t, cfg)
    await w.prepare()
    assert await w.read("sample.txt") == "selected"
    with pytest.raises(Denied):
        await w.read("alpha/calc.py")
    for kw in [{"use_head": True}, {"mode": "write"}, {"run_tests": True}]:
        with pytest.raises(Denied):
            t.model_copy(update=kw).authorize(p, cfg)
    with pytest.raises(ValueError, match="blocked path"):
        await capture(root, cfg, "demo", [".env"])


async def test_static_formats(root):
    p = Project.load(root, "demo")
    w = Workspace(root, "local", p, task(run_tests=True), Settings.load(root))
    w.inputs = {"a.json": '{"x":2,"x":3}', "b.md": "title", "c.toml": "x=", "sample.txt": "ok"}
    w.files = {n: (None, len(v), False) for n, v in w.inputs.items()}
    assert (await content(w))["exit_code"] == 1
    w.inputs.update({"a.json": '{"x":2}', "b.md": "# title", "c.toml": "x=1"})
    r = await content(w)
    assert r["exit_code"] == 0 and r["scope"] == "format-only" and r["tests_run"] == 4


@pytest.mark.parametrize(
    "q", ["委派“DS”是例句", "请翻译 委派 DS", "委派 DS 这句话", "如何委派 DS", "不要委派 DS"]
)
def test_mere_mention(q):
    with pytest.raises(Denied):
        explicit(q)


async def test_matrix_separate_scopes_and_revocation(root):
    p = Project.load(root, "demo").model_copy(
        update={"validator": "content", "verification_group": "joint"}
    )

    def register(name, scopes):
        atomic(
            root / f"projects/{name}.json",
            p.model_copy(update={"allowed_paths": scopes}).model_dump_json().encode(),
        )

    register("demo", ["alpha", "beta", "gamma"])
    register("other", ["alpha", "gamma"])
    s = service(root, worker)
    try:
        ids = await batch(s, tests=True)
        m = s.integrations
        targets = [Target(project_id=x) for x in ["demo", "other"]]
        pre = await m.inspect(ids, targets=targets, preview=True)
        assert pre["ok"] and pre["targets"][1]["job_ids"] == [ids[0], ids[2]]
        assert all(not f.startswith("beta") for f in pre["targets"][1]["files"])
        key = pre["preview_sha256"]
        await m.apply(key)
        assert (await m.verify(key))["verified"]
        from deepseek_agents.dashboard import detail

        panel = detail(s.store, ids[0])
        assert panel["billing"]["verified"]
        assert panel["integrations"][0]["status"] == "passed"
        assert len(panel["integrations"][0]["checks"]) == 2
        assert all(
            x["scope"] == "format-only" and "output" not in x
            for x in panel["integrations"][0]["checks"]
        )
        (root / "projects/other.json").unlink()
        assert detail(s.store, ids[0])["integrations"] == []
        with pytest.raises((Denied, FileNotFoundError)):
            await m.verify(key)
    finally:
        await s.close()


async def test_non_git_import(root):
    from pathlib import Path

    from deepseek_agents.preflight import import_text
    from deepseek_agents.worktree import git

    source = root.parent / "scratch"
    source.mkdir()
    (source / "note.md").write_text("# Document")
    (source / "omit.txt").write_text("not selected")
    record = await import_text(root, Settings.load(root), source, ["note.md"])
    folder = Path(record["root"])
    assert (folder / "note.md").read_text() == "# Document" and not (folder / "omit.txt").exists()
    assert not record["registered"] and not await git(folder, "status", "--porcelain")
    assert not (source / ".git").exists()


@pytest.mark.parametrize(
    "problem", ["zero", "compile", "revoked", "wrong_group", "missing_permission", "tampered"]
)
async def test_matrix_blocked(root, monkeypatch, problem):
    from pathlib import Path

    p = Project.load(root, "demo").model_copy(
        update={"validator": "content", "verification_group": "joint"}
    )
    atomic(root / "projects/demo.json", p.model_dump_json().encode())
    variant = p.model_copy(
        update={
            "verification_group": "other" if problem == "wrong_group" else "joint",
            "allow_tests": problem != "missing_permission",
        }
    )
    atomic(root / "projects/other.json", variant.model_dump_json().encode())
    s = service(root, worker)
    try:
        ids = await batch(s, modules=["alpha"], tests=True)
        m = s.integrations
        targets = [Target(project_id=x) for x in ["demo", "other"]]
        pre = await m.inspect(ids, targets=targets, preview=True)
        if problem in ("wrong_group", "missing_permission"):
            assert not pre["ok"]
            return
        key = pre["preview_sha256"]
        result = await m.apply(key)
        if problem in ("tampered", "revoked"):
            if problem == "revoked":
                (root / "projects/other.json").unlink()
            else:
                (Path(result["workspace"]) / "target-1" / "alpha/calc.py").write_text("changed")
            with pytest.raises((Denied, FileNotFoundError)):
                await m.verify(key)
            return

        async def empty(ws):
            return {
                "exit_code": 0,
                "tests_run": int(problem == "compile"),
                "build_for_testing_only": problem == "compile",
            }

        monkeypatch.setattr("deepseek_agents.sandbox.run_tests", empty)
        assert (await m.verify(key))["status"] == "failed"
    finally:
        await s.close()
