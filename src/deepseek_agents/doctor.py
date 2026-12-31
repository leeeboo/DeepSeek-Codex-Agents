"""Offline by default. --online only calls GET /models, never a generation endpoint."""

import asyncio
import importlib.metadata
import os
import sys
import tomllib
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .config import Settings
from .provider import Provider
from .sandbox import IMAGE, docker, process
from .security import credential_present, require
from .worktree import git

TOOLS = {
    "get_ui_screenshot",
    "inspect_ui_request",
    "probe_native_isolation",
    "get_run_evidence",
    "audit_agent",
    "preflight_project",
    "spawn_agent",
    "spawn_agents",
    "spawn_workflow",
    "get_workflow",
    "cancel_workflow",
    "share_artifact",
    "send_message",
    "answer_agent",
    "wait_agent",
    "wait_any",
    "check_conflicts",
    "preview_integration",
    "integrate_patches",
    "verify_integration",
    "rollback_integration",
    "list_agents",
    "get_agent_status",
    "get_agent_logs",
    "get_agent_result",
    "interrupt_agent",
    "resume_agent",
    "inspect_recovery",
    "get_dashboard",
    "cancel_agent",
    "cleanup_agent",
}


async def handshake(root, python=None, args=None):
    params = StdioServerParameters(
        command=str(python or sys.executable),
        args=args or ["-I", "-m", "deepseek_agents.server"],
        env={"DS_AGENTS_HOME": str(root)},
        cwd="/",
    )
    async with (
        asyncio.timeout(25),
        stdio_client(params) as (read, write),
        ClientSession(read, write) as session,
    ):
        hello = await session.initialize()
        definitions = {t.name: t.inputSchema for t in (await session.list_tools()).tools}
        tools = set(definitions)
        require(TOOLS <= tools, "incomplete tools")
        response = await session.call_tool("list_agents", {"limit": 1})
        require(not response.isError, "list_agents failed")
        panel = await session.call_tool("get_dashboard", {"limit": 1})
        require(not panel.isError, "dashboard unavailable")
        return {
            "protocol": hello.protocolVersion,
            "matrix_targets": all(
                "targets" in definitions[k]["properties"]
                for k in ("check_conflicts", "preview_integration")
            ),
            "selected_snapshot": "snapshot_id" in definitions["spawn_agent"]["properties"],
            "server": hello.serverInfo.name,
            "tools": sorted(tools),
            "apple_build_option": "run_build" in definitions["spawn_agent"]["properties"],
            "registered_scheme_option": "scheme" in definitions["spawn_agent"]["properties"],
            "workflow_budget": {"tasks", "user_request", "total_budget"}
            <= set(definitions["spawn_workflow"]["required"]),
            "explicit_resume": {"user_request", "continuation", "checkpoint_id", "job_id"}
            <= set(definitions["resume_agent"]["required"]),
            "parent_reply": {"job_id", "question_id", "answer"}
            <= set(definitions["answer_agent"]["required"]),
        }


async def diagnose(root, online=False, project_id=None):
    from .apple import capabilities

    cfg = Settings.load(root)
    result = {
        "service_version": importlib.metadata.version("deepseek-codex-agents"),
        "python": sys.version.split()[0],
        "dependencies": {
            name: importlib.metadata.version(name) for name in ("mcp", "httpx", "pydantic")
        },
        "git": (await git(root, "--version")).decode().strip(),
        "pricing_date": cfg.pricing_date,
        "configured_models": sorted(cfg.prices),
        "aliases": cfg.model_aliases,
        "request_verification": "use audit JOB_ID",
        "project_verification": "use preflight PROJECT_ID before isolated verification",
        "day_cny": cfg.day_cny,
        "apple_concurrency": cfg.apple_concurrency,
        "permissions": "private",
        "apple_tools": capabilities(),
        "online": "skipped",
    }
    if project_id:
        from .preflight import preflight

        result["preflight"] = await preflight(root, cfg, project_id)
    p = cfg.profile
    result.update(provider_id=p.id, provider_name=p.name, default_model=p.model)
    present = p.keyless or await asyncio.to_thread(credential_present, p.account)
    result["credential"] = (
        "local_keyless" if p.keyless else "shared_keychain" if present else "missing"
    )
    result["credential_check"] = "metadata_only"
    codex = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    config = codex / "config.toml"
    section = (
        tomllib.loads(config.read_text()).get("mcp_servers", {}).get("deepseek_agents", {})
        if config.is_file()
        else {}
    )
    expected = str(root / "venv/bin/python")
    valid = (
        section.get("command") == expected
        and section.get("args") == ["-I", "-m", "deepseek_agents.server"]
        and section.get("env", {}).get("DS_AGENTS_HOME") == str(root)
        and "DEEPSEEK_API_KEY" not in section.get("env_vars", [])
        and "DEEPSEEK_API_KEY" not in section.get("env", {})
        and section.get("enabled", True)
    )
    result["registered"] = valid
    result["delegation_rule"] = (
        codex / "AGENTS.md"
    ).is_file() and "BEGIN deepseek-codex-agents managed v1" in (codex / "AGENTS.md").read_text()
    skill = codex / "skills/deepseek-delegation"
    result["explicit_skill"] = (
        (skill / "SKILL.md").is_file()
        and (skill / "agents/openai.yaml").is_file()
        and "allow_implicit_invocation: false" in (skill / "agents/openai.yaml").read_text()
    )
    result["handshake"] = await handshake(root, expected if valid else None)
    try:
        rc, _ = await process(docker(root) + ["image", "inspect", IMAGE], b"", 8)
        result["container_tests"] = "ready" if rc == 0 else "daemon or pinned image unavailable"
    except (OSError, TimeoutError, ValueError):
        result["container_tests"] = "disabled"
    from .scenario import IMAGES, core

    result["offline_runners"] = {}
    for kind, image in IMAGES.items():
        try:
            if kind == "browser":
                core(root)
            code, _ = await process(
                docker(root) + ["image", "inspect", "--format", "{{.Id}}", image], b"", 5
            )
            result["offline_runners"][kind] = code == 0
        except (OSError, TimeoutError, ValueError):
            result["offline_runners"][kind] = False
    from .native import fixture_files

    for sample in ("iOS", "macOS"):
        require(all(fixture_files(sample).values()), "incomplete control sample")
    from .supervised import GENERATOR
    from .tart import status

    result["native_ui"] = {
        "supervised": {
            "default_level": "L1",
            "requires_project_opt_in": True,
            "requires_gpt_review": True,
            "vm_isolated": False,
            "xcodegen": GENERATOR.is_file(),
            "xcode": Path(
                "/Applications/Xcode.app/Contents/Developer/usr/bin/xcodebuild"
            ).is_file(),
            "interaction_tested": False,
        },
        "hosted": status(root),
        "offscreen": "probe-native required",
    }
    if online:
        provider = Provider(root, None, cfg)
        async with await provider.client() as client:
            models = await provider.models(client, retry=False)
            result["credential_check"] = "models_verified"
            result["online"] = {"models": models, "default_available": cfg.default_model in models}
            require(cfg.default_model in models, "default model unavailable")
    result["repair_preview"] = {
        "registration_needed": not valid,
        "skill_needed": not result["explicit_skill"],
        "rules_needed": not result["delegation_rule"],
        "missing_credential": not present,
        "changes_applied": False,
    }
    result["ok"] = bool(
        present and valid and result["explicit_skill"] and result["delegation_rule"]
    )
    return result
