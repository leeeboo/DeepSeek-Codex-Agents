import subprocess
import sys
from pathlib import Path

import pytest

from deepseek_agents.config import Project
from deepseek_agents.security import atomic

BASE = Path(__file__).resolve().parents[1]


@pytest.fixture
def root(tmp_path, monkeypatch):
    data = tmp_path / "state"
    data.mkdir(mode=0o700)
    atomic(data / "config.toml", (BASE / "config.example.toml").read_bytes())
    (data / "projects").mkdir(mode=0o700)
    repo = tmp_path / "git"
    subprocess.run(
        [sys.executable, str(BASE / "scripts/example.py"), str(repo)],
        check=True,
        capture_output=True,
    )
    proj = Project(
        path=repo.resolve(),
        allowed_paths=["alpha", "beta", "gamma", "sample.txt"],
        allow_write=True,
        allow_tests=True,
        share_with_deepseek=True,
    )
    atomic(data / "projects/demo.json", proj.model_dump_json().encode())
    monkeypatch.setenv("DS_AGENTS_HOME", str(data))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr("deepseek_agents.provider.credential", lambda _: ("fake-only", "test"))
    return data
