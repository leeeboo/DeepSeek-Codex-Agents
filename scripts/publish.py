"""Maintainer release. The private Git repository is never a push source."""

import argparse
import fcntl
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_release as source
import upgrade
from release_verify import (
    IMAGE,
    REPO,
    assess,
    checksum,
    digest,
    dist,
    inspect_bundle,
    monitor,
    mounted,
    verify_online,
)
from upgrade import check

ROOT = source.ROOT
OUTPUT = ROOT / "dist/releases"
URL = f"https://github.com/{REPO}.git"
OWNER = REPO.split("/")[0]
MAIL = f"877939+{OWNER}@users.noreply.github.com"
GIT = [
    "git",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "credential.helper=",
    "-c",
    "credential.helper=!gh auth git-credential",
]


def capture(*args, cwd=ROOT):
    return subprocess.check_output(args, cwd=cwd, text=True, timeout=180).strip()


def git(repo, *args):
    return capture(*GIT, *args, cwd=repo)


def run(repo, *args, env=None):
    subprocess.run(args, cwd=repo, check=True, env=env)


def api(path):
    return json.loads(capture("gh", "api", "--hostname", "github.com", f"repos/{REPO}/{path}"))


def number(tag):
    check(
        re.fullmatch(r"v(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}", tag),
        "版本须为 vX.Y.Z",
    )
    return dist.version(tag[1:])


def version_info(entries):
    tag = "v" + source.validate(entries)
    number(tag)
    info = plistlib.loads(entries["monitor/Info.plist"][1])
    build = int(info["CFBundleVersion"])
    check(build > 0 and b"LicenseRef-MITNC-1.1" in entries["LICENSE"][1], "核对许可与构建号")
    sections = re.split(r"(?m)^## ", entries["CHANGELOG.md"][1].decode())
    check(len(sections) > 1 and sections[1].strip(), "变更日志缺少版本段落")
    notes = sections[1]
    check(notes.split()[0] == tag[1:] and notes.partition("\n")[2].strip(), "请更新变更日志")
    return tag, build, notes.strip()


def tree(entries):
    def blob(data):
        return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()

    return {name: (f"100{mode:o}", blob(data)) for name, (mode, data) in entries.items()}


def git_tree(repo, ref):
    result = {}
    for row in git(repo, "ls-tree", "-rz", ref).split("\0"):
        if row:
            meta, name = row.split("\t", 1)
            mode, kind, oid = meta.split()
            check(kind == "blob", "拒绝子模块")
            result[name] = mode, oid
    return result


def stage(repo, entries):
    # No checkout of remote content. No copy, worktree or alternate from private Git.
    git(repo, "read-tree", "--empty")
    for name, (mode, data) in entries.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
        path.chmod(mode)
    git(repo, "add", "-f", "--", *entries)
    check(git_tree(repo, git(repo, "write-tree")) == tree(entries), "暂存文件与公开快照不一致")
    git(repo, "diff", "--cached", "--check")
    git(
        repo,
        "-c",
        f"user.name={OWNER}",
        "-c",
        f"user.email={MAIL}",
        "commit",
        "-m",
        f"发布 {version_info(entries)[0]}，同步审核后的源码快照",
    )
    return git(repo, "rev-parse", "HEAD")


def preflight(repo, tag, build):
    metadata = json.loads(capture("gh", "api", "--hostname", "github.com", f"repos/{REPO}"))
    check(
        metadata["id"] == 1518993119
        and metadata["full_name"] == REPO
        and metadata["visibility"] == "public"
        and metadata["default_branch"] == "main"
        and metadata["permissions"]["push"]
        and not metadata["archived"],
        "目标仓库不符",
    )
    check(capture("gh", "api", "user", "--jq", ".login") == OWNER, "发布账号不符")
    check(api("private-vulnerability-reporting")["enabled"], "私密漏洞报告未启用")
    latest = api("releases/latest")
    old = latest["tag_name"]
    check(number(tag) > number(old), "必须高于当前正式版本")
    check_assets(latest, old, OUTPUT / f"{old}-public", False)
    check(not git(repo, "ls-remote", URL, f"refs/tags/{tag}"), "远端标签已存在")
    releases = capture(
        "gh", "api", "--paginate", f"repos/{REPO}/releases?per_page=100", "--jq", ".[].tag_name"
    )
    check(tag not in releases.splitlines(), "已有同名 Release 或草稿")
    git(repo, "fetch", "--no-tags", URL, "refs/heads/main")
    base = git(repo, "rev-parse", "FETCH_HEAD")
    check(base == api(f"git/ref/tags/{old}")["object"]["sha"], "main 含未核对的公开变更")
    archive = OUTPUT / f"{old}-public/source/deepseek-codex-agents-{old[1:]}.tar.gz"
    with tarfile.open(archive) as tar:
        prior = {
            m.name.split("/", 1)[1]: (m.mode, tar.extractfile(m).read()) for m in tar if m.isfile()
        }
    check(tree(prior) == git_tree(repo, base), "上次公开归档与远端不一致")
    prior_tag, prior_build, _ = version_info(prior)
    check(prior_tag == old and prior_build < build, "监控构建号必须递增")
    git(repo, "update-ref", "refs/heads/main", base)
    return old, base


def test_candidate(repo):
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(
            os.environ,
            CODEX_HOME=tmp + "/codex",
            DS_AGENTS_HOME=tmp + "/data",
            UV_MANAGED_PYTHON="1",
        )
        for key in ("GH_TOKEN", "GITHUB_TOKEN", "DS_SIGN_IDENTITY", "DS_NOTARY_PROFILE"):
            env.pop(key, None)
        for cmd in [
            ["uv", "lock", "--check"],
            ["uv", "sync", "--frozen", "--python", "3.12"],
            ["uv", "run", "--frozen", "python", "scripts/source_release.py", "--build"],
            ["uv", "run", "--frozen", "ruff", "check", "src", "scripts", "tests"],
            ["uv", "run", "--frozen", "python", "scripts/verify_install.py"],
            ["swift", "test", "--package-path", "monitor", "-j", "2"],
            [
                "uv",
                "run",
                "--frozen",
                "pytest",
                "-q",
                "-m",
                "not live and not docker and not apple",
            ],
        ]:
            print("检查", *cmd, flush=True)
            run(repo, *cmd, env=env)
    check(not git(repo, "status", "--porcelain"), "测试改变了公开快照")


def wait_ci(ref, sha, record):
    for _ in range(180):
        runs = api(f"actions/workflows/checks.yml/runs?event=push&head_sha={sha}&per_page=100")
        job = next(
            (
                j
                for j in runs["workflow_runs"]
                if j["head_branch"] == ref and j["head_sha"] == sha and j["event"] == "push"
            ),
            None,
        )
        if job and job["status"] == "completed":
            record(f"CI {ref}", job["html_url"] + " " + str(job["conclusion"]))
            check(job["conclusion"] == "success", "托管检查未通过")
            return
        time.sleep(20)
    raise RuntimeError(f"等待 {ref} 的 CI 超时，请核对运行状态")


def notary_auth():
    profile = os.environ.get("DS_NOTARY_PROFILE")
    if profile:
        return ["--keychain-profile", profile]
    pointer = ROOT / "dist/release-auth.path"
    check(
        pointer.is_file()
        and not pointer.is_symlink()
        and pointer.stat().st_uid == os.getuid()
        and not pointer.stat().st_mode & 0o077,
        "请设置钥匙串配置名或本机私有公证路径",
    )
    config = Path(pointer.read_text().strip())
    check(
        config.is_absolute()
        and config.is_file()
        and not config.is_symlink()
        and not config.resolve().is_relative_to(ROOT),
        "公证配置必须位于仓库外",
    )
    # Parse just the three required fields. Never source a shell file or copy a key.
    values = {}
    for line in config.read_text().splitlines():
        name, _, value = line.partition("=")
        if name in {"ASC_PRIVATE_KEY_PATH", "ASC_KEY_ID", "ASC_ISSUER_ID"}:
            values[name] = value.strip().strip('"').strip("'")
    key = Path(os.path.expandvars(values.get("ASC_PRIVATE_KEY_PATH", ""))).expanduser()
    check(
        key.is_absolute()
        and key.is_file()
        and not key.resolve().is_relative_to(ROOT)
        and values.get("ASC_KEY_ID")
        and values.get("ASC_ISSUER_ID"),
        "检查外部公证配置",
    )
    return [
        "--key",
        str(key),
        "--key-id",
        values["ASC_KEY_ID"],
        "--issuer",
        values["ASC_ISSUER_ID"],
    ]


def apple(action, *args):
    # A subprocess exception would otherwise print the credential arguments.
    try:
        result = subprocess.run(
            ["xcrun", "notarytool", action, *args, *notary_auth(), "--output-format", "json"],
            check=False,
            capture_output=True,
            text=True,
            timeout=3700 if action == "wait" else 900,
        )
        response = json.loads(result.stdout)
    except (subprocess.SubprocessError, OSError, ValueError):
        raise RuntimeError(f"公证 {action} 未获得有效回执，请查询 Apple 记录") from None
    check(
        result.returncode == 0 or (action == "wait" and response.get("status") == "Invalid"),
        f"公证 {action} 未成功，请核对 Apple 状态",
    )
    return response


def notarize(payload, target, record):
    record("提交 Apple", payload.name)
    job = apple("submit", payload, "--no-wait")["id"]
    record(payload.name, job)
    receipt = apple("wait", job, "--timeout", "60m")
    record(job, receipt["status"])
    check(
        receipt["id"] == job and receipt["status"] == "Accepted",
        "Apple 公证未通过",
    )
    run(ROOT, "xcrun", "stapler", "staple", target)
    run(ROOT, "xcrun", "stapler", "validate", target)


def build_signed(repo, entries, folder, team, version, record):
    app = folder / monitor.APP.name
    image = folder / IMAGE
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GH_TOKEN", "GITHUB_TOKEN", "DS_NOTARY_PROFILE")
    }
    run(repo, "scripts/build_dmg.sh", folder, "build", env=env)
    inspect_bundle(app, entries, team, version)
    notarize(folder / "DSMonitor.zip", app, record)
    signature = assess(app, team, version)
    run(repo, "scripts/build_dmg.sh", folder, "image", env=env)
    dist.verify(image, team, dist.APP_ID + ".dmg")
    notarize(image, image, record)
    with mounted(image, team, version) as packaged:
        check(monitor.signature(packaged) == signature, "镜像内应用不符")
    (folder / "SHA256SUMS").write_bytes(checksum(image))
    record("DMG SHA-256", digest(image))
    return app


def check_assets(release, tag, folder, draft):
    check(
        release["tag_name"] == tag and release["draft"] is draft and not release["prerelease"],
        "Release 状态不符",
    )
    assets = release["assets"]
    check(len(assets) == 2 and {a["name"] for a in assets} == {IMAGE, "SHA256SUMS"}, "附件清单不符")
    for asset in assets:
        path = folder / asset["name"]
        check(
            asset["state"] == "uploaded"
            and asset["size"] == path.stat().st_size
            and asset["digest"] == "sha256:" + digest(path),
            "GitHub 附件校验失败",
        )


def check_refs(tag, sha):
    for ref in ("heads/main", f"tags/{tag}"):
        check(api(f"git/ref/{ref}")["object"]["sha"] == sha, f"{ref} 已变化")


def publish_assets(repo, tag, sha, folder, notes, record):
    check_refs(tag, sha)
    text = (
        f"## {notes}\n\nApple Silicon · macOS 14+ · MITNC-1.1\n\n"
        f"下载 / Download **{IMAGE}**. 更新源 / Update source `{REPO}`.\n\n"
        f"SHA-256 `{digest(folder / IMAGE)}`\n"
    )
    source.scan("release notes", text.encode())
    note = repo.parent / "release.md"
    note.write_text(text)
    run(
        repo,
        "gh",
        "release",
        "create",
        tag,
        "-R",
        REPO,
        "--draft",
        "--verify-tag",
        "--title",
        f"DeepSeek Codex Agents {tag}",
        "--notes-file",
        note,
        folder / IMAGE,
        folder / "SHA256SUMS",
    )
    draft = next(r for r in api("releases?per_page=100") if r["tag_name"] == tag)
    record("GitHub 草稿", draft["id"])
    check_assets(draft, tag, folder, True)
    check_refs(tag, sha)
    # Publish only the draft whose exact assets were checked above.
    run(
        repo,
        "gh",
        "api",
        "--silent",
        "--method",
        "PATCH",
        f"repos/{REPO}/releases/{draft['id']}",
        "-F",
        "draft=false",
        "-f",
        "make_latest=true",
    )
    latest = api("releases/latest")
    check_assets(latest, tag, folder, False)
    check(latest["id"] == draft["id"], "Latest ID 不符")
    record("正式发布", latest["html_url"])


def prior_image(tag):
    number(tag)
    folder = OUTPUT / f"{tag}-public"
    if tag == "v1.3.0":
        folder = OUTPUT / tag  # Local, signed baseline predating the first GitHub release.
    image = folder / IMAGE
    check((folder / "SHA256SUMS").read_bytes() == checksum(image), "历史镜像摘要不符")
    return image


def verify(tag, previous):
    number(tag)
    number(previous)
    folder = OUTPUT / f"{tag}-public"
    latest = api("releases/latest")
    check_assets(latest, tag, folder, False)
    sha = api(f"git/ref/tags/{tag}")["object"]["sha"]
    check_refs(tag, sha)
    for ref in ("main", tag):
        wait_ci(ref, sha, print)
    verify_online(tag[1:], folder / IMAGE, prior_image(previous), previous[1:])
    return sha


def check_private():
    check(not git(ROOT, "remote"), "开发仓库必须保持无远端")
    check(not git(ROOT, "status", "--porcelain"), "正式发布前请独立提交已审查的内容")
    check(git(ROOT, "branch", "--show-current") == "main", "请核对开发分支")


def prepare_signing(team):
    identities = capture("security", "find-identity", "-v", "-p", "codesigning")
    choices = re.findall(
        r'([0-9A-F]{40}) "Developer ID Application: .*? \(' + re.escape(team) + r'\)"', identities
    )
    if len(choices) == 1:
        os.environ.setdefault("DS_SIGN_IDENTITY", choices[0])
    check(os.environ.get("DS_SIGN_IDENTITY") in choices, "请指定与上次正式包同团队的签名指纹")
    apple("history")


def release(repo, entries, tag, build, notes):
    check_private()
    check(not (OUTPUT / f"{tag}-public").exists(), "已有该版本归档，禁止重复发布")
    for key, path in (("CODEX_HOME", Path.home() / ".codex"), ("DS_AGENTS_HOME", upgrade.DEFAULT)):
        check(Path(os.environ.get(key, path)) == path, f"请核对 {key}")
    old, base = preflight(repo, tag, build)
    previous = prior_image(old)
    # The working Mac may temporarily run an ad-hoc development build.
    # Anchor signing to the last public DMG, already matched to GitHub's digest.
    team = dist.team_for(previous)
    with mounted(previous, team, old[1:]):
        monitor.signature(monitor.APP)
    prepare_signing(team)
    upgrade.idle(upgrade.DEFAULT)
    sha = stage(repo, entries)
    check(git(repo, "rev-parse", "HEAD^") == base, "父提交不是上次公开版本")
    test_candidate(repo)
    folder = OUTPUT / f"{tag}-public"
    folder.mkdir(mode=0o700, exist_ok=False)
    receipt = folder / "release.jsonl"

    def record(step, value):
        with receipt.open("a") as stream:
            print(
                json.dumps(
                    {"time": int(time.time()), "step": step, "value": value}, ensure_ascii=False
                ),
                file=stream,
            )
        print(step, value, flush=True)

    record("开发提交（仅本地）", git(ROOT, "rev-parse", "HEAD"))
    record("公开提交", sha)
    record("上个版本", old)
    record("本地测试通过，公开路径数", len(entries))
    shutil.copytree(repo / "dist/releases" / f"deepseek-codex-agents-{tag[1:]}", folder / "source")
    app = build_signed(repo, entries, folder, team, tag[1:], record)
    check_private()
    check(
        source.indexed() == entries and not git(repo, "status", "--porcelain"), "构建期间源码已变化"
    )
    check_refs(old, base)
    check(not git(repo, "ls-remote", URL, f"refs/tags/{tag}"), "远端标签已出现")
    record("推送公开 main", sha)
    git(repo, "push", URL, f"{sha}:refs/heads/main")
    wait_ci("main", sha, record)
    check(api("git/ref/heads/main")["object"]["sha"] == sha, "main 已变化")
    record("创建公开标签", tag)
    git(repo, "push", URL, f"{sha}:refs/tags/{tag}")
    wait_ci(tag, sha, record)
    check_refs(tag, sha)
    record("本机签名版联合升级", tag)
    backups = set((upgrade.DEFAULT / "backups").glob("upgrade-*"))
    try:
        run(repo, "./scripts/upgrade.sh", "all", "--signed-app", app)
    finally:
        for backup in sorted(set((upgrade.DEFAULT / "backups").glob("upgrade-*")) - backups):
            record("本机升级备份", backup.name)
    check(monitor.signature(monitor.APP) == monitor.signature(app), "已安装 App 不符")
    status = json.loads((upgrade.DEFAULT / "upgrade-status.json").read_text())
    check(status["state"] == "passed" and status["component"] == "all", "联合升级未通过")
    record("本机联合升级通过", status["id"])
    publish_assets(repo, tag, sha, folder, notes, record)
    check(verify(tag, old) == sha, "公开提交发生变化")
    record("匿名下载、旧版监控副本升级与二次检查通过", tag)
    shutil.rmtree(app)
    (folder / "DSMonitor.zip").unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--publish", metavar="vX.Y.Z", help="正式签名、公证、升级本机并公开发布")
    mode.add_argument("--verify", metavar="vX.Y.Z", help="只读复验已发布的当前版本")
    parser.add_argument("--previous", metavar="vX.Y.Z", help="指定旧版验收基线，仅与 --verify 并用")
    args = parser.parse_args()
    if bool(args.previous) != bool(args.verify):
        parser.error("--verify 和 --previous 必须同时指定")
    os.umask(0o077)
    for key in list(os.environ):
        if key.startswith("GIT_") or key in {
            "VIRTUAL_ENV",
            "UV_PROJECT_ENVIRONMENT",
            "DEEPSEEK_API_KEY",
            "DS_LIVE_TEST",
            "DS_LIVE_BATCH",
        }:
            os.environ.pop(key)
    os.environ.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GH_HOST="github.com",
        GH_PROMPT_DISABLED="1",
    )
    if args.verify:
        print("公开提交", verify(args.verify, args.previous))
        return
    entries = source.indexed()
    tag, build, notes = version_info(entries)
    if args.publish:
        check(args.publish == tag, "指定版本与源码不符")
    print("正式发布" if args.publish else "仅本地演练", tag, build, len(entries), flush=True)
    OUTPUT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (
        (OUTPUT / ".publish.lock").open("a") as lock,
        tempfile.TemporaryDirectory(prefix="ds-release-") as tmp,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        repo = Path(tmp).resolve() / "public"
        git(ROOT, "init", "-q", "-b", "main", str(repo))
        if args.publish:
            release(repo, entries, tag, build, notes)
        else:
            stage(repo, entries)
            test_candidate(repo)
            print("演练通过，未公证、未推送、未全局升级")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print("停止，请先核对本地回执与远端状态，避免重复提交。", exc, file=sys.stderr)
        sys.exit(1)
