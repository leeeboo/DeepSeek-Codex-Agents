import asyncio
import hashlib
import io
import os
import signal
import unicodedata

from .security import Denied, normal, require, safe_text, within

GIT_ENV = {
    "PATH": "/usr/bin:/bin",
    "HOME": "/var/empty",
    "LANG": "C",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ALLOW_PROTOCOL": "",
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_LITERAL_PATHSPECS": "1",
}


async def git(root, *args, stdin=None):
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/git",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.untrackedCache=false",
        "-c",
        "submodule.recurse=false",
        "-c",
        "core.attributesfile=/dev/null",
        "-c",
        "core.quotePath=false",
        "-C",
        str(root),
        *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=GIT_ENV,
        start_new_session=True,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(stdin), 30)
    finally:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await proc.wait()
    require(proc.returncode == 0, f"git {args[0]} failed")
    return out


async def validate_repo(root):
    require(
        (await git(root, "rev-parse", "--show-toplevel")).decode().strip() == str(root),
        "not a Git root",
    )
    keys = (await git(root, "config", "--name-only", "--list")).decode().lower().splitlines()
    require(
        not any(
            k.startswith(("filter.", "diff.external", "core.sshcommand"))
            or k in ("core.worktree", "core.alternaterefscommand")
            for k in keys
        ),
        "custom Git drivers or worktree settings refused",
    )


def canonical(path):
    return unicodedata.normalize("NFD", path).casefold()


def fingerprint(path):
    """Include ignored, untracked and skip-worktree files that Git diff could omit."""
    digest = hashlib.sha256()
    for folder, dirs, files in os.walk(
        path, followlinks=False, onerror=lambda e: require(False, "unreadable workspace")
    ):
        dirs.sort()
        for child in sorted(dirs + files):
            entry = path / os.path.relpath(os.path.join(folder, child), path)
            require(not entry.is_symlink(), "unexpected link in workspace")
            st = entry.lstat()
            digest.update(
                os.fsencode(entry.relative_to(path)) + b"\0" + str(st.st_mode).encode() + b"\0"
            )
            if child in files:
                require(
                    entry.is_file() and st.st_nlink == 1 and st.st_size <= 1048576,
                    "unsafe entry in workspace",
                )
                digest.update(hashlib.sha256(entry.read_bytes()).digest())
    return digest.hexdigest()


class Workspace:
    def __init__(self, root, job_id, project, task, cfg):
        self.root = root
        self.job_id = job_id
        self.project = project
        self.task = task
        self.cfg = cfg
        self.repo = project.path
        self.files = {}
        self.inputs = {}
        self.base = None
        self.branch = None
        self.path = None

    async def prepare(self, *, allow_empty=False):
        await validate_repo(self.repo)
        if not self.task.use_head and not self.task.snapshot_id:
            require(
                not await git(
                    self.repo,
                    "status",
                    "--porcelain=v1",
                    "-z",
                    "--untracked-files=normal",
                    "--ignore-submodules=none",
                ),
                "dirty repository: explicitly authorize use_head to ignore local changes",
            )
        self.base = (
            (await git(self.repo, "rev-parse", "--verify", "HEAD^{commit}")).decode().strip()
        )
        if self.project.apple and self.project.apple.cached_packages:
            from .apple_resources import package_tree

            for package, tree in self.project.apple.cached_packages.items():
                if any(
                    within(package, [path]) or within(path, [package])
                    for path in self.task.allowed_paths
                ):
                    require(
                        await package_tree(self.repo, self.base, package) == tree,
                        "offline package tree changed",
                    )
        entries = await git(self.repo, "ls-tree", "-rlz", self.base, "--", *self.task.allowed_paths)
        for row in entries.split(b"\0"):
            if not row:
                continue
            meta, name = row.split(b"\t", 1)
            mode, _kind, oid, size = meta.split()
            try:
                name = normal(name.decode())
            except (Denied, UnicodeError):
                continue
            if (
                within(name, self.task.allowed_paths)
                and not (self.project.apple and name.lower().endswith(".png"))
                and mode in (b"100644", b"100755")
                and int(size) <= self.cfg.max_file_bytes
            ):
                self.files[name] = (oid.decode(), int(size), mode == b"100755")
        if self.task.snapshot_id:
            from .preflight import load_snapshot

            load_snapshot(self)
        require(len(self.files) <= 5000, "scope too large: narrow allowed_paths")
        require(
            self.files or self.task.mode == "write" or allow_empty,
            "no readable tracked files in scope",
        )

    async def read(self, name):
        normal(name)
        require(name in self.files, "file not in authorized snapshot")
        if name in self.inputs:
            return self.inputs[name]
        if self.files[name][0] is None:
            from .security import checked

            path = checked(self.path, name, self.task.allowed_paths)
            require(path.stat().st_size <= self.cfg.max_file_bytes, "file too large")
            data = path.read_bytes()
        else:
            data = await git(self.repo, "cat-file", "blob", self.files[name][0])
        require(len(data) <= self.cfg.max_file_bytes, "file too large")
        return safe_text(data.decode("utf-8"))

    async def materialize(self):
        """Skip all non-authorized entries. Do not run checkout filters or copy .git contents."""
        from .security import private_dir

        require(self.task.mode == "write" and self.project.allow_write, "write permission required")
        require(
            sum(row[1] for row in self.files.values()) <= 16 * 1024**2, "write scope exceeds 16 MiB"
        )
        branch = "deepseek/job-" + self.job_id
        path = private_dir(self.root / "worktrees") / self.job_id
        require(not path.exists() and not path.is_symlink(), "workspace exists")
        await git(self.repo, "worktree", "add", "--no-checkout", "-b", branch, str(path), self.base)
        self.path, self.branch = path, branch
        await git(path, "read-tree", self.base)
        tracked = (await git(path, "ls-files", "-z")).split(b"\0")[:-1]
        self.tracked = {canonical(os.fsdecode(n)) for n in tracked}
        self.changed = set()
        await self.export(path)
        skipped = b"".join(n + b"\0" for n in tracked if os.fsdecode(n) not in self.files)
        if skipped:
            await git(path, "update-index", "--skip-worktree", "-z", "--stdin", stdin=skipped)
        self.ready = True

    async def export(self, path):
        """Export only registered, text-safe blobs into a fresh directory."""
        from .security import atomic, checked

        require(
            sum(record[1] for record in self.files.values()) <= 16 * 1024**2, "scope exceeds 16 MiB"
        )
        # Read only authorized blobs in one Git process. Avoid smudge/checkout drivers.
        batch = b"".join((oid + "\n").encode() for oid, _, _ in self.files.values())
        stream = io.BytesIO(await git(self.repo, "cat-file", "--batch", stdin=batch))
        for index, name in enumerate(list(self.files)):
            if index % 32 == 0:
                await asyncio.sleep(0)
            oid, size, _ = self.files[name]
            require(stream.readline() == f"{oid} blob {size}\n".encode(), "invalid Git blob header")
            raw = stream.read(size)
            require(stream.read(1) == b"\n", "invalid blob framing")
            try:
                content = safe_text(raw.decode("utf-8"))
            except (Denied, UnicodeError):
                del self.files[name]
                continue
            dest = checked(path, name, self.task.allowed_paths)
            require(not dest.exists(), "ambiguous file names")
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic(dest, content.encode(), 0o700 if self.files[name][2] else 0o600)

    async def patch(self, name, old, new):
        from .security import atomic, checked

        require(
            self.task.mode == "write"
            and self.project.allow_write
            and getattr(self, "ready", False),
            "read-only",
        )
        dest = checked(self.path, name, self.task.write_paths or self.task.allowed_paths)
        require(name not in self.inputs, "reviewed input is read-only")
        if self.project.validator in ("xcuitest", "supervised-ui"):
            require(
                name in self.files and name in self.task.write_paths, "existing Swift files only"
            )
        if self.project.apple or self.project.validator in ("xcuitest", "supervised-ui"):
            require(
                name.endswith(".swift")
                and dest.name.casefold() != "package.swift"
                and not dest.name.casefold().startswith("package@")
                and not any(
                    p.casefold().endswith((".xcodeproj", ".xcworkspace")) for p in dest.parts
                ),
                "Apple edits are limited to Swift sources outside build metadata",
            )
        safe_text(new)
        require(old != new, "empty edit")
        require(len(self.changed) < 50 or name in self.changed, "file change limit")
        if name in self.files:
            before = await self.read(name)
            require(dest.read_bytes() == before.encode(), "concurrent workspace edit")
            require(old and before.count(old) == 1, "old_text must match exactly once")
            after = before.replace(old, new, 1)
        else:
            folded = canonical(name)
            require(
                not old
                and not dest.exists()
                and folded not in self.tracked
                and not any(
                    folded.startswith(n + "/") or n.startswith(folded + "/") for n in self.tracked
                ),
                "cannot create file here",
            )
            after = new
        safe_text(after)
        data = after.encode()
        require(len(data) <= self.cfg.max_file_bytes, "file too large")
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        x = self.files.get(name, (None, 0, False))[2]
        atomic(dest, data, 0o700 if x else 0o600)
        self.files[name] = (None, len(data), x)
        self.changed.add(name)
        return "applied"

    async def collect(self):

        from .security import atomic, private_dir

        if not self.path or not getattr(self, "ready", False):
            return {}
        for name in sorted(self.changed):
            if canonical(name) not in self.tracked:
                await git(self.path, "add", "-N", "-f", "--", name)
        diff, files = await changes(self.path, self.base)
        require(set(files) <= self.changed, "unexpected changes; workspace retained")
        result = {
            "workspace_fingerprint": await asyncio.to_thread(fingerprint, self.path),
            "workspace": str(self.path),
            "branch": self.branch,
            "base_commit": self.base,
            "changed_files": files,
        }
        if diff:
            target = private_dir(self.root / "results") / (self.job_id + ".patch")
            atomic(target, diff)
            result.update(diff_ref=str(target), diff_sha256=hashlib.sha256(diff).hexdigest())
        return result


async def changes(path, base):
    args = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames")
    names = (await git(path, *args, "--name-only", "-z", base, "--")).decode().split("\0")[:-1]
    return await git(path, *args, "--binary", base, "--"), names


async def verify_workspace(root, project, result):
    """Reject unrecognized paths, unknown files and edits not backed up in the saved patch."""

    from .security import private_bytes

    j = result["job_id"]
    path = root / "worktrees" / j
    branch = "deepseek/job-" + j
    require(
        result.get("workspace") == str(path) and result.get("branch") == branch,
        "unverified workspace",
    )
    require(
        path.is_dir()
        and not path.is_symlink()
        and path.resolve() == path
        and (path / ".git").is_file()
        and not (path / ".git").is_symlink(),
        "untrusted workspace",
    )
    await validate_repo(project.path)
    base = result["base_commit"]
    ref = "refs/heads/" + branch
    require((await git(path, "symbolic-ref", "HEAD")).decode().strip() == ref, "unexpected branch")
    require((await git(path, "rev-parse", "HEAD")).decode().strip() == base, "branch advanced")
    records = await git(project.path, "worktree", "list", "--porcelain", "-z")
    require(
        b"worktree "
        + os.fsencode(path)
        + b"\0HEAD "
        + base.encode()
        + b"\0branch "
        + ref.encode()
        + b"\0"
        in records,
        "worktree identity mismatch",
    )
    require(not await git(path, "ls-files", "--others", "-z"), "unsaved untracked or ignored files")
    require(not await git(path, "diff", "--cached", "--name-only", base), "unsaved index")
    diff, names = await changes(path, base)
    require(names == result["changed_files"], "workspace has changed")
    if diff or result.get("diff_ref"):
        digest = hashlib.sha256(diff).hexdigest()
        target = root / "results" / (j + ".patch")
        require(
            result.get("diff_ref") == str(target)
            and private_bytes(target) == diff
            and result["diff_sha256"] == digest,
            "unsaved workspace changes",
        )

    if result.get("workspace_fingerprint"):
        require(
            await asyncio.to_thread(fingerprint, path) == result["workspace_fingerprint"],
            "workspace files changed",
        )
    else:
        # Old job records have no manifest. Never force removal of a dirty legacy worktree.
        require(not diff, "missing snapshot for automatic cleanup")
    return path, ref, base, diff


async def cleanup(root, project, result, acknowledge):
    path, ref, base, diff = await verify_workspace(root, project, result)
    if diff:
        require(
            acknowledge == hashlib.sha256(diff).hexdigest(),
            "review patch and acknowledge its SHA-256 before cleanup",
        )
    await git(project.path, "worktree", "remove", *(["--force"] if diff else []), str(path))
    await git(project.path, "update-ref", "-d", ref, base)
