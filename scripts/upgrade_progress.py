"""Local, bounded status shared with the upgrade window. Never publish raw command output."""

import json
import os
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

_current = None
PLAN = [
    ("preflight", "检查安装与任务状态", "all"),
    ("python", "MCP 代码检查与离线测试", "mcp"),
    ("swift", "监控 Swift 测试", "monitor"),
    ("build", "构建监控并验签", "monitor"),
    ("prepare", "备份 MCP 与准备新环境", "mcp"),
    ("install", "切换 MCP 服务", "mcp"),
    ("doctor", "验证 MCP 与 Codex 注册", "mcp"),
    ("backup", "备份监控应用", "monitor"),
    ("swap", "替换监控应用", "monitor"),
    ("window", "验证菜单栏与登录项", "monitor"),
]


class Journal:
    def __init__(self, data, component):
        self.file = data / "upgrade-status.json"
        self.value = {
            "id": uuid.uuid4().hex,
            "component": component,
            "started": time.time(),
            "state": "running",
            "steps": [
                dict_from_step(key, title)
                for key, title, scope in PLAN
                if component == "all" or scope in (component, "all")
            ],
            "rollbacks": [],
        }
        self.active = self.value["steps"][0]
        self.active["state"] = "running"
        self.save()

    def save(self):
        self.value["updated"] = time.time()
        with tempfile.NamedTemporaryFile(dir=self.file.parent, delete=False) as f:
            tmp = Path(f.name)
            try:
                f.write(json.dumps(self.value, ensure_ascii=False).encode())
                f.flush()
                os.replace(tmp, self.file)
            finally:
                tmp.unlink(missing_ok=True)

    def publish(self):
        # A status write error must never prevent rollback of an installed component.
        try:
            self.save()
        except OSError:
            print("无法更新升级进度，请检查磁盘和权限", flush=True)

    def fail(self):
        if self.active["state"] == "running":
            self.active["state"] = "failed"


def dict_from_step(key, title):
    return {"key": key, "title": title, "state": "pending", "detail": "", "percent": 0}


@contextmanager
def track(data, component, *, packaged=False):
    global _current
    journal = Journal(data, component)
    if packaged:
        for step in journal.value["steps"]:
            step["title"] = {
                "python": "内置运行时与离线演示",
                "swift": "复制签名应用",
                "build": "校验应用签名与版本",
            }.get(step["key"], step["title"])
    _current = journal
    try:
        yield
    except BaseException:
        journal.fail()
        results = journal.value["rollbacks"]
        journal.value["state"] = (
            "rollback_failed"
            if any(r["state"] != "passed" for r in results)
            else "rolled_back"
            if results
            else "failed"
        )
        raise
    else:
        journal.active["state"] = "passed"
        journal.value["state"] = "passed"
    finally:
        journal.publish()
        _current = None


def phase(key):
    if _current:
        _current.active["state"] = "passed"
        _current.active = next(s for s in _current.value["steps"] if s["key"] == key)
        _current.active["state"] = "running"
        _current.publish()


def detail(message, percent=0):
    if _current:
        _current.active.update(detail=message, percent=max(0, min(100, percent)))
        _current.publish()


def warning(text):
    if _current:
        _current.value["warning"] = text
        _current.publish()


@contextmanager
def restoring(name):
    if not _current:
        yield
        return
    _current.fail()
    record = {"title": name, "state": "running"}
    _current.value["state"] = "rolling_back"
    _current.value["rollbacks"].append(record)
    _current.publish()
    try:
        yield
    except BaseException:
        record["state"] = "failed"
        raise
    else:
        record["state"] = "passed"
    finally:
        _current.publish()
