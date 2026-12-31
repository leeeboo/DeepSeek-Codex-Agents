"""Upgrade independently installed components. No model calls or production test jobs."""

import argparse
import fcntl
import json
import os
import pwd
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, closing, nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = Path.home() / "Library/Application Support/deepseek-codex-agents"
sys.path.insert(0, str(ROOT / "scripts"))
import monitor_upgrade as monitor
import upgrade_progress as progress


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def private(path):
    path.mkdir(mode=0o700, exist_ok=True)
    st = path.lstat()
    check(
        stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077,
        f"需要当前用户的私有目录 {path}",
    )
    return path


def idle(data, backup=None):
    path = data / "jobs.sqlite3"
    check(path.is_file() and not path.is_symlink(), "未找到已安装服务的任务库")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        active = db.execute(
            "SELECT count(*) FROM jobs WHERE state IS NULL OR state NOT IN "
            "('succeeded','failed','cancelled','interrupted','skipped')"
        ).fetchone()[0]
        verifying = db.execute(
            "SELECT count(*) FROM integration_status WHERE json_extract(summary,'$.status')='verifying'"
        ).fetchone()[0]
        if active or verifying:
            progress.detail(f"暂缓升级，活动任务 {active}，集成复验 {verifying}")
        check(not active and not verifying, f"暂缓升级，活动任务 {active}，集成复验 {verifying}")
        if backup:
            with closing(sqlite3.connect(backup / "jobs.sqlite3")) as target:
                db.backup(target)
                check(target.execute("PRAGMA quick_check").fetchall() == [("ok",)], "账本备份损坏")


def snapshot(data, folder):
    folder.mkdir(mode=0o700)
    idle(data, folder)
    for f in [
        data / "config.toml",
        *(data.glob("providers.json")),
        *(data / "projects").glob("*.json"),
    ]:
        check(f.is_file() and not f.is_symlink(), "服务配置或登记文件异常")
        dest = folder / f.relative_to(data)
        dest.parent.mkdir(mode=0o700, exist_ok=True)
        shutil.copyfile(f, dest)
        check(dest.read_bytes() == f.read_bytes(), "备份期间配置发生变更")
    print("配置和账本备份", folder, flush=True)


def command(*args, report=None, **options):
    if not report:
        subprocess.run(args, cwd=ROOT, check=True, **options)
        return
    previous = -1
    failures = set()
    with subprocess.Popen(
        args,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        **options,
    ) as child:
        try:
            for line in child.stdout:
                print(line, end="", flush=True)
                if report == "python":
                    # Never include pytest parameters, traceback text or paths in the GUI.
                    failure = re.match(
                        r"^(?:FAILED|ERROR) tests/[\w./]+::(?:\w+::)?(test_[A-Za-z0-9_]{1,100})",
                        line,
                    )
                    if failure:
                        failures.add(failure[1])
                    mark = re.search(r"\[\s*(\d+)%\]\s*$", line)
                    if mark and int(mark[1]) != previous:
                        previous = int(mark[1])
                        progress.detail(f"离线测试 {previous}%", previous)
                    passed = re.search(r"\b(\d+) passed\b", line)
                    if passed:
                        progress.detail(f"Ruff 通过 · {passed[1]} 项测试通过", 100)
                elif match := re.search(r"Executed (\d+) tests?, with 0 failures", line):
                    progress.detail(f"{match[1]} 项测试通过", 100)
        except BaseException:
            child.terminate()
            raise
        if child.wait():
            progress.detail(
                f"{len(failures)} 个测试函数失败 · {min(failures)}"
                if failures
                else f"测试未通过 · 退出码 {child.returncode}"
            )
            raise subprocess.CalledProcessError(child.returncode, args)


def tests(mcp, app):
    env = os.environ.copy()
    env.pop("DEEPSEEK_API_KEY", None)
    env.pop("DS_UPGRADE_GUI", None)
    # XcodeGen needs the account name even in the minimal LaunchServices environment.
    env["USER"] = env["LOGNAME"] = pwd.getpwuid(os.getuid()).pw_name
    if mcp:
        progress.phase("python")
        progress.detail("同步锁定依赖、运行 Ruff")
        print("检查 MCP 源码并执行离线测试", flush=True)
        check(not (ROOT / ".venv").is_symlink(), "拒绝使用链接的开发虚拟环境")
        command("uv", "sync", "--frozen", "--python", "3.12", env=env)
        uv = ["uv", "run", "--frozen"]
        command(*uv, "ruff", "check", "src", "scripts", "tests", env=env)
        with tempfile.TemporaryDirectory() as tmp:
            command(
                *uv,
                "pytest",
                "-v",
                "--color=no",
                "--basetemp",
                str(Path(tmp) / "suite"),
                "-m",
                "not live and not docker and not apple",
                env=env,
                report="python",
            )
    if app:
        progress.phase("swift")
        print("执行监控 Swift 测试", flush=True)
        command("swift", "test", "--package-path", "monitor", "-j", "2", env=env, report="swift")


def doctor(runtime):
    cli = runtime / "bin/ds-agents"
    result = subprocess.run(
        [cli, "doctor"], check=False, cwd="/", stdout=subprocess.PIPE, timeout=100
    )
    return result.returncode, json.loads(result.stdout)


def verify_service(data, *, missing_before=False):
    runtime = data / "venv"
    code, doc = doctor(runtime)
    # Missing before and after permits offline setup only. Never mask lost access.
    missing = missing_before and code == 1 and doc.get("credential") == "missing"
    check(
        ((code == 0 and doc.get("ok")) or missing)
        and doc.get("registered")
        and doc.get("delegation_rule")
        and doc.get("explicit_skill")
        and doc.get("handshake", {}).get("tools")
        and doc.get("online") == "skipped",
        "全局 doctor 未通过，请检查注册、凭据、Skill 与 MCP 握手",
    )
    installed = (
        Path(
            subprocess.check_output(
                [
                    runtime / "bin/python",
                    "-I",
                    "-c",
                    "import deepseek_agents; print(deepseek_agents.__file__)",
                ],
                cwd="/",
                text=True,
                timeout=15,
            ).strip()
        )
        .resolve()
        .parent
    )

    def sources(base):
        return {p.relative_to(base): p.read_bytes() for p in base.rglob("*.py")}

    check(
        installed.is_relative_to(runtime.resolve(strict=True))
        and sources(installed)
        == sources(
            ROOT / "src/deepseek_agents"
            if (ROOT / "src").exists()
            else ROOT / "Runtime/lib/python3.12/site-packages/deepseek_agents"
        ),
        "安装副本与源码不一致",
    )
    if missing:
        progress.warning("尚未配置共享钥匙串，仅核验本机功能。请在监控中管理密钥。")
        print("尚未配置共享钥匙串，已核验离线功能。")
    progress.detail(f"握手成功 · {len(doc['handshake']['tools'])} 个工具 · 源码一致")
    print(
        f"MCP {doc['service_version']} 离线握手通过，{len(doc['handshake']['tools'])} 个工具",
        flush=True,
    )


def upgrade_service(data, backup, after, runtime=None):
    import manage

    check(
        manage.data == data
        and (data / "venv/bin/ds-agents").is_file()
        and (data / ".runtime").is_file(),
        "首次安装请使用 scripts/install.sh",
    )
    import tomllib

    config = tomllib.loads((manage.codex / "config.toml").read_text())
    server = config.get("mcp_servers", {}).get("deepseek_agents", {})
    check(
        server.get("command") == str(data / "venv/bin/python") and server.get("enabled", True),
        "目标 MCP 未注册或已停用，请检查 CODEX_HOME 和 DS_AGENTS_HOME",
    )
    manage.locked_configure("preview")
    missing_before = False
    if os.environ.get("DS_UPGRADE_GUI") == "1":
        code, before = doctor(data / "venv")
        missing_before = code == 1 and before.get("credential") == "missing"

    def before_switch():
        snapshot(data, backup)
        progress.phase("install")

    def verify():
        idle(data)
        progress.phase("doctor")
        if missing_before:
            verify_service(data, missing_before=True)
        else:
            verify_service(data)
        after()

    manage.locked_configure(
        "install",
        runtime=runtime,
        guard=before_switch,
        verify=verify,
        recovery=lambda: progress.restoring("MCP 服务及配置"),
    )


def deploy(data, mcp, app, backups, tmp, *, release=None, runtime=None):
    update = None
    if app and release is None:
        progress.phase("build")
        stage = tmp / monitor.APP.name
        command(
            "./monitor/build.sh",
            stage,
            env={k: v for k, v in os.environ.items() if k != "DEEPSEEK_API_KEY"},
        )
        update = monitor.MonitorUpgrade(stage, backups / "monitor" / monitor.APP.name)

    elif app:
        update = monitor.MonitorUpgrade(release, backups / "monitor" / monitor.APP.name)

    def finish():
        if update:
            update.install()

    try:
        if mcp:
            progress.phase("prepare")
            if runtime is not None:
                upgrade_service(data, backups / "service", finish, runtime)
            else:
                upgrade_service(data, backups / "service", finish)
        else:
            finish()
    except BaseException:
        if update:
            with (
                progress.restoring("监控应用")
                if update.swapped or update.stopped
                else nullcontext()
            ):
                update.rollback()
        raise


def main():
    parser = argparse.ArgumentParser(description="测试、备份、升级并验证；失败自动回滚")
    parser.add_argument("component", nargs="?", default="all", choices=["all", "mcp", "monitor"])
    parser.add_argument("--signed-app", type=Path, help="本机已签名并公证的完整版本")
    args = parser.parse_args()
    component = args.component
    if args.signed_app:
        check(component == "all" and args.signed_app.is_absolute(), "请指定 all 和绝对路径")
    mcp, app = component != "monitor", component != "mcp"

    data = Path(os.environ.get("DS_AGENTS_HOME", DEFAULT))
    check(data.is_absolute() and data.is_dir() and not data.is_symlink(), "请检查全局数据目录")
    if app:
        check(data == DEFAULT, "正式监控使用默认数据目录，禁止在临时环境替换正式应用")
    with ExitStack() as stack:
        lock = stack.enter_context((private(data) / ".upgrade-lock").open("a"))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("已有升级正在执行") from None
        stack.enter_context(progress.track(data, component))
        if app:
            monitor.signature(monitor.APP)
        if mcp:
            idle(data)
        tests(mcp, app)
        if mcp:
            idle(data)
        backups = private(data / "backups") / f"upgrade-{time.time_ns()}"
        backups.mkdir(mode=0o700)
        print("本次升级备份", backups, flush=True)
        tmp = None
        if app:
            tmp = Path(
                stack.enter_context(
                    tempfile.TemporaryDirectory(prefix=".ds-upgrade-", dir=monitor.APP.parent)
                )
            )
        if args.signed_app:
            import plistlib
            import tomllib

            progress.phase("build")
            stage = tmp / monitor.APP.name
            check(not args.signed_app.is_symlink(), "应用不能是符号链接")
            command("/usr/bin/ditto", args.signed_app, stage)
            monitor.signature(stage)
            command("/usr/sbin/spctl", "--assess", "--type", "execute", stage)
            info = plistlib.loads((stage / "Contents/Info.plist").read_bytes())
            expected = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
            check(info["CFBundleShortVersionString"] == expected, "安装包版本不匹配")
            signer = subprocess.run(
                ["/usr/bin/codesign", "-dv", "--verbose=4", stage],
                capture_output=True,
                text=True,
                check=True,
            ).stderr
            identity = re.search(
                r"^Authority=(Developer ID Application: .+)$", signer, re.MULTILINE
            )
            trusted = subprocess.check_output(
                ["/usr/bin/security", "find-identity", "-v", "-p", "codesigning"], text=True
            )
            check(identity and f'"{identity[1]}"' in trusted, "请使用本机 Developer ID 签名")
            runtime = stage / "Contents/Resources/Kit/Runtime"
            check((runtime / "bin/python").is_file(), "安装包缺少内置运行时")
            deploy(data, mcp, app, backups, tmp, release=stage, runtime=runtime)
        else:
            deploy(data, mcp, app, backups, tmp)
    print(f"升级与本机验证完成 [{component}]")
    if mcp:
        print("请在新 Codex 对话中确认工具加载。未调用模型。")


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    try:
        main()
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyboardInterrupt,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        print(f"升级未完成 [{type(exc).__name__}] {exc}", file=sys.stderr)
        sys.exit(1)
