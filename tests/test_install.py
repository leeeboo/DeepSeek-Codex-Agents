import os
import subprocess
import tomllib
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]


def test_roundtrip_install(tmp_path):
    data = tmp_path / "Service Data"
    config = tmp_path / "codex"
    config.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"VIRTUAL_ENV", "DEEPSEEK_API_KEY", "UV_PROJECT_ENVIRONMENT"}
    }
    env.update(DS_AGENTS_HOME=str(data), CODEX_HOME=str(config))

    def script(name, ok=True):
        p = subprocess.run(
            [str(BASE / "scripts" / (name + ".sh"))],
            env=env,
            capture_output=True,
            check=False,
            timeout=75,
        )
        assert (p.returncode == 0) == ok, p.stderr[-600:]

    toml = config / "config.toml"
    guidance = config / "AGENTS.md"
    orig = b'# personal comment\nmodel="keep-me"\n[mcp_servers.other]\ncommand="sample"'
    orig_md = "原有指引\n".encode()
    toml.write_bytes(orig)
    guidance.write_bytes(orig_md)
    script("install")
    new = toml.read_bytes(), guidance.read_bytes()
    parsed = tomllib.loads(new[0].decode())
    assert set(parsed["mcp_servers"]) == {"deepseek_agents", "other"}
    assert parsed["model"] == "keep-me"
    assert parsed["mcp_servers"]["deepseek_agents"]["command"] == str(data / "venv/bin/python")
    assert "DEEPSEEK_API_KEY" not in toml.read_text()
    if os.uname().sysname == "Darwin":
        host = data / "venv/bin/ds-keychain-host"
        assert host.is_file()
        for args in [["-c", "print(1)"], ["server", "--online"], ["shell"]]:
            assert subprocess.run([host, *args], check=False, env=env, timeout=5).returncode == 64
        assert (
            subprocess.run(
                [host, "doctor", "--help"], check=False, env=env, capture_output=True, timeout=8
            ).returncode
            == 0
        )
    assert (data / "config.toml").stat().st_mode & 0o777 == 0o600
    (data / "preserve").write_text("untouched")

    def maintenance(action, ok=True):
        proc = subprocess.run(
            [str(BASE / "scripts/maintenance.sh"), action],
            env=env,
            check=False,
            capture_output=True,
            timeout=75,
        )
        assert (proc.returncode == 0) == ok, proc.stderr[-800:]

    runtime = data / "venv"
    original = runtime.stat().st_ino
    maintenance("preview")
    assert original == runtime.stat().st_ino
    maintenance("disable")
    assert not tomllib.loads(toml.read_text())["mcp_servers"]["deepseek_agents"]["enabled"]
    maintenance("enable")
    assert toml.read_bytes() == new[0]
    cfg = data / "config.toml"
    saved = cfg.read_bytes()
    cfg.write_bytes(b"invalid toml")
    maintenance("repair", False)
    assert original == runtime.stat().st_ino and toml.read_bytes() == new[0]
    cfg.write_bytes(saved)
    maintenance("repair")
    assert original != runtime.stat().st_ino
    maintenance("rollback")
    assert original == runtime.stat().st_ino and toml.read_bytes() == new[0]
    script("install")
    assert new == (toml.read_bytes(), guidance.read_bytes())
    toml.write_bytes(new[0] + b'\n[mcp_servers.later]\ncommand="new"\n')
    script("uninstall")
    assert toml.read_bytes() == orig + b'\n[mcp_servers.later]\ncommand="new"\n'
    assert guidance.read_bytes() == orig_md
    assert (data / "preserve").read_text() == "untouched"
    assert not (config / "skills/deepseek-delegation").exists()
    assert any(p.read_bytes() == orig for p in (data / "backups").glob("*/config.toml"))
    toml.write_bytes(orig + b'\n[mcp_servers.deepseek_agents]\ncommand="mine"')
    script("install", False)
    assert toml.read_bytes().endswith(b'command="mine"')
