"""Live question/answer channel owned by one MCP server, never by the worker model."""

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass

from .config import Project
from .security import Denied, require, safe_text
from .tools import schema

QUESTION = schema(
    "ask_parent",
    "Pause this job for a decision from the supervising GPT. Call alone, only when blocked. "
    "No secrets, local paths, file contents or requests for credentials. Answers cannot extend scope.",
    question="One concise decision question with minimal context, up to 1200 characters.",
    suggestion="Your proposed in-scope solution, if any. Up to 500 characters.",
    kind="decision for engineering choices, scope for a potential authorization boundary.",
)
fields = QUESTION["function"]["parameters"]
fields["required"] = ["question"]
fields["properties"]["kind"]["enum"] = ["decision", "scope"]
fields["properties"]["question"].update(minLength=1, maxLength=1200)
fields["properties"]["suggestion"].update(maxLength=500)

REPORT = schema(
    "report_progress",
    "Report a meaningful milestone to GPT. No files, secrets, commands or private context. Does not pause work.",
    stage="Current engineering stage",
    update="One short observation, up to 240 characters",
)
stages = ("analysis", "implementation", "build", "test", "verification")
REPORT["function"]["parameters"]["properties"]["stage"]["enum"] = list(stages)
REPORT["function"]["parameters"]["properties"]["update"].update(minLength=1, maxLength=240)


def short_text(value, limit):
    require(
        isinstance(value, str) and 0 < len(value.strip()) <= limit and len(value) <= limit,
        "empty or oversized parent message",
    )
    require(
        not re.search(
            r"[\x00-\x09\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
            r"|(?:^|[\s'\"(=])(?:~|file:|/(?:private|tmp|var|Users|home|Volumes|etc|Library|Applications)(?:/|\b))",
            value,
            re.IGNORECASE,
        ),
        "unsafe parent message",
    )
    return safe_text(value.strip())


def parse_question(raw):
    try:
        args = json.loads(raw)
    except (TypeError, ValueError):
        raise Denied("invalid ask_parent JSON") from None
    require(
        isinstance(args, dict)
        and "question" in args
        and set(args) <= {"question", "kind", "suggestion"},
        "invalid ask_parent parameters",
    )
    kind = args.get("kind", "decision")
    require(kind in ("decision", "scope"), "invalid question kind")
    prompt = {"question": short_text(args["question"], 1200), "kind": kind}
    if "suggestion" in args and args["suggestion"] != "":
        prompt["suggestion"] = short_text(args["suggestion"], 500)
    return prompt


@dataclass
class Pending:
    question_id: str
    prompt: dict
    ws: object
    expires: float
    reply: asyncio.Future


def review_command(current, answer):
    # Only exact local commands are accepted here. A digest can contain
    # digit sequences that the free-text PII filter must otherwise reject.
    require(type(answer) is str, "invalid review command")
    value = answer
    key = current.prompt["review_sha256"]
    require(re.fullmatch("[0-9a-f]{64}", key), "invalid review digest")
    require(
        value == "deny-ui"
        or (
            getattr(current.ws, "ui_seen", None) == key
            and (
                value == "approve-ui " + key
                or (current.prompt.get("can_revise") and value == "revise-ui " + key)
            )
        ),
        "review exact L2 inputs first",
    )
    return value


class ParentChannel:
    """Only the originating stdio process holds the question body and one-shot future."""

    def __init__(self, store, cfg):
        self.store = store
        self.cfg = cfg
        self.pending: dict[str, Pending] = {}
        self.notes: dict[str, str] = {}

    def report(self, j, raw):
        value = json.loads(raw)
        require(
            isinstance(value, dict)
            and set(value) == {"stage", "update"}
            and value["stage"] in stages,
            "invalid progress report",
        )
        note = short_text(value["update"], 240)
        with self.store.tx():
            row = self.store.row(j)
            require(
                row["owner"] == self.store.owner and row["state"] == "running", "job not running"
            )
            count = json.loads(row["data"])["reports"]
            require(count < 12, "progress report limit")
            self.store.update(j, stage=value["stage"], reports=count + 1)
            self.store.log(j, "progress " + value["stage"])
        # Only the originating live MCP process can read the latest short free-text update.
        self.notes[j] = note
        return "reported"

    def result(self, j):
        result = self.store.result(j)
        result.pop("policy_id", None)
        result.pop("grant_id", None)
        result.pop("repository_key", None)
        if (
            result["status"] == "waiting_for_handoff"
            and self.store.row(j)["owner"] != self.store.owner
        ):
            result["parent_connection_required"] = True
        if j in self.notes:
            result["stage_update"] = self.notes[j]
        if result["status"] == "waiting_for_parent":
            current = self.pending.get(j)
            if current is None:
                result["parent_connection_required"] = True
            else:
                result["pending_question"] = {
                    **current.prompt,
                    "question_id": current.question_id,
                    "expires_at": time.time()
                    + max(0, current.expires - asyncio.get_running_loop().time()),
                }
        return result

    @staticmethod
    def authorized(ws):
        require(
            Project.load(ws.root, ws.task.project_id) == ws.project, "project authorization changed"
        )
        ws.task.authorize(ws.project, ws.cfg)

    def answer(self, j, question_id, answer):
        current = self.pending.get(j)
        require(
            current and current.question_id == question_id and not current.reply.done(),
            "unknown, stale or already answered question on this connection",
        )
        if current.prompt["kind"] == "ui_review":
            value = review_command(current, answer)
        else:
            value = short_text(answer, 2000)
        with self.store.tx():
            row = self.store.row(j)
            require(
                row["owner"] == self.store.owner and row["state"] == "waiting_for_parent",
                "job no longer waiting",
            )
            self.authorized(current.ws)
            require(asyncio.get_running_loop().time() < current.expires, "question expired")
            count = json.loads(row["data"])["questions_answered"]
            self.store.update(j, "resuming", questions_answered=count + 1)
            self.store.log(j, "parent answered")
        current.reply.set_result(value)

    async def ask(self, ws, prompt, deadline):
        j = ws.job_id
        loop = asyncio.get_running_loop()
        self.authorized(ws)
        with self.store.tx():
            row = self.store.row(j)
            require(
                row["owner"] == self.store.owner
                and row["state"] == "running"
                and j not in self.pending,
                "job cannot ask a question",
            )
            info = json.loads(row["data"])
            count = info["questions_asked"]
            require(count < self.cfg.max_parent_questions, "parent question limit reached")
            spent = info["parent_wait_seconds"]
            allowance = self.cfg.parent_timeout - spent
            require(allowance > 0, "parent response timeout")
            start = loop.time()
            remaining = deadline.when() - start
            if remaining <= 0:
                raise TimeoutError
            item = Pending(uuid.uuid4().hex, prompt, ws, start + allowance, loop.create_future())
            self.store.update(j, "waiting_for_parent", questions_asked=count + 1)
            self.store.log(j, "waiting for parent")
        self.pending[j] = item
        # Preserve the original execution budget. All questions share one bounded wait budget.
        deadline.reschedule(None)
        try:
            async with asyncio.timeout_at(item.expires):
                answer = await item.reply
        except TimeoutError:
            raise Denied("parent response timeout") from None
        finally:
            self.pending.pop(j, None)
            elapsed = loop.time() - start
            deadline.reschedule(loop.time() + remaining)
            with self.store.tx():
                self.store.update(j, parent_wait_seconds=round(spent + elapsed, 6))
        # A reply never sidesteps the shared concurrency cap or refreshes the task budget.
        while not self.store.claim(j, self.cfg.concurrency, resuming=True):
            require(self.store.row(j)["state"] == "resuming", "job not resumable")
            await asyncio.sleep(0.15)
            self.store.recover()
        self.authorized(ws)
        return json.dumps({"answer": answer, "permissions_changed": False}, ensure_ascii=False)
