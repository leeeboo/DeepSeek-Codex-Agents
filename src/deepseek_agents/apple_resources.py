"""Build-only, commit-pinned inputs. Never expose binary blobs through DS file tools."""

import asyncio
import json
import struct
import zlib
from pathlib import Path

from .apple_process import BUILD, DEV, confined
from .security import Denied, checked, normal, require, within
from .worktree import git


def check_png(data):
    require(data.startswith(b"\x89PNG\r\n\x1a\n"), "invalid PNG signature")
    pos = 8
    image = False
    while pos + 12 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + size
        require(
            end + 4 <= len(data)
            and zlib.crc32(data[pos + 4 : end]) == struct.unpack_from(">I", data, end)[0],
            "invalid PNG chunk",
        )
        if pos == 8:
            require(kind == b"IHDR" and size == 13, "missing PNG header")
            width, height = struct.unpack_from(">II", data, pos + 8)
            require(0 < width <= 4096 and 0 < height <= 4096, "PNG dimensions exceed limit")
        elif kind == b"IEND":
            require(image and not size and end + 4 == len(data), "invalid PNG ending")
            return
        else:
            require(
                kind
                in (
                    b"IDAT",
                    b"PLTE",
                    b"tRNS",
                    b"gAMA",
                    b"sRGB",
                    b"cHRM",
                    b"pHYs",
                    b"sBIT",
                    b"bKGD",
                ),
                "unsupported PNG metadata",
            )
            image |= kind == b"IDAT"
        pos = end + 4
    raise Denied("incomplete PNG")


def references(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "filename":
                require(
                    isinstance(item, str)
                    and "/" not in normal(item)
                    and item.lower().endswith(".png"),
                    "non-local or unsupported catalog reference",
                )
                yield item
            else:
                yield from references(item)
    elif isinstance(value, list):
        for item in value:
            yield from references(item)


async def copy_resources(ws, source, profile):
    scopes = profile.asset_catalogs + profile.png_resources
    if not scopes:
        return 0
    require(
        ws.base and all(within(s, ws.task.allowed_paths) for s in scopes),
        "unapproved build resources",
    )
    required = set(profile.png_resources)
    for scope in profile.asset_catalogs:
        require(scope + "/Contents.json" in ws.files, "catalog manifest missing")
        for name in ws.files:
            if within(name, [scope]) and name.endswith("/Contents.json"):
                parent = Path(name).parent
                required.update(
                    str(parent / item) for item in references(json.loads(await ws.read(name)))
                )
    require(len(required) <= 256, "too many PNG files")
    rows = await git(ws.repo, "ls-tree", "-rlz", ws.base, "--", *scopes)
    size_total = 0
    copied = set()
    for row in rows.split(b"\0"):
        if not row:
            continue
        meta, raw = row.split(b"\t", 1)
        mode, kind, oid, size = meta.split()
        name = normal(raw.decode())
        require(mode == b"100644" and kind == b"blob", "linked or executable resource")
        if name.endswith("/Contents.json") and name in ws.files:
            continue
        require(name in required and within(name, scopes), "unlisted or unsupported resource")
        size_total += int(size)
        require(int(size) <= 2**20 and size_total <= 8 * 2**20, "PNG resource budget exceeded")
        dest = checked(source, name, ws.task.allowed_paths)
        require(not dest.exists(), "ambiguous resource path")
        data = await git(ws.repo, "cat-file", "blob", oid.decode())
        require(len(data) == int(size), "invalid resource size")
        check_png(data)
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        dest.write_bytes(data)
        copied.add(name)
        await asyncio.sleep(0)
    require(copied == required, "missing catalog PNG or registered resource")
    return len(copied)


async def validate_catalogs(root, profile, limit):
    for name in profile.asset_catalogs:
        code, text = await confined(
            root,
            BUILD,
            [
                DEV / "usr/bin/actool",
                "--print-contents",
                "--output-format",
                "human-readable-text",
                "--warnings",
                "--errors",
                root / "source" / name,
            ],
            limit,
        )
        require(
            code == 0
            and "com.apple.actool.catalog-contents" in text
            and "com.apple.actool.errors" not in text,
            "asset catalog validation failed",
        )


async def package_tree(repo, base, path):
    # A package cache here is an approved subtree of THIS commit. Never inspect
    # a developer's DerivedData, .build checkout, SwiftPM registry or Git remote.
    normal(path)
    rows = (await git(repo, "ls-tree", "-z", base, "--", path)).split(b"\0")
    require(len(rows) == 2 and not rows[1], "missing package cache")
    head, raw = rows[0].split(b"\t", 1)
    mode, kind, oid = head.split()
    require(
        mode == b"040000" and kind == b"tree" and raw == path.encode(),
        "expected a regular package directory",
    )
    manifest = await git(repo, "ls-tree", "-z", oid.decode(), "--", "Package.swift")
    require(manifest.startswith(b"100644 blob "), "missing offline package manifest")
    return oid.decode()
