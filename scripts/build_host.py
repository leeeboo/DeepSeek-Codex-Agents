"""Compile an isolated, non-interactive CPython entry point for this installation."""

import json
import os
import subprocess
from pathlib import Path


def build(candidate, data):
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(Path.home())}
    root = str(data.resolve(strict=True))
    include, lib, dylib = json.loads(
        subprocess.check_output(
            [
                candidate / "bin/python",
                "-I",
                "-c",
                'import json,sysconfig;print(json.dumps(sysconfig.get_config_vars("INCLUDEPY","LIBDIR","LDLIBRARY")))',
            ],
            text=True,
            env=env,
        )
    )
    if not dylib.endswith(".dylib") or not (Path(lib) / dylib).is_file():
        raise RuntimeError("需要包含 libpython 的 uv CPython 3.12")
    host = candidate / "bin/ds-keychain-host"
    subprocess.run(
        [
            "/usr/bin/xcrun",
            "clang",
            "-Os",
            "-Wall",
            "-Werror",
            "-DINSTALL_ROOT=" + json.dumps(root, ensure_ascii=False),
            "-I",
            include,
            Path(__file__).with_name("keychain_host.c"),
            Path(lib) / dylib,
            "-rpath",
            lib,
            "-framework",
            "Security",
            "-framework",
            "CoreFoundation",
            "-o",
            host,
        ],
        check=True,
        env=env,
    )
    os.chmod(host, 0o700)
    subprocess.run(
        [
            "/usr/bin/codesign",
            "--force",
            "--sign",
            "-",
            "--identifier",
            "local.codex.deepseek.keychain-host",
            "--timestamp=none",
            host,
        ],
        check=True,
        env=env,
    )
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", host], check=True, env=env)
