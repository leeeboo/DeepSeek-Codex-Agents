import json

from .security import Denied, require, safe_text


def schema(name, description, **props):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    key: {"type": "string", "description": desc} for key, desc in props.items()
                },
                "additionalProperties": False,
                "required": list(props),
            },
        },
    }


class Tools:
    def __init__(self, workspace):
        self.ws = workspace
        self.definitions = [
            schema("list_files", "List authorized tracked files"),
            schema("read_file", "Read one UTF-8 file", path="Repository relative filename"),
            schema("search_code", "Literal search, up to 40 hits", query="Literal text"),
        ]

        for item in self.definitions:
            item["function"]["parameters"]["properties"]["offset"] = {
                "type": "integer",
                "minimum": 0,
                "description": "Optional start offset: characters for read_file, file index otherwise",
            }
        self.tests = []
        self.builds = []
        self.built_at = -1
        self.edits = 0
        self.tested_at = -1
        if workspace.task.mode == "write":
            self.definitions.append(
                schema(
                    "apply_patch",
                    "Replace one exact substring or create a new file. Do not use unified diff.",
                    path="Relative file path",
                    old_text="Unique exact old text. Empty only when creating a new file.",
                    new_text="Replacement text",
                )
            )
        profile = workspace.project.apple
        if profile:
            runner = "SwiftPM on macOS" if profile.swiftpm else "Xcode Debug on " + profile.platform
            if profile.validate_catalogs_only:
                runner += " (catalogs checked separately, not compiled)"
            if profile.compile_tests:
                runner += " (test targets compile only, no execution)"
            if workspace.task.run_build:
                self.definitions.append(
                    schema(
                        "run_build",
                        f"Compile with {runner}. Read diagnostics and repair Swift sources. No arguments.",
                    )
                )
        if workspace.task.run_tests:
            self.definitions.append(
                schema(
                    "request_ui_test" if workspace.project.ui_deadline else "run_tests",
                    "Request supervisor review of fixed UI cases. No arguments. Call alone."
                    if workspace.project.ui_deadline
                    else f"Compile and run {runner} tests. Read diagnostics, fix the cause and rerun. No arguments."
                    if profile
                    else "Run immutable offline black-box tests. Repair the source only. Failed cases rerun first, followed by all cases. No arguments."
                    if workspace.project.scenario
                    else "Validate documents and structured data locally. Format checks only. No arguments."
                    if workspace.project.validator == "content"
                    else "Run Python unittest discovery in a networkless container. Returns exit_code and output. No arguments.",
                )
            )

    async def call(self, name, raw):
        args = json.loads(raw)
        definition = next(
            (d["function"] for d in self.definitions if d["function"]["name"] == name), None
        )
        require(definition and isinstance(args, dict), "unknown tool or invalid arguments")
        params = definition["parameters"]
        require(
            set(params["required"]) <= set(args) <= set(params["properties"]),
            "unknown tool or invalid arguments",
        )
        offset = args.pop("offset", 0)
        require(type(offset) is int and 0 <= offset <= 1048576, "invalid offset")
        require(all(isinstance(x, str) for x in args.values()), "string arguments required")
        if name == "apply_patch":
            if self.ws.project.scenario:
                require(
                    self.tests and self.tests[-1]["exit_code"] != 0,
                    "reproduce the failure before editing",
                )
            result = await self.ws.patch(args["path"], args["old_text"], args["new_text"])
            self.edits += 1
            return result
        if name == "request_ui_test":
            require(not args and self.ws.project.ui_deadline, "invalid UI request")
            name = "run_tests"
        if name in ("run_tests", "run_build"):
            require(len(self.tests) + len(self.builds) < 8, "test execution limit")
            if self.ws.project.apple:
                from .apple import run_apple

                result = await run_apple(self.ws, tests=name == "run_tests")
            else:
                from .sandbox import run_tests

                require(name == "run_tests", "build not authorized")
                if self.ws.project.scenario and self.tests and self.tests[-1]["exit_code"]:
                    from .scenario import execute

                    require(len(self.tests) < 7, "insufficient checks for full regression")
                    from .regression import targets

                    result = await execute(self.ws, targets(self.tests))
                    if not result["exit_code"]:
                        self.tests.append(result)
                        result = await run_tests(self.ws)
                else:
                    result = await run_tests(self.ws)
            if name == "run_build":
                self.builds.append(result)
                self.built_at = self.edits
            else:
                self.tests.append(result)
                self.tested_at = self.edits
            if self.ws.project.scenario:
                details = {k: result[k] for k in ("exit_code", "tests_run", "output")}
                if result["failed_cases"]:
                    details["preserve"] = (
                        "All earlier steps succeeded. Preserve those transitions and passing cases. Change only the failing behavior."
                    )
                return json.dumps(details)
            if self.ws.project.build_only:
                result = {k: result[k] for k in ("exit_code", "tests_run", "phase") if k in result}
                result["output"] = (
                    "Local-only build inputs. Ask parent for a safe summary if necessary."
                )
            return json.dumps(
                {k: v for k, v in result.items() if k != "local_log_id"}, ensure_ascii=False
            )
        if name == "list_files":
            return "\n".join(sorted(self.ws.files)[offset : offset + 500])
        if name == "read_file":
            return (await self.ws.read(args["path"]))[offset:]
        if name == "search_code":
            term = safe_text(args["query"])
            require(0 < len(term) <= 200, "invalid search term")
            hits = []
            for path in sorted(self.ws.files)[offset : offset + 250]:
                try:
                    lines = (await self.ws.read(path)).splitlines()
                except (Denied, UnicodeError):
                    continue
                for i, line in enumerate(lines, 1):
                    if term in line:
                        hits.append(f"{path}:{i}:{line[:240]}")
                        if len(hits) >= 40:
                            return "\n".join(hits)
            return "\n".join(hits) or "no matches in selected page of up to 250 files"
        raise Denied("unavailable tool")
