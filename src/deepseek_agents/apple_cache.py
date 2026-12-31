"""A build slot is process-wide. Reusable build data belongs to exactly one task."""

import asyncio
import fcntl
import hashlib
import os
import shutil
import stat
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from .apple_process import check_space, prepare
from .security import private_dir, require


@asynccontextmanager
async def build_slot(ws):
    locks = private_dir(ws.root / "build-slots")
    start = time.monotonic()
    while True:
        for n in range(ws.cfg.apple_concurrency):
            fd = os.open(locks / str(n), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                st = os.fstat(fd)
                require(
                    stat.S_ISREG(st.st_mode)
                    and st.st_nlink == 1
                    and st.st_uid == os.getuid()
                    and not st.st_mode & 0o077,
                    "invalid build slot",
                )
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                yield round(time.monotonic() - start, 3)
                return
            finally:
                os.close(fd)
        await asyncio.sleep(0.1)


class BuildCache:
    """Only opaque compiler directories survive. Never copy a previous HOME, test
    control set, or source tree. Parent code never writes inside compiler output.
    Fresh files with unchanged contents keep their timestamps for the build graph.
    """

    def __init__(self):
        self.scratch = None
        self.stamps = {}

    def close(self):
        if self.scratch:
            self.scratch.cleanup()
            self.scratch = None
        self.stamps.clear()

    @contextmanager
    def directory(self):
        if not self.scratch:
            self.scratch = tempfile.TemporaryDirectory(prefix="ds-apple-", dir="/private/tmp")
        base = Path(self.scratch.name)
        root = base / "job"
        prior = base / "previous"
        warm = root.exists()
        require(not root.is_symlink(), "untrusted build cache")
        if warm:
            require(root.is_dir() and not root.is_symlink(), "untrusted build cache")
            root.rename(prior)
        prepare(root)
        if warm:
            check_space(prior)
            for name in ("dd", "build", "cache"):
                item = prior / name
                require(not item.is_symlink(), "linked build cache")
                if item.exists():
                    require(item.is_dir(), "invalid build cache")
                    item.replace(root / name)
            shutil.rmtree(prior)
        yield root, warm

    def timestamps(self, source):
        # This tree was just populated from the verified snapshot and has not
        # been exposed to the compiler yet. Never read the old source tree here.
        updated = {}
        for path in source.rglob("*"):
            if path.is_file():
                key = path.relative_to(source)
                digest = hashlib.sha256(path.read_bytes()).digest()
                old = self.stamps.get(key)
                if old and old[0] == digest:
                    os.utime(path, ns=(old[1], old[1]))
                updated[key] = (digest, path.stat().st_mtime_ns)
        self.stamps = updated
