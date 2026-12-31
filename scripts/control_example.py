"""Create a synthetic Apple app sharing its real control implementation with hostless XCTest."""

import argparse
import subprocess
from pathlib import Path


def create(path, platform, broken):
    base = Path(__file__).resolve().parents[1] / "src/deepseek_agents/control_fixture"
    path.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, src in {
        "NoteKit/Notes.swift": "Notes.swift",
        "App/Example.swift": "Example.swift",
        "NoteKitTests/NoteTests.swift": "NoteTests.swift",
        "Example.xcodeproj/project.pbxproj": platform + ".pbxproj",
        "Example.xcodeproj/xcshareddata/xcschemes/Example.xcscheme": "Example.xcscheme",
    }.items():
        dest = path / name
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        source = (base / src).read_text()
        if broken and src == "Notes.swift":
            source = source.replace("taps += 1", 'taps += 1\n        selection = ""')
        dest.write_text(source)
    for args in [
        ["init", "--template=", "-q", "-b", "main"],
        ["add", "."],
        ["diff", "--cached", "--check"],
        ["commit", "-qm", "创建原生控件隔离测试应用"],
    ]:
        subprocess.run(
            [
                "/usr/bin/git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "user.name=Example",
                "-c",
                "user.email=example@localhost",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            cwd=path,
            check=True,
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("platform", choices=["iOS", "macOS"])
    p.add_argument("path", type=Path)
    p.add_argument("--broken", action="store_true")
    a = p.parse_args()
    create(a.path, a.platform, a.broken)
