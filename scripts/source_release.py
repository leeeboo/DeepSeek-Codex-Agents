"""Review the Git index and optionally produce a deterministic, history-free source archive."""

import argparse
import gzip
import hashlib
import io
import plistlib
import posixpath
import re
import subprocess
import tarfile
import tomllib
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    ".gitignore",
    ".python-version",
    "AGENTS.example.md",
    "AGENTS.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "LICENSE",
    "README.md",
    "README.zh-CN.md",
    "SECURITY.md",
    "THIRD_PARTY.md",
    "config.example.toml",
    "pyproject.toml",
    "uv.lock",
}
TREES = {"src", "scripts", "monitor", "tests", "docs", "examples", "skills", ".github"}
SUFFIXES = {
    ".py",
    ".md",
    ".swift",
    ".go",
    ".cpp",
    ".c",
    ".cjs",
    ".js",
    ".css",
    ".html",
    ".toml",
    ".yml",
    ".yaml",
    ".json",
    ".sh",
    ".command",
    ".plist",
    ".xcscheme",
    ".pbxproj",
}
RISK = {
    "token": rb"(?i)\b(?:sk-|gh[opusr]_|github_pat_|xox[baprs]-|AKIA|ASIA)[\w-]{16,}",
    "private key": rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----\s+[a-zA-Z0-9+/=]{16,}",
    "credential": rb"""(?i)(?:DEEPSEEK_API_KEY|api[_-]?key|password|secret|access_token)\s*[:=]\s*["']?[a-z0-9_.+/-]{20,}""",
    "authenticated URL": rb"https?://[^/\s:@]+:[^/\s@]+@",
    "conversation ID": rb"(?i)\b01[0-9a-f]{6}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b",
    "local home": rb"/(?:Users|home)/(?!demo/|example/)[\w.-]+/",
    "personal email": rb"(?i)[a-z0-9._+-]+@(?:gmail|icloud|outlook|hotmail|qq|163)\.com\b",
}


def include(name):
    p = PurePosixPath(name)
    if name in FILES or name == "monitor/.gitignore":
        return True
    if p.parts[0] == "docs" and name.endswith(("acceptance.md", "evidence.json", ".patch")):
        return False  # Retained only in the private development repository.
    if (
        p.parts[0] not in TREES
        or p.suffix not in SUFFIXES
        or any(part.startswith(".") for part in p.parts[1:])
        or any(part in {"dist", "local-history", "backups", "node_modules"} for part in p.parts)
        or str(p) != name
        or ".." in p.parts
        or "\\" in name
        or any(ord(c) < 32 for c in name)
    ):
        raise ValueError(f"unexpected release path: {name!r}")
    return True


def scan(name, data):
    if b"\0" in data:
        raise ValueError(f"binary file: {name}")
    data.decode("utf-8")
    for kind, pattern in RISK.items():
        if re.search(pattern, data):
            raise ValueError(f"review {kind} in {name}")  # Never print matched text.


def indexed():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT)

    entries = {}
    for row in git("ls-files", "--stage", "-z").split(b"\0"):
        if not row:
            continue
        meta, path = row.split(b"\t", 1)
        mode, oid, stage = meta.decode().split()
        name = path.decode()
        if stage != "0" or mode not in ("100644", "100755"):
            raise ValueError(f"non-regular or unmerged entry: {name!r}")
        if include(name):
            data = git("cat-file", "blob", oid)
            scan(name, data)
            entries[name] = (int(mode[-3:], 8), data)
    return entries


def validate(entries):
    if missing := FILES - entries.keys():
        raise ValueError(f"missing {sorted(missing)}")
    for name, (_, data) in entries.items():
        if name.endswith(".md"):
            for url in re.findall(r"\]\(([^)]+)\)", data.decode()):
                if "://" in url or url.startswith("#"):
                    continue
                target = unquote(url.partition("#")[0])
                link = posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
                if link not in entries and not any(p.startswith(link + "/") for p in entries):
                    raise ValueError(f"missing local link in {name}: {link}")
    project = tomllib.loads(entries["pyproject.toml"][1].decode())["project"]
    packages = tomllib.loads(entries["uv.lock"][1].decode())["package"]
    version = project["version"]
    app = plistlib.loads(entries["monitor/Info.plist"][1])
    if (
        not re.fullmatch(r"\d+\.\d+\.\d+", version)
        or app["CFBundleShortVersionString"] != version
        or [p["version"] for p in packages if p["name"] == project["name"]] != [version]
    ):
        raise ValueError("inconsistent release versions")
    return version


def archive(entries, version):
    prefix = f"deepseek-codex-agents-{version}"
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as tar:
        for name, (mode, data) in sorted(entries.items()):
            item = tarfile.TarInfo(f"{prefix}/{name}")
            item.mode, item.size = mode, len(data)
            tar.addfile(item, io.BytesIO(data))
    payload = gzip.compress(output.getvalue(), mtime=0)
    folder = ROOT / "dist" / "releases" / prefix
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{prefix}.tar.gz"
    checksum = f"{hashlib.sha256(payload).hexdigest()}  {dest.name}\n".encode()
    for path, content in [(dest, payload), (folder / "SHA256SUMS", checksum)]:
        if path.exists() and path.read_bytes() != content:
            raise ValueError(f"refusing to replace {path}")
    for path, content in [(dest, payload), (folder / "SHA256SUMS", checksum)]:
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(content)
    print(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", action="store_true", help="Create a local tarball only")
    args = parser.parse_args()
    entries = indexed()
    version = validate(entries)
    print(f"v{version}: {len(entries)} reviewed source paths")
    if args.build:
        archive(entries, version)
