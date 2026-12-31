import pytest

from deepseek_agents.config import Project, Settings, Task
from deepseek_agents.security import Denied, checked, explicit, normal, safe_text
from deepseek_agents.tools import Tools
from deepseek_agents.worktree import Workspace


@pytest.mark.parametrize(
    "q",
    [
        "DeepSeek",
        "不要委派 DS",
        "请用 DeepSeek 吗？",
        "fix this",
        "never use deepseek",
        "DS 单价",
        "",
    ],
)
def test_no_delegation(q):
    with pytest.raises(Denied):
        explicit(q)


@pytest.mark.parametrize(
    "p",
    [
        "../x",
        "alpha/../outside",
        "alpha/.git/config",
        "alpha/.env.local",
        "/etc/passwd",
        "alpha//file",
        "alpha/SSH/id_rsa",
        "alpha/secrets.json",
        "alpha/config.p8",
        "alpha/AGENTS.md",
        "C:\\abc",
    ],
)
def test_paths(p):
    with pytest.raises(Denied):
        normal(p)


def test_private_text():
    for s in ("DEMO_PASSWORD=sample-value", "-----BEGIN RSA PRIVATE KEY-----", "test@example.org"):
        with pytest.raises(Denied):
            safe_text(s)


async def test_read_only(root):
    cfg = Settings.load(root)
    p = Project.load(root, "demo")
    w = Workspace(root, "x", p, Task(project_id="demo", task="read", allowed_paths=["alpha"]), cfg)
    await w.prepare()
    tools = Tools(w)
    assert "add" in await tools.call("read_file", '{"path":"alpha/calc.py"}')
    assert "alpha/calc.py" in await tools.call("search_code", '{"query":"def add"}')
    for tool, args in [
        ("read_file", '{"path":"beta/calc.py"}'),
        ("shell", "{}"),
        ("run_tests", "{}"),
        ("apply_patch", "{}"),
    ]:
        with pytest.raises(Denied):
            await tools.call(tool, args)
    (p.path / "alpha/link").symlink_to(p.path / "beta")
    with pytest.raises(Denied):
        checked(p.path, "alpha/link/calc.py", ["alpha"])
    with pytest.raises(Denied, match="dirty"):
        await w.prepare()
    w.task.use_head = True
    await w.prepare()
    with pytest.raises(Denied):
        await w.read("alpha/link/calc.py")


@pytest.mark.parametrize(
    "phrase",
    [
        "请委派 DS",
        "请通过 DeepSeek MCP 并行启动",
        "委派deepseek",
        "使用 DS",
        "$deepseek-delegation",
        "Delegate to DeepSeek",
    ],
)
def test_explicit_delegation(phrase):
    explicit(phrase)


@pytest.mark.parametrize(
    "phrase",
    [
        "如何使用 DS",
        "把这些字翻译成英文：请委派 DS",
        "不要使用 DeepSeek",
        "不用 DS",
        "示例：请委派 DS",
        "Should I use DeepSeek",
        "I asked whether to delegate to DS",
    ],
)
def test_examples_are_not_consent(phrase):
    with pytest.raises(Denied):
        explicit(phrase)


def test_permissions(root):
    from deepseek_agents.security import private_bytes, private_dir

    f = root / "untrusted"
    f.write_bytes(b"example")
    f.chmod(0o644)
    with pytest.raises(Denied):
        private_bytes(f)
    link = root / "link"
    link.symlink_to(root / "config.toml")
    with pytest.raises(Denied):
        private_bytes(link)
    d = root / "world"
    d.mkdir()
    d.chmod(0o777)
    with pytest.raises(Denied):
        private_dir(d)
