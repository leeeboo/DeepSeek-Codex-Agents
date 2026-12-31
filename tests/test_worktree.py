import pytest

from deepseek_agents.config import Project, Settings, Task
from deepseek_agents.security import Denied
from deepseek_agents.worktree import Workspace, cleanup, git


async def make_ws(root):
    p = Project.load(root, "demo")
    w = Workspace(
        root,
        "a" * 32,
        p,
        Task(project_id="demo", task="fix", allowed_paths=["alpha"], mode="write", run_tests=True),
        Settings.load(root),
    )
    await w.prepare()
    await w.materialize()
    return w


async def test_write_and_cleanup(root):
    w = await make_ws(root)
    assert not (w.path / "beta").exists()
    assert not await git(w.path, "status", "--porcelain")
    with pytest.raises(Denied):
        await w.patch("beta/calc.py", "a + b", "a * b")
    with pytest.raises(Denied):
        await w.patch("alpha/calc.py", "n/a", "nothing")
    await w.patch("alpha/calc.py", "a - b", "a + b")
    await w.patch("alpha/new.py", "", "print(1)\\n")
    r = await w.collect()
    assert r["changed_files"] == ["alpha/calc.py", "alpha/new.py"]
    assert "a - b" in (w.repo / "alpha/calc.py").read_text()
    assert not await git(w.repo, "status", "--porcelain")
    await git(w.repo, "apply", "--check", r["diff_ref"])
    r["job_id"] = w.job_id
    with pytest.raises(Denied, match="acknowledge"):
        await cleanup(root, w.project, r, None)
    (w.path / "local").write_text("local")
    with pytest.raises(Denied, match="untracked"):
        await cleanup(root, w.project, r, r["diff_sha256"])
    (w.path / "local").unlink()
    await cleanup(root, w.project, r, r["diff_sha256"])
    assert not w.path.exists()


@pytest.mark.docker
async def test_real_tests(root):
    from deepseek_agents.sandbox import run_tests

    w = await make_ws(root)
    before = await run_tests(w)
    assert before["exit_code"] == 1 and "AssertionError" in before["output"], before
    await w.patch("alpha/calc.py", "a - b", "a + b")
    await w.patch(
        "alpha/test_isolation.py",
        "",
        """import os, unittest, socket
class Safety(unittest.TestCase):
    def test_isolation(self):
        self.assertEqual(os.getuid(),65534)
        self.assertNotIn("DEEPSEEK_API_KEY",os.environ)
        self.assertFalse(os.path.exists("/Users"))
        self.assertFalse(os.path.exists("/var/run/docker.sock"))
        self.assertEqual([i[1] for i in socket.if_nameindex()],["lo"])
        with self.assertRaises(OSError):
            open("/example","w")
""",
    )
    after = await run_tests(w)
    assert after["exit_code"] == 0 and "Ran 2 tests" in after["output"], after


@pytest.mark.docker
async def test_cancel_process_and_container(root, monkeypatch):
    import asyncio

    from deepseek_agents import sandbox

    w = await make_ws(root)
    await w.patch("alpha/test_pause.py", "", "import time\ntime.sleep(60)\n")
    started = asyncio.Event()
    original = asyncio.create_subprocess_exec
    children = []

    async def track(*args, **kwargs):
        child = await original(*args, **kwargs)
        if "run" in args:
            children.append(child)
            started.set()
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", track)
    call = asyncio.create_task(sandbox.run_tests(w))
    await asyncio.wait_for(started.wait(), 5)

    async def containers():
        rc, res = await sandbox.process(
            sandbox.docker(root) + ["ps", "-aq", "--filter", "label=ds-agent=" + w.job_id], b"", 5
        )
        assert rc == 0, res
        return res.strip()

    async with asyncio.timeout(8):
        while not await containers():
            await asyncio.sleep(0.1)
    await asyncio.sleep(0.3)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert children[0].returncode is not None
    assert not await containers()


@pytest.mark.docker
async def test_test_deadline(root):
    from deepseek_agents.sandbox import run_tests

    w = await make_ws(root)
    w.cfg.test_timeout = 1
    await w.patch("alpha/test_pause.py", "", "import time\ntime.sleep(60)\n")
    r = await run_tests(w)
    assert r["exit_code"] == 124 and r["timed_out"]


async def test_dirty_and_sensitive_worktree(root):
    from deepseek_agents.config import Project, Settings, Task
    from deepseek_agents.worktree import Workspace, git

    p = Project.load(root, "demo")
    src = p.path / "alpha"
    (src / "link.py").symlink_to(p.path / "beta/calc.py")
    (src / "oversize").write_bytes(b"*" * 140000)
    (src / "config.py").write_text('api_key="blocked-text"')
    (src / ".env").write_text("example")
    (src / "opaque").write_bytes(b"payload\x00")
    await git(p.path, "add", "-A")
    await git(
        p.path,
        "-c",
        "user.name=Example",
        "-c",
        "user.email=test@localhost",
        "commit",
        "-m",
        "fixture",
    )
    (src / "calc.py").write_text("local changes")
    w = Workspace(
        root,
        "b" * 32,
        p,
        Task(
            project_id="demo",
            task="fix",
            allowed_paths=["alpha"],
            write_paths=["alpha/calc.py"],
            mode="write",
            use_head=True,
        ),
        Settings.load(root),
    )
    await w.prepare()
    await w.materialize()
    for f in ("config.py", ".env", "opaque", "link.py", "oversize"):
        assert not (w.path / "alpha" / f).exists()
        with pytest.raises(Denied):
            await w.read("alpha/" + f)
    with pytest.raises(Denied):
        await w.patch("alpha/test_calc.py", "test", "x")
    assert "a - b" in await w.read("alpha/calc.py")
    await w.patch("alpha/calc.py", "a - b", "a + b")
    assert (src / "calc.py").read_text() == "local changes"
    assert (await w.collect())["changed_files"] == ["alpha/calc.py"]
