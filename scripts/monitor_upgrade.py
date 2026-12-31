"""Swap a verified macOS bundle on its own volume, preserving the original for rollback."""

import ctypes
import hashlib
import json
import os
import plistlib
import re
import subprocess
import time
from pathlib import Path

from upgrade_progress import detail, phase

APP = Path("/Applications/DS 监控.app")
IDENTIFIER = "local.codex.deepseek.monitor"
EXECUTABLE = Path("Contents/MacOS/DSMonitor")


def run(*args, timeout=30):
    return subprocess.run(
        args,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=timeout,
        env={k: v for k, v in os.environ.items() if k != "DEEPSEEK_API_KEY"},
    ).stdout.strip()


def signature(app):
    if app.is_symlink() or not app.is_dir():
        raise RuntimeError(f"需要已有的独立应用 {app}")
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if (info.get("CFBundleIdentifier"), info.get("CFBundleExecutable")) != (
        IDENTIFIER,
        EXECUTABLE.name,
    ):
        raise RuntimeError("监控应用身份不匹配")
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)
    result = {}
    for f in app.rglob("*"):
        if f.is_symlink():
            raise RuntimeError("监控应用中有意外链接")
        if f.is_file():
            result[f.relative_to(app)] = hashlib.sha256(f.read_bytes()).digest()
    return result


def running(quit_app=False):
    # NSRunningApplication.terminate requests a graceful quit; never kill by process name.
    src = """
    ObjC.import("AppKit")
    function run(argv) {
      const apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier(argv[0]).js
      if (apps.length > 1 || apps.some(a => ObjC.unwrap(a.bundleURL.path) !== argv[1]))
        throw Error("请先退出其他位置的 DS 监控")
      if (apps.length && argv[2] === "quit" && !apps[0].terminate)
        throw Error("旧版未能退出")
      return JSON.stringify(apps.map(a => a.processIdentifier))
    }
    """
    answer = run(
        "/usr/bin/osascript",
        "-l",
        "JavaScript",
        "-e",
        src,
        IDENTIFIER,
        APP,
        "quit" if quit_app else "query",
        timeout=8,
    )
    return json.loads(answer)


def wait_running(expected):
    until = time.monotonic() + 12
    while time.monotonic() < until:
        pids = running()
        if bool(pids) == expected:
            if not expected:
                return
            time.sleep(1)
            if running() == pids:
                return
        time.sleep(0.25)
    raise RuntimeError("监控进程状态未达到预期")


def stop():
    if running(quit_app=True):
        wait_running(False)


def start():
    run("/usr/bin/open", "-g", APP)
    wait_running(True)


def login_enabled():
    # Read only this app’s own SMAppService status. Build 8 has the full check only.
    build = int(plistlib.loads((APP / "Contents/Info.plist").read_bytes())["CFBundleVersion"])
    if build >= 9:
        result = run(APP / EXECUTABLE, "--login-status")
        if result not in {"login=true", "login=false"}:
            raise RuntimeError("无法读取监控登录项")
        return result == "login=true"
    if build == 8:
        result = run(APP / EXECUTABLE, "--upgrade-check", timeout=35)
        wait_running(False)
        if not re.fullmatch(r"DS_CHECK_OK login=(true|false) detail=(true|false)", result):
            raise RuntimeError("无法核验旧版监控登录项")
        return "login=true" in result
    # Legacy installs predate the upgrade window and have no reliable self-check.
    if os.environ.get("DS_UPGRADE_GUI"):
        raise RuntimeError("请先在终端升级旧版监控")
    # Only retain the matching record's boolean, never log the system login-item dump.
    records = run("/usr/bin/sfltool", "dumpbtm", timeout=75).split("UUID:")
    return any(
        f"Bundle Identifier: {IDENTIFIER}" in r
        and f"URL: {APP}" in r
        and re.search(r"Disposition:\s*\[enabled,\s*allowed\b", r)
        for r in records
    )


def swap(a, b):
    # Darwin renamex_np(RENAME_SWAP) leaves both names untouched if the swap fails.
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    if rename(os.fsencode(a), os.fsencode(b), 0x00000002):
        raise OSError(ctypes.get_errno(), "无法原子交换应用")


class MonitorUpgrade:
    def __init__(self, stage, backup):
        self.stage = stage
        self.backup = backup
        self.old = signature(APP)
        self.new = signature(stage)
        self.swapped = self.stopped = False

    def install(self):
        phase("backup")
        self.was_running = bool(running())
        self.backup.parent.mkdir(mode=0o700, exist_ok=False)
        print("监控备份", self.backup, flush=True)
        run("/usr/bin/ditto", APP, self.backup)
        if signature(self.backup) != self.old or signature(APP) != self.old:
            raise RuntimeError("监控备份校验失败或原应用已变更")
        phase("swap")
        self.stopped = self.was_running
        stop()
        self.login = login_enabled()
        if signature(APP) != self.old or signature(self.stage) != self.new:
            raise RuntimeError("切换前应用已变更")
        swap(APP, self.stage)
        self.swapped = True
        if signature(APP) != self.new:
            raise RuntimeError("已安装应用与构建产物不符")
        phase("window")
        check = run(APP / EXECUTABLE, "--upgrade-check", timeout=35)
        if not re.fullmatch(r"DS_CHECK_OK login=(true|false) detail=(true|false)", check) or (
            self.login != ("login=true" in check)
        ):
            raise RuntimeError("监控窗口或登录项验证失败")
        wait_running(False)
        if self.was_running:
            start()
        info = "面板开合、详情与刷新" if "detail=true" in check else "面板开合与刷新（无可见任务）"
        detail(info + (" · 登录启动已开启" if "login=true" in check else " · 登录启动未开启"))
        print("监控应用验证通过", check, flush=True)

    def rollback(self):
        if self.swapped:
            stop()
            if signature(self.stage) != self.old:
                raise RuntimeError(f"旧版校验失败，请检查备份 {self.backup}")
            swap(APP, self.stage)
            if signature(APP) != self.old:
                raise RuntimeError(f"监控回滚校验失败，请检查备份 {self.backup}")
            print("监控已恢复原应用并验签", flush=True)
        if self.stopped and not running():
            start()
