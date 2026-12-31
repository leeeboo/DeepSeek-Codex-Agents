"""Additional local restrictions. Nothing here grants project access or delegates work."""

import asyncio
import json
import subprocess

from .config import Project
from .security import Denied, atomic, explicit, private_bytes, require

MODES = ("standard", "strict", "read-only")


def read(root):
    path = root / "delegation-policy.json"
    try:
        raw = private_bytes(path)
    except FileNotFoundError:
        return "standard"
    mode = json.loads(raw)["mode"]
    require(mode in MODES, "invalid local policy")
    return mode


def save(root, mode):
    require(mode in MODES, "unknown policy")
    atomic(root / "delegation-policy.json", json.dumps({"mode": mode}).encode())


def check_read_only(root, tasks):
    mode = read(root)
    if mode == "read-only":
        require(
            all(t.mode == "read" and not t.run_tests and not t.run_build for t in tasks),
            "read-only policy blocks edits, builds and tests",
        )
    return mode


DIALOG = """
on run argv
 set response to display dialog (item 1 of argv) with title "DS · 本机确认 / Local approval" buttons {"拒绝 / Deny", "仅本次 / Allow once"} default button 1 cancel button 1 with icon caution giving up after 40
 if gave up of response then return "timeout"
 if button returned of response is "仅本次 / Allow once" then return "once"
end run
"""


def prompt(text):
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", DIALOG, "--", text],
            capture_output=True,
            check=False,
            text=True,
            timeout=45,
            env={"PATH": "/usr/bin:/bin"},
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Denied("local confirmation unavailable") from None
    return result.returncode == 0 and result.stdout.strip() == "once"


def binding(root, tasks):
    return [
        (t.model_dump_json(), Project.load(root, t.project_id).grant_id(root, t.project_id))
        for t in tasks
    ]


async def approve(root, cfg, tasks, quote, total=None, *, resume=False):
    explicit(quote)
    require(1 <= len(tasks) <= 12, "invalid batch")
    if check_read_only(root, tasks) != "strict":
        return None
    from .workflow import model_consent

    token = binding(root, tasks)
    cap = total or sum(t.budget or cfg.job_cny for t in tasks)
    lines = [
        ("恢复 / Resume" if resume else "新任务 / New jobs")
        + f" · {cfg.profile.name} ({cfg.profile.base}) × {len(tasks)} · ≤ ¥{cap:g} (估算 / estimate)",
        "代码和诊断可能外发 / Code and diagnostics may be shared",
    ]
    for t in tasks:
        p = Project.load(root, t.project_id)
        t.authorize(p, cfg)
        model = t.model or cfg.default_model
        model_consent(model, cfg, quote, t.mode)
        write = ", ".join(t.write_paths or t.allowed_paths) if t.mode == "write" else "—"
        flags = (" build" if t.run_build else "") + (" test" if t.run_tests else "")
        lines.extend(
            [
                f"{t.project_id} · {model} · {t.mode}{flags} · ¥{t.budget or cfg.job_cny:g}",
                "外发 / Share: " + ", ".join(t.allowed_paths),
                "写入 / Write: " + write,
            ]
        )
    text = "\n".join(lines)
    require(
        len(text) <= 1700 and all(c == "\n" or c.isprintable() for c in text),
        "approval too long or unsafe, split jobs",
    )
    require(await asyncio.to_thread(prompt, text), "local approval required")
    return token


def enforce(root, tasks, approval):
    if check_read_only(root, tasks) == "strict":
        require(
            approval is not None and approval == binding(root, tasks), "local approval required"
        )
