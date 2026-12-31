"""SQLite is shared by all Codex stdio processes; requests reserve cost before I/O."""

import fcntl
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime

from .security import private_dir, require
from .usage import amount

FINAL = ("succeeded", "failed", "cancelled", "interrupted", "skipped")
READY = (*FINAL, "waiting_for_parent", "waiting_for_handoff")
ACTIVE_SQL = "state IN ('queued','running','waiting_for_parent','resuming','cancelling','waiting_for_dependencies','waiting_for_handoff')"


class PendingBudget(Exception):
    """A concurrent reservation, not a settled charge, is blocking this request."""


def today():
    return datetime.now(UTC).date().isoformat()


class Store:
    def __init__(self, root):
        self.root = private_dir(root)
        self.owner = uuid.uuid4().hex
        self.lockdir = private_dir(root / "owners")
        self.lock = (self.lockdir / self.owner).open("xb")
        fcntl.flock(self.lock, fcntl.LOCK_EX)
        self.db = sqlite3.connect(root / "jobs.sqlite3", timeout=4, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,owner TEXT,project TEXT,state TEXT,
            created REAL,updated REAL,data TEXT);
        CREATE TABLE IF NOT EXISTS logs(n INTEGER PRIMARY KEY,job TEXT,ts REAL,event TEXT);
        CREATE TABLE IF NOT EXISTS requests(n INTEGER PRIMARY KEY,job TEXT,day TEXT,
            reserved REAL,cost REAL,prompt INTEGER,output INTEGER,hits INTEGER);
        CREATE TABLE IF NOT EXISTS integration_status(job TEXT,key TEXT,updated REAL,summary TEXT,PRIMARY KEY(job,key));
        CREATE TABLE IF NOT EXISTS receipts(n INTEGER PRIMARY KEY,evidence TEXT);
        CREATE TABLE IF NOT EXISTS messages(n INTEGER PRIMARY KEY,job TEXT,body TEXT,delivered INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS workflows(id TEXT PRIMARY KEY,cap REAL,nodes TEXT);
        CREATE TABLE IF NOT EXISTS workflow_jobs(workflow TEXT,job TEXT PRIMARY KEY);
        CREATE INDEX IF NOT EXISTS workflow_members ON workflow_jobs(workflow);
        CREATE INDEX IF NOT EXISTS requests_job ON requests(job);
        CREATE INDEX IF NOT EXISTS requests_day ON requests(day);
        CREATE INDEX IF NOT EXISTS logs_job ON logs(job,n);
        """)
        self.recover()

    @contextmanager
    def tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def recover(self):
        with self.tx():
            for row in self.db.execute(
                f"SELECT DISTINCT owner FROM jobs WHERE {ACTIVE_SQL} AND owner!=?",
                (self.owner,),
            ).fetchall():
                owner = row[0]
                try:
                    with (self.lockdir / owner).open("rb") as f:
                        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                except FileNotFoundError:
                    pass
                for r in self.db.execute(
                    f"SELECT id,state FROM jobs WHERE owner=? AND {ACTIVE_SQL}",
                    (owner,),
                ).fetchall():
                    state = "cancelled" if r["state"] == "cancelling" else "interrupted"
                    self.update(
                        r[0],
                        state,
                        interrupted_from=r["state"],
                        accepting=False,
                        interrupt_requested=False,
                        errors=["worker process exited; previous requests not replayed"],
                    )
                    self.db.execute("UPDATE messages SET body='' WHERE job=?", (r[0],))
                    self.log(r[0], state)

    def close(self):
        with self.tx():
            for row in self.db.execute(
                f"SELECT id,state FROM jobs WHERE owner=? AND {ACTIVE_SQL}", (self.owner,)
            ).fetchall():
                state = "cancelled" if row["state"] == "cancelling" else "interrupted"
                self.update(
                    row["id"],
                    state,
                    interrupted_from=row["state"],
                    accepting=False,
                    interrupt_requested=False,
                )
                self.db.execute("UPDATE messages SET body='' WHERE job=?", (row["id"],))
                self.log(row["id"], state)
        self.db.close()
        self.lock.close()
        (self.lockdir / self.owner).unlink(missing_ok=True)

    def enqueue(self, task, model, project=None, cfg=None):
        jid = uuid.uuid4().hex
        data = {
            "role": task.role,
            "mode": task.mode,
            "model": model,
            "allowed_paths": task.allowed_paths,
            "write_paths": (task.write_paths or task.allowed_paths) if task.mode == "write" else [],
            "run_tests": task.run_tests,
            "run_build": task.run_build,
            "test_filter": task.test_filter,
            "scheme": task.scheme,
            "clean_checks": [],
            "reports": 0,
            "builds": [],
            "progress": 0,
            "questions_asked": 0,
            "questions_answered": 0,
            "parent_wait_seconds": 0.0,
            "tests": [],
            "errors": [],
            "changed_files": [],
            "diff_ref": None,
            "summary": "",
            "base_commit": None,
            "branch": None,
        }
        now = time.time()
        if cfg:
            from .recovery import policy_hash

            data.update(
                provider_id=cfg.profile.id,
                provider_name=cfg.profile.name,
                resume_version=1,
                use_head=task.use_head,
                snapshot_id=task.snapshot_id,
                resume_count=0,
                job_budget_cny=task.budget or cfg.job_cny,
                policy_id=policy_hash(cfg),
                remaining_seconds=(project and task.run_tests and project.ui_deadline)
                or cfg.deadline,
                interrupt_requested=False,
                edit_count=0,
            )
        if project:
            data["repository_key"] = project.repository_key
            data["grant_id"] = project.grant_id(self.root, task.project_id)
        self.db.execute(
            "INSERT INTO jobs VALUES(?,?,?,?,?,?,?)",
            (jid, self.owner, task.project_id, "queued", now, now, json.dumps(data)),
        )
        return jid

    def row(self, j):
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (j,)).fetchone()
        require(row, "unknown job")
        return row

    def update(self, j, state=None, **values):
        if not self.db.in_transaction:
            with self.tx():
                return self.update(j, state, **values)
        row = self.row(j)
        data = json.loads(row["data"]) | values
        self.db.execute(
            "UPDATE jobs SET state=COALESCE(?,state),updated=?,data=? WHERE id=?",
            (state, time.time(), json.dumps(data), j),
        )

    def claim(self, j, limit, *, resuming=False):
        with self.tx():
            row = self.row(j)
            if row["owner"] != self.owner or row["state"] != ("resuming" if resuming else "queued"):
                return False
            if (
                self.db.execute(
                    "SELECT COUNT(*) FROM jobs WHERE state IN ('running','cancelling')"
                ).fetchone()[0]
                >= limit
            ):
                return False
            if resuming:
                self.update(j, "running")
                self.log(j, "resumed")
            else:
                self.update(j, "running", started_at=time.time())
            return True

    def log(self, j, event):
        self.db.execute("INSERT INTO logs(job,ts,event) VALUES(?,?,?)", (j, time.time(), event))

    def result(self, j):
        r = self.row(j)
        info = json.loads(r["data"])
        accounting = dict(
            self.db.execute(
                """SELECT count(*) requests,coalesce(sum(prompt),0) input_tokens,
            coalesce(sum(output),0) output_tokens,coalesce(sum(hits),0) cache_hit_tokens,
            coalesce(sum(cost),0) estimated_cny,coalesce(sum(reserved),0) reserved_cny
            FROM requests WHERE job=?""",
                (j,),
            ).fetchone()
        )
        accounting["cache_miss_tokens"] = (
            accounting["input_tokens"] - accounting["cache_hit_tokens"]
        )
        end = info.get("finished_at", r["updated"]) if r["state"] in FINAL else time.time()
        return dict(
            job_id=j,
            project_id=r["project"],
            status=r["state"],
            created_at=r["created"],
            updated_at=r["updated"],
            elapsed_seconds=round(end - r["created"], 3),
            usage=accounting,
            **info,
        )

    def members(self, wid):
        row = self.db.execute("SELECT nodes FROM workflows WHERE id=?", (wid,)).fetchone()
        require(row, "unknown workflow")
        return json.loads(row[0])

    def workflow_usage(self, wid):
        row = self.db.execute("SELECT cap FROM workflows WHERE id=?", (wid,)).fetchone()
        require(row, "unknown workflow")
        totals = self.db.execute(
            """SELECT count(*),coalesce(sum(cost),0),coalesce(sum(reserved),0),
                    coalesce(sum(prompt),0),coalesce(sum(output),0),coalesce(sum(hits),0)
                    FROM requests JOIN workflow_jobs USING(job) WHERE workflow=?""",
            (wid,),
        ).fetchone()
        return {
            "limit_cny": row[0],
            "requests": totals[0],
            "estimated_cny": round(totals[1], 9),
            "reserved_cny": round(totals[2], 9),
            "remaining_cny": max(0, round(row[0] - totals[1] - totals[2], 9)),
            "input_tokens": totals[3],
            "output_tokens": totals[4],
            "cache_hit_tokens": totals[5],
        }

    def reserve(self, j, cfg, model, budget, bound, output):
        rates = cfg.prices[model]
        estimate = max(0.000000001, amount((rates[0], max(rates[:2]), rates[2]), 0, bound, output))
        day = today()
        with self.tx():
            require(self.row(j)["state"] == "running", "not running")
            job = self.result(j)
            if job.get("interrupt_requested"):
                from .recovery import guard

                guard(self, j)
            a = job["usage"]
            if wid := job.get("workflow_id"):
                require(job["model"] == model, "workflow model changed")
                budget = min(budget, job.get("job_budget_cny") or cfg.job_cny, cfg.job_cny)
                require(
                    self.db.execute(
                        "SELECT 1 FROM workflow_jobs WHERE workflow=? AND job=?", (wid, j)
                    ).fetchone(),
                    "missing workflow membership",
                )
                shared = self.workflow_usage(wid)
                if estimate > shared["remaining_cny"]:
                    active = self.db.execute(
                        """SELECT coalesce(sum(reserved),0) FROM requests r
                        JOIN workflow_jobs w ON w.job=r.job JOIN jobs j ON j.id=r.job
                        WHERE w.workflow=? AND r.job!=? AND j.state='running'""",
                        (wid, j),
                    ).fetchone()[0]
                    if active and estimate <= round(shared["remaining_cny"] + active, 9):
                        raise PendingBudget
                    require(False, "shared workflow cost limit")
            require(a["estimated_cny"] + a["reserved_cny"] + estimate <= budget, "job cost limit")
            require(
                a["input_tokens"] + bound <= cfg.input_tokens
                and a["output_tokens"] + output <= cfg.output_tokens,
                "token limit",
            )
            used = self.db.execute(
                "SELECT coalesce(sum(reserved+cost),0) FROM requests WHERE day=?", (day,)
            ).fetchone()[0]
            require(used + estimate <= cfg.day_cny, "daily cost limit")
            ticket = self.db.execute(
                "INSERT INTO requests(job,day,reserved,cost,prompt,output,hits) VALUES(?,?,?,0,0,0,0)",
                (j, day, estimate),
            ).lastrowid

            evidence = {
                "provider_id": cfg.profile.id,
                "provider_name": cfg.profile.name,
                "requested": model,
                "pricing_date": cfg.pricing_date,
                "rates": cfg.prices[model],
                "state": "pending",
            }
            self.db.execute("INSERT INTO receipts VALUES(?,?)", (ticket, json.dumps(evidence)))
            return ticket

    def post(self, j, message):
        with self.tx():
            r = self.row(j)
            require(
                r["state"] != "waiting_for_parent", "use answer_agent with the pending question_id"
            )
            require(
                r["state"] in ("queued", "running")
                and json.loads(r["data"]).get("accepting", True),
                "job no longer accepts messages",
            )
            require(
                self.db.execute("SELECT count(*) FROM messages WHERE job=?", (j,)).fetchone()[0]
                < 25,
                "message limit",
            )
            return self.db.execute(
                "INSERT INTO messages(job,body) VALUES(?,?)", (j, message)
            ).lastrowid

    def inbox(self, j, finishing=False):
        with self.tx():
            rows = self.db.execute(
                "SELECT body FROM messages WHERE job=? AND delivered=0 ORDER BY n", (j,)
            ).fetchall()
            if rows:
                self.db.execute("UPDATE messages SET delivered=1,body='' WHERE job=?", (j,))
                self.log(j, "messages delivered")
            elif finishing:
                self.update(j, accepting=False)
            return [row[0] for row in rows]

    def interrupt(self, j):
        if not self.db.in_transaction:
            with self.tx():
                return self.interrupt(j)
        row = self.row(j)
        info = json.loads(row["data"])
        require(
            info.get("resume_version") == 1 and row["state"] not in (*FINAL, "cancelling"),
            "job cannot be interrupted",
        )
        if not info.get("interrupt_requested"):
            self.update(j, interrupt_requested=True, accepting=False)
            self.log(j, "interrupt requested")
        return "requested"

    def cancel(self, j):
        with self.tx():
            return self.cancel_locked(j)

    def cancel_locked(self, j):
        state = self.row(j)["state"]
        if state == "interrupted" and self.result(j).get("resume_version") == 1:
            self.update(j, "cancelled", accepting=False, interrupt_requested=False)
            self.log(j, "cancelled")
            return "cancelled"
        if state not in FINAL and state != "cancelling":
            state = (
                "cancelled"
                if state in ("queued", "waiting_for_dependencies", "waiting_for_handoff")
                else "cancelling"
            )
            self.update(j, state)
            self.log(j, state)
        return state

    def logs(self, j, cursor, limit):
        self.row(j)
        require(cursor >= 0 and 1 <= limit <= 200, "invalid log range")
        rows = self.db.execute(
            "SELECT n,ts,event FROM logs WHERE job=? AND n>? ORDER BY n LIMIT ?", (j, cursor, limit)
        ).fetchall()
        return {
            "redacted_logs": [dict(r) for r in rows],
            "next_cursor": rows[-1]["n"] if rows else cursor,
        }

    def listing(self, project=None, status=None, limit=50):
        require(1 <= limit <= 100, "invalid limit")
        rows = self.db.execute(
            "SELECT id FROM jobs WHERE (? IS NULL OR project=?) AND (? IS NULL OR state=?) ORDER BY created DESC LIMIT ?",
            (project, project, status, status, limit),
        ).fetchall()
        return [
            {
                k: v
                for k, v in self.result(row[0]).items()
                if k
                in (
                    "job_id",
                    "node_id",
                    "workflow_id",
                    "project_id",
                    "status",
                    "model",
                    "progress",
                    "stage",
                    "reports",
                    "questions_asked",
                    "questions_answered",
                    "role",
                    "usage",
                    "updated_at",
                    "mode",
                )
            }
            for row in rows
        ]
