import asyncio
import json

import pytest
from test_hosted import register as legacy
from test_hosted import work
from test_runtime import reply, service, task

from deepseek_agents import local_xcode, supervised
from deepseek_agents.config import Project, Settings
from deepseek_agents.evidence import review
from deepseek_agents.scenario import execute, load_plan
from deepseek_agents.security import Denied, atomic
from deepseek_agents.tools import Tools
from deepseek_agents.worktree import Workspace


async def register(root, monkeypatch):
    old = await legacy(root)
    local = ["App", "UITests"]
    _, pin = await load_plan(old.path, "HEAD", "hosted.json", "supervised-ui", ["Shared"], local)
    p = Project.model_validate(
        old.model_dump()
        | {
            "validator": "supervised-ui",
            "build_only": local,
            "scenario_sha256": pin,
            "ui_deadline": 900,
        }
    )
    atomic(root / "projects/demo.json", p.model_dump_json().encode())
    monkeypatch.setattr(supervised, "ready", lambda _: None)
    return p


@pytest.mark.parametrize(
    "change",
    [
        {"ui_deadline": None},
        {"validator": "xcuitest"},
        {"allow_tests": False},
        {"allow_build": False},
        {"build_only": ["UITests"]},
        {"allowed_paths": ["Shared", "App"]},
        {"verification_group": "matrix"},
    ],
)
async def test_levels_are_independent(root, monkeypatch, change):
    p = await register(root, monkeypatch)
    with pytest.raises(ValueError):
        Project.model_validate(p.model_dump() | change)


async def test_no_worker_approval_or_raw_execution(root, monkeypatch):
    p = await register(root, monkeypatch)
    ws = Workspace(
        root, "id", p, task(allowed_paths=["Shared"], run_tests=True), Settings.load(root)
    )
    await ws.prepare()
    t = Tools(ws)
    assert "request_ui_test" in str(t.definitions)
    for name, args in [
        ("run_tests", "{}"),
        ("request_ui_test", '{"path":"/tmp"}'),
        ("request_ui_test", "{}"),
    ]:
        with pytest.raises(Denied):
            await t.call(name, args)
    ws.ui_approved = "stale"
    with pytest.raises(Denied):
        await execute(ws)
    assert not list((root / "evidence").glob("*/run.json"))


@pytest.mark.parametrize("revise", [False, True])
async def test_l2_roundtrip(root, monkeypatch, revise):
    await register(root, monkeypatch)
    calls = []

    async def run(ws, plan, tests, data, folder, grant):
        calls.append(len(tests))
        bad = '        selected = "Blue"' in data["Shared/Selection.swift"]
        return [
            {
                "id": t.id,
                "device": t.destination,
                "passed": not (bad and "Retry" in t.id),
                "step": 5,
                "engine": "xcuitest",
            }
            for t in tests
        ]

    monkeypatch.setattr(local_xcode, "run", run)
    revision = (
        [
            reply(
                "apply_patch",
                {
                    "path": "Shared/Selection.swift",
                    "old_text": "retries += 1",
                    "new_text": "retries = 1",
                },
            ),
            reply("request_ui_test"),
            reply(
                "apply_patch",
                {
                    "path": "Shared/Selection.swift",
                    "old_text": "retries = 1",
                    "new_text": "retries += 1",
                },
            ),
        ]
        if revise
        else []
    )
    sequence = iter(
        [
            reply("request_ui_test"),
            *revision,
            reply(
                "apply_patch",
                {
                    "path": "Shared/Selection.swift",
                    "old_text": '        selected = "Blue"\n',
                    "new_text": "",
                },
            ),
            reply("request_ui_test"),
            reply(),
        ]
    )

    async def post(body):
        assert not any(
            w in json.dumps(body)
            for w in [
                "CardUITests",
                "approve-ui",
                "revise-ui",
                "local.ds.",
                "DS_STEP",
                "App/Cards",
                "review_sha256",
            ]
        )
        return next(sequence)

    s = service(root, post)
    try:
        job = s.spawn([work()], "DS 负责开发和自主修复")[0]
        for idx in range(3 if revise else 2):
            q = (await s.wait(job, 12))["pending_question"]
            assert q["kind"] == "ui_review"
            key = q["review_sha256"]
            qid = q["question_id"]
            with pytest.raises(Denied):
                s.parent.answer(job, qid, "approve-ui " + key)
            detail = supervised.inspect_review(s.parent, job, qid)
            assert "UITests/CardUITests.swift" in detail["files"]
            with pytest.raises(Denied):
                s.parent.answer(job, qid, "approve-ui " + "0" * 64)
            if revise and idx == 1:
                assert q["can_revise"] and calls == [3]
                with pytest.raises(Denied):
                    s.parent.answer(job, qid, "revise-ui " + "0" * 64)
                s.parent.answer(job, qid, "revise-ui " + key)
                continue
            if idx == 0 or revise:
                assert not q["can_revise"]
                with pytest.raises(Denied):
                    s.parent.answer(job, qid, "revise-ui " + key)
            s.parent.answer(job, qid, "approve-ui " + key)
            with pytest.raises(Denied):
                s.parent.answer(job, qid, "approve-ui " + key)
        result = await s.wait(job, 15)
        assert result["status"] == "succeeded", result["errors"]
        assert calls == [3, 2, 3]
        key = (await s.integrations.inspect([job], preview=True))["preview_sha256"]
        await s.integrations.apply(key)
        with pytest.raises(Denied):
            await s.integrations.verify(key)
        verification = await s.integrations.verify(key, 15, ui_review=result["diff_sha256"])
        assert verification["verified"] and calls == [3, 2, 3, 3], verification.get("error")
        row = review(root, verification["checks"][0]["run_id"])
        assert row["result"]["execution_level"] == "L2" and not row["result"]["vm_isolated"]
    finally:
        await s.close()


async def test_decline_does_not_run(root, monkeypatch):
    await register(root, monkeypatch)

    async def post(body):
        return reply("request_ui_test")

    s = service(root, post)
    monkeypatch.setattr(local_xcode, "run", lambda *_: pytest.fail("unreviewed execution"))
    try:
        j = s.spawn([work()], "委派 DS")[0]
        q = (await s.wait(j, 10))["pending_question"]
        s.parent.answer(j, q["question_id"], "deny-ui")
        r = await s.wait(j, 10)
        assert r["status"] == "failed" and r["usage"]["requests"] == 1
    finally:
        await s.close()


@pytest.mark.parametrize(
    "text",
    [
        "import Darwin",
        "URLSession.shared",
        "Process()",
        "import Custom",
        "FileManager.default",
        "NSWorkspace.shared",
        "getenv()",
    ],
)
def test_risky_source_rejected(text):
    with pytest.raises(Denied):
        supervised.lint({"Shared/Logic.swift": text})


async def test_desktop_lease(root, monkeypatch):
    monkeypatch.setattr(local_xcode, "idle_seconds", lambda: 10)
    async with local_xcode.desktop(root):
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.1), local_xcode.desktop(root):
                pytest.fail("desktop lease not exclusive")
    async with local_xcode.desktop(root):
        pass


async def test_activity_cancels_test(root, monkeypatch):
    stopped = asyncio.Event()

    async def command(*a, **kw):
        try:
            await asyncio.sleep(20)
        finally:
            stopped.set()

    monkeypatch.setattr(local_xcode, "cmd", command)
    monkeypatch.setattr(local_xcode, "idle_seconds", lambda: 0)
    with pytest.raises(Denied):
        await local_xcode.guarded_test(root, [], True)
    assert stopped.is_set()


def test_generated_target_ignores_project_metadata(tmp_path):
    scheme, identifier = local_xcode.generate(
        tmp_path, True, {"Shared/C.swift": "struct C {}"}, "abc"
    )
    spec = json.loads((tmp_path / "spec.json").read_text())
    assert scheme == "Desk" and identifier == "local.ds.l2.xabc.Desk"
    assert spec["targets"]["Desk"]["settings"]["ENABLE_APP_SANDBOX"] == "YES"
    assert "absolute-path" not in str(local_xcode.MAC_RIGHTS)
    assert not any(k in local_xcode.ENV for k in ("DEEPSEEK_API_KEY", "SSH_AUTH_SOCK"))
    with pytest.raises(Denied):
        local_xcode.generate(tmp_path, True, {"../Other.swift": ""}, "abc")


async def test_mixed_ui_edit_batch_fails_closed(root, monkeypatch):
    import httpx

    await register(root, monkeypatch)

    async def post(body):
        doc = reply("request_ui_test").json()
        calls = doc["choices"][0]["message"]["tool_calls"]
        calls.append(
            {"id": "q2", "type": "function", "function": {"name": "apply_patch", "arguments": "{}"}}
        )
        return httpx.Response(200, json=doc)

    s = service(root, post)
    try:
        j = s.spawn([work()], "委派 DS")[0]
        r = await s.wait(j, 12)
        assert r["status"] == "failed" and not r["edit_count"] and not r["questions_asked"]
        assert not r["tests"] and "separate" in str(r["errors"])
    finally:
        await s.close()


@pytest.mark.parametrize("ext,mime", [("jpg", "image/jpeg"), ("png", "image/png")])
async def test_read_reviewed_attachment(root, monkeypatch, ext, mime):
    from types import SimpleNamespace

    from deepseek_agents import evidence, server
    from deepseek_agents.security import private_dir

    key = "a" * 32
    folder = private_dir(private_dir(root / "evidence") / key)
    case = {"id": "card"}
    monkeypatch.setattr(server, "scheduler", SimpleNamespace(root=root), raising=False)
    monkeypatch.setattr(evidence, "review", lambda *_: {"cases": [case]})
    with pytest.raises(Denied, match="no screenshot"):
        await server.get_ui_screenshot(key, "card")
    case[ext + "_sha256"] = supervised.sha(b"approved")
    path = folder / ("card." + ext)
    atomic(path, b"approved")
    content = (await server.get_ui_screenshot(key, "card")).to_image_content()
    assert content.mimeType == mime
    atomic(path, b"changed")
    with pytest.raises(Denied, match="attachment changed"):
        await server.get_ui_screenshot(key, "card")
