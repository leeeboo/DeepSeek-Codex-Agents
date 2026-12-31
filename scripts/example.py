"""Build a new, synthetic, credential-free local repository. No external requests."""

import secrets
import subprocess
import sys
from pathlib import Path

dest = Path(sys.argv[1]).resolve()
dest.mkdir(mode=0o700, parents=True, exist_ok=False)


def git(*args):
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
            "-C",
            str(dest),
            *args,
        ],
        check=True,
    )


git("init", "-b", "main")
(dest / "sample.txt").write_text("Demo label: " + secrets.token_hex(5) + "\n")
for name, func, expression, expected in [
    ("alpha", "add", "a - b", 9),
    ("beta", "product", "a + b", 14),
    ("gamma", "difference", "b - a", 5),
]:
    d = dest / name
    d.mkdir()
    (d / "__init__.py").touch()
    (d / "calc.py").write_text(f"def {func}(a, b):\n    return {expression}\n")
    (d / "test_calc.py").write_text(
        f"import unittest\nfrom {name}.calc import {func}\n\nclass ArithmeticTest(unittest.TestCase):\n    def test_{func}(self):\n        self.assertEqual({func}(7, 2), {expected})\n"
    )
git("add", "--", "sample.txt", "alpha", "beta", "gamma")
git("commit", "-m", "添加三组独立的算术验收样例")
