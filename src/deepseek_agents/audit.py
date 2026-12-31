"""Only provider-reported identities, never inferred from assistant text."""

import json
import re

from .security import Denied, require, safe_text
from .usage import amount, usage


def identifier(value):
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9._:/+@-]{1,160}", value):
        try:
            return safe_text(value)
        except Denied:
            pass
    return None


def settle_response(store, ticket, payload, cfg, model, request_id=None):
    require(isinstance(payload, dict), "invalid provider payload")
    reported = identifier(payload.get("model"))
    alias = cfg.model_aliases.get(reported)
    match = reported == model or (alias == model and reported not in cfg.prices)
    data = payload.get("usage")
    try:
        i, o, h, cost = usage(cfg.prices[model], data)
        valid = (
            i > 0
            and max(i, o) < 2**31
            and type(data.get("total_tokens", 0)) is int
            and type(data.get("prompt_cache_miss_tokens", 0)) is int
            and data.get("prompt_tokens_details", {}).get("cached_tokens", h) == h
            and data.get("total_tokens", i + o) == i + o
            and data.get("prompt_cache_miss_tokens", i - h) == i - h
        )
    except (Denied, KeyError, ValueError, TypeError, AttributeError, OverflowError):
        valid = False
    failure = None if match else "unexpected provider model"
    if not valid:
        failure = "invalid usage"
    with store.tx():
        row = store.db.execute(
            "SELECT evidence,reserved,job FROM receipts JOIN requests USING(n) WHERE n=?", (ticket,)
        ).fetchone()
        receipt = json.loads(row[0])
        require(
            receipt["state"] == "pending"
            and receipt["requested"] == model
            and receipt["rates"] == list(cfg.prices[model]),
            "request already finalized or rate changed",
        )
        if valid and cost > row[1]:
            failure = "usage exceeds reservation"
        evidence = {
            k: v
            for k, v in (data.items() if isinstance(data, dict) else [])
            if k
            in (
                "prompt_tokens",
                "completion_tokens",
                "prompt_cache_hit_tokens",
                "prompt_cache_miss_tokens",
                "total_tokens",
            )
            and type(v) is int
            and 0 <= v < 2**63
        }
        receipt.update(
            reported=reported,
            alias_for=alias,
            request_id=identifier(request_id) or identifier(payload.get("id")),
            usage=evidence,
            state="held" if failure else "verified",
            reason=failure,
        )
        if valid:
            receipt["usage"].update(prompt_tokens=i, completion_tokens=o, prompt_cache_hit_tokens=h)
        store.db.execute("UPDATE receipts SET evidence=? WHERE n=?", (json.dumps(receipt), ticket))
        if not failure:
            store.db.execute(
                "UPDATE requests SET reserved=0,cost=?,prompt=?,output=?,hits=? WHERE n=?",
                (cost, i, o, h, ticket),
            )
    require(not failure, failure)
    store.update(row[2], provider_model=reported)


def audit(store, j):
    job = store.result(j)
    entries = []
    for r in store.db.execute(
        "SELECT * FROM requests LEFT JOIN receipts USING(n) WHERE job=? ORDER BY n", (j,)
    ):
        e = json.loads(r["evidence"]) if r["evidence"] else {"state": "legacy"}
        if e["state"] == "pending" and not r["reserved"]:
            e["state"] = "not_charged"
        if e["state"] == "verified":
            u = e["usage"]
            facts = (u["prompt_tokens"], u["completion_tokens"], u["prompt_cache_hit_tokens"])
            i, o, h = facts
            if (
                e.get("provider_id", "deepseek") != job.get("provider_id", "deepseek")
                or e["requested"] != job["model"]
                or e["requested"] != (e["alias_for"] or e["reported"])
                or facts != (r["prompt"], r["output"], r["hits"])
                or amount(e["rates"], h, i - h, o) != r["cost"]
                or r["reserved"]
            ):
                e["state"] = "inconsistent"
        entries.append(
            dict(e, local_id=r["n"], estimated_cny=r["cost"], reserved_cny=r["reserved"])
        )
    states = {e["state"] for e in entries}
    return {
        "job_id": j,
        "model": job["model"],
        "available_at_dispatch": job.get("model_available"),
        "verified": "verified" in states and states <= {"verified", "not_charged"},
        "states": sorted(states),
        "requests": entries,
        "usage": job["usage"],
    }
