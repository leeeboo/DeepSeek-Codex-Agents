"""A private local console. The web process never instantiates a model client or a scheduler."""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .config import Project, Settings
from .security import home, private_bytes, private_dir, redact, require, within
from .storage import FINAL, Store, today

META = (
    "job_id",
    "project_id",
    "role",
    "model",
    "status",
    "mode",
    "created_at",
    "updated_at",
    "usage",
    "progress",
    "resume_count",
    "interrupt_requested",
    "questions_asked",
    "questions_answered",
    "node_id",
    "workflow_id",
    "stage",
    "cleaned",
    "edit_count",
    "run_tests",
    "run_build",
    "job_budget_cny",
)
CHECK = (
    "run_id",
    "phase",
    "failed_cases",
    "failed_steps",
    "regressions",
    "rolled_back",
    "control_device",
    "isolation_probe",
    "required_controls",
    "controls_verified",
    "source_sha256",
    "platform",
    "scheme",
    "project_id",
    "runner",
    "queue_seconds",
    "build_seconds",
    "test_seconds",
    "elapsed_seconds",
    "scope",
    "action",
    "exit_code",
    "tests_run",
    "build_mode",
    "test_filter",
    "duration_seconds",
    "edits",
)
JOB = r"[0-9a-f]{32}"
STATIC = {
    "/": ("index.html", "text/html"),
    "/panel.css": ("panel.css", "text/css"),
    "/panel.js": ("panel.js", "text/javascript"),
}


def select(row, keys):
    return {k: row[k] for k in keys if k in row}


def item(r):
    return {
        **select(r, META),
        "file_count": len(r["changed_files"]),
        "checkpoint": r.get("resume_version") == 1 and not r.get("cleaned", False),
    }


def snapshot(s, cfg, project_id=None, limit=20, offset=0):
    require(1 <= limit <= 100 and 0 <= offset <= 1000000, "invalid page")
    s.recover()
    day = today()
    with s.tx():
        counts = dict(
            s.db.execute(
                "SELECT state,count(*) FROM jobs WHERE (? IS NULL OR project=?) GROUP BY state",
                (project_id, project_id),
            )
        )
        used, held, requests = s.db.execute(
            "SELECT coalesce(sum(cost),0),coalesce(sum(reserved),0),count(*) FROM requests WHERE day=?",
            (day,),
        ).fetchone()
        jobs = [
            item(s.result(row[0]))
            for row in s.db.execute(
                "SELECT id FROM jobs WHERE (? IS NULL OR project=?) ORDER BY created DESC,id DESC LIMIT ? OFFSET ?",
                (project_id, project_id, limit, offset),
            )
        ]
    return {
        "counts": counts,
        "total": sum(counts.values()),
        "jobs": jobs,
        "offset": offset,
        "daily": {
            "day": day,
            "requests": requests,
            "limit_cny": cfg.day_cny,
            "estimated_cny": round(used, 9),
            "reserved_cny": round(held, 9),
            "remaining_cny": round(max(0, cfg.day_cny - held - used), 9),
        },
    }


def authorized(s, r):
    try:
        p = Project.load(s.root, r["project_id"])
        return p.grant_id(s.root, r["project_id"]) == r["grant_id"]
    except (KeyError, OSError, ValueError):
        return False


def detail(s, j):
    r = s.result(j)
    ok = authorized(s, r)
    result = {
        **item(r),
        **select(
            r,
            (
                "base_commit",
                "remaining_seconds",
                "interrupted_from",
                "last_resumed_at",
                "diff_sha256",
                "elapsed_seconds",
                "depends_on",
            ),
        ),
        "authorized": ok,
    }
    from .audit import audit

    bill = audit(s, j)
    result["billing"] = {
        "available": bill["available_at_dispatch"],
        "verified": bill["verified"],
        "states": bill["states"],
        "receipts": [
            select(
                x,
                (
                    "local_id",
                    "requested",
                    "reported",
                    "state",
                    "pricing_date",
                    "estimated_cny",
                    "reserved_cny",
                ),
            )
            for x in bill["requests"]
        ],
    }
    result["integrations"] = []
    for row in s.db.execute(
        "SELECT key,summary FROM integration_status WHERE job=? ORDER BY updated DESC LIMIT 5", (j,)
    ):
        entry = json.loads(row[1])
        grants = entry["grant_id"]
        if isinstance(grants, str):
            grants = {entry["project_id"]: grants}
        if ok and all(
            authorized(s, {"project_id": pid, "grant_id": grant}) for pid, grant in grants.items()
        ):
            result["integrations"].append({"id": row[0], **select(entry, ("status", "checks"))})
    if r["status"] == "failed":
        labels = {
            "regression rollback blocked": "检测到新回归，无法安全还原，已阻止集成。",
            "repeated failure or repair limit": "重复失败或达到两轮修复上限，已停止。",
            "unexpected provider model": "响应模型无法核实，已保留预估费用，未执行该轮工具。",
            "invalid usage": "用量无法核实，待对账。",
            "usage exceeds reservation": "用量超出预留，待对账。",
            "shared workflow cost limit": "下一次请求的预计费用超过工作流剩余预算。",
            "daily cost limit": "下一次请求的预计费用超过今日剩余预算。",
            "job cost limit": "下一次请求的预计费用超过任务剩余预算。",
            "parent response timeout": "等待 GPT 回复超时。",
            "deadline exceeded": "任务执行超时，现场已保留。",
            "authorization changed": "项目授权已变更，任务已停止。",
            "last test run failed": "最近一次测试未通过。",
            "last build failed": "最近一次编译未通过。",
            "clean verification failed": "全量干净验证未通过。",
        }
        # Display a fixed explanation only. Raw exception and model text stay out.
        result["failure_hint"] = next(
            (labels[x] for x in r.get("errors", []) if isinstance(x, str) and x in labels), None
        )
    if ok:
        result.update(select(r, ("allowed_paths", "write_paths", "changed_files")))
    for name in ("tests", "builds", "clean_checks"):
        result[name] = [select(x, CHECK) for x in r[name]]
    if r.get("workflow_id"):
        wid = r["workflow_id"]
        result.update(
            workflow_budget=s.workflow_usage(wid),
            nodes=[
                {**select(s.result(k), ("job_id", "node_id", "status", "depends_on", "model"))}
                for k in s.members(wid).values()
            ],
        )
    result["events"] = [
        {"ts": row[0], "event": redact(row[1])[:100]}
        for row in s.db.execute(
            "SELECT ts,event FROM logs WHERE job=? ORDER BY n DESC LIMIT 100", (j,)
        )
    ]
    return result


def patch(s, j):
    r = s.result(j)
    require(
        authorized(s, r)
        and r["mode"] == "write"
        and r["changed_files"]
        and all(within(n, r["write_paths"]) for n in r["changed_files"]),
        "not available",
    )
    path = s.root / "results" / (j + ".patch")
    require(
        path.resolve() == path
        and str(path) == r.get("diff_ref")
        and path.lstat().st_size <= 2 * 1024**2,
        "unavailable patch",
    )
    data = private_bytes(path)
    require(hashlib.sha256(data).hexdigest() == r.get("diff_sha256"), "changed patch")
    return {"text": redact(data.decode()), "sha256": r["diff_sha256"]}


def action(s, body):
    require(set(body) == {"job_id", "action", "resume_count", "status"}, "invalid action")
    j = body["job_id"]
    require(isinstance(j, str) and re.fullmatch(JOB, j), "bad ID")
    with s.tx():
        r = s.result(j)
        state = r["status"]
        require(
            r.get("resume_count", 0) == body["resume_count"] and state == body["status"],
            "stale job",
        )
        if body["action"] == "interrupt":
            return {"status": s.interrupt(j)}
        require(
            body["action"] == "cancel" and (state not in FINAL or state == "interrupted"),
            "action denied",
        )
        return {"status": s.cancel_locked(j)}


class Panel(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, root, pairing=False):
        self.root = private_dir(root)
        self.cfg = Settings.load(root)
        self.pairings = {} if pairing else None
        self.nonce = None if pairing else secrets.token_urlsafe(32)
        self.token = None
        self.mutex = threading.Lock()
        self.expires = time.monotonic() + 120
        super().__init__(("127.0.0.1", 0), Handler)
        self.addr = f"127.0.0.1:{self.server_port}"
        self.origin = "http://" + self.addr
        self.timeout = 1

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(4)
        return sock, addr

    def handle_error(self, *args):
        # Never log requests, capabilities, job data or control input.
        pass

    def run(self):
        while self.expires > time.monotonic():
            self.handle_request()

    def authenticated(self, header):
        with self.mutex:
            require(
                self.token
                and self.expires > time.monotonic()
                and secrets.compare_digest(header.encode(), ("Bearer " + self.token).encode()),
                "denied",
            )
            self.expires = time.monotonic() + 1800

    def pair(self):
        # A short public label identifies a tab. The independent full-length
        # secret is returned only to that tab and is useless until local approval.
        with self.mutex:
            require(
                self.pairings is not None
                and len(self.pairings) < 16
                and self.expires > time.monotonic(),
                "not pairing",
            )
            label = secrets.token_hex(6)
            require(label not in self.pairings, "duplicate")
            self.pairings[label] = secrets.token_urlsafe(32)
            return {"label": label, "nonce": self.pairings[label]}

    def approve(self, label):
        with self.mutex:
            if (
                self.pairings is None
                or label not in self.pairings
                or self.expires <= time.monotonic()
            ):
                return False
            self.nonce = self.pairings[label]
            self.pairings = None
            return True

    def exchange(self, nonce):
        with self.mutex:
            if (
                self.pairings is not None
                and nonce in self.pairings.values()
                and self.expires > time.monotonic()
            ):
                return {"pending": True}
            require(
                self.expires > time.monotonic()
                and self.nonce
                and isinstance(nonce, str)
                and secrets.compare_digest(self.nonce.encode(), nonce.encode()),
                "link expired",
            )
            self.nonce = None
            self.token = secrets.token_urlsafe(32)
            self.expires = time.monotonic() + 1800
            return {"token": self.token}


class Handler(BaseHTTPRequestHandler):
    server_version = "DS"
    sys_version = ""

    def log_message(self, *args):
        pass

    def answer(self, value, status=200, mime="application/json"):
        data = (
            value
            if isinstance(value, bytes)
            else json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        )
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def dispatch(self, post=False):
        server = self.server
        try:
            require(
                self.headers.get_all("Host") == [server.addr]
                and self.headers.get("Sec-Fetch-Site", "none") in ("same-origin", "none")
                and self.headers.get_all("Origin", []) in ([server.origin], []),
                "wrong origin",
            )
            asset = "/" if self.path == "/?pair" else self.path
            if not post and asset in STATIC:
                name, mime = STATIC[asset]
                return self.answer(
                    (Path(__file__).with_name("panel") / name).read_bytes(), mime=mime
                )
            if post:
                require(
                    self.headers.get("Origin") == server.origin
                    and self.headers.get_content_type() == "application/json"
                    and not self.headers.get("Transfer-Encoding")
                    and len(self.headers.get_all("Content-Length", [])) == 1,
                    "invalid headers",
                )
                n = int(self.headers["Content-Length"])
                require(0 < n <= 1024, "invalid length")
                body = json.loads(self.rfile.read(n))
                require(type(body) is dict, "invalid input")
                if self.path == "/pair":
                    return self.answer(server.pair())
                if self.path == "/session":
                    return self.answer(server.exchange(body.get("nonce")))
            server.authenticated(self.headers.get("Authorization", ""))
        except (TypeError, ValueError, RecursionError):
            return self.answer({"error": "denied"}, 403)
        try:
            if post and self.path == "/close":
                with server.mutex:
                    server.expires = 0
                    server.token = None
                return self.answer({"closed": True})
            with closing(Store(server.root)) as s:
                if post:
                    require(self.path == "/action", "unknown action")
                    value = action(s, body)
                elif m := re.fullmatch(r"/jobs/([0-9]{1,7})/list", self.path):
                    value = snapshot(s, server.cfg, limit=100, offset=int(m[1]))
                elif m := re.fullmatch(r"/jobs/(" + JOB + r")(/patch)?", self.path):
                    value = (patch if m[2] else detail)(s, m[1])
                else:
                    return self.answer({"error": "not found"}, 404)
            return self.answer(value)
        except (sqlite3.Error, KeyError, ValueError, OSError, TypeError):
            return self.answer({"error": "unavailable"}, 409)

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch(True)


def launch(root, print_link, pair=False):
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(Path.home()),
        "LANG": "en_US.UTF-8",
        "DS_AGENTS_HOME": str(root),
    }
    child = subprocess.Popen(
        [sys.executable, "-I", "-m", "deepseek_agents.dashboard", *(["--pair"] if pair else [])],
        start_new_session=True,
        cwd="/",
        env=env,
        stdin=subprocess.PIPE if pair else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    with child.stdout as stream:
        url = stream.readline().strip()
        if pair:
            import select as io_select

            require(re.fullmatch(r"http://127\.0\.0\.1:\d+/\?pair", url), "dashboard unavailable")
            print(url, flush=True)
            print("输入面板显示的本机配对编号，勿输入其他内容", flush=True)
            with child.stdin as pipe:
                require(io_select.select([sys.stdin], [], [], 120)[0], "pairing expired")
                label = sys.stdin.readline(32).strip()
                require(re.fullmatch("[0-9a-f]{12}", label), "invalid pairing")
                pipe.write(label + "\n")
            require(stream.readline().strip() == "paired", "pairing rejected")
            print("已配对")
            return
    require(
        re.fullmatch(r"http://127\.0\.0\.1:\d+/#[-_a-zA-Z0-9]{43}", url), "dashboard unavailable"
    )
    if print_link:
        print(url)
    else:
        # Pass the single-use URL via stdin, not through argv, process listings or shell history.
        subprocess.run(
            ["/usr/bin/osascript", "-"],
            input=f'open location "{url}"'.encode(),
            check=True,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


if __name__ == "__main__":
    os.umask(0o077)
    pairing = sys.argv[1:] == ["--pair"]
    with Panel(home(), pairing) as server:
        if pairing:

            def approve():
                if server.approve(sys.stdin.readline(32).strip()):
                    print("paired", flush=True)
                else:
                    server.expires = 0
                sys.stdout.close()

            print(server.origin + "/?pair", flush=True)
            threading.Thread(target=approve, daemon=True).start()
        else:
            print(server.origin + "/#" + server.nonce, flush=True)
            sys.stdout.close()
        server.run()
