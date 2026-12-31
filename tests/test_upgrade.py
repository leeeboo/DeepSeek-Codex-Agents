"""Upgrade failure cases use private temporary installations, never the user's app or account."""

import importlib
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest


@pytest.fixture
def up(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    for name in ("DEEPSEEK_API_KEY", "UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV"):
        monkeypatch.delenv(name, raising=False)
    return importlib.import_module("upgrade")


@pytest.fixture
def dbdir(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir(mode=0o700, exist_ok=True)
    with closing(sqlite3.connect(folder / "jobs.sqlite3")) as db:
        db.executescript("""
            CREATE TABLE jobs (state TEXT);
            CREATE TABLE integration_status (summary TEXT);
            INSERT INTO jobs VALUES ('succeeded');
        """)
    return folder


@pytest.mark.parametrize(
    "state", ["queued", "running", "waiting_for_parent", "unknown", "verifying"]
)
def test_busy_service_is_read_only(up, dbdir, state):
    with closing(sqlite3.connect(dbdir / "jobs.sqlite3")) as db:
        if state == "verifying":
            db.execute(
                "INSERT INTO integration_status VALUES (?)", (json.dumps({"status": state}),)
            )
        else:
            db.execute("UPDATE jobs SET state=?", (state,))
        db.commit()
        before = list(db.iterdump())
        with pytest.raises(RuntimeError, match="暂缓升级"):
            up.idle(dbdir)
        assert list(db.iterdump()) == before


@pytest.mark.parametrize("component", ["mcp", "monitor", "all"])
def test_selected_components_only(up, tmp_path, monkeypatch, component):
    events = []

    def service(data, backup, after):
        events.append("mcp")
        after()

    class App:
        def __init__(self, *args):
            events.append("init")

        def install(self):
            events.append("monitor")

    monkeypatch.setattr(up, "command", lambda *a, **kw: events.append(str(a[0])))
    monkeypatch.setattr(up, "upgrade_service", service)
    monkeypatch.setattr(up.monitor, "MonitorUpgrade", App)
    mcp, app = component != "monitor", component != "mcp"
    up.tests(mcp, app)
    up.deploy(tmp_path, mcp, app, tmp_path, tmp_path)
    assert events == (["uv"] * 3 if mcp else []) + (
        ["swift", "./monitor/build.sh", "init"] if app else []
    ) + (["mcp"] if mcp else []) + (["monitor"] if app else [])


def test_test_failure_never_installs(up, dbdir, monkeypatch):
    def fail(*args, **kw):
        raise RuntimeError("test failed")

    monkeypatch.setattr(up, "command", fail)
    monkeypatch.setattr(up, "deploy", lambda *a: pytest.fail("unexpected deploy"))
    monkeypatch.setattr(sys, "argv", ["upgrade.py", "mcp"])
    with pytest.raises(RuntimeError, match="test failed"):
        up.main()
    assert not (dbdir / "backups").exists()
    status = json.loads((dbdir / "upgrade-status.json").read_bytes())
    assert status["state"] == "failed" and not status["rollbacks"]
    assert status["steps"][1]["state"] == "failed"


@pytest.fixture
def app(up, tmp_path, monkeypatch):
    m = up.monitor
    target = tmp_path / "DS 监控.app"
    target.mkdir()
    (target / "build").write_text("old")
    monkeypatch.setattr(m, "APP", target)
    monkeypatch.setattr(m, "signature", lambda f: (f / "build").read_text())
    monkeypatch.setattr(m, "login_enabled", lambda: True)
    monkeypatch.setattr(m, "running", list)
    monkeypatch.setattr(m, "stop", lambda: None)
    monkeypatch.setattr(m, "wait_running", lambda *_: None)

    def run(command, *args, **kw):
        if command == "/usr/bin/ditto":
            shutil.copytree(*args)
            return ""
        assert command == target / m.EXECUTABLE and (target / "build").read_text() == "new"
        return "DS_CHECK_OK login=false detail=true"

    def build(script, stage, **kw):
        assert script == "./monitor/build.sh"
        stage.mkdir(parents=True)
        (stage / "build").write_text("new")

    monkeypatch.setattr(m, "run", run)
    monkeypatch.setattr(up, "command", build)
    return target


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS atomic bundle exchange")
def test_monitor_failed_login_rolls_back(up, app, tmp_path):
    with pytest.raises(RuntimeError, match="登录项"):
        up.deploy(tmp_path, False, True, tmp_path, tmp_path / "stage")
    assert (app / "build").read_text() == "old"
    assert (tmp_path / "monitor" / app.name / "build").read_text() == "old"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS atomic bundle exchange")
def test_joint_failure_restores_actual_runtime_and_both_components(up, app, tmp_path, monkeypatch):
    # Import the installer only after the isolated paths are set.
    sys.modules.pop("manage", None)
    manager = importlib.import_module("manage")
    try:
        data = tmp_path / "data"
        assert manager.data == data and manager.codex == tmp_path / "codex"
        manager.locked_configure("install")
        old = (data / "venv").stat().st_ino
        # Use the real service's empty schema. Never touch an installed job store.
        with closing(sqlite3.connect(data / "jobs.sqlite3")) as db:
            db.executescript("CREATE TABLE jobs(state); CREATE TABLE integration_status(summary);")
        guide = manager.codex / "AGENTS.md"
        guide.write_bytes(guide.read_bytes().replace("DeepSeek 委派".encode(), b"old policy"))
        original = guide.read_bytes()

        def verify(root):
            assert root == data and (root / "venv").stat().st_ino != old
            assert guide.read_bytes() != original

        monkeypatch.setattr(up, "verify_service", verify)
        with pytest.raises(RuntimeError, match="登录项"), up.progress.track(data, "all"):
            up.deploy(data, True, True, tmp_path, tmp_path / "stage")
        status = json.loads((data / "upgrade-status.json").read_bytes())
        assert status["state"] == "rolled_back"
        assert status["steps"][-1]["state"] == "failed"
        assert status["rollbacks"] == [
            {"title": "MCP 服务及配置", "state": "passed"},
            {"title": "监控应用", "state": "passed"},
        ]
        assert (app / "build").read_text() == "old"
        assert guide.read_bytes() == original and (data / "venv").stat().st_ino == old
        assert not (data / ".previous-runtime").exists()
        assert (tmp_path / "service/jobs.sqlite3").is_file()
    finally:
        sys.modules.pop("manage", None)


def test_mcp_doctor_failure_preserves_previous_rollback(up, tmp_path, monkeypatch):
    sys.modules.pop("manage", None)
    manager = importlib.import_module("manage")
    try:
        data = tmp_path / "data"
        assert manager.data == data and manager.codex == tmp_path / "codex"
        manager.locked_configure("install")
        manager.locked_configure("install")
        old = (data / "venv").stat().st_ino
        pointer = (data / ".previous-runtime").read_bytes()
        with closing(sqlite3.connect(data / "jobs.sqlite3")) as db:
            db.executescript("CREATE TABLE jobs(state); CREATE TABLE integration_status(summary);")

        def fail(root):
            assert (root / "venv").stat().st_ino != old
            raise RuntimeError("validation failed")

        monkeypatch.setattr(up, "verify_service", fail)
        with pytest.raises(RuntimeError, match="validation failed"):
            up.deploy(data, True, False, tmp_path, None)
        assert (data / "venv").stat().st_ino == old
        assert (data / ".previous-runtime").read_bytes() == pointer
        assert (data / "backups" / json.loads(pointer)["backup"] / "runtime").is_dir()
    finally:
        sys.modules.pop("manage", None)


def test_bad_doctor_output_is_not_accepted(up, tmp_path, monkeypatch):
    from subprocess import CompletedProcess

    valid = {
        "ok": True,
        "registered": True,
        "delegation_rule": True,
        "explicit_skill": True,
        "online": "skipped",
        "handshake": {"tools": ["list_agents"]},
    }
    for invalid in (
        {"ok": False},
        {"explicit_skill": False},
        {"handshake": {}},
        {"registered": False},
    ):

        def doctor(*args, report=valid | invalid, **kwargs):
            return CompletedProcess(args, 0, json.dumps(report))

        monkeypatch.setattr(up.subprocess, "run", doctor)
        with pytest.raises(RuntimeError, match="doctor"):
            up.verify_service(tmp_path)


def test_verify_handles_parent_alias_but_rejects_source_import(up, tmp_path, monkeypatch):
    from subprocess import CompletedProcess

    real = tmp_path / "actual"
    runtime = real / "venv"
    package = runtime / "lib/deepseek_agents"
    source = tmp_path / "src/deepseek_agents"
    for directory in (package, source):
        directory.mkdir(parents=True)
        (directory / "__init__.py").write_text("# test")
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(up, "ROOT", tmp_path)
    output = json.dumps(
        {
            "service_version": "test",
            "ok": True,
            "registered": True,
            "delegation_rule": True,
            "explicit_skill": True,
            "online": "skipped",
            "handshake": {"tools": ["list_agents"]},
        }
    )
    monkeypatch.setattr(up.subprocess, "run", lambda *a, **kw: CompletedProcess(a, 0, output))

    def loaded(path):
        monkeypatch.setattr(
            up.subprocess, "check_output", lambda *a, **kw: str(path / "__init__.py")
        )

    loaded(package)
    up.verify_service(alias)
    offline = json.loads(output) | {"ok": False, "credential": "missing"}
    with monkeypatch.context() as local:
        local.setattr(up, "doctor", lambda runtime: (1, offline))
        with pytest.raises(RuntimeError, match="doctor"):
            up.verify_service(alias)
        with up.progress.track(tmp_path, "mcp"):
            up.verify_service(alias, missing_before=True)
        warning = json.loads((tmp_path / "upgrade-status.json").read_bytes())["warning"]
        assert "仅核验本机功能" in warning
        offline["handshake"] = {}
        with pytest.raises(RuntimeError, match="doctor"):
            up.verify_service(alias, missing_before=True)
    loaded(source)
    with pytest.raises(RuntimeError, match="安装副本"):
        up.verify_service(alias)


@pytest.mark.parametrize("scope", ["mcp", "monitor", "all"])
def test_upgrade_journal_real_time_private_and_scoped(up, tmp_path, scope):
    p = up.progress
    status = tmp_path / "upgrade-status.json"
    with p.track(tmp_path, scope):
        assert status.stat().st_mode & 0o777 == 0o600
        stages = json.loads(status.read_bytes())["steps"]
        assert any(s["key"] == "doctor" for s in stages) == (scope != "monitor")
        assert any(s["key"] == "window" for s in stages) == (scope != "mcp")
        for s in stages[1:]:
            p.phase(s["key"])
            p.detail("局部进度", 73)
            report = json.loads(status.read_bytes())
            current = next(x for x in report["steps"] if x["state"] == "running")
            assert current["key"] == s["key"] and current["percent"] == 73
    done = json.loads(status.read_bytes())
    assert done["state"] == "passed" and all(x["state"] == "passed" for x in done["steps"])


def test_rollback_error_not_reported_as_recovered(up, tmp_path):
    p = up.progress
    with pytest.raises(RuntimeError), p.track(tmp_path, "mcp"):
        p.phase("doctor")
        with p.restoring("MCP"):
            raise RuntimeError("never-store-this-error-text")
    raw = (tmp_path / "upgrade-status.json").read_text()
    assert "never-store-this-error-text" not in raw
    assert json.loads(raw)["state"] == "rollback_failed"


def test_real_output_to_progress_without_private_log(up, tmp_path):
    with up.progress.track(tmp_path, "mcp"):
        up.progress.phase("python")
        up.command(sys.executable, "-c", "print('private-data PASSED [ 48%]')", report="python")
        status = (tmp_path / "upgrade-status.json").read_text()
        assert "private-data" not in status and json.loads(status)["steps"][1]["percent"] == 48


def test_gui_supplies_account_without_secrets(up, monkeypatch):
    monkeypatch.delenv("USER", raising=False)
    monkeypatch.delenv("LOGNAME", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "private")
    monkeypatch.setenv("DS_UPGRADE_GUI", "1")
    commands = []
    monkeypatch.setattr(up, "command", lambda *a, **kw: commands.append(kw["env"]))
    up.tests(True, True)
    assert commands
    for env in commands:
        assert env["USER"] == env["LOGNAME"] == up.pwd.getpwuid(up.os.getuid()).pw_name
        assert "DEEPSEEK_API_KEY" not in env and "DS_UPGRADE_GUI" not in env


def test_failed_test_report_excludes_parameters_and_logs(up, tmp_path):
    with pytest.raises(up.subprocess.CalledProcessError), up.progress.track(tmp_path, "mcp"):
        up.progress.phase("python")
        up.command(
            sys.executable,
            "-c",
            "print('FAILED tests/test_x.py::test_hello[private] - private');raise SystemExit(1)",
            report="python",
        )
    report = (tmp_path / "upgrade-status.json").read_text()
    assert "test_hello" in report and "private" not in report
    assert json.loads(report)["state"] == "failed"


@pytest.mark.parametrize("build", [8, 9])
@pytest.mark.parametrize("enabled", ["true", "false"])
def test_gui_login_check_only_queries_installed_monitor(up, tmp_path, monkeypatch, build, enabled):
    m = up.monitor
    monkeypatch.setenv("DS_UPGRADE_GUI", "1")
    monkeypatch.setattr(m, "APP", tmp_path)
    info = tmp_path / "Contents/Info.plist"
    info.parent.mkdir()
    info.write_bytes(m.plistlib.dumps({"CFBundleVersion": str(build)}))
    monkeypatch.setattr(m, "wait_running", lambda *_: None)

    def run(command, flag, **kw):
        assert command == tmp_path / m.EXECUTABLE
        if build == 8:
            assert flag == "--upgrade-check"
            return f"DS_CHECK_OK login={enabled} detail=true"
        assert flag == "--login-status"
        return f"login={enabled}"

    monkeypatch.setattr(m, "run", run)
    assert m.login_enabled() == (enabled == "true")
    monkeypatch.setattr(m, "run", lambda *args, **kw: "")
    with pytest.raises(RuntimeError, match="登录项"):
        m.login_enabled()
