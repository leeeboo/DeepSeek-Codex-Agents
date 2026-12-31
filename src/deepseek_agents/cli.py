import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from pydantic import ValidationError

from .config import AppleProfile, Project, Settings, Task
from .security import Denied, atomic, enter_keychain_host, home, private_dir, require
from .storage import ACTIVE_SQL, Store, today
from .worktree import validate_repo


def output(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


async def main_async():
    parser = argparse.ArgumentParser(prog="ds-agents")
    sub = parser.add_subparsers(dest="command", required=True)
    reg = sub.add_parser("register")
    reg.add_argument("project_id")
    reg.add_argument("path", type=Path)
    reg.add_argument("--allow", nargs="+", required=True)
    reg.add_argument("--verification-group")
    reg.add_argument("--build-only", nargs="+", default=[])
    reg.add_argument(
        "--validator",
        choices=[
            "python",
            "content",
            "browser",
            "node-cli",
            "python-cli",
            "xcuitest",
            "supervised-ui",
        ],
        default="python",
    )
    reg.add_argument(
        "--allow-local-ui",
        action="store_true",
        help="Authorize only the L2 generated test app and its pinned UI suite, with GPT review",
    )
    reg.add_argument(
        "--ui-deadline", type=int, help="L2 seconds including the full repair, 60..1800"
    )
    reg.add_argument("--scenario", help="Tracked local-only validation plan, outside --allow")
    reg.add_argument("--allow-write", action="store_true")
    reg.add_argument("--allow-tests", action="store_true")
    reg.add_argument(
        "--allow-build", action="store_true", help="Permit building a pinned Apple profile"
    )
    reg.add_argument("--apple", help="Relative Package.swift, .xcodeproj or .xcworkspace")
    reg.add_argument("--platform", choices=["macos", "ios-simulator"])
    reg.add_argument("--control-device", choices=["iphone", "ipad", "macos"])
    reg.add_argument("--control-case", action="append", default=[])
    reg.add_argument("--scheme", help="Exact shared Xcode scheme")
    reg.add_argument(
        "--test-bundle",
        action="append",
        default=[],
        help="Hostless XCTest product, repeat for more",
    )
    reg.add_argument(
        "--additional-scheme", action="append", default=[], metavar="NAME=BUNDLE[,BUNDLE]"
    )
    reg.add_argument(
        "--compile-tests", action="store_true", help="Build test targets without executing"
    )
    reg.add_argument("--asset-catalog", action="append", default=[])
    reg.add_argument(
        "--validate-catalogs-only",
        action="store_true",
        help="Validate catalogs separately and exclude from the build",
    )
    reg.add_argument("--png-resource", action="append", default=[])
    reg.add_argument(
        "--cached-package",
        action="append",
        default=[],
        help="Pin an authorized, vendored package source directory to its current Git tree",
    )
    reg.add_argument(
        "--share-with-deepseek",
        action="store_true",
        help="Consent to sending scoped code and test outputs to DeepSeek",
    )
    sub.add_parser("audit").add_argument("job_id")
    pf = sub.add_parser("preflight")
    pf.add_argument("project_id")
    pf.add_argument("--scheme")
    imp = sub.add_parser(
        "import-text",
        help="Copy selected text files into a private local Git baseline without registering or sending anything",
    )
    imp.add_argument("directory", type=Path)
    imp.add_argument("--files", nargs="+", required=True)
    snap = sub.add_parser("snapshot")
    snap.add_argument("project_id")
    snap.add_argument("--files", nargs="+", required=True)
    snap.add_argument("--share-with-deepseek", action="store_true", required=True)
    ev = sub.add_parser("evidence")
    ev.add_argument("run_id")
    stage = sub.add_parser("stage-apple")
    stage.add_argument("project_id")
    stage.add_argument("--target", required=True)
    stage.add_argument("--destination", choices=["macos", "iphone", "ipad"], required=True)
    stage.add_argument("--integration")
    imp_result = sub.add_parser("import-xcresult")
    imp_result.add_argument("bundle", type=Path)
    imp_result.add_argument("--run-id")
    imp_result.add_argument("--attest-local", action="store_true")
    release = sub.add_parser("release-report")
    release.add_argument("records", type=Path)
    for name in ("commit", "build", "group"):
        release.add_argument("--" + name, required=True)
    native = sub.add_parser("probe-native")
    native.add_argument("--example", action="store_true")
    native.add_argument("destination", choices=["macos", "iphone", "ipad"])
    sub.add_parser("seal-hosted").add_argument(
        "--trust-local-baseline", action="store_true", required=True
    )
    sub.add_parser("probe-hosted").add_argument("destination", choices=["iphone", "ipad", "macos"])
    sub.add_parser("check-scenario").add_argument("project_id")
    sub.add_parser("revoke").add_argument("project_id")
    sub.add_parser("projects")
    verify = sub.add_parser(
        "check-apple", help="Build an authorized clean HEAD locally, without calling DeepSeek"
    )
    verify.add_argument("project_id")
    verify.add_argument("--scheme")
    verify.add_argument("--tests", action="store_true", help="Compile and run registered tests")
    sub.add_parser("set-key", help="Retired. Manage the shared Keychain item in DS Monitor")
    sub.add_parser("usage")
    sub.add_parser("status").add_argument("job_id")
    sub.add_parser("cancel").add_argument("job_id")
    sub.add_parser("interrupt").add_argument("job_id")
    sub.add_parser("recovery").add_argument("job_id")
    panel = sub.add_parser("dashboard", help="Open the private local task dashboard")
    modes = panel.add_mutually_exclusive_group()
    modes.add_argument(
        "--pair", action="store_true", help="Confirm a browser pairing on this terminal"
    )
    modes.add_argument(
        "--url", action="store_true", help="Print a single-use local link instead of opening it"
    )
    sub.add_parser("jobs")
    sub.add_parser("workflow").add_argument("workflow_id")
    sub.add_parser("cancel-workflow").add_argument("workflow_id")
    doctor = sub.add_parser("doctor")
    doctor.add_argument("--online", action="store_true")
    doctor.add_argument("--project")
    sub.add_parser("demo", help="Offline rehearsal in a disposable repository, no API key")
    args = parser.parse_args()
    if args.command == "demo":
        from .demo import rehearse

        output(await rehearse())
        return
    root = private_dir(home())
    projects = private_dir(root / "projects")
    if args.command == "seal-hosted":
        from .tart import seal

        output(seal(root))
    elif args.command == "probe-hosted":
        from .hosted import probe_vm

        report = await probe_vm(root, args.destination)
        output(report)
        if not report["isolation_probe"]:
            raise SystemExit(1)
    elif args.command == "probe-native":
        from .native import bounded_probe

        output(await bounded_probe(root, Settings.load(root), args.destination, args.example))
    elif args.command == "evidence":
        from .evidence import review

        output(review(root, args.run_id))
    elif args.command == "stage-apple":
        from .evidence import stage

        output(
            await stage(
                root,
                Settings.load(root),
                args.project_id,
                args.target,
                args.destination,
                args.integration,
            )
        )
    elif args.command == "import-xcresult":
        from .evidence import import_result

        output(await import_result(root, args.bundle, args.run_id, args.attest_local))
    elif args.command == "release-report":
        from .evidence import release_report

        output(release_report(args.records, args.commit, args.build, args.group))
    elif args.command == "audit":
        from .audit import audit

        db = Store(root)
        try:
            output(audit(db, args.job_id))
        finally:
            db.close()
    elif args.command == "import-text":
        from .preflight import import_text

        output(await import_text(root, Settings.load(root), args.directory, args.files))
    elif args.command == "preflight":
        from .preflight import preflight

        output(await preflight(root, Settings.load(root), args.project_id, args.scheme))
    elif args.command == "snapshot":
        from .preflight import capture

        output(await capture(root, Settings.load(root), args.project_id, args.files))
    elif args.command == "register":
        require(
            args.share_with_deepseek,
            "explicit --share-with-deepseek required; authorized code and test output may be sent to DeepSeek",
        )
        t = Task(project_id=args.project_id, task="register", allowed_paths=args.allow)
        require(
            args.apple
            or not any(
                (
                    args.control_device,
                    args.control_case,
                    args.platform,
                    args.scheme,
                    args.test_bundle,
                    args.additional_scheme,
                    args.compile_tests,
                    args.asset_catalog,
                    args.validate_catalogs_only,
                    args.png_resource,
                    args.cached_package,
                )
            ),
            "--apple required",
        )
        schemes = {}
        for item in args.additional_scheme:
            name, sep, values = item.partition("=")
            require(sep and name not in schemes, "expected unique NAME=BUNDLE[,BUNDLE]")
            schemes[name] = values.split(",") if values else []
        packages = {}
        if args.cached_package:
            from .apple_resources import package_tree
            from .security import normal, within

            await validate_repo(args.path.resolve())
            for path in args.cached_package:
                require(
                    within(normal(path), t.allowed_paths + args.build_only)
                    and path not in packages,
                    "invalid cached package scope",
                )
                packages[path] = await package_tree(args.path.resolve(), "HEAD", path)
        apple = (
            AppleProfile(
                entry=args.apple,
                control_device=args.control_device,
                control_cases=args.control_case,
                platform=args.platform or "macos",
                scheme=args.scheme,
                test_bundle=args.test_bundle[0] if args.test_bundle else None,
                additional_test_bundles=args.test_bundle[1:],
                additional_schemes=schemes,
                compile_tests=args.compile_tests,
                asset_catalogs=args.asset_catalog,
                validate_catalogs_only=args.validate_catalogs_only,
                png_resources=args.png_resource,
                cached_packages=packages,
            )
            if args.apple
            else None
        )
        require(
            args.allow_local_ui == (args.validator == "supervised-ui")
            and (args.ui_deadline is None or args.allow_local_ui),
            "L2 requires --allow-local-ui and --validator supervised-ui together",
        )
        pin = None
        if args.scenario:
            from .scenario import load_plan

            await validate_repo(args.path.resolve())
            _, pin = await load_plan(
                args.path.resolve(),
                "HEAD",
                args.scenario,
                args.validator,
                t.allowed_paths,
                args.build_only,
            )
        p = Project(
            ui_deadline=(args.ui_deadline if args.ui_deadline is not None else 900)
            if args.allow_local_ui
            else None,
            scenario=args.scenario,
            scenario_sha256=pin,
            path=args.path.resolve(),
            allowed_paths=t.allowed_paths,
            verification_group=args.verification_group,
            build_only=args.build_only,
            validator=args.validator,
            allow_write=args.allow_write,
            allow_tests=args.allow_tests,
            allow_build=args.allow_build,
            apple=apple,
            share_with_deepseek=True,
        )
        await validate_repo(p.path)
        path = projects / (t.project_id + ".json")
        if path.exists():
            require(
                Project.load(root, t.project_id) == p,
                "conflicting registration, revoke before replacing",
            )
        else:
            atomic(path, p.model_dump_json(indent=2).encode())
        output({"project_id": t.project_id, **p.model_dump(mode="json")})
    elif args.command == "revoke":
        pid = Task(project_id=args.project_id, task="revoke", allowed_paths=["scope"]).project_id
        db = Store(root)
        try:
            for r in db.db.execute(
                f"SELECT id FROM jobs WHERE project=? AND {ACTIVE_SQL}",
                (pid,),
            ).fetchall():
                db.cancel(r[0])
            (projects / (pid + ".json")).unlink()
        finally:
            db.close()
        output({"revoked": pid, "previous_results_preserved": True})
    elif args.command == "projects":
        output(
            {
                p.stem: Project.load(root, p.stem).model_dump(mode="json")
                for p in projects.glob("*.json")
            }
        )
    elif args.command == "check-scenario":
        from .scenario import execute
        from .worktree import Workspace

        project = Project.load(root, args.project_id)
        require(
            project.scenario and not project.ui_deadline,
            "L2 requires live GPT review; otherwise register a scenario",
        )
        task = Task(
            project_id=args.project_id,
            allowed_paths=project.allowed_paths,
            task="local scenario",
            run_tests=True,
        )
        cfg = Settings.load(root)
        task.authorize(project, cfg)
        ws = Workspace(root, "local-check", project, task, cfg)
        await ws.prepare()
        result = await execute(ws)
        output(result)
        if result["exit_code"]:
            raise SystemExit(1)
    elif args.command == "check-apple":
        from .apple import run_apple
        from .worktree import Workspace

        project = Project.load(root, args.project_id)
        task = Task(
            project_id=args.project_id,
            task="local check",
            scheme=args.scheme,
            allowed_paths=project.allowed_paths,
            run_tests=args.tests,
            run_build=not args.tests,
        )
        cfg = Settings.load(root)
        task.authorize(project, cfg)
        require(project.apple, "registered Apple profile required")
        workspace = Workspace(root, "local-check", project, task, cfg)
        await workspace.prepare()
        result = await run_apple(workspace, tests=args.tests)
        output({"base_commit": workspace.base, **result})
        if result["exit_code"] != 0:
            raise SystemExit(1)
    elif args.command == "set-key":
        raise Denied("明文写入已停用。请在 DS 监控 → 版本与升级 → 管理密钥 中更新共享钥匙串。")
    elif args.command == "dashboard":
        from .dashboard import launch

        launch(root, args.url, args.pair)
    elif args.command == "recovery":
        from .scheduler import Scheduler

        scheduler = Scheduler(root)
        try:
            output(await scheduler.recovery.inspect(args.job_id))
        finally:
            await scheduler.close()
    elif args.command == "doctor":
        from .doctor import diagnose

        result = await diagnose(root, args.online, args.project)
        output(result)
        if not result["ok"]:
            raise SystemExit(1)
    else:
        s = Store(root)
        try:
            if args.command == "status":
                output(s.result(args.job_id))
            if args.command == "cancel":
                output({"cancellation_status": s.cancel(args.job_id)})
            if args.command == "interrupt":
                output({"interrupt_status": s.interrupt(args.job_id)})
            if args.command == "jobs":
                output(s.listing())
            if args.command in ("workflow", "cancel-workflow"):
                ids = s.members(args.workflow_id)
                if args.command == "cancel-workflow":
                    with s.tx():
                        for j in ids.values():
                            s.cancel_locked(j)
                output(
                    {
                        "workflow_id": args.workflow_id,
                        "budget": s.workflow_usage(args.workflow_id),
                        "nodes": {
                            name: {
                                "job_id": j,
                                "status": s.row(j)["state"],
                                "model": s.result(j)["model"],
                            }
                            for name, j in ids.items()
                        },
                    }
                )
            if args.command == "usage":
                rows = s.db.execute("""SELECT day,coalesce(json_extract(data,'$.provider_id'),'deepseek') provider_id,
                  coalesce(json_extract(data,'$.provider_name'),'DeepSeek') provider_name,
                  json_extract(data,'$.model') model,count(*) requests,
                  sum(prompt) input_tokens,sum(output) output_tokens,sum(hits) cache_hit_tokens,
                  round(sum(cost),9) estimated_cny,round(sum(reserved),9) reserved_cny
                  FROM requests JOIN jobs ON jobs.id=requests.job GROUP BY day,provider_id,provider_name,model ORDER BY day DESC LIMIT 60""")
                output(
                    {
                        "utc_today": today(),
                        "day_limit_cny": Settings.load(root).day_cny,
                        "history": [dict(r) for r in rows],
                    }
                )
        finally:
            s.close()


def main():
    os.umask(0o077)
    if sys.argv[1:2] == ["doctor"]:
        enter_keychain_host(*sys.argv[1:])
    try:
        asyncio.run(main_async())
    except Denied as e:
        raise SystemExit(str(e)) from None
    except ValidationError as e:
        raise SystemExit(str(e.errors(include_input=False, include_context=False))) from None
    # Keep third-party exception text, including URLs and credentials, off the terminal.
    except Exception as e:  # noqa: BLE001
        raise SystemExit("Operation failed: " + type(e).__name__) from None


if __name__ == "__main__":
    main()
