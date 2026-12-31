"""Private, local provider registry. No secrets or fallback to a different destination."""

import hashlib
import ipaddress
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .security import Denied, atomic, private_bytes, require, safe_text

OFFICIAL = "https://api.deepseek.com"
MODEL = r"[a-zA-Z0-9][a-zA-Z0-9._:/+@-]{0,159}"


def normalize(value):
    require(
        value.isascii()
        and all(32 < ord(c) < 127 for c in value)
        and not any(c in value for c in "@?#%\\")
        and not value.endswith(":"),
        "invalid API address",
    )
    u = urlsplit(value)
    host = u.hostname
    require(
        host and u.scheme in ("https", "http") and not u.netloc.endswith(":"),
        "expected an HTTP(S) API base",
    )
    if host == "localhost":
        host = "127.0.0.1"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        require(
            len(host) <= 253
            and "." in host
            and not host.rsplit(".", 1)[1].isdigit()
            and all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                for part in host.split(".")
            ),
            "invalid API host",
        )
        local = False
    else:
        local = address.is_loopback
        require(local or address.is_global and not address.is_multicast, "invalid IP address")
        host = f"[{address}]" if address.version == 6 else str(address)
    require(u.scheme == "https" or local, "HTTP requires loopback")
    require(u.port != 0 and len(value) <= 512, "invalid address")
    port = f":{u.port}" if u.port and u.port != (443 if u.scheme == "https" else 80) else ""
    path = u.path.removesuffix("/")
    require(
        re.fullmatch(r"(?:/[a-zA-Z0-9_~-][a-zA-Z0-9._~-]*)*", path)
        and not path.lower().endswith(("/models", "/chat/completions")),
        "enter API base only",
    )
    return safe_text(f"{u.scheme}://{host}{port}{path}"), local


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str = Field(pattern=r"^(deepseek|[0-9a-f]{32})$")
    name: str = Field(min_length=1, max_length=48)
    base: str
    keyless: bool = False
    manual: bool = False
    model: str = ""
    prices: dict[str, tuple[float, float, float]] = Field(default_factory=dict, max_length=256)
    aliases: dict[str, str] = Field(default_factory=dict, max_length=256)
    grants: dict[str, str] = Field(default_factory=dict)
    date: str = ""

    @model_validator(mode="after")
    def validate_profile(self):
        self.base, local = normalize(self.base)
        require(self.name.strip() == self.name and self.name.isprintable(), "invalid provider name")
        safe_text(self.name)
        require(not self.keyless or local, "only local models may omit credentials")
        if self.id == "deepseek":
            require(
                self.base == OFFICIAL
                and not self.keyless
                and not self.manual
                and not self.grants
                and self.model
                and self.name == "DeepSeek",
                "official profile is pinned",
            )
        else:
            require(self.name.casefold() != "deepseek", "reserved name")
        require(
            self.model in self.prices if self.prices else not self.model, "invalid default model"
        )
        require(
            all(
                re.fullmatch(MODEL, safe_text(k)) and k not in self.prices and v in self.prices
                for k, v in self.aliases.items()
            ),
            "invalid provider model aliases",
        )
        for name, rates in self.prices.items():
            require(
                re.fullmatch(MODEL, safe_text(name))
                and all(0 <= x <= 1e9 for x in rates)
                and (local or max(rates) > 0),
                "invalid model or rates",
            )
        require(
            all(
                re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", k) and re.fullmatch("[a-f0-9]{64}", v)
                for k, v in self.grants.items()
            ),
            "invalid provider grants",
        )
        return self

    @property
    def official(self):
        return self.id == "deepseek"

    @property
    def account(self):
        if self.official:
            return "api"
        return hashlib.sha256(f"{self.id}\n{self.base}".encode()).hexdigest()

    def allowed(self, root, pid, project):
        return self.official or self.grants.get(pid) == project.grant_id(root, pid)


class Registry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active: str = "deepseek"
    profiles: list[Profile] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def valid(self):
        ids = {p.id: p for p in self.profiles}
        require(
            "deepseek" in ids
            and self.active in ids
            and ids[self.active].model
            and len(ids) == len(self.profiles) == len({p.name.casefold() for p in self.profiles}),
            "invalid provider selection",
        )
        return self

    @property
    def selected(self):
        return next(p for p in self.profiles if p.id == self.active)


def read(root, cfg):
    try:
        raw = private_bytes(root / "providers.json")
    except FileNotFoundError:
        return Registry(
            profiles=[
                Profile(
                    id="deepseek",
                    name="DeepSeek",
                    base=OFFICIAL,
                    model=cfg.default_model,
                    prices=cfg.prices,
                    date=cfg.pricing_date,
                    aliases=cfg.model_aliases,
                )
            ]
        ), ""
    require(len(raw) <= 1_000_000, "provider configuration too large")
    try:
        return Registry.model_validate_json(raw), hashlib.sha256(raw).hexdigest()
    except ValueError:
        raise Denied("invalid provider configuration") from None


def configure(root, req):
    """Called from Control Center only, never exposed as an MCP tool."""
    from .config import Project, Settings
    from .storage import ACTIVE_SQL

    cfg = Settings.base(root)
    reg, revision = read(root, cfg)
    available = {}
    for file in sorted((root / "projects").glob("*.json")):
        try:
            project = Project.load(root, file.stem)
            available[file.stem] = project.grant_id(root, file.stem)
        except (ValueError, OSError):
            continue
    if req["action"] == "providers":
        return {"registry": reg.model_dump(), "revision": revision, "available": available}
    require(revision == req["revision"], "reload providers")
    profiles = {p.id: p for p in reg.profiles}
    action = req["action"]
    pid = req["id"]
    if action == "save_provider":
        profile = Profile.model_validate(req["profile"])
        require(pid == profile.id, "invalid provider")
        old = profiles.get(pid)
        require(not old or old.base == profile.base, "create a new destination")
        require(
            all(available.get(k) == v for k, v in profile.grants.items()), "registration changed"
        )
        if profile.grants and (not old or profile.grants != old.grants):
            require(req.get("confirm") is True, "confirm project sharing")
        profile.date = (
            old.date if old and old.prices == profile.prices else str(datetime.now(UTC).date())
        )
        profiles[pid] = profile
    elif action == "activate_provider":
        require(pid in profiles and req.get("confirm") is True, "explicit switch required")
        reg.active = pid
    elif action == "delete_provider":
        require(pid in profiles and pid not in ("deepseek", reg.active), "cannot remove provider")
        del profiles[pid]
    else:
        raise Denied("unknown provider operation")
    result = Registry(active=reg.active, profiles=list(profiles.values()))
    raw = result.model_dump_json().encode()
    require(len(raw) <= 1_000_000, "provider configuration too large")
    # Serialize with claims made by any running stdio server.
    dbpath = root / "jobs.sqlite3"
    require(dbpath.is_file() and not dbpath.is_symlink(), "install MCP first")
    with closing(sqlite3.connect(dbpath.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        require(
            not db.execute(f"SELECT 1 FROM jobs WHERE {ACTIVE_SQL} LIMIT 1").fetchone(),
            "active tasks",
        )
        require(read(root, cfg)[1] == revision, "reload providers")
        atomic(root / "providers.json", raw)
    return configure(root, {"action": "providers"})
