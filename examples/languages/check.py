"""Local-only regression checks. Compile and run synthetic examples from this directory."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
MUTATIONS = {
    "python": ("max(result[-1][1], right)", "right", {"nested", "chain"}),
    "javascript": (
        "seen.add(event.id);",
        "seen.add(event);",
        {"repeat", "interleave", "prototype", "unicode"},
    ),
    "go": (">= 500", "> 500", {"half", "minute", "hour", "edge"}),
    "cpp": ("value > previous", "value >= previous", {"ties", "plateau"}),
}


def run(language, tmp):
    spec = json.loads((ROOT / language / "cases.json").read_bytes())
    src = ROOT / language / spec["entry"]
    cases = spec["cases"]
    old, bad, expected = MUTATIONS[language]
    code = src.read_text()
    if code.count(old) != 1 or len({case["id"] for case in cases}) != 8:
        raise ValueError("source or case inventory changed")
    report = {}
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp),
        "LANG": "en_US.UTF-8",
        "GOPROXY": "off",
        "GOSUMDB": "off",
        "GOTOOLCHAIN": "local",
        "GOENV": "off",
        "GOTELEMETRY": "off",
        "GOMAXPROCS": "2",
        "CGO_ENABLED": "0",
    }
    for phase in ("fault", "fixed"):
        folder = tmp / language / phase
        folder.mkdir(parents=True)
        path = folder / src.name
        path.write_text(code.replace(old, bad) if phase == "fault" else code)
        command = [str(folder / "example")]
        if language == "go":
            subprocess.run(
                ["go", "build", "-trimpath", "-o", *command, path],
                cwd=folder,
                check=True,
                env=env,
                timeout=150,
            )
        elif language == "cpp":
            subprocess.run(
                ["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-o", *command, path],
                cwd=folder,
                check=True,
                env=env,
                timeout=90,
            )
        elif language == "javascript":
            command = ["node", str(path)]
        else:
            command = [sys.executable, "-IB", str(path)]
        failed = []
        for case in cases:
            result = subprocess.run(
                command,
                input=case["stdin"],
                text=True,
                env=env,
                cwd=folder,
                capture_output=True,
                check=True,
                timeout=10,
            )
            if result.stdout != case["stdout"]:
                failed.append(case["id"])
        if set(failed) != (expected if phase == "fault" else set()):
            raise AssertionError((language, phase, failed))
        report[phase] = {"tests": len(cases), "failed": failed}
    return report


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        print(json.dumps({key: run(key, Path(temp)) for key in MUTATIONS}, indent=2))
