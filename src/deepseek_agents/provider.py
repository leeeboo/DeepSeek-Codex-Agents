"""Destination pinned per job; credentials are used only in HTTP authorization headers."""

import asyncio
import json

import httpx

from .security import Denied, credential, require, safe_text
from .storage import PendingBudget


class Provider:
    def __init__(self, root, store, cfg, transport=None):
        self.root, self.store, self.cfg, self.transport = root, store, cfg, transport

    async def client(self):
        return httpx.AsyncClient(
            base_url=self.cfg.profile.base,
            timeout=self.cfg.http_timeout,
            trust_env=False,
            follow_redirects=False,
            transport=self.transport,
        )

    async def headers(self):
        p = self.cfg.profile
        if p.keyless:
            return {}
        args = (self.root,) if p.official else (self.root, p.account)
        key, _ = await asyncio.to_thread(credential, *args)
        require(key and key.isascii(), "missing shared credential; configure in DS Monitor")
        return {"Authorization": f"Bearer {key}"}

    async def models(self, client, *, retry=True):
        retries = self.cfg.retries if retry else 0
        for attempt in range(retries + 1):
            try:
                async with client.stream("GET", "models", headers=await self.headers()) as response:
                    if response.status_code == 200:
                        raw = bytearray()
                        async for chunk in response.aiter_bytes():
                            require(len(raw) + len(chunk) <= 2_000_000, "model list too large")
                            raw.extend(chunk)
                        import re

                        from .providers import MODEL

                        try:
                            data = json.loads(raw)["data"]
                            ids = [
                                safe_text(i["id"])
                                for i in data
                                if isinstance(i, dict)
                                and isinstance(i.get("id"), str)
                                and re.fullmatch(MODEL, i["id"])
                            ]
                            require(ids, "empty model list")
                            return ids
                        except (ValueError, KeyError, TypeError):
                            raise Denied("invalid model list") from None
            except httpx.TransportError as exc:
                error = "model discovery " + type(exc).__name__
            else:
                error = f"models HTTP {response.status_code}"
                if response.status_code not in (429, 500, 502, 503, 504):
                    raise Denied(error)
            if attempt == retries:
                raise Denied(error)
            await asyncio.sleep(min(8, 0.5 * 2**attempt))

    async def complete(self, client, j, task, model, messages, tools):
        cfg = self.cfg
        output = min(
            cfg.response_tokens, cfg.output_tokens - self.store.result(j)["usage"]["output_tokens"]
        )
        require(output > 0, "output token limit")
        body = {
            "model": model,
            "messages": messages,
            "tools": tools,
            **({"thinking": {"type": "disabled"}} if cfg.profile.official else {}),
            "max_tokens": output,
            "stream": False,
        }
        if not cfg.profile.official and model.startswith(("gpt-5", "o1", "o3", "o4")):
            body["max_completion_tokens"] = body.pop("max_tokens")
        text = json.dumps(body, ensure_ascii=False)
        safe_text(text)
        bound = len(text.encode()) + 512 + 32 * len(messages)
        for attempt in range(cfg.retries + 1):
            while True:
                from .recovery import guard

                guard(self.store, j)
                # No billing reservation if the key was removed while waiting or retrying.
                headers = await self.headers()
                guard(self.store, j)
                try:
                    ticket = self.store.reserve(
                        j, cfg, model, task.budget or cfg.job_cny, bound, output
                    )
                    break
                except PendingBudget:
                    await asyncio.sleep(0.1)
            self.store.log(j, "request started")
            try:
                resp = await client.post("chat/completions", json=body, headers=headers)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                self.store.db.execute("UPDATE requests SET reserved=0 WHERE n=?", (ticket,))
                error = "connection failed"
            except httpx.HTTPError as e:
                raise Denied("network error, billing unknown: " + type(e).__name__) from None
            else:
                if resp.status_code == 200:
                    payload = resp.json()
                    from .audit import settle_response

                    settle_response(
                        self.store, ticket, payload, cfg, model, resp.headers.get("x-request-id")
                    )
                    self.store.log(j, "request completed")
                    return payload["choices"][0]
                error = f"provider HTTP {resp.status_code}"
                if resp.status_code < 500:
                    self.store.db.execute("UPDATE requests SET reserved=0 WHERE n=?", (ticket,))
                # A 5xx is not proof that generation was never charged.
                if resp.status_code != 429:
                    raise Denied(error)
            if attempt == cfg.retries:
                raise Denied(error)
            self.store.log(j, error + " retry")
            await asyncio.sleep(min(8, 0.5 * 2**attempt))
